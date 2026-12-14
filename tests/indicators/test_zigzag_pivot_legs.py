"""Independent TASK-051 ZigZag `pivot_legs` checks, written from the approved contract only.

Observation source (contract `testRequirements`, never the implementation): the Pine Logs export
received from the user on 2026-11-22 — TradingView/ZigZag/9 with `projectionPivots=false` and
`allowZigZagOnOneBar=true`, produced by the pinned Pine v6 script
`docs/tasks/zigzag-reference.pine` (git blob of commit 699156cd9c45e02afb9e61d4f85899e78226636e).
The expanded CSV is carried byte-for-byte in `tests/indicators/fixtures/zigzag-reference.csv`
(sha256 4d0b309be6d9fc5c7e6d8292c2510b1a5f08fef2ecec1ea05f10ed902e933957, 131165 bytes) and is
authoritative for all 999 closed hourly UTC bars and both profiles (legs/delta = 2/0.005 and
10/0.05). Ordinary pytest runs read the fixture from this checkout.

Expected numbers come from three independent sources, all defined in this file:

* the frozen contract vectors and acceptance examples (verbatim numbers from TASK-051.json and
  `docs/tasks/zigzag-pivot-legs.md`);
* an autonomous pure-Python scalar state machine (`zigzag_states`) implementing the contract's
  TradingView/ZigZag/9 event order: window k = max(2, pivot_legs // 2), a candidate needs k bars
  on the left and is confirmed only after k bars on the right; a high is strictly above the k
  previous highs and >= the k following highs (lows mirrored); on a bar the high candidate is
  processed before the low candidate; the first confirmed point is kept; an opposite point is
  accepted when (q - p) / abs(p) reaches +delta (up) or -delta (down) from the last accepted
  price; a strictly stronger same-type point replaces the last point; there is no depth filter,
  no realtime projection and no Auto Fib;
* the snapshot chain reconstructed from the CSV alone: the count never decreases and every
  change is visible in the count plus the last two points, so the full accepted-point list of
  every prefix can be recovered from the sequence of snapshots (append 1/2 points on growth,
  in-place replacement when only the last point moves).

The oracle shares nothing with `ZigZag.py`: no production helper is imported as an expected
value. On the accepted base 0065deb the product does not know `pivot_legs` yet, so every
product-mode node here is RED with `TypeError: ... unexpected keyword argument 'pivot_legs'`
(the missing argument is the explainable reason), while the fixture, oracle, snapshot-chain,
legacy-regression and catalog controls are GREEN. This split is recorded in the task evidence
(TASK-051-independent-tests-20261122). The product SHA of the new mode arrives later; these
expectations must then hold unchanged.
"""
import csv
import functools
import hashlib
import json
import math
from pathlib import Path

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

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'zigzag-reference.csv'
FIXTURE_SHA256 = '4d0b309be6d9fc5c7e6d8292c2510b1a5f08fef2ecec1ea05f10ed902e933957'
FIXTURE_BYTES = 131165
HEADER = ('time_ms,open,high,low,close,ref_bar,ref_closed,ref_volume,L2_count,L2_prev_bar,'
          'L2_prev_type,L2_prev_price,L2_last_bar,L2_last_type,L2_last_price,L10_count,'
          'L10_prev_bar,L10_prev_type,L10_prev_price,L10_last_bar,L10_last_type,L10_last_price')
BARS = 999
FIRST_BAR_MS = 1791738000000   # 2026-10-11 17:00 UTC, candle opening time
LAST_BAR_MS = 1795330800000    # 2026-11-22 07:00 UTC

PROFILES = ({'legs': 2, 'delta': 0.005, 'tag': 'L2', 'k': 2},
            {'legs': 10, 'delta': 0.05, 'tag': 'L10', 'k': 5})
PROFILE_IDS = ['legs=2/delta=0.005', 'legs=10/delta=0.05']

SYMBOL = 'zigzag/pivot-legs'
HOUR = np.timedelta64(1, 'h')
START = np.datetime64('2024-01-01T00:00:00', 'ms')


# --------------------------------------------------------------------------- fixture reading

@functools.lru_cache(maxsize=1)
def reference():
    raw = FIXTURE.read_bytes()
    lines = raw.decode('ascii').splitlines(keepends=True)
    assert lines[0].rstrip('\r\n') == HEADER
    reader = csv.DictReader((line.rstrip('\r\n') for line in lines))
    rows = list(reader)
    assert len(rows) == BARS
    return raw, rows


def ref_float(row, name):
    return math.nan if row[name] == '' else float(row[name])


def ref_int(row, name):
    return None if row[name] == '' else int(row[name])


@functools.lru_cache(maxsize=1)
def csv_frame():
    _, rows = reference()
    return pd.DataFrame({
        'time': pd.to_datetime(np.array([int(r['time_ms']) for r in rows], dtype='int64'),
                               unit='ms'),
        'open': [float(r['open']) for r in rows],
        'high': [float(r['high']) for r in rows],
        'low': [float(r['low']) for r in rows],
        'close': [float(r['close']) for r in rows],
        'volume': [float(r['ref_volume']) for r in rows],
    })


def csv_columns():
    frame = csv_frame()
    return frame['high'].to_numpy(dtype=np.float64), frame['low'].to_numpy(dtype=np.float64)


def csv_snapshot(row, tag):
    """(count, prev, last) of one Pine row; a point is (bar, type, price) or None."""
    prev = last = None
    if ref_int(row, f'{tag}_prev_bar') is not None:
        prev = (ref_int(row, f'{tag}_prev_bar'), ref_int(row, f'{tag}_prev_type'),
                ref_float(row, f'{tag}_prev_price'))
    if ref_int(row, f'{tag}_last_bar') is not None:
        last = (ref_int(row, f'{tag}_last_bar'), ref_int(row, f'{tag}_last_type'),
                ref_float(row, f'{tag}_last_price'))
    return ref_int(row, f'{tag}_count'), prev, last


# ------------------------------------------------------- independent scalar state-machine oracle

def accept_point(pivots, point, delta):
    """One TradingView/ZigZag/9 confirmation event, contract wording only (no depth filter)."""
    if not pivots:
        pivots.append(point)
        return
    _, last_type, last_price = pivots[-1]
    _, point_type, point_price = point
    if point_type == last_type:
        stronger = point_price > last_price if point_type > 0 else point_price < last_price
        if stronger:
            pivots[-1] = point
        return
    fraction = (point_price - last_price) / abs(last_price)
    if point_type > 0 and fraction >= delta:
        pivots.append(point)
    elif point_type < 0 and fraction <= -delta:
        pivots.append(point)


def zigzag_states(high, low, k, delta):
    """Accepted-point list after every closed bar; per-prefix states, lookahead impossible.

    The candidate confirmed at bar `bar` sits at `bar - k`; it needs k bars on the left, so only
    indexes >= k can ever be confirmed. The high side is strictly above the k previous highs and
    >= the k following highs; the low side mirrors it; the high candidate is processed first.
    """
    high = [float(v) for v in high]
    low = [float(v) for v in low]
    pivots = []
    per_bar = []
    for bar in range(len(high)):
        j = bar - k
        if j >= k:
            peak = high[j]
            if (all(peak > high[j - t] for t in range(1, k + 1))
                    and all(peak >= high[j + t] for t in range(1, k + 1))):
                accept_point(pivots, (j, 1, peak), delta)
            bottom = low[j]
            if (all(bottom < low[j - t] for t in range(1, k + 1))
                    and all(bottom <= low[j + t] for t in range(1, k + 1))):
                accept_point(pivots, (j, -1, bottom), delta)
        per_bar.append(list(pivots))
    return per_bar


def rows_from_state(state, size):
    """Contract row table: both price rows and the compatible pivots/pivot_types mapping."""
    highs = [math.nan] * size
    lows = [math.nan] * size
    for bar, point_type, price in state:
        (highs if point_type > 0 else lows)[bar] = price
    pivots = [math.nan] * size
    pivot_types = [0] * size
    for index in range(size):
        has_high, has_low = not math.isnan(highs[index]), not math.isnan(lows[index])
        if has_high and has_low:
            pivots[index], pivot_types[index] = lows[index], -1
        elif has_high:
            pivots[index], pivot_types[index] = highs[index], 1
        elif has_low:
            pivots[index], pivot_types[index] = lows[index], -1
    return highs, lows, pivots, pivot_types


def chain_states(rows, tag):
    """Full accepted-point lists recovered from the CSV snapshot sequence alone.

    Count growth of 1 appends the new last point; a growth of 2 (a double bar) appends prev and
    last in acceptance order (high then low); an unchanged count with a moved last point is an
    in-place replacement. Anything else violates the contract event model.
    """
    state = []
    per_bar = []
    for row in rows:
        count, prev, last = csv_snapshot(row, tag)
        assert (prev is not None) == (count >= 2), (tag, row['ref_bar'], count, prev, last)
        assert (last is not None) == (count >= 1), (tag, row['ref_bar'])
        if count > len(state):
            added = count - len(state)
            assert 1 <= added <= 2, (tag, row['ref_bar'], len(state), count)
            if added == 2:
                state += [prev, last]
            else:
                assert prev is None or prev == state[-1], (tag, row['ref_bar'])
                state.append(last)
        elif count == len(state):
            if count and last is not None and state[-1] != last:
                state[-1] = last
        else:
            raise AssertionError(f'{tag}: count decreased at row {row["ref_bar"]}')
        assert len(state) == count, (tag, row['ref_bar'])
        if count >= 1:
            assert state[-1] == last, (tag, row['ref_bar'])
        if count >= 2:
            assert state[-2] == prev, (tag, row['ref_bar'])
        per_bar.append(list(state))
    return per_bar


def points_from_product(out):
    """Accepted points of a product result in time order, high before low on one bar."""
    highs = np.asarray(out.pivot_highs)
    lows = np.asarray(out.pivot_lows)
    points = []
    for index in range(len(highs)):
        if not math.isnan(float(highs[index])):
            points.append((index, 1, float(highs[index])))
        if not math.isnan(float(lows[index])):
            points.append((index, -1, float(lows[index])))
    return points


# ------------------------------------------------------------------------- manual OHLC builders

def manual_frame(highs, lows, start=START, open_fraction=0.25, close_fraction=0.75):
    """Valid OHLC bars with open/close inside each high-low range, volume 7, hourly grid."""
    highs = np.asarray(highs, dtype=np.float64)
    lows = np.asarray(lows, dtype=np.float64)
    span = highs - lows
    return pd.DataFrame({
        'time': start + HOUR * np.arange(len(highs)),
        'open': lows + open_fraction * span,
        'high': highs,
        'low': lows,
        'close': lows + close_fraction * span,
        'volume': np.full(len(highs), 7.0),
    })


_POOLS: list = []  # keep offline pools alive: IndicatorData holds the pool only by weakref


@pytest.fixture(autouse=True)
def _pool_owners():
    """Release every pool run_new registered once the node that used it is done."""
    _POOLS.clear()
    yield
    _POOLS.clear()


def run_new(frame, size, **params):
    """Public offline call over exactly the first `size` bars (no future bar can leak in)."""
    pool = Indicators(frame.iloc[:size], print_log=False)
    _POOLS.append(pool)  # out.plot()/source_ohlcv() need a live pool later in the node
    return pool.ZigZag(**params)


def assert_rows_match_product(out, state, size):
    highs, lows, pivots, pivot_types = rows_from_state(state, size)
    np.testing.assert_array_equal(np.asarray(out.pivot_highs), np.asarray(highs))
    np.testing.assert_array_equal(np.asarray(out.pivot_lows), np.asarray(lows))
    np.testing.assert_array_equal(np.asarray(out.pivots), np.asarray(pivots))
    np.testing.assert_array_equal(np.asarray(out.pivot_types),
                                  np.asarray(pivot_types, dtype=np.int8))


# ---------------------------------------------------------------- frozen expectations (contract)

EX1_BASE = [111., 112., 113., 114., 115., 120., 118., 115., 112., 108., 105., 100., 101., 102.,
            103., 104., 105., 106., 107., 108., 109., 110.]
EX1_TAIL = [109.9, 109.8, 109.7, 109.6, 109.5]

# acceptance example 2/5: bars 0..4 of the contract, then (103,85),(102,95),(101,96)
EX2_HIGH = [102., 103., 110., 105., 104.]
EX2_LOW = [100., 99., 90., 98., 97.]
EX5_HIGH = EX2_HIGH + [103., 102., 101.]
EX5_LOW = EX2_LOW + [85., 95., 96.]

# C1 window probe: one tent, peak at index 10; the point must first appear at prefix 10+k+1
C1_HIGH = [100. + i for i in range(11)] + [109. - i for i in range(9)]
C1_LOW = [h - 10.0 for h in C1_HIGH]
C1_APPEARANCE = {2: 13, 3: 13, 4: 13, 5: 13, 6: 14, 10: 16}

# C2 up-threshold after a low pivot at (2,-1,100.0): an exact +5% lands at (6,1,105.0)
C2_HIGH = [102., 101., 100.5, 101., 102., 101., 105., 104., 103., 102., 101.]
C2_LOW = [104., 103., 100., 101., 102., 103., 104., 103., 102., 101., 100.]
C2_STATES = {5: [(2, -1, 100.0)], 9: [(2, -1, 100.0), (6, 1, 105.0)],
             11: [(2, -1, 100.0), (6, 1, 105.0)]}
C2b_HIGH = list(C2_HIGH)
C2b_HIGH[6] = 104.99  # just below the +delta threshold: never accepted
C2b_STATES = {5: [(2, -1, 100.0)], 9: [(2, -1, 100.0)], 11: [(2, -1, 100.0)]}

# M down-threshold after a high pivot at (2,1,100.0): an exact -5% lands at (6,-1,95.0)
M1_HIGH = [98., 99., 100., 99., 98., 99., 95., 96., 97., 98., 99.]
M1_LOW = [96., 97., 97.5, 97., 96., 95.5, 95., 95.5, 96., 97., 98.]
M1_STATES = {5: [(2, 1, 100.0)], 9: [(2, 1, 100.0), (6, -1, 95.0)],
             11: [(2, 1, 100.0), (6, -1, 95.0)]}
M2_LOW = list(M1_LOW)
M2_LOW[6] = 95.01  # only -4.99%: rejected
M2_STATES = {5: [(2, 1, 100.0)], 9: [(2, 1, 100.0)], 11: [(2, 1, 100.0)]}

# plateaus: an equal high on the right side survives (>=), an equal high inside the left
# window makes the RIGHT one of the tied pair the candidate (the left side is strict)
P1_HIGH = [100., 101., 102., 103., 110., 110., 109., 108., 107., 106.]
P1_STATES = {6: [], 7: [(4, 1, 110.0)], 9: [(4, 1, 110.0)]}
P2_HIGH = [100., 101., 102., 110., 110., 109., 108., 107., 106., 105.]
P2_STATES = {5: [], 6: [(3, 1, 110.0)], 9: [(3, 1, 110.0)]}

# replacement: low first, then an accepted high, a weaker high ignored, a stronger replaces
R1_HIGH = [101., 100.5, 100., 100.5, 101., 102., 103., 102.5, 102., 101.5, 102.4, 101., 100.,
           101., 103., 107., 106., 105., 104.]
R1_LOW = [99., 98., 95., 96., 97., 98., 97., 98., 99., 100., 100.5, 100., 99., 98.5, 103., 98.,
          97.5, 97., 96.5]
R1_STATES = {5: [(2, -1, 95.0)], 9: [(2, -1, 95.0), (6, 1, 103.0)],
             13: [(2, -1, 95.0), (6, 1, 103.0)], 18: [(2, -1, 95.0), (15, 1, 107.0)]}

# one wide bar: the high is processed first; its low follows only if that move passes delta
D1_HIGH = [101., 100.5, 100., 100.5, 101., 102., 110., 109., 108., 107., 106.]
D1_LOW = [99., 98., 95., 96., 97., 98., 95., 96., 97., 96., 95.]
D1_STATES = {5: [(2, -1, 95.0)], 9: [(2, -1, 95.0), (6, 1, 110.0), (6, -1, 95.0)]}
D2_LOW = [99., 98., 95., 96., 107., 107., 106.4, 106.8, 107.2, 107., 106.8]
D2_STATES = {5: [(2, -1, 95.0)], 9: [(2, -1, 95.0), (6, 1, 110.0)], 11: [(2, -1, 95.0),
                                                                         (6, 1, 110.0)]}

# a history shorter than 2k+1 can never confirm anything for legs=10
SHORT_HIGH = [101., 100., 102., 103., 99., 104., 98., 105.]
SHORT_LOW = [99., 97., 100., 101., 96., 102., 95., 103.]


# --------------------------------------------------------------------------- legacy pins (base)

# captured from the accepted base 0065deb with this exact fixture frame before any change;
# sha256 over pivots.tobytes() + pivot_types.tobytes() (bit-exact legacy regression control)
LEGACY_SHA256 = {
    'defaults': '3ea364c4ea056ce993930e474386a34f6faf119250a96cc5e0e68670712ab649',
    'd05_h10': '588bf4b7e47f48a0bafd724bcd291606756080e28dc989920b5cbd4b3573cabc',
    'd05_h10_endpoints': '089f957983fd28a719f41fcb25989870b31f9f541ef3044563b230cc5d36a444',
}
LEGACY_DEFAULT_OUTPUT_SERIES = [
    {'name': 'pivots', 'type': 'price', 'range': None},
    {'name': 'pivot_types', 'type': 'none', 'range': {'min': -1, 'max': 1}},
]
LEGACY_DEFAULT_METADATA_SERIES = {
    'pivots': {'rank': 1, 'unit': 'price', 'scale': 'price', 'range': None},
    'pivot_types': {'rank': 1, 'unit': None, 'scale': None, 'range': [-1, 1]},
}
LEGACY_DEFAULT_LAYERS = [{'kind': 'line', 'field': 'pivots', 'connect_gaps': True}]
BASE_CATALOG = frozenset([
    'AC', 'ADL', 'ADX', 'ATR', 'Aroon', 'Awesome', 'BBTrend', 'BBW', 'BollingerBands', 'CCI',
    'CHOP', 'CMF', 'Chandelier', 'DonchianChannels', 'EMA', 'FibonacciRetracement', 'HV',
    'Ichimoku', 'Keltner', 'MA',
    'MACD', 'MFI', 'MOM', 'OBV', 'OHLCV', 'OHLCVM', 'PPO', 'ParabolicSAR', 'PivotPoints', 'ROC', 'RSI', 'SMA',
    'StdDev', 'StochRSI', 'Stochastic', 'Supertrend', 'TEMA', 'TRIX', 'UO', 'VWAP', 'VWMA', 'VolumeClusters',
    'VolumeOsc', 'WMA', 'WilliamsR', 'ZigZag',
])


def arrays_sha256(out):
    return hashlib.sha256(np.asarray(out.pivots).tobytes()
                          + np.asarray(out.pivot_types).tobytes()).hexdigest()


# ============================================================================ fixture controls

def test_fixture_bytes_match_pinned_sha256():
    raw = FIXTURE.read_bytes()
    assert len(raw) == FIXTURE_BYTES
    assert hashlib.sha256(raw).hexdigest() == FIXTURE_SHA256
    assert raw.startswith(b'time_ms,open,high,low,close,ref_bar,')


def test_fixture_header_and_999_closed_utc_bars():
    raw, rows = reference()
    assert raw.decode('ascii').splitlines()[0] == HEADER
    assert len(rows) == BARS
    times = [int(r['time_ms']) for r in rows]
    assert times[0] == FIRST_BAR_MS
    assert times[-1] == LAST_BAR_MS
    assert all(b - a == 3600000 for a, b in zip(times, times[1:])), 'hourly UTC continuity broken'
    # the outer Pine Logs Date dates the message block, not the candle: only time_ms is a bar time
    assert all(int(r['ref_bar']) == index for index, r in enumerate(rows))
    assert all(r['ref_closed'] == '1' for r in rows), 'every exported bar is closed'


def test_fixture_bar_fields_are_valid_ohlcv():
    _, rows = reference()
    for index, row in enumerate(rows):
        open_, high, low, close, volume = (float(row[name]) for name in
                                           ('open', 'high', 'low', 'close', 'ref_volume'))
        assert low <= min(open_, close) <= max(open_, close) <= high, index
        assert low > 0 and volume > 0 and math.isfinite(high), index


def test_oracle_final_counts_and_double_bar_confirmation_anchors():
    high, low = csv_columns()
    fast = zigzag_states(high, low, 2, 0.005)
    standard = zigzag_states(high, low, 5, 0.05)
    assert len(fast[-1]) == 183, 'the legs=2 profile must finish with 183 accepted points'
    assert len(standard[-1]) == 9, 'the legs=10 profile must finish with 9 accepted points'
    for double_bar, confirm_bar in ((8, 10), (148, 150), (285, 287)):
        # the double bar is written when its k=2 right bars (confirm_bar-1, confirm_bar) close
        assert not any(bar == double_bar for bar, _, _ in fast[confirm_bar - 1]), \
            (double_bar, confirm_bar)
        tail = fast[confirm_bar][-2:]
        assert [point[0] for point in tail] == [double_bar, double_bar], tail
        assert [point[1] for point in tail] == [1, -1], 'acceptance order must be high, then low'


# ======================================================================= oracle + chain controls

def _oracle_matches_csv(profile):
    high, low = csv_columns()
    _, rows = reference()
    states = zigzag_states(high, low, profile['k'], profile['delta'])
    problems = []
    for index, row in enumerate(rows):
        count, prev, last = csv_snapshot(row, profile['tag'])
        state = states[index]
        tail = state[-2:] if len(state) >= 2 else state[-1:]
        want = [point for point in (prev, last) if point is not None]
        if len(state) != count or [tuple(p) for p in tail] != [tuple(p) for p in want]:
            problems.append((index, count, len(state), want, tail))
    assert not problems, f'{profile["tag"]}: {len(problems)} rows differ, first: {problems[:3]}'


def test_oracle_reproduces_pinned_snapshots_l2():
    _oracle_matches_csv(PROFILES[0])


def test_oracle_reproduces_pinned_snapshots_l10():
    _oracle_matches_csv(PROFILES[1])


def _chain_matches_oracle(profile):
    _, rows = reference()
    high, low = csv_columns()
    chain = chain_states(rows, profile['tag'])
    states = zigzag_states(high, low, profile['k'], profile['delta'])
    problems = [(index, want, got) for index, (want, got) in enumerate(zip(chain, states))
                if want != got]
    assert not problems, \
        f'{profile["tag"]}: chain/oracle differ at {len(problems)} bars: {problems[:3]}'


def test_chain_reconstruction_from_snapshots_matches_oracle_l2():
    _chain_matches_oracle(PROFILES[0])


def test_chain_reconstruction_from_snapshots_matches_oracle_l10():
    _chain_matches_oracle(PROFILES[1])


def test_reference_rules_discriminate_mutated_oracles():
    """Self-controls: each single-rule mutation must visibly contradict the pinned CSV.

    These keep the oracle honest about the contract wording: confirmation after k right bars,
    the strict left / non-strict right comparison sides and the delta sign convention are each
    pinned by the saved Pine observations, not by assumption.
    """
    high = [float(v) for v in csv_columns()[0]]
    low = [float(v) for v in csv_columns()[1]]
    _, rows = reference()
    truth = zigzag_states(high, low, 2, 0.005)
    count, prev, last = csv_snapshot(rows[10], 'L2')
    assert count == 3 and [t for _, t, _ in truth[10][-2:]] == [1, -1], 'pinned bar 10 is a double'

    def differs(states):
        # a mutation is rejected when it cannot reproduce the export on ANY prefix
        return states != truth

    # confirmed one bar too early: only k-1=1 bar checked on the right
    pivots, early = [], []
    for bar in range(len(high)):
        j = bar - 1
        if j >= 2:
            peak = high[j]
            if (all(peak > high[j - t] for t in (1, 2))
                    and all(peak >= high[j + t] for t in (1,))):
                accept_point(pivots, (j, 1, peak), 0.005)
            bottom = low[j]
            if (all(bottom < low[j - t] for t in (1, 2))
                    and all(bottom <= low[j + t] for t in (1,))):
                accept_point(pivots, (j, -1, bottom), 0.005)
        early.append(list(pivots))
    assert differs(early), 'a k-1 confirmation window must not reproduce the export'

    # strict on the right side instead of >= (plateaus would not survive)
    pivots, mutated = [], []
    for bar in range(len(high)):
        j = bar - 2
        if j >= 2:
            peak = high[j]
            if (all(peak > high[j - t] for t in (1, 2))
                    and all(peak > high[j + t] for t in (1, 2))):
                accept_point(pivots, (j, 1, peak), 0.005)
            bottom = low[j]
            if (all(bottom < low[j - t] for t in (1, 2))
                    and all(bottom < low[j + t] for t in (1, 2))):
                accept_point(pivots, (j, -1, bottom), 0.005)
        mutated.append(list(pivots))
    assert differs(mutated), 'a strict right side must not reproduce the export'

    # delta compared against the wrong sign for opposite points
    pivots, swapped = [], []
    for bar in range(len(high)):
        j = bar - 2
        if j >= 2:
            for point_type, series in ((1, high), (-1, low)):
                price = series[j]
                if point_type > 0:
                    ok = (all(price > high[j - t] for t in (1, 2))
                          and all(price >= high[j + t] for t in (1, 2)))
                else:
                    ok = (all(price < low[j - t] for t in (1, 2))
                          and all(price <= low[j + t] for t in (1, 2)))
                if not ok:
                    continue
                if not pivots:
                    pivots.append((j, point_type, price))
                    continue
                _, last_type, last_price = pivots[-1]
                fraction = (price - last_price) / abs(last_price)
                if last_type == point_type:
                    stronger = price > last_price if point_type > 0 else price < last_price
                    if stronger:
                        pivots[-1] = (j, point_type, price)
                elif point_type > 0 and fraction <= -0.005:   # flipped thresholds
                    pivots.append((j, point_type, price))
                elif point_type < 0 and fraction >= 0.005:
                    pivots.append((j, point_type, price))
        swapped.append(list(pivots))
    assert differs(swapped), 'a flipped delta direction must not reproduce the export'


# ========================================================================= legacy (base GREEN)

def test_legacy_calls_keep_rows_types_and_parameters():
    frame = csv_frame()
    for end_points in (False, True):
        for depth in (1, 2, 10):
            pool = Indicators(frame, print_log=False)
            out = pool.ZigZag(delta=0.05, depth=depth, end_points=end_points)
            assert sorted(out.data_keys()) == ['pivot_types', 'pivots', 'time']
            assert np.asarray(out.pivots).dtype == np.dtype('float64')
            assert np.asarray(out.pivot_types).dtype == np.dtype('int8')
            assert np.array_equal(np.asarray(out.time),
                                  frame['time'].to_numpy('datetime64[ms]'))
            assert dict(out.data['parameters']) == {'delta': 0.05, 'depth': depth, 'type': 'high_low',
                                                    'end_points': end_points, 'pivot_legs': None}
            assert out.name == 'ZigZag'


def test_legacy_bit_exact_regression_hashes_on_reference_data():
    pool = Indicators(csv_frame(), print_log=False)
    assert arrays_sha256(pool.ZigZag()) == LEGACY_SHA256['defaults']
    assert arrays_sha256(pool.ZigZag(delta=0.05, depth=10)) == LEGACY_SHA256['d05_h10']
    assert arrays_sha256(pool.ZigZag(delta=0.05, depth=10,
                                     end_points=True)) == LEGACY_SHA256['d05_h10_endpoints']


def test_legacy_declaration_and_output_series_are_unchanged():
    out = Indicators(csv_frame(), print_log=False).ZigZag()
    assert list(out.data['output_series']) == LEGACY_DEFAULT_OUTPUT_SERIES
    metadata = out.drawing_metadata()
    assert metadata['schema_version'] == 1
    assert metadata['series'] == LEGACY_DEFAULT_METADATA_SERIES
    assert metadata['layers'] == LEGACY_DEFAULT_LAYERS


def test_legacy_plot_unchanged():
    pool = Indicators(csv_frame(), print_log=False)  # the owner must outlive the drawn figure
    out = pool.ZigZag()
    try:
        figure = out.plot()
        lines = [line for axis in figure.axes for line in axis.get_lines()]
        pivots_line = [line for line in lines if line.get_label() == 'pivots']
        assert len(pivots_line) == 1
        ydata = np.asarray(pivots_line[0].get_ydata(), dtype=np.float64)
        assert np.isfinite(ydata).sum() == int(np.isfinite(np.asarray(out.pivots)).sum())
    finally:
        plt.close('all')


def test_legacy_example1_depth_keeps_100_then_marks_110():
    values = EX1_BASE + EX1_TAIL
    out = Indicators(manual_frame(values, values), print_log=False).ZigZag(delta=0.05, depth=10)
    types = np.asarray(out.pivot_types)
    last = int(np.nonzero(types)[0][-1])
    assert (last, float(out.pivots[last])) == (11, 100.0), 'old depth=10 keeps the point 100'

    continued = Indicators(manual_frame(EX1_BASE + [104.0], EX1_BASE + [104.0]),
                           print_log=False).ZigZag(delta=0.05, depth=10)
    types = np.asarray(continued.pivot_types)
    assert types[21] == 1 and float(continued.pivots[21]) == 110.0, \
        'old mode already marks 110 after one continuation bar'


def test_indicator_catalog_has_no_new_names():
    names = set(lti.indicators_set.indicators_list())
    assert names == BASE_CATALOG, sorted(names.symmetric_difference(BASE_CATALOG))


# ============================================================ new mode: validation and shapes

BAD_PIVOT_LEGS = [
    pytest.param(True, id='bool-True'),
    pytest.param(False, id='bool-False'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(1, id='int-1'),
    pytest.param(0, id='int-0'),
    pytest.param(-5, id='negative'),
    pytest.param(2.0, id='float-2.0'),
    pytest.param(2.5, id='float-2.5'),
    pytest.param(np.float64(10.0), id='numpy-float64'),
    pytest.param(math.nan, id='nan'),
    pytest.param(math.inf, id='inf'),
    pytest.param('10', id='str-10'),
    pytest.param('', id='str-empty'),
    pytest.param(np.datetime64('2026-11-22'), id='datetime64'),
    pytest.param(np.timedelta64(10, 'D'), id='timedelta64-days'),
    pytest.param(np.timedelta64(2, 'h'), id='timedelta64-hours'),
    pytest.param(complex(2, 0), id='complex'),
]


@pytest.mark.parametrize('value', BAD_PIVOT_LEGS)
def test_pivot_legs_rejects_bad_values(value):
    pool = Indicators(manual_frame(EX5_HIGH, EX5_LOW), print_log=False)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.ZigZag(delta=0.05, pivot_legs=value, end_points=False)
    # no ZigZag entry may reach the cache before validation; the pool's own OHLCV entry is fine
    assert [key for key in pool.cache if key[0] == 'ZigZag'] == []


@pytest.mark.parametrize('value', [pytest.param([2], id='list'),
                                   pytest.param({'a': 1}, id='dict'),
                                   pytest.param({2, 3}, id='set')])
def test_unhashable_pivot_legs_never_reaches_the_cache(value):
    pool = Indicators(manual_frame(EX5_HIGH, EX5_LOW), print_log=False)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.ZigZag(delta=0.05, pivot_legs=value, end_points=False)
    assert [key for key in pool.cache if key[0] == 'ZigZag'] == []


@pytest.mark.parametrize('value', [pytest.param(2, id='int'),
                                   pytest.param(np.int64(2), id='int64'),
                                   pytest.param(np.int32(2), id='int32'),
                                   pytest.param(np.int16(2), id='int16'),
                                   pytest.param(np.uint8(2), id='uint8')])
def test_numpy_integer_pivot_legs_behave_as_plain_int(value):
    frame = manual_frame(EX5_HIGH, EX5_LOW)
    plain = run_new(frame, 8, delta=0.05, pivot_legs=2, end_points=False)
    numpy_out = run_new(frame, 8, delta=0.05, pivot_legs=value, end_points=False)
    assert_rows_match_product(numpy_out, [(2, 1, 110.0), (5, -1, 85.0)], 8)
    np.testing.assert_array_equal(np.asarray(numpy_out.pivot_highs),
                                  np.asarray(plain.pivot_highs))
    np.testing.assert_array_equal(np.asarray(numpy_out.pivot_lows),
                                  np.asarray(plain.pivot_lows))


def test_pivot_legs_none_keeps_the_legacy_result():
    out = run_new(csv_frame(), BARS, delta=0.05, depth=10, pivot_legs=None)
    assert sorted(out.data_keys()) == ['pivot_types', 'pivots', 'time']
    assert arrays_sha256(out) == LEGACY_SHA256['d05_h10']


def test_new_mode_rows_shapes_dtypes_and_keys():
    frame = manual_frame(EX5_HIGH, EX5_LOW)
    out = run_new(frame, 8, delta=0.05, pivot_legs=2, end_points=False)
    assert sorted(out.data_keys()) == ['pivot_highs', 'pivot_lows', 'pivot_types', 'pivots',
                                       'time']
    for name in ('pivot_highs', 'pivot_lows', 'pivots'):
        values = np.asarray(out.data[name])
        assert values.dtype == np.dtype('float64'), name
        assert len(values) == 8, name
    types = np.asarray(out.pivot_types)
    assert types.dtype.kind == 'i' and set(np.unique(types)) <= {-1, 0, 1}
    assert np.array_equal(np.asarray(out.time), frame['time'].to_numpy('datetime64[ms]')[:8])
    assert out.name == 'ZigZag'


# ================================================================ new mode: acceptance examples

def test_acceptance_example1_confirmation_and_no_lookahead():
    for extra in range(6):
        values = EX1_BASE + EX1_TAIL[:extra]
        out = run_new(manual_frame(values, values), len(values), delta=0.05, pivot_legs=10,
                      end_points=False)
        highs = np.asarray(out.pivot_highs)
        state = zigzag_states(values, values, 5, 0.05)[len(values) - 1]
        if extra < 5:
            assert all(bar != 21 for bar, _, _ in state), (extra, state)
            assert math.isnan(float(highs[21])), \
                f'bar 21 must still be unconfirmed with only {extra} right bars'
        else:
            assert (21, 1, 110.0) in state, state
            assert float(highs[21]) == 110.0
    expected = [(5, 1, 120.0), (11, -1, 100.0), (21, 1, 110.0)]
    values = EX1_BASE + EX1_TAIL
    out = run_new(manual_frame(values, values), 27, delta=0.05, pivot_legs=10, end_points=False)
    assert points_from_product(out) == expected
    # the point belongs to the time of bar 21 although it is written only at bar 26
    assert np.nonzero(np.isfinite(np.asarray(out.pivot_highs)))[0].max() == 21
    assert_rows_match_product(out, expected, 27)


def test_acceptance_example1_single_104_still_waits():
    values = EX1_BASE + [104.0]
    out = run_new(manual_frame(values, values), 23, delta=0.05, pivot_legs=10, end_points=False)
    assert all(bar != 21 for bar, _, _ in points_from_product(out)), \
        'the new mode keeps waiting for its k right bars'


def test_acceptance_example2_double_point_rows_and_plot_times():
    frame = manual_frame(EX2_HIGH, EX2_LOW)
    # prefixes 2..4 offline; the one-bar prefix belongs to the real online path (legacy
    # time_series[1] limitation of offline pools, out of this task's scope)
    for size in (2, 3, 4):
        out = run_new(frame, size, delta=0.05, pivot_legs=2, end_points=False)
        assert not np.isfinite(np.asarray(out.pivot_highs)).any(), size
        assert not np.isfinite(np.asarray(out.pivot_lows)).any(), size
    out = run_new(frame, 5, delta=0.05, pivot_legs=2, end_points=False)
    assert points_from_product(out) == [(2, 1, 110.0), (2, -1, 90.0)]
    assert_rows_match_product(out, [(2, 1, 110.0), (2, -1, 90.0)], 5)
    assert float(out.pivots[2]) == 90.0 and int(out.pivot_types[2]) == -1
    for other in (0, 1, 3, 4):
        assert math.isnan(float(out.pivot_highs[other]))
        assert math.isnan(float(out.pivot_lows[other]))
    try:
        figure = out.plot()
        vertices = _matching_vertices(figure, [(110.0, 90.0)])
        assert len(vertices) == 1, vertices
        pairs = vertices[0]
        assert len(pairs) == 2
        assert pairs[0][0] == pairs[1][0], 'both prices share one time coordinate'
        assert (pairs[0][1], pairs[1][1]) == (110.0, 90.0), 'the high vertex comes first'
    finally:
        plt.close('all')


def test_acceptance_example5_relocation_and_short_slice():
    frame = manual_frame(EX5_HIGH, EX5_LOW)
    for size in (5, 6, 7):
        out = run_new(frame, size, delta=0.05, pivot_legs=2, end_points=False)
        assert points_from_product(out) == [(2, 1, 110.0), (2, -1, 90.0)], size
    out = run_new(frame, 8, delta=0.05, pivot_legs=2, end_points=False)
    assert points_from_product(out) == [(2, 1, 110.0), (5, -1, 85.0)]
    assert_rows_match_product(out, [(2, 1, 110.0), (5, -1, 85.0)], 8)
    # the relocation cleared only the wrong point: the other price of bar 2 survives
    assert float(out.pivot_highs[2]) == 110.0 and math.isnan(float(out.pivot_lows[2]))
    assert float(out.pivots[2]) == 110.0 and int(out.pivot_types[2]) == 1
    assert math.isnan(float(out.pivot_highs[5])) and float(out.pivot_lows[5]) == 85.0
    assert float(out.pivots[5]) == 85.0 and int(out.pivot_types[5]) == -1

    time = np.asarray(out.time)
    window = out[time[2]:time[5] + HOUR]
    assert len(window) == 4
    for name in ('pivot_highs', 'pivot_lows', 'pivots', 'pivot_types'):
        np.testing.assert_array_equal(np.asarray(window.data[name]),
                                      np.asarray(out.data[name])[2:6], name)


@pytest.mark.parametrize('case', [
    pytest.param(([], 'none'), id='none'),
    pytest.param(([(1, 1, 120.0)], 'high'), id='high-only'),
    pytest.param(([(1, -1, 90.0)], 'low'), id='low-only'),
    pytest.param(([(1, 1, 120.0), (1, -1, 90.0)], 'both'), id='high-then-low'),
])
def test_compatible_row_table(case):
    state, kind = case
    highs, lows, pivots, pivot_types = rows_from_state(state, 4)
    # the mapping frozen by the contract table (harness side, independent of any product)
    if kind == 'none':
        assert pivots == [math.nan] * 4 and pivot_types == [0, 0, 0, 0]
    elif kind == 'high':
        assert pivots[1] == 120.0 and pivot_types[1] == 1 and math.isnan(lows[1])
    elif kind == 'low':
        assert pivots[1] == 90.0 and pivot_types[1] == -1 and math.isnan(highs[1])
    else:
        assert highs[1] == 120.0 and lows[1] == 90.0
        assert pivots[1] == 90.0 and pivot_types[1] == -1
    # and the product obeys the same table on bars that really hold these points
    out = run_new(manual_frame(EX5_HIGH, EX5_LOW), 8, delta=0.05, pivot_legs=2, end_points=False)
    assert_rows_match_product(out, [(2, 1, 110.0), (5, -1, 85.0)], 8)


# ================================================================ new mode: rule controls

def test_window_k_from_pivot_legs():
    frame = manual_frame(C1_HIGH, C1_LOW)
    for legs, appearance in sorted(C1_APPEARANCE.items()):
        assert zigzag_states([float(v) for v in C1_HIGH], [float(v) for v in C1_LOW],
                             max(2, legs // 2), 0.05)[appearance - 2] == []
        before = run_new(frame, appearance - 1, delta=0.05, pivot_legs=legs, end_points=False)
        assert not np.isfinite(np.asarray(before.pivot_highs)).any(), legs
        at = run_new(frame, appearance, delta=0.05, pivot_legs=legs, end_points=False)
        assert points_from_product(at) == [(10, 1, 110.0)], legs


THRESHOLD_CASES = [
    pytest.param((C2_HIGH, C2_LOW, C2_STATES), id='up-exact-threshold'),
    pytest.param((C2b_HIGH, C2_LOW, C2b_STATES), id='up-just-below'),
    pytest.param((M1_HIGH, M1_LOW, M1_STATES), id='down-exact-threshold'),
    pytest.param((M1_HIGH, M2_LOW, M2_STATES), id='down-just-below'),
]


@pytest.mark.parametrize('case', THRESHOLD_CASES)
def test_threshold_cases_oracle_selfcheck(case):
    highs, lows, states = case
    per_bar = zigzag_states([float(v) for v in highs], [float(v) for v in lows], 2, 0.05)
    for size, want in states.items():
        assert per_bar[size - 1] == want, (case, size, per_bar[size - 1])


@pytest.mark.parametrize('case', THRESHOLD_CASES)
def test_threshold_direction_and_fraction_in_product(case):
    highs, lows, states = case
    frame = manual_frame(highs, lows)
    for size, want in sorted(states.items()):
        out = run_new(frame, size, delta=0.05, pivot_legs=2, end_points=False)
        assert points_from_product(out) == want, (case, size)
        assert_rows_match_product(out, want, size)


PLATEAU_CASES = [
    pytest.param((P1_HIGH, P1_STATES), id='plateau-right-survives'),
    pytest.param((P2_HIGH, P2_STATES), id='plateau-left-tie-moves-candidate'),
]


@pytest.mark.parametrize('case', PLATEAU_CASES)
def test_plateau_around_the_candidate(case):
    highs, states = case
    lows = [h - 10.0 for h in highs]
    per_bar = zigzag_states([float(v) for v in highs], [float(v) for v in lows], 2, 0.05)
    frame = manual_frame(highs, lows)
    for size, want in sorted(states.items()):
        assert per_bar[size - 1] == want, (case, size)  # GREEN self-check on the base
        out = run_new(frame, size, delta=0.05, pivot_legs=2, end_points=False)
        assert points_from_product(out) == want, (case, size)


def test_replacement_only_the_stronger_same_type_point_survives():
    for size, want in sorted(R1_STATES.items()):
        per_bar = zigzag_states([float(v) for v in R1_HIGH], [float(v) for v in R1_LOW], 2, 0.05)
        assert per_bar[size - 1] == want, size  # GREEN self-check on the base
    frame = manual_frame(R1_HIGH, R1_LOW)
    for size, want in sorted(R1_STATES.items()):
        out = run_new(frame, size, delta=0.05, pivot_legs=2, end_points=False)
        assert points_from_product(out) == want, size
        assert_rows_match_product(out, want, size)
    out = run_new(frame, 19, delta=0.05, pivot_legs=2, end_points=False)
    assert math.isnan(float(out.pivot_highs[6])), 'the replaced point must disappear'


@pytest.mark.parametrize('case', [
    pytest.param((D1_HIGH, D1_LOW, D1_STATES), id='wide-bar-double'),
    pytest.param((D1_HIGH, D2_LOW, D2_STATES), id='wide-bar-high-only'),
])
def test_double_bar_acceptance_order_and_range_gate(case):
    highs, lows, states = case
    frame = manual_frame(highs, lows)
    for size, want in sorted(states.items()):
        out = run_new(frame, size, delta=0.05, pivot_legs=2, end_points=False)
        points = points_from_product(out)
        assert points == want, (case, size)
        same_bar = [(a, b) for a, b in zip(points, points[1:]) if a[0] == b[0]]
        assert all((a[1], b[1]) == (1, -1) for a, b in same_bar), 'high must precede low'


def test_depth_never_filters_the_pivot_legs_mode():
    frame = manual_frame(EX5_HIGH, EX5_LOW)
    without = run_new(frame, 8, delta=0.05, pivot_legs=2, end_points=False)
    for depth in (1, 3, 10):
        other = run_new(frame, 8, delta=0.05, depth=depth, pivot_legs=2, end_points=False)
        np.testing.assert_array_equal(np.asarray(other.pivot_highs),
                                      np.asarray(without.pivot_highs))
        np.testing.assert_array_equal(np.asarray(other.pivot_lows),
                                      np.asarray(without.pivot_lows))


def test_new_mode_default_delta_is_the_previous_two_percent():
    default = run_new(manual_frame(EX2_HIGH, EX2_LOW), 5, pivot_legs=2)
    parameters = dict(default.data['parameters'])
    assert parameters.get('delta') == 0.02, parameters
    assert parameters.get('pivot_legs') == 2, parameters
    assert points_from_product(default) == [(2, 1, 110.0), (2, -1, 90.0)]


def test_short_history_and_huge_legs_stay_on_the_axis():
    out = run_new(manual_frame(SHORT_HIGH, SHORT_LOW), 8, delta=0.05, pivot_legs=10,
                  end_points=False)
    assert len(out) == 8
    for name in ('pivot_highs', 'pivot_lows', 'pivots'):
        values = np.asarray(out.data[name])
        assert values.dtype == np.float64 and np.isnan(values).all(), name
    np.testing.assert_array_equal(np.asarray(out.pivot_types), np.zeros(8, dtype=np.int8))
    huge = run_new(manual_frame(EX5_HIGH, EX5_LOW), 8, delta=0.05, pivot_legs=10 ** 6,
                   end_points=False)
    for name in ('pivot_highs', 'pivot_lows', 'pivots'):
        values = np.asarray(huge.data[name])
        assert len(values) == 8 and np.isnan(values).all(), name
    np.testing.assert_array_equal(np.asarray(huge.pivot_types), np.zeros(8, dtype=np.int8))


def test_modes_and_repeats_share_one_pool():
    frame = csv_frame()
    pool = Indicators(frame, print_log=False)
    first = pool.ZigZag(delta=0.05, pivot_legs=10, end_points=False)
    second = pool.ZigZag(delta=0.005, pivot_legs=2, end_points=False)
    again = pool.ZigZag(delta=0.005, pivot_legs=2, end_points=False)
    legacy = pool.ZigZag(delta=0.02)
    high, low = csv_columns()
    assert_rows_match_product(first, zigzag_states(high, low, 5, 0.05)[-1], BARS)
    assert_rows_match_product(second, zigzag_states(high, low, 2, 0.005)[-1], BARS)
    np.testing.assert_array_equal(np.asarray(again.pivot_highs), np.asarray(second.pivot_highs))
    np.testing.assert_array_equal(np.asarray(again.pivot_lows), np.asarray(second.pivot_lows))
    assert not np.array_equal(np.asarray(first.pivot_highs), np.asarray(second.pivot_highs)), \
        'the two profiles must not collide in one pool'
    assert arrays_sha256(legacy) == LEGACY_SHA256['defaults'], 'the legacy result is untouched'
    assert sorted(legacy.data_keys()) == ['pivot_types', 'pivots', 'time']


def test_slice_keeps_rows_and_declaration_on_its_own_axis():
    out = run_new(manual_frame(EX5_HIGH, EX5_LOW), 8, delta=0.05, pivot_legs=2, end_points=False)
    time = np.asarray(out.time)
    window = out[time[1]:time[5] + HOUR]
    assert len(window) == 5
    for name in ('pivot_highs', 'pivot_lows', 'pivots', 'pivot_types'):
        np.testing.assert_array_equal(np.asarray(window.data[name]),
                                      np.asarray(out.data[name])[1:6], name)
    metadata = window.drawing_metadata()
    assert {'pivot_highs', 'pivot_lows'} <= set(metadata['series'])


def test_oracle_matches_acceptance_examples_selfcheck():
    values = [float(v) for v in EX1_BASE + EX1_TAIL]
    assert zigzag_states(values, values, 5, 0.05)[25] == [(5, 1, 120.0), (11, -1, 100.0)]
    assert zigzag_states(values, values, 5, 0.05)[26] == [(5, 1, 120.0), (11, -1, 100.0),
                                                          (21, 1, 110.0)]
    ex2 = zigzag_states([float(v) for v in EX2_HIGH], [float(v) for v in EX2_LOW], 2, 0.05)
    assert ex2[3] == [] and ex2[4] == [(2, 1, 110.0), (2, -1, 90.0)]
    ex5 = zigzag_states([float(v) for v in EX5_HIGH], [float(v) for v in EX5_LOW], 2, 0.05)
    assert ex5[6] == [(2, 1, 110.0), (2, -1, 90.0)]
    assert ex5[7] == [(2, 1, 110.0), (5, -1, 85.0)]


# =================================================================== new mode: plot and metadata

def _matching_vertices(figure, expected_price_sequences):
    """Agg line vertices whose finite price sequence equals one of the expected sequences."""
    matches = []
    for axis in figure.axes:
        for line in axis.get_lines():
            xdata = np.asarray(line.get_xdata(), dtype=np.float64)
            ydata = np.asarray(line.get_ydata(), dtype=np.float64)
            keep = np.isfinite(ydata)
            pairs = [(float(x), float(y)) for x, y in zip(xdata[keep], ydata[keep])]
            for want in expected_price_sequences:
                if [price for _, price in pairs] == list(want):
                    matches.append(pairs)
    return matches


def test_new_mode_plot_walks_prices_high_then_low():
    out = run_new(manual_frame(EX5_HIGH, EX5_LOW), 8, delta=0.05, pivot_legs=2, end_points=False)
    try:
        figure = out.plot()
        matches = _matching_vertices(figure, [(110.0, 85.0), (110.0, 90.0)])
        assert len(matches) == 1, matches
        vertices = matches[0]
        assert [price for _, price in vertices] == [110.0, 85.0], \
            'the polyline must visit the accepted prices in time order'
        assert vertices[0][0] < vertices[1][0], 'distinct bars keep distinct times'
    finally:
        plt.close('all')

    out = run_new(manual_frame(EX2_HIGH, EX2_LOW), 5, delta=0.05, pivot_legs=2, end_points=False)
    try:
        figure = out.plot()
        matches = _matching_vertices(figure, [(110.0, 90.0)])
        assert len(matches) == 1, matches
        vertices = matches[0]
        assert vertices[0][0] == vertices[1][0], 'a double bar draws both vertices at one time'
        assert (vertices[0][1], vertices[1][1]) == (110.0, 90.0)
    finally:
        plt.close('all')


def test_new_mode_declaration_describes_both_rows_and_one_polyline():
    out = run_new(manual_frame(EX5_HIGH, EX5_LOW), 8, delta=0.05, pivot_legs=2, end_points=False)
    metadata = out.drawing_metadata()
    assert metadata['schema_version'] == 1
    for name in ('pivot_highs', 'pivot_lows'):
        assert metadata['series'][name]['unit'] == 'price', metadata['series']
        assert metadata['series'][name]['scale'] == 'price', metadata['series']
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == 1, metadata['layers']
    blob = json.dumps(lines[0])
    assert 'pivot_highs' in blob and 'pivot_lows' in blob, \
        'the polyline must name both price rows explicitly'


# ============================================================= new mode: real online single bar

@pytest.fixture
def single_bar_online(monkeypatch, lti_environment):
    """The real public online path for the first prefix: local adapter + explicit bounds."""
    _, rows = reference()
    row = rows[0]
    bar = (np.datetime64(int(row['time_ms']), 'ms'), float(row['open']), float(row['high']),
           float(row['low']), float(row['close']), float(row['ref_volume']))
    source = LocalSource([{(SYMBOL, '1h'): [bar]}], history_start='2026-10-11')
    database = lti_environment.work / 'zigzag-051-single.sqlite'
    pool = Indicators(source.install(monkeypatch), bar[0], bar[0],
                      quotation_database=str(database), print_log=False)
    try:
        yield pool, bar, source
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def test_single_bar_first_prefix_real_online_path(single_bar_online):
    pool, bar, source = single_bar_online
    ohlcv = pool.OHLCV(SYMBOL, '1h', bar[0], bar[0])
    assert len(ohlcv) == 1
    assert np.asarray(ohlcv.time)[0] == bar[0]
    for index, name in enumerate(('open', 'high', 'low', 'close', 'volume'), start=1):
        assert float(np.asarray(ohlcv.data[name])[0]) == bar[index], name
    legacy = pool.ZigZag(SYMBOL, '1h', bar[0], bar[0], delta=0.05)
    assert len(legacy) == 1 and math.isnan(float(legacy.pivots[0]))
    out = pool.ZigZag(SYMBOL, '1h', bar[0], bar[0], delta=0.005, pivot_legs=2, end_points=False)
    assert len(out) == 1
    assert math.isnan(float(out.pivot_highs[0])) and math.isnan(float(out.pivot_lows[0]))
    assert math.isnan(float(out.pivots[0])) and int(out.pivot_types[0]) == 0
    assert source.requests, 'the local adapter must really have served the bar'


# ================================================================ the pinned 1998-prefix matrix

def _run_profile_matrix(profile, full_state_check, single_pool_bar):
    _, rows = reference()
    frame = csv_frame()
    chain = chain_states(rows, profile['tag'])
    pools = []  # keep every pool alive until the node finishes
    problems = []
    for size in range(1, BARS + 1):
        params = dict(delta=profile['delta'], pivot_legs=profile['legs'], end_points=False)
        if size == 1:
            # the accepted base cannot build an offline pool from one bar (legacy time_series[1]
            # limitation); the real public online path with a local adapter serves this prefix
            pool, bar, _ = single_pool_bar
            out = pool.ZigZag(SYMBOL, '1h', bar[0], bar[0], **params)
        else:
            pool = Indicators(frame.iloc[:size], print_log=False)
            pools.append(pool)
            out = pool.ZigZag(**params)
        points = points_from_product(out)
        count, prev, last = csv_snapshot(rows[size - 1], profile['tag'])
        tail = points[-2:] if len(points) >= 2 else points[-1:]
        want_tail = [point for point in (prev, last) if point is not None]
        if len(points) != count or tail != want_tail:
            problems.append(('tail', size, count, want_tail, tail))
        if points != chain[size - 1]:
            problems.append(('state', size, chain[size - 1], points))
        if full_state_check:
            highs, lows, pivots, pivot_types = rows_from_state(chain[size - 1], size)
            for name, want in (('pivot_highs', highs), ('pivot_lows', lows),
                               ('pivots', pivots), ('pivot_types', pivot_types)):
                got = np.asarray(out.data[name])
                want_array = np.asarray(want, dtype=np.int8 if name == 'pivot_types'
                                        else np.float64)
                if got.shape != want_array.shape or not np.array_equal(
                        got, want_array, equal_nan=True):
                    problems.append(('rows', size, name))
                    break
    return problems


@pytest.mark.parametrize('profile', PROFILES, ids=PROFILE_IDS)
def test_pinned_snapshots_matrix(profile, single_bar_online):
    """Every one of the 999 prefixes per profile: public count and last two Pine points."""
    problems = _run_profile_matrix(profile, full_state_check=False,
                                   single_pool_bar=single_bar_online)
    assert not problems, f'{profile["tag"]}: {len(problems)} prefixes differ, first: {problems[:3]}'


@pytest.mark.parametrize('profile', PROFILES, ids=PROFILE_IDS)
def test_full_rows_match_snapshot_state_matrix(profile, single_bar_online):
    """Full rows and NaN masks of every prefix against the state recovered from the snapshots."""
    problems = _run_profile_matrix(profile, full_state_check=True,
                                   single_pool_bar=single_bar_online)
    assert not problems, f'{profile["tag"]}: {len(problems)} prefixes differ, first: {problems[:3]}'


@pytest.mark.parametrize('legs', [pytest.param(2**80, id='python-big-int'),
                                pytest.param(np.uint64(np.iinfo(np.uint64).max), id='uint64-max')])
def test_pivot_legs_beyond_history_preserves_empty_rows_and_exact_parameter(legs):
    frame = manual_frame(EX5_HIGH[:5], EX5_LOW[:5])
    pool = Indicators(frame, print_log=False)
    result = pool.ZigZag(pivot_legs=legs)
    np.testing.assert_array_equal(result.time, frame['time'].to_numpy())
    assert result.parameters['pivot_legs'] == int(legs)
    for name in ('pivots', 'pivot_highs', 'pivot_lows'):
        values = np.asarray(getattr(result, name))
        assert values.shape == (5,) and values.dtype == np.dtype('float64')
        assert np.isnan(values).all()
    np.testing.assert_array_equal(result.pivot_types, np.zeros(5, dtype=np.int8))
    # A later ordinary request in the same pool must still confirm the double point.
    ordinary = pool.ZigZag(pivot_legs=np.int64(2))
    assert ordinary.pivot_highs[2] == 110.0 and ordinary.pivot_lows[2] == 90.0


@pytest.mark.parametrize('warm', [False, True], ids=['cold', 'warm'])
def test_zero_dimensional_array_rejected_before_ohlcv_and_cache(warm, monkeypatch):
    from live_trading_indicators.indicators_set import IndicatorProxy
    pool = Indicators(manual_frame(EX5_HIGH, EX5_LOW), print_log=False)
    if warm:
        pool.ZigZag(pivot_legs=np.int64(2))
    before = dict(pool.cache)
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError('invalid pivot_legs reached OHLCV/cache')

    monkeypatch.setattr(IndicatorProxy, 'data', forbidden)
    monkeypatch.setattr(pool, 'get_indicator_out_cached', forbidden)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.ZigZag(pivot_legs=np.array(2))
    assert calls == []
    assert before.keys() == pool.cache.keys()
    assert all(before[key] is pool.cache[key] for key in before)


@pytest.mark.parametrize('warm', [False, True], ids=['cold', 'warm'])
def test_unbounded_negative_pivot_legs_rejected_before_ohlcv_and_cache(warm, monkeypatch):
    from live_trading_indicators.indicators_set import IndicatorProxy
    pool = Indicators(manual_frame(EX5_HIGH, EX5_LOW), print_log=False)
    if warm:
        pool.ZigZag(pivot_legs=np.int64(2))
    before = dict(pool.cache)
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError('invalid pivot_legs reached OHLCV/cache')

    monkeypatch.setattr(IndicatorProxy, 'data', forbidden)
    monkeypatch.setattr(pool, 'get_indicator_out_cached', forbidden)
    # Formatting this integer exceeds Python's default decimal conversion limit.
    # The domain error must not depend on converting the rejected value to text.
    with pytest.raises(LTIExceptionBadParameterValue, match='pivot_legs'):
        pool.ZigZag(pivot_legs=-(10**5000))
    assert calls == []
    assert before.keys() == pool.cache.keys()
    assert all(before[key] is pool.cache[key] for key in before)


@pytest.mark.parametrize('warm', [False, True], ids=['cold', 'warm'])
def test_unbounded_fraction_pivot_legs_rejected_before_ohlcv_and_cache(warm, monkeypatch):
    from fractions import Fraction
    import sys
    from live_trading_indicators.indicators_set import IndicatorProxy
    pool = Indicators(manual_frame(EX5_HIGH, EX5_LOW), print_log=False)
    if warm:
        pool.ZigZag(pivot_legs=np.int64(2))
    before = dict(pool.cache)
    limit = sys.get_int_max_str_digits()
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError('invalid pivot_legs reached OHLCV/cache')

    monkeypatch.setattr(IndicatorProxy, 'data', forbidden)
    monkeypatch.setattr(pool, 'get_indicator_out_cached', forbidden)
    with pytest.raises(LTIExceptionBadParameterValue, match='pivot_legs'):
        pool.ZigZag(pivot_legs=Fraction(1, 10**5000))
    assert calls == []
    assert before.keys() == pool.cache.keys()
    assert all(before[key] is pool.cache[key] for key in before)
    assert sys.get_int_max_str_digits() == limit


@pytest.mark.parametrize('legs', [pytest.param(10**5000, id='unbounded-python-int'),
                                pytest.param(np.uint64(np.iinfo(np.uint64).max), id='uint64-max')])
def test_beyond_history_plot_preserves_exact_pivot_legs_and_decimal_policy(legs):
    import sys
    frame = manual_frame(EX5_HIGH[:5], EX5_LOW[:5])
    pool = Indicators(frame, print_log=False)  # the owner must outlive the drawn figure
    result = pool.ZigZag(pivot_legs=legs)
    limit = sys.get_int_max_str_digits()
    try:
        figure = result.plot()
        figure.canvas.draw()
        title = figure.axes[0].get_title()
        assert 'pivot_legs=' in title and len(title) < 1000
        if int(legs).bit_length() <= 64:
            assert 'pivot_legs=' + repr(int(legs)) in title
        np.testing.assert_array_equal(result.time, frame['time'].to_numpy())
        assert result.parameters['pivot_legs'] == int(legs)
        for name in ('pivots', 'pivot_highs', 'pivot_lows'):
            values = np.asarray(getattr(result, name))
            assert values.shape == (5,) and values.dtype == np.dtype('float64')
            assert np.isnan(values).all()
        np.testing.assert_array_equal(result.pivot_types, np.zeros(5, dtype=np.int8))
        assert sys.get_int_max_str_digits() == limit
    finally:
        plt.close('all')
