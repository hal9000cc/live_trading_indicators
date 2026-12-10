"""Synthetic schema-v1 fixtures; no external archive or network is needed."""
from copy import deepcopy
import pickle
from pathlib import Path
import subprocess

import numpy as np
import pytest

from .helpers import LEGACY_TEST_COMMIT, PROCESSING_COMMIT, comparison, dataset, digest, input_arrays, write_json

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def pinned_to_head(monkeypatch):
    """Let the current clean checkout play the frozen processing-pin role for one test.

    Only the test-side context shifts; the shipped constant and every real Git
    comparison inside the preparation tool stay active.
    """
    import tools.testdata.prepare as prepare
    head = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
    assert subprocess.check_output(['git', '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=all',
                                    '--', 'src'], text=True) == ''
    monkeypatch.setattr(prepare, 'PINNED_PROCESSING_COMMIT', head)
    return head


@pytest.fixture
def synthetic_corpus(tmp_path):
    root = tmp_path / 'corpus'
    root.mkdir()
    inputs = input_arrays()
    expected = {'value': np.resize(np.array([np.nan, -0., 0., 1.25, -2.5, 1e100]), 24),
                'is_reversal': np.resize(np.array([np.nan, 0., 1.]), 24),
                'point_type': np.resize(np.array([0, 1, -1], dtype=np.int8), 24)}
    np.savez_compressed(root / 'input.npz', **inputs)
    np.savez_compressed(root / 'expected.npz', **expected)
    case = {'id': 'synthetic-case', 'dataset_id': 'shared', 'indicator': 'Example',
            'parameters': {'period': 2, 'enabled': True, 'method': 'ema', 'optional': None},
            'expected_path': 'expected.npz', 'expected_sha256': digest(root / 'expected.npz'),
            'legacy_filename': 'synthetic.test_dat', 'legacy_sha256': 'a' * 64,
            'generator_version': None,
            'outputs': [{'name': 'value', 'dtype': 'float64', 'kind': 'number'},
                        {'name': 'is_reversal', 'dtype': 'float64', 'kind': 'nullable_bool'},
                        {'name': 'point_type', 'dtype': 'int8', 'kind': 'category',
                         'categories': {'0': None, '1': 'H', '-1': 'L'}}],
            'comparison': [comparison(k) for k in expected], 'purpose': 'Independent schema example'}
    manifest = {'schema_version': 1, 'datasets': [dataset(root / 'input.npz')], 'cases': [case]}
    write_json(root / 'manifest.json', manifest)
    return root, manifest, inputs, expected


@pytest.fixture
def import_material(tmp_path):
    archive, acquired = tmp_path / 'archive', tmp_path / 'acquired'
    archive.mkdir()
    acquired.mkdir()
    np.savez_compressed(acquired / 'input.npz', **input_arrays())
    data = dataset(acquired / 'input.npz')
    values = {'value': np.resize(np.array([np.nan, -0., 0., 1.25]), 24),
              'is_reversal': np.resize(np.array([np.nan, 0., 1.]), 24),
              'point_type': np.resize(np.array([None, 'H', 'L'], dtype=object), 24)}
    files, bindings = [], {}
    for index in range(2):
        name = f'get_example-btcusdt-1h-2022-01-01-2022-01-01{index}.test_dat'
        (archive / name).write_bytes(pickle.dumps(values, protocol=4))
        files.append({'filename': name, 'sha256': digest(archive / name), 'kind': 'expected',
                      'status': 'matched', 'rows': 24, 'candidates': [{
                          'source': 'binance', 'symbol': 'btcusdt', 'timeframe': '1h',
                          'requested_range': ['2022-01-01', '2022-01-01'],
                          'indicator': 'Example', 'parameters': {'period': index},
                          'outputs': list(values), 'comparison': [comparison(k) for k in values],
                          'source_nodes': [f'tests/test_example.py::test_example_{index}@1']} ]})
        bindings[name] = data['id']
    inventory = {'source_commit': LEGACY_TEST_COMMIT, 'files': files}
    index = {'lti_commit': PROCESSING_COMMIT, 'datasets': [data], 'bindings': bindings, 'unresolved': []}
    index_path = acquired / 'index.json'
    write_json(index_path, index)
    return archive, index_path, deepcopy(inventory), index, values
