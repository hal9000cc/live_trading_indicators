from contextlib import closing
import datetime as dt
from types import ModuleType

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue, LTIExceptionCacheMiss


@pytest.fixture
def local_binance(monkeypatch, lti_environment):
    import json
    from io import BytesIO
    from urllib.parse import parse_qs, urlparse
    from live_trading_indicators import datasources, indicators_set

    attempts = []
    first = np.datetime64('2024-02-02T00:00', 'ms')
    now = np.datetime64('2024-02-04T12:00', 'ms')
    monkeypatch.setattr(datasources, '_utc_now', lambda: now)
    monkeypatch.setattr(indicators_set, '_history_bounds_now', lambda: now)

    def serve(url, timeout=None):
        attempts.append(url)
        parsed = urlparse(url)
        assert parsed.path.endswith('/klines')
        args = parse_qs(parsed.query)
        assert args['symbol'] == ['BTCUSDT'] and args['interval'] == ['1h']
        start = int(args['startTime'][0])
        stop = int(args['endTime'][0])
        base = int(first.astype(np.int64))
        rows = [[base + i * 3600000, 100 + i, 102 + i, 98 + i, 101 + i, i] for i in range(24)
                if start <= base + i * 3600000 <= stop]
        response = BytesIO(json.dumps(rows).encode())
        response.headers = {'X-MBX-USED-WEIGHT-1M': '1'}
        return response

    monkeypatch.setattr('urllib.request.urlopen', serve)
    return attempts, {'quotation_database': str(lti_environment.work / 'local.db'), 'request_trys': 3}


def test_local_pool_matches_warm_ohlcv_and_nested_indicator(local_binance):
    attempts, config = local_binance
    enabled = lti.Indicators('binance', '2024-02-02', '2024-02-02', **config)
    with closing(enabled.source_data.sql_bars_cache.sl3base):
        bars = enabled.OHLCV('btcusdt', '1h')
        sma = enabled.SMA('btcusdt', '1h', period=3)
    assert len(attempts) == 1

    local = lti.Indicators('binance', '2024-02-02', '2024-02-02', cache_only=True, **config)
    with closing(local.source_data.sql_bars_cache.sl3base) as db:
        assert local.OHLCV('btcusdt', '1h') == bars
        assert local.SMA('btcusdt', '1h', period=3) == sma
        assert db.execute('SELECT count(*) FROM quotes').fetchone() == (1,)
        assert db.execute('SELECT count(*) FROM history_start').fetchone() == (0,)
    assert len(attempts) == 1


@pytest.mark.parametrize('warm', [False, True])
def test_local_missing_days_are_diagnostic_and_never_written(local_binance, warm):
    attempts, config = local_binance
    if warm:
        pool = lti.Indicators('binance', '2024-02-02', '2024-02-02', **config)
        with closing(pool.source_data.sql_bars_cache.sl3base):
            pool.OHLCV('btcusdt', '1h')
    wire_count = len(attempts)

    local = lti.Indicators('binance', '2024-02-02', '2024-02-03', cache_only=True, **config)
    with closing(local.source_data.sql_bars_cache.sl3base) as db:
        with pytest.raises(LTIExceptionCacheMiss, match='Local quotation cache') as exc:
            local.OHLCV('btcusdt', '1h')
        assert exc.value.details.reason == 'cache_miss'
        with pytest.raises(LTIExceptionCacheMiss):
            local.SMA('btcusdt', '1h', period=3)
        assert db.execute('SELECT count(*) FROM quotes').fetchone() == (int(warm),)
    assert len(attempts) == wire_count


def test_local_pool_skips_adapter_initialization_and_nested_transport(local_binance):
    attempts, config = local_binance
    source = ModuleType('test_source_initialization_side_effects')

    def attempt_init(*args):
        attempts.append('init')
        pytest.fail('A local pool must not construct an online adapter')

    source.get_source = attempt_init
    local = lti.Indicators(source, '2024-02-02', '2024-02-02', cache_only=True, **config)
    with closing(local.source_data.sql_bars_cache.sl3base):
        for method_flag in (False, True):
            with pytest.raises(LTIExceptionBadParameterValue, match='cache_only and refresh'):
                local.history_bounds('btcusdt', '1h', cache_only=method_flag, refresh=True)
            assert local.history_bounds('btcusdt', '1h', cache_only=method_flag).status == 'unknown'
        with pytest.raises(LTIExceptionCacheMiss):
            local.SMA('btcusdt', '1h', period=3)
    assert attempts == []


def test_dataframe_local_modes_preserve_ohlcv():
    start = dt.datetime(2024, 2, 1)
    frame = pd.DataFrame({'time': [start, start + dt.timedelta(hours=1)],
                          'open': [2, 3], 'high': [3, 4], 'low': [1, 2],
                          'close': [2, 3], 'volume': [0, 1]})
    default = lti.Indicators(frame, symbol='offline')
    local = lti.Indicators(frame, symbol='offline', cache_only=True)
    assert local.OHLCV() == default.OHLCV()
    assert local.history_bounds('offline', '1h') == default.history_bounds('offline', '1h', cache_only=True)


@pytest.mark.parametrize('include, hour', [(False, 2), (True, 3)])
def test_local_live_window_applies_current_opening_policy(local_binance, monkeypatch, include, hour):
    from live_trading_indicators import indicators_set

    attempts, config = local_binance
    writer = lti.Indicators('binance', '2024-02-02', '2024-02-02', **config)
    with closing(writer.source_data.sql_bars_cache.sl3base):
        writer.OHLCV('btcusdt', '1h')

    monkeypatch.setattr(indicators_set, '_history_bounds_now', lambda: np.datetime64('2024-02-02T03:30', 'ms'))
    local = lti.Indicators('binance', '2024-02-02', cache_only=True, with_incomplete_bar=include, **config)
    with closing(local.source_data.sql_bars_cache.sl3base):
        out = local.OHLCV('btcusdt', '1h')
        assert len(out) == hour + 1
        cutoff = np.datetime64(f'2024-02-02T0{hour}:00', 'ms')
        assert out.time[-1] == cutoff
        bounds = local.history_bounds('btcusdt', '1h')
        assert (bounds.status, bounds.first_available_time, bounds.last_available_time) == (
            'known', out.time[0], cutoff)
    assert len(attempts) == 1
