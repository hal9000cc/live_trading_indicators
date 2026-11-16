"""Independent completeness oracle frozen from approved inventory, not PASS state."""
import ast
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess

PRODUCER = '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'
BASELINE_SHA256 = '5ccf2027fac6fe00ec54617b076b97bf0fe25fd99e8db6ee5f8b06349a4ee036'


def test_baseline_contains_exact_independently_audited_inventory(parent_repo):
    raw = (Path(__file__).with_name('producer_nodes.json')).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == BASELINE_SHA256
    nodes = json.loads(raw)
    assert type(nodes) is list and len(nodes) == len(set(nodes)) == 140
    assert all(n.startswith('tests/testdata/test_') and '.py::test_' in n for n in nodes)
    counts = Counter(n.split('::', 1)[0] for n in nodes)
    # Counts reconstructed from accepted inventory and original full XML reports.
    assert counts == {
        'tests/testdata/test_acquisition.py': 11, 'tests/testdata/test_import.py': 28,
        'tests/testdata/test_inventory.py': 7, 'tests/testdata/test_offline.py': 4,
        'tests/testdata/test_processing.py': 32, 'tests/testdata/test_schema.py': 58,
    }
    for module in counts:
        source = subprocess.check_output(['git', '-C', str(parent_repo), 'show', PRODUCER + ':' + module])
        functions = {n.name for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
        assert all(n.split('::', 1)[1].split('[', 1)[0] in functions for n in nodes if n.startswith(module + '::'))


def test_producer_test_tools_and_data_bytes_are_unchanged(parent_repo):
    # Test payload must not rewrite accepted tests, tools, corpus or root bootstrap.
    paths = subprocess.check_output(['git', '-C', str(parent_repo), 'ls-tree', '-r', '--name-only', PRODUCER,
                                     '--', 'tests/testdata', 'tools/testdata', 'tests/data', 'tests/conftest.py'], text=True).splitlines()
    assert paths
    for relative in paths:
        committed = subprocess.check_output(['git', '-C', str(parent_repo), 'show', PRODUCER + ':' + relative])
        assert (parent_repo / relative).read_bytes() == committed, relative
