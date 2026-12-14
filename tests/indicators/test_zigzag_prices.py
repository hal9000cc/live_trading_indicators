"""ZigZag price sources: all five `type` values must calculate in both pivot modes.

Expectations come from the published call form, from the machine-readable catalog and from a
history built for this file, never from the implementation:

* the classic branch (`pivot_legs` omitted or `None`) uses the selected row as both the upper and
  the lower price of a corner, while `high_low` keeps the two rows apart;
* the confirmed branch (`pivot_legs` set) already passed the selected row to both prices;
* `lti.metadata('ZigZag')` lists five `type` members and sets no condition on that parameter, so a
  client resolves two series without `pivot_legs` and four series with it for every source.

The history is a hand-built non-flat hourly series with five swings of 17-26 percent, so several
real corners exist in every mode. Its four price rows differ from each other and they reach their
own extremes on different bars: reporting another row than the requested one changes either a
corner price or a corner bar. On the reported consumer call the classic branch did not calculate at
all, because it unpacked one price row into two variables and raised
`ValueError: too many values to unpack (expected 2)` for `open`, `high`, `low` and `close`.

Every expected corner below is read off the fixture by hand as a swing extreme of the selected row,
separated from both neighbours by at least `delta`, with `depth` one and no reference taken from the
product. As a second witness that shares nothing with the classic branch, each row is also submitted
to the unchanged `high_low` path through a separate valid input whose four price columns all hold
that row: the two calculations must agree bar for bar, including the absence masks. A missing
exception alone is never treated as a numeric result here.
"""
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue

DELTA = 0.05
DEPTH = 1
PIVOT_LEGS = 10
PRICE_TYPES = ('high_low', 'open', 'high', 'low', 'close')
SINGLE_PRICE_TYPES = ('open', 'high', 'low', 'close')

# A 30-bar hourly history. Close walks up 100 -> 116, down to 91, up to 111, down to 86, up to 106
# and down to 81. Open is the previous close, so its turns sit one bar later. Bars 3, 13 and 23
# spike 6 above the body and bars 8, 18 and 28 dig 7 below it, which moves the extremes of the high
# and of the low row away from the extremes of the open and the close row.
MID = [100, 104, 108, 112, 116, 111, 106, 101, 96, 91,
       95, 99, 103, 107, 111, 106, 101, 96, 91, 86,
       90, 94, 98, 102, 106, 101, 96, 91, 86, 81]
SPIKE_UP = {3: 6.0, 13: 6.0, 23: 6.0}
SPIKE_DOWN = {8: 7.0, 18: 7.0, 28: 7.0}

LAST_BAR = len(MID) - 1

# A call that leaves pivot_legs out, as opposed to passing None explicitly.
OMITTED = 'omitted'

# Classic branch, end_points False: (bar, price, type), read off the history by hand. The high row
# peaks on its spikes, the low row peaks just before them, open and close turn one bar apart.
CLASSIC_CORNERS = {
    'high_low': {False: [(3, 118.0, 1), (8, 89.0, -1), (9, 97.0, 1), (10, 90.0, -1),
                         (13, 113.0, 1), (18, 84.0, -1), (19, 92.0, 1), (20, 85.0, -1),
                         (23, 108.0, 1), (28, 79.0, -1)]},
    'open': {False: [(5, 116.0, 1), (10, 91.0, -1), (15, 111.0, 1), (20, 86.0, -1),
                     (25, 106.0, 1)]},
    'high': {False: [(3, 118.0, 1), (10, 96.0, -1), (13, 113.0, 1), (20, 91.0, -1),
                     (23, 108.0, 1)]},
    'low': {False: [(4, 111.0, 1), (8, 89.0, -1), (14, 106.0, 1), (18, 84.0, -1),
                    (24, 101.0, 1)]},
    'close': {False: [(4, 116.0, 1), (9, 91.0, -1), (14, 111.0, 1), (19, 86.0, -1),
                      (24, 106.0, 1)]},
}

# Classic branch with end_points: the start is not trimmed and the tail gets its incomplete
# corners, so the list keeps the corner on bar 0 and the last turn of the selected row. The row's
# own minimum on bars 28 and 29 is why 'low' reports two corners at the end and the others one.
CLASSIC_CORNERS['high_low'][True] = [(0, 98.0, -1), (3, 118.0, 1), (8, 89.0, -1), (9, 97.0, 1),
                                     (10, 90.0, -1), (13, 113.0, 1), (18, 84.0, -1), (19, 92.0, 1),
                                     (20, 85.0, -1), (23, 108.0, 1), (28, 79.0, -1), (29, 87.0, 1)]
CLASSIC_CORNERS['open'][True] = [(0, 99.0, -1), (5, 116.0, 1), (10, 91.0, -1), (15, 111.0, 1),
                                 (20, 86.0, -1), (25, 106.0, 1), (29, 86.0, -1)]
CLASSIC_CORNERS['high'][True] = [(0, 101.0, -1), (3, 118.0, 1), (10, 96.0, -1), (13, 113.0, 1),
                                 (20, 91.0, -1), (23, 108.0, 1), (29, 87.0, -1)]
CLASSIC_CORNERS['low'][True] = [(0, 98.0, -1), (4, 111.0, 1), (8, 89.0, -1), (14, 106.0, 1),
                                (18, 84.0, -1), (24, 101.0, 1), (28, 79.0, -1), (29, 80.0, 1)]
CLASSIC_CORNERS['close'][True] = [(0, 100.0, -1), (4, 116.0, 1), (9, 91.0, -1), (14, 111.0, 1),
                                  (19, 86.0, -1), (24, 106.0, 1), (29, 81.0, -1)]

# Confirmed branch (pivot_legs set): a corner needs five bars on each side, so the turns close to
# the edges of this 30-bar history are not confirmed yet. depth and end_points take no part here.
CONFIRMED_CORNERS = {
    'high_low': [(8, 89.0, -1), (13, 113.0, 1), (18, 84.0, -1), (23, 108.0, 1)],
    'open': [(5, 116.0, 1), (10, 91.0, -1), (15, 111.0, 1), (20, 86.0, -1)],
    'high': [(10, 96.0, -1), (13, 113.0, 1), (20, 91.0, -1), (23, 108.0, 1)],
    'low': [(8, 89.0, -1), (14, 106.0, 1), (18, 84.0, -1), (24, 101.0, 1)],
    'close': [(9, 91.0, -1), (14, 111.0, 1), (19, 86.0, -1), (24, 106.0, 1)],
}

# The confirmed branch keeps each kind of corner in its own row: (bar, price) per row.
CONFIRMED_ROWS = {
    'high_low': {'pivot_highs': [(13, 113.0), (23, 108.0)], 'pivot_lows': [(8, 89.0), (18, 84.0)]},
    'open': {'pivot_highs': [(5, 116.0), (15, 111.0)], 'pivot_lows': [(10, 91.0), (20, 86.0)]},
    'high': {'pivot_highs': [(13, 113.0), (23, 108.0)], 'pivot_lows': [(10, 96.0), (20, 91.0)]},
    'low': {'pivot_highs': [(14, 106.0), (24, 101.0)], 'pivot_lows': [(8, 89.0), (18, 84.0)]},
    'close': {'pivot_highs': [(14, 111.0), (24, 106.0)], 'pivot_lows': [(9, 91.0), (19, 86.0)]},
}


def swing_history():
    n_bars = len(MID)
    close = np.array(MID, dtype=float)
    open_ = np.empty(n_bars, dtype=float)
    open_[0] = close[0] - 1.0
    open_[1:] = close[:-1]
    high = np.maximum(open_, close) + np.array([SPIKE_UP.get(bar, 1.0) for bar in range(n_bars)])
    low = np.minimum(open_, close) - np.array([SPIKE_DOWN.get(bar, 1.0) for bar in range(n_bars)])

    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + np.arange(n_bars) * np.timedelta64(60, 'm'),
        'open': open_, 'high': high, 'low': low, 'close': close, 'volume': np.full(n_bars, 25.0),
    })


def one_price_history(values):
    # A valid OHLCV table whose four price columns all hold the selected row.
    frame = swing_history()
    for column in ('open', 'high', 'low', 'close'):
        frame[column] = values

    return frame


def corners(out):
    pivots = np.asarray(out.data['pivots'], dtype=float)
    kinds = np.asarray(out.data['pivot_types'], dtype=int)
    bars = np.flatnonzero(kinds != 0)

    return [(int(bar), float(pivots[bar]), int(kinds[bar])) for bar in bars]


def occupied_bars(out):
    return np.flatnonzero(np.asarray(out.data['pivot_types'], dtype=int) != 0)


def promised_series(**overrides):
    # The series the catalog promises, resolved the way a form resolves when: defaults first.
    record = lti.metadata('ZigZag')
    values = {name: spec['default'] for name, spec in record['parameter_specs'].items()
              if 'default' in spec}
    values.update(overrides)

    def holds(condition):
        actual = values[condition['parameter']]
        if condition['op'] == 'is_null':
            return actual is None
        if condition['op'] == 'not_null':
            return actual is not None
        assert condition['op'] == 'gt', condition
        return actual > condition['value']

    return [entry['name'] for entry in record['output_series']
            if 'when' not in entry or holds(entry['when'])]


@pytest.fixture
def swing():
    return swing_history()


@pytest.fixture
def pool(swing):
    return lti.Indicators(swing, print_log=False)


def zigzag(pool, price_type, pivot_legs=OMITTED, end_points=False, depth=DEPTH):
    arguments = {'delta': DELTA, 'depth': depth, 'type': price_type, 'end_points': end_points}
    if pivot_legs is not OMITTED:
        arguments['pivot_legs'] = pivot_legs

    return pool.ZigZag(**arguments)


def classic_expected(price_type, end_points):
    return CLASSIC_CORNERS[price_type][end_points]


# --------------------------------------------------------------------- the fixture itself

def test_the_four_price_rows_are_distinguishable(swing):
    rows = {name: swing[name].to_numpy(dtype=float) for name in SINGLE_PRICE_TYPES}

    for index, first in enumerate(SINGLE_PRICE_TYPES):
        for second in SINGLE_PRICE_TYPES[index + 1:]:
            assert not np.array_equal(rows[first], rows[second]), (first, second)

    assert rows['high'].max() != rows['close'].max(), 'the high spike must move that corner'
    assert rows['low'].min() != rows['close'].min(), 'the low spike must move that corner'
    assert swing['time'].is_monotonic_increasing
    assert np.all(rows['high'] >= np.maximum(rows['open'], rows['close']))
    assert np.all(rows['low'] <= np.minimum(rows['open'], rows['close']))


# ------------------------------------------------- the reported consumer failure is gone

@pytest.mark.parametrize('price_type', SINGLE_PRICE_TYPES)
@pytest.mark.parametrize('pivot_legs', (OMITTED, None))
def test_classic_branch_calculates_every_single_price_source(pool, price_type, pivot_legs):
    out = zigzag(pool, price_type, pivot_legs=pivot_legs)

    assert out.series_names() == ['pivots', 'pivot_types']
    assert corners(out) == classic_expected(price_type, False)
    assert out.data['parameters'] == {'delta': DELTA, 'depth': DEPTH, 'type': price_type,
                                      'end_points': False, 'pivot_legs': None}


@pytest.mark.parametrize('price_type', PRICE_TYPES)
def test_classic_omitted_pivot_legs_is_the_same_call_as_none(pool, price_type):
    omitted = zigzag(pool, price_type, pivot_legs=OMITTED)
    explicit = zigzag(pool, price_type, pivot_legs=None)

    np.testing.assert_array_equal(omitted.pivots, explicit.pivots)
    np.testing.assert_array_equal(omitted.pivot_types, explicit.pivot_types)
    assert omitted.series_names() == explicit.series_names()
    assert omitted.data['parameters'] == explicit.data['parameters']


# ------------------------------------------------------------------ selected prices are used

@pytest.mark.parametrize('price_type', SINGLE_PRICE_TYPES)
@pytest.mark.parametrize('end_points', (False, True))
def test_classic_single_price_corners_are_the_hand_read_extremes(pool, swing, price_type,
                                                                end_points):
    out = zigzag(pool, price_type, end_points=end_points)
    row = swing[price_type].to_numpy(dtype=float)
    pivots = np.asarray(out.data['pivots'], dtype=float)
    kinds = np.asarray(out.data['pivot_types'], dtype=int)

    assert corners(out) == classic_expected(price_type, end_points)
    assert np.array_equal(np.isfinite(pivots), kinds != 0), 'a corner and its mask must agree'
    assert np.all(pivots[kinds != 0] == row[kinds != 0]), 'a corner carries the selected row'
    assert np.isnan(pivots[kinds == 0]).all(), 'a bar without a corner stays empty'
    assert set(kinds.tolist()) <= {-1, 0, 1}


@pytest.mark.parametrize('price_type', SINGLE_PRICE_TYPES)
@pytest.mark.parametrize('end_points', (False, True))
def test_classic_corners_alternate_and_are_segment_extremes(pool, swing, price_type, end_points):
    out = zigzag(pool, price_type, end_points=end_points)
    row = swing[price_type].to_numpy(dtype=float)
    kinds = np.asarray(out.data['pivot_types'], dtype=int)
    bars = [int(bar) for bar in occupied_bars(out)]
    assert len(bars) >= 4, 'the history must offer several real turns'

    assert all(kinds[bars[index]] != kinds[bars[index + 1]] for index in range(len(bars) - 1))

    for position, bar in enumerate(bars):
        left = bars[position - 1] if position else 0
        right = bars[position + 1] if position + 1 < len(bars) else LAST_BAR
        segment = row[left:right + 1]
        if kinds[bar] == 1:
            assert row[bar] == segment.max(), (price_type, bar)
        else:
            assert row[bar] == segment.min(), (price_type, bar)


@pytest.mark.parametrize('price_type', SINGLE_PRICE_TYPES)
def test_classic_confirmed_corners_reach_the_threshold(pool, swing, price_type):
    # Only the corners of the end_points=False call are confirmed turns; the incomplete corner on
    # the last bar is the one that may sit closer than delta.
    out = zigzag(pool, price_type, end_points=False)
    row = swing[price_type].to_numpy(dtype=float)
    bars = [int(bar) for bar in occupied_bars(out)]

    for left, right in zip(bars, bars[1:]):
        assert abs(row[right] - row[left]) / max(row[right], row[left]) >= DELTA, (left, right)


def test_classic_high_low_keeps_the_two_rows_apart(pool, swing):
    out = zigzag(pool, 'high_low')
    high = swing['high'].to_numpy(dtype=float)
    low = swing['low'].to_numpy(dtype=float)
    pivots = np.asarray(out.data['pivots'], dtype=float)
    kinds = np.asarray(out.data['pivot_types'], dtype=int)

    assert corners(out) == CLASSIC_CORNERS['high_low'][False]
    assert np.all(pivots[kinds == 1] == high[kinds == 1])
    assert np.all(pivots[kinds == -1] == low[kinds == -1])


@pytest.mark.parametrize('pivot_legs', (OMITTED, PIVOT_LEGS))
def test_each_source_selects_its_own_corners(pool, pivot_legs):
    expected = (dict(CONFIRMED_CORNERS) if pivot_legs is not OMITTED
                else {name: CLASSIC_CORNERS[name][False] for name in PRICE_TYPES})
    results = {name: corners(zigzag(pool, name, pivot_legs=pivot_legs)) for name in PRICE_TYPES}

    assert results == expected
    assert len({tuple(points) for points in results.values()}) == len(PRICE_TYPES), results


@pytest.mark.parametrize('price_type', SINGLE_PRICE_TYPES)
@pytest.mark.parametrize(('pivot_legs', 'end_points'),
                         [(OMITTED, False), (None, False), (OMITTED, True),
                          (PIVOT_LEGS, False), (PIVOT_LEGS, True)])
def test_a_different_source_would_change_the_answer(pool, swing, price_type, pivot_legs,
                                                    end_points):
    out = zigzag(pool, price_type, pivot_legs=pivot_legs, end_points=end_points)
    selected = swing[price_type].to_numpy(dtype=float)
    others = [swing[name].to_numpy(dtype=float) for name in SINGLE_PRICE_TYPES if name != price_type]
    bars = occupied_bars(out)
    assert len(bars) >= 3

    for bar in bars:
        assert any(row[bar] != selected[bar] for row in others), (price_type, bar)


# ------------------------------------------------------------- independent numeric witness

@pytest.mark.parametrize('price_type', SINGLE_PRICE_TYPES)
@pytest.mark.parametrize('pivot_legs', (OMITTED, PIVOT_LEGS))
def test_single_price_source_equals_high_low_on_a_one_price_history(swing, price_type, pivot_legs):
    direct = zigzag(lti.Indicators(swing, print_log=False), price_type, pivot_legs=pivot_legs)
    oracle = zigzag(lti.Indicators(one_price_history(swing[price_type].to_numpy(dtype=float)),
                                   print_log=False), 'high_low', pivot_legs=pivot_legs)

    np.testing.assert_array_equal(direct.time, oracle.time)
    np.testing.assert_array_equal(np.asarray(direct.data['pivots'], dtype=float),
                                  np.asarray(oracle.data['pivots'], dtype=float))
    np.testing.assert_array_equal(direct.pivot_types, oracle.pivot_types)
    assert direct.series_names() == oracle.series_names()
    assert corners(direct) == corners(oracle)
    if pivot_legs is not OMITTED:
        for row in ('pivot_highs', 'pivot_lows'):
            np.testing.assert_array_equal(direct.data[row], oracle.data[row])


@pytest.mark.parametrize('price_type', SINGLE_PRICE_TYPES)
def test_a_one_price_history_is_itself_a_valid_corner_source(swing, price_type):
    # The oracle input above must be a correct OHLCV table on its own: the corners of a history
    # whose four rows are equal are the extremes of that one row, as the classic path reports them.
    values = swing[price_type].to_numpy(dtype=float)
    frame = one_price_history(values)
    assert np.all(frame['high'].to_numpy(dtype=float) == values)
    assert np.all(frame['low'].to_numpy(dtype=float) == values)

    out = lti.Indicators(frame, print_log=False).ZigZag(delta=DELTA, depth=DEPTH)

    assert corners(out) == classic_expected(price_type, False)
    assert np.all(out.pivots[occupied_bars(out)] == values[occupied_bars(out)])


# ------------------------------------------------------------------- confirmed mode rows

@pytest.mark.parametrize('price_type', PRICE_TYPES)
def test_confirmed_mode_publishes_both_corner_rows(pool, swing, price_type):
    out = zigzag(pool, price_type, pivot_legs=PIVOT_LEGS)
    high_row = swing['high'].to_numpy(dtype=float) if price_type == 'high_low' \
        else swing[price_type].to_numpy(dtype=float)
    low_row = swing['low'].to_numpy(dtype=float) if price_type == 'high_low' \
        else swing[price_type].to_numpy(dtype=float)
    highs = np.asarray(out.data['pivot_highs'], dtype=float)
    lows = np.asarray(out.data['pivot_lows'], dtype=float)
    has_high = np.isfinite(highs)
    has_low = np.isfinite(lows)

    assert corners(out) == CONFIRMED_CORNERS[price_type]
    assert [(int(bar), float(highs[bar])) for bar in np.flatnonzero(has_high)] == \
        CONFIRMED_ROWS[price_type]['pivot_highs']
    assert [(int(bar), float(lows[bar])) for bar in np.flatnonzero(has_low)] == \
        CONFIRMED_ROWS[price_type]['pivot_lows']

    assert np.all(highs[has_high] == high_row[has_high]), 'an upper corner carries the selected row'
    assert np.all(lows[has_low] == low_row[has_low]), 'a lower corner carries the selected row'
    assert np.isnan(highs[~has_high]).all() and np.isnan(lows[~has_low]).all()

    pivots = np.asarray(out.data['pivots'], dtype=float)
    kinds = np.asarray(out.data['pivot_types'], dtype=int)
    assert not (has_high & has_low).any(), 'this history accepts one corner per bar'
    np.testing.assert_array_equal(pivots, np.where(has_low, lows, np.where(has_high, highs, np.nan)))
    np.testing.assert_array_equal(kinds,
                                  np.where(has_low, -1, np.where(has_high, 1, 0)).astype(np.int8))


@pytest.mark.parametrize('price_type', PRICE_TYPES)
@pytest.mark.parametrize('end_points', (False, True))
def test_confirmed_mode_ignores_depth_and_end_points(pool, price_type, end_points):
    out = zigzag(pool, price_type, pivot_legs=PIVOT_LEGS, end_points=end_points)
    wide = zigzag(pool, price_type, pivot_legs=PIVOT_LEGS, depth=4)

    assert corners(out) == CONFIRMED_CORNERS[price_type]
    assert corners(wide) == CONFIRMED_CORNERS[price_type]
    assert wide.parameters['depth'] == 4
    assert out.data['parameters'] == {'delta': DELTA, 'depth': DEPTH, 'type': price_type,
                                      'end_points': end_points, 'pivot_legs': PIVOT_LEGS}


# --------------------------------------------------------------------- time and both ends

@pytest.mark.parametrize('price_type', PRICE_TYPES)
@pytest.mark.parametrize('pivot_legs', (OMITTED, PIVOT_LEGS))
def test_result_carries_the_source_time_axis(pool, swing, price_type, pivot_legs):
    out = zigzag(pool, price_type, pivot_legs=pivot_legs)
    expected = swing['time'].to_numpy(dtype='datetime64[ms]')

    assert np.array_equal(out.time, expected)
    assert out.time.dtype == np.dtype('datetime64[ms]')
    assert len(out) == len(swing)
    assert len(occupied_bars(out)) >= 3


@pytest.mark.parametrize('price_type', PRICE_TYPES)
def test_classic_end_points_marks_both_ends(pool, price_type):
    off = zigzag(pool, price_type, end_points=False)
    on = zigzag(pool, price_type, end_points=True)

    assert off.pivot_types[0] == 0, 'the trimmed start keeps no corner'
    assert off.pivot_types[-1] == 0, 'an unconfirmed tail keeps no corner'
    assert on.pivot_types[0] != 0 and on.pivot_types[-1] != 0

    assert corners(off) == CLASSIC_CORNERS[price_type][False]
    assert corners(on) == CLASSIC_CORNERS[price_type][True]


# ----------------------------------------------------------------- catalog forecast matrix

@pytest.mark.parametrize('price_type', PRICE_TYPES)
@pytest.mark.parametrize('pivot_legs', (OMITTED, None, PIVOT_LEGS))
def test_matrix_of_five_sources_two_modes_matches_the_when_forecast(pool, price_type, pivot_legs):
    out = zigzag(pool, price_type, pivot_legs=pivot_legs)
    overrides = {} if pivot_legs is OMITTED else {'pivot_legs': pivot_legs}
    promised = promised_series(**overrides)

    assert out.series_names() == promised
    assert list(out.drawing_metadata()['series']) == promised

    if pivot_legs is OMITTED or pivot_legs is None:
        assert promised == ['pivots', 'pivot_types']
        assert 'pivot_highs' not in out.data and 'pivot_lows' not in out.data
        assert not [layer for layer in out.drawing_metadata()['layers']
                    if layer['kind'] == 'line' and 'high' in layer]
    else:
        assert promised == ['pivots', 'pivot_types', 'pivot_highs', 'pivot_lows']
        line = [layer for layer in out.drawing_metadata()['layers'] if layer['kind'] == 'line'][0]
        assert line == {'kind': 'line', 'id': 'zigzag', 'high': 'pivot_highs', 'low': 'pivot_lows'}


def test_type_enum_has_no_condition_and_offers_all_five_sources():
    spec = lti.metadata('ZigZag')['parameter_specs']['type']

    assert spec['enum'] == ['high_low', 'open', 'high', 'low', 'close']
    assert spec['default'] == 'high_low'
    assert 'when' not in spec, 'type applies in both modes, so no condition may restrict it'


def test_default_type_is_high_low(pool):
    default = pool.ZigZag(delta=DELTA)
    explicit = pool.ZigZag(delta=DELTA, type='high_low')

    np.testing.assert_array_equal(default.pivots, explicit.pivots)
    np.testing.assert_array_equal(default.pivot_types, explicit.pivot_types)
    assert default.data['parameters'] == explicit.data['parameters']
    assert corners(default) == corners(explicit) == CLASSIC_CORNERS['high_low'][False]


# ------------------------------------------------------------------------ kept diagnostics

@pytest.mark.parametrize(('price_type', 'pivot_legs'),
                         [('volume', OMITTED), ('volume', PIVOT_LEGS), ('nope', None),
                          ('', OMITTED), ('High_Low', PIVOT_LEGS)])
def test_unknown_type_is_still_rejected(pool, price_type, pivot_legs):
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        zigzag(pool, price_type, pivot_legs=pivot_legs)

    assert f'type = {price_type}' in str(error.value)


@pytest.mark.parametrize('price_type', PRICE_TYPES)
@pytest.mark.parametrize('pivot_legs', (1, 0, -3, True, np.bool_(True), 'ten',
                                        np.array([PIVOT_LEGS]), np.timedelta64(10, 'm')))
def test_bad_pivot_legs_is_still_rejected_for_every_source(pool, price_type, pivot_legs):
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.ZigZag(delta=DELTA, type=price_type, pivot_legs=pivot_legs)


def test_numpy_integer_pivot_legs_is_the_same_call(pool):
    native = zigzag(pool, 'close', pivot_legs=PIVOT_LEGS)
    numpy_value = pool.ZigZag(delta=DELTA, depth=DEPTH, type='close',
                              pivot_legs=np.int64(PIVOT_LEGS))

    np.testing.assert_array_equal(native.pivots, numpy_value.pivots)
    assert numpy_value.data['parameters']['pivot_legs'] == PIVOT_LEGS
    assert type(numpy_value.data['parameters']['pivot_legs']) is int
