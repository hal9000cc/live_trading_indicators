"""Strict schema-v1 validation shared by the explicit preparation commands."""

import datetime as dt
import hashlib
import json
import math
import re
import zipfile
from pathlib import Path

import numpy as np


class CorpusError(ValueError):
    """Invalid or incomplete reference pair, with a scenario identifier."""


def fail(case_id, message):
    raise CorpusError(f'{case_id}: {message}')


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f'duplicate JSON key: {key}')
            result[key] = value
        return result

    return json.loads(Path(path).read_text(), object_pairs_hook=pairs,
                      parse_constant=lambda token: fail('manifest', f'invalid JSON number {token}'))


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def keys(obj, required, case_id, optional=()):
    if type(obj) is not dict or not set(required) <= set(obj) or set(obj) - set(required) - set(optional):
        fail(case_id, f'expected fields {sorted(required)}, optional {sorted(optional)}')


def text_field(value, case_id, label):
    if type(value) is not str or not value:
        fail(case_id, f'{label}: expected nonempty string')


def integer(value, case_id, label, minimum=0):
    if type(value) is not int or value < minimum:
        fail(case_id, f'{label}: expected integer >= {minimum}')


def digest(value, case_id, label, length=64):
    if type(value) is not str or not re.fullmatch('[0-9a-f]{' + str(length) + '}', value):
        fail(case_id, f'{label}: invalid digest')


def json_value(value, case_id):
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in value:
            json_value(item, case_id)
        return
    if type(value) is dict and all(type(k) is str for k in value):
        for item in value.values():
            json_value(item, case_id)
        return
    fail(case_id, 'parameters/settings must contain typed finite JSON values')


def utc(value, case_id):
    text_field(value, case_id, 'UTC timestamp')
    try:
        stamp = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.tzinfo is None or stamp.utcoffset() != dt.timedelta(0):
            fail(case_id, 'timestamp must specify UTC')
        return stamp
    except ValueError as exc:
        fail(case_id, f'invalid UTC timestamp: {exc}')


def date_range(value, case_id):
    if type(value) is not list or len(value) != 2 or not all(type(v) is str for v in value):
        fail(case_id, 'requested_range must contain two ISO dates')
    try:
        dates = [dt.date.fromisoformat(v) for v in value]
    except ValueError as exc:
        fail(case_id, f'invalid requested_range: {exc}')
    if dates[0] > dates[1]:
        fail(case_id, 'requested_range is reversed')
    return dates


def timeframe_step(timeframe, unit, case_id):
    if type(timeframe) is not str or not re.fullmatch(r'[1-9]\d*[mhdw]', timeframe):
        fail(case_id, 'unsupported fixed timeframe')
    if unit not in ('s', 'ms', 'us', 'ns'):
        fail(case_id, 'unsupported time_unit')
    seconds = int(timeframe[:-1]) * {'m': 60, 'h': 3600, 'd': 86400, 'w': 604800}[timeframe[-1]]
    return seconds * {'s': 1, 'ms': 1000, 'us': 1000000, 'ns': 1000000000}[unit]


def load_arrays(root, relative, expected_hash, case_id):
    text_field(relative, case_id, 'NPZ path')
    digest(expected_hash, case_id, 'NPZ sha256')
    root = Path(root).resolve()
    path = root / relative
    if Path(relative).is_absolute() or '..' in Path(relative).parts or root not in path.resolve().parents:
        fail(case_id, 'NPZ path escapes corpus')
    if path.suffix != '.npz':
        fail(case_id, 'expected .npz path')
    try:
        if sha256(path) != expected_hash:
            fail(case_id, f'hash mismatch: {relative}')
        with np.load(path, allow_pickle=False) as data:
            if len(data.files) != len(set(data.files)):
                fail(case_id, f'duplicate NPZ field: {relative}')
            return {k: data[k] for k in data.files}
    except CorpusError:
        raise
    except (OSError, ValueError, TypeError, EOFError, zipfile.BadZipFile) as exc:
        fail(case_id, f'cannot read {relative}: {exc}')


def input_fingerprint(arrays, time_unit):
    hasher = hashlib.sha256()
    hasher.update(time_unit.encode())
    for name in ('time', 'open', 'high', 'low', 'close', 'volume'):
        array = arrays[name]
        hasher.update(name.encode())
        hasher.update(array.dtype.str.encode())
        hasher.update(str(array.shape).encode())
        hasher.update(array.tobytes(order='C'))
    return hasher.hexdigest()


def validate_input(arrays, dataset, case_id):
    keys(arrays, ('time', 'open', 'high', 'low', 'close', 'volume'), case_id)
    rows = dataset['rows']
    integer(rows, case_id, 'rows', 1)
    for name, array in arrays.items():
        dtype = np.dtype('int64' if name == 'time' else 'float64')
        if array.dtype != dtype or array.shape != (rows,):
            fail(case_id, f'{name}: expected {dtype} shape ({rows},), got {array.dtype} {array.shape}')
    step = timeframe_step(dataset['timeframe'], dataset['time_unit'], case_id)
    time = arrays['time']
    if np.any(np.diff(time) != step):
        fail(case_id, 'time axis is not a strictly increasing full timeframe grid')
    actual = dataset['actual_range']
    if type(actual) is not list or len(actual) != 2:
        fail(case_id, 'actual_range must have two UTC timestamps')
    for stamp, tick in zip(actual, (time[0], time[-1])):
        parsed = utc(stamp, case_id)
        naive = parsed.replace(tzinfo=None).isoformat()
        if np.datetime64(naive, dataset['time_unit']).astype(np.int64) != tick:
            fail(case_id, 'actual_range differs from time axis')
    dates = date_range(dataset['requested_range'], case_id)
    begin = np.datetime64(dates[0], dataset['time_unit']).astype(np.int64)
    end = np.datetime64(dates[1] + dt.timedelta(days=1), dataset['time_unit']).astype(np.int64)
    if time[0] < begin or time[-1] >= end:
        fail(case_id, 'time axis outside requested_range')


def validate_dataset(dataset, root, case_id):
    keys(dataset, ('id', 'path', 'sha256', 'rows', 'time_unit', 'source', 'symbol', 'timeframe',
                   'requested_range', 'actual_range', 'preprocessing', 'lti_commit', 'acquired_at_utc',
                   'provenance'), case_id)
    for name in ('id', 'source', 'symbol'):
        text_field(dataset[name], case_id, name)
    digest(dataset['lti_commit'], case_id, 'lti_commit', 40)
    utc(dataset['acquired_at_utc'], case_id)
    if dataset['provenance'] != 'reconstructed':
        fail(case_id, 'provenance must be reconstructed')
    settings = dataset['preprocessing']
    keys(settings, ('restore_empty_bars', 'max_empty_bars_fraction', 'max_empty_bars_consecutive',
                    'endpoints_required', 'with_incomplete_bar', 'aggregation'), case_id)
    for name in ('restore_empty_bars', 'endpoints_required', 'with_incomplete_bar'):
        if type(settings[name]) is not bool:
            fail(case_id, f'{name}: expected bool')
    fraction = settings['max_empty_bars_fraction']
    if type(fraction) not in (int, float) or not math.isfinite(fraction) or not 0 <= fraction <= 1:
        fail(case_id, 'max_empty_bars_fraction: expected number in [0, 1]')
    if type(settings['max_empty_bars_consecutive']) is not int or settings['max_empty_bars_consecutive'] < -1:
        fail(case_id, 'max_empty_bars_consecutive: expected integer >= -1')
    text_field(settings['aggregation'], case_id, 'aggregation')
    arrays = load_arrays(root, dataset['path'], dataset['sha256'], case_id)
    validate_input(arrays, dataset, case_id)
    return arrays


def validate_expected(arrays, case, rows):
    case_id = case['id']
    outputs = case['outputs']
    if type(outputs) is not list or not outputs:
        fail(case_id, 'outputs must be nonempty list')
    names = []
    for output in outputs:
        keys(output, ('name', 'dtype', 'kind'), case_id, ('categories',))
        name = output['name']
        text_field(name, case_id, 'output name')
        names.append(name)
        if output['kind'] not in ('number', 'nullable_bool', 'category'):
            fail(case_id, f'{name}: unknown output kind')
        dtype = 'int8' if output['kind'] == 'category' else 'float64'
        if output['dtype'] != dtype or name not in arrays:
            fail(case_id, f'{name}: invalid dtype or missing array')
        array = arrays[name]
        if array.dtype != np.dtype(dtype) or array.shape != (rows,):
            fail(case_id, f'{name}: dtype/length mismatch')
        if output['kind'] == 'category':
            if output.get('categories') != {'0': None, '1': 'H', '-1': 'L'}:
                fail(case_id, f'{name}: invalid category mapping')
            if not np.all(np.isin(array, (-1, 0, 1))):
                fail(case_id, f'{name}: invalid category')
        elif 'categories' in output:
            fail(case_id, f'{name}: categories only valid for category output')
        elif output['kind'] == 'nullable_bool' and not np.all(np.isnan(array) | (array == 0) | (array == 1)):
            fail(case_id, f'{name}: invalid nullable boolean')
    if len(set(names)) != len(names) or set(arrays) != set(names):
        fail(case_id, 'expected field set differs or duplicates')
    comparison = case['comparison']
    if type(comparison) is not list or len(comparison) != len(names):
        fail(case_id, 'comparison must describe each output')
    compared = []
    for policy in comparison:
        keys(policy, ('actual', 'expected', 'atol', 'rtol', 'start', 'stop', 'nan', 'time_shift',
                      'actual_scale', 'reason'), case_id)
        text_field(policy['expected'], case_id, 'expected field')
        compared.append(policy['expected'])
        if policy['actual'] is not None:
            text_field(policy['actual'], case_id, 'actual field')
        text_field(policy['reason'], case_id, 'comparison reason')
        integer(policy['start'], case_id, 'comparison start')
        stop = rows if policy['stop'] is None else policy['stop']
        integer(stop, case_id, 'comparison stop', 1)
        if not policy['start'] < stop <= rows:
            fail(case_id, 'empty or out-of-range comparison slice')
        for name in ('atol', 'rtol', 'actual_scale'):
            number = policy[name]
            if type(number) not in (int, float) or not math.isfinite(number):
                fail(case_id, f'{name}: expected finite number')
        if policy['atol'] < 0 or policy['rtol'] != 0 or policy['nan'] != 'exact':
            fail(case_id, 'invalid absolute-only comparison policy')
        if type(policy['time_shift']) is not int:
            fail(case_id, 'time_shift: expected integer')
    if len(set(compared)) != len(compared) or set(compared) != set(names):
        fail(case_id, 'comparison field set differs')


def load_manifest(path):
    try:
        manifest = read_json(path)
        keys(manifest, ('schema_version', 'datasets', 'cases'), 'manifest')
        if type(manifest['schema_version']) is not int or manifest['schema_version'] != 1:
            fail('manifest', 'unknown schema_version')
        if type(manifest['datasets']) is not list or type(manifest['cases']) is not list:
            fail('manifest', 'datasets/cases must be lists')
        return manifest
    except CorpusError:
        raise
    except (OSError, ValueError) as exc:
        fail('manifest', f'cannot read {path}: {exc}')


def validate_corpus(path):
    """Validate all metadata, hashes, dtypes, references and time grids. No network or pickle."""
    manifest = load_manifest(path)
    root = Path(path).parent
    datasets, fingerprints, cases = {}, {}, set()
    case_ids = {}
    for case in manifest['cases']:
        if type(case) is not dict:
            fail('unknown-case', 'case must be an object')
        context = str(case.get('id', 'unknown-case'))
        text_field(case.get('id'), context, 'case id')
        text_field(case.get('dataset_id'), context, 'dataset_id')
        case_ids.setdefault(case['dataset_id'], []).append(case['id'])
    for dataset in manifest['datasets']:
        identifier = dataset.get('id') if type(dataset) is dict else None
        text_field(identifier, 'dataset', 'dataset id')
        context = ','.join(case_ids.get(identifier, [])) or f'dataset:{identifier}'
        arrays = validate_dataset(dataset, root, context)
        if dataset['id'] in datasets:
            fail(context, 'duplicate dataset id')
        fingerprint = input_fingerprint(arrays, dataset['time_unit'])
        if fingerprint in fingerprints:
            fail(context, f'duplicate input content: {fingerprints[fingerprint]}')
        fingerprints[fingerprint] = dataset['id']
        datasets[dataset['id']] = (dataset, arrays)
    for case in manifest['cases']:
        identifier = case.get('id') if type(case) is dict else 'unknown-case'
        keys(case, ('id', 'dataset_id', 'indicator', 'parameters', 'expected_path', 'expected_sha256',
                    'legacy_filename', 'legacy_sha256', 'generator_version', 'outputs', 'comparison', 'purpose'),
             identifier)
        for name in ('id', 'dataset_id', 'indicator', 'legacy_filename', 'purpose'):
            text_field(case[name], identifier, name)
        if identifier in cases:
            fail(identifier, 'duplicate case id')
        cases.add(identifier)
        if case['dataset_id'] not in datasets:
            fail(identifier, 'missing dataset reference')
        if Path(case['legacy_filename']).name != case['legacy_filename']:
            fail(identifier, 'legacy_filename must be basename')
        digest(case['legacy_sha256'], identifier, 'legacy_sha256')
        if case['generator_version'] is not None:
            text_field(case['generator_version'], identifier, 'generator_version')
        if type(case['parameters']) is not dict:
            fail(identifier, 'parameters must be a JSON object')
        json_value(case['parameters'], identifier)
        expected = load_arrays(root, case['expected_path'], case['expected_sha256'], identifier)
        validate_expected(expected, case, datasets[case['dataset_id']][0]['rows'])
    unused = set(datasets) - {case['dataset_id'] for case in manifest['cases']}
    if unused:
        fail('manifest', f'unreferenced datasets: {sorted(unused)}')
    if not cases:
        fail('manifest', 'empty corpus has no covered scenarios')
    return {'datasets': len(datasets), 'cases': len(cases)}
