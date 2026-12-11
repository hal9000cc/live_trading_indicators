"""Independent TASK-048 BBTrend checks written from the approved contract only.

Contract: /home/t3agent/task-contracts/live-trading-indicators/TASK-048.json (APPROVED,
SHA-256 a5af9a0c8e028adb3a94a7e1d75a6bfc230b94b557890d0aa3a92b4cda44fdac), base
e954d77462278ef9f434cbadde50a00ebdbc8312. Specification: docs/tasks/bbtrend.md at
f8e9223e5edb35ac2a371ec5d44b5c77b5ce5b7d; the historical base SHA in that prose was
replaced by the canonical execution base exactly as archived in
evidence/TASK-048-base-e954d77-20261122 (two technical SHA replacements, scope intact).

Every number comes from one of two heterogeneous backings, never from LTI code:

* the verbatim contract vectors: close [10,20,10,10] with (period_short, period_long)
  (1,2) and deviation 2 gives [NaN,50,-100,0]; deviation 0.5 gives [NaN,25,-50,0];
  swapped periods give [NaN,200/3,-200/3,0]. At the price-20 bar the short bands are
  20/20/20 and the long bands 5/25 with mid 15: |Ls-Ll|=15, |Us-Ul|=5, difference 10,
  divided by the short mid 20, times 100;
* an independent pure-Python scalar oracle: for every consecutive window of a field the
  middle line is math.fsum(window)/period and the deviation is the POPULATION standard
  deviation (statistics.pstdev), matching the SMA
  BollingerBands the contract names as the only ingredient; a window with any missing
  bar is NaN; both band sets use the one shared deviation and value; then
  bbtrend = 100*(abs(Ls-Ll) - abs(Us-Ul))/Ms with NaN for an undefined band or a zero
  short mid and exact 0 for coinciding bands over a nonzero short mid.

The public BollingerBands is used in exactly two contract-endorsed ways: as the base
arithmetic anchor (green on the base) and as the mask reference for gaps that reach the
source bands ("Пропуски ... учитываются по фактическим данным BollingerBands"). It is
never the expected value of a formula check.

Baseline split on the approved base (no BBTrend module yet): the oracle self-checks, the
comparator/negative controls, the hazard controls (BollingerBands leaks np.seterr; the
cache key collides True/1.0/np.int64; np.timedelta64 IS an np.integer; NaN bars reach the
calculation only with restore_empty_bars=False) and the online-harness positive control
are GREEN; every public BBTrend call raises LTIExceptionIndicatorNotFound (or a
ModuleNotFoundError on the module import), the strict catalog tests in
test_legacy_compatibility.py fail on the missing module, and that split is recorded in
the task evidence. No expectation was fitted to any implementation: this file was
written against the contract before any BBTrend production code existed.

Limits: LTI sums windows in its own order, so oracle-derived finite values are compared
with an absolute tolerance (1e-9 percent points plus a 1e-12 relative term), while dtype,
length, the time axis and the NaN mask must match exactly. Bitwise equality is demanded
only where every implementation of the spec agrees: the dyadic contract vectors and the
identical-band zeros. Plots keep a strong reference to their owning Indicators pool for
their whole lifetime (the known weakref lifetime defect is a baseline issue, so no test
may GC its pool while its figure is open).
"""
import importlib
import itertools
import math
import statistics
import warnings
from fractions import Fraction

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue
from live_trading_indicators.indicators_set import Indicators
from support.source import LocalSource

MODULE = 'live_trading_indicators.indicators_set.BBTrend'
SYMBOL = 'bbtrend/test'
VALUES = ('open', 'high', 'low', 'close', 'volume')
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'
ROW = 'bbtrend'
ATOL = 1e-9
RTOL = 1e-12

# The verbatim acceptance vectors of the contract.
MANUAL_CLOSE = (10., 20., 10., 10.)
MANUAL_DEV2 = (None, 50., -100., 0.)
MANUAL_DEV_HALF = (None, 25., -50., 0.)
MANUAL_SWAPPED = (None, 200.0 / 3.0, -200.0 / 3.0, 0.)

# A volume tape with positive OHLC prices around it: periods (2,3) and deviation 2 give a
# zero short mid at bars 3 and 4 (windows [0,0]) and a finite value again at bars 5 and 6;
# the long warm-up poisons bars 0 and 1. Hand-checked from the scalar oracle below.
VOLUME_ZERO_MID = (10., 30., 0., 0., 0., 40., 20.)
VOLUME_ZERO_NAN = (True, True, False, True, True, False, False)

# A gap tape: with restore_empty_bars=False the NaN bar poisons exactly the windows of
# either period that contain it (short 2 poisons bars 1-2, long 3 poisons bars 1-3).
GAP_CLOSE = (10., math.nan, 30., 10., 20., 14.)
GAP_NAN = (True, True, True, True, False, False)

# A wiggling trend used for the property controls: the oracle produces both signs here.
TREND_CLOSE = (10., 12., 11., 15., 14., 18., 20., 19.)


# ------------------------------------------------------------------------------ oracles

def bands_oracle(source, period, deviation):
    """Independent reference for one SMA BollingerBands set: mid = fsum/N, deviation =
    population std (divisor N), any NaN poisons the window, warm-up is period-1 bars."""
    values = [float(x) for x in source]
    mids, ups, downs = [], [], []
    for index in range(len(values)):
        window = values[index - period + 1:index + 1]
        if index < period - 1 or any(math.isnan(x) for x in window):
            mids.append(math.nan)
            ups.append(math.nan)
            downs.append(math.nan)
            continue
        mid = math.fsum(window) / period
        std = statistics.pstdev(window)
        mids.append(mid)
        ups.append(mid + deviation * std)
        downs.append(mid - deviation * std)
    return mids, ups, downs


def bbtrend_oracle(source, period_short, period_long, deviation, *,
                   numerator_swap=False, divide_long=False):
    """Pure Python BBTrend = 100*(abs(Ls-Ll)-abs(Us-Ul))/Ms of the two oracle band sets.

    ``numerator_swap`` / ``divide_long`` build the two named contract confusions (upper
    distance first, normalizing on the LONG mid) so the tests can prove the public answer
    is distinguishable from them; the honest formula is the default.
    """
    ms, us, ls = bands_oracle(source, period_short, deviation)
    ml, ul, ll = bands_oracle(source, period_long, deviation)
    result = []
    for index in range(len(source)):
        parts = (ms[index], us[index], ls[index], ul[index], ll[index])
        if divide_long:
            parts = parts + (ml[index],)
        if any(math.isnan(x) for x in parts) or ms[index] == 0.0:
            result.append(math.nan)
            continue
        lower_distance = abs(ls[index] - ll[index])
        upper_distance = abs(us[index] - ul[index])
        numerator = (upper_distance - lower_distance) if numerator_swap \
            else (lower_distance - upper_distance)
        base = ml[index] if divide_long else ms[index]
        result.append(100.0 * numerator / base)
    return result


def arr(values):
    return np.array([np.nan if value is None else value for value in values],
                    dtype=np.float64)


def series_problems(actual, expected):
    """dtype/shape/NaN mask exact; finite values within ATOL + RTOL*|expected|."""
    problems = []
    if not isinstance(actual, np.ndarray):
        return [f'type={type(actual).__name__} expected numpy.ndarray']
    if actual.dtype != np.dtype('float64'):
        problems.append(f'dtype={actual.dtype} expected float64')
    if actual.shape != expected.shape:
        return problems + [f'shape={actual.shape} expected {expected.shape}']
    if not np.array_equal(np.isnan(actual), np.isnan(expected)):
        first = int(np.flatnonzero(np.isnan(actual) != np.isnan(expected))[0])
        problems.append(f'nan_mask index={first} actual_nan={bool(np.isnan(actual[first]))} '
                        f'expected_nan={bool(np.isnan(expected[first]))}')
    both = ~np.isnan(actual) & ~np.isnan(expected)
    if both.any():
        delta = np.abs(actual[both] - expected[both]) - (ATOL + RTOL * np.abs(expected[both]))
        worst = int(np.argmax(delta))
        if delta[worst] > 0:
            problems.append(f'worst excess={float(delta[worst])!r} at finite position {worst} '
                            f'({float(actual[both][worst])!r} vs {float(expected[both][worst])!r})')
    return problems


def same_values(left, right):
    """array_equal with NaN equal to NaN: the row legitimately carries NaN stretches."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def distinguishable(left, right):
    return not same_values(left, right)


def utc(value):
    return np.datetime64(value, 'ms')


# --------------------------------------------------------------------------- fixtures

def valid_ohlc(close, open_=None, high=None, low=None, volume=None):
    """A frame whose OHLC stays internally valid (high >= max(open,close) >=
    min(open,close) >= low) for any real close tape, positive or not."""
    close = np.asarray(close, dtype=np.float64)
    open_ = close if open_ is None else np.asarray(open_, dtype=np.float64)
    top = np.maximum(open_, close)
    bottom = np.minimum(open_, close)
    high = top + 1.0 if high is None else np.asarray(high, dtype=np.float64)
    low = bottom - 1.0 if low is None else np.asarray(low, dtype=np.float64)
    assert np.all(np.where(np.isnan(high) | np.isnan(top), True, high >= top))
    assert np.all(np.where(np.isnan(low) | np.isnan(bottom), True, low <= bottom))
    length = close.size
    return pd.DataFrame({
        'time': pd.date_range(START, periods=length, freq=pd.to_timedelta(MINUTE)),
        'open': open_, 'high': high, 'low': low, 'close': close,
        'volume': np.full(length, 5.0) if volume is None else np.asarray(volume, dtype=np.float64),
    })


def volume_frame(volumes, *, ohlc=100.0):
    """Positive OHLC bars around an explicit volume tape, so a zero source bar reaches
    the calculation untouched through value='volume' (the contract's zero-mid route)."""
    volumes = np.asarray(volumes, dtype=np.float64)
    length = volumes.size
    return pd.DataFrame({
        'time': pd.date_range(START, periods=length, freq=pd.to_timedelta(MINUTE)),
        'open': np.full(length, ohlc), 'high': np.full(length, ohlc + 3.0),
        'low': np.full(length, ohlc - 2.0), 'close': np.full(length, ohlc + 1.0),
        'volume': volumes,
    })


def distinct_fields(index):
    """Five OHLCV fields with independent shapes, so a hard-coded column cannot pass as
    the selected `value`."""
    opening = 100.0 + (index * 3) % 17
    closing = opening + 2.0 + 0.25 * (index % 9)
    return {
        'open': opening,
        'high': np.maximum(opening, closing) + 1.0 + 0.125 * (index % 11),
        'low': np.minimum(opening, closing) - 1.0 - 0.0625 * (index % 9),
        'close': closing,
        'volume': 5.0 + (index * 13) % 23,
    }


def distinct_frame(count=60):
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    return pd.DataFrame({'time': pd.date_range(START, periods=count,
                                               freq=pd.to_timedelta(MINUTE)), **fields})


def manual_frame(deviation):
    """The contract's four-bar close tape inside a valid OHLC frame."""
    return valid_ohlc(MANUAL_CLOSE)


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def bbtrend(pool, *args, **kwargs):
    return pool.BBTrend(*args, **kwargs)


def numeric_keys(result):
    return {key for key, value in result.data.items()
            if isinstance(value, np.ndarray) and value.dtype.kind in 'iufc'}


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def oracle_from_frame(frame, period_short, period_long, deviation, value):
    source = frame[value].to_numpy(dtype=np.float64)
    return np.array(bbtrend_oracle(source, period_short, period_long, deviation),
                    dtype=np.float64)


def resolved_panels(metadata):
    """Resolve each series layer's panel the way the plot layout does."""
    series = metadata['series']
    panels = {}
    for layer in metadata['layers']:
        if layer['kind'] in ('line', 'bars'):
            field = layer['field']
            panels[field] = (layer.get('panel') or series[field]['scale']
                             or layer.get('group') or 'price')
    return panels


def bars_heights(axis):
    return np.array([patch.get_height() for patch in axis.patches], dtype=np.float64)


def level_lines(axis, value):
    return [line for line in axis.lines
            if np.asarray(line.get_ydata()).size > 0
            and np.all(np.asarray(line.get_ydata(), dtype=np.float64) == value)]


# ------------------------------------------------- base-GREEN: oracle self-consistency

def test_oracle_reproduces_the_contract_vectors():
    """The pure-Python oracle (not LTI) must reproduce the three published vectors and
    the exact bar decomposition quoted by the acceptance criteria."""
    dev2 = bbtrend_oracle(MANUAL_CLOSE, 1, 2, 2)
    half = bbtrend_oracle(MANUAL_CLOSE, 1, 2, 0.5)
    swapped = bbtrend_oracle(MANUAL_CLOSE, 2, 1, 2)
    for name, row, want in (('dev2', dev2, MANUAL_DEV2), ('dev0.5', half, MANUAL_DEV_HALF),
                            ('swapped', swapped, MANUAL_SWAPPED)):
        assert math.isnan(row[0]), name
        for index in (1, 2, 3):
            assert abs(row[index] - want[index]) <= 1e-12, (name, index, row[index])
        assert row[3] == 0.0, name
    # the quoted arithmetic at the price-20 bar: short bands 20/20, long bands 5 and 25.
    ms, us, ls = bands_oracle(MANUAL_CLOSE, 1, 2)
    ml, ul, ll = bands_oracle(MANUAL_CLOSE, 2, 2)
    assert (ms[1], us[1], ls[1]) == (20.0, 20.0, 20.0)
    assert (ml[1], ul[1], ll[1]) == (15.0, 25.0, 5.0)
    assert abs(ls[1] - ll[1]) == 15.0 and abs(us[1] - ul[1]) == 5.0
    assert 100.0 * (15.0 - 5.0) / 20.0 == 50.0
    # the deviation multiplies BOTH band sets' sigma with the one shared factor:
    # 2*sigma of [10,20] is 10 (bands 5/25) and 0.5*sigma is 2.5 (bands 12.5/17.5).
    _, half_up, half_down = bands_oracle(MANUAL_CLOSE, 2, 0.5)
    assert half_up[1] == 17.5 and half_down[1] == 12.5


def test_oracle_reproduces_the_volume_zero_mid_and_gap_tapes():
    volume = bbtrend_oracle(VOLUME_ZERO_MID, 2, 3, 2)
    assert [math.isnan(value) for value in volume] == list(VOLUME_ZERO_NAN)
    assert volume[2] < 0.0 and math.isfinite(volume[5]) and math.isfinite(volume[6])
    # the two zero-mid bars are NaN because Ms == 0, not because of a warm-up: the short
    # bands there are defined (mid 0, sigma 0), the long mid is 10/40/3 != 0.
    ms, _, _ = bands_oracle(VOLUME_ZERO_MID, 2, 2)
    assert ms[3] == 0.0 and ms[4] == 0.0
    assert not math.isnan(bands_oracle(VOLUME_ZERO_MID, 3, 2)[0][4])
    gap = bbtrend_oracle(GAP_CLOSE, 2, 3, 2)
    assert [math.isnan(value) for value in gap] == list(GAP_NAN)


def test_oracle_property_self_controls():
    """The two invariances the formula actually has (provable from the definition, then
    exercised on the trend tape): positive scaling leaves the percent untouched, negating
    every value swaps upper and lower bands and flips the short mid, so the value is
    invariant, not negated. A wrong side of the formula fails these the same way the
    public answer must not."""
    source = list(TREND_CLOSE)
    plain = bbtrend_oracle(source, 2, 3, 2)
    scaled = bbtrend_oracle([3.5 * x for x in source], 2, 3, 2)
    negated = bbtrend_oracle([-x for x in source], 2, 3, 2)
    assert any(math.isfinite(value) and value != 0.0 for value in plain), 'the tape is degenerate'
    for index, want in enumerate(plain):
        if math.isnan(want):
            assert math.isnan(scaled[index]) and math.isnan(negated[index]), index
        else:
            assert abs(scaled[index] - want) <= 1e-9 + 1e-12 * abs(want), index
            assert abs(negated[index] - want) <= 1e-9 + 1e-12 * abs(want), index
    # and the named confusions are distinguishable on this tape
    flipped = bbtrend_oracle(source, 2, 3, 2, numerator_swap=True)
    long_mid = bbtrend_oracle(source, 2, 3, 2, divide_long=True)
    assert any(not math.isnan(value) and value != 0.0 for value in plain)
    assert flipped != plain and long_mid != plain


def test_oracle_percent_scale_is_pinned():
    """The row is in PERCENT: the oracle is 100 times the raw ratio and the contract
    vector 50 confirms the factor at the acceptance bar."""
    raw = (abs(20.0 - 5.0) - abs(20.0 - 25.0)) / 20.0
    assert raw == 0.5
    assert bbtrend_oracle(MANUAL_CLOSE, 1, 2, 2)[1] == 100.0 * raw == 50.0


# ------------------------------------------------------- base-GREEN: public band anchor

def test_public_bollinger_bands_anchor_holds():
    """The contract's arithmetic anchor on the base BollingerBands rows: for close
    [10,20,10,10] the period-2 set has mid 15 and bands 5/25 at bar 1, and the period-1
    set equals the source. BBTrend must combine exactly these two sets."""
    pool = offline_pool(manual_frame(2))
    errors = np.geterr()
    try:
        long_bands = pool.BollingerBands(period=2, deviation=2)
        short_bands = pool.BollingerBands(period=1, deviation=2)
    finally:
        np.seterr(**errors)
    assert long_bands.mid_line[1] == 15.0
    assert long_bands.up_line[1] == 25.0 and long_bands.down_line[1] == 5.0
    np.testing.assert_array_equal(short_bands.mid_line, arr(MANUAL_CLOSE))
    np.testing.assert_array_equal(short_bands.up_line, arr(MANUAL_CLOSE))
    np.testing.assert_array_equal(short_bands.down_line, arr(MANUAL_CLOSE))


def test_bollinger_bands_preserves_numpy_error_policy():
    """TASK-033 fixes the historical dependency leak; all caller policies are preserved."""
    pool = offline_pool(manual_frame(2))
    strict = {'divide': 'raise', 'invalid': 'raise', 'over': 'raise', 'under': 'raise'}
    baseline = np.geterr()
    try:
        np.seterr(**strict)
        pool.BollingerBands(period=2, deviation=2)
        polluted = np.geterr()
    finally:
        np.seterr(**baseline)
    assert polluted == strict


def test_cache_key_collision_hazard_is_real():
    """The pool cache keys raw keyword arguments, so True, 1.0 and np.int64(1) are ONE
    key until the indicator normalizes them. The rejection tests below depend on this."""
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warm = key('BBTrend', None, timeframe, {'period_short': 1, 'period_long': 2,
                                            'deviation': 2.0, 'value': 'close'})
    cache = {warm: 'warmed (1, 2) result'}
    for alias in (True, 1.0, np.int64(1), np.uint64(1)):
        candidate = key('BBTrend', None, timeframe, {'period_short': alias, 'period_long': 2,
                                                     'deviation': 2.0, 'value': 'close'})
        assert candidate == warm and hash(candidate) == hash(warm)
        assert cache.get(candidate) == 'warmed (1, 2) result'
    with pytest.raises(TypeError):
        cache[key('BBTrend', None, timeframe, {'period_short': [1], 'period_long': 2,
                                               'deviation': 2.0, 'value': 'close'})] = 'never'


def test_numpy_timedelta_integer_hazard_is_real():
    """np.timedelta64 IS an np.integer subclass: an isinstance gate alone would accept
    it as a period, while the contract names durations as non-integers."""
    assert isinstance(np.timedelta64(2, 'm'), np.integer)
    assert np.timedelta64(2, 'm').dtype.kind == 'm'
    assert isinstance(np.datetime64('NaT', 'ms'), np.datetime64)


def test_gap_bars_reach_the_offline_calculation_only_with_restore_off():
    """Positive control of the gap route (green on the base): with restore_empty_bars=False
    the NaN bar survives OHLCV untouched, which is what the gap tests below feed to both
    BBTrend and the BollingerBands mask reference."""
    pool = offline_pool(valid_ohlc(GAP_CLOSE), restore_empty_bars=False)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    close = np.asarray(ohlcv.data['close'], dtype=np.float64)
    assert close.shape == (len(GAP_CLOSE),)
    np.testing.assert_array_equal(close, arr(GAP_CLOSE))
    errors = np.geterr()
    try:
        bands = pool.BollingerBands(period=3, deviation=2)
    finally:
        np.seterr(**errors)
    np.testing.assert_array_equal(np.isnan(np.asarray(bands.mid_line, dtype=np.float64)),
                                  [True, True, True, True, False, False])


# ------------------------------------------------------------ public acceptance vectors

def test_acceptance_vector_dev2():
    pool = offline_pool(manual_frame(2))
    result = bbtrend(pool, period_short=1, period_long=2, deviation=2)
    assert numeric_keys(result) == {ROW}
    problems = series_problems(np.asarray(result.bbtrend, dtype=np.float64), arr(MANUAL_DEV2))
    assert not problems, problems
    worst = np.abs(result.bbtrend - arr(MANUAL_DEV2))
    assert float(np.nanmax(worst)) <= 1e-12


def test_acceptance_vector_dev_half():
    pool = offline_pool(manual_frame(0.5))
    result = bbtrend(pool, period_short=1, period_long=2, deviation=0.5)
    assert not series_problems(np.asarray(result.bbtrend, dtype=np.float64), arr(MANUAL_DEV_HALF))


def test_acceptance_vector_swapped_periods():
    pool = offline_pool(manual_frame(2))
    result = bbtrend(pool, period_short=2, period_long=1, deviation=2)
    assert not series_problems(np.asarray(result.bbtrend, dtype=np.float64), arr(MANUAL_SWAPPED))


def test_swapped_and_unswapped_answers_differ_on_one_pool():
    """One pool, one history: (1,2) and (2,1) are two different questions and must not
    collapse onto one cache entry (50 vs 200/3 at bar 1 is the contract's own witness)."""
    pool = offline_pool(manual_frame(2))
    direct = bbtrend(pool, period_short=1, period_long=2, deviation=2)
    swapped = bbtrend(pool, period_short=2, period_long=1, deviation=2)
    assert distinguishable(direct.bbtrend, swapped.bbtrend)
    assert abs(float(direct.bbtrend[1]) - 50.0) <= 1e-12
    assert abs(float(swapped.bbtrend[1]) - 200.0 / 3.0) <= 1e-12


def test_default_call_matches_the_oracle_and_reports_the_default_parameters():
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = bbtrend(pool)  # period_short=20, period_long=50, deviation=2.0, value='close'
    expected = oracle_from_frame(frame, 20, 50, 2.0, 'close')
    problems = series_problems(np.asarray(result.bbtrend, dtype=np.float64), expected)
    assert not problems, problems
    parameters = dict(result.parameters or {})
    assert parameters.get('period_short') == 20
    assert parameters.get('period_long') == 50
    assert parameters.get('deviation') == 2.0
    assert parameters.get('value') == 'close', parameters


@pytest.mark.parametrize('period_short,period_long', [
    pytest.param(20, 50, id='default'),
    pytest.param(50, 20, id='swapped'),
    pytest.param(30, 20, id='short-longer-than-long'),
    pytest.param(20, 20, id='equal'),
    pytest.param(1, 1, id='both-one'),
])
def test_warmup_first_value_is_bar_max_of_the_periods(period_short, period_long):
    """Continuous finite data with a nonzero base: the first value lands exactly on bar
    max(period_short, period_long) counted from one."""
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = bbtrend(pool, period_short=period_short, period_long=period_long)
    first = max(period_short, period_long) - 1
    row = np.asarray(result.bbtrend, dtype=np.float64)
    assert row.shape == (60,)
    assert np.isnan(row[:first]).all(), 'the warm-up is shorter than max(periods)-1'
    assert math.isfinite(row[first]), 'no value on the first elapsed bar'
    assert np.isfinite(row[first:]).all(), 'a defined window came back NaN'
    expected = oracle_from_frame(frame, period_short, period_long, 2.0, 'close')
    assert not series_problems(row, expected)


def test_equal_periods_are_exact_zero_on_finite_bars():
    """Identical periods mean identical bands: both distances cancel and the result is
    0, not NaN, wherever the short mid is defined and nonzero."""
    frame = distinct_frame(40)
    pool = offline_pool(frame)
    result = bbtrend(pool, period_short=5, period_long=5, deviation=2)
    row = np.asarray(result.bbtrend, dtype=np.float64)
    np.testing.assert_array_equal(np.isnan(row), [True] * 4 + [False] * 36)
    assert np.array_equal(row[4:], np.zeros(36))


def test_positive_constant_is_zero_and_zero_source_is_nan():
    """A constant positive field has zero sigma for both periods: the bands coincide,
    the base is nonzero and every elapsed bar is exactly 0. A constant zero volume has
    a zero short mid: NaN on every bar instead, warm-up and post-warm-up alike - the
    (1,1) pair removes the warm-up as an explanation."""
    frame = valid_ohlc([100.] * 20)
    result = bbtrend(offline_pool(frame), period_short=3, period_long=7, deviation=2)
    row = np.asarray(result.bbtrend, dtype=np.float64)
    np.testing.assert_array_equal(np.isnan(row), [True] * 6 + [False] * 14)
    assert np.array_equal(row[6:], np.zeros(14))

    zero_frame = volume_frame([0.] * 12)
    zero = bbtrend(offline_pool(zero_frame), period_short=1, period_long=1, deviation=2,
                   value='volume')
    zero_row = np.asarray(zero.bbtrend, dtype=np.float64)
    assert zero_row.shape == (12,) and np.isnan(zero_row).all(), \
        'periods (1,1) have no warm-up: a zero short mid alone must answer NaN'
    # the same tape with a nonzero constant answers 0 on every bar
    unit = bbtrend(offline_pool(volume_frame([1.] * 12)), period_short=1, period_long=1,
                   deviation=2, value='volume')
    assert np.array_equal(np.asarray(unit.bbtrend, dtype=np.float64), np.zeros(12))


def test_positive_scaling_of_the_whole_input_preserves_the_percent():
    """Every band and mid scales linearly with a positive factor, so the ratio (and the
    NaN mask) must not move; on this tape at least one value is nonzero."""
    base_frame = valid_ohlc(TREND_CLOSE)
    scaled_frame = valid_ohlc([3.5 * x for x in TREND_CLOSE])
    base_row = np.asarray(bbtrend(offline_pool(base_frame), period_short=2,
                                  period_long=3, deviation=2).bbtrend, dtype=np.float64)
    scaled_row = np.asarray(bbtrend(offline_pool(scaled_frame), period_short=2,
                                    period_long=3, deviation=2).bbtrend, dtype=np.float64)
    assert any(math.isfinite(value) and value != 0.0 for value in base_row)
    assert not series_problems(scaled_row, base_row)


def test_negating_the_input_is_invariant_not_negated():
    """Negation swaps every band's up/down role and flips the short mid, so BOTH the
    numerator and the denominator change sign: the percent survives unchanged. An
    implementation with only one sign wrong fails here, and a naive 'expect the negated
    row' would too - the oracle control above derives the invariance from the formula."""
    base_frame = valid_ohlc(TREND_CLOSE)
    flipped = valid_ohlc([-x for x in TREND_CLOSE])
    base_row = np.asarray(bbtrend(offline_pool(base_frame), period_short=2,
                                  period_long=3, deviation=2).bbtrend, dtype=np.float64)
    flipped_row = np.asarray(bbtrend(offline_pool(flipped), period_short=2,
                                     period_long=3, deviation=2).bbtrend, dtype=np.float64)
    # series_problems already refutes a merely-negated row: the oracle row holds values
    # like +8.7 and -5.13, and -row differs from row far beyond the tolerance there.
    assert any(math.isfinite(value) and abs(value) > 1.0 for value in base_row)
    assert not series_problems(flipped_row, base_row)


def test_the_public_answer_is_distinguishable_from_both_formula_confusions():
    """The contract names its two risks: the distances subtracted in the wrong order and
    the normalization on the LONG mid. On the trend tape both confusions give different
    numbers, and the public row must follow the oracle, not either variant."""
    frame = valid_ohlc(TREND_CLOSE)
    pool = offline_pool(frame)
    row = np.asarray(bbtrend(pool, period_short=2, period_long=3, deviation=2).bbtrend,
                     dtype=np.float64)
    oracle = np.array(bbtrend_oracle(TREND_CLOSE, 2, 3, 2), dtype=np.float64)
    flipped = np.array(bbtrend_oracle(TREND_CLOSE, 2, 3, 2, numerator_swap=True),
                       dtype=np.float64)
    long_mid = np.array(bbtrend_oracle(TREND_CLOSE, 2, 3, 2, divide_long=True),
                        dtype=np.float64)
    assert not series_problems(row, oracle)
    assert distinguishable(row, flipped), 'the numerator sides are silently swapped'
    assert distinguishable(row, long_mid), 'normalizing on the long mid changed nothing'
    assert any(math.isfinite(value) and abs(value) > 1.0 for value in row), \
        'the scale control needs a value above 1 %'
    assert distinguishable(row, oracle / 100.0), 'the percent factor is missing'


@pytest.mark.parametrize('value', VALUES)
def test_selected_value_field_is_used(value):
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = bbtrend(pool, period_short=4, period_long=7, deviation=2, value=value)
    expected = oracle_from_frame(frame, 4, 7, 2, value)
    problems = series_problems(np.asarray(result.bbtrend, dtype=np.float64), expected)
    assert not problems, f'value={value}: ' + '; '.join(problems)
    parameters = dict(result.parameters or {})
    assert parameters.get('value') == value, parameters


def test_fields_are_pairwise_distinguishable_and_independent_in_one_pool():
    """The contract's 'field and multiplier change in one pool' route: switching value
    and deviation on ONE cache serves every request its own oracle answer and never a
    neighbour's."""
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    rows = {}
    for value in VALUES:
        rows[('close-dev', value)] = bbtrend(pool, period_short=4, period_long=7,
                                             deviation=2, value=value).bbtrend
    for deviation in (0.5, 3.0):
        rows[('dev', deviation)] = bbtrend(pool, period_short=4, period_long=7,
                                           deviation=deviation).bbtrend
    for key, row in rows.items():
        wanted_value = key[1] if key[0] == 'close-dev' else 'close'
        wanted_dev = 2.0 if key[0] == 'close-dev' else key[1]
        expected = oracle_from_frame(frame, 4, 7, wanted_dev, wanted_value)
        assert not series_problems(np.asarray(row, dtype=np.float64), expected), key
    for (first_name, first), (second_name, second) in itertools.combinations(rows.items(), 2):
        # equal-period rows would coincide; here every pair differs on this tape
        assert distinguishable(first, second) or first_name == second_name, \
            f'{first_name} and {second_name} returned the same numbers'
    # the very first answer is still intact after the whole matrix
    assert same_values(rows[('close-dev', 'close')],
                       bbtrend(pool, period_short=4, period_long=7, deviation=2).bbtrend)


def test_volume_zero_short_mid_gives_nan_and_recovers():
    """The acceptance route on value='volume' with positive OHLC prices: the zero short
    mid poisons exactly its own bars and the row recovers on the next elapsed window."""
    pool = offline_pool(volume_frame(VOLUME_ZERO_MID))
    result = bbtrend(pool, period_short=2, period_long=3, deviation=2, value='volume')
    row = np.asarray(result.bbtrend, dtype=np.float64)
    np.testing.assert_array_equal(np.isnan(row), list(VOLUME_ZERO_NAN))
    expected = np.array(bbtrend_oracle(VOLUME_ZERO_MID, 2, 3, 2), dtype=np.float64)
    assert not series_problems(row, expected)
    assert row[2] < 0.0, 'the recovering bar must actually move, not stay frozen'
    assert abs(float(row[6]) - 200.0 / 3.0) <= 1e-9


def test_gaps_follow_the_actual_bands_and_recover():
    """With restore_empty_bars=False the NaN bar poisons every window that contains it,
    for either period, and nothing else; the NaN mask must equal the one derived from
    the ACTUAL BollingerBands rows, as the contract words it."""
    pool = offline_pool(valid_ohlc(GAP_CLOSE), restore_empty_bars=False)
    errors = np.geterr()
    try:
        short_bands = pool.BollingerBands(period=2, deviation=2)
        long_bands = pool.BollingerBands(period=3, deviation=2)
    finally:
        np.seterr(**errors)
    result = bbtrend(pool, period_short=2, period_long=3, deviation=2)
    row = np.asarray(result.bbtrend, dtype=np.float64)
    np.testing.assert_array_equal(np.isnan(row), list(GAP_NAN))
    expected = np.array(bbtrend_oracle(GAP_CLOSE, 2, 3, 2), dtype=np.float64)
    assert not series_problems(row, expected)

    mask = np.zeros(len(GAP_CLOSE), dtype=bool)
    for bands in (short_bands, long_bands):
        for field in ('mid_line', 'up_line', 'down_line'):
            mask |= np.isnan(np.asarray(getattr(bands, field), dtype=np.float64))
    mask |= np.asarray(short_bands.mid_line, dtype=np.float64) == 0.0
    np.testing.assert_array_equal(np.isnan(row), mask,
                                  'the NaN mask does not follow the actual band rows')


def test_short_history_is_all_nan_without_exceptions():
    """A history shorter than max(periods) answers an all-NaN row of the same length -
    the dependency's TooLittleData must never escape the public call. One bar is not
    tested: an offline Indicators pool over a 1-bar frame already dies in its own
    constructor on the approved base (IndexError), a baseline limitation outside this
    task, so 2 bars is the shortest honest history here."""
    for count in (2, 4, 30, 49):
        frame = distinct_frame(count)
        pool = offline_pool(frame)
        result = bbtrend(pool)  # defaults (20, 50)
        row = np.asarray(result.bbtrend, dtype=np.float64)
        assert row.shape == (count,), count
        assert row.dtype == np.dtype('float64'), count
        assert np.isnan(row).all(), f'{count} bars must never warm a period of 50'
        assert np.array_equal(time_of(result), time_of(frame)), count
        assert ROW in result.drawing_metadata()['series'], count
    # exactly max(periods) bars is the first defined bar; one less stays NaN
    frame = distinct_frame(50)
    pool = offline_pool(frame)
    row = np.asarray(bbtrend(pool).bbtrend, dtype=np.float64)
    assert np.isnan(row[:49]).all() and math.isfinite(row[49])


def test_slices_use_the_full_prehistory():
    frame = distinct_frame(160)
    pool = offline_pool(frame)
    kwargs = {'period_short': 4, 'period_long': 6, 'deviation': 2}
    full = bbtrend(pool, **kwargs)
    begin = frame.time.iloc[120].to_datetime64().astype('datetime64[ms]')
    sliced = bbtrend(pool, begin, **kwargs)
    assert len(sliced) == 40
    assert np.array_equal(time_of(sliced), time_of(frame)[120:])
    assert not series_problems(np.asarray(sliced.bbtrend, dtype=np.float64),
                               np.asarray(full.bbtrend, dtype=np.float64)[120:])
    assert math.isfinite(sliced.bbtrend[0]), 'the warm-up was reset at the slice edge'
    # and the same numbers also follow from the prior history through the oracle
    source = frame.close.to_numpy(dtype=np.float64)
    assert abs(float(sliced.bbtrend[0]) - bbtrend_oracle(source, 4, 6, 2)[120]) <= 1e-9
    # a Python-side slice of the full result is the same tail
    assert same_values(sliced.bbtrend, np.asarray(full.bbtrend)[120:])
    # inner window with an explicit end trims on both sides
    inner = bbtrend(pool, frame.time.iloc[20].to_datetime64().astype('datetime64[ms]'),
                    frame.time.iloc[35].to_datetime64().astype('datetime64[ms]'), **kwargs)
    assert len(inner) == 16
    assert same_values(inner.bbtrend, np.asarray(full.bbtrend)[20:36])


def test_result_structure_axis_dtype_and_input_invariance():
    """A period-1 short call makes the dependency hand out the source column itself:
    masking NaN in place must not corrupt OHLCV. The frame, the delivered arrays and a
    re-read of the pool must all survive the call untouched."""
    frame = manual_frame(2)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    result = bbtrend(pool, period_short=1, period_long=2, deviation=2)
    assert np.array_equal(time_of(result), np.asarray(ohlcv.time, dtype='datetime64[ms]'))
    row = np.asarray(result.bbtrend, dtype=np.float64)
    assert row.shape == (len(frame),) and row.dtype == np.dtype('float64')
    assert numeric_keys(result) == {ROW}
    parameters = dict(result.parameters or {})
    assert parameters.get('period_short') == 1
    assert parameters.get('period_long') == 2
    assert parameters.get('deviation') == 2.0
    assert parameters.get('value') == 'close', parameters
    pd.testing.assert_frame_equal(frame, untouched)
    stored = np.asarray(pool.OHLCV.full_data(None, pool.offline_timeframe).data['close'],
                        dtype=np.float64)
    np.testing.assert_array_equal(stored, frame.close.to_numpy(dtype=np.float64))
    assert np.isnan(row).tolist() == [True, False, False, False], 'the NaN is in the row only'


def test_getter_level_call_matches_the_attribute_call():
    pool = offline_pool(distinct_frame(60))
    via_getter = pool.get_indicator('BBTrend')(period_short=3, period_long=5, deviation=2)
    via_attribute = bbtrend(pool, period_short=3, period_long=5, deviation=2)
    assert same_values(via_getter.bbtrend, via_attribute.bbtrend)


# --------------------------------------------------- validation before the cache lookup

INVALID_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(np.bool_(False), id='numpy-bool-false'),
    pytest.param(1.0, id='float-equal-warmed-one'),
    pytest.param(2.0, id='float-equal-warmed-two'),
    pytest.param(np.float64(2.0), id='numpy-float'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param(2 + 0j, id='complex-equal-two'),
    pytest.param('2', id='digit-string'),
    pytest.param(b'2', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='zero'),
    pytest.param(-1, id='negative'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param(np.int64(-1), id='numpy-negative'),
    pytest.param(np.int16(-3), id='numpy-int16-negative'),
    pytest.param(np.timedelta64(2, 'm'), id='timedelta64-is-not-an-integer'),
    pytest.param(np.timedelta64(2, 'D'), id='timedelta64-days'),
    pytest.param(np.datetime64('NaT', 'ms'), id='datetime-NaT-is-not-an-integer'),
    pytest.param([2], id='unhashable-list'),
    pytest.param({'period_short': 2}, id='unhashable-dict'),
    pytest.param({2}, id='unhashable-set'),
    pytest.param(np.array([2]), id='unhashable-array'),
    pytest.param(np.array(2), id='zero-dimensional-array'),
]

INVALID_DEVIATIONS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(math.nan, id='nan'),
    pytest.param(np.float64('nan'), id='numpy-nan'),
    pytest.param(math.inf, id='positive-infinity'),
    pytest.param(-math.inf, id='negative-infinity'),
    pytest.param(0, id='zero-int'),
    pytest.param(0.0, id='zero-float'),
    pytest.param(-0.0, id='negative-zero'),
    pytest.param(0.0009, id='just-below-the-0.001-floor'),
    pytest.param(np.float64(0.0009), id='numpy-just-below-the-floor'),
    pytest.param(-2.0, id='negative'),
    pytest.param(2 + 0j, id='complex-equal-two'),
    pytest.param(np.complex128(2 + 0j), id='numpy-complex'),
    pytest.param('2.0', id='digit-string'),
    pytest.param(b'2', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(np.timedelta64(2, 'm'), id='timedelta64-is-not-a-real'),
    pytest.param(np.datetime64('NaT', 'ms'), id='datetime-NaT-is-not-a-real'),
    pytest.param([2.0], id='unhashable-list'),
    pytest.param({2}, id='unhashable-set'),
    pytest.param(np.array([2.0]), id='unhashable-array'),
    pytest.param(np.array(2.0), id='zero-dimensional-array'),
]

INVALID_VALUES = [
    pytest.param('CLOSE', id='uppercase'),
    pytest.param('Close', id='capitalized'),
    pytest.param('vol', id='unknown-field'),
    pytest.param('volumes', id='plural'),
    pytest.param('', id='empty-string'),
    pytest.param('close ', id='trailing-space'),
    pytest.param(b'close', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(5, id='int-column-index'),
    pytest.param(2.0, id='float'),
    pytest.param(True, id='bool'),
    pytest.param(['close'], id='unhashable-list'),
    pytest.param({'value': 'close'}, id='unhashable-dict'),
    pytest.param(np.array(['close']), id='unhashable-array'),
]


def _warmed_pool():
    """One pool warmed with the acceptance (1, 2) dev 2 answer and the default 20/50
    answer: aliases of 1 or 2 and of 20 must raise even though those keys exist."""
    pool = offline_pool(manual_frame(2))
    warm = bbtrend(pool, period_short=1, period_long=2, deviation=2)
    default = bbtrend(pool, period_short=20, period_long=20, deviation=2)
    return pool, (np.asarray(warm.bbtrend).copy(), np.asarray(default.bbtrend).copy())


def _valid_call(pool):
    return bbtrend(pool, period_short=1, period_long=2, deviation=2)


@pytest.mark.parametrize('parameter', ('period_short', 'period_long'))
@pytest.mark.parametrize('invalid', INVALID_PERIODS)
def test_invalid_period_is_bad_parameter_value_with_warm_cache(parameter, invalid):
    pool, (warm, default) = _warmed_pool()
    kwargs = {'period_short': 1, 'period_long': 2, 'deviation': 2}
    kwargs[parameter] = invalid
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        bbtrend(pool, **kwargs)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    assert same_values(_valid_call(pool).bbtrend, warm)
    assert same_values(bbtrend(pool, period_short=20, period_long=20, deviation=2).bbtrend,
                       default)


@pytest.mark.parametrize('invalid', INVALID_DEVIATIONS)
def test_invalid_deviation_is_bad_parameter_value_with_warm_cache(invalid):
    pool, (warm, default) = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        bbtrend(pool, period_short=1, period_long=2, deviation=invalid)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    assert same_values(_valid_call(pool).bbtrend, warm)


@pytest.mark.parametrize('invalid', INVALID_VALUES)
def test_invalid_value_is_bad_parameter_value_with_warm_cache(invalid):
    pool, (warm, default) = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        bbtrend(pool, period_short=1, period_long=2, deviation=2, value=invalid)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    assert same_values(_valid_call(pool).bbtrend, warm)


@pytest.mark.parametrize('parameter', ('period_short', 'period_long'))
def test_invalid_alias_never_returns_a_cached_answer(monkeypatch, parameter):
    """The MOM lesson: a warmed (1, 2) entry must not answer an alias of its key, and
    no invalid type may reach the lookup at all."""
    pool, (warm, _) = _warmed_pool()
    aliases = {'period_short': (True, 1.0, np.bool_(True), '1'),
               'period_long': (2.0, np.float64(2.0), '2')}

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an invalid alias reached the indicator cache')

    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        for alias in aliases[parameter]:
            kwargs = {'period_short': 1, 'period_long': 2, 'deviation': 2}
            kwargs[parameter] = alias
            with pytest.raises(LTIExceptionBadParameterValue):
                bbtrend(pool, **kwargs)
    assert same_values(_valid_call(pool).bbtrend, warm)


@pytest.mark.parametrize('parameter', ('period_short', 'period_long', 'deviation', 'value'))
def test_invalid_arguments_never_reach_the_cache_lookup(monkeypatch, parameter):
    pool, (warm, _) = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError(f'an invalid {parameter} reached the indicator cache')

    invalid_by_parameter = {
        'period_short': (True, 1.0, 0, -1, None, [1]),
        'period_long': (True, 2.0, 0, -2, None, [2]),
        'deviation': (True, False, 0.0, 0.0009, math.nan, math.inf, None, [2.0]),
        'value': ('CLOSE', 'vol', None, 5, True, ['close']),
    }
    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        for invalid in invalid_by_parameter[parameter]:
            kwargs = {'period_short': 1, 'period_long': 2, 'deviation': 2}
            kwargs[parameter] = invalid
            with pytest.raises(LTIExceptionBadParameterValue):
                bbtrend(pool, **kwargs)
    assert same_values(_valid_call(pool).bbtrend, warm)


@pytest.mark.parametrize('parameter', ('period_short', 'period_long'))
def test_unhashable_int_subclass_is_rejected_before_the_cache(monkeypatch, parameter):
    class Period(int):
        __hash__ = None

    pool, (warm, _) = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError(f'an unhashable {parameter} reached the indicator cache')

    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        kwargs = {'period_short': 1, 'period_long': 2, 'deviation': 2}
        kwargs[parameter] = Period(1 if parameter == 'period_short' else 2)
        with pytest.raises(LTIExceptionBadParameterValue):
            bbtrend(pool, **kwargs)
    assert same_values(_valid_call(pool).bbtrend, warm)


def test_unhashable_value_subclass_is_rejected_before_the_cache(monkeypatch):
    class Field(str):
        __hash__ = None

    pool, (warm, _) = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an unhashable value reached the indicator cache')

    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            bbtrend(pool, period_short=1, period_long=2, deviation=2, value=Field('close'))
    assert same_values(_valid_call(pool).bbtrend, warm)


@pytest.mark.parametrize('warmed', [False, True], ids=['cold', 'warm'])
@pytest.mark.parametrize('parameter', ('period_short', 'period_long'))
@pytest.mark.parametrize('unit', ('ns', 'D'))
def test_numpy_durations_are_rejected_before_the_cache(monkeypatch, warmed, parameter, unit):
    pool, _ = _warmed_pool() if warmed else (offline_pool(manual_frame(2)), (None, None))
    lookups = []
    original = pool.get_indicator_out_cached

    def observed(*args, **kwargs):
        lookups.append(args[0])
        return original(*args, **kwargs)

    arguments = {'period_short': 1, 'period_long': 2, 'deviation': 2}
    arguments[parameter] = np.timedelta64(arguments[parameter], unit)
    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', observed)
        with pytest.raises(LTIExceptionBadParameterValue):
            bbtrend(pool, **arguments)
    assert lookups == [], 'a duration reached the indicator result cache'


@pytest.mark.parametrize('period_short', [np.int64(1), np.int16(1), np.uint64(1), np.int32(1)])
@pytest.mark.parametrize('period_long', [np.int64(2), np.int8(2), np.uint64(2), 2])
def test_numpy_integer_periods_are_valid_and_share_the_plain_int_answer(period_short,
                                                                         period_long):
    pool, (warm, _) = _warmed_pool()
    result = bbtrend(pool, period_short=period_short, period_long=period_long, deviation=2)
    assert same_values(result.bbtrend, warm)
    parameters = dict(result.parameters or {})
    assert parameters['period_short'] == 1 and parameters['period_long'] == 2
    assert type(parameters['period_short']) is int and type(parameters['period_long']) is int
    # plain ints still answer identically after the numpy-key calls
    assert same_values(_valid_call(pool).bbtrend, warm)


@pytest.mark.parametrize('deviation', [0.001, 0.5, 2, 2.0, np.float64(2.5), np.float32(2.0),
                                       3, np.int64(3), np.uint64(2)])
def test_valid_deviations_are_accepted_at_the_boundary_and_above(deviation):
    """deviation is any finite real >= 0.001: the floor itself answers, ints and NumPy
    reals work and the row follows the oracle with that exact multiplier."""
    frame = valid_ohlc(TREND_CLOSE)
    pool = offline_pool(frame)
    result = bbtrend(pool, period_short=2, period_long=3, deviation=deviation)
    expected = np.array(bbtrend_oracle(TREND_CLOSE, 2, 3, float(deviation)), dtype=np.float64)
    assert not series_problems(np.asarray(result.bbtrend, dtype=np.float64), expected), \
        f'deviation={deviation!r}'
    assert dict(result.parameters)['deviation'] == float(deviation)


@pytest.mark.parametrize('period_short,period_long', [
    pytest.param(2 ** 64, 3, id='short-beyond-uint64'),
    pytest.param(2, 2 ** 64 + 7, id='long-far-beyond-uint64'),
    pytest.param(np.uint64(2 ** 64 - 1), 2, id='short-uint64-max'),
    pytest.param(2, np.int64(2 ** 63 - 1), id='long-int64-max'),
    pytest.param(10 ** 30, 10 ** 30, id='both-python-huge'),
])
def test_huge_periods_are_all_nan_of_their_own_length(period_short, period_long):
    """Huge periods are legal: the answer is an all-NaN row of the history length (no
    history of this length can warm them), without overflow and without disturbing the
    cache, and the original integers survive in the parameters."""
    frame = distinct_frame(12)
    pool = offline_pool(frame)
    warm = _valid_call(pool)
    result = bbtrend(pool, period_short=period_short, period_long=period_long, deviation=2)
    row = np.asarray(result.bbtrend, dtype=np.float64)
    assert row.shape == (12,) and row.dtype == np.dtype('float64')
    assert np.isnan(row).all(), 'no 12-bar history can warm a period of 2**64'
    assert np.array_equal(time_of(result), time_of(frame))
    parameters = dict(result.parameters or {})
    assert parameters['period_short'] == int(period_short)
    assert parameters['period_long'] == int(period_long)
    assert type(parameters['period_short']) is int
    assert type(parameters['period_long']) is int
    assert ROW in result.drawing_metadata()['series'], 'a present all-NaN row stays declared'
    assert same_values(_valid_call(pool).bbtrend, warm.bbtrend), 'the warm entry moved'


# --------------------------------------------------------------------- np.geterr policy

RAISE = {'divide': 'raise', 'invalid': 'raise', 'over': 'raise', 'under': 'raise'}
WARN = {'divide': 'warn', 'invalid': 'warn', 'over': 'warn', 'under': 'warn'}


def test_raise_policy_survives_the_nested_bands_and_the_zero_mid():
    """With every float trouble raised, the nested BollingerBands (0/0 in its z-score at
    the zero-sigma bars) and BBTrend's own /0 at the zero short mid must neither raise
    nor leak: the caller's policy is still the strict one afterwards and the numbers are
    the acceptance ones."""
    baseline = np.geterr()
    manual = offline_pool(manual_frame(2))
    volume = offline_pool(volume_frame(VOLUME_ZERO_MID))
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        try:
            np.seterr(**RAISE)
            first = bbtrend(manual, period_short=1, period_long=2, deviation=2)
            second = bbtrend(volume, period_short=2, period_long=3, deviation=2,
                             value='volume')
            after = np.geterr()
        finally:
            np.seterr(**baseline)
    assert after == RAISE, 'BBTrend changed the caller float policy'
    assert not series_problems(np.asarray(first.bbtrend, dtype=np.float64), arr(MANUAL_DEV2))
    np.testing.assert_array_equal(np.isnan(second.bbtrend), list(VOLUME_ZERO_NAN))


def test_warn_policy_survives_and_leaks_no_runtime_warning():
    baseline = np.geterr()
    volume = offline_pool(volume_frame(VOLUME_ZERO_MID))
    gap = offline_pool(valid_ohlc(GAP_CLOSE), restore_empty_bars=False)
    try:
        np.seterr(**WARN)
        with warnings.catch_warnings():
            warnings.simplefilter('error', RuntimeWarning)
            bbtrend(volume, period_short=2, period_long=3, deviation=2, value='volume')
            bbtrend(gap, period_short=2, period_long=3, deviation=2)
        after = np.geterr()
    finally:
        np.seterr(**baseline)
    assert after == WARN, 'BBTrend changed the caller float policy'


def test_default_policy_is_untouched_by_success_and_by_rejection():
    baseline = np.geterr()
    pool = offline_pool(distinct_frame(60))
    bbtrend(pool, period_short=5, period_long=9, deviation=2)
    assert np.geterr() == baseline
    for invalid_call in (
            lambda: bbtrend(pool, period_short=True, period_long=9, deviation=2),
            lambda: bbtrend(pool, period_short=5, period_long=9, deviation=0),
            lambda: bbtrend(pool, period_short=5, period_long=9, deviation=2, value='CLOSE')):
        with pytest.raises(LTIExceptionBadParameterValue):
            invalid_call()
        assert np.geterr() == baseline, 'a rejected call touched the float policy'


def test_rejected_call_keeps_a_strict_policy():
    baseline = np.geterr()
    pool = offline_pool(manual_frame(2))
    try:
        np.seterr(**RAISE)
        with pytest.raises(LTIExceptionBadParameterValue):
            bbtrend(pool, period_short=True, period_long=2, deviation=2)
        after = np.geterr()
    finally:
        np.seterr(**baseline)
    assert after == RAISE, 'the exception path leaked the dependency float policy'


# ------------------------------------------------- declaration / metadata / help / plot

def bbtrend_module():
    return importlib.import_module(MODULE)


def test_output_series_declares_the_single_row():
    module = bbtrend_module()
    assert module.OUTPUT_SERIES == module.DRAWING.output_series()
    assert [item['name'] for item in module.OUTPUT_SERIES] == [ROW], module.OUTPUT_SERIES
    pool = offline_pool(distinct_frame(60))
    result = bbtrend(pool, period_short=5, period_long=9, deviation=2)
    for view, label in ((result, 'runtime'), (result[:5], 'slice'), (result.copy(), 'copy')):
        assert view.data['output_series'] == module.OUTPUT_SERIES, label
        assert [item['name'] for item in view.output_series] == [ROW], label


def test_drawing_metadata_percent_bars_and_zero_level_on_own_scale():
    pool = offline_pool(distinct_frame(60))
    result = bbtrend(pool, period_short=5, period_long=9, deviation=2)
    metadata = result.drawing_metadata()
    assert set(metadata['series']) == {ROW}, metadata['series']
    described = metadata['series'][ROW]
    assert described['unit'] == 'percent', described
    assert described['scale'] not in (None, 'price', 'volume'), described
    bar_layers = [layer for layer in metadata['layers'] if layer['kind'] == 'bars']
    assert [layer['field'] for layer in bar_layers] == [ROW], metadata['layers']
    levels = [layer for layer in metadata['layers'] if layer['kind'] == 'level']
    assert [layer['value'] for layer in levels] == [0.0], metadata['layers']
    for layer in levels:
        assert layer['scale'] == described['scale'], layer
    assert not [layer for layer in metadata['layers'] if layer['kind'] == 'axis_limits'], \
        'an axis limit would clamp the percent panel away from the data'
    panels = resolved_panels(metadata)
    assert panels[ROW] == described['scale'], panels
    assert panels[ROW] not in (None, 'price', 'volume'), panels


def test_metadata_survives_slices_and_all_nan_history():
    pool = offline_pool(distinct_frame(60))
    result = bbtrend(pool, period_short=5, period_long=9, deviation=2)
    for view, label in ((result[:3], 'slice'), (result.copy(), 'copy')):
        metadata = view.drawing_metadata()
        assert set(metadata['series']) == {ROW}, label
    tiny = bbtrend(offline_pool(distinct_frame(5)))  # defaults never warm up on 5 bars
    assert np.all(np.isnan(tiny.bbtrend))
    metadata = tiny.drawing_metadata()
    assert set(metadata['series']) == {ROW}, 'an all-NaN row is still a present row'
    assert [layer['field'] for layer in metadata['layers'] if layer['kind'] == 'bars'] == [ROW]


def test_bbtrend_is_listed_and_documented():
    assert 'BBTrend' in lti.indicators_list()
    assert 'BBTrend(' in str(lti.help(2)), 'BBTrend is missing from the indicator help'


def test_plot_draws_bars_and_zero_level_on_a_panel_of_its_own():
    frame = valid_ohlc(TREND_CLOSE * 6)  # 48 bars of a repeating wiggle: both signs occur
    pool = offline_pool(frame)
    result = bbtrend(pool, period_short=2, period_long=3, deviation=2)
    assert np.isfinite(result.bbtrend).sum() > 10
    opened = set(plt.get_fignums())
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) == 3, 'BBTrend must add exactly one panel of its own'
        panel = fig.axes[2]
        heights = bars_heights(panel)
        assert heights.size > 0, 'no bbtrend bar was drawn'
        row = np.asarray(result.bbtrend, dtype=np.float64)
        np.testing.assert_array_equal(np.isnan(heights), np.isnan(row))
        finite = ~np.isnan(row)
        assert not series_problems(heights[finite], row[finite]), 'the drawn bars differ'
        assert any(value < 0 for value in heights[finite]), 'the tape lost its negative bars'
        assert level_lines(panel, 0.0), 'the declared level 0 was not drawn on the panel'
        for index, axis in enumerate(fig.axes[:2]):
            assert not level_lines(axis, 0.0), f'the zero level leaked onto axis {index}'
            # candles and volume bars are finite: a NaN bar height here means a bbtrend
            # bar was painted onto the wrong axes.
            assert not any(math.isnan(float(patch.get_height())) for patch in axis.patches), \
                f'NaN bars leaked onto axis {index}'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


def test_plot_of_an_all_nan_row_keeps_its_panel():
    pool = offline_pool(distinct_frame(5))
    result = bbtrend(pool)  # defaults (20, 50): every value is NaN here
    opened = set(plt.get_fignums())
    fig = result.plot()
    try:
        assert len(fig.axes) == 3
        panel = fig.axes[2]
        heights = bars_heights(panel)
        if heights.size:
            assert np.isnan(heights).all(), 'an all-NaN row grew finite bars'
        assert level_lines(panel, 0.0), 'the zero level must stay with the panel'
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


# --------------------------------------------------------------- real online local path

BARS_PER_DAY = 1440
ONLINE_DEFAULTS = dict(period_short=20, period_long=50, deviation=2.0, value='close')
ONLINE_EXTRA = dict(period_short=3, period_long=7, deviation=0.5, value='high')


def minute_rows(count=BARS_PER_DAY):
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    return [(utc(START) + position * MINUTE,
             *(float(fields[value][position]) for value in VALUES))
            for position in range(count)]


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Real online path: a local adapter plus LTI's own SQLite producer and cache."""
    rows = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'bbtrend-online.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), START, START,
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source, rows
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def online_table(pool, value):
    return np.asarray(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')).data[value],
                      dtype=np.float64)


def online_oracle(rows, value, period_short, period_long, deviation):
    source = [row[VALUES.index(value) + 1] for row in rows]
    return np.array(bbtrend_oracle(source, period_short, period_long, deviation),
                    dtype=np.float64)


def test_online_table_matches_the_adapter_rows(online_pool):
    """Positive control of the real data path; GREEN on the base: a BBTrend failure
    below is about BBTrend, not about the adapter/SQLite/OHLCV chain."""
    pool, source, rows = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert len(ohlcv) == BARS_PER_DAY
    assert np.array_equal(time_of(ohlcv), np.array([row[0] for row in rows],
                                                   dtype='datetime64[ms]'))
    assert source.requests, 'the local adapter was never asked for bars'
    for position, value in enumerate(VALUES, start=1):
        got = np.asarray(ohlcv.data[value], dtype=np.float64)
        want = np.array([row[position] for row in rows], dtype=np.float64)
        assert np.array_equal(got, want), value


def test_online_matches_the_scalar_oracle(online_pool):
    pool, _, rows = online_pool
    for kwargs in (ONLINE_DEFAULTS, ONLINE_EXTRA):
        result = bbtrend(pool, SYMBOL, '1m', START, START, **kwargs)
        expected = online_oracle(rows, kwargs['value'], kwargs['period_short'],
                                 kwargs['period_long'], kwargs['deviation'])
        problems = series_problems(np.asarray(result.bbtrend, dtype=np.float64), expected)
        assert not problems, f'{kwargs}: ' + '; '.join(problems)
        assert math.isfinite(result.bbtrend[max(kwargs['period_short'],
                                                kwargs['period_long']) - 1])


def test_online_subrange_keeps_history_and_rejects_invalid_without_rereading(online_pool):
    pool, source, rows = online_pool
    full = bbtrend(pool, SYMBOL, '1m', START, START, **ONLINE_DEFAULTS)
    expected = online_oracle(rows, 'close', 20, 50, 2.0)
    sliced = bbtrend(pool, SYMBOL, '1m', utc(START) + 720 * MINUTE,
                     utc(START) + 1439 * MINUTE, **ONLINE_DEFAULTS)
    assert len(sliced) == 720
    assert same_values(np.asarray(sliced.bbtrend), np.asarray(full.bbtrend)[720:])
    assert math.isfinite(sliced.bbtrend[0]), 'the warm-up was reset at the slice'
    assert abs(float(sliced.bbtrend[0]) - float(expected[720])) <= 1e-9
    requests_before = len(source.requests)
    for invalid_short in (True, 1.0, 0, -3, None, '20', np.timedelta64(20, 'm')):
        with pytest.raises(LTIExceptionBadParameterValue):
            bbtrend(pool, SYMBOL, '1m', START, START, period_short=invalid_short,
                    period_long=50, deviation=2.0)
    with pytest.raises(LTIExceptionBadParameterValue):
        bbtrend(pool, SYMBOL, '1m', START, START, period_short=20, period_long=50,
                deviation=0.0009)
    assert len(source.requests) == requests_before, 'a rejected call re-read the source'
    again = bbtrend(pool, SYMBOL, '1m', START, START, **ONLINE_DEFAULTS)
    assert same_values(again.bbtrend, full.bbtrend), 'rejected calls damaged the warm result'
    huge = bbtrend(pool, SYMBOL, '1m', START, START, period_short=2 ** 64, period_long=50,
                   deviation=2.0)
    assert len(huge) == BARS_PER_DAY and np.isnan(huge.bbtrend).all()


@pytest.mark.parametrize('periods', [(2, 2), (1, 2)])
@pytest.mark.parametrize('new_bar', [False, True])
def test_fix1_live_bands_use_one_snapshot(monkeypatch, lti_environment, periods, new_bar):
    from support.clock import Clock
    Clock('2025-01-01T00:02:30' if new_bar else '2025-01-01T00:01:30').install(monkeypatch)
    start = np.datetime64('2025-01-01', 'ms')
    key = (SYMBOL, '1m')
    first = [(start, 10., 10., 10., 10., 5.),
             (start + MINUTE, 20., 20., 20., 20., 5.)]
    second = (first + [(start + 2 * MINUTE, 30., 30., 30., 30., 5.)]) if new_bar else [
        first[0], (start + MINUTE, 20., 30., 20., 30., 5.)]

    class TickSource(LocalSource):
        def bars_online_request(self, *args):
            self.select(int(bool(self.requests)))
            return super().bars_online_request(*args)

    source = TickSource([{key: first}, {key: second}], history_start=start)
    pool = lti.Indicators(source.install(monkeypatch), start,
                          with_incomplete_bar=True, print_log=False)
    try:
        actual = pool.BBTrend(*key, period_short=periods[0], period_long=periods[1])
        assert len(source.requests) == 1
        np.testing.assert_array_equal(actual.time, np.array([row[0] for row in first]))
        np.testing.assert_allclose(actual.bbtrend, bbtrend_oracle([10., 20.], *periods, 2.),
                                   atol=ATOL, rtol=RTOL, equal_nan=True)
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_fix1_finite_percent_survives_edge_subtraction(policy):
    pool = offline_pool(valid_ohlc([1., 1., 1e308]))
    with np.errstate(all=policy), warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        before = np.geterr()
        out = pool.BBTrend(period_short=1, period_long=3, deviation=2.8)
        assert np.geterr() == before
    assert np.isnan(out.bbtrend[:2]).all()
    assert out.bbtrend[-1] == pytest.approx(133.33333333333334, rel=RTOL, abs=ATOL)


@pytest.mark.parametrize('warmed', [False, True])
def test_fix1_deviation_preserves_original_boundary_and_accepts_fraction(monkeypatch, warmed):
    pool = offline_pool(manual_frame(2))
    if warmed:
        pool.BBTrend(period_short=1, period_long=2, deviation=0.001)
    boundary = np.nextafter(np.longdouble('0.001'), np.longdouble(0))
    with monkeypatch.context() as patch:
        def no_cache(*args, **kwargs):
            pytest.fail('invalid original deviation reached the cache')
        patch.setattr(pool, 'get_indicator_out_cached', no_cache)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.BBTrend(period_short=1, period_long=2, deviation=boundary)
    actual = pool.BBTrend(period_short=1, period_long=2, deviation=Fraction(1, 2))
    expected = pool.BBTrend(period_short=1, period_long=2, deviation=0.5)
    np.testing.assert_array_equal(actual.bbtrend, arr(MANUAL_DEV_HALF))
    np.testing.assert_array_equal(actual.bbtrend, expected.bbtrend)


@pytest.mark.parametrize('window', [[1e-200, 2e-200], [1., 1., 1e308]])
def test_fix1_oracle_uses_scaled_population_standard_deviation(window):
    mid, upper, lower = bands_oracle(window, len(window), 1.)
    expected_mid = math.fsum(window) / len(window)
    expected_std = statistics.pstdev(window)
    assert expected_std > 0 and math.isfinite(expected_std)
    assert upper[-1] == pytest.approx(expected_mid + expected_std, rel=RTOL, abs=0)
    assert lower[-1] == pytest.approx(expected_mid - expected_std, rel=RTOL, abs=0)


@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_fix2_underflow_in_bands_preserves_finite_percent_and_policy(policy):
    volumes = [1e-307, 2e-307]
    pool = offline_pool(volume_frame(volumes))
    expected = bbtrend_oracle(volumes, 1, 2, 0.3)
    with np.errstate(divide='raise', invalid='raise', over='raise', under=policy):
        before = np.geterr()
        with warnings.catch_warnings():
            warnings.simplefilter('error', RuntimeWarning)
            out = pool.BBTrend(period_short=1, period_long=2, deviation=0.3, value='volume')
        assert np.geterr() == before
    np.testing.assert_array_equal(np.isnan(out.bbtrend), np.isnan(expected))
    np.testing.assert_allclose(out.bbtrend, expected, atol=ATOL, rtol=RTOL, equal_nan=True)


def test_bands_preserve_adjacent_large_price_width_around_a_gap():
    level = 1e14
    step = math.ulp(level)
    closes = [level, math.nextafter(level, math.inf), math.nan, level, level]
    pool = offline_pool(valid_ohlc(closes), restore_empty_bars=False)
    result = pool.BollingerBands(period=2, deviation=4)
    np.testing.assert_array_equal(np.isnan(result.mid_line), [True, False, True, True, False])
    # The half-step midpoint rounds to level, while four population stds are two steps.
    np.testing.assert_array_equal(result.up_line, [math.nan, level + 2 * step,
                                                   math.nan, math.nan, level])
    np.testing.assert_array_equal(result.down_line, [math.nan, level - 2 * step,
                                                     math.nan, math.nan, level])


def test_bbtrend_retains_width_when_squared_deviations_are_subnormal():
    volumes = [value * 2.0**-538 for value in (2.0, 5.0, 5.0, 2.0, 2.0)]
    pool = offline_pool(volume_frame(volumes))
    result = pool.BBTrend(period_short=1, period_long=2, deviation=0.5, value='volume')
    expected = bbtrend_oracle(volumes, 1, 2, 0.5)
    np.testing.assert_array_equal(np.isnan(result.bbtrend), [True, False, False, False, False])
    assert expected[1] > 0 > expected[3]
    assert not series_problems(result.bbtrend, arr(expected))
