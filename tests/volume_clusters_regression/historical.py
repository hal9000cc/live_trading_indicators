"""Deterministic offline test slices. Never rewrites source identity or expectations.

The ordinary pytest path calls verify(), which rebuilds every accepted slice from the
inert historical source texts in historical-inputs.json and compares them byte to byte
against the slices and the provenance manifest, without any Git subprocess. Reading the
originals from historical Git objects, and the write/archive/fixture modes below, are a
deliberate maintainer command only: run with --write, --archive EXTERNAL_DIR,
--emit-fixture or --verify-git against a repository that actually holds those commits.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess

BASE = Path(__file__).resolve().parent
REPO = BASE.parents[1]
FIXTURE = BASE / 'historical-inputs.json'
SHA005 = '423440efec5c1f76edfc134cf280feae079bc675'
SHA014 = '9facb4213ddc4a612757af4e772013d077faaba0'
# Accepted TASK-014 keeps all supplied source rows exact while permitting
# the live API's restored tail outside that supplied closed interval.
SHA014_WINDOW = '46179ea8b9cb43b08c936c43d93ac2d6318a1313'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def select(text, names):
    lines = text.splitlines(keepends=True)
    parts = []
    found = set()
    for node in ast.parse(text).body:
        name = getattr(node, 'name', None)
        if isinstance(node, ast.Assign):
            name = next((t.id for t in node.targets if isinstance(t, ast.Name)), None)
        if name in names:
            start = min([node.lineno] + [d.lineno for d in getattr(node, 'decorator_list', [])])
            parts.append(''.join(lines[start-1:node.end_lineno]))
            found.add(name)
    assert found == set(names), (found, names)
    return '\n\n'.join(parts).rstrip() + '\n'


# dest, SHA, original path, selected top-level names (None=whole file), prefix, imports
RECIPES = [
    ('hist005/raw_source.py', SHA005, 'tests/support/source.py', None, '', {}),
    ('hist005/clock.py', SHA005, 'tests/support/clock.py', None, '', {}),
    ('hist005/data.py', SHA005, 'tests/scenarios/data.py', None, '', {}),
    ('hist005/assertions.py', SHA005, 'tests/scenarios/assertions.py', None, '',
     {'from support.source import': 'from .raw_source import'}),
    ('hist005/conftest.py', SHA005, 'tests/scenarios/conftest.py', None, '',
     {'from support.clock import': 'from .clock import', 'from support.source import': 'from .raw_source import'}),
    ('hist005/test_clusters.py', SHA005, 'tests/scenarios/test_clusters.py',
     ['test_clusters_multitimeframe', 'test_calendar_clusters'],
     'import numpy as np\nimport pytest\nfrom .assertions import assert_rows, assert_values\nfrom .data import SYMBOLS\n\n', {}),
    ('hist005/test_boundary.py', SHA005, 'tests/scenarios/test_independent_boundaries.py',
     ['assert_bars', 'test_two_bin_volume_peak_is_one_manual_price_per_bar'],
     'import numpy as np\nimport pytest\n\n', {}),
    ('hist014/helpers.py', SHA014, 'tests/library_regressions/helpers.py', None, '', {}),
    ('hist014/conftest.py', SHA014, 'tests/library_regressions/conftest.py', None, '', {}),
    ('hist014/test_short_clusters.py', SHA014_WINDOW, 'tests/library_regressions/test_short_clusters.py', None, '', {}),
    ('hist014/test_independent_controls.py', SHA014_WINDOW, 'tests/library_regressions/test_independent_controls.py',
     ['FIELDS', 'SOURCE', 'SYMBOL', 'HOUR', 'RawSource', 'live_pool', 'rows_of', 'columns',
      'CLUSTER_START', 'CLUSTER_NOW', 'CLUSTER_PRICE', 'cluster_input', 'assert_source_window', 'test_short_cluster_source',
      'assert_cluster_axis', 'assert_cluster_shape', 'assert_cluster_midpoint', 'test_short_clusters'],
     'import datetime as dt\nimport importlib\nimport sys\nfrom pathlib import Path\n'
     'from types import ModuleType, SimpleNamespace\nimport numpy as np\nimport pytest\n'
     'from live_trading_indicators import Indicators\n\n', {}),
]

RECIPE_KEYS = {(sha, path) for _, sha, path, _, _, _ in RECIPES}


def _adapt(raw, names, prefix, replacements):
    """Apply one accepted recipe: top-level AST selection, prefix and import rewrites."""
    text = raw.decode()
    adapted = prefix + (select(text, names) if names is not None else text)
    for old, new in replacements.items():
        assert old in adapted
        adapted = adapted.replace(old, new)
    return adapted.encode()


def _blob_sha1(raw):
    """Git blob SHA-1 of the raw bytes, computed locally from the object header."""
    return hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest()


def _git_source(sha, path):
    """Maintainer-mode read of an original source; requires the commit in this repository."""
    raw = subprocess.check_output(['git', 'show', f'{sha}:{path}'], cwd=REPO)
    blob = subprocess.check_output(['git', 'rev-parse', f'{sha}:{path}'], cwd=REPO, text=True).strip()
    return raw, blob


def assert_publishable(path, raw):
    """Historical inputs are inert test-only texts: no library sources, no Git objects, no keys."""
    assert path.startswith('tests/'), f'historical input is not a test source: {path}'
    assert 'src/live_trading_indicators' not in path, f'historical input embeds library source: {path}'
    assert b'\0' not in raw, f'historical input is not inert text: {path}'
    assert b'PRIVATE KEY' not in raw, f'historical input carries a key marker: {path}'
    ast.parse(raw.decode('utf-8'))


def load_inputs(fixture_path=FIXTURE):
    """Return {(source_commit, original_path): raw bytes} from the inert fixture."""
    data = json.loads(Path(fixture_path).read_text())
    assert data.get('schemaVersion') == 1, 'unsupported historical inputs schema'
    sources = {}
    for entry in data['sources']:
        key = (entry['source_commit'], entry['original_path'])
        assert key not in sources, f'duplicate historical input entry: {key}'
        raw = entry['text'].encode('utf-8')
        assert_publishable(key[1], raw)
        sources[key] = raw
    assert set(sources) == RECIPE_KEYS, 'historical inputs do not match the accepted recipe set'
    return sources


def accepted_manifest():
    return json.loads((BASE / 'historical-provenance.json').read_text())


def rebuild(sources, manifest, *, read_slice=None):
    """Recompute the manifest from fixture bytes; check slices and identity byte to byte."""
    assert len(manifest) == len(RECIPES)
    assert [entry['destination'] for entry in manifest] == [dest for dest, _, _, _, _, _ in RECIPES]
    if read_slice is None:
        def read_slice(dest):
            return (BASE / dest).read_bytes()
    rebuilt = []
    for (dest, sha, path, names, prefix, replacements), entry in zip(RECIPES, manifest):
        assert (entry['source_commit'], entry['original_path'], entry['destination']) == (sha, path, dest), \
            f'provenance manifest entry differs from the accepted recipe: {dest}'
        key = (sha, path)
        assert key in sources, f'missing historical input: {path} at {sha}'
        raw = sources[key]
        blob = _blob_sha1(raw)
        assert digest(raw) == entry['original_sha256'], f'historical source bytes differ: {path} at {sha}'
        assert blob == entry['original_blob'], f'historical git blob identity differs: {path} at {sha}'
        adapted = _adapt(raw, names, prefix, replacements)
        assert read_slice(dest) == adapted, f'Historical slice drift: {dest}'
        rebuilt.append(dict(destination=dest, source_commit=sha, original_path=path,
            original_blob=blob, original_sha256=digest(raw), adapted_sha256=digest(adapted),
            selected_names=names, prefix=prefix, import_replacements=replacements))
    return rebuilt


def verify():
    """Ordinary offline check: slices and manifest follow from the inert fixture alone."""
    assert rebuild(load_inputs(), accepted_manifest()) == accepted_manifest()


def materialize(*, write=False, archive=None):
    """Maintainer mode: read originals from Git objects; write slices/manifest/archive."""
    manifest = []
    for dest, sha, path, names, prefix, replacements in RECIPES:
        raw, blob = _git_source(sha, path)
        adapted = _adapt(raw, names, prefix, replacements)
        target = BASE / dest
        if write:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(adapted)
            (target.parent/'__init__.py').write_text('"""Historical test-only slice; see ../historical.py and historical-provenance.json."""\n')
        else:
            assert target.read_bytes() == adapted, f'Historical slice drift: {dest}'
        if archive:
            original = Path(archive) / sha / path
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_bytes(raw)
        manifest.append(dict(destination=dest, source_commit=sha, original_path=path,
            original_blob=blob, original_sha256=digest(raw), adapted_sha256=digest(adapted),
            selected_names=names, prefix=prefix, import_replacements=replacements))
    return manifest


def emit_fixture():
    """Maintainer mode: regenerate the inert fixture from the Git objects themselves."""
    sources = []
    for _, sha, path, _, _, _ in RECIPES:
        raw, blob = _git_source(sha, path)
        assert blob == _blob_sha1(raw), f'git blob identity differs for {path} at {sha}'
        sources.append({'source_commit': sha, 'original_path': path, 'text': raw.decode('utf-8')})
    fixture = {
        'schemaVersion': 1,
        'description': ('Inert historical test-only source texts pinned to historical-provenance.json. '
                        'These are the exact originals from which the accepted regression slices are '
                        'derived by the recipes in historical.py; they are never imported or executed.'),
        'sources': sources,
    }
    FIXTURE.write_text(json.dumps(fixture, indent=1, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--emit-fixture', action='store_true',
                        help='maintainer mode: rewrite historical-inputs.json from Git objects')
    parser.add_argument('--verify-git', action='store_true',
                        help='maintainer mode: additionally re-verify against Git objects')
    args = parser.parse_args()
    if not (args.write or args.archive or args.emit_fixture):
        if args.verify_git:
            assert materialize() == accepted_manifest(), 'Git objects differ from the accepted manifest'
        verify()
        print(f'{len(RECIPES)} exact historical test/helper slices verified; source IDs preserved')
    else:
        result = materialize(write=args.write, archive=args.archive)
        if args.write:
            (BASE / 'historical-provenance.json').write_text(json.dumps(result, indent=2) + '\n')
        if args.emit_fixture:
            emit_fixture()
        print(f'{len(result)} exact historical test/helper slices materialized from Git; source IDs preserved')
