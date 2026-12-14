"""The lower bound of the three published windows, checked on the public entries.

`SMA.period` and the `bars_on_bins` of both aggregating indicators count bars, so an integer below 1
is refused with `LTIExceptionBadParameterValue` naming the setting and where its accepted domain starts,
before the entry divides and before it reads quotes. The catalog publishes the same limit as
`minimum: 1`. A positive value switches nothing else off: the number of price intervals, the
availability of the lower timeframe and the caching of accepted results keep working, and an accepted
call produces the rows the calculation has always produced.
"""
import math
import re
from collections import namedtuple

import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import (LTIExceptionBadParameterValue, LTIExceptionOutOfThePeriod,
                                                LTIExceptionQuotationDataNotFound, LTIExceptionTooLittleData)

from support.source import LocalSource

SYMBOL = 'bounds-sample'

FIRST_MINUTE = np.datetime64('2024-01-01T00:00', 'ms')
FIRST_DAILY_BAR = np.datetime64('2024-02-01', 'ms')
MINUTE = np.timedelta64(1, 'm')
DAY = np.timedelta64(1, 'D')

BELOW_THE_BOUND = ((0, -1)
                   + tuple(kind(value) for kind in (np.int8, np.int16, np.int32, np.int64)
                           for value in (0, -1))
                   + tuple(kind(0) for kind in (np.uint8, np.uint16, np.uint32, np.uint64)))

# What a pool reports when the quotes a legal call needs are not there.
NO_QUOTES = (LTIExceptionQuotationDataNotFound, LTIExceptionTooLittleData, LTIExceptionOutOfThePeriod)

AGGREGATORS = ('OHLCVM', 'VolumeClusters')

LowerPath = namedtuple('LowerPath',
                       'label pool source timeframe low lower_bars rows legal_bins rejected_bins')


def minute_rows(hours=24):
    # One price per hour and a spike minute carrying more volume: the peak interval of a row is unique.
    rows = []
    for index in range(hours * 60):
        base = 100.0 + (index // 60) % 7
        price, volume = (base + 12.0, 6.0) if index % 60 == 59 else (float(base), 3.0)
        rows.append((FIRST_MINUTE + index * MINUTE, price, price, price, price, volume))
    return rows


def hourly_rows(minutes):
    # The hourly candle of sixty minutes: what an exchange answers for the same window.
    rolls = []
    for begin in range(0, len(minutes), 60):
        block = minutes[begin:begin + 60]
        rolls.append((block[0][0], block[0][1], max(row[2] for row in block), min(row[3] for row in block),
                      block[-1][4], math.fsum(row[5] for row in block)))
    return rolls


def daily_rows(days=29):
    # A wide daily range keeps every price interval of a calendar month non-degenerate.
    return [(FIRST_DAILY_BAR + index * DAY, 100.0 + index % 5, 108.0 + index % 5, 98.0 + index % 5,
             101.0 + index % 5, 10.0 + index % 7) for index in range(days)]


@pytest.fixture
def volume_pools(monkeypatch, lti_environment):
    """Local adapters only; LTI keeps its own SQLite cache and does all the calculation."""
    opened = []

    def create(tag, states, start, end):
        source = LocalSource(states, history_start=start)
        database = lti_environment.work / f'bounds-{tag}.sqlite'
        pool = lti.Indicators(source.install(monkeypatch), start, end,
                              quotation_database=str(database), print_log=False)
        opened.append(pool)
        return pool, source

    yield create

    for pool in opened:
        pool.source_data.sql_bars_cache.sl3base.close()


@pytest.fixture
def fixed_lower_timeframe(volume_pools):
    # A 1h candle covers sixty 1m candles, so the divisor leaves 60 // bars_on_bins intervals.
    minutes = minute_rows()
    pool, source = volume_pools('fixed', [{(SYMBOL, '1m'): minutes, (SYMBOL, '1h'): hourly_rows(minutes)}],
                                '2024-01-01', '2024-01-01')
    return LowerPath('fixed', pool, source, '1h', '1m', 60, 24, 5, (31, 60))


@pytest.fixture
def calendar_lower_timeframe(volume_pools):
    # Calendar February 2024 holds twenty-nine 1d candles: 29 // bars_on_bins intervals.
    pool, source = volume_pools('calendar', [{(SYMBOL, '1d'): daily_rows()}], '2024-02-01', '2024-02-29')
    return LowerPath('calendar', pool, source, '1M', '1d', 29, 1, 7, (15, 29))


@pytest.fixture(params=['fixed', 'calendar'], ids=['fixed-1h-1m', 'calendar-1M-1d'])
def lower_path(request):
    return request.getfixturevalue(f'{request.param}_lower_timeframe')


def refuse_quotes(pool, monkeypatch):
    """Turn every quote read of the indicator protocol into a test failure."""

    def deny(*args, **kwargs):
        pytest.fail('the indicator read quotes before the parameter bound was checked')

    monkeypatch.setattr(pool.OHLCV, 'full_data', deny)


def assert_bound_diagnostic(error, setting):
    # The client has to see which setting is wrong and where its accepted domain starts.
    message = str(error)
    assert setting in message, message
    assert re.search(r'(?<![\d.])1(?![\d])', message), f'the bound 1 is missing: {message}'


def aggregate(path, name, **settings):
    arguments = {'timeframe_low': path.low, 'bars_on_bins': path.legal_bins}
    arguments.update(settings)
    return getattr(path.pool, name)(SYMBOL, path.timeframe, **arguments)


# ---------------------------------------------------------------------------- the catalog claim

@pytest.mark.parametrize(('name', 'setting'), [('SMA', 'period'), ('OHLCVM', 'bars_on_bins'),
                                               ('VolumeClusters', 'bars_on_bins')])
def test_the_record_publishes_the_positive_window(name, setting):
    spec = lti.metadata(name)['parameter_specs'][setting]

    assert spec['type'] == 'integer'
    assert spec['minimum'] == 1


def test_the_bound_replaces_nothing_else_in_these_records():
    sma = lti.metadata('SMA')

    assert sma['signature'] == "SMA(period, value='close')"
    assert sma['parameters'] == ['period', 'value']
    assert 'default' not in sma['parameter_specs']['period'], 'period stays a required argument'

    for name in AGGREGATORS:
        spec = lti.metadata(name)['parameter_specs']['bars_on_bins']
        assert spec['default'] == 5, 'the published default of the divisor stays 5'
        assert spec['relations'] == [{'parameters': ['bars_on_bins', 'timeframe_low', 'timeframe'],
                                      'op': 'two_bins_min'}]


# ------------------------------------------------------------------------- SMA on a plain pool

@pytest.mark.parametrize('warm', [False, True], ids=['cold-pool', 'warm-pool'])
@pytest.mark.parametrize('period', BELOW_THE_BOUND)
def test_sma_period_below_one_fails_before_quotes(local_frame, monkeypatch, warm, period):
    pool = lti.Indicators(local_frame, print_log=False)
    if warm:
        assert len(pool.SMA(period=5)) == len(local_frame)

    refuse_quotes(pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.SMA(period=period)

    assert_bound_diagnostic(error.value, 'period')


def test_sma_period_zero_as_a_boolean_is_also_refused(local_frame, monkeypatch):
    # A form control sends False for an empty window: the answer is the same diagnostic instead of
    # the failure of a NumPy window built from zero.
    pool = lti.Indicators(local_frame, print_log=False)
    refuse_quotes(pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.SMA(period=False)

    assert_bound_diagnostic(error.value, 'period')


@pytest.mark.parametrize('value', ['close', 'volume'])
def test_sma_period_one_repeats_the_selected_field(local_frame, value):
    pool = lti.Indicators(local_frame, print_log=False)

    out = pool.SMA(period=1, value=value)

    assert out.series_names() == ['sma']
    assert out.sma.dtype == np.dtype('float64')
    np.testing.assert_array_equal(out.sma, local_frame[value].to_numpy(dtype='float64'))
    np.testing.assert_array_equal(out.time, local_frame.time.to_numpy(dtype='datetime64[ms]'))
    assert np.isfinite(out.sma).all(), 'a one bar window is defined on every bar'


def test_sma_period_two_still_averages_the_pair(local_frame):
    # An independent mean of two closes: the guard must not shift the window or reuse another one.
    pool = lti.Indicators(local_frame, print_log=False)
    close = local_frame.close.to_numpy(dtype='float64')

    out = pool.SMA(period=2)

    expected = np.full(len(close), np.nan)
    expected[1:] = (close[1:] + close[:-1]) / 2
    np.testing.assert_allclose(out.sma, expected, rtol=0, atol=1e-12)


def test_a_valid_sma_window_is_reused_without_a_new_quote_read(local_frame, monkeypatch):
    pool = lti.Indicators(local_frame, print_log=False)
    first = pool.SMA(period=5)

    refuse_quotes(pool, monkeypatch)
    again = pool.SMA(period=5)

    np.testing.assert_array_equal(again.sma, first.sma)


@pytest.mark.parametrize('period, accepted', [(np.int64(5), True), (True, True), (5.0, False)])
def test_the_bound_refuses_no_value_it_accepted_and_admits_no_new_one(local_frame, period, accepted):
    # Only whole numbers below 1 became diagnostics: nothing is converted and the domain of the
    # other types is exactly what it was on the accepted base.
    pool = lti.Indicators(local_frame, print_log=False)

    if not accepted:
        with pytest.raises(TypeError):
            pool.SMA(period=period)
        return

    out = pool.SMA(period=period)
    expected = pool.SMA(period=5 if period == 5 else 1)
    np.testing.assert_array_equal(out.sma, expected.sma)


@pytest.mark.parametrize('integer_type', [np.int8, np.int64, np.uint32, np.uint64])
def test_numpy_integer_sma_boundary_keeps_the_selected_row(local_frame, integer_type):
    pool = lti.Indicators(local_frame, print_log=False)
    out = pool.SMA(period=integer_type(1))

    np.testing.assert_array_equal(out.sma, local_frame.close.to_numpy(dtype='float64'))
    np.testing.assert_array_equal(out.time, local_frame.time.to_numpy(dtype='datetime64[ms]'))


def _sma_cache_target(local_frame, use_range_bars):
    pool = lti.Indicators(local_frame, print_log=False)
    return pool.range_bars('sample', 1.0, timeframe_low='1h') if use_range_bars else pool


@pytest.mark.parametrize('use_range_bars', [False, True], ids=['plain', 'range-bars'])
@pytest.mark.parametrize('first, second', [
    pytest.param({'period': np.int64(5)}, {'period': 5, 'value': 'close'}, id='numpy-to-int-default'),
    pytest.param({'period': 5}, {'period': np.int64(5), 'value': 'close'}, id='int-to-numpy-default'),
    pytest.param({'period': 1}, {'period': True, 'value': 'close'}, id='int-to-bool-default'),
    pytest.param({'period': 5, 'value': 'close'}, {'value': 'close', 'period': np.int64(5)},
                 id='keyword-order'),
])
def test_sma_retains_parameter_types_for_distinct_keyword_forms(local_frame, use_range_bars, first, second):
    target = _sma_cache_target(local_frame, use_range_bars)
    target.SMA(**first)
    out = target.SMA(**second)
    cold = _sma_cache_target(local_frame, use_range_bars).SMA(**second)

    assert type(out.parameters['period']) is type(second['period'])
    np.testing.assert_array_equal(out.sma, cold.sma)
    np.testing.assert_array_equal(out.time, cold.time)
    repeated = target.SMA(**second)
    assert type(repeated.parameters['period']) is type(second['period'])
    assert np.shares_memory(out.sma, repeated.sma)


@pytest.mark.parametrize('use_range_bars', [False, True], ids=['plain', 'range-bars'])
@pytest.mark.parametrize('first, second', [
    pytest.param({'period': 5}, {'period': 5.0, 'value': 'close'}, id='omitted-default'),
    pytest.param({'period': 5, 'value': 'close'}, {'value': 'close', 'period': 5.0}, id='value-first'),
    pytest.param({'value': 'close', 'period': 5}, {'period': 5.0, 'value': 'close'}, id='period-first'),
])
def test_sma_does_not_add_cache_hits_for_float_periods(local_frame, use_range_bars, first, second):
    target = _sma_cache_target(local_frame, use_range_bars)
    target.SMA(**first)
    with pytest.raises(TypeError):
        target.SMA(**second)


@pytest.mark.parametrize('use_range_bars', [False, True], ids=['plain', 'range-bars'])
def test_sma_preserves_the_legacy_equal_key_alias(local_frame, use_range_bars):
    # Equal int/float keys with the same keyword form already shared the cache on the base.
    # The local repair preserves that behavior rather than adding a new float restriction.
    target = _sma_cache_target(local_frame, use_range_bars)
    first = target.SMA(period=5)
    out = target.SMA(period=5.0)
    assert type(out.parameters['period']) is int
    assert np.shares_memory(first.sma, out.sma)


# --------------------------------------------------------- the divisor of both aggregating entries

@pytest.mark.parametrize('warm', [False, True], ids=['cold-pool', 'warm-pool'])
@pytest.mark.parametrize('name', AGGREGATORS)
@pytest.mark.parametrize('bins', BELOW_THE_BOUND)
def test_bars_on_bins_below_one_fails_before_quotes(lower_path, monkeypatch, name, bins, warm):
    if warm:
        assert len(aggregate(lower_path, name)) > 0
        assert lower_path.source.requests, 'the warm pool has really read the local source'
    requests_before = len(lower_path.source.requests)

    refuse_quotes(lower_path.pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        aggregate(lower_path, name, bars_on_bins=bins)

    assert_bound_diagnostic(error.value, 'bars_on_bins')
    assert len(lower_path.source.requests) == requests_before, 'a refused divisor still reached the source'


@pytest.mark.parametrize('bins', [1, 5])
@pytest.mark.parametrize('name', AGGREGATORS)
def test_a_positive_divisor_describes_the_row_it_leaves(lower_path, name, bins):
    out = aggregate(lower_path, name, bars_on_bins=bins)

    intervals = lower_path.lower_bars // bins
    assert len(out) == lower_path.rows
    assert out.mv_price.shape == (lower_path.rows,)
    assert np.isfinite(out.mv_price).all(), 'every row found the interval of its maximum volume'
    if name == 'VolumeClusters':
        assert out.clusters_price.shape == (lower_path.rows, intervals + 1)
        assert out.clusters_volume.shape == (lower_path.rows, intervals)
        np.testing.assert_allclose(out.clusters_volume.sum(axis=1), out.volume, rtol=1e-12, atol=1e-9)


@pytest.mark.parametrize('integer_type', [np.int8, np.int64, np.uint32, np.uint64])
@pytest.mark.parametrize('name', AGGREGATORS)
def test_numpy_integer_divisor_boundary_is_still_accepted(lower_path, name, integer_type):
    out = aggregate(lower_path, name, bars_on_bins=integer_type(1))

    assert len(out) == lower_path.rows
    assert np.isfinite(out.mv_price).all()
    if name == 'VolumeClusters':
        assert out.clusters_volume.shape == (lower_path.rows, lower_path.lower_bars)
        np.testing.assert_allclose(out.clusters_volume.sum(axis=1), out.volume, rtol=1e-12, atol=1e-9)


@pytest.mark.parametrize('name', AGGREGATORS)
def test_a_positive_divisor_leaving_one_interval_is_still_refused(lower_path, name):
    for bins in lower_path.rejected_bins:
        with pytest.raises(LTIExceptionBadParameterValue) as error:
            aggregate(lower_path, name, bars_on_bins=bins)

        message = str(error.value)
        assert 'bars_on_bins' not in message, f'the bound answered for the interval rule: {message}'


@pytest.mark.parametrize('name', AGGREGATORS)
def test_the_divisor_bound_is_checked_before_the_timeframe_pair(fixed_lower_timeframe, name):
    # A form can send a refused divisor together with a refused lower timeframe. The divisor is
    # refused first, so its message names bars_on_bins and not the pair of timeframes.
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        aggregate(fixed_lower_timeframe, name, bars_on_bins=0, timeframe_low='1M')

    assert_bound_diagnostic(error.value, 'bars_on_bins')


@pytest.mark.parametrize('name', AGGREGATORS)
def test_an_unusable_lower_timeframe_is_still_reported_for_a_positive_divisor(fixed_lower_timeframe, name):
    for rejected in ('4h', '1M', '1Y'):
        with pytest.raises(LTIExceptionBadParameterValue) as error:
            aggregate(fixed_lower_timeframe, name, timeframe_low=rejected)

        assert 'bars_on_bins' not in str(error.value), 'the bound rule must not mask the timeframe rules'


@pytest.mark.parametrize('name', AGGREGATORS)
def test_a_positive_divisor_does_not_cancel_the_data_check(volume_pools, name):
    # The parameters are legal and the lower timeframe is empty: the call fails on quotes.
    minutes = minute_rows()
    pool, source = volume_pools('empty-low', [{(SYMBOL, '1m'): [], (SYMBOL, '1h'): hourly_rows(minutes)}],
                                '2024-01-01', '2024-01-01')
    path = LowerPath('empty-low', pool, source, '1h', '1m', 60, 24, 1, (60,))

    with pytest.raises(NO_QUOTES) as error:
        aggregate(path, name, bars_on_bins=1)

    assert 'bars_on_bins' not in str(error.value), 'a legal divisor must not report the bound'


@pytest.mark.parametrize('name', AGGREGATORS)
def test_a_refused_call_leaves_the_cached_row_usable(fixed_lower_timeframe, name):
    # Neither a below the bound value nor a one interval value may disturb the row of a correct call.
    accepted = aggregate(fixed_lower_timeframe, name)
    requests_before = len(fixed_lower_timeframe.source.requests)

    for bins in BELOW_THE_BOUND + fixed_lower_timeframe.rejected_bins:
        with pytest.raises(LTIExceptionBadParameterValue):
            aggregate(fixed_lower_timeframe, name, bars_on_bins=bins)

    again = aggregate(fixed_lower_timeframe, name)
    np.testing.assert_array_equal(again.mv_price, accepted.mv_price)
    assert len(fixed_lower_timeframe.source.requests) == requests_before, 'a rejected call re-read the source'
