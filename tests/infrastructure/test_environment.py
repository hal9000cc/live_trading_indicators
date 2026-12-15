"""Observe actual LTI config, database, logging and cleanup in fresh processes."""

import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import pytest

from support.environment import (WINDOWS_ERROR_DIR_NOT_EMPTY, WINDOWS_REMOVAL_WAIT_SECONDS,
                                 _remove_temporary_directory)


def test_first_import_and_per_item_paths_are_isolated(nested):
    result = nested('''
import builtins
from contextlib import closing
import importlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import pytest
import live_trading_indicators as lti
from live_trading_indicators.indicators_set import config_load as aliased_load

# This runs at collection, before any fixture. The driver forbids even isfile
# probes of the real ~/.lti, not only successful reads of an existing config.
collection_config = lti.config()
collection_home = Path(collection_config['log_folder']).parent
assert collection_home != Path.home() / '.lti'
assert not (collection_home / 'config.json').exists()
assert aliased_load() == collection_config
lti.config(collection_sentinel='must not leak')

def check_paths(paths):
    assert os.environ.get('HOME') == builtins.original_home_env
    assert Path.home() == builtins.original_path_home
    assert Path.cwd() == paths.work
    assert os.environ['MPLBACKEND'] == 'Agg'
    for key in ('MPLCONFIGDIR', 'NUMBA_CACHE_DIR', 'XDG_CACHE_HOME'):
        assert Path(os.environ[key]).is_relative_to(paths.root.parent)
    config = lti.config()
    assert 'collection_sentinel' not in config
    for key in ('cache_folder', 'sources_folder', 'quotation_database', 'log_folder'):
        assert Path(config[key]).is_relative_to(paths.lti_home)
    assert aliased_load() == config

@pytest.fixture
def finalizer(lti_environment):
    yield
    check_paths(lti_environment)
    assert lti.config()['case_sentinel'] == 1

def test_01_write(lti_environment, finalizer, clear_data, empty_test_folder):
    check_paths(lti_environment)
    builtins.case_root = lti_environment.root
    assert Path(clear_data['quotation_database']).is_relative_to(lti_environment.lti_home)
    assert Path(empty_test_folder).is_relative_to(lti_environment.work)
    lti.config(case_sentinel=1)
    settings = lti_environment.lti_home / 'config.json'
    assert json.loads(settings.read_text())['case_sentinel'] == 1
    for key in ('cache_folder', 'sources_folder'):
        (Path(lti.config()[key]) / 'sentinel').write_text('private')
    Path('output.txt').write_text('private output')
    with closing(sqlite3.connect(lti.config()['quotation_database'])) as db, db:
        db.execute('CREATE TABLE sentinel (value INTEGER)')
        db.execute('INSERT INTO sentinel VALUES (42)')
    # Actual production config_load + SQLite + log setup, with a local source.
    indicators = lti.Indicators('test_calendar', '2024-01-01', '2024-01-02')
    assert indicators.config['case_sentinel'] == 1
    logging.warning('isolated logging sentinel')
    log_file = Path(lti.config()['log_folder']) / 'live-trading-indicators.log'
    assert 'isolated logging sentinel' in log_file.read_text()
    # Reload also passes through the boundary; HOME remains the real HOME.
    importlib.reload(importlib.import_module('live_trading_indicators.config'))
    assert aliased_load()['case_sentinel'] == 1

def test_02_no_leak(lti_environment):
    check_paths(lti_environment)
    assert lti_environment.root != builtins.case_root
    assert not builtins.case_root.exists()
    assert 'case_sentinel' not in lti.config()
    assert not (lti_environment.lti_home / 'config.json').exists()
    assert not Path('output.txt').exists()
    assert not Path(lti.config()['quotation_database']).exists()
    assert not list(Path(lti.config()['cache_folder']).iterdir())
    lti.config('set_default')
    check_paths(lti_environment)
''')
    assert result.returncode == 0, result.stdout
    assert "2 passed" in result.stdout


def test_cleanup_after_setup_and_teardown_failures(nested):
    result = nested('''
import builtins
from pathlib import Path
import pytest
import live_trading_indicators as lti

@pytest.fixture
def broken_setup(lti_environment):
    builtins.failed_root = lti_environment.root
    lti.config(failed_setup=True)
    raise ValueError('intentional setup error')

def test_01_setup(broken_setup):
    raise AssertionError('body cannot run')

@pytest.fixture
def broken_teardown(lti_environment):
    assert not builtins.failed_root.exists()
    assert 'failed_setup' not in lti.config()
    builtins.failed_root = lti_environment.root
    yield
    lti.config(failed_teardown=True)
    raise ValueError('intentional teardown error')

def test_02_teardown(broken_teardown):
    pass

def test_03_clean():
    assert not builtins.failed_root.exists()
    assert 'failed_teardown' not in lti.config()
''')
    assert result.returncode == 1, result.stdout
    assert "2 passed, 2 errors" in result.stdout
    assert "intentional setup error" in result.stdout
    assert "intentional teardown error" in result.stdout


def test_session_cleanup_after_collection_error(nested):
    result = nested('''
from pathlib import Path
import live_trading_indicators as lti
root = Path(lti.config()['log_folder']).parents[2]
(Path(__file__).parent / 'bootstrap-root.txt').write_text(str(root))
raise ValueError('intentional collection failure')
''')
    assert result.returncode == 2, result.stdout
    assert "intentional collection failure" in result.stdout
    from pathlib import Path
    recorded = Path((nested.test_dir / "bootstrap-root.txt").read_text())
    assert not recorded.exists()


def test_bootstrap_restores_environment_and_guard(nested):
    # A last wrapper observes restoration after the production unconfigure hook.
    result = nested('''
def test_plain():
    pass
''', extra_conftest='''
import os
from pathlib import Path

_root = _environment.root
_previous_environment = dict(_environment._previous)
_original_unconfigure = pytest_unconfigure

def pytest_unconfigure(config):
    _original_unconfigure(config)
    assert not _root.exists()
    for key, value in _previous_environment.items():
        assert os.environ.get(key) == value
    # An explicit audit event invokes no OS operation. The independent sentinel
    # must now be reached because the policy hook has become dormant.
    import builtins
    with pytest.raises(builtins.TransportReached):
        __import__('sys').audit('socket.getaddrinfo', 'invalid.example', 80, 0, 0, 0)
''')
    assert result.returncode == 0, result.stdout
    assert "1 passed" in result.stdout


def test_case_directory_is_removed_after_resources_are_closed(nested):
    # The case removal is the last unwinding step: handlers close first, then the
    # directory goes, and its real absence is what the recorder confirms.
    result = nested('''
import builtins
import logging
from pathlib import Path
import live_trading_indicators as lti

def test_01_uses_the_case_log(lti_environment):
    indicators = lti.Indicators('test_calendar', '2024-01-01', '2024-01-02')
    assert indicators.config is not None
    logging.warning('ordered cleanup sentinel')
    log_file = Path(lti_environment.lti_home) / 'logs' / 'live-trading-indicators.log'
    assert 'ordered cleanup sentinel' in log_file.read_text()

def test_02_removal_followed_handler_close():
    events = builtins.removal_events
    assert [event[0] for event in events] == ['close_logs', 'remove', 'removed']
    assert len({event[1] for event in events}) == 1
    assert events[-1][2] is True
''', extra_conftest='''
import builtins
import support.environment as environment_support

builtins.removal_events = []

_real_close_logs = environment_support._close_logs
_real_remove = environment_support._remove_temporary_directory

def _record_close_logs(root):
    builtins.removal_events.append(('close_logs', str(root)))
    return _real_close_logs(root)

def _record_remove(temporary):
    builtins.removal_events.append(('remove', str(temporary.name)))
    _real_remove(temporary)
    builtins.removal_events.append(('removed', str(temporary.name), not Path(temporary.name).exists()))
    return None

environment_support._close_logs = _record_close_logs
environment_support._remove_temporary_directory = _record_remove
''')
    assert result.returncode == 0, result.stdout
    assert "2 passed" in result.stdout


class _FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class _ScriptedTemporary:
    """TemporaryDirectory stand-in whose cleanup() replays scripted outcomes."""

    def __init__(self, directory, outcomes):
        self.name = str(directory)
        self.outcomes = list(outcomes)
        self.cleanup_calls = 0

    def cleanup(self):
        if self.cleanup_calls >= len(self.outcomes):
            raise AssertionError('cleanup called past the scripted outcomes')
        outcome = self.outcomes[self.cleanup_calls]
        self.cleanup_calls += 1
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == 'removed':
            shutil.rmtree(self.name, ignore_errors=True)


def _dir_not_empty(path):
    error = OSError(41, 'Папка не пуста', str(path))
    error.winerror = WINDOWS_ERROR_DIR_NOT_EMPTY
    return error


def _permission_denied(path):
    error = OSError(13, 'Отказано в доступе', str(path))
    error.winerror = 5
    return error


def _remove(temporary, *, is_windows, clock):
    _remove_temporary_directory(temporary, is_windows=is_windows,
                                monotonic=clock.monotonic, sleep=clock.sleep)


def test_real_temporary_directory_is_removed_with_production_defaults(tmp_path):
    temporary = TemporaryDirectory(prefix='lti-removal-', dir=tmp_path)
    (Path(temporary.name) / 'probe.txt').write_text('probe')
    _remove_temporary_directory(temporary)
    assert not os.path.exists(temporary.name)


def test_successful_removal_never_waits(tmp_path):
    directory = tmp_path / 'case'
    (directory / 'lti' / 'logs').mkdir(parents=True)
    temporary = _ScriptedTemporary(directory, ['removed'])
    clock = _FakeClock()
    _remove(temporary, is_windows=False, clock=clock)
    assert temporary.cleanup_calls == 1
    assert clock.slept == []
    assert not directory.exists()


def test_transient_dir_not_empty_is_retried_only_on_windows(tmp_path):
    directory = tmp_path / 'case'
    (directory / 'lti' / 'logs').mkdir(parents=True)
    temporary = _ScriptedTemporary(directory,
                                   [_dir_not_empty(directory), _dir_not_empty(directory), 'removed'])
    clock = _FakeClock()
    _remove(temporary, is_windows=True, clock=clock)
    assert temporary.cleanup_calls == 3
    assert clock.slept == [pytest.approx(0.1), pytest.approx(0.1)]
    assert not directory.exists()

    blocked = _ScriptedTemporary(directory, [_dir_not_empty(directory)])
    off_windows = _FakeClock()
    with pytest.raises(OSError) as off:
        _remove(blocked, is_windows=False, clock=off_windows)
    assert off.value.winerror == WINDOWS_ERROR_DIR_NOT_EMPTY
    assert blocked.cleanup_calls == 1
    assert off_windows.slept == []


def test_persistent_dir_not_empty_fails_after_the_bounded_wait(tmp_path):
    directory = tmp_path / 'case'
    (directory / 'lti' / 'logs').mkdir(parents=True)
    first = _dir_not_empty(directory / 'lti')
    temporary = _ScriptedTemporary(directory, [first] * 30)
    clock = _FakeClock()
    with pytest.raises(OSError) as raised:
        _remove(temporary, is_windows=True, clock=clock)
    assert raised.value is first
    assert raised.value.winerror == WINDOWS_ERROR_DIR_NOT_EMPTY
    assert sum(clock.slept) == pytest.approx(WINDOWS_REMOVAL_WAIT_SECONDS, abs=1e-9)
    assert 20 <= temporary.cleanup_calls <= 22
    assert directory.exists()


def test_other_error_fails_immediately_without_retry(tmp_path):
    directory = tmp_path / 'case'
    directory.mkdir()
    denied = _permission_denied(directory / 'lti')
    temporary = _ScriptedTemporary(directory, [denied])
    clock = _FakeClock()
    with pytest.raises(OSError) as raised:
        _remove(temporary, is_windows=True, clock=clock)
    assert raised.value is denied
    assert temporary.cleanup_calls == 1
    assert clock.slept == []

    other = _permission_denied(directory / 'lti')
    retried = _ScriptedTemporary(directory, [_dir_not_empty(directory), other, 'removed'])
    second_clock = _FakeClock()
    with pytest.raises(OSError) as during_retry:
        _remove(retried, is_windows=True, clock=second_clock)
    assert during_retry.value is retried.outcomes[0]
    assert during_retry.value.__cause__ is other
    assert retried.cleanup_calls == 2
    assert second_clock.slept == [pytest.approx(0.1)]
    assert directory.exists()


def test_removal_success_requires_the_directory_to_be_actually_gone(tmp_path):
    directory = tmp_path / 'case'
    directory.mkdir()
    first = _dir_not_empty(directory)
    temporary = _ScriptedTemporary(directory, [first, 'noop-while-present'])
    clock = _FakeClock()
    with pytest.raises(OSError) as raised:
        _remove(temporary, is_windows=True, clock=clock)
    assert raised.value is first
    assert temporary.cleanup_calls == 2
    assert directory.exists()
