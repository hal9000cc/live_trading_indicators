"""The bar-count windows published beyond the three TASK-100 bounds, checked against the catalog.

The M7 table lists 34 settings over 24 indicators whose window counts whole bars. Every one of them
publishes `minimum: 1` in the catalog and refuses an integer below 1 with `LTIExceptionBadParameterValue`
naming the setting and its bound: the refusal happens at the pool dispatch, before the cache, the first
dependent quote read, the Range Bars rows preparation and any nested calculation, so a client reads
`period_atr` from the diagnostic of `Keltner`, `period_signal` from `MACD` and `period` from `ADX`,
never a substituted or downstream name. Python and NumPy signed and unsigned integers share one domain
rule and nothing else is converted. Legal windows keep their historical numbers, including the switch
modes that are not bar counts: `ADL.ma_period=None`, an omitted `ADX.smooth`, the zero signal of `PPO`,
the zero `smooth_d` of `StochRSI`, the zero rolling lengths of `BBW`, signed offsets and the stricter
bounds and period relations of the other entries.
"""

import importlib
import re
import sys
from unittest.mock import Mock
from uuid import uuid4

import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIException, LTIExceptionBadParameterValue, LTIExceptionTooLittleData

from support.source import LocalSource

from .inputs import frame

SYMBOL = 'windows-sample'

# The M7 candidates: every setting here counts bars, so the public entry and the catalog agree on 1.
WINDOW_SETTINGS = {
    'ADL': ('ma_period',),
    'ADX': ('period',),
    'ATR': ('smooth',),
    'Aroon': ('period',),
    'Awesome': ('period_fast', 'period_slow'),
    'BBW': ('period',),
    'BollingerBands': ('period',),
    'CCI': ('period',),
    'Chandelier': ('period',),
    'EMA': ('period',),
    'Ichimoku': ('period_short', 'period_mid', 'period_long'),
    'Keltner': ('period', 'period_atr'),
    'MA': ('period',),
    'MACD': ('period_short', 'period_long', 'period_signal'),
    'MFI': ('period',),
    'ROC': ('period', 'ma_period'),
    'RSI': ('period',),
    'Stochastic': ('period', 'period_d', 'smooth'),
    'Supertrend': ('period',),
    'TEMA': ('period',),
    'TRIX': ('period',),
    'VWMA': ('period',),
    'VolumeOsc': ('period_short', 'period_long'),
    'WilliamsR': ('period',),
}

WINDOW_MATRIX = [(name, setting) for name, settings in WINDOW_SETTINGS.items() for setting in settings]

assert len(WINDOW_MATRIX) == 34, 'the M7 table lists exactly 34 candidates'
assert len(WINDOW_SETTINGS) == 24, 'the M7 table lists exactly 24 indicators'

# Values below the bound: Python integers and NumPy signed and unsigned integers.
BELOW_THE_BOUND = ((0, -1)
                   + tuple(kind(value) for kind in (np.int8, np.int64) for value in (0, -1))
                   + tuple(kind(0) for kind in (np.uint32, np.uint64)))

# The required companions of the two entries whose settings have no defaults.
COMPANIONS = {
    'MA': {'period': 12},
    'MACD': {'period_short': 12, 'period_long': 26, 'period_signal': 9},
}

# The smallest call each window accepts: the bound 1 itself, or the minimal pair 1/2 where an
# order relation makes 1 impossible for the slower setting.
LEGAL_ON_THE_BOUND = {
    ('ADL', 'ma_period'): {'ma_period': 1},
    ('Awesome', 'period_fast'): {'period_fast': 1, 'period_slow': 2},
    ('Awesome', 'period_slow'): {'period_fast': 1, 'period_slow': 2},
    ('Keltner', 'period'): {'period': 1, 'period_atr': 10},
    ('Keltner', 'period_atr'): {'period': 10, 'period_atr': 1},
    ('MACD', 'period_short'): {'period_short': 1, 'period_long': 26, 'period_signal': 9},
    ('MACD', 'period_long'): {'period_short': 1, 'period_long': 2, 'period_signal': 9},
    ('MACD', 'period_signal'): {'period_short': 12, 'period_long': 26, 'period_signal': 1},
    ('ROC', 'period'): {'period': 1, 'ma_period': 14},
    ('ROC', 'ma_period'): {'period': 14, 'ma_period': 1},
    ('Stochastic', 'period'): {'period': 1, 'period_d': 3, 'smooth': 3},
    ('Stochastic', 'period_d'): {'period': 5, 'period_d': 1, 'smooth': 3},
    ('Stochastic', 'smooth'): {'period': 5, 'period_d': 3, 'smooth': 1},
    ('VolumeOsc', 'period_long'): {'period_short': 1, 'period_long': 2},
}


def assert_bound_diagnostic(error, setting):
    # The client has to see which setting is wrong and where its accepted domain starts.
    message = str(error)
    assert setting in message, message
    assert re.search(r'(?<![\d.])1(?![\d])', message), f'the bound 1 is missing: {message}'


def refuse_quotes(pool, monkeypatch):
    """Turn every quote read of the indicator protocol into a test failure."""

    def deny(*args, **kwargs):
        pytest.fail('the indicator read quotes before the parameter bound was checked')

    monkeypatch.setattr(pool.OHLCV, 'full_data', deny)
    monkeypatch.setattr(pool.OHLCV, 'data', deny)


def reject_call(name, setting, value):
    settings = dict(COMPANIONS.get(name, {}))
    settings[setting] = value
    return settings


# ---------------------------------------------------------------------------- the catalog claim

@pytest.mark.parametrize(('name', 'setting'), WINDOW_MATRIX)
def test_the_record_publishes_the_positive_window(name, setting):
    from_catalog = lti.metadata()[name]['parameter_specs'][setting]
    by_name = lti.metadata(name)['parameter_specs'][setting]

    assert from_catalog == by_name
    assert from_catalog['type'] == 'integer'
    assert from_catalog['minimum'] == 1


def test_the_new_minimums_replace_nothing_else_in_these_records():
    adl = lti.metadata('ADL')['parameter_specs']['ma_period']
    assert adl['nullable'] is True and adl['default'] is None, 'None keeps ADL unsmoothed'

    ma = lti.metadata('MA')['parameter_specs']['period']
    assert 'default' not in ma, 'MA.period stays a required argument'

    macd = lti.metadata('MACD')['parameter_specs']
    assert macd['period_short']['relations'] == [{'parameters': ['period_short', 'period_long'], 'op': 'lt'}]

    ichimoku = lti.metadata('Ichimoku')['parameter_specs']
    for offset in ('offset_senkou', 'offset_chikou'):
        assert 'minimum' not in ichimoku[offset], 'a signed shift stays unbounded'


def test_positive_window_bounds_agree_with_the_described_catalog():
    # Descriptions are optional reference text; both modes publish the same actual bounds.
    ordinary = lti.metadata()
    extended = lti.metadata(include_descriptions=True)
    for name, setting in WINDOW_MATRIX:
        plain_spec = ordinary[name]['parameter_specs'][setting]
        described_spec = extended[name]['parameter_specs'][setting]
        assert plain_spec['minimum'] == described_spec['minimum'] == 1
        assert lti.metadata(name)['parameter_specs'][setting] == plain_spec
        assert lti.metadata(name, include_descriptions=True)['parameter_specs'][setting] == described_spec
        assert {k: v for k, v in described_spec.items() if k != 'description'} == plain_spec
    for setting in ('period_fast', 'period_slow'):
        assert 'at least 1 for every moving-average kind' in extended['Awesome']['parameter_specs'][setting]['description']


# These seeded EMA calls previously evaluated alpha=2 for a zero-length window. The suffix
# selects initialization at the first observation; it does not create a zero-window off switch.
SEEDED_AVERAGE_WINDOWS = [
    ('Awesome', 'period_fast', {'period_slow': 3, 'ma_type_fast': 'ema0'}),
    ('MA', 'period', {'ma_type': 'ema0'}),
    ('ADL', 'ma_period', {'ma_type': 'ema0'}),
    ('ATR', 'smooth', {'ma_type': 'ema0'}),
    ('MACD', 'period_signal', {'period_short': 12, 'period_long': 26, 'ma_type_signal': 'ema0'}),
    ('RSI', 'period', {'ma_type': 'ema0'}),
]


@pytest.mark.parametrize(('name', 'setting', 'settings'), SEEDED_AVERAGE_WINDOWS)
def test_seeded_average_kind_keeps_a_positive_window(local_frame, monkeypatch, name, setting, settings):
    pool = lti.Indicators(local_frame, print_log=False)
    accepted = getattr(pool, name)(**{**settings, setting: 1})
    field = {'Awesome': 'awesome', 'MA': 'move_average', 'ADL': 'adl_smooth',
             'ATR': 'atr', 'MACD': 'signal', 'RSI': 'rsi'}[name]
    assert np.isfinite(accepted.data[field]).any(), 'the series affected by the window really calculated'
    refuse_quotes(pool, monkeypatch)
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        getattr(pool, name)(**{**settings, setting: 0})
    assert_bound_diagnostic(error.value, setting)


# ----------------------------------------------------------------------- below the bound, plain pool

@pytest.mark.parametrize(('name', 'setting'), WINDOW_MATRIX)
@pytest.mark.parametrize('value', BELOW_THE_BOUND)
def test_a_window_below_one_fails_before_quotes(local_frame, monkeypatch, name, setting, value):
    pool = lti.Indicators(local_frame, print_log=False)
    refuse_quotes(pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        getattr(pool, name)(**reject_call(name, setting, value))

    assert_bound_diagnostic(error.value, setting)


@pytest.mark.parametrize(('name', 'setting'), WINDOW_MATRIX)
def test_the_diagnostic_names_the_original_setting_and_nothing_downstream(local_frame, monkeypatch,
                                                                          name, setting):
    # The diagnosis arrives before the module body: Keltner answers period_atr, not the smooth of
    # its nested ATR; ADX answers period, not the substituted smooth; MACD answers period_signal,
    # not the order of its pair.
    pool = lti.Indicators(local_frame, print_log=False)
    refuse_quotes(pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        getattr(pool, name)(**reject_call(name, setting, 0))

    assert_bound_diagnostic(error.value, setting)
    if setting == 'period':
        assert 'smooth' not in str(error.value), str(error.value)
    if setting == 'period_signal':
        assert 'requires period_short < period_long' not in str(error.value)


@pytest.mark.parametrize('warm', [False, True], ids=['cold-pool', 'warm-pool'])
@pytest.mark.parametrize('name', ['ADL', 'MA', 'RSI', 'MACD', 'Keltner', 'Stochastic', 'BBW'])
def test_a_warm_cache_still_refuses_the_window_before_quotes(local_frame, monkeypatch, warm, name):
    pool = lti.Indicators(local_frame, print_log=False)
    setting = WINDOW_SETTINGS[name][0]
    if warm:
        assert len(getattr(pool, name)(**reject_call(name, setting, 1))) == len(local_frame)

    refuse_quotes(pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        getattr(pool, name)(**reject_call(name, setting, np.int64(0)))

    assert_bound_diagnostic(error.value, setting)


@pytest.mark.parametrize(('name', 'settings', 'setting'), [
    ('MA', {'period': 0}, 'period'),
    ('MACD', {'period_short': 12, 'period_long': 26, 'period_signal': 0}, 'period_signal'),
    ('RSI', {'period': 0}, 'period'),
])
def test_the_three_original_failures_answer_with_the_bound(local_frame, monkeypatch, name, settings, setting):
    # BarView met a bare ValueError or ZeroDivisionError for exactly these calls on 96 hourly bars.
    pool = lti.Indicators(local_frame, print_log=False)
    refuse_quotes(pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        getattr(pool, name)(**settings)

    assert_bound_diagnostic(error.value, setting)


def test_a_boolean_zero_reports_the_bound_of_its_window(local_frame, monkeypatch):
    # A form control sends False for an empty window: the answer is the bound, not a NumPy failure.
    pool = lti.Indicators(local_frame, print_log=False)
    refuse_quotes(pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.RSI(period=False)

    assert_bound_diagnostic(error.value, 'period')


def test_the_bound_refuses_no_value_it_accepted_and_admits_no_new_one(local_frame):
    # The domain of every other type stays exactly what it was on the accepted base: a float is
    # not converted, True keeps the one-bar window and a NumPy integer above the bound reaches
    # the historical calculation untouched.
    pool = lti.Indicators(local_frame, print_log=False)

    with pytest.raises(TypeError):
        pool.MA(period=5.0)

    out = pool.MA(period=True)
    reference = lti.Indicators(local_frame, print_log=False)
    np.testing.assert_array_equal(out.move_average, reference.MA(period=1).move_average)
    np.testing.assert_array_equal(pool.RSI(period=np.uint32(14)).rsi, reference.RSI(period=14).rsi)

    # A window wider than the bound never meets this guard on its way: an unsigned NumPy period
    # keeps exactly the answer of the accepted base, which for this convolution path is the
    # library's own data error, and that stays true here because nothing converted it.
    with pytest.raises(LTIException, match=r'^Bad data length$') as untouched:
        pool.MA(period=np.uint64(3))
    assert type(untouched.value) is LTIException, 'the bound admitted a new refusal'


# --------------------------------------------------------------------------- the bound and above it

@pytest.mark.parametrize(('name', 'setting'), WINDOW_MATRIX)
def test_the_smallest_legal_window_still_calculates(local_frame, name, setting):
    pool = lti.Indicators(local_frame, print_log=False)

    out = getattr(pool, name)(**LEGAL_ON_THE_BOUND.get((name, setting), {setting: 1}))

    assert len(out) == len(local_frame), f'{name}.{setting}'
    for series_name in out.series_names():
        assert out.data[series_name].dtype == np.dtype('float64'), f'{name}.{setting}.{series_name}'


def test_window_one_repeats_the_source_of_every_windowed_average(local_frame):
    # Independent arithmetic: a one-bar window is the value itself, and a two-bar window its mean.
    pool = lti.Indicators(local_frame, print_log=False)
    close = local_frame.close.to_numpy(dtype='float64')
    high = local_frame.high.to_numpy(dtype='float64')
    low = local_frame.low.to_numpy(dtype='float64')

    np.testing.assert_array_equal(pool.MA(period=1).move_average, close)
    np.testing.assert_array_equal(pool.EMA(period=1).ema, close)
    np.testing.assert_array_equal(pool.VWMA(period=1).vwma, close)

    expected = np.full(len(close), np.nan)
    expected[1:] = (close[1:] + close[:-1]) / 2
    np.testing.assert_allclose(pool.MA(period=2).move_average, expected, rtol=0, atol=1e-12)

    adl = pool.ADL(ma_period=1)
    np.testing.assert_array_equal(adl.adl_smooth, adl.adl)
    atr = pool.ATR(smooth=1)
    np.testing.assert_array_equal(atr.atr, atr.tr)
    np.testing.assert_array_equal(pool.TEMA(period=1).tema, close)

    bands = pool.BollingerBands(period=1)
    np.testing.assert_allclose(bands.mid_line, close)
    np.testing.assert_allclose(bands.up_line, close)
    np.testing.assert_allclose(bands.down_line, close)

    ichimoku = pool.Ichimoku(period_short=1)
    np.testing.assert_allclose(ichimoku.tenkan, (high + low) / 2)


def test_small_legal_windows_follow_their_own_definitions(local_frame):
    # A one-bar change is the bar-to-bar rate; a fast window of 1 over a slow of 2 stays legal, and
    # the MACD histogram keeps its structural identity on the minimal window.
    pool = lti.Indicators(local_frame, print_log=False)
    close = local_frame.close.to_numpy(dtype='float64')

    roc = pool.ROC(period=1, ma_period=1)
    expected = np.concatenate(([np.nan], (close[1:] - close[:-1]) / close[:-1]))
    np.testing.assert_allclose(roc.roc, expected, equal_nan=True)

    median = (local_frame.high.to_numpy(dtype='float64') + local_frame.low.to_numpy(dtype='float64')) / 2
    slow = np.full(len(close), np.nan)
    slow[1:] = (median[1:] + median[:-1]) / 2
    awesome = pool.Awesome(period_fast=1, period_slow=2)
    np.testing.assert_allclose(awesome.awesome, median - slow, equal_nan=True)

    macd = pool.MACD(period_short=1, period_long=2, period_signal=1)
    np.testing.assert_allclose(macd.hist, macd.macd - macd.signal, equal_nan=True)


@pytest.mark.parametrize(('name', 'left', 'right'), [('Awesome', 'period_fast', 'period_slow'),
                                                     ('MACD', 'period_short', 'period_long'),
                                                     ('VolumeOsc', 'period_short', 'period_long')])
def test_the_order_relations_survive_the_new_bounds(local_frame, name, left, right):
    pool = lti.Indicators(local_frame, print_log=False)
    calculate = getattr(pool, name)

    pair = {left: 1, right: 2}
    if name == 'MACD':
        pair['period_signal'] = 9
    assert len(calculate(**pair)) == len(local_frame), 'the minimal valid pair 1/2 is accepted'

    reversed_kwargs = {left: 2, right: 1}
    reversed_kwargs.update({} if name != 'MACD' else {'period_signal': 9})
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        calculate(**reversed_kwargs)
    assert f'{left} < {right}' in str(error.value)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        calculate(**{**pair, right: 1})
    assert f'{left} < {right}' in str(error.value), 'equal windows stay refused by the relation'


# ----------------------------------------------------------------------- what the bound must not eat

def test_the_conditional_windows_keep_their_legal_zero_and_none(local_frame):
    pool = lti.Indicators(local_frame, print_log=False)

    unsmoothed = pool.ADL()
    assert 'adl_smooth' not in unsmoothed.data
    assert len(pool.ADL(ma_period=None)) == len(local_frame)

    inherited = pool.ADX(period=7)
    explicit = pool.ADX(period=7, smooth=7)
    for field in ('adx', 'p_di', 'm_di'):
        np.testing.assert_array_equal(inherited.data[field], explicit.data[field])

    signal_off = pool.PPO(period_signal=0)
    assert 'signal' not in signal_off.data and 'hist' not in signal_off.data

    stoch_off = pool.StochRSI(smooth_d=0)
    assert 'value_d' not in stoch_off.data

    rows_off = pool.BBW(highest_expansion_length=0, lowest_contraction_length=0)
    assert 'highest_expansion' not in rows_off.data and 'lowest_contraction' not in rows_off.data


def test_the_stricter_bound_and_the_signed_shift_stay_outside_this_change(local_frame):
    # CHOP answers with its own bound of 2 and its shift stays signed: a window below the M7 table
    # keeps exactly the rule it had before this task.
    pool = lti.Indicators(local_frame, print_log=False)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.CHOP(period=1)
    message = str(error.value)
    assert 'period' in message and '2' in message, message

    shifted = pool.CHOP(period=14, offset=-2)
    base = pool.CHOP(period=14, offset=0)
    np.testing.assert_array_equal(shifted.chop[:-2], base.chop[2:])


def test_positive_windows_keep_their_insufficient_history_errors(local_frame):
    # The bound admits every positive length, so a window wider than the history still reports data.
    pool = lti.Indicators(local_frame, print_log=False)

    with pytest.raises(LTIExceptionTooLittleData):
        pool.VWMA(period=500)
    with pytest.raises(LTIExceptionTooLittleData):
        pool.WilliamsR(period=500)
    with pytest.raises(LTIExceptionTooLittleData):
        pool.ADX(period=200)


# --------------------------------------------------------------------------- the cache stays intact

def test_a_refused_window_leaves_the_cached_row_usable(local_frame, monkeypatch):
    pool = lti.Indicators(local_frame, print_log=False)
    accepted = pool.MA(period=12)

    refuse_quotes(pool, monkeypatch)
    for value in BELOW_THE_BOUND:
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.MA(period=value)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.RSI(period=value)

    again = pool.MA(period=12)
    np.testing.assert_array_equal(again.move_average, accepted.move_average)
    assert np.shares_memory(again.move_average, accepted.move_average), 'a rejected call re-read the history'


# ------------------------------------------------------------------------- the Range Bars call path

RANGE_BAR_WINDOWS = [('MA', 'period'), ('RSI', 'period'), ('Stochastic', 'smooth'),
                     ('ADX', 'period'), ('BBW', 'period'), ('Keltner', 'period_atr'),
                     ('MACD', 'period_signal')]


@pytest.mark.parametrize(('name', 'setting'), RANGE_BAR_WINDOWS)
def test_a_range_bars_window_below_one_fails_before_the_rows_are_built(local_frame, monkeypatch,
                                                                       name, setting):
    # Over Range Bars the preparation of the rows is itself a dependent read: the bound has to
    # answer before the first row and before the OHLCV proxy of the pool is touched at all.
    pool = lti.Indicators(local_frame, print_log=False)
    series = pool.range_bars('sample', 1.0, timeframe_low='1h')

    warmed = getattr(series, name)(**reject_call(name, setting, 1))
    assert len(warmed) > 0, 'the warm path has really prepared the rows'

    refuse_quotes(pool, monkeypatch)
    rows = Mock(wraps=series._rows)
    monkeypatch.setattr(series, '_rows', rows)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        getattr(series, name)(**reject_call(name, setting, 0))

    assert_bound_diagnostic(error.value, setting)
    assert rows.call_count == 0, 'a refused window prepared Range Bars rows'


@pytest.mark.parametrize('setting_value', [0, -1], ids=['zero', 'negative'])
def test_a_refused_range_bars_window_never_reaches_the_counted_source(monkeypatch, lti_environment,
                                                                      setting_value):
    # The request list is the real observer, not a stub that could pass empty: the warm call proves
    # it records quotes, and a refused call must leave its length unchanged.
    candles = frame(24 * 10, 1)
    rows = list(candles.itertuples(index=False, name=None))
    source = LocalSource([{(SYMBOL, '1m'): rows}])
    pool = lti.Indicators(source.install(monkeypatch), '2022-07-01', '2022-07-01', print_log=False,
                          quotation_database=str(lti_environment.work / f'windows-rb-{setting_value}.sqlite'))
    try:
        series = pool.range_bars(SYMBOL, 1.0, timeframe_low='1m')
        warmed = series.MA(period=5)
        assert len(warmed) > 0
        assert source.requests, 'the warm call has really read the local source'

        requests_before = len(source.requests)
        with pytest.raises(LTIExceptionBadParameterValue) as error:
            series.MA(period=setting_value)
        assert_bound_diagnostic(error.value, 'period')

        assert len(source.requests) == requests_before, 'a refused window reached the source'

        again = series.MA(period=5)
        np.testing.assert_array_equal(again.move_average, warmed.move_average)
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def test_the_range_bars_nested_window_names_the_original_setting(local_frame, monkeypatch):
    # Keltner builds its channel from a nested ATR: the refusal of period_atr arrives before the
    # nested entry runs, so the diagnostic keeps the name the public call actually used.
    pool = lti.Indicators(local_frame, print_log=False)
    series = pool.range_bars('sample', 1.0, timeframe_low='1h')
    refuse_quotes(pool, monkeypatch)

    with pytest.raises(LTIExceptionBadParameterValue) as error:
        series.Keltner(period=10, period_atr=0)

    message = str(error.value)
    assert 'period_atr' in message and 'period=' not in message, message
    assert_bound_diagnostic(error.value, 'period_atr')


@pytest.fixture
def custom_optional_windows(tmp_path, monkeypatch):
    # A custom module may reuse built-in drawing and calculation helpers through import *.
    # Its own optional window must not inherit the built-in module's parameter policy.
    package_name = f'optional_windows_{uuid4().hex}'
    package = tmp_path / package_name
    package.mkdir()
    (package / '__init__.py').write_text('', encoding='utf-8')
    source = '''from live_trading_indicators.indicators_set.MA import *

def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period=0, value='close'):
    quotes = indicators.OHLCV.full_data(symbol, timeframe)
    values = quotes.data[value]
    result = ma_calculate(values, period, MA_Type.sma) if period else values.copy()
    return IndicatorData(dict(indicators=indicators, parameters=dict(period=period, value=value),
        name=__name__.rsplit('.', 1)[-1], output_series=OUTPUT_SERIES, symbol=symbol,
        timeframe=timeframe, time=quotes.time, move_average=result, allowed_nan=True), drawing=DRAWING)
'''
    for name in ('OptionalMA', 'MA'):
        (package / f'{name}.py').write_text(source, encoding='utf-8')
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    try:
        yield package_name + '.'
    finally:
        for name in tuple(sys.modules):
            if name == package_name or name.startswith(package_name + '.'):
                sys.modules.pop(name)


@pytest.mark.parametrize('name', ['OptionalMA', 'MA'], ids=['distinct-name', 'shadows-builtin'])
@pytest.mark.parametrize('range_axis', [False, True], ids=['time-bars', 'range-bars'])
def test_custom_imported_declaration_keeps_its_own_optional_window(
        local_frame, custom_optional_windows, name, range_axis):
    module = importlib.import_module(custom_optional_windows + name)
    assert module.POSITIVE_WINDOW_SETTINGS == ('period',), 'the inherited declaration is really present'
    pool = lti.Indicators(local_frame, custom_indicators=custom_optional_windows, print_log=False)
    target = pool.range_bars('sample', 1.0, timeframe_low='1h') if range_axis else pool
    expected = target.OHLCV()
    calculate = getattr(target, name)
    default = calculate()
    assert default.parameters == {'period': 0, 'value': 'close'}
    for kwargs in ({'period': 0}, {'period': np.int64(0)}, default.parameters):
        result = calculate(**kwargs)
        np.testing.assert_array_equal(result.time, expected.time)
        np.testing.assert_array_equal(result.move_average, expected.close)
        assert result.parameters['period'] == 0
        assert result.name == name
    smoothed = calculate(period=3)
    oracle = np.full(len(expected), np.nan)
    oracle[2:] = np.convolve(expected.close, np.ones(3) / 3, mode='valid')
    np.testing.assert_allclose(smoothed.move_average, oracle, rtol=1e-14, atol=1e-12, equal_nan=True)


@pytest.mark.parametrize('range_axis', [False, True], ids=['time-bars', 'range-bars'])
def test_missing_custom_module_keeps_the_builtin_window_guard(
        local_frame, custom_optional_windows, monkeypatch, range_axis):
    pool = lti.Indicators(local_frame, custom_indicators=custom_optional_windows, print_log=False)
    target = pool.range_bars('sample', 1.0, timeframe_low='1h') if range_axis else pool
    refuse_quotes(pool, monkeypatch)
    if range_axis:
        monkeypatch.setattr(target, '_rows', lambda *args, **kwargs: pytest.fail('prepared Range Bars rows'))
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        target.RSI(period=0)
    assert_bound_diagnostic(error.value, 'period')
