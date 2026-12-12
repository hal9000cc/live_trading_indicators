"""Fixtures for the maintenance-gate tests; all repositories are disposable fixtures.

Historical inputs are never taken from the agent checkout: the end-to-end
positive controls run on self-contained repositories built from explicit bytes.
"""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.fixture(scope='session')
def parent_repo():
    root = Path(__file__).resolve().parents[2]
    toplevel = subprocess.check_output(['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
                                       text=True).strip()
    assert Path(toplevel) == root
    return root


@pytest.fixture
def child_env(tmp_path, parent_repo):
    from .current_cases import _CHILD_GUARD

    env = dict(os.environ)
    for key in ('PYTHONPATH', 'PYTEST_ADDOPTS', 'PYTEST_PLUGINS', 'PYTHONHOME', 'PYTHONSTARTUP'):
        env.pop(key, None)
    guard = tmp_path / 'portable-early-guard'
    guard.mkdir()
    # Supervision needs real subprocess timeout/reaping; app sleep stays denied.
    # Event.wait performs synchronization without invoking the original sleep.
    (guard / 'sitecustomize.py').write_text(_CHILD_GUARD + r'''
import subprocess, threading
_stdlib_wait = subprocess.Popen._wait.__code__
_process_event_wait = threading.Event().wait
def _supervisor_sleep(delay):
    if sys._getframe(1).f_code is _stdlib_wait:
        return _process_event_wait(delay)
    return _no_sleep(delay)
time.sleep = _supervisor_sleep
''')
    env.update(PYTHONPATH=os.pathsep.join(map(str, (guard, parent_repo, parent_repo / 'src', parent_repo / 'tests'))),
               PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',
               LTI_EXPLICIT_PREPARATION_NETWORK='0', MPLBACKEND='Agg')
    for key in ('TMPDIR', 'NUMBA_CACHE_DIR', 'MPLCONFIGDIR', 'XDG_CACHE_HOME'):
        path = tmp_path / key
        path.mkdir()
        env[key] = str(path)
    return env


@pytest.fixture
def fixture_repo(tmp_path):
    """Self-contained runner repository built from explicit bytes; no historical objects."""
    from .fixture_repos import build_fixture_repo

    root = tmp_path / 'synthetic-context-fixture'
    info = build_fixture_repo(root)
    info['root'] = root
    return info


@pytest.fixture
def cli(child_env):
    def invoke(root, *arguments, pins=None, timeout=600):
        script = Path(root) / 'tests/source_contexts/run_contexts.py'
        assert script.is_file(), 'runner CLI is missing from this repository'
        command = [sys.executable, '-B', str(script), *map(str, arguments)]
        for name, value in sorted((pins or {}).items()):
            command.append(f'--pin={name}={value}')
        result = subprocess.run(command, cwd=root, env=child_env, capture_output=True, text=True, timeout=timeout)
        assert 'Error in sitecustomize' not in result.stderr, result.stderr
        return result
    return invoke
