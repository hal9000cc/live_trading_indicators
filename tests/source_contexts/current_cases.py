"""Explicit runtime-only provenance tests; never part of default test_ collection.

These assertions prove source/preparation boundaries, not indicator correctness.
All extra repositories below are disposable Git fixtures from local objects.
"""
import hashlib
import importlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import urllib.request

import pytest

PRODUCER = '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'
PROCESSING = '87560a164a3e1e9fbd1afdab4728e000cab70878'
LEGACY = '8b0287ec427898abead5a15e6c5042e019ab3b75'

# Executed before any LTI import in our extra fresh-interpreter fixture probes.
# Root pytest's accepted NetworkGuard/TestEnvironment stay unchanged and real.
_CHILD_GUARD = r'''
import os, sys, time
from pathlib import Path
_user_lti = Path.home() / '.lti'
def _check_user_path(value):
    if isinstance(value, (str, bytes, os.PathLike)):
        path = os.path.abspath(os.fsdecode(value))
        forbidden = str(_user_lti)
        if path == forbidden or path.startswith(forbidden + os.sep):
            raise AssertionError('user ~/.lti forbidden: ' + path)
def _audit(event, args):
    if event.startswith(('socket.', 'urllib.')):
        raise AssertionError('network forbidden: ' + event)
    if event == 'open' or event.startswith(('os.', 'pathlib.')):
        for arg in args:
            _check_user_path(arg)
    if event == 'import' and args[0].split('.')[0] in ('clr', 'pythonnet', 'stock_indicators'):
        raise AssertionError('.NET/legacy dependency forbidden')
sys.addaudithook(_audit)
for _name in ('stat', 'lstat', 'access'):
    _original = getattr(os, _name)
    def _wrapped(path, *args, _original=_original, **kwargs):
        _check_user_path(path)
        return _original(path, *args, **kwargs)
    setattr(os, _name, _wrapped)
def _no_sleep(*args, **kwargs):
    raise AssertionError('real sleep forbidden')
time.sleep = _no_sleep
'''


def _git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def _snapshot(root):
    """Raw files/modes/mtime, index and source status, including ignored extras."""
    files = {}
    for directory in ('src', 'tools/testdata', 'tests/testdata', 'tests/data'):
        for path in sorted((root / directory).rglob('*')):
            if path.is_file():
                files[path.relative_to(root).as_posix()] = [
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    path.stat().st_mode, path.stat().st_mtime_ns]
    return {'files': files, 'index': _git(root, 'ls-files', '--stage'),
            'head': _git(root, 'rev-parse', 'HEAD'),
            'src_status': _git(root, 'status', '--porcelain', '--untracked-files=all', '--', 'src')}


@pytest.fixture
def runtime_root(pytestconfig):
    root = Path(pytestconfig.rootpath).resolve()
    assert (root / 'tests/conftest.py').is_file(), 'accepted root bootstrap required'
    assert _git(root, 'rev-parse', '--show-toplevel') == str(root)
    return root


@pytest.fixture(autouse=True)
def unchanged_context(runtime_root):
    before = _snapshot(runtime_root)
    home = os.environ.get('HOME')
    path_home = Path.home()
    config = importlib.import_module('live_trading_indicators.config')
    config_home = config.get_home_folder
    timeout = socket.getdefaulttimeout()
    yield
    assert _snapshot(runtime_root) == before, 'runtime source/tools/corpus/index changed'
    assert os.environ.get('HOME') == home and Path.home() == path_home
    assert config.get_home_folder is config_home
    assert socket.getdefaulttimeout() == timeout


@pytest.fixture
def no_http(monkeypatch):
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError('unexpected HTTP boundary invocation')

    monkeypatch.setattr(urllib.request, 'urlopen', forbidden)
    yield calls
    assert calls == [], 'source rejection must precede HTTP'


def _is_pinned(root):
    return _git(root, 'rev-parse', 'HEAD:src') == _git(root, 'rev-parse', PROCESSING + ':src')


def test_actual_runtime_modules_and_source_bytes(runtime_root):
    modules = {
        'live_trading_indicators': 'src/live_trading_indicators/__init__.py',
        'live_trading_indicators.config': 'src/live_trading_indicators/config.py',
        'tools.testdata.prepare': 'tools/testdata/prepare.py',
    }
    assert not _git(runtime_root, 'status', '--porcelain', '--untracked-files=all', '--', 'src')
    for name, relative in modules.items():
        module = importlib.import_module(name)
        assert Path(module.__file__).resolve() == runtime_root / relative
        committed = subprocess.check_output(['git', '-C', str(runtime_root), 'show', 'HEAD:' + relative])
        assert (runtime_root / relative).read_bytes() == committed
    # Audit every source blob, not only the three imported files.
    for record in _git(runtime_root, 'ls-tree', '-r', 'HEAD', '--', 'src').splitlines():
        metadata, relative = record.split('\t')
        mode, kind, oid = metadata.split()
        assert kind == 'blob'
        path = runtime_root / relative
        assert path.read_bytes() == subprocess.check_output(['git', '-C', str(runtime_root), 'cat-file', 'blob', oid])
        assert bool(path.stat().st_mode & 0o111) == (mode == '100755')
    prepare = importlib.import_module('tools.testdata.prepare')
    assert prepare.PINNED_PROCESSING_COMMIT == PROCESSING
    assert _git(runtime_root, 'cat-file', '-t', LEGACY) == 'commit'


def test_assert_source_actual_relation(runtime_root):
    from tools.testdata.prepare import assert_source
    from tools.testdata.schema import CorpusError
    if _is_pinned(runtime_root):
        assert_source(runtime_root)  # honestly labelled pinned positive control
    else:
        with pytest.raises(CorpusError, match='^acquire: LTI source differs from processing pin ' + PROCESSING + '$'):
            assert_source(runtime_root)


def test_isolated_lti_rejects_foreign_before_cache(runtime_root, tmp_path, no_http):
    from tools.testdata.prepare import isolated_lti
    from tools.testdata.schema import CorpusError
    cache = tmp_path / 'requested-cache'
    config = importlib.import_module('live_trading_indicators.config')
    original = config.get_home_folder
    if _is_pinned(runtime_root):
        with isolated_lti(cache, runtime_root) as (lti, options):
            assert Path(lti.__file__).resolve() == runtime_root / 'src/live_trading_indicators/__init__.py'
            assert Path(config.get_home_folder()) == cache
            assert all(Path(options[k]).is_relative_to(cache) for k in (
                'cache_folder', 'sources_folder', 'log_folder', 'quotation_database'))
        assert config.get_home_folder is original
    else:
        with pytest.raises(CorpusError, match='^acquire: LTI source differs from processing pin ' + PROCESSING + '$'):
            with isolated_lti(cache, runtime_root):
                pytest.fail('foreign source entered isolated_lti body')
        assert not cache.exists()


def test_fetch_inputs_rejects_foreign_before_output_cache_http(runtime_root, tmp_path, no_http):
    from tools.testdata.prepare import fetch_inputs
    from tools.testdata.schema import CorpusError
    output, cache = tmp_path / 'requested-output', tmp_path / 'requested-cache'
    # Independently minimal valid acquisition request. It must reach source validation,
    # rather than fail earlier on inventory metadata, filename or selection.
    inventory = {'source_commit': LEGACY, 'files': [{
        'filename': 'source-contract.test_dat', 'status': 'matched', 'rows': 24,
        'candidates': [{'source': 'binance', 'symbol': 'btcusdt', 'timeframe': '1h',
                        'requested_range': ['2022-01-01', '2022-01-01']}]}]}
    if _is_pinned(runtime_root):
        # No real acquisition on positive control; H140 owns that assertion.
        inventory['files'] = []
        report = fetch_inputs(inventory, output, cache, runtime_root)
        assert report == {'lti_commit': PROCESSING, 'datasets': [], 'bindings': {}, 'unresolved': []}
        assert json.loads((output / 'index.json').read_text()) == report
    else:
        with pytest.raises(CorpusError, match='^acquire: LTI source differs from processing pin ' + PROCESSING + '$'):
            fetch_inputs(inventory, output, cache, runtime_root)
        assert not output.exists() and not cache.exists()


def _pinned_fixture(source, destination):
    subprocess.run(['git', 'clone', '--quiet', '--shared', '--no-checkout', str(source), str(destination)],
                   check=True, capture_output=True)
    _git(destination, 'checkout', '--quiet', '--detach', PRODUCER)
    assert _git(destination, 'rev-parse', 'HEAD') == PRODUCER
    assert _is_pinned(destination)
    return destination


def _child_env(root, temporary):
    env = dict(os.environ)
    for key in ('PYTHONPATH', 'PYTEST_ADDOPTS', 'PYTEST_PLUGINS', 'PYTHONHOME', 'PYTHONSTARTUP'):
        env.pop(key, None)
    env.update(PYTHONPATH=os.pathsep.join(map(str, (root, root / 'src', root / 'tests'))),
               PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', MPLBACKEND='Agg',
               LTI_EXPLICIT_PREPARATION_NETWORK='0')
    for key in ('TMPDIR', 'NUMBA_CACHE_DIR', 'MPLCONFIGDIR', 'XDG_CACHE_HOME'):
        path = temporary / key
        path.mkdir(parents=True, exist_ok=True)
        env[key] = str(path)
    return env


def test_distinct_pinned_checkout_rejects_foreign_loaded_module(runtime_root, tmp_path):
    loaded = _pinned_fixture(runtime_root, tmp_path / 'fixture-loaded-pinned')
    requested = _pinned_fixture(runtime_root, tmp_path / 'fixture-requested-pinned')
    before_loaded, before_requested = _snapshot(loaded), _snapshot(requested)
    code = _CHILD_GUARD + r'''
import importlib, json, socket
from support.network import NetworkGuard
network = NetworkGuard(); network.install()
from support.environment import TestEnvironment
environment = TestEnvironment()
from tools.testdata.prepare import assert_source, isolated_lti
from tools.testdata.schema import CorpusError
import live_trading_indicators as lti
loaded, requested, cache = map(Path, sys.argv[1:4])
assert Path(lti.__file__).resolve() == loaded / 'src/live_trading_indicators/__init__.py'
# This must succeed first: same real pinned tree; only the loaded checkout is foreign.
assert_source(requested)
config = importlib.import_module('live_trading_indicators.config')
original, timeout, home = config.get_home_folder, socket.getdefaulttimeout(), os.environ.get('HOME')
try:
    with isolated_lti(cache, requested):
        raise AssertionError('foreign imported package accepted')
except CorpusError as exc:
    assert str(exc) == 'acquire: LTI import is outside pinned source: ' + str(Path(lti.__file__).resolve()), str(exc)
else:
    raise AssertionError('missing import rejection')
assert not cache.exists()
assert config.get_home_folder is original and socket.getdefaulttimeout() == timeout
assert os.environ.get('HOME') == home
print(json.dumps({'loaded': str(Path(lti.__file__).resolve()), 'requested': str(requested), 'rejected': 'import'}))
environment.close(); network.restore()
'''
    result = subprocess.run([sys.executable, '-B', '-c', code, str(loaded), str(requested), str(tmp_path / 'import-cache')],
                            cwd=loaded, env=_child_env(loaded, tmp_path / 'child-environment'),
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    proof = json.loads(result.stdout.splitlines()[-1])
    assert proof == {'loaded': str(loaded / 'src/live_trading_indicators/__init__.py'),
                     'requested': str(requested), 'rejected': 'import'}
    assert _snapshot(loaded) == before_loaded and _snapshot(requested) == before_requested


def test_runtime_configuration_is_external(runtime_root):
    config = importlib.import_module('live_trading_indicators.config')
    home = Path(config.get_home_folder()).resolve()
    assert home != Path.home() / '.lti' and not home.is_relative_to(runtime_root)
    options = config.config_get_default()
    for name in ('cache_folder', 'sources_folder', 'log_folder', 'quotation_database'):
        assert Path(options[name]).resolve().is_relative_to(home)
    assert os.environ['PYTHONDONTWRITEBYTECODE'] == '1'
    assert os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] == '1'
    for name in ('TMPDIR', 'NUMBA_CACHE_DIR', 'MPLCONFIGDIR', 'XDG_CACHE_HOME'):
        assert not Path(os.environ[name]).resolve().is_relative_to(runtime_root)


@pytest.mark.parametrize('relative', ['tests/data/reference', 'tests/data/reference/current-processing'],
                         ids=['legacy', 'current-processing'])
def test_actual_runtime_corpus_remains_readable(runtime_root, relative):
    from tools.testdata.schema import validate_corpus
    root = runtime_root / relative
    manifest = json.loads((root / 'manifest.json').read_text())
    assert validate_corpus(root / 'manifest.json') == {
        'datasets': len(manifest['datasets']), 'cases': len(manifest['cases'])}
    assert manifest['datasets'] and manifest['cases']
