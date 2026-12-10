"""Legacy-parsing boundaries and the real source guard run on disposable fixtures.

Expected values come from the explicit bytes written by the tests, never from
the function under test. No repository other than a disposable fixture is
modified, and no historical Git object is required beyond what an ordinary
develop clone already contains.
"""
import ast
import hashlib
from copy import deepcopy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.git_fixtures import add_commit, create_repo, git
from tools.testdata.inventory import inventory as build_inventory
from tools.testdata.prepare import assert_source, fetch_inputs, import_corpus
from tools.testdata.schema import CorpusError, validate_corpus
from .helpers import LEGACY_TEST_COMMIT, PROCESSING_COMMIT, digest, write_json
from .test_acquisition import http_boundary

ROOT = Path(__file__).resolve().parents[2]


def snapshot(root):
    return {str(path.relative_to(root)): (digest(path), path.stat().st_mtime_ns)
            for path in Path(root).rglob('*') if path.is_file()}


LEGACY_ALPHA = '''def test_alpha():
    indicators = lti.Indicators('binance', '2022-01-01', '2022-01-01')
    ohlcv = indicators.OHLCV('btcusdt', '1h')
    actual = indicators.MA(ohlcv, period=2, ma_type='ema')
    reference = get_ref_values('get_ema', ohlcv, 'ema', 2)
    compare_with_nan(actual.ma, reference.ema)
'''
LEGACY_BETA = '''def test_beta(a_timeframe_short):
    indicators = lti.Indicators('binance', '2022-01-01', '2022-01-02')
    ohlcv = indicators.OHLCV('ethusdt', '1h')
    actual = indicators.SMA(ohlcv, period=3)
    reference = get_ref_values('get_sma', ohlcv, 'sma', 3)
    compare_with_nan(actual.sma, reference.sma)
'''
LEGACY_CONFTEST = '''def ohlcv_set(files, timeframe, symbol, date_start):
    return files, timeframe, symbol, date_start


pytest_marks = [
    ohlcv_set(['BTCUSDT-1h-2022-01-01.zip'], '1h', 'btcusdt', '2022-01-01'),
    ohlcv_set(['ETHUSDT-1h-2022-01-01.zip', 'ETHUSDT-1h-2022-01-02.zip'], '1h', 'ethusdt', '2022-01-01'),
]
'''
LEGACY_FILES = {'tests/test_alpha.py': LEGACY_ALPHA, 'tests/test_beta.py': LEGACY_BETA,
                'tests/conftest.py': LEGACY_CONFTEST}


@pytest.fixture
def legacy_repo(tmp_path):
    """A committed synthetic legacy tree; the working copy may then be damaged freely."""
    root = tmp_path / 'legacy-source'
    commit = create_repo(root, LEGACY_FILES)
    return root, commit


@pytest.fixture
def pinned_legacy(monkeypatch):
    def pin(sha):
        import tools.testdata.inventory as module
        monkeypatch.setattr(module, 'BASE_COMMIT', sha)
    return pin


def test_inventory_reads_committed_legacy_sources_never_the_working_tree(legacy_repo, pinned_legacy, tmp_path):
    root, commit = legacy_repo
    pinned_legacy(commit)
    # The current working copy is deliberately invalid Python; inventory must
    # read the committed objects and never parse or import the damaged files.
    (root / 'tests/test_alpha.py').write_text('This is not executable Python; use legacy Git objects.')
    (root / 'tests/test_migrated.py').write_text('This is not executable Python; never collected.')
    archive = tmp_path / 'empty-archive'
    archive.mkdir()
    result = build_inventory(archive, root)
    expected = {}
    for relative, source in LEGACY_FILES.items():
        raw = source.encode()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.FunctionDef) and node.name.startswith('test_'):
                expected[f'{relative}::{node.name}@{node.lineno}'] = hashlib.sha256(raw).hexdigest()
    assert expected
    assert result['source_commit'] == commit
    assert {t['node']: t['source_sha256'] for t in result['tests']} == expected
    assert all(t['status'] == 'preserved' for t in result['tests'])
    domains = result['fixture_domains']['ohlcv_set']
    assert [d['symbol'] for d in domains] == ['btcusdt', 'ethusdt']
    assert (root / 'tests/test_migrated.py').read_text().startswith('This is not executable Python')


@pytest.fixture
def source_repo(tmp_path):
    """Two explicit source commits; the first one is used as the local processing pin."""
    root = tmp_path / 'source-checkout'
    first = create_repo(root, {'src/live_trading_indicators/__init__.py': 'MARKER = 1\n',
                               'src/live_trading_indicators/config.py': 'VALUE = 1\n'})
    second = add_commit(root, {'README.md': 'later, source unchanged\n'})
    assert git(root, 'rev-parse', 'HEAD:src') == git(root, 'rev-parse', first + ':src')
    return root, first, second


def test_real_source_guard_accepts_the_matching_snapshot(source_repo, monkeypatch):
    root, pin, _ = source_repo
    import tools.testdata.prepare as prepare
    monkeypatch.setattr(prepare, 'PINNED_PROCESSING_COMMIT', pin)
    assert_source(root)


@pytest.mark.parametrize('damage', ['tracked-dirty', 'untracked', 'committed-foreign'])
def test_real_foreign_or_dirty_source_is_rejected(source_repo, monkeypatch, damage):
    root, pin, _ = source_repo
    import tools.testdata.prepare as prepare
    monkeypatch.setattr(prepare, 'PINNED_PROCESSING_COMMIT', pin)
    if damage == 'untracked':
        (root / 'src/untracked_foreign.py').write_text('# not accepted source\n')
    elif damage == 'committed-foreign':
        add_commit(root, {'src/live_trading_indicators/__init__.py': 'MARKER = 999\n'})
        assert git(root, 'status', '--porcelain', '--', 'src') == ''
    else:
        path = root / 'src/live_trading_indicators/__init__.py'
        path.write_text(path.read_text() + '\n# foreign processing implementation\n')
    with pytest.raises(CorpusError, match='acquire'):
        assert_source(root)


def test_missing_processing_pin_object_is_a_refusal_not_a_crash(source_repo, monkeypatch):
    root, _, head = source_repo
    import tools.testdata.prepare as prepare
    missing = git(root, 'hash-object', '-w', '--stdin', input_bytes=b'blob, not a commit\n')
    for absent in (missing, '0' * 40):
        monkeypatch.setattr(prepare, 'PINNED_PROCESSING_COMMIT', absent)
        with pytest.raises(CorpusError, match='cannot resolve processing pin ' + absent):
            assert_source(root)


def test_current_import_from_another_checkout_is_rejected(tmp_path):
    # Even an importable package is the wrong checkout when the imported module
    # comes from another tree while --source-root names the pinned repository.
    fixture = tmp_path / 'other-checkout'
    create_repo(fixture, {'src/live_trading_indicators/__init__.py': "MARKER = 'foreign checkout'\n",
                          'src/live_trading_indicators/config.py': 'def get_home_folder():\n    return ""\n'})
    code = '''
import sys
sys.path.insert(0, sys.argv[1])
import live_trading_indicators as lti
import tools.testdata.prepare as prepare
from tools.testdata.prepare import isolated_lti
from tools.testdata.schema import CorpusError
from pathlib import Path
assert Path(lti.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve())
prepare.PINNED_PROCESSING_COMMIT = sys.argv[4]
try:
    with isolated_lti(Path(sys.argv[3]), Path(sys.argv[2])):
        raise AssertionError('foreign checkout import was accepted')
except CorpusError as exc:
    assert 'import is outside pinned source' in str(exc), str(exc)
    print('different-checkout import rejected')
'''
    head = git(ROOT, 'rev-parse', 'HEAD')
    result = subprocess.run([sys.executable, '-B', '-c', code, str(fixture / 'src'),
                             str(ROOT), str(tmp_path / 'cache'), head], cwd=ROOT,
                            env=_child_env(), capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'different-checkout import rejected' in result.stdout


def _child_env():
    env = dict(os.environ)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PYTHONPATH'] = os.pathsep.join(str(p) for p in sys.path if p)
    return env


def test_bad_source_fails_before_output_or_cache_creation(import_material, tmp_path, monkeypatch):
    _, _, inventory, _, _ = import_material
    root = tmp_path / 'dirty-source'
    pin = create_repo(root, {'src/live_trading_indicators/__init__.py': 'MARKER = 1\n'})
    (root / 'src/dirty.py').write_text('# untracked source\n')
    import tools.testdata.prepare as prepare
    monkeypatch.setattr(prepare, 'PINNED_PROCESSING_COMMIT', pin)
    output, cache = tmp_path / 'out', tmp_path / 'cache'
    with pytest.raises(CorpusError, match='dirty'):
        fetch_inputs(inventory, output, cache, root)
    assert not output.exists() and not cache.exists()


def test_current_fetch_isolates_real_lti_before_output_or_cache_creation(import_material, tmp_path):
    # The current HEAD is not the frozen processing pin (or, on a squashed
    # checkout, the pin object is absent); either way the shipped guard must
    # refuse before any output, cache or HTTP work.
    _, _, inventory, _, _ = import_material
    output, cache = tmp_path / 'out', tmp_path / 'cache'
    with pytest.raises(CorpusError, match='acquire: .*processing pin'):
        fetch_inputs(inventory, output, cache, ROOT)
    assert not output.exists() and not cache.exists()


# Check both directions of mixed metadata, both-legacy, and unrelated/missing
# pins. Unbound legacy records are not silently admitted to a current batch.
BAD_PINS = [
    (LEGACY_TEST_COMMIT, LEGACY_TEST_COMMIT),
    (PROCESSING_COMMIT, LEGACY_TEST_COMMIT),
    (LEGACY_TEST_COMMIT, PROCESSING_COMMIT),
    ('0' * 40, PROCESSING_COMMIT),
    (PROCESSING_COMMIT, '0' * 40),
    (None, PROCESSING_COMMIT),
    (PROCESSING_COMMIT, None),
]


@pytest.mark.parametrize('pin', [PROCESSING_COMMIT, '0' * 40])
@pytest.mark.parametrize('operation', ['import', 'acquire'])
def test_inventory_pin_must_stay_legacy_before_preparation_writes(
        import_material, tmp_path, http_boundary, pin, operation):
    archive, index_path, inventory, _, _ = import_material
    inventory['source_commit'] = pin
    before = snapshot(tmp_path)
    output, cache, report = tmp_path / 'out', tmp_path / 'cache', tmp_path / 'report.json'
    with pytest.raises(CorpusError):
        if operation == 'import':
            import_corpus(inventory, archive, index_path, output, report)
        else:
            fetch_inputs(inventory, output, cache, ROOT)
    assert http_boundary == [] and snapshot(tmp_path) == before
    assert not output.exists() and not cache.exists() and not report.exists()


@pytest.mark.parametrize('index_pin,dataset_pin', BAD_PINS)
@pytest.mark.parametrize('operation', ['import', 'resume'])
def test_current_preparation_rejects_old_mixed_or_missing_pins_before_writes(
        import_material, tmp_path, http_boundary, index_pin, dataset_pin, operation):
    archive, index_path, inventory, index, _ = import_material
    for record, pin in ((index, index_pin), (index['datasets'][0], dataset_pin)):
        if pin is None:
            del record['lti_commit']
        else:
            record['lti_commit'] = pin
    write_json(index_path, index)
    before = snapshot(tmp_path)
    output, report, cache = tmp_path / 'result', tmp_path / 'report.json', tmp_path / 'cache'
    with pytest.raises(CorpusError):
        if operation == 'import':
            import_corpus(inventory, archive, index_path, output, report)
        else:
            # Every requested filename is already bound: old metadata must be
            # rejected before the normal resume shortcut can skip acquisition.
            fetch_inputs(inventory, index_path.parent, cache, ROOT, resume=True)
    assert http_boundary == []
    assert snapshot(tmp_path) == before
    assert not output.exists() and not report.exists() and not cache.exists()


@pytest.mark.parametrize('operation', ['import', 'resume'])
def test_unused_legacy_dataset_cannot_hide_in_current_batch(import_material, tmp_path, http_boundary, operation):
    archive, index_path, inventory, index, _ = import_material
    legacy = deepcopy(index['datasets'][0])
    legacy.update(id='unbound-legacy', lti_commit=LEGACY_TEST_COMMIT)
    index['datasets'].append(legacy)
    write_json(index_path, index)
    before = snapshot(tmp_path)
    with pytest.raises(CorpusError):
        if operation == 'import':
            import_corpus(inventory, archive, index_path, tmp_path / 'out', tmp_path / 'report.json')
        else:
            fetch_inputs(inventory, index_path.parent, tmp_path / 'cache', ROOT, resume=True)
    assert http_boundary == [] and snapshot(tmp_path) == before
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'cache').exists()


@pytest.mark.parametrize('pin', [LEGACY_TEST_COMMIT, PROCESSING_COMMIT, '0' * 40])
def test_general_schema_validation_does_not_impose_current_preparation_pin(synthetic_corpus, pin):
    root, manifest, _, _ = synthetic_corpus
    manifest['datasets'][0]['lti_commit'] = pin
    write_json(root / 'manifest.json', manifest)
    before = snapshot(root)
    assert validate_corpus(root / 'manifest.json') == {'datasets': 1, 'cases': 1}
    assert snapshot(root) == before


def test_new_acquire_import_resume_preserves_pinned_head_metadata(import_material, pinned_to_head, tmp_path,
                                                                  http_boundary):
    archive, _, inventory, _, _ = import_material
    # Different request spelling produces identical OHLCV bytes, not identical
    # request metadata. Original provenance remains the legacy test snapshot.
    inventory['files'][1]['candidates'][0]['symbol'] = 'BTCUSDT'
    assert inventory['source_commit'] == LEGACY_TEST_COMMIT
    before = deepcopy(inventory)
    output, cache = tmp_path / 'out', tmp_path / 'cache'
    result = fetch_inputs(inventory, output, cache, ROOT)
    assert result['unresolved'] == [] and result['lti_commit'] == pinned_to_head
    assert {d['lti_commit'] for d in result['datasets']} == {pinned_to_head}
    assert len(result['datasets']) == 2 and len({d['path'] for d in result['datasets']}) == 1
    records = {d['id']: d for d in result['datasets']}
    policy = {'restore_empty_bars': True, 'max_empty_bars_fraction': 1,
              'max_empty_bars_consecutive': -1, 'endpoints_required': False,
              'with_incomplete_bar': False}
    for entry in inventory['files']:
        candidate = entry['candidates'][0]
        record = records[result['bindings'][entry['filename']]]
        for key in ('source', 'symbol', 'timeframe', 'requested_range'):
            assert record[key] == candidate[key]
        assert {key: record['preprocessing'][key] for key in policy} == policy
        assert record['provenance'] == 'reconstructed' and record['acquired_at_utc']
    report = import_corpus(inventory, archive, output / 'index.json',
                           tmp_path / 'corpus', tmp_path / 'report.json')
    assert report['unresolved'] == [] and report['validation'] == {'datasets': 1, 'cases': 2}
    manifest = json.loads((tmp_path / 'corpus/manifest.json').read_text())
    assert {d['lti_commit'] for d in manifest['datasets']} == {pinned_to_head}
    assert all(c['generator_version'] is None for c in manifest['cases'])
    count, files = len(http_boundary), snapshot(output)
    resumed = fetch_inputs(inventory, output, cache, ROOT, resume=True)
    assert resumed == result and len(http_boundary) == count
    # Rewriting index.json unchanged is permissible; input NPZ bytes are not.
    assert {k: v for k, v in snapshot(output).items() if k.endswith('.npz')} == {
        k: v for k, v in files.items() if k.endswith('.npz')}
    assert inventory == before
