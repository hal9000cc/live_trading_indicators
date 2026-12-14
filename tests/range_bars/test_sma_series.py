"""TASK-053 deep numeric check: series.OHLCV() plus series.SMA(period=20).

SMA windows count consecutive Range-bar ROWS (including rows sharing one time
stamp), warmup is 19 NaN rows, and sub-range queries keep the history built
from the fixed construction start. Expected values are an independent scalar
running mean over the delivered closes.
"""

import re

from unittest.mock import Mock

import numpy as np
import pytest

import live_trading_indicators as lti
import _oracle
from series_helpers import assert_series

DAY = '2022-07-01'
SYMBOL = 'btcusdt'
M = np.timedelta64(1, 'm')


def at(hhmm):
    return np.datetime64(f'{DAY}T{hhmm}', 'ms')


def swing_rows(count=45, first='09:00'):
    """Deterministic wide swings: several range bars complete per candle."""
    rows = []
    first_ms = at(first)
    for i in range(count):
        base = 100.0 + (i % 4) * 0.3
        if i % 2 == 0:
            prices = (base, base + 2.6, base - 1.7, base - 1.5, 4.0)
        else:
            prices = (base, base + 1.7, base - 2.6, base - 1.5, 4.0)
        rows.append((first_ms + i * M, *prices))
    return rows


def scalar_sma(values, period=20):
    values = [float(v) for v in values]
    out = [np.nan] * len(values)
    for i in range(period - 1, len(values)):
        out[i] = sum(values[i - period + 1:i + 1]) / period
    return out


def test_sma20_rows_warmup_and_duplicates(offline_pools):
    rows = swing_rows()
    series = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)
    bars = series.OHLCV()
    assert len(bars) > 20, f'need more than 20 range bars, got {len(bars)}'
    # Multiple rows share one stamp (several bars complete inside one candle).
    stamps = np.asarray(bars.available_at)
    assert len(np.unique(stamps)) < len(bars)
    sma = series.SMA(period=20)
    assert len(sma) == len(bars)
    np.testing.assert_array_equal(sma.time, np.asarray(bars.time))
    assert sma.time.dtype == np.dtype('datetime64[ms]')
    expected = scalar_sma(bars.close, 20)
    actual = np.asarray(sma.sma, dtype='float64')
    assert np.all(np.isnan(actual[:19])), 'warmup rows must be NaN'
    assert np.all(np.isfinite(actual[19:])), 'every row after warmup is defined'
    np.testing.assert_allclose(actual[19:], np.asarray(expected)[19:],
                               rtol=0, atol=1e-12)
    # The oracle series agrees with the product row by row, stamps included.
    assert_series(bars, _oracle.closed_rows(_oracle.build_timed(rows, 1.0, M)))


def test_sma_window_counts_rows_not_distinct_times(offline_pools):
    # A window at row index 30 must average rows 11..30 of the delivered series,
    # including rows that share timestamps.
    rows = swing_rows()
    series = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)
    bars = series.OHLCV()
    assert len(bars) > 30
    close = np.asarray(bars.close, dtype='float64')
    sma = series.SMA(period=20)
    assert float(sma.sma[30]) == float(np.sum(close[11:31]) / 20)
    dup_positions = np.flatnonzero(np.diff(np.asarray(bars.available_at))
                                   == np.timedelta64(0, 'ms'))
    assert dup_positions.size > 0
    # The row right after a shared stamp still averages raw rows, no dedup.
    pos = int(dup_positions[0]) + 1
    if pos >= 19:
        assert float(sma.sma[pos]) == float(np.sum(close[pos - 19:pos + 1]) / 20)


def test_sma_subrange_keeps_history(offline_pools):
    rows = swing_rows()
    series = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)
    full_bars = series.OHLCV()
    full_sma = series.SMA(period=20)
    split = at('09:25')
    end = at('09:46')
    window_bars = series.OHLCV(split, end)
    window_sma = series.SMA(split, end, period=20)
    available = np.asarray(full_bars.available_at)
    mask = (available >= split) & (available <= end)
    assert mask.any()
    np.testing.assert_array_equal(window_bars.time, np.asarray(full_bars.time)[mask])
    np.testing.assert_array_equal(window_sma.time, np.asarray(full_sma.time)[mask])
    np.testing.assert_allclose(np.asarray(window_sma.sma, dtype='float64'),
                               np.asarray(full_sma.sma, dtype='float64')[mask],
                               rtol=0, atol=1e-12)
    # The first 19 rows of the slice need history before the left boundary.
    # From row 20 onward the full and window-local averages use the same rows.
    close = np.asarray(window_bars.close, dtype='float64')
    assert len(close) > 30, 'sub-range must stay long for this comparison'
    naive = np.asarray(scalar_sma(close, 20), dtype='float64')
    windowed = np.asarray(window_sma.sma, dtype='float64')
    defined = np.isfinite(naive)
    assert defined.any()
    assert np.isnan(naive[:19]).all()
    assert np.all(np.isfinite(windowed)), 'history makes the whole sub-range warm'
    expected = np.asarray(scalar_sma(full_bars.close, 20), dtype='float64')[mask]
    np.testing.assert_allclose(windowed, expected, rtol=0, atol=1e-12)
    np.testing.assert_allclose(windowed[defined], naive[defined], rtol=0, atol=1e-12)


def assert_period_bound(message):
    # The public entry names the setting and where its accepted domain starts.
    assert 'period' in message, message
    assert re.search(r'(?<![\d.])1(?![\d])', message), f'the bound 1 is missing: {message}'


@pytest.mark.parametrize('period', [0, -1])
@pytest.mark.parametrize('warm', [False, True], ids=['cold-series', 'warm-series'])
def test_sma_period_below_one_is_refused_on_range_bars(offline_pools, period, warm):
    # The supported Range Bars entry gives the same diagnostic as a plain pool: an integer window
    # below 1 never reaches the window arithmetic, warm cache included.
    series = offline_pools(swing_rows()).range_bars(SYMBOL, range_size=1.0)
    if warm:
        assert len(series.SMA(period=20)) > 20

    with pytest.raises(lti.LTIExceptionBadParameterValue) as error:
        series.SMA(period=period)

    assert_period_bound(str(error.value))


@pytest.mark.parametrize('period', [0, -1, np.int64(0), np.int64(-1), np.uint32(0)])
@pytest.mark.parametrize('warm', [False, True], ids=['strict-empty-source', 'warm-series'])
def test_sma_bad_period_precedes_source_and_range_rows(local_source, pools, monkeypatch, period, warm):
    empty = {(SYMBOL, '1m'): []}
    states = [{(SYMBOL, '1m'): swing_rows(count=24 * 60, first='00:00')}, empty] if warm else [empty]
    source = local_source(states)
    series = pools(DAY, DAY, endpoints_required=True).range_bars(SYMBOL, range_size=1.0)
    if warm:
        assert len(series.SMA(period=20)) > 20
        assert source.requests
        source.select(1)

    requests_before = len(source.requests)
    rows = Mock(wraps=series._rows)
    monkeypatch.setattr(series, '_rows', rows)

    with pytest.raises(lti.LTIExceptionBadParameterValue) as error:
        series.SMA(period=period)

    assert_period_bound(str(error.value))
    assert len(source.requests) == requests_before
    rows.assert_not_called()

    if not warm:
        # A legal period must still reach the genuine missing-data error on the same source.
        with pytest.raises(lti.LTIExceptionQuotationDataNotFound):
            series.SMA(period=1)
        assert len(source.requests) == requests_before + 1
        rows.assert_called_once()


def test_sma_period_one_repeats_the_delivered_range_bar_closes(offline_pools):
    rows = swing_rows()
    series = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)

    bars = series.OHLCV()
    sma = series.SMA(period=1)

    assert len(sma) == len(bars)
    np.testing.assert_array_equal(np.asarray(sma.time), np.asarray(bars.time))
    np.testing.assert_array_equal(np.asarray(sma.sma, dtype='float64'),
                                  np.asarray(bars.close, dtype='float64'))
    assert np.isfinite(sma.sma).all(), 'a one row window has no warmup'


def test_sma_after_first_query_order(offline_pools):
    # Warm and cold cache orders produce identical SMA rows on the intersection.
    rows = swing_rows()
    series_a = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)
    sma_full_first = series_a.SMA(period=20)
    sma_window_first = series_a.SMA(at('09:10'), at('09:30'), period=20)
    series_b = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)
    sma_window_new = series_b.SMA(at('09:10'), at('09:30'), period=20)
    sma_full_new = series_b.SMA(period=20)
    np.testing.assert_allclose(np.asarray(sma_full_first.sma, dtype='float64'),
                               np.asarray(sma_full_new.sma, dtype='float64'),
                               rtol=0, atol=1e-12)
    np.testing.assert_array_equal(sma_window_first.time, sma_window_new.time)
    np.testing.assert_allclose(np.asarray(sma_window_first.sma, dtype='float64'),
                               np.asarray(sma_window_new.sma, dtype='float64'),
                               rtol=0, atol=1e-12)
