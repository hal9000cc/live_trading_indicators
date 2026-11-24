"""TASK-053 range_size validation: required, positive, finite.

Rejections must happen as public LTI domain errors, offline-first, without
touching the exchange source. No network or database access occurs in offline
mode by construction.
"""

import numpy as np
import pytest

from live_trading_indicators.exceptions import (LTIException,
                                                LTIExceptionIndicatorNotFound)

SYMBOL = 'btcusdt'
DAY = '2022-07-01'


INVALID_SIZES = [0, 0.0, -1, -2.5, float('nan'), float('inf'), float('-inf'),
                 np.float64('nan'), np.float64('-inf')]


def assert_domain_rejection(excinfo):
    """A real range_size rejection, not a missing-feature artifact.

    On an unimplemented revision pool.range_bars resolves to the generic
    indicator proxy and raises LTIExceptionIndicatorNotFound; that must never
    count as passing a validation test.
    """
    error = excinfo.value
    assert not isinstance(error, LTIExceptionIndicatorNotFound), (
        f'range_bars subject absent, not a size rejection: {error!r}')
    assert isinstance(error, LTIException)


@pytest.mark.parametrize('bad_size', INVALID_SIZES)
def test_range_size_rejected_offline(offline_pools, minute_candles, bad_size):
    pool = offline_pools(minute_candles(f'{DAY}T09:00', [(100.0, 101.0, 99.0, 100.0, 4.0)] * 2))
    with pytest.raises(LTIException) as excinfo:
        pool.range_bars(SYMBOL, range_size=bad_size)
    assert_domain_rejection(excinfo)


@pytest.mark.parametrize('bad_size', INVALID_SIZES)
def test_range_size_rejected_exchange_without_source_access(clock, local_source, pools,
                                                            bad_size):
    rows = [(np.datetime64(f'{DAY}T09:{i:02d}', 'ms'), 100.0, 101.0, 99.0, 100.0, 4.0)
            for i in range(5)]
    source = local_source([{(SYMBOL, '1m'): rows}])
    pool = pools('2022-07-01T09:00', '2022-07-01T09:05')
    before = len(source.requests)
    with pytest.raises(LTIException) as excinfo:
        pool.range_bars(SYMBOL, range_size=bad_size)
    assert_domain_rejection(excinfo)
    assert len(source.requests) == before, 'invalid size must not fetch candles'


def test_range_size_required(offline_pools, minute_candles, clock, local_source, pools):
    pool = offline_pools(minute_candles(f'{DAY}T09:00', [(100.0, 101.0, 99.0, 100.0, 4.0)] * 2))
    with pytest.raises(TypeError, match='range_size'):
        pool.range_bars(SYMBOL)
    rows = [(np.datetime64(f'{DAY}T09:00', 'ms'), 100.0, 101.0, 99.0, 100.0, 4.0)]
    local_source([{(SYMBOL, '1m'): rows}])
    exchange = pools('2022-07-01T09:00', '2022-07-01T09:01')
    with pytest.raises(TypeError, match='range_size'):
        exchange.range_bars(SYMBOL)


@pytest.mark.parametrize('good_size', [0.01, 2.5, 1.0])
def test_valid_positive_finite_sizes_accepted(offline_pools, good_size):
    rows = [(np.datetime64(f'{DAY}T09:0{i}', 'ms'), 100.0, 100.0 + 10 * good_size, 100.0,
             100.0 + 9 * good_size, 4.0) for i in range(5)]
    bars = offline_pools(rows).range_bars(SYMBOL, range_size=good_size).OHLCV()
    # Five wide swings: the first candle closes one bar, each later candle
    # closes two (one down-exit on the open, one up-exit inside), so at least
    # nine completed bars of exactly R width must be published.
    assert len(bars) >= 9
    widths = np.asarray(bars.high, dtype='float64') - np.asarray(bars.low, dtype='float64')
    assert np.allclose(widths, good_size, rtol=0, atol=1e-9)
