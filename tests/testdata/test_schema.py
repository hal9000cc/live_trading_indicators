from contextlib import contextmanager
from copy import deepcopy
import os
from pathlib import Path
import stat
import subprocess

import numpy as np
import pytest

from tools.testdata.schema import CorpusError, input_fingerprint, load_manifest, validate_corpus
from .helpers import digest, write_json


def test_valid_schema_is_read_only(synthetic_corpus):
    root, _, _, _ = synthetic_corpus
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}
    assert validate_corpus(root / 'manifest.json') == {'datasets': 1, 'cases': 1}
    assert before == {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}


@pytest.mark.parametrize('target', ['input', 'expected'])
@pytest.mark.parametrize('damage', ['missing', 'hash', 'truncated', 'dtype', 'object', 'length', 'rank', 'missing_field'])
def test_corrupt_npz_identifies_case(synthetic_corpus, target, damage):
    root, manifest, inputs, expected = synthetic_corpus
    record = manifest['datasets'][0] if target == 'input' else manifest['cases'][0]
    hash_key = 'sha256' if target == 'input' else 'expected_sha256'
    path = root / (target + '.npz')
    arrays = deepcopy(inputs if target == 'input' else expected)
    field = 'close' if target == 'input' else 'value'
    if damage == 'missing':
        path.unlink()
    elif damage == 'hash':
        record[hash_key] = '0' * 64
    elif damage == 'truncated':
        path.write_bytes(b'PKbroken')
        record[hash_key] = digest(path)
    else:
        if damage == 'dtype':
            arrays[field] = np.ones(arrays[field].shape, dtype=np.float32)
        elif damage == 'object':
            arrays[field] = arrays[field].astype(object)
        elif damage == 'length':
            arrays[field] = arrays[field][:-1]
        elif damage == 'rank':
            arrays[field] = arrays[field].reshape(2, 12)
        else:
            del arrays[field]
        np.savez_compressed(path, **arrays)
        record[hash_key] = digest(path)
    write_json(root / 'manifest.json', manifest)
    with pytest.raises(CorpusError, match='synthetic-case'):
        validate_corpus(root / 'manifest.json')


@pytest.mark.parametrize('damage', ['duplicate', 'gap', 'reversed', 'float_time', 'actual_range', 'requested_range', 'unit', 'rows'])
def test_time_axis_errors_identify_case(synthetic_corpus, damage):
    root, manifest, inputs, _ = synthetic_corpus
    data = manifest['datasets'][0]
    if damage == 'duplicate':
        inputs['time'][1] = inputs['time'][0]
    elif damage == 'gap':
        inputs['time'][1] += 1000
    elif damage == 'reversed':
        inputs['time'] = inputs['time'][::-1]
    elif damage == 'float_time':
        inputs['time'] = inputs['time'].astype(float)
    elif damage == 'actual_range':
        data['actual_range'][0] = '2022-01-01T01:00:00Z'
    elif damage == 'requested_range':
        data['requested_range'] = ['2022-01-02', '2022-01-02']
    elif damage == 'unit':
        data['time_unit'] = 's'
    else:
        data['rows'] = 23
    np.savez_compressed(root / 'input.npz', **inputs)
    data['sha256'] = digest(root / 'input.npz')
    write_json(root / 'manifest.json', manifest)
    with pytest.raises(CorpusError, match='synthetic-case'):
        validate_corpus(root / 'manifest.json')


@pytest.mark.parametrize('damage', ['category_value', 'category_mapping', 'bool_value', 'bool_dtype',
                                    'unknown_kind', 'empty_slice', 'relative_tolerance', 'nan_policy',
                                    'missing_comparison', 'duplicate_output', 'unknown_dataset',
                                    'duplicate_case', 'parameters_type', 'unknown_case_field'])
def test_invalid_semantics_identifies_case(synthetic_corpus, damage):
    root, manifest, _, expected = synthetic_corpus
    case = manifest['cases'][0]
    if damage == 'category_value':
        expected['point_type'][0] = 2
    elif damage == 'category_mapping':
        case['outputs'][2]['categories']['0'] = False
    elif damage == 'bool_value':
        expected['is_reversal'][0] = 2
    elif damage == 'bool_dtype':
        expected['is_reversal'] = np.zeros(24, dtype=bool)
    elif damage == 'unknown_kind':
        case['outputs'][0]['kind'] = 'arbitrary'
    elif damage == 'empty_slice':
        case['comparison'][0]['start'] = 24
    elif damage == 'relative_tolerance':
        case['comparison'][0]['rtol'] = 1e-5
    elif damage == 'nan_policy':
        case['comparison'][0]['nan'] = 'ignore'
    elif damage == 'missing_comparison':
        case['comparison'].pop()
    elif damage == 'duplicate_output':
        case['outputs'].append(deepcopy(case['outputs'][0]))
    elif damage == 'unknown_dataset':
        case['dataset_id'] = 'absent'
    elif damage == 'duplicate_case':
        manifest['cases'].append(deepcopy(case))
    elif damage == 'parameters_type':
        case['parameters'] = ['period', 2]
    else:
        case['unrecognized'] = 1
    np.savez_compressed(root / 'expected.npz', **expected)
    case['expected_sha256'] = digest(root / 'expected.npz')
    write_json(root / 'manifest.json', manifest)
    with pytest.raises(CorpusError, match='synthetic-case'):
        validate_corpus(root / 'manifest.json')


@pytest.mark.parametrize('raw', ['{"schema_version":2,"datasets":[],"cases":[]}',
                                 '{"schema_version":true,"datasets":[],"cases":[]}',
                                 '{"schema_version":1,"schema_version":1,"datasets":[],"cases":[]}',
                                 '{"schema_version":NaN,"datasets":[],"cases":[]}',
                                 '{"schema_version":1,"datasets":[],"cases":[],"extra":0}', 'broken'])
def test_bad_manifest_is_explicit(tmp_path, raw):
    path = tmp_path / 'manifest.json'
    path.write_text(raw)
    with pytest.raises(CorpusError, match='manifest'):
        load_manifest(path)


def test_empty_corpus_cannot_claim_coverage(tmp_path):
    path = tmp_path / 'manifest.json'
    write_json(path, {'schema_version': 1, 'datasets': [], 'cases': []})
    with pytest.raises(CorpusError, match='manifest'):
        validate_corpus(path)


@contextmanager
def _outside_npz_alias(root, tmp_path, target, arrays, expected_digest):
    windows = os.name == 'nt'
    if windows:
        outside = tmp_path / 'outside-witness'
        outside.mkdir()
        external = outside / 'external.npz'
        alias = root / 'escape-link'
        alias_npz = alias / external.name
    else:
        external = tmp_path / 'external.npz'
        alias = alias_npz = root / 'link.npz'

    external.write_bytes((root / (target + '.npz')).read_bytes())
    paths = (root / 'input.npz', root / 'expected.npz', external)

    def snapshot():
        state = []
        for path in paths:
            info = path.stat()
            state.append((path.read_bytes(), digest(path), info.st_mode, info.st_mtime_ns))
        return state

    def assert_alias_type(info):
        if windows:
            assert info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
        else:
            assert stat.S_ISLNK(info.st_mode)

    before = snapshot()
    with pytest.raises(FileNotFoundError):
        alias.lstat()
    try:
        if windows:
            cmd = Path(os.environ['SystemRoot']) / 'System32' / 'cmd.exe'
            creation = subprocess.run(
                [str(cmd), '/D', '/V:OFF', '/C', 'mklink', '/J', r'corpus\escape-link', 'outside-witness'],
                cwd=tmp_path, capture_output=True,
            )
            assert creation.returncode == 0, (creation.returncode, creation.stdout, creation.stderr)
        else:
            alias.symlink_to(external)

        assert_alias_type(alias.lstat())
        resolved = alias_npz.resolve(strict=True)
        assert resolved == external.resolve(strict=True)
        assert not resolved.is_relative_to(root.resolve(strict=True))
        assert alias_npz.read_bytes() == before[-1][0]
        assert digest(alias_npz) == expected_digest
        with np.load(alias_npz, allow_pickle=False) as data:
            assert set(data.files) == arrays.keys()
            for name, values in arrays.items():
                np.testing.assert_array_equal(data[name], values)
        yield alias_npz.relative_to(root).as_posix()
    finally:
        try:
            info = alias.lstat()
        except FileNotFoundError:
            pass
        else:
            assert_alias_type(info)
            if windows:
                alias.rmdir()
            else:
                alias.unlink()
            with pytest.raises(FileNotFoundError):
                alias.lstat()
        assert snapshot() == before


@pytest.mark.parametrize('target', ['input', 'expected'])
@pytest.mark.parametrize('escape', ['parent', 'absolute', 'symlink'])
def test_npz_paths_cannot_escape_corpus(synthetic_corpus, tmp_path, target, escape):
    root, manifest, inputs, expected = synthetic_corpus
    if escape == 'symlink':
        manifest_path = root / 'manifest.json'
        assert validate_corpus(manifest_path) == {'datasets': 1, 'cases': 1}
        record = manifest['datasets'][0] if target == 'input' else manifest['cases'][0]
        hash_key = 'sha256' if target == 'input' else 'expected_sha256'
        arrays = inputs if target == 'input' else expected
        with _outside_npz_alias(root, tmp_path, target, arrays, record[hash_key]) as relative:
            record['path' if target == 'input' else 'expected_path'] = relative
            write_json(manifest_path, manifest)
            with pytest.raises(CorpusError, match='synthetic-case') as error:
                validate_corpus(manifest_path)
            assert 'NPZ path escapes corpus' in str(error.value)
        return

    external = tmp_path / 'external.npz'
    external.write_bytes((root / (target + '.npz')).read_bytes())
    if escape == 'parent':
        relative = '../external.npz'
    elif escape == 'absolute':
        relative = str(external)
    record = manifest['datasets'][0] if target == 'input' else manifest['cases'][0]
    record['path' if target == 'input' else 'expected_path'] = relative
    write_json(root / 'manifest.json', manifest)
    with pytest.raises(CorpusError, match='synthetic-case'):
        validate_corpus(root / 'manifest.json')


def test_duplicate_content_is_rejected_even_with_distinct_ids(synthetic_corpus):
    root, manifest, _, _ = synthetic_corpus
    other = deepcopy(manifest['datasets'][0])
    other['id'] = 'different-id'
    manifest['datasets'].append(other)
    other_case = deepcopy(manifest['cases'][0])
    other_case.update(id='second-case', dataset_id='different-id')
    manifest['cases'].append(other_case)
    write_json(root / 'manifest.json', manifest)
    with pytest.raises(CorpusError, match='second-case.*duplicate input content'):
        validate_corpus(root / 'manifest.json')


@pytest.mark.parametrize('change', ['time', 'dtype', 'value', 'unit'])
def test_dedup_key_includes_full_content_and_dtype(synthetic_corpus, change):
    _, _, inputs, _ = synthetic_corpus
    other = deepcopy(inputs)
    unit = 'ms'
    if change == 'time':
        other['time'] += 3600000
    elif change == 'dtype':
        other['volume'] = other['volume'].astype(np.float32)
    elif change == 'value':
        other['close'][0] = np.nextafter(other['close'][0], np.inf)
    else:
        unit = 'us'
    assert input_fingerprint(inputs, 'ms') != input_fingerprint(other, unit)
    assert input_fingerprint(inputs, 'ms') == input_fingerprint(deepcopy(inputs), 'ms')


def test_validate_cli_fails_explicitly_on_missing_npz(synthetic_corpus, capsys):
    from tools.testdata.__main__ import main
    root, _, _, _ = synthetic_corpus
    (root / 'expected.npz').unlink()
    with pytest.raises(SystemExit) as error:
        main(['validate', str(root / 'manifest.json')])
    assert error.value.code == 1
    assert 'synthetic-case' in capsys.readouterr().err
