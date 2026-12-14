"""`out.parameters` must carry every setting needed to repeat the calculation on another pool.

Expectations come from the published call form and from `lti.metadata()`, never from the
implementation. For every built-in `IndicatorData` result the dictionary `out.parameters` holds all
the settings listed in `metadata(name)['parameters']`, and repeating the same method with
`**out.parameters` on a second independent pool over the same history and the same window
reproduces every row, shape, absence mask and pivot kind. The data source, the symbol, the call
timeframe, the dates and the way range bars are built stay external context and never enter the
dictionary; the original `OHLCV` answer has its own `OHLCV_data` interface and is out of scope.
A result may report a normalized setting that names what it really used: `ADX(period=14,
smooth=None)` keeps `smooth=14`, and replacing that value with `None` to fit the signature is
exactly the information loss this contract forbids.

On the reported call ZigZag kept `type` and `pivot_legs` out of the dictionary, so
`second.ZigZag(**first.parameters)` answered a `type='close'` zigzag as `high_low`. The ZigZag
matrix here runs on a hand-built non-flat hourly history where every price source turns on its own
bars: a lost `type` moves the replayed corners and cannot pass.

`lti.indicators_list()` names 46 entries; 45 of them answer with `IndicatorData` and join this
sweep. The comparison and the replay use the called method name, because a result may still carry
an older `out.name`.
"""
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from drawing_metadata.fixtures_data import SYMBOL, hourly_rows, minute_rows
from support.source import LocalSource

INDICATOR_DATA_NAMES = [name for name in lti.indicators_list() if name != 'OHLCV']
LOWER_TIMEFRAME = ('OHLCVM', 'VolumeClusters')
OFFLINE_NAMES = [name for name in INDICATOR_DATA_NAMES if name not in LOWER_TIMEFRAME]

# The smallest arguments that calculate on the 96-bar hourly fixture; every other name computes
# with its published defaults.
SETTINGS = {
    'EMA': {'period': 5},
    'FibonacciRetracement': {'deviation': 0.0, 'pivot_legs': 2},
    'MA': {'period': 5},
    'MACD': {'period_short': 12, 'period_long': 26, 'period_signal': 9},
    'RSI': {'period': 7},
    'SMA': {'period': 5},
    'TEMA': {'period': 5},
    'TRIX': {'period': 5},
    'VWMA': {'period': 5},
}

# A 30-bar hourly history built by hand for the ZigZag matrix. Close walks up 100 -> 116, down to
# 91, up to 111, down to 86, up to 106 and down to 81; open is the previous close, so its turns sit
# one bar later. Bars 3, 13 and 23 spike 6 above the body and bars 8, 18 and 28 dig 7 below it, so
# the high and the low rows reach their own extremes on other bars than the open and the close row.
MID = [100, 104, 108, 112, 116, 111, 106, 101, 96, 91,
       95, 99, 103, 107, 111, 106, 101, 96, 91, 86,
       90, 94, 98, 102, 106, 101, 96, 91, 86, 81]
PRICE_TYPES = ('high_low', 'open', 'high', 'low', 'close')
PIVOT_LEGS = 10


def swing_history():
    n_bars = len(MID)
    close = np.array(MID, dtype=float)
    open_ = np.empty(n_bars, dtype=float)
    open_[0] = close[0] - 1.0
    open_[1:] = close[:-1]
    high = np.maximum(open_, close) + np.array([6.0 if bar in (3, 13, 23) else 1.0 for bar in range(n_bars)])
    low = np.minimum(open_, close) - np.array([7.0 if bar in (8, 18, 28) else 1.0 for bar in range(n_bars)])

    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + np.arange(n_bars) * np.timedelta64(60, 'm'),
        'open': open_, 'high': high, 'low': low, 'close': close, 'volume': np.full(n_bars, 25.0),
    })


def corners(out):
    """The accepted vertices as (bar, price, kind); the kind is the value of pivot_types."""
    pivots = np.asarray(out.data['pivots'], dtype=float)
    kinds = np.asarray(out.data['pivot_types'], dtype=int)
    return [(int(bar), float(pivots[bar]), int(kinds[bar])) for bar in np.flatnonzero(kinds != 0)]


def assert_rows_equal(expected, actual):
    # A fresh calculation, never a second reference to the same result or to its arrays.
    assert actual is not expected
    assert actual.data is not expected.data
    assert list(actual.series_names()) == list(expected.series_names())
    np.testing.assert_array_equal(actual.time, expected.time)
    assert actual.time.dtype == expected.time.dtype
    for field in expected.series_names():
        left, right = expected.data[field], actual.data[field]
        assert right is not left, f'{field}: the replay returned the cached array'
        assert right.shape == left.shape, (field, left.shape, right.shape)
        assert right.dtype == left.dtype, (field, left.dtype, right.dtype)
        np.testing.assert_array_equal(np.isnan(right), np.isnan(left), err_msg=f'{field}: NaN masks differ')
        np.testing.assert_array_equal(right, left, strict=True, err_msg=field)


@pytest.fixture
def offline_pools():
    from core.inputs import frame

    quotes = frame(96)
    return [lti.Indicators(quotes, print_log=False), lti.Indicators(quotes, print_log=False)]


@pytest.fixture
def swing_pools():
    quotes = swing_history()
    return [lti.Indicators(quotes, print_log=False), lti.Indicators(quotes, print_log=False)]


@pytest.fixture
def aggregator_pools(monkeypatch, lti_environment):
    """Two independent online pools over one local source with a real lower timeframe."""
    minutes = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): minutes, (SYMBOL, '1h'): hourly_rows(minutes)}],
                         history_start='2024-01-01')
    source_id = source.install(monkeypatch)
    pools = []
    for tag in ('first', 'second'):
        pool = lti.Indicators(source_id, '2024-01-01', '2024-01-10', print_log=False,
                              quotation_database=str(lti_environment.work / f'replay-{tag}.sqlite'))
        pools.append(pool)
    yield pools
    for pool in pools:
        pool.source_data.sql_bars_cache.sl3base.close()


def test_the_sweep_names_the_built_in_indicator_data_results():
    assert len(lti.indicators_list()) == 46
    assert len(INDICATOR_DATA_NAMES) == 45
    assert len(OFFLINE_NAMES) == 45 - len(LOWER_TIMEFRAME)
    assert set(OFFLINE_NAMES) | set(LOWER_TIMEFRAME) | {'OHLCV'} == set(lti.indicators_list())


@pytest.mark.parametrize('name', OFFLINE_NAMES)
def test_result_settings_hold_every_catalog_setting(name, offline_pools):
    out = getattr(offline_pools[0], name)(**SETTINGS.get(name, {}))
    assert isinstance(out, lti.IndicatorData)

    assert set(out.parameters) == set(lti.metadata(name)['parameters'])
    assert not ({'indicators', 'symbol', 'timeframe', 'time_begin', 'time_end', 'out_for_grow'}
                & set(out.parameters))


@pytest.mark.parametrize('name', OFFLINE_NAMES)
def test_replay_from_parameters_on_an_independent_pool(name, offline_pools):
    first = getattr(offline_pools[0], name)(**SETTINGS.get(name, {}))
    again = getattr(offline_pools[1], name)(**dict(first.parameters))

    assert isinstance(again, lti.IndicatorData)
    assert dict(again.parameters) == dict(first.parameters)
    assert_rows_equal(first, again)


@pytest.mark.parametrize('name', ['OBV', 'VWAP'])
def test_indicators_without_settings_replay_through_an_empty_dictionary(name, offline_pools):
    first = getattr(offline_pools[0], name)()

    assert lti.metadata(name)['parameters'] == []
    assert dict(first.parameters) == {}

    again = getattr(offline_pools[1], name)(**dict(first.parameters))
    assert_rows_equal(first, again)


def test_adx_keeps_the_smooth_window_it_used_and_replays_it(offline_pools):
    first = offline_pools[0].ADX(period=14, smooth=None)

    assert first.parameters['period'] == 14
    assert first.parameters['smooth'] == 14
    assert type(first.parameters['smooth']) is int

    again = offline_pools[1].ADX(**dict(first.parameters))
    assert_rows_equal(first, again)

    other = offline_pools[1].ADX(period=14, smooth=3)
    assert not np.array_equal(other.adx, first.adx, equal_nan=True), \
        'the history must answer differently for another smoothing window'


@pytest.mark.parametrize('name', LOWER_TIMEFRAME)
def test_aggregations_replay_on_a_fresh_pool_with_the_lower_timeframe(name, aggregator_pools):
    first = getattr(aggregator_pools[0], name)(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=5)

    assert isinstance(first, lti.IndicatorData)
    assert set(first.parameters) == set(lti.metadata(name)['parameters'])

    again = getattr(aggregator_pools[1], name)(SYMBOL, '1h', **dict(first.parameters))
    assert_rows_equal(first, again)


# --------------------------------------------------------------------- ZigZag settings matrix

def test_the_swing_history_gives_every_price_source_its_own_corners(swing_pools):
    pool = swing_pools[0]

    for pivot_legs in (None, PIVOT_LEGS):
        results = {price_type: tuple(corners(pool.ZigZag(delta=0.05, type=price_type,
                                                         pivot_legs=pivot_legs)))
                   for price_type in PRICE_TYPES}
        assert len(set(results.values())) == len(PRICE_TYPES), \
            f'the history must separate every source in the pivot_legs={pivot_legs} mode'
        assert results['close'] != results['high_low'], \
            'a replay that lost type would answer high_low here and must be caught'


@pytest.mark.parametrize('price_type', PRICE_TYPES)
@pytest.mark.parametrize('pivot_legs', [None, PIVOT_LEGS])
@pytest.mark.parametrize('end_points', [False, True])
def test_zigzag_replays_every_source_and_mode_from_its_parameters(swing_pools, price_type,
                                                                  pivot_legs, end_points):
    first = swing_pools[0].ZigZag(delta=0.05, type=price_type, end_points=end_points,
                                  pivot_legs=pivot_legs)

    assert dict(first.parameters) == {'delta': 0.05, 'depth': 1, 'type': price_type,
                                      'end_points': end_points, 'pivot_legs': pivot_legs}
    assert set(first.parameters) == set(lti.metadata('ZigZag')['parameters'])

    again = swing_pools[1].ZigZag(**dict(first.parameters))

    assert_rows_equal(first, again)
    assert corners(again) == corners(first)
    for row in ('pivot_highs', 'pivot_lows'):
        if row in first.data:
            np.testing.assert_array_equal(np.isnan(again.data[row]), np.isnan(first.data[row]))
            np.testing.assert_array_equal(again.data[row], first.data[row], strict=True)


def test_zigzag_omitted_type_and_pivot_legs_are_recorded_as_the_defaults(swing_pools):
    pool = swing_pools[0]

    omitted = pool.ZigZag()
    explicit = pool.ZigZag(delta=0.02, depth=1, type='high_low', end_points=False, pivot_legs=None)

    assert dict(omitted.parameters) == {'delta': 0.02, 'depth': 1, 'type': 'high_low',
                                        'end_points': False, 'pivot_legs': None}
    assert dict(omitted.parameters) == dict(explicit.parameters)

    replay = swing_pools[1].ZigZag(**dict(omitted.parameters))
    assert_rows_equal(explicit, replay)


def test_zigzag_numpy_pivot_legs_keeps_the_accepted_integer_normalization(swing_pools):
    first = swing_pools[0].ZigZag(delta=0.05, type='close', pivot_legs=np.int64(PIVOT_LEGS))

    assert first.parameters['pivot_legs'] == PIVOT_LEGS
    assert type(first.parameters['pivot_legs']) is int

    again = swing_pools[1].ZigZag(**dict(first.parameters))
    assert again.parameters == first.parameters
    assert_rows_equal(first, again)


@pytest.mark.parametrize('pivot_legs', [None, PIVOT_LEGS])
def test_zigzag_slice_and_copy_repeat_the_full_calculation_with_the_same_slice(swing_pools,
                                                                               pivot_legs):
    first = swing_pools[0].ZigZag(delta=0.05, type='close', end_points=True, pivot_legs=pivot_legs)
    window = slice(6, 26)

    part = first[window]
    assert dict(part.parameters) == dict(first.parameters)
    assert dict(first.copy().parameters) == dict(first.parameters)

    again_part = swing_pools[1].ZigZag(**dict(first.parameters))[window]
    assert_rows_equal(part, again_part)
