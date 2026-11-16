"""Run the real smoke cases with fake external transport, never real exchanges."""

from pathlib import Path
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from tools.testing.check_network_report import NetworkReportError, validate_report


PROJECT = Path(__file__).resolve().parents[2]
SOURCES = {'binance_spot', 'binance_usdm', 'binance_coinm', 'ccxt_binance',
           'ccxt_binanceusdm', 'ccxt_binancecoinm', 'ccxt_bybit', 'ccxt_bitget'}

PLUGIN = '''
import sys
import pytest

def deny_real_transport(event, args):
    if event.startswith('socket.') and event != 'socket.__new__':
        raise AssertionError('REAL_TRANSPORT_FORBIDDEN: ' + event)

def pytest_sessionstart(session):
    sys.addaudithook(deny_real_transport)

@pytest.fixture(autouse=True)
def synthetic_transport(monkeypatch):
    from adapters.transport import install_history
    from types import SimpleNamespace
    from live_trading_indicators.datasources import binance, ccxt as adapter
    history = install_history(monkeypatch)
    def no_sleep(*args):
        raise AssertionError('real sleep is forbidden')
    monkeypatch.setattr(binance, 'time_module', SimpleNamespace(sleep=no_sleep))
    monkeypatch.setattr(adapter, 'time', SimpleNamespace(sleep=no_sleep))
    if FAIL:
        import ccxt
        def fail(*args, **kwargs):
            raise ccxt.NetworkError('synthetic exchange outage')
        monkeypatch.setattr('urllib.request.urlopen', fail)
        def broken_client(name):
            client = history.client(name)
            client.fetch_ohlcv = fail
            return client
        for name in ('binance', 'binanceusdm', 'binancecoinm', 'bybit', 'bitget'):
            monkeypatch.setattr(ccxt, name, broken_client(name))
'''


@pytest.mark.parametrize('failure', [False, True])
def test_real_xunit2_report_with_synthetic_transport(tmp_path, failure):
    plugin_path = tmp_path / 'synthetic_transport_plugin.py'
    plugin_path.write_text(PLUGIN.replace('FAIL', repr(failure)))
    xml_path = tmp_path / 'synthetic-network.xml'
    env = os.environ.copy()
    env.pop('PYTEST_ADDOPTS', None)
    env.pop('PYTEST_PLUGINS', None)
    env['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
    env['PYTHONPATH'] = os.pathsep.join([
        str(tmp_path), str(PROJECT / 'tests'), str(PROJECT / 'src'),
        env.get('PYTHONPATH', ''),
    ])
    command = [sys.executable, '-m', 'pytest', str(PROJECT / 'tests/network'),
               '-p', 'synthetic_transport_plugin', '--run-network', '-q',
               '-o', 'junit_family=xunit2', f'--junitxml={xml_path}', '--tb=short']
    result = subprocess.run(command, cwd=PROJECT, env=env, text=True,
                            capture_output=True, timeout=45)
    output = result.stdout + result.stderr
    (tmp_path / 'pytest-output.txt').write_text(output)
    assert 'REAL_TRANSPORT_FORBIDDEN' not in output, output
    assert 'incompatible with junit_family' not in output, output
    assert result.returncode == (1 if failure else 0), output
    assert ('8 failed' if failure else '8 passed') in output, output
    xml = xml_path.read_text()
    root = ET.fromstring(xml)
    cases = list(root.iter('testcase'))
    assert len(cases) == 8
    assert all(c.get('classname', '').startswith('tests.network.') for c in cases)
    commit = subprocess.check_output(['git', '-C', str(PROJECT), 'rev-parse', 'HEAD'], text=True).strip()
    sources = set()
    for case in cases:
        props = {p.get('name'): p.get('value') for p in case.findall('properties/property')}
        assert props['lti_commit'] == commit
        sources.add(props['lti_source'])
        assert all(props[key] for key in ('python_version', 'lti_version', 'ccxt_version', 'run_utc'))
        assert case.find('skipped') is None
    assert sources == SOURCES
    if failure:
        assert all(c.find('failure') is not None for c in cases)
        with pytest.raises(NetworkReportError):
            validate_report(xml, commit)
    else:
        assert validate_report(xml, commit) == dict.fromkeys(SOURCES, 1)


@pytest.mark.parametrize('with_flag', [False, True])
def test_network_collection_never_initializes_clients(tmp_path, with_flag):
    # Any constructor/fetch at import or parametrization is an immediate error.
    plugin = '''
import sys

def forbidden(*args, **kwargs):
    raise AssertionError('COLLECTION_EXTERNAL_BOUNDARY_REACHED')

def pytest_sessionstart(session):
    import ccxt
    import urllib.request
    urllib.request.urlopen = forbidden
    for name in ('binance', 'binanceusdm', 'binancecoinm', 'bybit', 'bitget'):
        setattr(ccxt, name, forbidden)
    def audit(event, args):
        if event.startswith('socket.') and event != 'socket.__new__':
            forbidden()
    sys.addaudithook(audit)
'''
    (tmp_path / 'collection_sentinel.py').write_text(plugin)
    env = os.environ.copy()
    env['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
    env.pop('PYTEST_ADDOPTS', None)
    env.pop('PYTEST_PLUGINS', None)
    env['PYTHONPATH'] = os.pathsep.join([str(tmp_path), env.get('PYTHONPATH', '')])
    command = [sys.executable, '-m', 'pytest', str(PROJECT / 'tests/network'),
               '-p', 'collection_sentinel', '--collect-only', '-q']
    if with_flag:
        command.append('--run-network')
    result = subprocess.run(command, cwd=PROJECT, env=env, text=True,
                            capture_output=True, timeout=45)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert '8 tests collected' in output, output
    assert 'COLLECTION_EXTERNAL_BOUNDARY_REACHED' not in output, output
