"""Independent TASK-040 Donchian Channels checks written from the approved contract only.

Every expected number comes from one of the approved oracles, never from the implementation:

* the hand-fixed contract vectors (high=[12,16,14,13,15], low=[8,10,9,11,12]) with an
  explicit NaN mask;
* an independent pure Python scalar loop: plain max(high window)/min(low window) plus the
  half-sum over every full window, then a signed index shift out[i] = base[i - offset]
  with a boundary check (no wraparound), then the requested slice;
* the saved Pine observation of TASK-038 (docs/tasks/bbw-reference.csv, 15 rows): the bbw
  column is fed to the numerical function as-is, period 3 must reproduce
  highest_expansion and a separate call with period 2 must reproduce lowest_contraction,
  all 30 cells with exact NaN masks and atol 1e-9.

On the approved base d37042ee the DonchianChannels module does not exist yet, so every
module-dependent check is RED (LTIExceptionIndicatorNotFound / ModuleNotFoundError or the
strict catalog), while the oracles, the saved-observation controls and the real-source
controls stay GREEN. That split is recorded in TASK-040-independent-tests-20261121.
"""
import importlib
import math

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue
from live_trading_indicators.indicators_set import Indicators
from support.source import LocalSource, SOURCE_ID

MODULE = 'live_trading_indicators.indicators_set.DonchianChannels'
SYMBOL = 'donchian/test'
START = '2024-01-01'
MINUTE = np.timedelta64(1, 'm')
ATOL = 1e-9
NAMES = ('up_line', 'down_line', 'mid_line')

# The acceptance vectors of the approved contract, verbatim.
HIGH_MANUAL = (12., 16., 14., 13., 15.)
LOW_MANUAL = (8., 10., 9., 11., 12.)

# Saved Pine observation (TASK-038): TradingView already percent-normalized the band width,
# so these values are the direct numerical input; they must never be divided again.
PINE_BBW = (math.nan, 200 / 3, 0., 200 / 3, 0., 0., 0., 200 / 3, 200 / 3, 400.,
            math.nan, math.nan, math.nan, math.nan, 400.)
PINE_HIGHEST_3 = (math.nan, math.nan, 200 / 3, 200 / 3, 200 / 3, 200 / 3, 0., 200 / 3,
                  200 / 3, 400., 400., 400., 400., 400., 400.)
PINE_LOWEST_2 = (math.nan, 200 / 3, 0., 0., 0., 0., 0., 0., 200 / 3, 200 / 3,
                 200 / 3, 200 / 3, 200 / 3, 200 / 3, 400.)


# ------------------------------------------------------------------------------ oracles

def finite_base_oracle(high, low, period):
    """Independent reference for offset=0 on finite values: plain window extremes.

    A Python loop over every full window; the window includes the current bar. The first
    period-1 rows have no full window and stay NaN. mid is the half-sum of the two lines.
    """
    high = [float(value) for value in high]
    low = [float(value) for value in low]
    up, down, mid = [], [], []
    for index in range(len(high)):
        if index < period - 1:
            up.append(math.nan)
            down.append(math.nan)
            mid.append(math.nan)
            continue
        top = max(high[index - period + 1:index + 1])
        bottom = min(low[index - period + 1:index + 1])
        up.append(top)
        down.append(bottom)
        mid.append((top + bottom) / 2)
    return up, down, mid


def index_shift(base, offset):
    """Autonomous index-shift reference: out[i] = base[i - offset], index outside the full
    axis is NaN (no wraparound). offset may be any Python int."""
    size = len(base)
    result = []
    for index in range(size):
        source = index - offset
        result.append(base[source] if 0 <= source < size else math.nan)
    return result


def donchian_oracle(high, low, period, offset):
    """Channel over the full available history, then the signed shift of all three rows."""
    up, down, mid = finite_base_oracle(high, low, period)
    return index_shift(up, offset), index_shift(down, offset), index_shift(mid, offset)


def pine_extreme_reference(values, period, kind):
    """The NaN rule read off the saved observation, never invented here:

    * rows before the window has elapsed (index < period-1) are NaN (asymmetric warmup:
      period 3 freezes two rows, period 2 freezes one);
    * while the current bar is NaN the line is frozen at the previous row;
    * otherwise the extreme of the finite members of the bar window.

    It reproduces both saved columns cell by cell; see
    test_pine_reference_reproduces_the_saved_observation. This reference exists to keep the
    saved fixture and the comparison machinery honest; the implementation is only ever
    compared against the saved cells themselves, not against this generalization.
    """
    values = [float(value) for value in values]
    out = []
    previous = math.nan
    for index, value in enumerate(values):
        if index < period - 1:
            current = math.nan
        elif math.isnan(value):
            current = previous
        else:
            window = [x for x in values[index - period + 1:index + 1] if not math.isnan(x)]
            current = max(window) if kind == 'max' else min(window)
        out.append(current)
        previous = current
    return out


def vector_problems(actual, expected):
    """Exact comparison of dtype, shape, NaN mask and bit-identical finite values."""
    if not isinstance(actual, np.ndarray):
        return [f'type={type(actual).__name__} expected numpy.ndarray']
    problems = []
    if actual.dtype != np.dtype('float64'):
        problems.append(f'dtype={actual.dtype} expected float64')
    if actual.shape != expected.shape:
        problems.append(f'shape={actual.shape} expected {expected.shape}')
        return problems
    actual_nan = np.isnan(actual)
    expected_nan = np.isnan(expected)
    if not np.array_equal(actual_nan, expected_nan):
        first = int(np.flatnonzero(actual_nan != expected_nan)[0])
        problems.append(f'nan_mask index={first} actual_nan={bool(actual_nan[first])} '
                        f'expected_nan={bool(expected_nan[first])}')
    both = ~actual_nan & ~expected_nan
    if not np.array_equal(actual[both], expected[both]):
        position = int(np.flatnonzero(actual[both] != expected[both])[0])
        problems.append(f'value index={position} actual={actual[both][position]!r} '
                        f'expected={expected[both][position]!r}')
    return problems


def tolerance_problems(actual, expected, atol=ATOL):
    """Structure and NaN mask exact, finite values within atol; for the saved Pine cells."""
    if not isinstance(actual, np.ndarray) or actual.dtype != np.dtype('float64'):
        return [f'dtype={getattr(actual, "dtype", type(actual).__name__)} expected float64']
    problems = []
    if actual.shape != expected.shape:
        return [f'shape={actual.shape} expected {expected.shape}']
    if not np.array_equal(np.isnan(actual), np.isnan(expected)):
        first = int(np.flatnonzero(np.isnan(actual) != np.isnan(expected))[0])
        problems.append(f'nan_mask index={first}')
    finite = ~np.isnan(expected)
    delta = float(np.abs(actual[finite] - expected[finite]).max()) if finite.any() else 0.0
    if delta > atol:
        problems.append(f'delta={delta!r} exceeds atol={atol!r}')
    return problems


def array(list_values):
    return np.array(list_values, dtype=np.float64)


# ------------------------------------------------------------------------------ fixtures

def manual_frame(closes=None):
    """Five contract bars; open/close stay strictly inside [low, high] so the frame is valid."""
    length = len(HIGH_MANUAL)
    if closes is None:
        closes = [9.5, 12.0, 10.0, 11.5, 12.5]
    opens = [10.0, 13.0, 11.5, 12.0, 13.5]
    return pd.DataFrame({
        'time': pd.date_range(START, periods=length, freq=pd.to_timedelta(MINUTE)),
        'open': opens,
        'high': list(HIGH_MANUAL),
        'low': list(LOW_MANUAL),
        'close': closes,
        'volume': [1.0, 2.0, 3.0, 4.0, 5.0],
    })


def pine_pattern_frame():
    """The 15-row Pine observation as bars: high=low=bbw, NaN rows kept as real gaps."""
    values = np.array(PINE_BBW, dtype=np.float64)
    return pd.DataFrame({
        'time': pd.date_range(START, periods=len(values), freq=pd.to_timedelta(MINUTE)),
        'open': values,
        'high': values,
        'low': values,
        'close': values,
        'volume': np.where(np.isnan(values), 0.0, 7.0),
    })


def gapped_frame(highs, lows):
    """Bars carrying exactly the given high/low columns; NaN rows stay real gaps.

    open and close are finite anchors inside the bar so only the tested column is gapped,
    and the pipeline delivers the pattern untouched (verified by assert_columns_delivered).
    """
    highs = array(highs)
    lows = array(lows)
    anchor = np.where(np.isnan(highs), lows, highs)
    anchor = np.where(np.isnan(anchor), 1.0, anchor)
    return pd.DataFrame({
        'time': pd.date_range(START, periods=len(highs), freq=pd.to_timedelta(MINUTE)),
        'open': anchor,
        'high': highs,
        'low': lows,
        'close': anchor,
        'volume': np.where(np.isnan(highs) & np.isnan(lows), 0.0, 3.0),
    })


def assert_columns_delivered(pool, highs, lows):
    """Numerical input boundary: the OHLCV columns equal the fixture pattern, NaN mask included."""
    ohlcv = offline_ohlcv(pool)
    for field, pattern in (('high', highs), ('low', lows)):
        column = column_of(ohlcv, field)
        expected = array(pattern)
        assert np.array_equal(np.isnan(column), np.isnan(expected)), field
        assert np.array_equal(column[~np.isnan(expected)], expected[~np.isnan(expected)]), field


def distinct_fields(index):
    """Independent shapes per field so high/low cannot silently be another column."""
    opening = 100.0 + (index * 3) % 17
    closing = opening + 2.0 + 0.25 * (index % 9)
    return {
        'open': opening,
        'high': max(opening, closing) + 1.0 + 0.125 * (index % 11),
        'low': min(opening, closing) - 1.0 - 0.0625 * (index % 9),
        'close': closing,
        'volume': 5.0 + (index * 13) % 23,
    }


def distinct_frame(count=24):
    fields = {field: [] for field in ('open', 'high', 'low', 'close', 'volume')}
    for position in range(count):
        for field, value in distinct_fields(float(position)).items():
            fields[field].append(value)
    return pd.DataFrame({'time': pd.date_range(START, periods=count, freq=pd.to_timedelta(MINUTE)),
                         **fields})


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def same_values(left, right):
    """array_equal with NaN equal to NaN: the channel carries NaN warmup rows."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def column_of(ohlcv, field):
    return np.asarray(ohlcv.data[field], dtype=np.float64)


def offline_ohlcv(pool):
    return pool.OHLCV.full_data(None, pool.offline_timeframe)


def assert_channel(result, expected, *, time_axis, period, offset, label):
    """Compare the three rows, the axis, the length and the effective parameters."""
    problems = []
    for name in NAMES:
        problems += [f'{name}: {problem}' for problem in vector_problems(getattr(result, name), expected[name])]
    if len(result) != len(expected['up_line']):
        problems.append(f'length={len(result)} expected {len(expected["up_line"])}')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append(f'time axis first={result.time[0]!r} last={result.time[-1]!r}')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != int(period):
        problems.append(f'parameters period={parameters.get("period")!r} expected {int(period)!r}')
    if parameters.get('offset') != int(offset):
        problems.append(f'parameters offset={parameters.get("offset")!r} expected {int(offset)!r}')
    assert not problems, f'{label}: ' + '; '.join(problems)
    for name in NAMES:
        values = getattr(result, name)
        assert values.dtype == np.dtype('float64'), (label, name, values.dtype)


def expected_channel(high, low, period, offset):
    up, down, mid = donchian_oracle(high, low, period, offset)
    return {'up_line': array(up), 'down_line': array(down), 'mid_line': array(mid)}


# ----------------------------------------------------------------- catalog and help on base

def test_donchian_is_listed_and_documented():
    assert 'DonchianChannels' in lti.indicators_list()
    assert 'DonchianChannels(' in str(lti.help(2)), 'the one-line help misses the indicator'


def test_help_describes_the_signed_offset_and_the_unshifted_axis():
    module = importlib.import_module(MODULE)
    doc = str(module.__doc__ or '')
    lowered = doc.lower()
    assert 'donchianchannels(' in lowered, doc
    assert 'offset' in lowered, 'the public help never explains offset'
    # A negative offset moves values of later bars into earlier rows.
    assert re_search(lowered, r'(negative|backward)'), 'the help must describe the negative direction'
    assert re_search(lowered, r'(later|future|more recent)'), 'the help must say which bars a negative offset brings'
    assert re_search(lowered, r'(earlier|before the|beginning)'), 'the help must say where they arrive'
    # The time axis itself is not shifted: rows keep their candles.
    assert re_search(lowered, r'(not shifted|unshifted|unchanged|same time|axis.{0,40}(not|coincide|match))'), \
        'the help must state that the time axis is not shifted'


def re_search(text, pattern):
    import re
    return re.search(pattern, text) is not None


# --------------------------------------------------------------------------- oracle controls

def test_finite_oracle_reproduces_the_contract_vectors():
    up, down, mid = finite_base_oracle(HIGH_MANUAL, LOW_MANUAL, 3)
    assert np.array_equal(np.isnan(up[:2]), [True, True])
    assert up[2:] == [16., 16., 15.]
    assert down[2:] == [8., 9., 9.]
    assert mid[2:] == [12., 12.5, 12.]


def test_index_shift_oracle_reproduces_the_contract_defaults():
    up, down, mid = finite_base_oracle(HIGH_MANUAL, LOW_MANUAL, 3)
    assert index_shift(up, 1) == [math.nan, math.nan, math.nan, 16., 16.]
    assert index_shift(down, 1) == [math.nan, math.nan, math.nan, 8., 9.]
    assert index_shift(mid, 1) == [math.nan, math.nan, math.nan, 12., 12.5]
    # The window still includes the current bar at offset=0; -1 pulls later bars earlier.
    assert index_shift(up, 0) == up
    assert index_shift(up, -1) == [math.nan, 16., 16., 15., math.nan]
    # |offset| >= full length: every index leaves the axis, the whole row is NaN.
    for offset in (5, -5, 6, -6, 10**20, -10**20):
        for base in (up, down, mid):
            assert all(math.isnan(value) for value in index_shift(base, offset)), offset


def test_index_shift_oracle_never_wraps_around():
    base = [float(value) for value in range(5)]
    shifted = index_shift(base, -2)
    assert shifted[:3] == [2., 3., 4.] and all(math.isnan(value) for value in shifted[3:])
    wrapped = array([base[(index + 2) % 5] for index in range(5)])  # [2, 3, 4, 0, 1]
    assert vector_problems(wrapped, array(shifted)), 'a wraparound substitution must be distinguishable'
    wrapped_forward = array([base[(index - 2) % 5] for index in range(5)])  # [3, 4, 0, 1, 2]
    assert vector_problems(wrapped_forward, array(index_shift(base, 2))), 'offset=2 wrapped unnoticed'


def test_pine_reference_reproduces_the_saved_observation():
    """Fixture self-check: the saved cells and the comparison machinery agree (base GREEN)."""
    highest = pine_extreme_reference(PINE_BBW, 3, 'max')
    lowest = pine_extreme_reference(PINE_BBW, 2, 'min')
    assert not tolerance_problems(array(highest), array(PINE_HIGHEST_3))
    assert not tolerance_problems(array(lowest), array(PINE_LOWEST_2))
    # Asymmetric initial warmup is part of the observation: two rows vs one row.
    assert np.isnan(highest[:2]).all() and math.isfinite(highest[2])
    assert math.isnan(lowest[0]) and math.isfinite(lowest[1])


def test_ordinary_nan_propagating_windows_are_not_the_pine_rule():
    """Negative control: plain NaN-poisonous max/min cannot satisfy the saved cells."""
    naive_max = [math.nan if index < 2 else max(PINE_BBW[index - 2:index + 1]) for index in range(15)]
    assert tolerance_problems(array(naive_max), array(PINE_HIGHEST_3)), \
        'the saved observation must reject NaN-propagating max'
    naive_min = [math.nan if index < 1 else min(PINE_BBW[index - 1:index + 1]) for index in range(15)]
    assert tolerance_problems(array(naive_min), array(PINE_LOWEST_2)), \
        'the saved observation must reject NaN-propagating min'


def test_carry_free_and_warmup_free_variants_are_rejected():
    """More negative controls for the exact saved rows (no invented rules, only the fixture)."""
    # Extreme of the finite members, but an all-NaN window yields NaN instead of a frozen line.
    ignore_only = []
    for index in range(15):
        if index < 2:
            ignore_only.append(math.nan)
            continue
        window = [x for x in PINE_BBW[index - 2:index + 1] if not math.isnan(x)]
        ignore_only.append(max(window) if window else math.nan)
    assert tolerance_problems(array(ignore_only), array(PINE_HIGHEST_3)), \
        'row 12 of the observation has no finite member and is not NaN'

    # Dropping the period-3 warmup is also visible in the saved cells: rows 0 and 1 are NaN
    # there, although row 1 already has the finite member 200/3 in its partial window.
    no_warmup = pine_extreme_reference(PINE_BBW, 3, 'max')
    no_warmup[1] = 200 / 3
    assert tolerance_problems(array(no_warmup), array(PINE_HIGHEST_3))

    # Freezing on a NaN bar must not be confused with treating NaN as its own extreme:
    poisoned = list(PINE_HIGHEST_3)
    poisoned[10] = math.nan
    assert tolerance_problems(array(poisoned), array(PINE_HIGHEST_3))
    frozen_wrong = list(PINE_HIGHEST_3)
    frozen_wrong[11] = 200 / 3  # an earlier window member instead of the frozen previous row
    assert tolerance_problems(array(frozen_wrong), array(PINE_HIGHEST_3))


def test_comparison_catches_wrong_shift_direction_and_warmup_reset():
    """Mutation controls: the comparison notices the two most dangerous Donchian defects."""
    full = expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 1)
    assert not vector_problems(full['up_line'], full['up_line'])
    wrong_sign = expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, -1)
    assert vector_problems(wrong_sign['up_line'], full['up_line']), 'a flipped shift passed'
    doubled = expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 2)
    assert vector_problems(doubled['mid_line'], full['mid_line']), 'a doubled shift passed'

    # A slice recomputed from its own begin throws the warmup away: the contract answer for
    # rows 2..4 at offset=0 is [16,16,15], a restarted window can only give [NaN,NaN,15].
    sliced_expected = expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 0)['up_line'][2:]
    restarted = array(finite_base_oracle(HIGH_MANUAL[2:], LOW_MANUAL[2:], 3)[0])
    assert vector_problems(restarted, sliced_expected), 'a warmup reset on a slice passed'


def test_comparison_catches_up_down_swap_and_close_usage():
    up, down, mid = donchian_oracle(HIGH_MANUAL, LOW_MANUAL, 3, 0)
    assert vector_problems(array(down), array(up)), 'the oracle itself must distinguish the lines'
    swapped_mid = array([(b + a) / 2 for a, b in zip(down, up)])
    assert not vector_problems(swapped_mid, array(mid))  # mid is symmetric by definition
    # The extremes come from high/low, never from close: a close-derived line differs.
    close = np.array(manual_frame().close, dtype=np.float64)
    close_up, _, _ = finite_base_oracle(close, close, 3)
    assert vector_problems(array(close_up), array(up)), 'close-derived upper line equals the high one'


def test_cache_key_collision_hazard_is_real():
    # The pool cache keys raw keyword arguments, so True, 1.0 and 1 are one key until the
    # indicator normalizes them. This control shows the rejections below are reachable.
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warm = key('DonchianChannels', SYMBOL, timeframe, {'period': 3, 'offset': 1})
    cache = {warm: 'warmed period=3 offset=1 result'}
    for alias in (True, 1.0, np.int64(1)):
        candidate = key('DonchianChannels', SYMBOL, timeframe, {'period': 3, 'offset': alias})
        assert candidate == warm and cache.get(candidate) == 'warmed period=3 offset=1 result'
    assert key('DonchianChannels', SYMBOL, timeframe, {'period': 3, 'offset': 0}) not in cache
    with pytest.raises(TypeError):
        # Without validation an unhashable parameter fails on the internal cache key.
        cache[key('DonchianChannels', SYMBOL, timeframe, {'period': [3], 'offset': 1})] = 'never'


def test_offline_pipeline_delivers_the_pine_pattern_unchanged():
    """Numerical input boundary control (no module needed): the saved column must reach the
    indicator exactly, otherwise a passing 30-cell check would prove nothing.

    The default OHLCV preparation normalizes interior gaps (documented below), so the
    Pine-rule calls use restore_empty_bars=False and this test pins both facts.
    """
    pattern = np.array(PINE_BBW, dtype=np.float64)
    pool = offline_pool(pine_pattern_frame(), restore_empty_bars=False)
    ohlcv = offline_ohlcv(pool)
    assert np.array_equal(time_of(ohlcv), time_of(pine_pattern_frame()))
    for field in ('high', 'low'):
        column = column_of(ohlcv, field)
        assert np.array_equal(np.isnan(column), np.isnan(pattern)), field
        finite = ~np.isnan(pattern)
        assert np.array_equal(column[finite], pattern[finite]), field

    # With the default preparation the five gap rows are normalized, which is exactly why
    # the rule comparison has to use the gap-preserving pool above.
    restored = offline_pool(pine_pattern_frame())
    restored_high = column_of(offline_ohlcv(restored), 'high')
    assert not np.isnan(restored_high[10:14]).any(), \
        'the default preparation no longer normalizes interior gaps; revisit the rule test'
    assert math.isnan(restored_high[0]), 'the leading gap is expected to stay a gap'


# --------------------------------------------------------------- manual vectors: public API

def test_manual_vectors_offset_zero_matches_the_contract():
    frame = manual_frame()
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    result = pool.DonchianChannels(period=3, offset=0)

    up, down, mid = finite_base_oracle(HIGH_MANUAL, LOW_MANUAL, 3)
    expected = {'up_line': array(up), 'down_line': array(down), 'mid_line': array(mid)}
    assert_channel(result, expected, time_axis=time_of(frame), period=3, offset=0, label='manual offset=0')

    # Exact time positions of the acceptance vectors.
    axis = time_of(frame)
    assert np.isnan(result.up_line[:2]).all() and np.isnan(result.down_line[:2]).all() \
        and np.isnan(result.mid_line[:2]).all()
    for index, value in enumerate([16., 16., 15.], start=2):
        assert result.up_line[index] == value and result.time[index].astype('datetime64[ms]') == axis[index]
    pd.testing.assert_frame_equal(frame, untouched)


def test_manual_vectors_default_offset_is_the_previous_bar():
    frame = manual_frame()
    pool = offline_pool(frame)
    result = pool.DonchianChannels(period=3)  # offset defaults to 1
    expected = expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 1)
    assert_channel(result, expected, time_axis=time_of(frame), period=3, offset=1, label='manual default')

    # The contract spells the default answer out; check the literal rows too.
    assert same_values(result.up_line, [np.nan, np.nan, np.nan, 16., 16.])
    assert same_values(result.down_line, [np.nan, np.nan, np.nan, 8., 9.])
    assert same_values(result.mid_line, [np.nan, np.nan, np.nan, 12., 12.5])


def test_one_pool_every_offset_and_the_default_identity():
    frame = manual_frame()
    pool = offline_pool(frame)
    default = pool.DonchianChannels(period=3)
    axis = time_of(frame)

    results = {}
    for offset in (0, 1, -1, 2, -2, 4, -4, 5, -5, 6, -6):
        result = pool.DonchianChannels(period=3, offset=offset)
        expected = expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, offset)
        assert_channel(result, expected, time_axis=axis, period=3, offset=offset, label=f'offset={offset}')
        results[offset] = result

    # The default is identical to an explicit +1 in the same pool.
    assert same_values(default.up_line, results[1].up_line)
    assert same_values(default.down_line, results[1].down_line)
    assert same_values(default.mid_line, results[1].mid_line)

    # Different offsets are different answers: none of them may reuse one cache entry.
    for first, second in ((0, 1), (1, -1), (0, -1), (1, 2), (-1, -2)):
        assert vector_problems(results[first].up_line, results[second].up_line) \
            or vector_problems(results[first].down_line, results[second].down_line) \
            or vector_problems(results[first].mid_line, results[second].mid_line), \
            f'offset={first} and offset={second} returned one cached answer'

    # |offset| >= full history length: every numeric row is NaN everywhere.
    for offset in (5, -5, 6, -6, 2**63, -(2**63), 10**30):
        result = pool.DonchianChannels(period=3, offset=offset)
        for name in NAMES:
            values = getattr(result, name)
            assert values.shape == (5,), (offset, name, values.shape)
            assert values.dtype == np.dtype('float64')
            assert np.isnan(values).all(), (offset, name)

    # Repeating one call is stable and equal to the fresh oracle answer.
    again = pool.DonchianChannels(period=3, offset=-1)
    assert same_values(again.up_line, results[-1].up_line)


def test_numpy_integer_period_and_offset_are_accepted_in_one_pool():
    frame = distinct_frame(20)
    pool = offline_pool(frame)
    high = frame.high.to_numpy(dtype=np.float64)
    low = frame.low.to_numpy(dtype=np.float64)
    reference = pool.DonchianChannels(period=3, offset=1)
    axis = time_of(frame)
    for period in (np.int64(3), np.int16(3), np.uint64(3), 3):
        for offset in (np.int64(1), np.int8(1), np.uint64(1), 1):
            result = pool.DonchianChannels(period=period, offset=offset)
            expected = expected_channel(high, low, 3, 1)
            assert_channel(result, expected, time_axis=axis, period=3, offset=1,
                           label=f'numpy period={type(period).__name__} offset={type(offset).__name__}')
            assert not vector_problems(result.up_line, reference.up_line)
    zero = pool.DonchianChannels(period=np.int64(4), offset=np.uint64(0))
    assert_channel(zero, expected_channel(high, low, 4, 0), time_axis=axis, period=4, offset=0,
                   label='numpy period=4 offset=0')
    negative = pool.DonchianChannels(period=4, offset=np.int64(-2))
    assert_channel(negative, expected_channel(high, low, 4, -2), time_axis=axis, period=4, offset=-2,
                   label='numpy offset=-2')


def test_huge_python_and_numpy_integers_keep_metadata_and_do_not_overflow():
    frame = manual_frame()
    pool = offline_pool(frame)
    warm = pool.DonchianChannels(period=3, offset=1)
    warm_arrays = {name: getattr(warm, name).copy() for name in NAMES}

    huge_periods = (2**64, 2**64 + 7, np.uint64(2**64 - 1), np.int64(2**63 - 1))
    huge_offsets = (2**64, -(2**64), np.uint64(2**64 - 1), np.int64(2**63 - 1), np.int64(-(2**63)))
    for period in huge_periods:
        result = pool.DonchianChannels(period=period, offset=1)
        assert result.up_line.shape == (5,) and np.isnan(result.up_line).all()
        parameters = dict(result.parameters or {})
        assert parameters['period'] == int(period), (period, parameters)
        assert type(parameters['period']) is int, parameters
    for offset in huge_offsets:
        result = pool.DonchianChannels(period=3, offset=offset)
        for name in NAMES:
            values = getattr(result, name)
            assert values.shape == (5,) and np.isnan(values).all(), (offset, name)
        parameters = dict(result.parameters or {})
        assert parameters['offset'] == int(offset), (offset, parameters)
        assert type(parameters['offset']) is int, parameters

    # The warm answer survives untouched and a later ordinary request is still correct.
    after = pool.DonchianChannels(period=3, offset=1)
    for name in NAMES:
        assert not vector_problems(getattr(after, name), warm_arrays[name])
        assert not vector_problems(getattr(after, name), expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 1)[name])


def test_independent_oracle_over_a_longer_history():
    frame = distinct_frame(40)
    pool = offline_pool(frame)
    high = frame.high.to_numpy(dtype=np.float64)
    low = frame.low.to_numpy(dtype=np.float64)
    axis = time_of(frame)
    for period in (1, 2, 3, 5, 8, 40, 41):
        for offset in (0, 1, -1, 3):
            result = pool.DonchianChannels(period=period, offset=offset)
            assert_channel(result, expected_channel(high, low, period, offset), time_axis=axis,
                           period=period, offset=offset, label=f'n=40 period={period} offset={offset}')


def test_window_semantics_new_extreme_old_extreme_exit_ties_flat():
    highs = [10., 1., 2., 3., 4., 4., 4., 7.]
    lows = [5., 1., 2., 3., 0.5, 0.5, 0.5, 0.5]
    frame = pd.DataFrame({
        'time': pd.date_range(START, periods=len(highs), freq=pd.to_timedelta(MINUTE)),
        'open': [(h + l) / 2 for h, l in zip(highs, lows)],
        'high': highs,
        'low': lows,
        'close': [(h + l) / 2 for h, l in zip(highs, lows)],
        'volume': np.ones(len(highs)),
    })
    pool = offline_pool(frame)
    result = pool.DonchianChannels(period=3, offset=0)
    expected = expected_channel(highs, lows, 3, 0)
    assert_channel(result, expected, time_axis=time_of(frame), period=3, offset=0, label='window semantics')

    # The window includes the current bar: the just-printed high is already the line value.
    assert result.up_line[4] == 4.0 == highs[4]
    assert result.up_line[7] == 7.0 == highs[7]
    # The old extreme leaves as soon as its bar exits the window (the 10 is gone at row 3).
    assert result.up_line[3] == 3.0 and result.up_line[2] == 10.0
    # The mirrored rule on the lower line: 0.5 enters at row 4 and the 1 leaves row 4's window.
    assert result.down_line[4] == 0.5 and result.down_line[3] == 1.0
    # Ties: two equal highs inside one window give that same value.
    assert result.up_line[5] == 4.0 and result.up_line[6] == 4.0
    # Flat bars: a constant window gives up == down == mid == that price.
    flat = pd.DataFrame({
        'time': pd.date_range(START, periods=5, freq=pd.to_timedelta(MINUTE)),
        'open': [3.0] * 5, 'high': [3.0] * 5, 'low': [3.0] * 5, 'close': [3.0] * 5,
        'volume': [2.0] * 5,
    })
    flat_result = offline_pool(flat).DonchianChannels(period=2, offset=0)
    assert same_values(flat_result.up_line[1:], array([3., 3., 3., 3.]))
    assert same_values(flat_result.down_line[1:], array([3., 3., 3., 3.]))
    assert same_values(flat_result.mid_line[1:], array([3., 3., 3., 3.]))


def test_period_one_is_the_current_bar_and_longer_periods_than_history_are_all_nan():
    frame = distinct_frame(9)
    pool = offline_pool(frame)
    high = frame.high.to_numpy(dtype=np.float64)
    low = frame.low.to_numpy(dtype=np.float64)

    base = pool.DonchianChannels(period=1, offset=0)
    assert np.array_equal(base.up_line, high), 'period=1 upper line must equal high'
    assert np.array_equal(base.down_line, low), 'period=1 lower line must equal low'
    assert np.array_equal(base.mid_line, (high + low) / 2)

    shifted = pool.DonchianChannels(period=1)  # default +1
    assert math.isnan(shifted.up_line[0])
    assert np.array_equal(shifted.up_line[1:], high[:-1])
    assert np.array_equal(shifted.down_line[1:], low[:-1])

    # A period equal to the history length leaves exactly one finite row (the window is the
    # whole axis); only a period longer than the history leaves every row NaN.
    exactly = pool.DonchianChannels(period=9, offset=0)
    assert np.isnan(exactly.up_line[:8]).all() and exactly.up_line[8] == high.max()
    assert np.isnan(exactly.down_line[:8]).all() and exactly.down_line[8] == low.min()
    assert np.isnan(exactly.mid_line[:8]).all()
    for period in (10, 11):
        result = pool.DonchianChannels(period=period, offset=0)
        for name in NAMES:
            values = getattr(result, name)
            assert values.shape == (9,) and np.isnan(values).all(), (period, name)


def test_close_and_open_are_not_used():
    """Only high/low feed the extremes: replacing open/close (inside the range) changes nothing."""
    frame = manual_frame()
    changed = manual_frame(closes=[11.5, 14.5, 13.5, 12.25, 14.0])
    changed['open'] = list(changed['close'])
    for offset in (0, 1, -1):
        before = offline_pool(frame).DonchianChannels(period=3, offset=offset)
        after = offline_pool(changed).DonchianChannels(period=3, offset=offset)
        for name in NAMES:
            assert not vector_problems(getattr(after, name), getattr(before, name)), \
                f'{name} changed when only open/close changed (offset={offset})'
    # The bars really differ in close: the control keeps this test honest, and the channel
    # is period-sensitive, so an equal pair below cannot come from a frozen implementation.
    assert not np.array_equal(frame.close.to_numpy(), changed.close.to_numpy())
    assert vector_problems(offline_pool(frame).DonchianChannels(period=3, offset=0).up_line,
                           offline_pool(frame).DonchianChannels(period=4, offset=0).up_line), \
        'period 3 and period 4 gave the same upper line'


def test_mid_line_is_the_half_sum_and_defined_only_with_both_lines():
    for frame, period, offset in ((manual_frame(), 3, 0), (manual_frame(), 3, 1),
                                  (distinct_frame(30), 5, 2), (pine_pattern_frame(), 3, 0)):
        pool = offline_pool(frame, restore_empty_bars=False)
        result = pool.DonchianChannels(period=period, offset=offset)
        up = result.up_line
        down = result.down_line
        mid = result.mid_line
        both = ~np.isnan(up) & ~np.isnan(down)
        expected_mid = np.full(up.shape, np.nan)
        expected_mid[both] = (up[both] + down[both]) / 2
        assert not vector_problems(mid, expected_mid), f'mid mismatch period={period} offset={offset}'


def test_subrange_slices_keep_the_full_history():
    frame = distinct_frame(24)
    pool = offline_pool(frame)
    high = frame.high.to_numpy(dtype=np.float64)
    low = frame.low.to_numpy(dtype=np.float64)
    axis = time_of(frame)
    full = pool.DonchianChannels(period=4, offset=0)

    for start in (6, 12, 23):
        begin = axis[start]
        sliced = pool.DonchianChannels(begin, period=4, offset=0)
        expected = expected_channel(high, low, 4, 0)
        problems = vector_problems(sliced.up_line, expected['up_line'][start:]) \
            + vector_problems(sliced.down_line, expected['down_line'][start:]) \
            + vector_problems(sliced.mid_line, expected['mid_line'][start:])
        if not np.array_equal(time_of(sliced), axis[start:]):
            problems.append('the slice axis is not the requested range')
        if len(sliced) != len(frame) - start:
            problems.append(f'slice length={len(sliced)} expected {len(frame) - start}')
        assert not problems, f'slice at {start}: ' + '; '.join(problems)
        assert math.isfinite(sliced.up_line[0]), 'the warmup was reset at the slice boundary'
        assert not vector_problems(sliced.up_line, full.up_line[start:])

    # The shift happens on the full axis before the slice, so a negative offset loses its
    # last row at the end of the full axis, not at the end of the slice.
    for offset in (1, -1):
        start = 10
        sliced = pool.DonchianChannels(axis[start], period=4, offset=offset)
        expected = expected_channel(high, low, 4, offset)
        assert not vector_problems(sliced.up_line, expected['up_line'][start:]), f'slice offset={offset}'
        assert not vector_problems(sliced.down_line, expected['down_line'][start:])
        assert not vector_problems(sliced.mid_line, expected['mid_line'][start:])
    tail = pool.DonchianChannels(axis[-1], axis[-1], period=4, offset=-1)
    assert np.isnan(tail.up_line).all(), 'the last full-axis row shifted with -1 must be NaN'

    # A subrange plus time_end also trims on the right.
    inner = pool.DonchianChannels(axis[5], axis[15], period=4, offset=1)
    expected = expected_channel(high, low, 4, 1)
    assert len(inner) == 11
    assert not vector_problems(inner.up_line, expected['up_line'][5:16])


# --------------------------------------------------------------------- the saved Pine cells

def _pine_pool():
    pool = offline_pool(pine_pattern_frame(), restore_empty_bars=False)
    pattern = np.array(PINE_BBW, dtype=np.float64)
    ohlcv = offline_ohlcv(pool)
    # The numerical function must receive exactly the saved column; verified, not assumed.
    for field in ('high', 'low'):
        column = column_of(ohlcv, field)
        assert np.array_equal(np.isnan(column), np.isnan(pattern)), field
        finite = ~np.isnan(pattern)
        assert np.array_equal(column[finite], pattern[finite]), field
    return pool


def test_pine_cells_highest_expansion_period_3():
    """All 15 saved highest_expansion cells, offset=0, exact NaN mask, atol 1e-9."""
    result = _pine_pool().DonchianChannels(period=3, offset=0)
    problems = tolerance_problems(result.up_line, array(PINE_HIGHEST_3))
    assert not problems, 'highest_expansion(p=3): ' + '; '.join(problems)
    # The asymmetric warmup of the observation: exactly two NaN rows for period 3.
    assert np.isnan(result.up_line[:2]).all() and math.isfinite(result.up_line[2])


def test_pine_cells_lowest_contraction_period_2():
    """All 15 saved lowest_contraction cells from a separate call, offset=0."""
    result = _pine_pool().DonchianChannels(period=2, offset=0)
    problems = tolerance_problems(result.down_line, array(PINE_LOWEST_2))
    assert not problems, 'lowest_contraction(p=2): ' + '; '.join(problems)
    # Exactly one NaN row for period 2 in the same observation.
    assert math.isnan(result.down_line[0]) and math.isfinite(result.down_line[1])


def test_pine_cells_are_independent_per_line():
    """A missing input row must not move the line built from the other column.

    Two one-sided gap frames: gapping high leaves low untouched and vice versa, so any
    shared state between the two lines becomes visible. The controls in the same test prove
    each gap really changes its own line, keeping the equalities above from passing by luck.
    """
    frame = distinct_frame(15)
    high = frame.high.to_numpy(dtype=np.float64)
    low = frame.low.to_numpy(dtype=np.float64)
    # Gap the rows that carry the window extremes, so the controls below are guaranteed to
    # notice: a NaN over a value that no window uses would prove nothing.
    high_gap = int(np.argmax(high))
    low_gap = int(np.argmin(low))
    assert int((high == high[high_gap]).sum()) == 1, 'the fixture needs a unique high extreme'
    assert int((low == low[low_gap]).sum()) == 1, 'the fixture needs a unique low extreme'

    gapped_high = frame.copy(deep=True)
    gapped_high.loc[high_gap, 'high'] = math.nan
    gapped_low = frame.copy(deep=True)
    gapped_low.loc[low_gap, 'low'] = math.nan
    gapped_low.loc[(low_gap + 1) % len(frame), 'low'] = math.nan

    clean = offline_pool(frame, restore_empty_bars=False)
    from_high = offline_pool(gapped_high, restore_empty_bars=False)
    from_low = offline_pool(gapped_low, restore_empty_bars=False)

    # The gap columns really carry NaN into the indicator input.
    assert math.isnan(column_of(offline_ohlcv(from_high), 'high')[high_gap])
    assert math.isnan(column_of(offline_ohlcv(from_low), 'low')[low_gap])
    assert math.isfinite(column_of(offline_ohlcv(from_high), 'low')[high_gap])
    assert math.isfinite(column_of(offline_ohlcv(from_low), 'high')[low_gap])

    for period in (1, 2, 3, 5):
        clean_result = clean.DonchianChannels(period=period, offset=0)
        high_result = from_high.DonchianChannels(period=period, offset=0)
        low_result = from_low.DonchianChannels(period=period, offset=0)

        # A gapped high cannot move the low-driven line, in value or in the NaN mask.
        assert same_values(high_result.down_line, clean_result.down_line), \
            f'period={period}: a NaN high row moved down_line'
        # A gapped low cannot move the high-driven line.
        assert same_values(low_result.up_line, clean_result.up_line), \
            f'period={period}: a NaN low row moved up_line'

        # Controls: the gapped row is an extreme of the column, so its own line has to react.
        assert vector_problems(high_result.up_line, clean_result.up_line), \
            f'period={period}: the NaN high row changed nothing at all'
        assert vector_problems(low_result.down_line, clean_result.down_line), \
            f'period={period}: the NaN low row changed nothing at all'


def test_pine_pattern_mid_is_defined_only_where_both_lines_exist():
    result = _pine_pool().DonchianChannels(period=3, offset=0)
    up, down, mid = result.up_line, result.down_line, result.mid_line
    both = ~np.isnan(up) & ~np.isnan(down)
    expected_mid = np.full(up.shape, np.nan)
    expected_mid[both] = (up[both] + down[both]) / 2
    assert not tolerance_problems(mid, expected_mid)
    assert np.array_equal(np.isnan(mid), ~both)


def test_low_gap_discriminator_extreme_comes_from_the_bar_window():
    """low=[5,7,8,NaN,6] at period 3 ends with 6, not with the older 5.

    The saved 15-row observation never drops a NaN *inside* a window whose older members
    carry the extreme, so this shape is checked on its own through the public API. A kernel
    that remembers the last period finite lows (a deque of finite values) still sees
    [5,7,8] at row 4 and answers 5; the Pine rule takes the extreme of the finite members
    of the bar window [8,NaN,6] and answers 6. Row 3 is the carry row: a NaN current bar
    freezes the line at the previous published value, the same behaviour the observation
    shows across its four consecutive NaN rows.
    """
    highs = [15., 17., 18., 16., 14.]
    lows = [5., 7., 8., math.nan, 6.]
    pool = offline_pool(gapped_frame(highs, lows), restore_empty_bars=False)
    assert_columns_delivered(pool, highs, lows)
    result = pool.DonchianChannels(period=3, offset=0)

    expected_down = array([math.nan, math.nan, 5., 5., 6.])
    problems = vector_problems(result.down_line, expected_down)
    assert not problems, 'down_line [5,7,8,NaN,6] p=3: ' + '; '.join(problems)
    assert result.down_line[4] == 6.0, 'the extreme must come from the bar window'

    # The gap sits in low only: the high-driven line is the plain finite-window answer.
    assert not vector_problems(result.up_line, array([math.nan, math.nan, 18., 18., 18.]))
    assert not vector_problems(result.mid_line,
                               array([math.nan, math.nan, 11.5, 11.5, 12.0]))

    # Controls: the two wrong kernels are distinguishable from the contract row, so the
    # equality above cannot pass through an insensitive comparison.
    last_finite_kernel = array([math.nan, math.nan, 5., 5., 5.])   # keeps 5,7,8 as "recent"
    propagate_kernel = array([math.nan, math.nan, 5., math.nan, math.nan])
    assert vector_problems(last_finite_kernel, expected_down), 'the deque shape is not a discriminator'
    assert vector_problems(propagate_kernel, expected_down), 'the propagation shape is not a discriminator'


def test_opening_gap_discriminator_first_value_needs_a_finite_current_bar():
    """high=[NaN,400,NaN,NaN,400] at period 3 gives [NaN,NaN,NaN,NaN,400].

    Row 2 is past the warmup but its current bar is NaN and nothing was published yet, so
    the line stays NaN even though the window already holds the finite 400 of row 1; row 3
    keeps that frozen NaN; only row 4 publishes the extreme of [NaN,NaN,400]. A kernel that
    ignores the current bar (extreme over any finite window member) would answer 400 twice
    too early, at rows 2 and 3; a pure-propagation kernel never reaches 400 at all.
    """
    highs = [math.nan, 400., math.nan, math.nan, 400.]
    lows = [399., 398., 397., 396., 395.]
    pool = offline_pool(gapped_frame(highs, lows), restore_empty_bars=False)
    assert_columns_delivered(pool, highs, lows)
    result = pool.DonchianChannels(period=3, offset=0)

    expected_up = array([math.nan, math.nan, math.nan, math.nan, 400.])
    problems = vector_problems(result.up_line, expected_up)
    assert not problems, 'up_line [NaN,400,NaN,NaN,400] p=3: ' + '; '.join(problems)

    # low is finite everywhere: the mirrored line is the plain finite-window answer.
    assert not vector_problems(result.down_line, array([math.nan, math.nan, 397., 396., 395.]))
    # mid exists exactly where both lines are defined: the single last row only.
    assert not vector_problems(result.mid_line,
                               array([math.nan, math.nan, math.nan, math.nan, 397.5]))

    # Controls: both wrong kernels differ from the contract row cell by cell.
    ignore_current_kernel = array([math.nan, math.nan, 400., 400., 400.])
    propagate_kernel = array([math.nan, math.nan, math.nan, math.nan, math.nan])
    assert vector_problems(ignore_current_kernel, expected_up), 'the finite-window-anywhere shape is not a discriminator'
    assert vector_problems(propagate_kernel, expected_up), 'the propagation shape is not a discriminator'


# ------------------------------------------------------------------------- invalid parameters

INVALID_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(3.0, id='float-equal-three'),
    pytest.param(np.float64(3.0), id='numpy-float'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param('3', id='digit-string'),
    pytest.param(b'3', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='zero'),
    pytest.param(-3, id='negative'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.int64(-1), id='numpy-negative'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param([3], id='unhashable-list'),
    pytest.param({'period': 3}, id='unhashable-dict'),
    pytest.param({3}, id='unhashable-set'),
    pytest.param(np.array([3]), id='unhashable-array'),
]
INVALID_OFFSETS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(False), id='numpy-bool'),
    pytest.param(0.0, id='float-equal-zero'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(np.float64(1.0), id='numpy-float'),
    pytest.param(-1.5, id='non-integer-float'),
    pytest.param('1', id='digit-string'),
    pytest.param(b'1', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param([1], id='unhashable-list'),
    pytest.param({1}, id='unhashable-set'),
    pytest.param(np.array([1]), id='unhashable-array'),
    pytest.param(np.array(1), id='zero-dimensional-array'),
]


def _warmed_pool():
    """One pool warmed with two distinct entries: (3, +1) and (1, +1).

    A bool or float alias of 1 must be rejected even though the (1, +1) cache entry exists,
    otherwise a warm True/1.0 request would silently return that entry.
    """
    pool = offline_pool(manual_frame())
    default = pool.DonchianChannels(period=3)  # the kwargs of this call are only {'period': 3}
    warm = pool.DonchianChannels(period=3, offset=1)
    one = pool.DonchianChannels(period=1, offset=1)
    arrays = {'default': {name: getattr(default, name).copy() for name in NAMES},
              'warm': {name: getattr(warm, name).copy() for name in NAMES},
              'one': {name: getattr(one, name).copy() for name in NAMES}}
    return pool, arrays


@pytest.mark.parametrize('period', INVALID_PERIODS)
def test_invalid_period_is_rejected_in_a_warm_pool(period):
    pool, arrays = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.DonchianChannels(period=period, offset=1)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    # A rejected call must not reuse, and must not damage, either warm entry: the (1, +1)
    # entry is the one a True/1.0 alias would hit, the (3, +1) entry the pool was warmed with.
    for label, expected in (('warm', expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 1)),
                            ('one', expected_channel(HIGH_MANUAL, LOW_MANUAL, 1, 1))):
        after = pool.DonchianChannels(period={'warm': 3, 'one': 1}[label], offset=1)
        for name in NAMES:
            assert not vector_problems(getattr(after, name), arrays[label][name])
            assert not vector_problems(getattr(after, name), expected[name])


@pytest.mark.parametrize('offset', INVALID_OFFSETS)
def test_invalid_offset_is_rejected_in_a_warm_pool(offset):
    pool, arrays = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.DonchianChannels(period=3, offset=offset)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    for label in ('warm', 'default'):
        after = pool.DonchianChannels(period=3)
        for name in NAMES:
            assert not vector_problems(getattr(after, name), arrays[label][name])
    after = pool.DonchianChannels(period=3, offset=1)
    for name in NAMES:
        assert not vector_problems(getattr(after, name), expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 1)[name])


@pytest.mark.parametrize('parameter', ('period', 'offset'))
def test_invalid_alias_never_returns_a_cached_answer(parameter):
    pool, arrays = _warmed_pool()
    for alias in (True, 1.0, np.bool_(True), '1'):
        with pytest.raises(LTIExceptionBadParameterValue):
            if parameter == 'period':
                pool.DonchianChannels(period=alias, offset=1)
            else:
                pool.DonchianChannels(period=3, offset=alias)
    # A valid but different answer must not be served from the warm entries either.
    zero = pool.DonchianChannels(period=3, offset=0)
    assert vector_problems(zero.up_line, arrays['warm']['up_line']), 'offset=0 returned the offset=1 cache'
    assert not vector_problems(zero.up_line, expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 0)['up_line'])
    one = pool.DonchianChannels(period=1, offset=1)
    assert vector_problems(one.up_line, arrays['warm']['up_line']), 'period=1 returned the period=3 cache'
    assert not vector_problems(one.up_line, expected_channel(HIGH_MANUAL, LOW_MANUAL, 1, 1)['up_line'])


class _UnhashableInt(int):
    __hash__ = None


class _UnhashableStr(str):
    __hash__ = None


@pytest.mark.parametrize('parameter', ('period', 'offset'))
def test_unhashable_integer_is_rejected_before_the_cache(monkeypatch, parameter):
    pool, arrays = _warmed_pool()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail(f'unhashable {parameter} reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            if parameter == 'period':
                pool.DonchianChannels(period=_UnhashableInt(3), offset=1)
            else:
                pool.DonchianChannels(period=3, offset=_UnhashableInt(1))
    after = pool.DonchianChannels(period=3, offset=1)
    for name in NAMES:
        assert not vector_problems(getattr(after, name), arrays['warm'][name])


def test_unhashable_non_integer_is_rejected_before_the_cache(monkeypatch):
    pool, _ = _warmed_pool()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('an unsupported unhashable parameter reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.DonchianChannels(period=_UnhashableStr('3'), offset=1)


# ------------------------------------------------------------------ declaration and plotting

def _resolve_panels(metadata):
    """Resolve drawing panels the way plotting._plot_layout does."""
    series = metadata['series']
    resolved = []
    for layer in metadata['layers']:
        kind = layer['kind']
        if kind == 'line':
            scale = series[layer['field']]['scale'] if layer['field'] in series else None
            resolved.append((layer, layer.get('panel') or scale or layer.get('group') or 'price'))
        elif kind == 'cloud':
            scales = {series[field]['scale'] for field in (layer['a'], layer['b']) if field in series}
            resolved.append((layer, layer.get('panel') or next(iter(scales), None) or layer.get('group') or 'price'))
    return resolved


def test_result_has_exactly_three_price_outputs():
    pool = offline_pool(manual_frame())
    result = pool.DonchianChannels(period=3, offset=0)
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == set(NAMES), numeric
    for name in NAMES:
        assert getattr(result, name).dtype == np.dtype('float64')

    module = importlib.import_module(MODULE)
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    declared = {item['name'] for item in module.OUTPUT_SERIES}
    assert declared == set(NAMES), module.OUTPUT_SERIES

    metadata = result.drawing_metadata()
    assert set(NAMES) <= set(metadata['series']), metadata['series']
    for name in NAMES:
        described = metadata['series'][name]
        assert described['unit'] == 'price' and described['scale'] == 'price', (name, described)

    for view_name, view in (('slice', result[:3]), ('copy', result.copy())):
        numeric_view = {key for key, data in view.data.items()
                        if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
        assert numeric_view == set(NAMES), (view_name, numeric_view)
        assert view.data['output_series'] == module.OUTPUT_SERIES, view_name


def test_drawing_declares_three_price_lines_and_a_cloud():
    pool = offline_pool(manual_frame())
    metadata = pool.DonchianChannels(period=3, offset=0).drawing_metadata()
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    clouds = [layer for layer in metadata['layers'] if layer['kind'] == 'cloud']
    assert sorted(layer['field'] for layer in lines) == sorted(NAMES), metadata['layers']
    assert len(clouds) == 1, metadata['layers']
    cloud = clouds[0]
    assert {cloud['a'], cloud['b']} == {'up_line', 'down_line'}, cloud
    for layer, panel in _resolve_panels(metadata):
        assert panel == 'price', f'{layer["kind"]} left the price panel: {panel!r}'


def test_plot_on_agg_draws_the_shifted_lines_and_cloud(tmp_path):
    frame = manual_frame()
    pool = offline_pool(frame)
    result = pool.DonchianChannels(period=3)  # default +1: the last base value 15.0 shifts out
    base = pool.DonchianChannels(period=3, offset=0)
    assert base.up_line[-1] == 15.0, 'the contract vector lost its last upper value'
    assert not any(value == 15.0 for value in result.up_line[np.isfinite(result.up_line)])

    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) == 2, 'price lines and cloud must not add a panel'
        ax_price, ax_volume = fig.axes
        assert ax_price.patches and ax_volume.patches, 'candles and volume must stay'

        drawn = []
        for line in ax_price.lines:
            ydata = np.asarray(line.get_ydata(), dtype=np.float64)
            for name in NAMES:
                if same_values(ydata, getattr(result, name)):
                    drawn.append(name)
                    assert np.array_equal(np.asarray(line.get_xdata(), dtype='datetime64[ms]'),
                                          time_of(result)), f'{name} on the wrong time axis'
        assert sorted(drawn) == sorted(NAMES), f'the three channel lines are not all on the price axis: {drawn}'
        for line in ax_volume.lines:
            ydata = np.asarray(line.get_ydata(), dtype=np.float64)
            for name in NAMES:
                assert not same_values(ydata, getattr(result, name)), f'{name} leaked to the volume panel'

        cloud_y = _cloud_vertices(ax_price)
        assert cloud_y.size, 'no cloud polygons were drawn on the price axis'
        allowed = set(result.up_line[np.isfinite(result.up_line)]) | set(result.down_line[np.isfinite(result.down_line)])
        unexpected = {value for value in cloud_y if value not in allowed}
        assert not unexpected, f'cloud vertices outside the shifted boundaries: {unexpected}'
        assert 15.0 not in cloud_y, 'the cloud was filled from the unshifted channel'
        fig.savefig(tmp_path / 'donchian.png')
        assert (tmp_path / 'donchian.png').read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    finally:
        plt.close(fig)
    assert not plt.get_fignums()

    # Regression control for the vertex extraction itself: plotting offset=0 must put the
    # base-only value 15.0 into the cloud, so its absence above is a real signal.
    fig_base = base.plot()
    try:
        base_y = _cloud_vertices(fig_base.axes[0])
        assert 15.0 in base_y, 'the cloud vertex probe cannot see the drawn boundaries'
    finally:
        plt.close(fig_base)
    assert not plt.get_fignums()


def _cloud_vertices(axis):
    from matplotlib.collections import PolyCollection
    vertices = []
    for collection in axis.collections:
        if not isinstance(collection, PolyCollection):
            continue
        for path in collection.get_paths():
            if len(path.vertices):
                vertices.append(path.vertices[:, 1])
    if not vertices:
        return np.array([], dtype=np.float64)
    values = np.concatenate(vertices).astype(np.float64)
    return values[np.isfinite(values)]


# --------------------------------------------------------------- real online local profile

BARS_PER_DAY = 1440


def minute_rows(count=BARS_PER_DAY):
    rows = []
    for position in range(count):
        fields = distinct_fields(float(position))
        rows.append((np.datetime64(START, 'ms') + position * MINUTE,
                     *(float(fields[value]) for value in ('open', 'high', 'low', 'close', 'volume'))))
    return rows


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Real online path: a local adapter plus LTI's own SQLite producer and cache."""
    rows = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'donchian-online.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), START, START,
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source, rows, database
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def row_axis(rows, begin=0, stop=None):
    return np.array([row[0] for row in rows[begin:stop]], dtype='datetime64[ms]')


def row_column(rows, index):
    return np.array([row[index] for row in rows], dtype=np.float64)


def online_table(pool, value):
    return column_of(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')), value)


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the data path before any Donchian number is judged (base GREEN).
    pool, source, rows, _ = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows))
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    for position, value in enumerate(('open', 'high', 'low', 'close', 'volume'), start=1):
        assert same_values(online_table(pool, value), row_column(rows, position)), value


def test_online_channel_matches_the_scalar_oracle(online_pool):
    pool, _, rows, _ = online_pool
    stored_high = online_table(pool, 'high')
    stored_low = online_table(pool, 'low')
    axis = row_axis(rows)
    for period, offset in ((3, 0), (3, 1), (5, 0), (5, -1), (1, 1)):
        result = pool.DonchianChannels(SYMBOL, '1m', START, START, period=period, offset=offset)
        expected = expected_channel(stored_high, stored_low, period, offset)
        assert_channel(result, expected, time_axis=axis, period=period, offset=offset,
                       label=f'online period={period} offset={offset}')
        # The same numbers must follow from the adapter rows, not only from LTI's table.
        oracle = expected_channel(row_column(rows, 2), row_column(rows, 3), period, offset)
        for name in NAMES:
            assert not vector_problems(getattr(result, name), oracle[name])


def test_online_default_slice_and_offsets_in_one_pool(online_pool):
    pool, _, rows, _ = online_pool
    stored_high = online_table(pool, 'high')
    stored_low = online_table(pool, 'low')
    default = pool.DonchianChannels(SYMBOL, '1m', START, START, period=5)
    explicit = pool.DonchianChannels(SYMBOL, '1m', START, START, period=5, offset=1)
    for name in NAMES:
        assert not vector_problems(getattr(default, name), getattr(explicit, name))
        assert not vector_problems(getattr(default, name),
                                   expected_channel(stored_high, stored_low, 5, 1)[name])

    oracle_full = expected_channel(stored_high, stored_low, 4, 1)
    sliced = pool.DonchianChannels(SYMBOL, '1m', row_axis(rows)[720], row_axis(rows)[1439],
                                   period=4, offset=1)
    problems = []
    for name in NAMES:
        problems += vector_problems(getattr(sliced, name), oracle_full[name][720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert math.isfinite(sliced.up_line[0]), 'warmup was reset at the online slice boundary'


def test_online_invalid_calls_do_not_reread_the_source(online_pool):
    pool, source, _, _ = online_pool
    warm = pool.DonchianChannels(SYMBOL, '1m', START, START, period=3, offset=1)
    requests_after_warm = len(source.requests)
    for alias in (True, 1.0, np.bool_(True), 0, -2, '1', None, [3]):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.DonchianChannels(SYMBOL, '1m', START, START, period=alias, offset=1)
    for alias in (True, 0.0, '0', None, [0], {0}):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.DonchianChannels(SYMBOL, '1m', START, START, period=3, offset=alias)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'
    after = pool.DonchianChannels(SYMBOL, '1m', START, START, period=3, offset=1)
    for name in NAMES:
        assert not vector_problems(getattr(after, name), getattr(warm, name))


def test_online_reader_after_the_producer_closed_the_cache(online_pool):
    """The producer closes its SQLite handle; a separate pool reads the same file back.

    The restarted pool is built through the adapter id string, so it could ask the source
    for bars again; the request counter proves it read only what the producer stored.
    """
    pool, source, _, database = online_pool
    result = pool.DonchianChannels(SYMBOL, '1m', START, START, period=5, offset=0)
    produced = {name: getattr(result, name).copy() for name in NAMES}
    requests_before = len(source.requests)
    pool.source_data.sql_bars_cache.sl3base.close()

    restarted = lti.Indicators(SOURCE_ID, START, START, quotation_database=str(database), print_log=False)
    try:
        reread = restarted.DonchianChannels(SYMBOL, '1m', START, START, period=5, offset=0)
        for name in NAMES:
            assert not vector_problems(getattr(reread, name), produced[name]), name
    finally:
        restarted.source_data.sql_bars_cache.sl3base.close()
    assert len(source.requests) == requests_before, 'the reader asked the adapter for bars again'


def test_missing_bar_does_not_extend_extreme_expiry_beyond_bar_window():
    highs = [20., 16., 14., math.nan, 15.]
    lows = [1., 5., 7., math.nan, 6.]
    pool = offline_pool(gapped_frame(highs, lows), restore_empty_bars=False)
    assert_columns_delivered(pool, highs, lows)
    result = pool.DonchianChannels(period=3, offset=0)
    np.testing.assert_array_equal(result.up_line, array([math.nan, math.nan, 20., 20., 15.]))
    np.testing.assert_array_equal(result.down_line, array([math.nan, math.nan, 1., 1., 6.]))
    np.testing.assert_array_equal(result.mid_line, array([math.nan, math.nan, 10.5, 10.5, 10.5]))


@pytest.mark.parametrize('warm', (False, True), ids=('cold', 'warm'))
@pytest.mark.parametrize('parameter', ('period', 'offset'))
@pytest.mark.parametrize('unit', ('ns', 'D'))
def test_numpy_durations_are_rejected_before_cache(monkeypatch, warm, parameter, unit):
    pool = offline_pool(manual_frame())
    if warm:
        pool.DonchianChannels(period=3, offset=1)
    lookups = []
    original = pool.get_indicator_out_cached

    def observed(*args, **kwargs):
        lookups.append(args[0])
        return original(*args, **kwargs)

    arguments = {'period': 3, 'offset': 1}
    arguments[parameter] = np.timedelta64(arguments[parameter], unit)
    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', observed)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.DonchianChannels(**arguments)
    assert lookups == [], 'duration reached the indicator result cache'
    for period, offset in ((3, 1), (np.int64(3), np.int64(1)),
                           (np.uint64(3), np.uint64(1))):
        after = pool.DonchianChannels(period=period, offset=offset)
        for name in NAMES:
            assert not vector_problems(getattr(after, name),
                                       expected_channel(HIGH_MANUAL, LOW_MANUAL, 3, 1)[name])
