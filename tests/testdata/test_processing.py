"""Legacy test provenance and current processing are independent boundaries."""
import ast
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools.testdata.inventory import inventory as build_inventory
from tools.testdata.prepare import assert_source, fetch_inputs, import_corpus
from tools.testdata.schema import CorpusError, validate_corpus
from .helpers import LEGACY_TEST_COMMIT, PROCESSING_COMMIT, digest, write_json
from .test_acquisition import http_boundary
from .test_offline import GUARD, child_environment

ROOT = Path(__file__).resolve().parents[2]


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def snapshot(root):
    return {str(path.relative_to(root)): (digest(path), path.stat().st_mtime_ns)
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def source_checkout(tmp_path):
    """Real src/index/HEAD and legacy objects; no changes to an agent checkout."""
    root = tmp_path / 'source'
    subprocess.run(['git', 'clone', '--shared', '--no-checkout', '--quiet', str(ROOT), str(root)],
                   check=True, capture_output=True, text=True)
    git(root, 'checkout', 'HEAD', '--', 'src')
    assert git(root, 'rev-parse', 'HEAD:src') == git(ROOT, 'rev-parse', PROCESSING_COMMIT + ':src')
    assert git(root, 'status', '--porcelain', '--', 'src') == ''
    return root


def test_inventory_reads_all_legacy_git_objects_after_test_migration(source_checkout, tmp_path):
    archive = tmp_path / 'empty-archive'
    archive.mkdir()
    # The temporary working tree has no legacy tests at all. A current migrated
    # file is deliberately invalid Python; inventory must never parse/import it.
    migrated = source_checkout / 'tests/core/test_migrated.py'
    migrated.parent.mkdir(parents=True)
    migrated.write_text('This is not executable Python; use legacy Git objects.')
    result = build_inventory(archive, source_checkout)
    paths = [p for p in git(source_checkout, 'ls-tree', '-r', '--name-only',
                           LEGACY_TEST_COMMIT, '--', 'tests').splitlines()
             if Path(p).name.startswith('test_') and p.endswith('.py')]
    expected = {}
    for path in paths:
        source = git(source_checkout, 'show', LEGACY_TEST_COMMIT + ':' + path)
        # git() strips final newlines, so get the original bytes for the digest.
        raw = subprocess.check_output(['git', '-C', str(source_checkout), 'show',
                                       LEGACY_TEST_COMMIT + ':' + path])
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.FunctionDef) and node.name.startswith('test_'):
                expected[f'{path}::{node.name}@{node.lineno}'] = hashlib.sha256(raw).hexdigest()
    assert len(paths) == 50 and len(expected) == 124
    assert result['source_commit'] == LEGACY_TEST_COMMIT
    assert {t['node']: t['source_sha256'] for t in result['tests']} == expected
    assert len(result['tests']) == 124
    assert not (source_checkout / 'tests/test_ADL.py').exists()
    assert migrated.read_text() == 'This is not executable Python; use legacy Git objects.'


def test_accepted_processing_tree_is_allowed_despite_integration_head():
    assert git(ROOT, 'rev-parse', 'HEAD:src') == git(ROOT, 'rev-parse', PROCESSING_COMMIT + ':src')
    assert git(ROOT, 'rev-parse', 'HEAD') != PROCESSING_COMMIT
    assert_source(ROOT)


@pytest.mark.parametrize('damage', ['tracked-dirty', 'untracked', 'committed-foreign', 'committed-legacy'])
def test_real_foreign_or_dirty_source_is_rejected(source_checkout, damage):
    if damage == 'untracked':
        (source_checkout / 'src/untracked_processing.py').write_text('# not accepted source\n')
    elif damage == 'committed-legacy':
        git(source_checkout, 'checkout', LEGACY_TEST_COMMIT, '--', 'src')
        git(source_checkout, '-c', 'user.name=Test Fixture', '-c', 'user.email=fixture@example.invalid',
            'commit', '--quiet', '-m', 'Synthetic historical source')
        assert git(source_checkout, 'rev-parse', 'HEAD:src') == git(ROOT, 'rev-parse', LEGACY_TEST_COMMIT + ':src')
        assert git(source_checkout, 'status', '--porcelain', '--', 'src') == ''
    else:
        path = source_checkout / 'src/live_trading_indicators/__init__.py'
        path.write_text(path.read_text() + '\n# foreign processing implementation\n')
        if damage == 'committed-foreign':
            git(source_checkout, 'add', 'src')
            git(source_checkout, '-c', 'user.name=Test Fixture', '-c', 'user.email=fixture@example.invalid',
                'commit', '--quiet', '-m', 'Synthetic foreign source')
            assert git(source_checkout, 'status', '--porcelain', '--', 'src') == ''
    with pytest.raises(CorpusError, match='acquire'):
        assert_source(source_checkout)


def test_current_import_from_another_checkout_is_rejected(source_checkout, tmp_path):
    # Even an identical accepted src tree is the wrong checkout when the
    # imported package comes from it but --source-root names ROOT.
    code = GUARD + '''
import sys
sys.path.insert(0, sys.argv[1])
import live_trading_indicators as lti
from tools.testdata.prepare import isolated_lti
from tools.testdata.schema import CorpusError
from pathlib import Path
assert Path(lti.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve())
try:
    with isolated_lti(Path(sys.argv[3]), Path(sys.argv[2])):
        raise AssertionError('foreign checkout import was accepted')
except CorpusError as exc:
    assert 'import' in str(exc).lower(), str(exc)
    print('different-checkout import rejected')
'''
    result = subprocess.run([sys.executable, '-B', '-c', code, str(source_checkout / 'src'),
                             str(ROOT), str(tmp_path / 'cache')], cwd=ROOT,
                            env=child_environment(), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'different-checkout import rejected' in result.stdout


def test_bad_source_fails_before_output_or_cache_creation(import_material, source_checkout, tmp_path):
    _, _, inventory, _, _ = import_material
    (source_checkout / 'src/dirty.py').write_text('# untracked source\n')
    output, cache = tmp_path / 'out', tmp_path / 'cache'
    with pytest.raises(CorpusError):
        fetch_inputs(inventory, output, cache, source_checkout)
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


@pytest.mark.parametrize('pin', [LEGACY_TEST_COMMIT, PROCESSING_COMMIT, 'a' * 40])
def test_general_schema_validation_does_not_impose_current_preparation_pin(synthetic_corpus, pin):
    root, manifest, _, _ = synthetic_corpus
    manifest['datasets'][0]['lti_commit'] = pin
    write_json(root / 'manifest.json', manifest)
    before = snapshot(root)
    assert validate_corpus(root / 'manifest.json') == {'datasets': 1, 'cases': 1}
    assert snapshot(root) == before


def test_new_acquire_import_resume_preserves_current_pin_and_request_metadata(
        import_material, tmp_path, http_boundary):
    archive, _, inventory, _, _ = import_material
    # Different request spelling produces identical OHLCV bytes, not identical
    # request metadata. Original provenance remains the legacy test snapshot.
    inventory['files'][1]['candidates'][0]['symbol'] = 'BTCUSDT'
    assert inventory['source_commit'] == LEGACY_TEST_COMMIT
    before = deepcopy(inventory)
    output, cache = tmp_path / 'out', tmp_path / 'cache'
    result = fetch_inputs(inventory, output, cache, ROOT)
    assert result['unresolved'] == [] and result['lti_commit'] == PROCESSING_COMMIT
    assert {d['lti_commit'] for d in result['datasets']} == {PROCESSING_COMMIT}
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
    assert {d['lti_commit'] for d in manifest['datasets']} == {PROCESSING_COMMIT}
    assert all(c['generator_version'] is None for c in manifest['cases'])
    count, files = len(http_boundary), snapshot(output)
    resumed = fetch_inputs(inventory, output, cache, ROOT, resume=True)
    assert resumed == result and len(http_boundary) == count
    # Rewriting index.json unchanged is permissible; input NPZ bytes are not.
    assert {k: v for k, v in snapshot(output).items() if k.endswith('.npz')} == {
        k: v for k, v in files.items() if k.endswith('.npz')}
    assert inventory == before
