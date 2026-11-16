"""Acquisition uses real LTI/config/cache; only the HTTP transport is replaced."""
import importlib
import io
from pathlib import Path
import socket
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
import pytest

from tools.testdata.prepare import fetch_inputs
from tools.testdata.schema import CorpusError, validate_dataset
from .helpers import BASE

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def http_boundary(monkeypatch):
    calls = []

    def response(url, **kwargs):
        import json
        calls.append((url, kwargs))
        if url.endswith('exchangeInfo'):
            data = {'symbols': [{'symbol': 'BTCUSDT', 'status': 'TRADING',
                                 'baseAsset': 'BTC', 'quoteAsset': 'USDT'}]}
        else:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            assert query['symbol'] == ['BTCUSDT']
            begin, end = int(query['startTime'][0]), int(query['endTime'][0])
            tf = query['interval'][0]
            step = int(tf[:-1]) * {'m': 60000, 'h': 3600000, 'd': 86400000}[tf[-1]]
            data = [[tick, '10', '12', '9', '11', '100'] for tick in range(begin, end + 1, step)]
        result = io.BytesIO(json.dumps(data).encode())
        result.headers = {'X-MBX-USED-WEIGHT-1M': '1'}
        return result

    monkeypatch.setattr(urllib.request, 'urlopen', response)
    return calls


def test_only_explicit_acquisition_fetches_and_uses_isolated_cache(import_material, tmp_path, http_boundary):
    _, _, inventory, _, _ = import_material
    config_module = importlib.import_module('live_trading_indicators.config')
    original_home = config_module.get_home_folder
    original_timeout = socket.getdefaulttimeout()
    cache, output = tmp_path / 'cache', tmp_path / 'result'
    assert http_boundary == []
    result = fetch_inputs(inventory, output, cache, ROOT)
    assert result['unresolved'] == []
    assert len(result['datasets']) == 1 and len(result['bindings']) == 2
    assert len(http_boundary) > 0
    dataset = result['datasets'][0]
    assert dataset['lti_commit'] == BASE and dataset['provenance'] == 'reconstructed'
    assert dataset['requested_range'] == ['2022-01-01', '2022-01-01']
    assert dataset['preprocessing']['with_incomplete_bar'] is False
    data = validate_dataset(dataset, output, 'acquisition')
    assert np.array_equal(data['time'], 1640995200000 + np.arange(24) * 3600000)
    for name, expected in [('open', 10.), ('high', 12.), ('low', 9.), ('close', 11.)]:
        assert np.array_equal(data[name], np.full(24, expected))
    assert np.all(data['volume'] > 0)
    assert cache.is_dir() and (output / 'index.json').is_file()
    assert config_module.get_home_folder is original_home
    assert socket.getdefaulttimeout() == original_timeout
    previous_calls = len(http_boundary)
    resumed = fetch_inputs(inventory, output, cache, ROOT, resume=True)
    assert resumed['bindings'] == result['bindings']
    assert len(http_boundary) == previous_calls, 'Resume must validate and reuse existing inputs'


def test_acquisition_only_selects_exact_requested_filename(import_material, tmp_path, http_boundary):
    _, _, inventory, _, _ = import_material
    name = inventory['files'][0]['filename']
    result = fetch_inputs(inventory, tmp_path / 'out', tmp_path / 'cache', ROOT, only={name})
    assert set(result['bindings']) == {name}
    assert result['unresolved'] == []
    assert http_boundary


def test_unknown_selection_fails_before_http(import_material, tmp_path, http_boundary):
    _, _, inventory, _, _ = import_material
    with pytest.raises(CorpusError, match='not-a-scenario'):
        fetch_inputs(inventory, tmp_path / 'out', tmp_path / 'cache', ROOT, only={'not-a-scenario'})
    assert http_boundary == []


def test_wrong_source_commit_fails_before_http(import_material, tmp_path, http_boundary):
    _, _, inventory, _, _ = import_material
    inventory['source_commit'] = '0' * 40
    with pytest.raises(CorpusError, match='acquire'):
        fetch_inputs(inventory, tmp_path / 'out', tmp_path / 'cache', ROOT)
    assert http_boundary == []


@pytest.mark.parametrize('error_kind', ['timeout', 'denied'])
def test_failed_http_becomes_explicit_unresolved_and_restores_configuration(import_material, tmp_path, monkeypatch, error_kind):
    _, _, inventory, _, _ = import_material
    config_module = importlib.import_module('live_trading_indicators.config')
    original_home = config_module.get_home_folder
    original_timeout = socket.getdefaulttimeout()
    calls = []

    def fail_http(url, **kwargs):
        calls.append(url)
        if error_kind == 'timeout':
            raise TimeoutError('independent fixture timeout')
        raise urllib.error.HTTPError(url, 451, 'denied fixture', {}, None)

    monkeypatch.setattr(urllib.request, 'urlopen', fail_http)
    result = fetch_inputs(inventory, tmp_path / 'out', tmp_path / 'cache', ROOT)
    assert len(result['unresolved']) == 2 and result['bindings'] == {} and result['datasets'] == []
    assert {e['legacy_filename'] for e in result['unresolved']} == {f['filename'] for f in inventory['files']}
    assert all(('TimeoutError' if error_kind == 'timeout' else '451') in e['reason'] for e in result['unresolved'])
    assert calls
    assert config_module.get_home_folder is original_home and socket.getdefaulttimeout() == original_timeout


def test_incomplete_ohlcv_length_cannot_become_a_pair(import_material, tmp_path, http_boundary):
    _, _, inventory, _, _ = import_material
    for entry in inventory['files']:
        entry['rows'] = 23
    result = fetch_inputs(inventory, tmp_path / 'out', tmp_path / 'cache', ROOT)
    assert result['datasets'] == [] and result['bindings'] == {}
    assert len(result['unresolved']) == 2
    assert all('length' in e['reason'] for e in result['unresolved'])


def test_resume_revalidates_cached_files_before_any_fetch(import_material, tmp_path, http_boundary):
    _, _, inventory, _, _ = import_material
    output, cache = tmp_path / 'out', tmp_path / 'cache'
    result = fetch_inputs(inventory, output, cache, ROOT)
    calls = len(http_boundary)
    path = output / result['datasets'][0]['path']
    path.write_bytes(b'corrupt cached NPZ')
    with pytest.raises(CorpusError, match='resume:'):
        fetch_inputs(inventory, output, cache, ROOT, resume=True)
    assert len(http_boundary) == calls


def test_acquire_cli_requires_explicit_subcommand(import_material, tmp_path, http_boundary):
    from tools.testdata.__main__ import main
    from .helpers import write_json
    _, _, inventory, _, _ = import_material
    path = tmp_path / 'inventory.json'
    write_json(path, inventory)
    with pytest.raises(SystemExit) as error:
        main([])
    assert error.value.code == 2 and http_boundary == []
    assert main(['acquire', '--inventory', str(path), '--source-root', str(ROOT),
                 '--output', str(tmp_path / 'out'), '--cache', str(tmp_path / 'cache'),
                 '--only', inventory['files'][0]['filename']]) == 0
    assert http_boundary
