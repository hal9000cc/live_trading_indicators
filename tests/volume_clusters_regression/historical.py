"""Deterministic offline test slices. Never rewrites source identity or expectations.

Run with --write --archive EXTERNAL_DIR only when deliberately rebuilding slices;
normal pytest calls verify() against exact historical Git objects.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess

BASE = Path(__file__).resolve().parent
REPO = BASE.parents[1]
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


def materialize(*, write=False, archive=None):
    manifest = []
    for dest, sha, path, names, prefix, replacements in RECIPES:
        raw = subprocess.check_output(['git', 'show', f'{sha}:{path}'], cwd=REPO)
        blob = subprocess.check_output(['git', 'rev-parse', f'{sha}:{path}'], cwd=REPO, text=True).strip()
        text = raw.decode()
        adapted = prefix + (select(text, names) if names is not None else text)
        for old, new in replacements.items():
            assert old in adapted
            adapted = adapted.replace(old, new)
        adapted = adapted.encode()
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


def verify():
    manifest = materialize()
    assert manifest == json.loads((BASE/'historical-provenance.json').read_text())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    result = materialize(write=args.write, archive=args.archive)
    if args.write:
        (BASE/'historical-provenance.json').write_text(json.dumps(result, indent=2)+'\n')
    else:
        verify()
    print(f'{len(result)} exact historical test/helper slices verified; source IDs preserved')
