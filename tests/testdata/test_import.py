from copy import deepcopy
import json
import pickle

import numpy as np
import pytest

from tools.testdata.legacy import encode_outputs, read_legacy, verify_import
from tools.testdata.prepare import import_corpus
from tools.testdata.schema import CorpusError, validate_corpus
from .helpers import digest, write_json


def assert_preserved(original, actual):
    assert set(original) == set(actual)
    for name, value in original.items():
        encoded = actual[name]
        assert value.shape == encoded.shape
        if name == 'point_type':
            assert encoded.dtype == np.dtype('int8')
            assert value.tolist() == [{0: None, 1: 'H', -1: 'L'}[int(v)] for v in encoded]
        else:
            assert encoded.dtype == value.dtype == np.dtype('float64')
            assert np.array_equal(np.isnan(value), np.isnan(encoded))
            valid = ~np.isnan(value)
            assert np.array_equal(value.view(np.uint64)[valid], encoded.view(np.uint64)[valid])


def test_import_preserves_bits_masks_categories_and_shared_input(import_material, tmp_path):
    archive, index_path, inventory, _, values = import_material
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in archive.iterdir()}
    output = tmp_path / 'result'
    report = import_corpus(inventory, archive, index_path, output, tmp_path / 'report.json')
    manifest = json.loads((output / 'manifest.json').read_text())
    assert len(report['imported']) == 2 and report['unresolved'] == []
    assert report['originals_unchanged'] is True
    assert validate_corpus(output / 'manifest.json') == {'datasets': 1, 'cases': 2}
    assert len(list((output / 'inputs').glob('*.npz'))) == 1
    for case in manifest['cases']:
        assert case['generator_version'] is None
        assert case['legacy_sha256'] == digest(archive / case['legacy_filename'])
        with np.load(output / case['expected_path'], allow_pickle=False) as actual:
            assert_preserved(values, actual)
    assert before == {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in archive.iterdir()}


def test_import_deduplicates_content_from_different_acquisition_ids(import_material, tmp_path):
    archive, index_path, inventory, index, _ = import_material
    other = deepcopy(index['datasets'][0])
    other.update(id='other', path='other.npz')
    (index_path.parent / 'other.npz').write_bytes((index_path.parent / 'input.npz').read_bytes())
    index['datasets'].append(other)
    index['bindings'][inventory['files'][1]['filename']] = 'other'
    write_json(index_path, index)
    output = tmp_path / 'result'
    import_corpus(inventory, archive, index_path, output, tmp_path / 'report.json')
    assert validate_corpus(output / 'manifest.json') == {'datasets': 1, 'cases': 2}


@pytest.mark.parametrize('unresolved', ['no_binding', 'ambiguous'])
def test_incomplete_pair_retains_expected_without_claiming_coverage(import_material, tmp_path, unresolved):
    archive, index_path, inventory, index, values = import_material
    entry = inventory['files'][0]
    if unresolved == 'no_binding':
        del index['bindings'][entry['filename']]
        index['unresolved'].append({'legacy_filename': entry['filename'], 'reason': 'TimeoutError: fixture'})
    else:
        entry.update(status='unresolved', reason='Ambiguous legacy key')
    write_json(index_path, index)
    output = tmp_path / 'result'
    report = import_corpus(inventory, archive, index_path, output, tmp_path / 'report.json')
    assert len(report['imported']) == 1
    assert len(report['unresolved']) == 1
    assert report['unresolved'][0]['legacy_filename'] == entry['filename']
    assert len(list((output / 'expected').glob('*.npz'))) == 2
    for path in (output / 'expected').glob('*.npz'):
        with np.load(path, allow_pickle=False) as data:
            assert_preserved(values, data)
    manifest = json.loads((output / 'manifest.json').read_text())
    assert {c['legacy_filename'] for c in manifest['cases']} == {inventory['files'][1]['filename']}


@pytest.mark.parametrize('damage', ['archive_hash', 'input_hash', 'binding', 'request', 'length'])
def test_import_rejects_invalid_pair(import_material, tmp_path, damage):
    archive, index_path, inventory, index, _ = import_material
    name = inventory['files'][0]['filename']
    if damage == 'archive_hash':
        (archive / name).write_bytes(b'changed')
    elif damage == 'input_hash':
        index['datasets'][0]['sha256'] = '0' * 64
    elif damage == 'binding':
        index['bindings'][name] = 'missing-id'
    elif damage == 'request':
        inventory['files'][0]['candidates'][0]['symbol'] = 'ethusdt'
    else:
        values = pickle.loads((archive / name).read_bytes())
        (archive / name).write_bytes(pickle.dumps({k: v[:-1] for k, v in values.items()}, protocol=4))
        inventory['files'][0]['sha256'] = digest(archive / name)
    write_json(index_path, index)
    # Import-derived IDs include the legacy digest; errors must identify that case or its legacy name.
    case_id = 'legacy-' + inventory['files'][0]['sha256'][:16]
    with pytest.raises(CorpusError) as error:
        import_corpus(inventory, archive, index_path, tmp_path / 'result', tmp_path / 'report.json')
    assert name in str(error.value) or case_id in str(error.value)


@pytest.mark.parametrize('unsafe', ['../escape.test_dat', '/absolute.test_dat'])
def test_import_rejects_unsafe_legacy_filename(import_material, tmp_path, unsafe):
    archive, index_path, inventory, _, _ = import_material
    inventory['files'][0]['filename'] = unsafe
    with pytest.raises(CorpusError, match='filename must be basename'):
        import_corpus(inventory, archive, index_path, tmp_path / 'result', tmp_path / 'report.json')


def test_import_never_writes_outside_output_for_unsafe_dataset_id(import_material, tmp_path):
    archive, index_path, inventory, index, _ = import_material
    unsafe = '../../escaped'
    index['datasets'][0]['id'] = unsafe
    index['bindings'] = {key: unsafe for key in index['bindings']}
    write_json(index_path, index)
    with pytest.raises(CorpusError):
        import_corpus(inventory, archive, index_path, tmp_path / 'result', tmp_path / 'report.json')
    assert not (tmp_path / 'escaped.npz').exists(), 'Importer wrote outside its output before rejecting traversal'


def test_import_refuses_to_mix_with_existing_output(import_material, tmp_path):
    archive, index_path, inventory, _, _ = import_material
    output = tmp_path / 'existing'
    output.mkdir()
    sentinel = output / 'keep'
    sentinel.write_bytes(b'untouched')
    with pytest.raises((CorpusError, FileExistsError)):
        import_corpus(inventory, archive, index_path, output, tmp_path / 'report.json')
    assert sentinel.read_bytes() == b'untouched'


def test_legacy_roundtrip_uses_independent_bit_oracle(tmp_path):
    # Include signed zeros, subnormal numbers, extremes, NaN and infinity.
    values = {'value': np.array([np.nan, -0., 0., np.nextafter(0., 1.), -1e300, np.inf]),
              'is_reversal': np.array([np.nan, 0., 1., np.nan, 0., 1.]),
              'point_type': np.array([None, 'H', 'L', 'H', None, 'L'], dtype=object)}
    path = tmp_path / 'trusted.test_dat'
    path.write_bytes(pickle.dumps(values, protocol=4))
    decoded = read_legacy(path, 'roundtrip')
    arrays, outputs = encode_outputs(decoded, 'roundtrip')
    np.savez_compressed(tmp_path / 'saved.npz', **arrays)
    with np.load(tmp_path / 'saved.npz', allow_pickle=False) as saved:
        assert_preserved(values, saved)
    assert {o['name']: o['kind'] for o in outputs} == {
        'value': 'number', 'is_reversal': 'nullable_bool', 'point_type': 'category'}
    arrays['value'][1] = 0.0  # A numeric equality check alone would miss this bit change.
    with pytest.raises(CorpusError, match='roundtrip'):
        verify_import(values, arrays, 'roundtrip')


@pytest.mark.parametrize('bad', [np.array([1], dtype=np.float32), np.array([2.], dtype=np.float64)])
def test_unsupported_dtype_or_nullable_bool_is_not_coerced(bad):
    with pytest.raises(CorpusError, match='bad-flag'):
        encode_outputs({'is_reversal': bad}, 'bad-flag')


@pytest.mark.parametrize('value', ['X', '', 0, False, np.nan])
def test_unknown_category_is_rejected(value):
    with pytest.raises(CorpusError, match='bad-category'):
        encode_outputs({'point_type': np.array([None, value], dtype=object)}, 'bad-category')


@pytest.mark.parametrize('damage', ['trailing', 'mismatched_lengths', 'non_dict', 'unsafe_global'])
def test_legacy_reader_rejects_invalid_archives(tmp_path, damage):
    payload = {'value': np.ones(2)}
    if damage == 'mismatched_lengths':
        payload['another'] = np.ones(3)
    elif damage == 'non_dict':
        payload = [1, 2]
    elif damage == 'unsafe_global':
        payload = eval  # Referencing this global must be rejected, never called.
    path = tmp_path / 'bad.test_dat'
    path.write_bytes(pickle.dumps(payload, protocol=4) + (b'trailing' if damage == 'trailing' else b''))
    with pytest.raises(CorpusError, match='bad-archive'):
        read_legacy(path, 'bad-archive')


def test_import_never_overwrites_existing_external_file_via_dataset_id(import_material, tmp_path):
    archive, index_path, inventory, index, _ = import_material
    outside = tmp_path / 'existing.npz'
    outside.write_bytes(b'existing data outside corpus')
    index['datasets'][0]['id'] = '../../existing'
    index['bindings'] = {key: '../../existing' for key in index['bindings']}
    write_json(index_path, index)
    with pytest.raises(CorpusError):
        import_corpus(inventory, archive, index_path, tmp_path / 'result', tmp_path / 'report.json')
    assert outside.read_bytes() == b'existing data outside corpus', 'Importer overwrote an external file'


@pytest.mark.parametrize('missing_pair,expected_exit', [(False, 0), (True, 2)])
def test_import_cli_distinguishes_complete_from_unresolved(import_material, tmp_path, missing_pair, expected_exit):
    from tools.testdata.__main__ import main
    archive, index_path, inventory, index, _ = import_material
    if missing_pair:
        del index['bindings'][inventory['files'][0]['filename']]
        write_json(index_path, index)
    inventory_path = tmp_path / 'inventory.json'
    write_json(inventory_path, inventory)
    output, report = tmp_path / 'result', tmp_path / 'report.json'
    assert main(['import', '--inventory', str(inventory_path), '--archive', str(archive),
                 '--inputs-index', str(index_path), '--output', str(output), '--report', str(report)]) == expected_exit
    data = json.loads(report.read_text())
    assert len(data['unresolved']) == int(missing_pair)
