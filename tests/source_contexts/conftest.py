"""Fixtures only for the new context-contract tests; accepted root bootstrap is real."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from .current_cases import _CHILD_GUARD


@pytest.fixture(scope='session')
def parent_repo():
    root = Path(__file__).resolve().parents[2]
    assert subprocess.check_output(['git', '-C', str(root), 'rev-parse', '--show-toplevel'], text=True).strip() == str(root)
    return root


@pytest.fixture
def child_env(tmp_path, parent_repo):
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
def fixture_repo(parent_repo, tmp_path):
    """Disposable test repository, never an orchestration checkout."""
    root = tmp_path / 'disposable-git-fixture'
    subprocess.run(['git', 'clone', '--quiet', '--shared', '--no-checkout', str(parent_repo), str(root)],
                   check=True, capture_output=True)
    subprocess.run(['git', '-C', str(root), 'checkout', '--quiet', '--detach',
                    '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'], check=True, capture_output=True)
    return root


@pytest.fixture
def cli(parent_repo, child_env):
    def invoke(*arguments, root=None):
        root = parent_repo if root is None else root
        script = root / 'tests/source_contexts/run_contexts.py'
        assert script.is_file(), 'PENDING: coder run_contexts.py has not been integrated'
        result = subprocess.run([sys.executable, '-B', str(script), *map(str, arguments)],
                                cwd=root, env=child_env, capture_output=True, text=True, timeout=180)
        assert 'Error in sitecustomize' not in result.stderr, result.stderr
        return result
    return invoke
