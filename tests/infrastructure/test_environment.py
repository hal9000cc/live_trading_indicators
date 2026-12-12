"""Observe actual LTI config, database, logging and cleanup in fresh processes."""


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
