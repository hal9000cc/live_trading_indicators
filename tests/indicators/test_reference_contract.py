"""Independent schema-v1 loader vectors, from architecture.md and TASK-001.

The tiny corpus is handwritten test material, never an indicator reference or a
replacement for the historical archive. No production indicator computes it.
"""
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import FrozenInstanceError
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from support.reference import load_case
from tools.testdata.schema import CorpusError


CASE_ID = 'independent-contract-probe'
CORPUS = Path(__file__).resolve().parents[1] / 'data/reference/current-processing'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_manifest(root, manifest):
    (root / 'manifest.json').write_text(json.dumps(manifest, allow_nan=False), encoding='utf-8')


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob('*') if p.is_file()}


def assert_metadata_preserved(raw, loaded):
    if isinstance(raw, dict):
        assert isinstance(loaded, Mapping)
        assert set(raw) == set(loaded)
        for key in raw:
            assert_metadata_preserved(raw[key], loaded[key])
    elif isinstance(raw, list):
        assert isinstance(loaded, tuple)
        assert len(raw) == len(loaded)
        for original, frozen in zip(raw, loaded):
            assert_metadata_preserved(original, frozen)
    else:
        assert type(raw) is type(loaded)
        assert raw == loaded


@pytest.fixture
def probe(tmp_path):
    root = tmp_path / 'contract-corpus'
    root.mkdir()
    inputs = {'time': 1640995200000 + np.arange(8, dtype=np.int64) * 3600000,
              'open': np.array([10., 11., 12., 13., 14., 15., 16., 17.]),
              'high': np.array([12., 13., 14., 15., 16., 17., 18., 19.]),
              'low': np.array([9., 10., 11., 12., 13., 14., 15., 16.]),
              'close': np.array([11., 12., 13., 14., 15., 16., 17., 18.]),
              'volume': np.array([100., 110., 120., 130., 140., 150., 160., 170.])}
    expected = {'value': np.array([np.nan, np.nan, 0., 2., 1e8, -2.5, 0., 1.25]),
                'is_reversal': np.array([np.nan, 0., 1., np.nan, 0., 1., 0., 1.]),
                'point_type': np.array([0, 0, 1, -1, 0, 1, -1, 0], dtype=np.int8)}
    np.savez_compressed(root / 'input.npz', **inputs)
    np.savez_compressed(root / 'expected.npz', **expected)
    data = {'id': 'handwritten-eight-bars', 'path': 'input.npz',
            'sha256': digest(root / 'input.npz'), 'rows': 8, 'time_unit': 'ms',
            'source': 'binance', 'symbol': 'btcusdt', 'timeframe': '1h',
            'requested_range': ['2022-01-01', '2022-01-01'],
            'actual_range': ['2022-01-01T00:00:00Z', '2022-01-01T07:00:00Z'],
            'preprocessing': {'restore_empty_bars': True, 'max_empty_bars_fraction': 1,
                              'max_empty_bars_consecutive': -1, 'endpoints_required': False,
                              'with_incomplete_bar': False, 'aggregation': 'requested timeframe'},
            'lti_commit': 'a7aab18dcd34443f9a0fc2040785ca7c9c4f1119',
            'acquired_at_utc': '2026-11-19T00:00:00Z', 'provenance': 'reconstructed'}
    case = {'id': CASE_ID, 'dataset_id': data['id'], 'indicator': 'ContractProbe',
            'parameters': {'period': 2, 'options': [True, None, 'typed']},
            'expected_path': 'expected.npz', 'expected_sha256': digest(root / 'expected.npz'),
            'legacy_filename': 'handwritten-contract-probe.test_dat', 'legacy_sha256': 'a' * 64,
            'generator_version': None,
            'outputs': [{'name': 'value', 'dtype': 'float64', 'kind': 'number'},
                        {'name': 'is_reversal', 'dtype': 'float64', 'kind': 'nullable_bool'},
                        {'name': 'point_type', 'dtype': 'int8', 'kind': 'category',
                         'categories': {'0': None, '1': 'H', '-1': 'L'}}],
            'comparison': [{'actual': name, 'expected': name, 'atol': 1e-8 if name == 'value' else 0.,
                            'rtol': 0., 'start': 0, 'stop': None, 'nan': 'exact',
                            'time_shift': 0, 'actual_scale': 1.,
                            'reason': 'Handwritten independent comparator vector.'} for name in expected],
            'purpose': 'Synthetic loader/comparator contract only; not an archival indicator result.'}
    manifest = {'schema_version': 1, 'datasets': [data], 'cases': [case]}
    save_manifest(root, manifest)
    return root, manifest, inputs, expected


def load_probe(probe):
    return load_case(CASE_ID, manifest_path=probe[0] / 'manifest.json')


def test_loaded_pair_preserves_all_bits_and_is_deeply_immutable(probe):
    root, manifest, inputs, expected = probe
    before = snapshot(root)
    case = load_probe(probe)
    assert_metadata_preserved(manifest['cases'][0], case.metadata)
    assert_metadata_preserved(manifest['datasets'][0], case.dataset)
    for source, loaded in ((inputs, case.inputs), (expected, case.expected)):
        assert set(source) == set(loaded)
        for field in source:
            assert source[field].dtype == loaded[field].dtype
            assert source[field].shape == loaded[field].shape
            assert source[field].tobytes() == loaded[field].tobytes()
            with pytest.raises(ValueError):
                loaded[field][0] = 0
            with pytest.raises(ValueError):
                loaded[field].setflags(write=True)
        with pytest.raises(TypeError):
            loaded['other'] = np.zeros(8)
    with pytest.raises(FrozenInstanceError):
        case.expected = {}
    with pytest.raises(TypeError):
        case.metadata['parameters']['period'] = 3
    with pytest.raises(TypeError):
        case.metadata['comparison'][0]['atol'] = 1.
    with pytest.raises(TypeError):
        case.dataset['preprocessing']['restore_empty_bars'] = False
    assert case.metadata['parameters']['options'] == (True, None, 'typed')
    assert case.metadata['id'] == manifest['cases'][0]['id']
    assert before == snapshot(root)


@pytest.mark.parametrize('target', ['input', 'expected'])
@pytest.mark.parametrize('damage', ['missing', 'hash', 'truncated', 'float32', 'object',
                                    'short', 'rank', 'missing_field', 'extra_field'])
def test_loader_rejects_damaged_selected_pair(probe, target, damage):
    root, manifest, inputs, expected = probe
    record = manifest['datasets'][0] if target == 'input' else manifest['cases'][0]
    hash_key = 'sha256' if target == 'input' else 'expected_sha256'
    arrays = deepcopy(inputs if target == 'input' else expected)
    field = 'close' if target == 'input' else 'value'
    path = root / (target + '.npz')
    if damage == 'missing':
        path.unlink()
    elif damage == 'hash':
        record[hash_key] = '0' * 64
    elif damage == 'truncated':
        path.write_bytes(b'PKbroken')
        record[hash_key] = digest(path)
    else:
        if damage == 'float32':
            arrays[field] = arrays[field].astype(np.float32)
        elif damage == 'object':
            arrays[field] = arrays[field].astype(object)
        elif damage == 'short':
            arrays[field] = arrays[field][:-1]
        elif damage == 'rank':
            arrays[field] = arrays[field].reshape(2, 4)
        elif damage == 'missing_field':
            del arrays[field]
        else:
            arrays['unexpected'] = np.zeros(8)
        np.savez_compressed(path, **arrays)
        # Rehash structural damage so hash failure cannot mask a missing validator.
        record[hash_key] = digest(path)
    save_manifest(root, manifest)
    before = snapshot(root)
    with pytest.raises(CorpusError, match=CASE_ID):
        load_probe(probe)
    assert before == snapshot(root)


@pytest.mark.parametrize('damage', ['duplicate', 'gap', 'reverse', 'float_time',
                                    'unit', 'actual_range', 'requested_range', 'rows'])
def test_loader_rejects_time_axis_and_metadata_inconsistency(probe, damage):
    root, manifest, inputs, _ = probe
    data = manifest['datasets'][0]
    if damage == 'duplicate':
        inputs['time'][1] = inputs['time'][0]
    elif damage == 'gap':
        inputs['time'][1] += 1
    elif damage == 'reverse':
        inputs['time'] = inputs['time'][::-1]
    elif damage == 'float_time':
        inputs['time'] = inputs['time'].astype(np.float64)
    elif damage == 'unit':
        data['time_unit'] = 's'
    elif damage == 'actual_range':
        data['actual_range'][0] = '2022-01-01T01:00:00Z'
    elif damage == 'requested_range':
        data['requested_range'] = ['2022-01-02', '2022-01-02']
    else:
        data['rows'] = 7
    np.savez_compressed(root / 'input.npz', **inputs)
    data['sha256'] = digest(root / 'input.npz')
    save_manifest(root, manifest)
    with pytest.raises(CorpusError, match=CASE_ID):
        load_probe(probe)


@pytest.mark.parametrize('damage', ['category_code', 'category_mapping', 'nullable_code',
                                    'nullable_dtype', 'empty_slice', 'reversed_slice', 'outside_slice',
                                    'relative_tolerance', 'nan_policy', 'negative_atol',
                                    'missing_comparison', 'missing_dataset', 'duplicate_case',
                                    'duplicate_dataset', 'parameters_type', 'fractional_shift'])
def test_loader_rejects_invalid_semantics(probe, damage):
    root, manifest, _, expected = probe
    case = manifest['cases'][0]
    policy = case['comparison'][0]
    if damage == 'category_code':
        expected['point_type'][0] = 2
    elif damage == 'category_mapping':
        case['outputs'][2]['categories']['0'] = 'H'
    elif damage == 'nullable_code':
        expected['is_reversal'][0] = -1.
    elif damage == 'nullable_dtype':
        expected['is_reversal'] = np.zeros(8, dtype=bool)
    elif damage == 'empty_slice':
        policy['start'] = 8
    elif damage == 'reversed_slice':
        policy.update(start=4, stop=3)
    elif damage == 'outside_slice':
        policy['stop'] = 9
    elif damage == 'relative_tolerance':
        policy['rtol'] = 1e-5
    elif damage == 'nan_policy':
        policy['nan'] = 'ignore'
    elif damage == 'negative_atol':
        policy['atol'] = -1.
    elif damage == 'missing_comparison':
        case['comparison'].pop()
    elif damage == 'missing_dataset':
        case['dataset_id'] = 'missing'
    elif damage == 'duplicate_case':
        manifest['cases'].append(deepcopy(case))
    elif damage == 'duplicate_dataset':
        manifest['datasets'].append(deepcopy(manifest['datasets'][0]))
    elif damage == 'parameters_type':
        case['parameters'] = ['period', 2]
    else:
        policy['time_shift'] = 0.5
    np.savez_compressed(root / 'expected.npz', **expected)
    case['expected_sha256'] = digest(root / 'expected.npz')
    save_manifest(root, manifest)
    with pytest.raises(CorpusError, match=CASE_ID):
        load_probe(probe)


@pytest.mark.parametrize('raw', ['{"schema_version":2,"datasets":[],"cases":[]}',
                                 '{"schema_version":true,"datasets":[],"cases":[]}',
                                 '{"schema_version":1,"schema_version":1,"datasets":[],"cases":[]}',
                                 '{"schema_version":NaN,"datasets":[],"cases":[]}', 'broken'])
def test_loader_rejects_unknown_or_ambiguous_schema(tmp_path, raw):
    path = tmp_path / 'manifest.json'
    path.write_text(raw, encoding='utf-8')
    with pytest.raises(CorpusError):
        load_case(CASE_ID, manifest_path=path)


@pytest.mark.parametrize('missing', ['input.npz', 'expected.npz', 'manifest.json', 'case-id'])
def test_missing_archive_never_writes_or_invokes_generator(probe, monkeypatch, missing):
    import builtins
    import io
    import os

    root, _, _, _ = probe
    if missing != 'case-id':
        (root / missing).unlink()
    before = snapshot(root)
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        assert name.split('.')[0] not in {'stock_indicators', 'pythonnet', 'clr', 'subprocess'}, name
        return original_import(name, *args, **kwargs)

    def guarded_open(original):
        def checked(file, mode='r', *args, **kwargs):
            assert not any(flag in mode for flag in 'wax+'), f'unexpected write: {file}'
            return original(file, mode, *args, **kwargs)
        return checked

    original_os_open = os.open

    def read_only_os_open(file, flags, *args, **kwargs):
        assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        return original_os_open(file, flags, *args, **kwargs)

    # Limit patches to the real loader call, not pytest's own reporting/cleanup.
    with monkeypatch.context() as patch:
        patch.setattr(builtins, '__import__', guarded_import)
        patch.setattr(builtins, 'open', guarded_open(builtins.open))
        patch.setattr(io, 'open', guarded_open(io.open))
        patch.setattr(os, 'open', read_only_os_open)
        with pytest.raises(CorpusError, match='absent-id' if missing == 'case-id' else CASE_ID):
            load_case('absent-id' if missing == 'case-id' else CASE_ID,
                      manifest_path=root / 'manifest.json')
    assert before == snapshot(root)


def test_loaded_case_does_not_hide_later_archive_corruption(probe):
    load_probe(probe)
    path = probe[0] / 'expected.npz'
    path.write_bytes(path.read_bytes() + b'corruption-after-successful-load')
    with pytest.raises(CorpusError, match=CASE_ID):
        load_probe(probe)


def test_original_tolerances_warmup_and_scales_remain_explicit():
    # Independently transcribed from original test_* assertions at a7aab18.
    # This inspects metadata only; it is not a full 362-case indicator run.
    manifest = json.loads((CORPUS / 'manifest.json').read_text())
    assert len({c['indicator'] for c in manifest['cases']}) == 25
    checked = set()
    for case in manifest['cases']:
        family = case['indicator']
        for p in case['comparison']:
            field = p['expected']
            if p['actual'] is None:
                continue  # retained archive outputs are not numerical comparisons
            atol = 1e-8
            if family in ('ADL', 'VWAP'):
                atol = 1e-6
            elif family in ('CCI', 'VWMA'):
                atol = 1e-9
            elif family == 'ADX' and field in ('pdi', 'mdi'):
                atol = 1e-5
            elif family == 'ParabolicSAR' and field == 'is_reversal':
                atol = 0.
            start = 0
            if family == 'ATR':
                start = 1 if field == 'tr' else 300
            elif family == 'ADX' and field in ('pdi', 'mdi'):
                start = 200
            elif family == 'Keltner' and field != 'center_line':
                start = 400
            elif family in ('Chandelier', 'Supertrend'):
                start = 500
            assert (p['atol'], p['rtol'], p['start'], p['stop'], p['nan'], p['time_shift'],
                    p['actual_scale']) == (atol, 0., start, None, 'exact', 0, 100 if family == 'ROC' else 1), case['id']
            checked.add(family)
    assert {'ATR', 'ADX', 'RSI', 'ParabolicSAR', 'CCI', 'BollingerBands'} <= checked
