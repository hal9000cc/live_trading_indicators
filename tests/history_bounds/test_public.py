import datetime as dt
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from urllib.error import URLError

import numpy as np
import pytest

import live_trading_indicators as lti

from live_trading_indicators.exceptions import (
    LTIExceptionBadParameterValue, LTIExceptionBadTimeParameter,
    LTIExceptionBadTimeframeValue, LTIExceptionSymbolNotFound,
)

from .assertions import assert_bounds
from .wire import candle


def test_small_sqlite_round_trip(binance_wire, lti_environment, utc_clock):
    """Small profile: real public OHLCV, Binance adapter, SQL write and reopen."""
    utc_clock.value = '2024-03-01T00:00'
    first = '2024-02-03T21:00'
    last = '2024-02-03T23:00'
    binance_wire.put('spot', 'BTCUSDT', '1h', [candle(first, 0), candle(last)])
    config = {
        'quotation_database': str(lti_environment.work / 'small-profile.sqlite'),
        'restore_empty_bars': False,
    }
    pool = lti.Indicators('binance', first, last, **config)
    cold = pool.OHLCV('btcusdt', '1h')
    np.testing.assert_array_equal(cold.time, np.array(
        [first, '2024-02-03T22:00', last], dtype='datetime64[ms]'))
    np.testing.assert_array_equal(cold.close, [102, np.nan, 102])
    np.testing.assert_array_equal(cold.volume, [0, 0, 7])

    database = Path(config['quotation_database'])
    with closing(sqlite3.connect(f'{database.as_uri()}?mode=ro', uri=True)) as reader:
        assert reader.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert reader.execute('SELECT source, symbol, day FROM quotes JOIN series USING (series_id)').fetchall() == [
            ('binance', 'btcusdt', 19756)
        ]

    reopened = lti.Indicators('binance', first, last, **config)
    cold_calls = len(binance_wire.queries)
    assert cold_calls > 0
    assert reopened.OHLCV('btcusdt', '1h') == cold
    assert len(binance_wire.queries) == cold_calls

    print('TASK019_SMALL ' + json.dumps({
        'import': lti.__file__,
        'python': sys.version.split()[0],
        'lti': lti.__version__,
        'numpy': np.__version__,
        'sqlite': sqlite3.sqlite_version,
        'sqlite_sha256': hashlib.sha256(database.read_bytes()).hexdigest(),
        'sqlite_wire_requests': cold_calls,
        'temp_root': str(lti_environment.root.parent),
    }, sort_keys=True))
    assert_bounds(reopened.history_bounds('btcusdt', '1h'), 'known', first, last)
    assert reopened.OHLCV('btcusdt', '1h') == cold
    print(f'TASK019_SMALL_TOTAL_WIRE {len(binance_wire.queries)}')


@pytest.mark.parametrize('start,end,expected', [
    ('2024-02-01', '2024-02-01', ('empty', None, None)),
    ('2024-02-01', '2024-02-03', ('known', '2024-02-02T04:00', '2024-02-03T23:00')),
    ('2024-02-03', '2024-02-03', ('known', '2024-02-03T23:00', '2024-02-03T23:00')),
    ('2024-02-05', '2024-02-05', ('empty', None, None)),
])
def test_fixed_constructor_ranges(binance_wire, utc_clock, start, end, expected):
    binance_wire.put('spot', 'BTCUSDT', '1h', [
        candle('2024-02-02T04:00'), candle('2024-02-03T23:00', 0),
        candle('2024-02-04T00:00'), candle('2024-02-06T00:00'),
    ])
    pool = lti.Indicators('binance', start, end)
    assert_bounds(pool.history_bounds('btcusdt', '1h'), *expected)


def test_hour_alignment_matches_public_ohlcv(binance_wire, utc_clock):
    utc_clock.value = '2024-03-01T00:00'
    labels = ['2024-02-03T22:00', '2024-02-03T23:00']
    binance_wire.put('spot', 'BTCUSDT', '1h',
                     [candle('2024-02-03T21:00'), *map(candle, labels)])
    pool = lti.Indicators('binance', '2024-02-03T22:37', '2024-02-03T23:15')
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'known', *labels)
    np.testing.assert_array_equal(pool.OHLCV('btcusdt', '1h').time,
                                  np.array(labels, dtype='datetime64[ms]'))


def test_end_only_constructor_keeps_existing_validation():
    with pytest.raises(LTIExceptionBadTimeParameter):
        lti.Indicators('binance', time_end='2024-02-03')


def test_fixed_bounds_ignore_explicit_ohlcv_window(binance_wire, utc_clock):
    first, last = '2024-02-01T00:00', '2024-02-02T23:00'
    binance_wire.put('spot', 'BTCUSDT', '1h', [
        candle('2024-01-31T23:00'), candle(first), candle(last),
        candle('2024-02-03T00:00'),
    ])
    pool = lti.Indicators('binance', '2024-02-01', '2024-02-02')
    before = pool.OHLCV('btcusdt', '1h', first, first).copy()
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'known', first, last)
    assert pool.OHLCV('btcusdt', '1h', first, first) == before


def test_flex_partial_sqlite_and_later_ohlcv_do_not_narrow_bounds(
    binance_wire, utc_clock,
):
    utc_clock.value = '2024-03-01T00:00'
    first, later, last = '2024-02-01T04:00', '2024-02-03T13:00', '2024-02-04T23:00'
    binance_wire.put('spot', 'BTCUSDT', '1h', [
        candle(first), candle(later), candle(last),
    ])
    pool = lti.Indicators('binance', restore_empty_bars=True)
    assert binance_wire.queries == []
    with pytest.raises(LTIExceptionBadTimeParameter, match='No time begin'):
        pool.OHLCV('btcusdt', '1h')

    original = pool.OHLCV('btcusdt', '1h', later, later).copy()
    assert original.close.tolist() == [102]
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'known', first, last)
    assert pool.OHLCV('btcusdt', '1h', later, later) == original
    assert pool.OHLCV('btcusdt', '1h', last, last).close.tolist() == [102]
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'known', first, last)


@pytest.mark.parametrize('include,last', [
    (False, '2024-02-06T05:00'),
    (True, '2024-02-06T06:00'),
])
@pytest.mark.parametrize('start', [None, '2024-02-06T04:00'], ids=['global', 'live'])
def test_current_candle_uses_one_observation(binance_wire, utc_clock, include, last, start):
    first = '2024-02-06T04:00'
    binance_wire.put('spot', 'BTCUSDT', '1h', [
        candle(first), candle('2024-02-06T05:00'), candle('2024-02-06T06:00', 0),
        candle('2024-02-06T07:00'),
    ])
    pool = lti.Indicators('binance', start, with_incomplete_bar=include)
    utc_clock.observations = iter([
        dt.datetime.fromisoformat('2024-02-06T06:59:59.999'),
    ])
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'known', first, last)


@pytest.mark.parametrize('timeframe', ['garbage', None])
def test_invalid_timeframe_uses_lti_validation(binance_wire, timeframe):
    pool = lti.Indicators('binance')
    with pytest.raises(LTIExceptionBadTimeframeValue):
        pool.history_bounds('btcusdt', timeframe)
    assert binance_wire.queries == []


def test_bad_symbol_type_and_unlisted_instrument(binance_wire):
    pool = lti.Indicators('binance')
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.history_bounds(['btcusdt'], '1h')
    with pytest.raises(LTIExceptionSymbolNotFound, match='notreal'):
        pool.history_bounds('notreal', '1h')


def test_binance_transport_error_is_visible(binance_wire):
    def outage(query, rows):
        raise URLError('controlled timeout in klines')

    binance_wire.response_override = outage
    pool = lti.Indicators('binance', request_trys=1)
    with pytest.raises(URLError, match='controlled timeout in klines'):
        pool.history_bounds('btcusdt', '1h')
    assert len(binance_wire.queries) == 1


@pytest.mark.parametrize('mutation', ['first', 'last', 'status', 'constructor', 'fill'])
def test_bounds_comparator_rejects_mutated_output(mutation):
    first = np.datetime64('2024-02-01T04:00', 'ms')
    last = np.datetime64('2024-02-03T23:00', 'ms')
    result = SimpleNamespace(status='known', first_available_time=first,
                             last_available_time=last)
    assert_bounds(result, 'known', str(first), str(last))
    if mutation == 'first':
        result.first_available_time = np.datetime64('2024-02-01T05:00', 'ms')
    elif mutation == 'last':
        result.last_available_time = np.datetime64('2024-02-03T22:00', 'ms')
    elif mutation == 'status':
        result.status = 'unknown'
    elif mutation == 'constructor':
        result.first_available_time = last
    else:
        result.last_available_time = np.datetime64('2024-02-04T00:00', 'ms')
    with pytest.raises(AssertionError):
        assert_bounds(result, 'known', str(first), str(last))
