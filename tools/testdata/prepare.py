"""Explicit acquisition and offline import. No work runs at module import time."""

import contextlib
import datetime as dt
import importlib
import hashlib
import json
import urllib.error
from pathlib import Path, PureWindowsPath
import socket
import subprocess

import numpy as np

from .inventory import BASE_COMMIT
from .legacy import encode_outputs, read_legacy, verify_import
from .schema import (fail, input_fingerprint, read_json, sha256, text_field, timeframe_step, validate_corpus,
                     validate_dataset, validate_expected, write_json)

PINNED_PROCESSING_COMMIT = '87560a164a3e1e9fbd1afdab4728e000cab70878'

PREPROCESSING = {'restore_empty_bars': True, 'max_empty_bars_fraction': 1,
                 'max_empty_bars_consecutive': -1, 'endpoints_required': False,
                 'with_incomplete_bar': False, 'aggregation': 'current LTI OHLCV requested timeframe'}


def _dataset_filename(identifier, case_id):
    text_field(identifier, case_id, 'dataset id')
    if (identifier in ('.', '..') or any(char in identifier for char in ('/', '\\', '\0'))
            or PureWindowsPath(identifier).drive):
        fail(case_id, 'dataset id must be a basename')
    return identifier + '.npz'


def _output_path(root, relative, case_id):
    root = Path(root).resolve()
    path = root / relative
    if (Path(relative).is_absolute() or PureWindowsPath(relative).drive or '\\' in relative or '\0' in relative
            or '..' in Path(relative).parts or root not in path.resolve().parents):
        fail(case_id, 'output path escapes output directory')
    return path


def request_key(candidate):
    return (candidate['source'], candidate['symbol'], candidate['timeframe'], *candidate['requested_range'])


def assert_source(root):
    """Hard refusal of any source that is not the pinned, clean processing tree."""
    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()

    try:
        head, pinned = git('rev-parse', 'HEAD:src'), git('rev-parse', PINNED_PROCESSING_COMMIT + ':src')
    except subprocess.CalledProcessError as exc:
        fail('acquire', f'local repository cannot resolve processing pin {PINNED_PROCESSING_COMMIT}: {exc}')
    if head != pinned:
        fail('acquire', f'LTI source differs from processing pin {PINNED_PROCESSING_COMMIT}')
    if git('status', '--porcelain', '--untracked-files=all', '--', 'src'):
        fail('acquire', 'LTI source tree is dirty')


def _assert_processing_index(index, context):
    # Check even unused records before resume can skip bindings or import can write expected files.
    if index.get('lti_commit') != PINNED_PROCESSING_COMMIT:
        fail(context, f'acquisition index lti_commit differs from processing pin {PINNED_PROCESSING_COMMIT}')
    for dataset in index['datasets']:
        if dataset.get('lti_commit') != PINNED_PROCESSING_COMMIT:
            fail(f'{context}:{dataset.get("id")}',
                 f'dataset lti_commit differs from processing pin {PINNED_PROCESSING_COMMIT}')


@contextlib.contextmanager
def isolated_lti(cache, source_root):
    """Redirect config lookup before the first Indicators object; leave HOME untouched."""
    assert_source(source_root)
    cache = Path(cache).resolve()
    if cache == Path.home() / '.lti' or Path.home() / '.lti' in cache.parents:
        fail('acquire', 'cache must be separate from ~/.lti')
    lti = importlib.import_module('live_trading_indicators')
    loaded = Path(lti.__file__).resolve()
    if not loaded.is_relative_to(Path(source_root).resolve() / 'src'):
        fail('acquire', f'LTI import is outside pinned source: {loaded}')
    cache.mkdir(parents=True, exist_ok=True)
    config = importlib.import_module('live_trading_indicators.config')
    original, timeout = config.get_home_folder, socket.getdefaulttimeout()
    config.get_home_folder = lambda: str(cache)
    socket.setdefaulttimeout(15)
    try:
        yield lti, {'cache_folder': str(cache / 'timeframe_data'), 'sources_folder': str(cache / 'sources'),
                    'log_folder': str(cache / 'logs'), 'quotation_database': str(cache / 'quotation.db'),
                    'print_log': False, 'request_timeout': 15, 'request_trys': 1, 'request_retry_delay': 0,
                    **{key: value for key, value in PREPROCESSING.items()
                       if key not in ('with_incomplete_bar', 'aggregation')}}
    finally:
        config.get_home_folder = original
        socket.setdefaulttimeout(timeout)


def fetch_inputs(inventory, output, cache, source_root, only=None, resume=False):
    """Network is authorized only by an explicit caller/CLI acquire invocation."""
    if inventory.get('source_commit') != BASE_COMMIT:
        fail('acquire', f'inventory source_commit differs from legacy test pin {BASE_COMMIT}')
    output = Path(output)
    if only is not None:
        unknown = set(only) - {entry['filename'] for entry in inventory['files']}
        if unknown:
            fail(','.join(sorted(unknown)), 'unknown --only scenario')
    index_path = _output_path(output, 'index.json', 'acquire')
    matched = [f for f in inventory['files'] if f['status'] == 'matched']
    requests = {}
    for entry in matched:
        candidate = entry['candidates'][0]
        if only is None or entry['filename'] in only:
            requests.setdefault(request_key(candidate), []).append(entry)
    report = {'lti_commit': PINNED_PROCESSING_COMMIT, 'datasets': [], 'bindings': {}, 'unresolved': []}
    if resume:
        report = read_json(index_path)
        _assert_processing_index(report, 'resume')
        report['unresolved'] = [entry for entry in report['unresolved']
                                if only is not None and entry['legacy_filename'] not in only]
    report['unresolved'].extend(
        {'legacy_filename': entry['filename'], 'reason': entry['reason']}
        for entry in inventory['files'] if entry['status'] == 'unresolved'
        and (only is None or entry['filename'] in only))
    failures, seen, records = {}, {}, {}
    for dataset in report['datasets']:
        context = 'resume:' + str(dataset['id'])
        filename = _dataset_filename(dataset['id'], context)
        _output_path(output, filename, context)
        arrays = validate_dataset(dataset, output, context)
        fingerprint = input_fingerprint(arrays, dataset['time_unit'])
        seen[fingerprint] = dataset['path']
        records[fingerprint, request_key(dataset)] = dataset['id']
    with isolated_lti(cache, source_root) as (lti, config):
        output.mkdir(parents=True, exist_ok=resume)
        for key, entries in sorted(requests.items()):
            if all(e['filename'] in report['bindings'] for e in entries):
                continue
            source, symbol, timeframe, begin, end = key
            endpoint = (source, symbol.split('/')[0] if '/' in symbol else 'spot')
            try:
                if endpoint in failures:
                    fail(entries[0]['filename'], f'endpoint unavailable earlier: {failures[endpoint]}')
                indicators = lti.Indicators(source, begin, end, with_incomplete_bar=False, **config)
                result = indicators.OHLCV(symbol, timeframe)
                unit = np.datetime_data(result.time.dtype)[0]
                arrays = {'time': result.time.astype(np.int64)}
                arrays.update({name: getattr(result, name).copy()
                               for name in ('open', 'high', 'low', 'close', 'volume')})
                fingerprint = input_fingerprint(arrays, unit)
                record_key = (fingerprint, key)
                request_hash = hashlib.sha256(json.dumps(key).encode()).hexdigest()
                identifier = records.get(record_key, 'ohlcv-' + fingerprint + '-' + request_hash)
                _dataset_filename(identifier, entries[0]['filename'])
                filename = seen.get(fingerprint, 'ohlcv-' + fingerprint + '.npz')
                path = _output_path(output, filename, entries[0]['filename'])
                if fingerprint not in seen:
                    np.savez_compressed(path, **arrays)
                dataset = {'id': identifier, 'path': filename, 'sha256': sha256(path), 'rows': len(result.time),
                           'time_unit': unit, 'source': source, 'symbol': symbol, 'timeframe': timeframe,
                           'requested_range': [begin, end],
                           'actual_range': [str(result.time[0]) + 'Z', str(result.time[-1]) + 'Z'],
                           'preprocessing': {name: indicators.config[name] if name in config else value
                                             for name, value in PREPROCESSING.items()},
                           'lti_commit': PINNED_PROCESSING_COMMIT,
                           'acquired_at_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                           'provenance': 'reconstructed'}
                validate_dataset(dataset, output, entries[0]['filename'])
                requested_first = np.datetime64(begin, unit).astype(np.int64)
                requested_last = (np.datetime64(end, 'D') + np.timedelta64(1, 'D')).astype(
                    f'datetime64[{unit}]').astype(np.int64)
                if arrays['time'][0] != requested_first or arrays['time'][-1] != (
                        requested_last - timeframe_step(timeframe, unit, entries[0]['filename'])):
                    fail(entries[0]['filename'], 'OHLCV axis does not cover the original full date range')
                for entry in entries:
                    if entry['rows'] != dataset['rows']:
                        fail(entry['filename'], f'OHLCV length {dataset["rows"]} != archive length {entry["rows"]}')
                if record_key not in records:
                    report['datasets'].append(dataset)
                    records[record_key] = identifier
                seen[fingerprint] = filename
                for entry in entries:
                    report['bindings'][entry['filename']] = identifier
            except Exception as exc:
                reason = f'{type(exc).__name__}: {exc}'
                # A denied endpoint cannot reconstruct any of its other scenarios in this run.
                if isinstance(exc, urllib.error.HTTPError) and exc.code in (403, 451):
                    failures[endpoint] = reason
                report['unresolved'].extend({'legacy_filename': e['filename'], 'request': list(key), 'reason': reason}
                                            for e in entries)
            write_json(_output_path(output, 'index.json', 'acquire'), report)
    write_json(_output_path(output, 'index.json', 'acquire'), report)
    return report


def import_corpus(inventory, archive, inputs_index, output, report_path):
    """Offline import; all missing/ambiguous pairs are reported and never become covered cases."""
    if inventory.get('source_commit') != BASE_COMMIT:
        fail('import', f'inventory source_commit differs from legacy test pin {BASE_COMMIT}')
    archive, output = Path(archive), Path(output)
    index = read_json(inputs_index)
    _assert_processing_index(index, 'import')
    input_root = Path(inputs_index).parent
    manifest = {'schema_version': 1, 'datasets': [], 'cases': []}
    report = {'imported': [], 'unresolved': [], 'verified_archives': [], 'originals_unchanged': False}
    datasets = {}
    for dataset in index['datasets']:
        _dataset_filename(dataset['id'], 'import dataset:' + str(dataset['id']))
        if dataset['id'] in datasets:
            fail('import', 'duplicate acquired dataset id')
        datasets[dataset['id']] = dataset
    output.mkdir(parents=True, exist_ok=False)
    _output_path(output, 'inputs', 'import').mkdir()
    _output_path(output, 'expected', 'import').mkdir()
    used, content = {}, {}
    for entry in inventory['files']:
        name = entry['filename']
        if type(name) is not str or Path(name).name != name:
            fail('import', 'legacy filename must be basename')
        path = archive / name
        if sha256(path) != entry['sha256']:
            fail(name, 'archive changed after inventory')
        if entry['kind'] != 'expected':
            report['verified_archives'].append({'legacy_filename': name, 'sha256': entry['sha256'],
                                                'kind': entry['kind']})
            continue
        values = read_legacy(path, name)
        arrays, outputs = encode_outputs(values, name)
        case_id = 'legacy-' + entry['sha256'][:16] + '-' + hashlib.sha256(name.encode()).hexdigest()[:12]
        expected_path = 'expected/' + case_id + '.npz'
        np.savez_compressed(_output_path(output, expected_path, case_id), **arrays)
        with np.load(output / expected_path, allow_pickle=False) as saved:
            verify_import(values, {k: saved[k] for k in saved.files}, name)
        report['verified_archives'].append({'legacy_filename': name, 'sha256': entry['sha256'],
                                            'expected_path': expected_path, 'outputs': outputs,
                                            'rows': entry['rows'], 'numeric_bits_nan_categories': 'exact'})
        if entry['status'] != 'matched':
            report['unresolved'].append({'legacy_filename': name, 'reason': entry['reason']})
            continue
        identifier = index['bindings'].get(name)
        if identifier is None:
            errors = [item['reason'] for item in index.get('unresolved', []) if item['legacy_filename'] == name]
            report['unresolved'].append({'legacy_filename': name, 'reason': errors or ['No acquired OHLCV binding']})
            continue
        if identifier not in datasets:
            fail(name, f'unknown input binding {identifier}')
        dataset = dict(datasets[identifier])
        inputs = validate_dataset(dataset, input_root, case_id)
        candidate = entry['candidates'][0]
        if request_key(candidate) != request_key(dataset):
            fail(case_id, 'acquired input request does not match original test')
        if set(candidate['outputs']) != set(arrays):
            fail(case_id, 'archived field set differs from test')
        fingerprint = input_fingerprint(inputs, dataset['time_unit'])
        if fingerprint in content:
            identifier = content[fingerprint]
        else:
            content[fingerprint] = identifier
        if identifier not in used:
            destination = 'inputs/' + _dataset_filename(identifier, case_id)
            _output_path(output, destination, case_id).write_bytes((input_root / dataset['path']).read_bytes())
            dataset['id'], dataset['path'] = identifier, destination
            used[identifier] = dataset
            manifest['datasets'].append(dataset)
        case = {'id': case_id, 'dataset_id': identifier, 'indicator': candidate['indicator'],
                'parameters': candidate['parameters'], 'expected_path': expected_path,
                'expected_sha256': sha256(output / expected_path), 'legacy_filename': name,
                'legacy_sha256': entry['sha256'], 'generator_version': None, 'outputs': outputs,
                'comparison': candidate['comparison'], 'purpose': 'Preserve ' + '; '.join(candidate['source_nodes'])}
        validate_expected(arrays, case, used[identifier]['rows'])
        manifest['cases'].append(case)
        report['imported'].append(case_id)
    for entry in inventory['files']:
        if sha256(archive / entry['filename']) != entry['sha256']:
            fail(entry['filename'], 'archive modified during import')
    report['originals_unchanged'] = True
    write_json(_output_path(output, 'manifest.json', 'import'), manifest)
    report['validation'] = validate_corpus(output / 'manifest.json') if manifest['cases'] else 'no complete pairs'
    write_json(report_path, report)
    return report
