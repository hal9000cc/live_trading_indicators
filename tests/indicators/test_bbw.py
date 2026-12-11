"""Independent TASK-038 Bollinger BandWidth (BBW) checks written from the approved contract only.

Contract: /home/t3agent/task-contracts/live-trading-indicators/TASK-038.json (APPROVED,
SHA-256 d2dacbe91b9bdd7939f85102a56579ee2d993c997f3733b5b820d648948a511c),
base d37042eefb4f2daa25e46f9e8f350db733a83ab1. Specification revision:
docs/tasks/bollinger-bandwidth.md at 5f5a9c0b5b35d1d70431948f919108e30b1ffa8f.

Two heterogeneous backings for every number:

* the real TradingView oracle: all 45 cells (15 bars x 3 series) of docs/tasks/bbw-reference.csv
  (revision 5f5a9c0), normalized to percent from the raw table the user captured by running
  docs/tasks/bbw-reference.pine (raw evidence:
  /home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-038-pine-output-20261121/tradingview.tsv;
  the CSV already divides the shown values by 100, so the percent constants are used as-is);
* independent pure-Python scalar oracles: population variance with math.fsum for the bands and a
  bar-based rolling-extreme loop for ta.highest/ta.lowest semantics.

Neither BBW nor BollingerBands internals nor a vectorized copy of the formula is used as the
expected value. For the "other ma_type" case the contract itself names the public LTI bands of
BollingerBands as the reference. The tests never call TradingView or any other external service.

The rolling-extreme rule is the one the real TradingView table exhibits (and which the simple
calendar nanmax/nanmin does not reproduce): before ``length`` bars have elapsed the line is NaN;
while the *current* ``bbw`` bar is NaN the line freezes at its previous value (CSV bars 10-13 keep
400 / 200/3 although the window is empty of finite values); once the current bar is finite the
line is the plain max/min over the bar window, ignoring NaN entries (CSV bar 2 high over
[na, 200/3, 0], CSV bar 14 over [na, na, 400]).

On the approved base the BBW module does not exist: every BBW-dependent check is RED with
``LTIExceptionIndicatorNotFound``/``ModuleNotFoundError``, while the oracle self-checks, the
comparison negative controls and the hazard controls stay GREEN; that split is recorded in the
task evidence.
"""
import importlib
import itertools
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
from support.source import LocalSource

SYMBOL = 'bbw/test'
VALUES = ('open', 'high', 'low', 'close', 'volume')
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'

NAMES = ('bbw', 'highest_expansion', 'lowest_contraction')

# Verbatim acceptance vector of the contract: close [10,14,14,10], period 2, deviation 2
# gives width [NaN, 200/3, 0, 200/3]; the 10/14 pair has mid 12 and bands 8 and 16.
MANUAL_CLOSE = (10., 14., 14., 10.)
MANUAL_WIDTH = (None, 200.0 / 3.0, 0.0, 200.0 / 3.0)

# The real TradingView reference (docs/tasks/bbw-reference.csv @ 5f5a9c0, already in percent).
# The Pine source is fed through ``value='volume'`` with positive OHLC so that the zero source
# bars reach the calculation untouched.
TV_P = 66.6666666667
TV_SOURCE = (10., 14., 14., 10., 10., 10., 10., 14., 10., 0., 0., 0., 0., 0., 14.)
TV_ROWS = (
    # bar:  (bbw,             highest_expansion(3), lowest_contraction(2))
    (None,  None, None),        # 0  period-2 warm-up
    (TV_P,  None, TV_P),        # 1  width and min exist, the window of 3 is still incomplete
    (0.,    TV_P, 0.),          # 2  the first full max window still sees the leading NaN
    (TV_P,  TV_P, 0.),          # 3
    (0.,    TV_P, 0.),          # 4
    (0.,    TV_P, 0.),          # 5
    (0.,    0.,   0.),          # 6  the old maximum has left the window
    (TV_P,  TV_P, 0.),          # 7
    (TV_P,  TV_P, TV_P),        # 8
    (400.,  400., TV_P),        # 9  zero source, non-zero mid 5 -> band width 400 %
    (None,  400., TV_P),        # 10 zero mid: width NaN, both extremes frozen
    (None,  400., TV_P),        # 11
    (None,  400., TV_P),        # 12 even an all-NaN max window keeps 400
    (None,  400., TV_P),        # 13
    (400.,  400., 400.),        # 14 finite again: all three equal 400
)

# A hand-computed miniature with NaN gaps: volume [8,12,0,0,0,20], period 2, deviation 2.
# widths: [NaN, 80, 400, NaN, NaN, 400] (mid 10, 6, 0, 0, 10).
GAP_SOURCE = (8., 12., 0., 0., 0., 20.)
GAP_WIDTH = (None, 80., 400., None, None, 400.)
GAP_HIGH3 = (None, None, 400., 400., 400., 400.)
GAP_LOW2 = (None, 80., 80., 80., 80., 400.)  # bar 3/4 keep 80: the current bar is NaN (frozen),
                                             # a window recompute would have printed 400 or NaN.

# ------------------------------------------------------------------------------ oracles

def band_width_oracle(source, period, deviation):
    """Independent reference: 100 * (up - down) / mid with mid = fsum/period and the
    population variance, exactly what LTI's BollingerBands SMA case specifies, but computed
    here with pure Python scalars and no shared code."""
    values = [float(x) for x in source]
    result = []
    for index in range(len(values)):
        if index < period - 1 or any(math.isnan(x) for x in values[index - period + 1:index + 1]):
            result.append(math.nan)
            continue
        window = values[index - period + 1:index + 1]
        mid = math.fsum(window) / period
        if mid == 0.0:
            result.append(math.nan)  # zero base -> NaN even when both bands are defined
            continue
        variance = math.fsum((x - mid) ** 2 for x in window) / period
        std = math.sqrt(variance)
        up = mid + deviation * std
        down = mid - deviation * std
        result.append(100.0 * (up - down) / mid)
    return result


def rolling_extreme_oracle(values, length, kind):
    """Pure Python ta.highest/ta.lowest over bar windows, following the real TV oracle:

    * bar index < length - 1 (the window has not yet elapsed) -> NaN;
    * current value NaN -> the previous extreme value is carried (frozen line);
    * otherwise -> max/min of the finite values inside the bar window (NaN entries are ignored,
      the window is still counted in bars, never in finite values).
    """
    assert kind in ('high', 'low') and length >= 1
    values = [float(x) for x in values]
    result = []
    previous = math.nan
    for index, value in enumerate(values):
        if index < length - 1:
            current = math.nan
        elif math.isnan(value):
            current = previous
        else:
            window = [x for x in values[index - length + 1:index + 1] if not math.isnan(x)]
            current = max(window) if kind == 'high' else min(window)
        result.append(current)
        previous = current
    return result


def columns(rows, index):
    return np.array([row[index] for row in rows], dtype=np.float64)


def to_array(constant_row):
    return np.array([np.nan if value is None else value for value in constant_row],
                    dtype=np.float64)


def series_problems(actual, expected, *, atol):
    """dtype/shape/NaN mask are compared exactly; finite values within ``atol`` percentage points."""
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
        delta = float(np.abs(actual[both] - expected[both]).max())
        if delta > atol:
            problems.append(f'max value delta={delta!r} exceeds atol={atol!r}')
    return problems


def same_values(left, right):
    """array_equal with NaN equal to NaN: BBW rows legitimately carry NaN stretches."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def utc(value):
    return np.datetime64(value, 'ms')


# --------------------------------------------------------------------------- fixtures

def volume_frame(volumes, *, count=None, ohlc=100.0):
    """Valid OHLC (all positive, high >= max(o,c) >= min(o,c) >= low) around an explicit
    volume tape, so a synthetic source can reach the calculation via value='volume'."""
    if volumes is None:
        index = np.arange(count, dtype=np.float64)
        volumes = 10.0 + ((index * 7) % 23)
    volumes = np.asarray(volumes, dtype=np.float64)
    length = volumes.size
    return pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=length, freq=pd.to_timedelta(MINUTE)),
        'open': np.full(length, ohlc), 'high': np.full(length, ohlc + 3.0),
        'low': np.full(length, ohlc - 2.0), 'close': np.full(length, ohlc + 1.0),
        'volume': volumes,
    })


def distinct_fields(index):
    """Five OHLCV fields with independent shapes, so a hard-coded column cannot pass as `value`."""
    opening = 100.0 + (index * 3) % 17
    closing = opening + 2.0 + 0.25 * (index % 9)
    return {
        'open': opening,
        'high': np.maximum(opening, closing) + 1.0 + 0.125 * (index % 11),
        'low': np.minimum(opening, closing) - 1.0 - 0.0625 * (index % 9),
        'close': closing,
        'volume': 5.0 + (index * 13) % 23,
    }


def distinct_frame(count=24):
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    return pd.DataFrame({'time': pd.date_range('2024-01-01', periods=count,
                                               freq=pd.to_timedelta(MINUTE)), **fields})


def tv_frame():
    return volume_frame(TV_SOURCE)


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def bbw(pool, *args, **kwargs):
    return pool.BBW(*args, **kwargs)


def numeric_keys(result):
    return {key for key, value in result.data.items()
            if isinstance(value, np.ndarray) and value.dtype.kind in 'iufc'}


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def bbw_oracle_from_frame(frame, period, deviation, value):
    source = frame[value].to_numpy(dtype=np.float64)
    return np.array(band_width_oracle(source, period, deviation), dtype=np.float64)


def metadata_panels(metadata):
    """Resolve every line layer's panel exactly the way the plot layout does."""
    series = metadata['series']
    panels = {}
    for layer in metadata['layers']:
        if layer['kind'] == 'line':
            field = layer['field']
            panels[field] = (layer.get('panel') or series[field]['scale']
                             or layer.get('group') or 'price')
    return panels


def lines_of(fig, field):
    """(axis index, line) pairs whose label references the BBW field."""
    return [(index, line) for index, axis in enumerate(fig.axes)
            for line in axis.lines if line.get_label() == field]


def minute_rows(count=1440):
    """A complete UTC day of 1m bars: LTI restores nothing, so the oracle reads the same grid."""
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    return [(utc(START) + position * MINUTE,
             *(float(fields[value][position]) for value in VALUES))
            for position in range(count)]


# ------------------------------------------------- base-GREEN: oracle self-consistency

def test_scalar_oracles_reproduce_every_tradingview_cell():
    """The pure-Python oracles (not BBW) must reproduce the approved TV table: this pins the
    rule the implementation has to follow, and it passes on the base because it uses no LTI
    indicator at all."""
    width = band_width_oracle(TV_SOURCE, 2, 2)
    high = rolling_extreme_oracle(width, 3, 'high')
    low = rolling_extreme_oracle(width, 2, 'low')
    for bar, (want_bbw, want_high, want_low) in enumerate(TV_ROWS):
        for name, got, want in (('bbw', width[bar], want_bbw),
                                ('highest_expansion', high[bar], want_high),
                                ('lowest_contraction', low[bar], want_low)):
            if want is None:
                assert math.isnan(got), f'bar {bar} {name}: expected NaN, got {got!r}'
            else:
                assert not math.isnan(got) and abs(got - want) <= 1e-9, \
                    f'bar {bar} {name}: {got!r} != {want!r}'


def test_scalar_oracles_reproduce_the_contract_vectors():
    width = band_width_oracle(MANUAL_CLOSE, 2, 2)
    assert math.isnan(width[0])
    assert abs(width[1] - 200.0 / 3.0) <= 1e-12 and abs(width[3] - 200.0 / 3.0) <= 1e-12
    assert width[2] == 0.0
    # the 10/14 pair: mid 12, population std 2, deviation 2 -> bands 8 and 16
    mid = (10.0 + 14.0) / 2
    std = math.sqrt(math.fsum((x - mid) ** 2 for x in (10.0, 14.0)) / 2)
    assert mid + 2 * std == 16.0 and mid - 2 * std == 8.0
    gap = band_width_oracle(GAP_SOURCE, 2, 2)
    for index, want in enumerate(GAP_WIDTH):
        if want is None:
            assert math.isnan(gap[index])
        else:
            assert abs(gap[index] - want) <= 1e-12
    high_gap = rolling_extreme_oracle(gap, 3, 'high')
    assert math.isnan(high_gap[0]) and math.isnan(high_gap[1]) and abs(high_gap[2] - 400.) <= 1e-12
    low = rolling_extreme_oracle(gap, 2, 'low')
    assert abs(low[3] - 80.0) <= 1e-12, 'a NaN current bar must freeze, not recompute'


def test_comparison_catches_the_wrong_nan_window_rules():
    """Negative controls on the reference rule itself: the naive semantics that the contract
    warns about must NOT be able to fake the TradingView table."""
    width = np.array(band_width_oracle(TV_SOURCE, 2, 2), dtype=np.float64)
    table_high = to_array([row[1] for row in TV_ROWS])
    table_low = to_array([row[2] for row in TV_ROWS])

    # (1) plain calendar nanmax: ignores NaN but returns NaN for an all-NaN window and never
    # freezes -> bar 12/13 break; also bar 1 (partial window) is too eager.
    naive_high = np.full(len(width), np.nan)
    for t in range(len(width)):
        window = width[max(0, t - 2):t + 1]
        finite = window[~np.isnan(window)]
        if finite.size:
            naive_high[t] = finite.max()
    assert series_problems(naive_high, table_high, atol=1e-9)

    # (2) NaN propagates through the window -> bars 2.. and the frozen stretch break.
    propagating = np.full(len(width), np.nan)
    for t in range(2, len(width)):
        window = width[t - 2:t + 1]
        if not np.isnan(window).any():
            propagating[t] = window.max()
    assert series_problems(propagating, table_high, atol=1e-9)

    # (3) lowest recomputed with NaN skipped instead of frozen: the TV bar 10 low is 200/3,
    # a recompute over [400, NaN] would print 400.
    naive_low = np.full(len(width), np.nan)
    for t in range(1, len(width)):
        window = width[max(0, t - 1):t + 1]
        finite = window[~np.isnan(window)]
        if finite.size:
            naive_low[t] = finite.min()
    assert series_problems(naive_low, table_low, atol=1e-9)

    # (4) extremes of the source price instead of the width (the named contract risk).
    price_high = rolling_extreme_oracle([math.nan] + list(TV_SOURCE[1:]), 3, 'high')
    assert series_problems(np.array(price_high), table_high, atol=1e-9)


# ------------------------------------------------------- base-GREEN: public band anchor

def test_public_bollinger_bands_anchor_holds():
    """The contract's arithmetic anchor on the public BollingerBands rows (base code): mid 12,
    bands 8/16 for the 10/14 pair. BBW must reproduce exactly these bands' width."""
    pool = offline_pool(volume_frame(MANUAL_CLOSE))
    frame = pool.OHLCV.full_data(None, pool.offline_timeframe)
    source = np.asarray(frame.data['volume'], dtype=np.float64)
    errors = np.geterr()
    try:
        bands = pool.BollingerBands(period=2, deviation=2, value='volume')
    finally:
        np.seterr(**errors)
    assert source[1] == 14.0 and source[0] == 10.0
    assert bands.mid_line[1] == 12.0 and bands.up_line[1] == 16.0 and bands.down_line[1] == 8.0


def test_bollinger_bands_preserves_numpy_error_policy():
    """TASK-033 fixes the historical dependency leak; all caller policies are preserved."""
    pool = offline_pool(volume_frame(MANUAL_CLOSE))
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
    """The pool cache keys raw keyword arguments, so True, 3.0, np.int64(3) and 3 are ONE key
    until the indicator normalizes them. The rejection tests below depend on this."""
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warm = key('BBW', None, timeframe,
               {'highest_expansion_length': 3, 'lowest_contraction_length': 2})
    cache = {warm: 'warmed (3, 2) result'}
    for alias in (3.0, np.int64(3), np.uint64(3)):
        candidate = key('BBW', None, timeframe,
                        {'highest_expansion_length': alias, 'lowest_contraction_length': 2})
        assert candidate == warm and hash(candidate) == hash(warm)
        assert cache.get(candidate) == 'warmed (3, 2) result'
    one = key('BBW', None, timeframe,
              {'highest_expansion_length': 1, 'lowest_contraction_length': 2})
    zero = key('BBW', None, timeframe,
               {'highest_expansion_length': 0, 'lowest_contraction_length': 2})
    assert key('BBW', None, timeframe,
               {'highest_expansion_length': True, 'lowest_contraction_length': 2}) == one
    assert key('BBW', None, timeframe,
               {'highest_expansion_length': False, 'lowest_contraction_length': 2}) == zero
    with pytest.raises(TypeError):
        cache[key('BBW', None, timeframe,
                  {'highest_expansion_length': [3], 'lowest_contraction_length': 2})] = 'never'


# ------------------------------------------------------------- the TradingView oracle

def test_tradingview_reference_all_45_cells():
    """All 15 bars x 3 series of the real TV table, percent, atol 1e-9; source fed as volume."""
    frame = tv_frame()
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=3, lowest_contraction_length=2)
    assert numeric_keys(result) == set(NAMES)
    problems = []
    for name, column in zip(NAMES, (result.bbw, result.highest_expansion, result.lowest_contraction)):
        expected = to_array([row[NAMES.index(name)] for row in TV_ROWS])
        problems += [f'{name}: {problem}' for problem in series_problems(column, expected, atol=1e-9)]
    if len(result) != len(TV_SOURCE):
        problems.append(f'length={len(result)} expected {len(TV_SOURCE)}')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('the result axis differs from the OHLCV axis')
    assert not problems, '; '.join(problems)
    pd.testing.assert_frame_equal(frame, untouched)


def test_tradingview_nan_masks_are_exact():
    """Exact NaN masks, compared separately from the numbers, per the updated spec."""
    pool = offline_pool(tv_frame())
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=3, lowest_contraction_length=2)
    masks = {name: np.isnan(np.asarray(values, dtype=np.float64))
             for name, values in zip(NAMES, (result.bbw, result.highest_expansion,
                                             result.lowest_contraction))}
    for name in NAMES:
        index = NAMES.index(name)
        expected = np.array([row[index] is None for row in TV_ROWS], dtype=bool)
        assert np.array_equal(masks[name], expected), (name, masks[name], expected)


def test_tradingview_landmark_bars():
    """The landmark bars exactly as the spec words them: bar 1 width=min=200/3 and max NaN;
    bar 2 max first equals 200/3 and min 0; bar 6 both 0; bars 10-13 width NaN with max 400
    and min 200/3 on every one of the four bars; bar 14 all three 400."""
    pool = offline_pool(tv_frame())
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=3, lowest_contraction_length=2)
    two_thirds = 200.0 / 3.0
    assert math.isnan(result.bbw[0])
    assert abs(result.bbw[1] - two_thirds) <= 1e-9 and math.isnan(result.highest_expansion[1])
    assert abs(result.lowest_contraction[1] - two_thirds) <= 1e-9
    assert abs(result.highest_expansion[2] - two_thirds) <= 1e-9 and result.lowest_contraction[2] == 0.0
    assert result.highest_expansion[6] == 0.0 and result.lowest_contraction[6] == 0.0
    for bar in (10, 11, 12, 13):
        assert math.isnan(result.bbw[bar]), bar
        assert abs(result.highest_expansion[bar] - 400.0) <= 1e-9, bar
        assert abs(result.lowest_contraction[bar] - two_thirds) <= 1e-9, bar
    assert abs(result.bbw[14] - 400.0) <= 1e-9
    assert abs(result.highest_expansion[14] - 400.0) <= 1e-9
    assert abs(result.lowest_contraction[14] - 400.0) <= 1e-9


# ------------------------------------------------------------ contract numeric vectors

def test_manual_contract_vector_close_period2_deviation2():
    frame = pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=4, freq=pd.to_timedelta(MINUTE)),
        'open': [9., 13., 13., 9.], 'high': [11., 15., 15., 11.],
        'low': [8., 12., 12., 8.], 'close': list(MANUAL_CLOSE), 'volume': [1., 2., 3., 4.],
    })
    pool = offline_pool(frame)
    result = bbw(pool, period=2, deviation=2)
    problems = series_problems(result.bbw, to_array(MANUAL_WIDTH), atol=1e-12)
    assert not problems, problems
    # BBW must use BollingerBands with the same parameters: public mid 12 / bands 8 and 16.
    errors = np.geterr()
    try:
        bands = pool.BollingerBands(period=2, deviation=2)
    finally:
        np.seterr(**errors)
    assert bands.mid_line[1] == 12.0 and bands.up_line[1] == 16.0 and bands.down_line[1] == 8.0


def test_sma_population_variance_matches_fsum_oracle_on_long_series():
    """The bbw row equals the independent fsum/population-variance scalar loop, and is
    distinguishable from the sample-variance (n-1) and 'std of up/down' confusions."""
    frame = distinct_frame(90)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    for period, deviation in ((2, 2), (5, 2), (14, 2), (7, 3)):
        result = bbw(pool, period=period, deviation=deviation)
        expected = bbw_oracle_from_frame(frame, period, deviation, 'close')
        problems = series_problems(result.bbw, expected, atol=1e-9)
        assert not problems, f'period={period} deviation={deviation}: ' + '; '.join(problems)
        # sample-variance substitution must be detectable (strictly wider bands).
        sample = []
        for t in range(len(close)):
            if t < period - 1:
                sample.append(math.nan)
                continue
            window = close[t - period + 1:t + 1]
            mid = window.mean()
            variance = window.var(ddof=1)
            sample.append(100.0 * (2 * deviation * math.sqrt(variance)) / mid)
        sample = np.array(sample, dtype=np.float64)
        assert np.isnan(result.bbw).tolist() == np.isnan(sample).tolist()
        both = ~np.isnan(sample)
        assert float(np.abs(result.bbw[both] - sample[both]).max()) > 1e-9, \
            f'period={period}: population and sample variance are indistinguishable'


def test_other_ma_type_uses_the_public_lti_bands():
    """Contract: for another ma_type compare against the public BollingerBands rows."""
    frame = distinct_frame(80)
    pool = offline_pool(frame)
    errors = np.geterr()
    try:
        bands = pool.BollingerBands(period=6, deviation=2, ma_type='ema')
        sma_bands = pool.BollingerBands(period=6, deviation=2, ma_type='sma')
    finally:
        np.seterr(**errors)
    result = bbw(pool, period=6, deviation=2, ma_type='ema')
    mid = np.asarray(bands.mid_line, dtype=np.float64)
    up = np.asarray(bands.up_line, dtype=np.float64)
    down = np.asarray(bands.down_line, dtype=np.float64)
    with np.errstate(divide='ignore', invalid='ignore'):
        expected = 100.0 * (up - down) / mid
    expected[(mid == 0.0) | ~np.isfinite(expected)] = np.nan
    assert not series_problems(result.bbw, expected, atol=1e-12)
    # the ma_type actually flows: the ema answer is not the sma answer.
    with np.errstate(divide='ignore', invalid='ignore'):
        sma_expected = 100.0 * (sma_bands.up_line - sma_bands.down_line) / sma_bands.mid_line
    assert not np.array_equal(result.bbw[~np.isnan(result.bbw)],
                              sma_expected[~np.isnan(sma_expected)])


@pytest.mark.parametrize('value', VALUES)
def test_selected_value_field_is_used(value):
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = bbw(pool, period=4, deviation=2, value=value)
    expected = bbw_oracle_from_frame(frame, 4, 2, value)
    assert not series_problems(result.bbw, expected, atol=1e-9)
    parameters = dict(result.parameters or {})
    assert parameters.get('value') == value, parameters


def test_values_for_different_fields_are_distinguishable():
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    rows = {value: bbw(pool, period=4, deviation=2, value=value).bbw for value in VALUES}
    for first, second in itertools.combinations(VALUES, 2):
        assert not same_values(rows[first], rows[second]), \
            f'value={first} and value={second} returned the same numbers'


def test_zero_mid_gives_nan_and_crossing_bands_stay_finite():
    """A zero base yields NaN; a zero source next to a positive one keeps a non-zero base and
    must give the finite width (the TV bar 9 = 400 case, here a miniature)."""
    pool = offline_pool(volume_frame(GAP_SOURCE))
    result = bbw(pool, period=2, deviation=2, value='volume')
    assert not series_problems(result.bbw, to_array(GAP_WIDTH), atol=1e-12)
    assert math.isnan(result.bbw[3]) and math.isnan(result.bbw[4]), 'zero mid -> NaN'
    assert result.bbw[1] == 80.0 and result.bbw[2] == 400.0 and result.bbw[5] == 400.0


def test_equal_bands_on_nonzero_mid_give_exact_zero_width():
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    result = bbw(pool, period=5, deviation=0)
    width = np.asarray(result.bbw, dtype=np.float64)
    expected = np.full(len(frame), np.nan)
    expected[4:] = 0.0
    assert np.array_equal(np.isnan(width), np.isnan(expected))
    finite = ~np.isnan(width)
    assert np.array_equal(width[finite], np.zeros(int(finite.sum())))
    assert not series_problems(width, to_array((None,)*4 + (0.,)*26), atol=0.0)


# ------------------------------------------------------- extremes: rule R on synthetic

def test_extremes_with_gaps_follow_the_frozen_line_rule():
    """GAP miniature with different windows 3 and 2: freeze on NaN current bars, plain
    max/min on finite windows, NaN start of history and the old-extreme-in/out movement."""
    pool = offline_pool(volume_frame(GAP_SOURCE))
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=3, lowest_contraction_length=2)
    assert not series_problems(result.highest_expansion, to_array(GAP_HIGH3), atol=1e-12)
    assert not series_problems(result.lowest_contraction, to_array(GAP_LOW2), atol=1e-12)
    # bar 3: the window still holds 400 but the current bar is NaN -> frozen 80, not 400.
    assert abs(result.lowest_contraction[3] - 80.0) <= 1e-12
    # bar 4: an all-NaN window of 2 keeps the frozen 80.
    assert abs(result.lowest_contraction[4] - 80.0) <= 1e-12


def test_extremes_entering_and_leaving_a_full_window():
    """All-finite series: full windows are checked with plain max/min against the independent
    scalar width, including a new extreme entering and the old extreme leaving the window."""
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    width = bbw_oracle_from_frame(frame, 5, 2, 'close')
    high = bbw(pool, period=5, deviation=2, highest_expansion_length=4,
               lowest_contraction_length=0).highest_expansion
    expected = np.array(rolling_extreme_oracle(width, 4, 'high'), dtype=np.float64)
    assert not series_problems(high, expected, atol=1e-9)
    # width is finite from bar 4 (period 5); the max window of 4 completes at bar 3, where the
    # current width is still NaN -> the line stays NaN, and the first finite value is bar 4.
    assert np.isnan(expected[:4]).all() and math.isfinite(expected[4])
    assert np.isnan(high[:4]).all() and math.isfinite(high[4])
    for t in range(7, len(frame)):
        window = width[t - 3:t + 1]
        assert not np.isnan(window).any(), t
        assert abs(high[t] - max(window)) <= 1e-9, t
    # movement checks: after a huge jump the new maximum must enter, and leave after 4 bars.
    volumes = np.r_[np.full(20, 100.), 120., 140., np.full(20, 100.)]
    jump_pool = offline_pool(volume_frame(volumes))
    jumped = bbw(jump_pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=4, lowest_contraction_length=4)
    width_j = bbw_oracle_from_frame(volume_frame(volumes), 2, 2, 'volume')
    peak = int(np.nanargmax(width_j))
    assert peak == 22 and width_j[peak] > width_j[peak - 3:peak].max(), 'the jump must be the peak'
    assert abs(jumped.highest_expansion[peak] - width_j[peak]) <= 1e-9, 'new max did not enter'
    assert abs(jumped.lowest_contraction[peak] - width_j[peak - 3:peak + 1].min()) <= 1e-9
    left = peak + 4
    assert left < len(width_j)
    window = width_j[left - 3:left + 1]
    assert window.max() < width_j[peak], 'the old maximum is still inside the window'
    assert abs(jumped.highest_expansion[left] - window.max()) <= 1e-9, 'old max left'


def test_length_one_repeats_bbw_on_finite_bars():
    pool = offline_pool(volume_frame(GAP_SOURCE))
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=1, lowest_contraction_length=1)
    width = np.asarray(result.bbw, dtype=np.float64)
    for name in ('highest_expansion', 'lowest_contraction'):
        row = np.asarray(getattr(result, name), dtype=np.float64)
        finite = ~np.isnan(width)
        assert np.array_equal(row[finite], width[finite]), name
        # NaN width bars freeze the line (bars 3 and 4 carry the 400 of bar 2).
        assert math.isnan(row[0]) and abs(row[3] - 400.0) <= 1e-12 and abs(row[4] - 400.0) <= 1e-12, name


def test_long_nan_run_all_nan_window_and_start_of_history():
    """Long NaN stretch (zero-mid pairs) with windows 3/2: gate at the start, frozen NaN bars,
    and finite re-entry skipping the NaN window members (the old minimum does not come back)."""
    source = (0., 0., 10., 14., 0., 0., 0., 0., 14., 10.)
    pool = offline_pool(volume_frame(source))
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=3, lowest_contraction_length=2)
    width = to_array(tuple(band_width_oracle(source, 2, 2)))
    high = rolling_extreme_oracle(width, 3, 'high')
    low = rolling_extreme_oracle(width, 2, 'low')
    # hand-computed widths: [NaN, NaN, 400, 200/3, 400, NaN, NaN, NaN, 400, 200/3]
    assert math.isnan(width[0]) and math.isnan(width[1]), 'warm-up and zero mid are both NaN'
    assert abs(width[2] - 400.0) <= 1e-12 and abs(width[3] - 200.0 / 3.0) <= 1e-12
    for bar in (5, 6, 7):
        assert math.isnan(width[bar]), bar
    assert abs(width[8] - 400.0) <= 1e-12 and abs(width[9] - 200.0 / 3.0) <= 1e-12
    assert not series_problems(result.bbw, width, atol=1e-12)
    assert not series_problems(result.highest_expansion, np.array(high, dtype=np.float64), atol=1e-12)
    assert not series_problems(result.lowest_contraction, np.array(low, dtype=np.float64), atol=1e-12)
    # window 3 completes at bar 2; bars 5..7 have a NaN current value -> both lines freeze at
    # the bar-4 answers (max 400, min 200/3), even though bar 5's window still holds 400 for min.
    assert math.isnan(result.highest_expansion[0]) and math.isnan(result.highest_expansion[1])
    assert abs(result.highest_expansion[2] - 400.0) <= 1e-9
    for bar in (5, 6, 7):
        assert abs(result.highest_expansion[bar] - 400.0) <= 1e-9, bar
        assert abs(result.lowest_contraction[bar] - 200.0 / 3.0) <= 1e-9, bar
    # re-entry at bar 8: window [NaN, NaN, 400] for max and [NaN, 400] for min -> both 400;
    # a naive "carry the old minimum" or "propagate NaN" would print 200/3 / NaN here.
    assert abs(result.highest_expansion[8] - 400.0) <= 1e-9
    assert abs(result.lowest_contraction[8] - 400.0) <= 1e-9


# ------------------------- boundaries the reference table does not tabulate (rule R applied)

NAN_RUN_SOURCE = (10., 10., 0., 0., 0., 0., 20., 22., 22., 22., 22.)


def test_windows_are_measured_in_bars_across_a_nan_run():
    """The contract defines each extra line as the max/min over ``length`` BARS including the
    current one ("за N баров, включая текущий", "Окна измеряются в барах"). After a NaN run the
    pre-run extreme must therefore leave the window: with widths
    [NaN, 0, 400, NaN, NaN, NaN, 400, 400/21, 0, 0, 0] and a window of 3 the minimum at bar 6 is
    taken over [NaN, NaN, 400] = 400 and the maximum at bar 9 over [400/21, 0, 0] = 400/21.
    Counting the window in non-NaN *observations* instead would keep the bar-1 minimum 0 and the
    bar-2 maximum 400 alive for arbitrarily many bars, which is not a window of 3 bars."""
    pool = offline_pool(volume_frame(NAN_RUN_SOURCE))
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=3, lowest_contraction_length=3)
    width = to_array(tuple(band_width_oracle(NAN_RUN_SOURCE, 2, 2)))
    assert math.isnan(width[0]) and abs(width[1]) == 0.0 and abs(width[2] - 400.0) <= 1e-12
    for bar in (3, 4, 5):
        assert math.isnan(width[bar]), bar
    assert abs(width[6] - 400.0) <= 1e-12 and abs(width[7] - 400.0 / 21.0) <= 1e-9
    assert not series_problems(result.bbw, width, atol=1e-12)
    high = np.array(rolling_extreme_oracle(width, 3, 'high'), dtype=np.float64)
    low = np.array(rolling_extreme_oracle(width, 3, 'low'), dtype=np.float64)
    assert abs(low[6] - 400.0) <= 1e-9 and abs(high[9] - 400.0 / 21.0) <= 1e-9
    assert not series_problems(np.asarray(result.lowest_contraction, dtype=np.float64), low,
                              atol=1e-9), 'the minimum window is not counted in bars'
    assert not series_problems(np.asarray(result.highest_expansion, dtype=np.float64), high,
                              atol=1e-9), 'the maximum window is not counted in bars'


def test_window_equal_to_history_elapses_once_and_one_bar_more_never_elapses():
    """n = 15 bars, so a window of exactly n elapses on the last bar only: NaN for bars 0..13 and
    then the extreme over the whole history (400 and 0). The same warm-up is what the real
    TradingView table shows at a smaller scale (bar 1 with a window of 3 is na although two finite
    widths already exist), so a window that no bar can complete - n + 1 bars on n bars - keeps the
    row present, float64 and entirely NaN. The CSV does not tabulate this length, so this check is
    the contract definition plus the reference warm-up rule, not a claim about an external service."""
    history = len(TV_SOURCE)
    pool = offline_pool(tv_frame())
    width = to_array(tuple(band_width_oracle(TV_SOURCE, 2, 2)))
    exact = bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=history, lowest_contraction_length=history)
    high_exact = np.array(rolling_extreme_oracle(width, history, 'high'), dtype=np.float64)
    low_exact = np.array(rolling_extreme_oracle(width, history, 'low'), dtype=np.float64)
    assert np.isnan(high_exact[:-1]).all() and abs(high_exact[-1] - 400.0) <= 1e-9
    assert np.isnan(low_exact[:-1]).all() and abs(low_exact[-1]) == 0.0
    assert not series_problems(np.asarray(exact.highest_expansion, dtype=np.float64), high_exact,
                               atol=1e-9), 'a window of exactly n bars did not elapse once'
    assert not series_problems(np.asarray(exact.lowest_contraction, dtype=np.float64), low_exact,
                               atol=1e-9), 'a window of exactly n bars did not elapse once'
    over = bbw(pool, period=2, deviation=2, value='volume',
               highest_expansion_length=history + 1, lowest_contraction_length=history + 1)
    assert numeric_keys(over) == set(NAMES)
    for name in ('highest_expansion', 'lowest_contraction'):
        row = np.asarray(getattr(over, name), dtype=np.float64)
        assert row.shape == (history,) and row.dtype == np.dtype('float64'), name
        assert np.isnan(row).all(), f'{name}: a window longer than the history cannot elapse, ' \
                                    f'got {row[~np.isnan(row)][:3]}'
    # the two requests differ only by one bar of window and stay independent in the cache
    assert not same_values(np.asarray(exact.highest_expansion),
                           np.asarray(over.highest_expansion))
    again = bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=history, lowest_contraction_length=history)
    assert all(same_values(np.asarray(getattr(again, name)),
                           np.asarray(getattr(exact, name), dtype=np.float64)) for name in NAMES)


def test_values_of_a_bar_do_not_depend_on_the_bars_after_it():
    """A rolling extreme at bar t is defined over bars t-length+1..t, so loading extra bars AFTER
    the last computed bar cannot change that bar. The first 40 bars of a 40-bar and of a 200-bar
    history are the same bars; with a window of 60 no bar has 60 preceding bars in either case, so
    both rows are entirely NaN. A window that does elapse (60 over 150 and over 200 bars) must
    agree bar for bar on the shared history, including a subrange request of the longer pool."""
    short_frame, wide_frame, mid_frame = (distinct_frame(count) for count in (40, 200, 150))
    short_pool, wide_pool, mid_pool = (offline_pool(frame) for frame in
                                       (short_frame, wide_frame, mid_frame))
    kwargs = {'period': 5, 'deviation': 2, 'highest_expansion_length': 60,
              'lowest_contraction_length': 60}
    short = bbw(short_pool, **kwargs)
    wide = bbw(wide_pool, **kwargs)
    middle = bbw(mid_pool, **kwargs)
    assert not series_problems(np.asarray(short.bbw, dtype=np.float64),
                               np.asarray(wide.bbw, dtype=np.float64)[:40], atol=0.0), \
        'the width itself depends on later bars'
    for name in ('highest_expansion', 'lowest_contraction'):
        head = np.asarray(getattr(short, name), dtype=np.float64)
        prefix = np.asarray(getattr(wide, name), dtype=np.float64)[:40]
        assert np.isnan(head).all(), f'{name}: 60 bars never elapse inside 40 bars'
        assert not series_problems(prefix, head, atol=0.0), \
            f'{name}: the same 40 bars answered differently once 160 future bars were loaded'
        shared = np.asarray(getattr(middle, name), dtype=np.float64)
        longer = np.asarray(getattr(wide, name), dtype=np.float64)[:150]
        assert math.isfinite(shared[59]) and np.isnan(shared[:59]).all(), name
        assert not series_problems(longer, shared, atol=1e-9), \
            f'{name}: a window of 60 changed once future bars beyond 150 were loaded'
    begin = wide_frame.time.iloc[170].to_datetime64().astype('datetime64[ms]')
    sliced = bbw(wide_pool, begin, **kwargs)
    assert len(sliced) == 30
    for name in ('bbw', 'highest_expansion', 'lowest_contraction'):
        assert not series_problems(np.asarray(getattr(sliced, name), dtype=np.float64),
                                   np.asarray(getattr(wide, name), dtype=np.float64)[170:],
                                   atol=0.0), f'{name}: subrange differs from the full history'
        assert math.isfinite(np.asarray(getattr(sliced, name), dtype=np.float64)[0]), name


# ------------------------------------------------------------ disable combinations

@pytest.mark.parametrize('params,expected_keys', [
    pytest.param({}, set(NAMES), id='default'),
    pytest.param({'highest_expansion_length': 0, 'lowest_contraction_length': 0}, {'bbw'}, id='(0,0)'),
    pytest.param({'highest_expansion_length': 3, 'lowest_contraction_length': 0},
                 {'bbw', 'highest_expansion'}, id='(3,0)'),
    pytest.param({'highest_expansion_length': 0, 'lowest_contraction_length': 2},
                 {'bbw', 'lowest_contraction'}, id='(0,2)'),
    pytest.param({'highest_expansion_length': 3, 'lowest_contraction_length': 2},
                 set(NAMES), id='(3,2)'),
])
def test_disable_combinations_on_one_pool(params, expected_keys):
    """One pool serves the default and the four corner pairs: only the requested arrays are
    created, the bbw row is identical, and each present extreme equals the (3,2) row."""
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    reference = bbw(pool, period=5, deviation=2,
                    highest_expansion_length=3, lowest_contraction_length=2)
    result = bbw(pool, period=5, deviation=2, **params)
    assert numeric_keys(result) == expected_keys, params
    for name in NAMES:
        assert (name in result.data) == (name in expected_keys), name
        if name in expected_keys:
            assert np.asarray(getattr(result, name)).dtype == np.dtype('float64')
    # the zero switch creates no array at all (not an empty, not a NaN-filled one)
    disabled = bbw(pool, period=5, deviation=2,
                   highest_expansion_length=0, lowest_contraction_length=0)
    assert numeric_keys(disabled) == {'bbw'}
    assert 'highest_expansion' not in disabled.data and 'lowest_contraction' not in disabled.data
    # bbw itself never changes across the pool cache keys
    assert same_values(result.bbw, reference.bbw)
    # a present extreme must equal the same row of the (3, 2) call (same window, one pool)
    if params.get('highest_expansion_length', 0) == 3 and 'highest_expansion' in expected_keys:
        assert same_values(result.highest_expansion, reference.highest_expansion)
    if params.get('lowest_contraction_length', 0) == 2 and 'lowest_contraction' in expected_keys:
        assert same_values(result.lowest_contraction, reference.lowest_contraction)
    # metadata reflects exactly the present rows
    metadata = result.drawing_metadata()
    assert set(metadata['series']) == expected_keys, metadata['series']
    assert {layer['field'] for layer in metadata['layers'] if layer['kind'] == 'line'} \
        == expected_keys
    if expected_keys == {'bbw'}:
        assert len([layer for layer in metadata['layers'] if layer['kind'] == 'line']) == 1


def test_default_windows_complete_on_history_longer_than_125():
    """Default 125 windows on a 150-bar history: the gate completes at bar 124 and both rows
    follow the same bar-based rule (still measured in bars, not finite values)."""
    frame = distinct_frame(150)
    pool = offline_pool(frame)
    result = bbw(pool)  # period=20, deviation=2, 125/125, value='close'
    width = bbw_oracle_from_frame(frame, 20, 2, 'close')
    for name, length, kind in (('highest_expansion', 125, 'high'),
                               ('lowest_contraction', 125, 'low')):
        expected = np.array(rolling_extreme_oracle(width, length, kind), dtype=np.float64)
        assert not series_problems(np.asarray(getattr(result, name)), expected, atol=1e-9)
    assert np.isnan(result.highest_expansion[:124]).all()
    assert math.isfinite(result.highest_expansion[124])
    assert math.isfinite(result.lowest_contraction[124])


def test_windows_shorter_than_history_stay_present_and_all_nan():
    """The gate is about bars, not finiteness: on a 40-bar history the default 125-window
    rows exist, are float64 and are entirely NaN (they must be silently present, never raise)."""
    pool = offline_pool(distinct_frame(40))
    result = bbw(pool)
    assert numeric_keys(result) == set(NAMES)
    for name in ('highest_expansion', 'lowest_contraction'):
        row = np.asarray(getattr(result, name), dtype=np.float64)
        assert row.shape == (40,) and row.dtype == np.dtype('float64')
        assert np.isnan(row).all(), name
    metadata = result.drawing_metadata()
    assert set(metadata['series']) == set(NAMES), 'an all-NaN row is still a present row'


# ------------------------------------------------------------ slices and subranges

def test_subrange_uses_the_full_prior_history():
    """A requested subrange is the tail of the full-history computation: no warm-up reset and
    no window restart at the slice edge, for all three rows."""
    frame = distinct_frame(160)
    pool = offline_pool(frame)
    kwargs = {'period': 4, 'deviation': 2, 'highest_expansion_length': 5,
              'lowest_contraction_length': 3}
    full = bbw(pool, **kwargs)
    begin = frame.time.iloc[120].to_datetime64().astype('datetime64[ms]')
    sliced = bbw(pool, begin, **kwargs)
    assert np.array_equal(time_of(sliced), time_of(frame)[120:])
    assert len(sliced) == len(frame) - 120
    for name in NAMES:
        problems = series_problems(np.asarray(getattr(sliced, name)),
                                   np.asarray(getattr(full, name))[120:], atol=0.0)
        assert not problems, f'{name}: ' + '; '.join(problems)
    first = frame.close.to_numpy(dtype=np.float64)
    assert math.isfinite(sliced.bbw[0]) and math.isfinite(sliced.highest_expansion[0]) \
        and math.isfinite(sliced.lowest_contraction[0]), 'the warm-up must come from history'
    # the same values must also follow from the full prior history through the scalar oracle
    oracle_width = bbw_oracle_from_frame(frame, 4, 2, 'close')
    assert abs(sliced.highest_expansion[0] - max(oracle_width[116:121])) <= 1e-9
    assert abs(sliced.lowest_contraction[0] - min(oracle_width[118:121])) <= 1e-9
    # and through the python-side slice of the same result
    assert same_values(sliced.bbw, full.bbw[120:])


def test_nan_only_slice_keeps_every_output_and_metadata():
    """A slice made only of NaN bars keeps the composition of the outputs (it is defined by
    presence, not by the finiteness of the slice) in data, copy and drawing_metadata."""
    pool = offline_pool(tv_frame())
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=3, lowest_contraction_length=2)
    only_nan = result[:1]  # bar 0: all three rows are NaN there
    assert numeric_keys(only_nan) == set(NAMES)
    for name in NAMES:
        row = np.asarray(getattr(only_nan, name), dtype=np.float64)
        assert row.shape == (1,) and math.isnan(row[0]), name
    metadata = only_nan.drawing_metadata()
    assert set(metadata['series']) == set(NAMES), metadata['series']
    assert len([layer for layer in metadata['layers'] if layer['kind'] == 'line']) == 3
    copied = only_nan.copy()
    assert numeric_keys(copied) == set(NAMES)
    parameters = dict(only_nan.parameters or {})
    assert parameters.get('highest_expansion_length') == 3
    assert parameters.get('lowest_contraction_length') == 2
    # a disabled zero stays disabled across a NaN-only slice
    disabled = bbw(pool, period=2, deviation=2, value='volume',
                   highest_expansion_length=0, lowest_contraction_length=0)
    assert numeric_keys(disabled[:1]) == {'bbw'}


# ------------------------------------------------------- declaration / metadata / help

def test_output_series_follows_the_conditional_output_convention():
    """Static OUTPUT_SERIES lists all three potential rows (ADL convention); the runtime
    tuple stays the static one in every switch combination, while numeric arrays and
    drawing_metadata reflect only the actually included rows."""
    module = importlib.import_module('live_trading_indicators.indicators_set.BBW')
    assert module.OUTPUT_SERIES == module.DRAWING.output_series()
    assert [item['name'] for item in module.OUTPUT_SERIES] == list(NAMES), module.OUTPUT_SERIES
    pool = offline_pool(distinct_frame(60))
    for params in ({}, {'highest_expansion_length': 0, 'lowest_contraction_length': 0},
                   {'highest_expansion_length': 3, 'lowest_contraction_length': 0},
                   {'highest_expansion_length': 0, 'lowest_contraction_length': 2},
                   {'highest_expansion_length': 3, 'lowest_contraction_length': 2}):
        result = bbw(pool, period=5, deviation=2, **params)
        for view, label in ((result, 'runtime'), (result[:5], 'slice'), (result.copy(), 'copy')):
            assert view.data['output_series'] == module.OUTPUT_SERIES, (params, label)
            assert [item['name'] for item in view.output_series] == list(NAMES), (params, label)


def test_drawing_metadata_shares_one_percent_panel():
    """All present rows: unit percent, one shared non-price scale and panel; a (0,0) result
    keeps the single bbw row on that same percent panel."""
    pool = offline_pool(distinct_frame(60))
    both = bbw(pool, period=5, deviation=2, highest_expansion_length=3, lowest_contraction_length=2)
    metadata = both.drawing_metadata()
    assert set(metadata['series']) == set(NAMES)
    for name in NAMES:
        described = metadata['series'][name]
        assert described['unit'] == 'percent', (name, described)
        assert described['scale'] not in (None, 'price', 'volume'), described
    scales = {described['scale'] for described in metadata['series'].values()}
    assert len(scales) == 1, scales
    panels = metadata_panels(metadata)
    assert set(panels) == set(NAMES)
    assert len(set(panels.values())) == 1, panels
    assert next(iter(panels.values())) not in (None, 'price', 'volume'), panels

    only = bbw(pool, period=5, deviation=2, highest_expansion_length=0, lowest_contraction_length=0)
    only_metadata = only.drawing_metadata()
    assert set(only_metadata['series']) == {'bbw'}
    only_panels = metadata_panels(only_metadata)
    assert only_panels['bbw'] not in (None, 'price', 'volume'), only_panels
    assert only_panels['bbw'] == next(iter(panels.values())), \
        'the bbw row moved off the shared percent panel when the extremes were disabled'


def test_bbw_is_listed_and_documented():
    assert 'BBW' in lti.indicators_list()
    assert 'BBW(' in str(lti.help(2)), 'BBW is missing from the indicator help'


# ------------------------------------------------------------------------ plotting Agg

def test_plot_draws_all_rows_on_one_shared_panel():
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = bbw(pool, period=5, deviation=2, highest_expansion_length=3, lowest_contraction_length=2)
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) == 3, 'the three rows must share exactly one extra panel'
        for field in NAMES:
            holders = [index for index, _line in lines_of(fig, field)]
            assert holders == [2], f'{field} drawn on axes {holders}'
        for index, axis in enumerate(fig.axes[:2]):
            labels = {line.get_label() for line in axis.lines}
            assert labels.isdisjoint(NAMES), f'BBW row leaked onto axis {index}'
        assert fig.axes[0].patches and fig.axes[1].patches
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_plot_respects_disabled_and_all_nan_rows():
    pool = offline_pool(distinct_frame(40))
    disabled = bbw(pool, period=5, deviation=2, highest_expansion_length=0,
                   lowest_contraction_length=0)
    fig = disabled.plot()
    try:
        assert len(fig.axes) == 3
        assert [index for index, _ in lines_of(fig, 'bbw')] == [2]
        for field in ('highest_expansion', 'lowest_contraction'):
            assert not lines_of(fig, field), f'disabled {field} was still drawn'
    finally:
        plt.close(fig)

    # an all-NaN row must still be drawn (present) on the shared panel
    zero_pool = offline_pool(volume_frame((0., 0., 0.)))
    all_nan = bbw(zero_pool, period=2, deviation=2, value='volume',
                  highest_expansion_length=2, lowest_contraction_length=2)
    assert all(math.isnan(np.asarray(getattr(all_nan, name))[0]) for name in NAMES)
    fig = all_nan.plot()
    try:
        for field in NAMES:
            holders = lines_of(fig, field)
            assert len(holders) == 1, f'the all-NaN row {field} was dropped from the plot'
            index, line = holders[0]
            assert index == 2
            assert np.all(np.isnan(np.asarray(line.get_ydata(), dtype=np.float64)))
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


# ------------------------------------------------------------------------ np.geterr

def test_np_geterr_is_preserved_across_the_dependency_call():
    """User policy all=raise survives BBW, including the internal BollingerBands calculation
    and BBW's own 0/0 at the zero-mid bars; the numbers stay correct."""
    strict = {'divide': 'raise', 'invalid': 'raise', 'over': 'raise', 'under': 'raise'}
    baseline = np.geterr()
    pool = offline_pool(tv_frame())
    try:
        np.seterr(**strict)
        result = bbw(pool, period=2, deviation=2, value='volume',
                     highest_expansion_length=3, lowest_contraction_length=2)
        after = np.geterr()
    finally:
        np.seterr(**baseline)
    assert after == strict, after
    # under a policy that forbids silent float trouble the rows are still the TV numbers
    expected = to_array([row[0] for row in TV_ROWS])
    assert not series_problems(np.asarray(result.bbw, dtype=np.float64), expected, atol=1e-9)
    # a rejected call must not touch the float policy either
    with pytest.raises(LTIExceptionBadParameterValue):
        bbw(pool, period=2, deviation=2, value='volume',
            highest_expansion_length=True, lowest_contraction_length=2)
    assert np.geterr() == baseline


def test_default_np_errstate_untouched_by_successful_call():
    baseline = np.geterr()
    pool = offline_pool(distinct_frame(40))
    bbw(pool, period=5, deviation=2, highest_expansion_length=3, lowest_contraction_length=2)
    assert np.geterr() == baseline


# --------------------------------------------------- validation before the cache lookup

INVALID_LENGTHS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(3.0, id='float-equal-three'),
    pytest.param(2.0, id='float-equal-two'),
    pytest.param(np.float64(2.0), id='numpy-float'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param(2 + 0j, id='complex-equal-two'),
    pytest.param('2', id='digit-string'),
    pytest.param(b'2', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(-1, id='negative'),
    pytest.param(-125, id='negative-default-sized'),
    pytest.param(np.int64(-1), id='numpy-negative'),
    pytest.param(np.int16(-3), id='numpy-int16-negative'),
    pytest.param([2], id='unhashable-list'),
    pytest.param({'highest_expansion_length': 2}, id='unhashable-dict'),
    pytest.param({2}, id='unhashable-set'),
    pytest.param(np.array([2]), id='unhashable-array'),
]


def _warmed_pool():
    pool = offline_pool(tv_frame())
    warm = bbw(pool, period=2, deviation=2, value='volume',
               highest_expansion_length=3, lowest_contraction_length=2)
    return pool, warm


@pytest.mark.parametrize('invalid', INVALID_LENGTHS)
@pytest.mark.parametrize('name', ('highest_expansion_length', 'lowest_contraction_length'))
def test_invalid_length_is_bad_parameter_value_with_warm_cache(name, invalid):
    pool, warm = _warmed_pool()
    kwargs = {'period': 2, 'deviation': 2, 'value': 'volume',
              'highest_expansion_length': 3, 'lowest_contraction_length': 2}
    kwargs[name] = invalid
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        bbw(pool, **kwargs)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    after = bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=3, lowest_contraction_length=2)
    assert all(same_values(getattr(after, row), getattr(warm, row)) for row in NAMES)


@pytest.mark.parametrize('name', ('highest_expansion_length', 'lowest_contraction_length'))
def test_invalid_length_never_reaches_the_cache_lookup(monkeypatch, name):
    pool = offline_pool(tv_frame())
    warm = bbw(pool, period=2, deviation=2, value='volume',
               highest_expansion_length=3, lowest_contraction_length=2)

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an invalid length reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
    for invalid in (True, False, 3.0, 2.0, -1, None, [3]):
        kwargs = {'period': 2, 'deviation': 2, 'value': 'volume',
                  'highest_expansion_length': 3, 'lowest_contraction_length': 2}
        kwargs[name] = invalid
        with pytest.raises(LTIExceptionBadParameterValue):
            bbw(pool, **kwargs)
    monkeypatch.undo()
    after = bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=3, lowest_contraction_length=2)
    assert all(same_values(getattr(after, row), getattr(warm, row)) for row in NAMES)


def test_unhashable_length_subclass_is_rejected_before_normalization_and_cache(monkeypatch):
    class Length(int):
        __hash__ = None

    pool = offline_pool(tv_frame())
    warm = bbw(pool, period=2, deviation=2, value='volume',
               highest_expansion_length=3, lowest_contraction_length=2)

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an unhashable length reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
    with pytest.raises(LTIExceptionBadParameterValue):
        bbw(pool, period=2, deviation=2, value='volume',
            highest_expansion_length=Length(3), lowest_contraction_length=2)
    with pytest.raises(LTIExceptionBadParameterValue):
        bbw(pool, period=2, deviation=2, value='volume',
            highest_expansion_length=3, lowest_contraction_length=Length(2))
    monkeypatch.undo()
    after = bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=3, lowest_contraction_length=2)
    assert all(same_values(getattr(after, row), getattr(warm, row)) for row in NAMES)


def test_invalid_alias_never_returns_a_cached_answer():
    """The MOM lesson: a warmed cache entry must not answer an alias of its key."""
    pool, warm = _warmed_pool()
    for alias in (True, 3.0, np.bool_(True), '3'):
        with pytest.raises(LTIExceptionBadParameterValue):
            bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=alias, lowest_contraction_length=2)
    zero_warm = bbw(pool, period=2, deviation=2, value='volume',
                    highest_expansion_length=0, lowest_contraction_length=2)
    assert numeric_keys(zero_warm) == {'bbw', 'lowest_contraction'}
    for alias in (False, 0.0, np.bool_(False)):
        with pytest.raises(LTIExceptionBadParameterValue):
            bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=alias, lowest_contraction_length=2)
    assert numeric_keys(bbw(pool, period=2, deviation=2, value='volume',
                            highest_expansion_length=0, lowest_contraction_length=2)) \
        == {'bbw', 'lowest_contraction'}
    # the true (3, 2) answer is untouched and distinct from every alias above
    again = bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=3, lowest_contraction_length=2)
    assert all(same_values(getattr(again, row), getattr(warm, row)) for row in NAMES)


@pytest.mark.parametrize('length', [np.int64(3), np.int16(2), np.uint64(4), np.int32(0)])
def test_numpy_integer_lengths_are_valid(length):
    pool, warm = _warmed_pool()
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=length, lowest_contraction_length=2)
    assert int(result.parameters['highest_expansion_length']) == int(length)
    constant_width = to_array([row[0] for row in TV_ROWS])
    assert not series_problems(np.asarray(result.bbw, dtype=np.float64), constant_width,
                               atol=1e-9)
    if int(length) == 0:
        assert 'highest_expansion' not in result.data
    else:
        expected = np.array(rolling_extreme_oracle(constant_width, int(length), 'high'),
                            dtype=np.float64)
        assert not series_problems(np.asarray(result.highest_expansion, dtype=np.float64),
                                   expected, atol=1e-9)
    assert same_values(result.lowest_contraction, warm.lowest_contraction)


def test_large_valid_lengths_keep_metadata_and_return_all_nan():
    """Huge windows are legal: the original integers survive in metadata, no Numba/integer
    overflow, both rows exist and stay entirely NaN on this short history."""
    pool, warm = _warmed_pool()
    result = bbw(pool, period=2, deviation=2, value='volume',
                 highest_expansion_length=2 ** 64, lowest_contraction_length=np.uint64(2 ** 64 - 1))
    parameters = dict(result.parameters)
    assert type(parameters['highest_expansion_length']) is int
    assert parameters['highest_expansion_length'] == 2 ** 64
    assert int(parameters['lowest_contraction_length']) == 2 ** 64 - 1
    assert numeric_keys(result) == set(NAMES)
    for name in ('highest_expansion', 'lowest_contraction'):
        row = np.asarray(getattr(result, name), dtype=np.float64)
        assert row.shape == (len(TV_SOURCE),) and np.isnan(row).all(), name
    # the other cache entries stay intact around the huge request
    again = bbw(pool, period=2, deviation=2, value='volume',
                highest_expansion_length=3, lowest_contraction_length=2)
    assert all(same_values(getattr(again, row), getattr(warm, row)) for row in NAMES)


def test_length_substitution_on_one_pool_is_visible():
    """A cache or broadcast mixup between (3, 2), (3, 5) and (5, 2) must not pass."""
    frame = distinct_frame(90)
    pool = offline_pool(frame)
    width = bbw_oracle_from_frame(frame, 5, 2, 'close')
    base = bbw(pool, period=5, deviation=2, highest_expansion_length=3, lowest_contraction_length=2)
    wider_low = bbw(pool, period=5, deviation=2, highest_expansion_length=3,
                    lowest_contraction_length=5)
    wider_high = bbw(pool, period=5, deviation=2, highest_expansion_length=5,
                     lowest_contraction_length=2)
    assert not same_values(base.lowest_contraction, wider_low.lowest_contraction), \
        'the lowest window changed nothing'
    assert not same_values(base.highest_expansion, wider_high.highest_expansion), \
        'the highest window changed nothing'
    assert same_values(wider_low.highest_expansion, base.highest_expansion), \
        'a lowest window change moved the highest row'
    assert same_values(wider_high.lowest_contraction, base.lowest_contraction), \
        'a highest window change moved the lowest row'
    for result, length, kind, field in ((base, 3, 'high', 'highest_expansion'),
                                        (base, 2, 'low', 'lowest_contraction'),
                                        (wider_low, 5, 'low', 'lowest_contraction'),
                                        (wider_high, 5, 'high', 'highest_expansion')):
        expected = np.array(rolling_extreme_oracle(width, length, kind), dtype=np.float64)
        assert not series_problems(np.asarray(getattr(result, field)), expected, atol=1e-9), field


# ----------------------------------------------------------------- result structure

def test_result_axis_shape_dtype_and_input_invariance():
    frame = distinct_frame(70)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    result = bbw(pool, period=6, deviation=2, highest_expansion_length=4,
                 lowest_contraction_length=0)
    assert np.array_equal(time_of(result), np.asarray(ohlcv.time, dtype='datetime64[ms]'))
    for name, array in ((row, np.asarray(getattr(result, row))) for row in NAMES if row in result.data):
        assert array.shape == (len(frame),), name
        assert array.dtype == np.dtype('float64'), name
    parameters = dict(result.parameters)
    assert parameters == {'period': 6, 'deviation': 2, 'ma_type': 'sma', 'value': 'close',
                          'highest_expansion_length': 4, 'lowest_contraction_length': 0}, parameters
    # the source table survives the call unchanged
    pd.testing.assert_frame_equal(frame, untouched)
    stored = np.asarray(ohlcv.data['close'], dtype=np.float64)
    assert np.array_equal(stored, frame.close.to_numpy(dtype=np.float64))


def test_getter_level_call_matches_the_attribute_call():
    pool = offline_pool(distinct_frame(50))
    via_getter = pool.get_indicator('BBW')(period=5, deviation=2,
                                           highest_expansion_length=3, lowest_contraction_length=2)
    via_attribute = bbw(pool, period=5, deviation=2, highest_expansion_length=3,
                        lowest_contraction_length=2)
    assert all(same_values(getattr(via_getter, row), getattr(via_attribute, row)) for row in NAMES)


# ------------------------------------------------------------------- real online path

BARS_PER_DAY = 1440
ONLINE = dict(period=20, deviation=2, highest_expansion_length=5, lowest_contraction_length=3)


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Real online path: a local adapter plus LTI's own SQLite producer and cache."""
    rows = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'bbw-online.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), START, START,
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source, rows
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def online_table(pool, value):
    return np.asarray(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')).data[value],
                      dtype=np.float64)


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the real data path; passes on the base: a BBW failure below is about
    # BBW, not about the adapter/SQLite/OHLCV chain.
    pool, source, rows = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert len(ohlcv) == BARS_PER_DAY
    assert np.array_equal(time_of(ohlcv), np.array([row[0] for row in rows], dtype='datetime64[ms]'))
    assert source.requests, 'the local adapter was never asked for bars'
    for position, value in enumerate(VALUES, start=1):
        assert same_values(online_table(pool, value), columns(rows, position)), value


def test_online_matches_the_scalar_oracles(online_pool):
    pool, _, _ = online_pool
    result = bbw(pool, SYMBOL, '1m', START, START, **ONLINE)
    close = online_table(pool, 'close')
    width = np.array(band_width_oracle(close, ONLINE['period'], ONLINE['deviation']),
                     dtype=np.float64)
    assert not series_problems(np.asarray(result.bbw), width, atol=1e-9)
    assert not series_problems(np.asarray(result.highest_expansion),
                               np.array(rolling_extreme_oracle(width, 5, 'high')), atol=1e-9)
    assert not series_problems(np.asarray(result.lowest_contraction),
                               np.array(rolling_extreme_oracle(width, 3, 'low')), atol=1e-9)


def test_online_subrange_keeps_history_and_rejects_invalid_lengths(online_pool):
    pool, source, _ = online_pool
    close = online_table(pool, 'close')
    width = np.array(band_width_oracle(close, ONLINE['period'], ONLINE['deviation']),
                     dtype=np.float64)
    full = bbw(pool, SYMBOL, '1m', START, START, **ONLINE)
    sliced = bbw(pool, SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE,
                 **ONLINE)
    for name in NAMES:
        assert same_values(np.asarray(getattr(sliced, name)),
                           np.asarray(getattr(full, name))[720:]), name
        expected = width if name == 'bbw' else np.array(rolling_extreme_oracle(
            width, 5 if name == 'highest_expansion' else 3,
            'high' if name == 'highest_expansion' else 'low'), dtype=np.float64)
        assert math.isfinite(getattr(sliced, name)[0]), f'{name} warm-up reset at the slice'
        assert abs(float(getattr(sliced, name)[0]) - float(expected[720])) <= 1e-9, name
    requests_before = len(source.requests)
    for invalid in (True, False, 3.0, 5.5, '5', None, [5]):
        with pytest.raises(LTIExceptionBadParameterValue):
            bbw(pool, SYMBOL, '1m', START, START, period=20, deviation=2,
                highest_expansion_length=invalid, lowest_contraction_length=3)
    assert len(source.requests) == requests_before, 'a rejected call re-read the source'
    again = bbw(pool, SYMBOL, '1m', START, START, **ONLINE)
    assert all(same_values(np.asarray(getattr(again, row)),
                           np.asarray(getattr(full, row))) for row in NAMES), \
        'rejected calls damaged the warmed online result'


@pytest.mark.parametrize('high_length,low_length', [(3, 3), (3, 0), (0, 3)])
def test_nan_at_warmup_boundary_holds_the_previous_published_value(high_length, low_length):
    frame = volume_frame([10., 0., 0., 0., 20.])
    result = bbw(offline_pool(frame), period=2, deviation=2, value='volume',
                 highest_expansion_length=high_length, lowest_contraction_length=low_length)
    # The finite width at bar 1 is still in warmup. NaN at the first elapsed
    # window must hold the published NaN, until the next finite width at bar 4.
    np.testing.assert_array_equal(result.bbw, [np.nan, 400., np.nan, np.nan, 400.])
    np.testing.assert_array_equal(result.time, frame.time.to_numpy(dtype='datetime64[ms]'))
    expected = np.array([np.nan, np.nan, np.nan, np.nan, 400.], dtype=np.float64)
    for name, length in [('highest_expansion', high_length), ('lowest_contraction', low_length)]:
        if length:
            actual = getattr(result, name)
            assert actual.dtype == np.float64
            np.testing.assert_array_equal(actual, expected)
            np.testing.assert_array_equal(getattr(result[2:], name), expected[2:])
        else:
            assert name not in result.data


def test_bbw_retains_width_when_squared_deviations_are_subnormal():
    unit = 2.0**-538
    source = np.array([2.0, 5.0, 5.0, np.nan, 2.0, 5.0]) * unit
    frame = volume_frame(np.ones(source.size))
    frame.loc[:, ['open', 'high', 'low', 'close']] = source[:, None].repeat(4, axis=1)
    pool = offline_pool(frame, restore_empty_bars=False)
    np.testing.assert_array_equal(pool.OHLCV.full_data(None, pool.offline_timeframe).close,
                                  source)
    result = pool.BBW(period=2, deviation=2).bbw
    np.testing.assert_array_equal(np.isnan(result), [True, False, False, True, True, False])
    # Each mixed pair has mid 3.5 * unit and band distance 6 * unit.
    np.testing.assert_allclose(result[[1, 2, 5]], [1200 / 7, 0.0, 1200 / 7],
                               rtol=1e-14, atol=0)
