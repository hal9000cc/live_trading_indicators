"""Static Git input is the boundary; all parser/matcher/import logic stays real."""
import importlib
import pickle

import numpy as np
import pytest

from .helpers import LEGACY_TEST_COMMIT, digest

module = importlib.import_module('tools.testdata.inventory')


def original_source(period=2, name='one'):
    return f'''def test_{name}():
    indicators = lti.Indicators('binance', '2022-01-01', '2022-01-01')
    ohlcv = indicators.OHLCV('btcusdt', '1h')
    actual = indicators.MA(ohlcv, period={period}, ma_type='ema')
    reference = get_ref_values('get_ema', ohlcv, 'ema', 2)
    compare_with_nan(actual.ma, reference.ema)
'''


@pytest.fixture
def git_archive(tmp_path, monkeypatch):
    archive = tmp_path / 'archive'
    archive.mkdir()
    filename = 'get_ema-btcusdt-1h-2022-01-01-2022-01-012.test_dat'
    (archive / filename).write_bytes(pickle.dumps({'ema': np.arange(24, dtype=np.float64)}, protocol=4))
    source = {'tests/test_example.py': original_source(), 'tests/conftest.py': ''}

    def git_read(argv, **kwargs):
        assert argv[:2] == ['git', '-C']
        if argv[3] == 'ls-tree':
            assert LEGACY_TEST_COMMIT in argv
            result = '\n'.join(source)
        else:
            assert argv[3] == 'show'
            commit, path = argv[4].split(':', 1)
            assert commit == LEGACY_TEST_COMMIT
            result = source[path]
        return result if kwargs.get('text') else result.encode()

    monkeypatch.setattr(module.subprocess, 'check_output', git_read)
    return archive, filename, source


def test_exact_key_keeps_typed_parameters_provenance_and_policy(git_archive, tmp_path):
    archive, name, source = git_archive
    source['tests/test_example.py'] += '\nraise RuntimeError("must never import original tests")\n'
    result = module.inventory(archive, tmp_path)
    entry = result['files'][0]
    assert entry['filename'] == name and entry['sha256'] == digest(archive / name)
    assert entry['generator_version'] is None and entry['status'] == 'matched'
    candidate = entry['candidates'][0]
    assert candidate['parameters'] == {'period': 2, 'ma_type': 'ema'}
    assert candidate['comparison'][0]['atol'] == 1e-8
    assert candidate['comparison'][0]['rtol'] == 0
    assert candidate['source_nodes'] == ['tests/test_example.py::test_one@1']
    assert result['tests'][0]['categories'] == ['indicators']


def test_old_key_collision_is_unresolved_instead_of_guessed(git_archive, tmp_path):
    archive, _, source = git_archive
    # Same archived argument string, different public indicator parameters.
    source['tests/test_example.py'] += original_source(period=20, name='two')
    entry = module.inventory(archive, tmp_path)['files'][0]
    assert entry['status'] == 'unresolved'
    assert entry['reason'] == 'Ambiguous legacy key'
    assert len(entry['candidates']) == 2


def test_repeated_identical_call_keeps_both_test_nodes(git_archive, tmp_path):
    archive, _, source = git_archive
    source['tests/test_example.py'] += original_source(name='two')
    entry = module.inventory(archive, tmp_path)['files'][0]
    assert entry['status'] == 'matched'
    assert len(entry['candidates']) == 1
    assert len(entry['candidates'][0]['source_nodes']) == 2


@pytest.mark.parametrize('damage', ['no_exact_key', 'wrong_fields', 'wrong_length'])
def test_unmatched_archives_keep_explicit_reason(git_archive, tmp_path, damage):
    archive, name, source = git_archive
    if damage == 'no_exact_key':
        source['tests/test_example.py'] = original_source().replace("'btcusdt'", "'ethusdt'")
    else:
        values = {'other' if damage == 'wrong_fields' else 'ema': np.ones(23 if damage == 'wrong_length' else 24)}
        (archive / name).write_bytes(pickle.dumps(values, protocol=4))
    entry = module.inventory(archive, tmp_path)['files'][0]
    assert entry['status'] == 'unresolved'
    assert entry['reason'] == {'no_exact_key': 'No exact static test key',
                               'wrong_fields': 'Legacy fields differ from source test',
                               'wrong_length': 'Length differs from full requested time grid'}[damage]


def test_zip_is_classified_and_never_rewritten(git_archive, tmp_path):
    archive, _, _ = git_archive
    path = archive / 'source.zip'
    path.write_bytes(b'opaque original source archive')
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in archive.iterdir()}
    result = module.inventory(archive, tmp_path)
    entry = next(f for f in result['files'] if f['filename'] == path.name)
    assert entry['kind'] == 'ohlcv_source_archive' and entry['status'] == 'retained-original'
    assert before == {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in archive.iterdir()}
