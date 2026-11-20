"""Marker expressions are selected by pytest, preserving the legacy report."""

import os
from pathlib import Path
import subprocess
import sys


def test_network_marker_parentheses_preserve_the_complete_node_set():
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=f'{root}/src:{root}/tests',
               PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',
               PYTEST_ADDOPTS='-p no:cacheprovider')

    def collect(*selection):
        completed = subprocess.run(
            [sys.executable, '-m', 'pytest', '--collect-only', '-q', 'tests/network', *selection],
            cwd=root, env=env, capture_output=True, text=True, timeout=30,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        return {line for line in completed.stdout.splitlines()
                if line.startswith('tests/network/') and '::' in line}

    plain = collect('-m', 'network')
    parenthesized = collect('-m', '(network)')
    legacy = collect()
    assert plain == parenthesized
    assert len(plain) == 16
    assert len(legacy) == 8
    assert legacy < plain
    assert len([node for node in plain if 'test_history_bounds.py::' in node]) == 8
