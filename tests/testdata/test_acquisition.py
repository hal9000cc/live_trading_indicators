"""Acquisition uses real LTI/config/cache; only the HTTP transport is replaced.

Every run executes the current checkout's preparation code. The frozen
processing pin is shifted to the current clean HEAD per test (see the
``pinned_to_head`` fixture); the shipped pin and all Git checks stay active.
"""
import importlib
import io
from pathlib import Path
import socket
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
import pytest

from tools.testdata.prepare import PREPROCESSING, fetch_inputs, import_corpus
from tools.testdata.schema import CorpusError, validate_dataset
from .helpers import write_json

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


def test_only_explicit_acquisition_fetches_and_uses_isolated_cache(import_material, pinned_to_head, tmp_path,
                                                                    http_boundary):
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
    assert result['lti_commit'] == dataset['lti_commit'] == pinned_to_head
    assert dataset['provenance'] == 'reconstructed'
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


def test_acquisition_only_selects_exact_requested_filename(import_material, pinned_to_head, tmp_path,
                                                           http_boundary):
    _, _, inventory, _, _ = import_material
    name = inventory['files'][0]['filename']
    result = fetch_inputs(inventory, tmp_path / 'out', tmp_path / 'cache', ROOT, only={name})
    assert set(result['bindings']) == {name}
    assert result['unresolved'] == []
    assert http_boundary


def test_content_dedup_retains_each_request_through_import_and_resume(import_material, pinned_to_head, tmp_path,
                                                                      http_boundary):
    archive, _, inventory, _, _ = import_material
    inventory['files'][1]['candidates'][0]['symbol'] = 'BTCUSDT'
    output, cache = tmp_path / 'fetched', tmp_path / 'cache'
    acquired = fetch_inputs(inventory, output, cache, ROOT)
    assert acquired['unresolved'] == []
    assert len(acquired['datasets']) == 2
    assert len({item['id'] for item in acquired['datasets']}) == 2
    assert len({item['path'] for item in acquired['datasets']}) == 1
    assert len(list(output.glob('*.npz'))) == 1
    by_id = {item['id']: item for item in acquired['datasets']}
    for entry in inventory['files']:
        record = by_id[acquired['bindings'][entry['filename']]]
        assert record['symbol'] == entry['candidates'][0]['symbol']
    report = import_corpus(inventory, archive, output / 'index.json',
                           tmp_path / 'corpus', tmp_path / 'report.json')
    assert report['unresolved'] == []
    assert report['validation'] == {'datasets': 1, 'cases': 2}
    calls = len(http_boundary)
    resumed = fetch_inputs(inventory, output, cache, ROOT, resume=True)
    assert resumed['datasets'] == acquired['datasets']
    assert resumed['bindings'] == acquired['bindings']
    assert len(http_boundary) == calls
    # A partially populated index must not duplicate a request's metadata.
    missing = inventory['files'][1]['filename']
    del resumed['bindings'][missing]
    write_json(output / 'index.json', resumed)
    resumed = fetch_inputs(inventory, output, cache, ROOT, resume=True)
    assert resumed['datasets'] == acquired['datasets']
    assert resumed['bindings'] == acquired['bindings']
    first, second = [entry['filename'] for entry in inventory['files']]
    resumed['bindings'][first] = resumed['bindings'][second]
    write_json(output / 'index.json', resumed)
    with pytest.raises(CorpusError, match='request does not match'):
        import_corpus(inventory, archive, output / 'index.json',
                      tmp_path / 'tampered', tmp_path / 'tampered-report.json')


def test_preprocessing_matches_effective_settings_with_existing_cache_config(
        import_material, pinned_to_head, tmp_path, http_boundary, monkeypatch):
    _, _, inventory, _, _ = import_material
    cache = tmp_path / 'cache'
    cache.mkdir()
    settings = {'restore_empty_bars': False, 'max_empty_bars_fraction': 0.25,
                'max_empty_bars_consecutive': 3, 'endpoints_required': True}
    write_json(cache / 'config.json', settings)
    lti = importlib.import_module('live_trading_indicators')
    original = lti.Indicators
    observed = []

    def observe(*args, **kwargs):
        instance = original(*args, **kwargs)
        observed.append({name: instance.config[name] for name in settings})
        return instance

    monkeypatch.setattr(lti, 'Indicators', observe)
    acquired = fetch_inputs(inventory, tmp_path / 'out', cache, ROOT)
    assert acquired['unresolved'] == []
    policy = {name: PREPROCESSING[name] for name in settings}
    assert observed and all(actual == policy for actual in observed)
    assert all({name: record['preprocessing'][name] for name in settings} == policy
               for record in acquired['datasets'])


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
def test_failed_http_becomes_explicit_unresolved_and_restores_configuration(
        import_material, pinned_to_head, tmp_path, monkeypatch, error_kind):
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


def test_incomplete_ohlcv_length_cannot_become_a_pair(import_material, pinned_to_head, tmp_path, http_boundary):
    _, _, inventory, _, _ = import_material
    for entry in inventory['files']:
        entry['rows'] = 23
    result = fetch_inputs(inventory, tmp_path / 'out', tmp_path / 'cache', ROOT)
    assert result['datasets'] == [] and result['bindings'] == {}
    assert len(result['unresolved']) == 2
    assert all('length' in e['reason'] for e in result['unresolved'])


def test_resume_revalidates_cached_files_before_any_fetch(import_material, pinned_to_head, tmp_path,
                                                          http_boundary):
    _, _, inventory, _, _ = import_material
    output, cache = tmp_path / 'out', tmp_path / 'cache'
    result = fetch_inputs(inventory, output, cache, ROOT)
    calls = len(http_boundary)
    path = output / result['datasets'][0]['path']
    path.write_bytes(b'corrupt cached NPZ')
    with pytest.raises(CorpusError, match='resume:'):
        fetch_inputs(inventory, output, cache, ROOT, resume=True)
    assert len(http_boundary) == calls


def test_acquire_cli_requires_explicit_subcommand(import_material, pinned_to_head, tmp_path, http_boundary):
    from tools.testdata.__main__ import main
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
