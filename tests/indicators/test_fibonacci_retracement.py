"""Independent TASK-052 FibonacciRetracement checks, written from the approved contract only.

Observation sources (contract `testRequirements`, never the implementation):

* the frozen TASK-052.json canon (sha256 d6326b4ddce1ae955e5d271c4ee9892d7a88e864c163fb054cb7f90061cc42ec)
  and `docs/tasks/fibonacci-retracement.md` at commit ea837059b8114cb450104be67f8cde2e1a05766d;
* the two pinned primary Pine sources fetched read-only on 2026-11-23 and archived with
  full provenance in the task evidence (TASK-052-independent-tests-20261123/pine/):
  `STD;Auto%1Fib%1Retracement%1/41.0` (version field 41.0; source sha256
  69bec48adf380d5197acb818e63bc0c5d47dc0832ba9d58dd53b9b896b672383) and
  `TradingView/ZigZag/7` = PUB;e875556fa20d4308ac8f0b31b27ca7e8/7.0 (source sha256
  5c62229e794c9ce4c28d9ed6a7aee4e84f2ec2ec02f2d46ec746007b95596e2b);
* the OHLC accepted in TASK-051: `tests/indicators/fixtures/zigzag-reference.csv`
  (sha256 4d0b309be6d9fc5c7e6d8292c2510b1a5f08fef2ecec1ea05f10ed902e933957, 131165 bytes,
  999 closed hourly UTC bars). The L2/L10 columns belong to the OTHER indicator
  (constant-delta ZigZag/9) and are never used as Fibonacci expectations here.

Expected numbers come from three independent sources, all defined in this file:

* the frozen contract vectors (A=100/B=110 anchor tables for both orientations and both
  `reverse` values, and the CSV control: first defined level_0_618 == 83084.39412 on bar
  36, supports 84352.00@13 and 81033.66@31, all at defaults deviation=3.0, pivot_legs=10);
* an autonomous pure-Python scalar state machine (`confirm_states`, `level_rows`) built
  from the contract wording and the two Pine sources: k = max(2, pivot_legs // 2); the
  candidate at j = t - k (j >= k) is confirmed on bar t; a high is strictly above the k
  left highs and >= the k right highs (lows mirrored); the high candidate is processed
  before the low one on the same bar; the first point is kept unconditionally; a strictly
  stronger same-type point relocates the last point; an opposite point passes only when
  (q - p) / abs(p) reaches +threshold(t) (new high) or -threshold(t) (new low) with
  threshold(t) = deviation * ATR10[t] / close[t] evaluated at the CONFIRMATION bar; an
  undefined threshold (ATR10 before its Wilder seed at bar 9) never passes;
  ATR10 follows Pine ta.atr(10) (first bar high-low, then max of the three ranges; seed
  = SMA of the first ten true ranges at index 9, then rma recursion);
  level price = B + r*(A - B) for reverse=False and A + r*(B - A) for reverse=True, where
  A is the older and B the newer accepted point; rows are NaN until both points exist,
  are held between events, and closed rows are never recomputed from future data;
* the existing public ATR(smooth=10, ma_type='mma') is NOT assumed to match Pine: it is
  independently verified here against the reference including warmup (NaN mask identical,
  finite values within 1e-12 relative).

The oracle shares nothing with any FibonacciRetracement implementation: no production
helper is imported as an expected value. On the base ff630c6 the product does not exist
yet, so every product node here is RED with a missing `FibonacciRetracement` name (the
absent product is the explainable reason), while the fixture, oracle, mutation-control,
ATR-vs-Pine, and ZigZag constant-delta regression controls are GREEN. This split is
recorded in the task evidence (TASK-052-independent-tests-20261123). The product commit
arrives later; these expectations must then hold unchanged.
"""
import csv
import functools
import hashlib
import importlib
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
BARS = 999
SYMBOL = 'fib/052'
HOUR = np.timedelta64(1, 'h')
START = np.datetime64('2024-01-01T00:00:00', 'ms')

LEVEL_RATIOS = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.618, 2.618, 3.618, 4.236)
LEVEL_NAMES = ('level_0', 'level_0_236', 'level_0_382', 'level_0_5', 'level_0_618',
               'level_0_786', 'level_1', 'level_1_618', 'level_2_618', 'level_3_618',
               'level_4_236')
ATR_LENGTH = 10
NAN = math.nan

# --------------------------------------------------------------------------- fixture reading

@functools.lru_cache(maxsize=1)
def reference_rows():
    raw = FIXTURE.read_bytes()
    rows = list(csv.DictReader(raw.decode('ascii').splitlines()))
    assert len(rows) == BARS
    return rows


@functools.lru_cache(maxsize=1)
def csv_columns():
    rows = reference_rows()
    return ([float(r['high']) for r in rows], [float(r['low']) for r in rows],
            [float(r['close']) for r in rows])


def csv_frame():
    rows = reference_rows()
    return pd.DataFrame({
        'time': pd.to_datetime(np.array([int(r['time_ms']) for r in rows], dtype='int64'),
                               unit='ms'),
        'open': [float(r['open']) for r in rows],
        'high': [float(r['high']) for r in rows],
        'low': [float(r['low']) for r in rows],
        'close': [float(r['close']) for r in rows],
        'volume': [float(r['ref_volume']) for r in rows],
    })


# ------------------------------------------------------- independent scalar state-machine oracle

def true_range(high, low, close):
    """Pine ta.tr: first bar high-low, then max(h-l, |h-prev_close|, |l-prev_close|)."""
    out = []
    for i in range(len(high)):
        if i == 0:
            out.append(high[i] - low[i])
        else:
            pc = close[i - 1]
            out.append(max(high[i] - low[i], abs(high[i] - pc), abs(low[i] - pc)))
    return out


def atr_wilder(tr, length=ATR_LENGTH, seed='mean', warmup_start=0):
    """Pine ta.rma(length): SMA seed at warmup_start+length-1, then Wilder recursion.

    seed='first' and warmup_start>0 exist only for the discriminating controls below; the
    contract rule is seed='mean', warmup_start=0.
    """
    out = [NAN] * len(tr)
    if seed == 'first':
        for i in range(warmup_start, len(tr)):
            out[i] = tr[i] if i == warmup_start else out[i - 1] + (tr[i] - out[i - 1]) / length
        return out
    if len(tr) < warmup_start + length:
        return out
    seed_at = warmup_start + length - 1
    out[seed_at] = sum(tr[warmup_start:warmup_start + length]) / length
    for i in range(seed_at + 1, len(tr)):
        out[i] = out[i - 1] + (tr[i] - out[i - 1]) / length
    return out


def pivot_legs_window(pivot_legs):
    k = pivot_legs // 2
    return k if k >= 2 else 2


def _corner(series, j, k, want_high):
    """ZigZag/7 findPivotPoint: strictly better than the k left bars, >= the k right bars."""
    price = series[j]
    for i in range(1, k + 1):
        left = series[j - i]
        if want_high:
            if not (price > left):
                return False
        elif not (price < left):
            return False
    for i in range(1, k + 1):
        right = series[j + i]
        if want_high:
            if not (price >= right):
                return False
        elif not (price <= right):
            return False
    return True


def threshold_for(mode, t, j, atr, close, deviation):
    """threshold(t) = deviation * ATR10[t] / close[t]; other modes are named mutations."""
    if mode == 'extreme':
        t = j
    elif mode in ('constant', 'constant_early'):
        t = (len(atr) - 1) if mode == 'constant' else min(len(atr) - 1, ATR_LENGTH)
    a, c = atr[t], close[t if t < len(close) else -1]
    if math.isnan(a) or math.isnan(c) or c == 0.0:
        return None
    base = deviation * a / c
    if mode == 'percent':
        return base * 100.0
    if mode == 'fraction_as_percent':
        return base / 100.0
    return base


def accept_point(pivots, point, thr, relocate=True):
    """One confirmation event from the contract wording; returns whether it registered."""
    j, point_type, price = point
    if not pivots:
        pivots.append(point)
        return True
    _, last_type, last_price = pivots[-1]
    if last_type == point_type:
        stronger = price > last_price if point_type > 0 else price < last_price
        if stronger and relocate:
            pivots[-1] = point
            return True
        return False
    if thr is None or last_price == 0.0:      # Pine na threshold / na dev never passes
        return False
    fraction = (price - last_price) / abs(last_price)
    ok = fraction >= thr if point_type > 0 else fraction <= -thr
    if ok:
        pivots.append(point)
    return ok


def confirm_states(high, low, close, deviation=3.0, pivot_legs=10, *,
                   threshold='confirm', relocate=True, allow_double=True,
                   atr_seed='mean', atr_warmup=0):
    """Accepted-point list after every closed bar; per-prefix states, lookahead impossible."""
    high = [float(v) for v in high]
    low = [float(v) for v in low]
    close = [float(v) for v in close]
    atr = atr_wilder(true_range(high, low, close), seed=atr_seed, warmup_start=atr_warmup)
    k = pivot_legs_window(pivot_legs)
    pivots = []
    per_bar = []
    for t in range(len(high)):
        j = t - k
        if j >= k:
            changed = False
            if _corner(high, j, k, True):
                thr = threshold_for(threshold, t, j, atr, close, deviation)
                changed = accept_point(pivots, (j, 1, high[j]), thr, relocate)
            if _corner(low, j, k, False):
                if allow_double or not changed:
                    thr = threshold_for(threshold, t, j, atr, close, deviation)
                    accept_point(pivots, (j, -1, low[j]), thr, relocate)
        per_bar.append(list(pivots))
    return per_bar, atr


def level_rows(per_bar, reverse=False, formula='contract', ratio='linear'):
    """11 price rows per bar from the per-bar accepted states (formula='swapped' etc. mutate)."""
    rows = {name: [NAN] * len(per_bar) for name in LEVEL_NAMES}
    states = per_bar
    if ratio == 'retroactive':
        final = next((state for state in reversed(per_bar) if len(state) >= 2), None)
        states = [state if len(state) >= 2 else (final or []) for state in per_bar]
    for t, state in enumerate(states):
        if len(state) < 2:
            continue
        a = state[-2][2]
        b = state[-1][2]
        for name, r in zip(LEVEL_NAMES, LEVEL_RATIOS):
            if formula == 'swapped':
                value = (b + r * (a - b)) if reverse else (a + r * (b - a))
            else:
                value = (a + r * (b - a)) if reverse else (b + r * (a - b))
            rows[name][t] = value
    return rows


def oracle_frame_levels(high, low, close, *, reverse=False, deviation=3.0, pivot_legs=10,
                        **mutate):
    states, _ = confirm_states(high, low, close, deviation=deviation, pivot_legs=pivot_legs,
                               **mutate)
    return level_rows(states, reverse=reverse)


# ------------------------------------------------------------------------- manual OHLC builders

def manual_frame(highs, lows, start=START, close_ratio=0.75, close_override=None):
    """Valid OHLC bars with open/close inside each high-low range, volume 7, hourly grid."""
    highs = np.asarray(highs, dtype=np.float64)
    lows = np.asarray(lows, dtype=np.float64)
    span = highs - lows
    opens = lows + (1.0 - close_ratio) * span
    closes = lows + close_ratio * span
    for index, (open_, close_) in (close_override or {}).items():
        assert lows[index] <= open_ <= highs[index] and lows[index] <= close_ <= highs[index]
        opens[index] = open_
        closes[index] = close_
    return pd.DataFrame({
        'time': start + HOUR * np.arange(len(highs)),
        'open': opens,
        'high': highs,
        'low': lows,
        'close': closes,
        'volume': np.full(len(highs), 7.0),
    })


def lists_of(frame):
    return (list(np.asarray(frame['high'], dtype=np.float64)),
            list(np.asarray(frame['low'], dtype=np.float64)),
            list(np.asarray(frame['close'], dtype=np.float64)))


def run_fib(frame, size=None, **params):
    """Public offline call over exactly the first `size` bars (no future bar can leak in)."""
    pool = Indicators(frame if size is None else frame.iloc[:size], print_log=False)
    return pool.FibonacciRetracement(**params)


def product_levels(out):
    return {name: np.asarray(out.data[name], dtype=np.float64) for name in LEVEL_NAMES}


def assert_levels_equal_rows(rows, size, out, where=''):
    got = product_levels(out)
    for name in LEVEL_NAMES:
        want = np.asarray(rows[name][:size], dtype=np.float64)
        values = got[name]
        assert len(values) == size, (name, where)
        assert np.array_equal(np.isnan(values), np.isnan(want)), (name, 'NaN mask', where)
        finite = ~np.isnan(want)
        if finite.any():
            np.testing.assert_allclose(values[finite], want[finite], rtol=1e-12, atol=0.0,
                                       err_msg=f'{name} values {where}')


# ------------------------------------------------------------------ manual tapes (event shapes)

# ascending leg: pivots high 108@5, low 100.0@15, high 110.0@25 -> A=100 B=110 from bar 30
ASC_HIGH = []
ASC_LOW = []
for _i in range(6):
    ASC_HIGH.append(100.0 + 1.6 * _i)
    ASC_LOW.append(ASC_HIGH[-1] - 1.0)
for _i in range(1, 10):
    ASC_HIGH.append(108.0 - 0.8 * _i)
    ASC_LOW.append(ASC_HIGH[-1] - 0.7)
ASC_HIGH.append(100.9)
ASC_LOW.append(100.0)
for _i in range(1, 10):
    ASC_HIGH.append(101.0 + 0.9 * _i)
    ASC_LOW.append(ASC_HIGH[-1] - 1.0)
ASC_HIGH.append(110.0)
ASC_LOW.append(109.0)
for _i in range(1, 15):
    ASC_HIGH.append(110.0 - 0.05 * _i)
    ASC_LOW.append(ASC_HIGH[-1] - 0.5)
ASC_CONFIRM = 30
assert len(ASC_HIGH) == 40

# descending leg is the price mirror of the ascending tape about 105 -> A=110 B=100
DESC_HIGH = [210.0 - v for v in ASC_LOW]
DESC_LOW = [210.0 - v for v in ASC_HIGH]

# double-point tape: quiet lead-in; low 95 first pivot at t=9; wide bar (110, 95) confirms t=13
DOUBLE_HIGH = [101.9] * 5 + [101., 100.5, 100., 100.5, 101., 102., 110., 109., 108., 107., 106.]
DOUBLE_LOW = [99.9] * 5 + [99., 98., 95., 96., 97., 98., 95., 96., 97., 96., 95.]
DOUBLE_DEV = 2.0
DOUBLE_CONFIRM = 13

# relocation tape: quiet lead-in; A=95 low@7; B=103 high@11 confirms t=13;
# stronger high 107@20 relocates B at t=22 while all closed rows stay frozen
REL1_HIGH = [101., 100.5, 100., 100.5, 101., 102., 103., 102.5, 102., 101.5, 102.4, 101., 100.,
             101., 103., 107., 106., 105., 104.]
REL1_LOW = [99., 98., 95., 96., 97., 98., 97., 98., 99., 100., 100.5, 100., 99., 98.5, 103.,
            98., 97.5, 97., 96.5]
REL_HIGH = [101.9] * 5 + REL1_HIGH
REL_LOW = [99.9] * 5 + REL1_LOW
REL_DEV = 2.0
REL_FIRST = 13
REL_MOVE = 22

# warmup tape W: first opposite acceptance lands exactly on the ATR seed bar 9
WARM_LOW = [10.2, 10.1, 10.0, 10.05, 10.1, 10.15, 10.2, 10.25, 10.22, 10.19, 10.17, 10.2,
            10.25, 10.2, 10.15]
WARM_HIGH = [v + 0.1 for v in WARM_LOW]
WARM_DEV = 2.0
WARM_FIRST = 9

# wrong-seed tape: bar 0 has a huge true range whose close sits near the later levels, so
# mean-seed (contract) and first-seed (mutant) ATR differ strongly from the seed bar on;
# the first opposite corner at t=9 (fraction ~4.0%) lies between the two thresholds
SEED_HIGH = [110.0, 100.6, 100.5, 101.0, 101.6, 102.2, 103.0, 106.2, 105.0, 103.5,
             102.8, 102.4, 102.1, 101.8, 101.5]
SEED_LOW = [100.5, 100.3, 100.2, 100.4, 100.6, 100.8, 101.0, 101.2, 100.9, 100.7,
            100.6, 100.5, 100.5, 100.4, 100.3]
SEED_FRAME = None  # built lazily: bar 0 open 109.0 / close 100.6


def seed_frame():
    return manual_frame(SEED_HIGH, SEED_LOW, close_override={0: (109.0, 100.6)})

# variable-volatility tape: quiet bars, huge-range block, quiet again
VOL_HIGH = []
VOL_LOW = []
_level = 100.0
for _k in range(160):
    if 40 <= _k < 70:
        _step = 6.0 if _k % 2 else -5.5
    else:
        _step = 0.4 if _k % 2 else -0.35
    _level = max(25.0, _level + _step)
    VOL_HIGH.append(_level + (1.0 if 40 <= _k < 70 else 0.2))
    VOL_LOW.append(_level - (1.0 if 40 <= _k < 70 else 0.2))


# ----------------------------------------------------------------- frozen contract anchor tables

def hand_table(a, b, reverse):
    out = {}
    for name, r in zip(LEVEL_NAMES, LEVEL_RATIOS):
        out[name] = (a + r * (b - a)) if reverse else (b + r * (a - b))
    return out


# literal numbers from the acceptance criterion (5-decimal presentation)
ANCHOR_ASC_LITERALS = {'level_0': 110.0, 'level_0_236': 107.64, 'level_0_382': 106.18,
                       'level_0_5': 105.0, 'level_0_618': 103.82, 'level_0_786': 102.14,
                       'level_1': 100.0, 'level_1_618': 93.82, 'level_2_618': 83.82,
                       'level_3_618': 73.82, 'level_4_236': 67.64}
ANCHOR_ASC_REVERSE_LITERALS = {'level_0': 100.0, 'level_0_236': 102.36, 'level_0_382': 103.82,
                               'level_0_5': 105.0, 'level_0_618': 106.18, 'level_0_786': 107.86,
                               'level_1': 110.0, 'level_1_618': 116.18, 'level_2_618': 126.18,
                               'level_3_618': 136.18, 'level_4_236': 142.36}

CSV_FIRST_FIBONACCI_BAR = 36
CSV_FIRST_LEVEL_0_618 = 83084.39412
CSV_SUPPORT_HIGH = (13, 84352.00)
CSV_SUPPORT_LOW = (31, 81033.66)

# ------------------------------------------------------------------- ZigZag 051 regression pins
# captured from the accepted base by tests/indicators/test_zigzag_pivot_legs.py (TASK-051):
# sha256 over pivots.tobytes() + pivot_types.tobytes() on this exact fixture frame.
ZIGZAG_LEGACY_SHA256 = {
    'defaults': '3ea364c4ea056ce993930e474386a34f6faf119250a96cc5e0e68670712ab649',
    'd05_h10': '588bf4b7e47f48a0bafd724bcd291606756080e28dc989920b5cbd4b3573cabc',
}


def zigzag_arrays_sha256(out):
    return hashlib.sha256(np.asarray(out.pivots).tobytes()
                          + np.asarray(out.pivot_types).tobytes()).hexdigest()


# ============================================================================ fixture controls

def test_fixture_is_the_accepted_999_bar_ohlcv():
    raw = FIXTURE.read_bytes()
    assert len(raw) == FIXTURE_BYTES
    assert hashlib.sha256(raw).hexdigest() == FIXTURE_SHA256
    rows = reference_rows()
    assert len(rows) == BARS
    assert all(r['ref_closed'] == '1' for r in rows)
    times = [int(r['time_ms']) for r in rows]
    assert all(b - a == 3600000 for a, b in zip(times, times[1:]))
    high, low, close = csv_columns()
    assert all(lo <= c for lo, c in zip(low, close))


# =========================================================== oracle self-controls (base GREEN)

def test_oracle_reproduces_the_csv_anchor_from_the_contract():
    high, low, close = csv_columns()
    states, atr = confirm_states(high, low, close, deviation=3.0, pivot_legs=10)
    at36 = states[CSV_FIRST_FIBONACCI_BAR]
    assert at36[-2:] == [(CSV_SUPPORT_HIGH[0], 1, CSV_SUPPORT_HIGH[1]),
                         (CSV_SUPPORT_LOW[0], -1, CSV_SUPPORT_LOW[1])], at36[-2:]
    rows = level_rows(states)
    first_finite = next(i for i, v in enumerate(rows['level_0_618']) if not math.isnan(v))
    assert first_finite == CSV_FIRST_FIBONACCI_BAR
    assert repr(rows['level_0_618'][first_finite]) == repr(CSV_FIRST_LEVEL_0_618)
    for bar in range(CSV_FIRST_FIBONACCI_BAR):
        assert math.isnan(rows['level_0_618'][bar]), bar


def test_oracle_manual_anchor_tables_match_the_contract_numbers():
    for high, low, a, b in ((ASC_HIGH, ASC_LOW, 100.0, 110.0),
                            (DESC_HIGH, DESC_LOW, 110.0, 100.0)):
        h, l, c = lists_of(manual_frame(high, low))
        states, _ = confirm_states(h, l, c, deviation=3.0, pivot_legs=10)
        assert states[-1][-2:] == [(15, -1 if a < b else 1, a), (25, 1 if a < b else -1, b)]
        # a rising leg (A=100, B=110) forward gives the literal forward table; a falling leg
        # (A=110, B=100) forward gives the same numbers as the mirrored literal table
        pairs = ([(False, ANCHOR_ASC_LITERALS), (True, ANCHOR_ASC_REVERSE_LITERALS)]
                 if a < b else
                 [(False, ANCHOR_ASC_REVERSE_LITERALS), (True, ANCHOR_ASC_LITERALS)])
        for reverse, literals in pairs:
            want_table = hand_table(a, b, reverse)
            rows = level_rows(states, reverse=reverse)
            for name in LEVEL_NAMES:
                assert abs(want_table[name] - literals[name]) < 1e-9, (a, b, reverse, name)
                value = rows[name][ASC_CONFIRM]
                assert abs(value - want_table[name]) < 1e-9, (a, b, reverse, name, value)
                # closed rows are held between events until the tape end
                assert rows[name][-1] == value


def test_oracle_double_relocation_and_warmup_tapes():
    h, l, c = lists_of(manual_frame(DOUBLE_HIGH, DOUBLE_LOW))
    states, _ = confirm_states(h, l, c, deviation=DOUBLE_DEV, pivot_legs=2)
    assert states[DOUBLE_CONFIRM - 1][-2:] != [(11, 1, 110.0), (11, -1, 95.0)]
    assert states[DOUBLE_CONFIRM][-2:] == [(11, 1, 110.0), (11, -1, 95.0)]

    h, l, c = lists_of(manual_frame(REL_HIGH, REL_LOW))
    states, _ = confirm_states(h, l, c, deviation=REL_DEV, pivot_legs=2)
    assert states[REL_FIRST][-2:] == [(7, -1, 95.0), (11, 1, 103.0)]
    assert states[REL_MOVE][-2:] == [(7, -1, 95.0), (20, 1, 107.0)]
    rows = level_rows(states)
    assert all(math.isnan(v) for v in rows['level_0_5'][:REL_FIRST])
    assert all(rows['level_0_5'][t] == 99.0 for t in range(REL_FIRST, REL_MOVE))
    assert rows['level_0_5'][REL_MOVE] == 101.0

    h, l, _ = lists_of(manual_frame(WARM_HIGH, WARM_LOW))
    states, atr = confirm_states(h, l, h, deviation=WARM_DEV, pivot_legs=2)
    first = next((t for t, st in enumerate(states) if len(st) >= 2), None)
    assert first == WARM_FIRST, states[WARM_FIRST]
    # while ATR is undefined the opposite point never passes, even for a huge move
    assert all(math.isnan(atr[t]) for t in range(ATR_LENGTH - 1))
    shifted, _ = confirm_states(h, l, h, deviation=WARM_DEV, pivot_legs=2, atr_warmup=1)
    first_shifted = next((t for t, st in enumerate(shifted) if len(st) >= 2), None)
    assert first_shifted != WARM_FIRST and (first_shifted is None or first_shifted > WARM_FIRST)


def test_oracle_is_prefix_causal_on_every_data_source():
    sources = [('csv', csv_columns(), dict(deviation=3.0, pivot_legs=10)),
               ('asc', lists_of(manual_frame(ASC_HIGH, ASC_LOW)), dict(deviation=3.0,
                                                                       pivot_legs=10)),
               ('double', lists_of(manual_frame(DOUBLE_HIGH, DOUBLE_LOW)),
                dict(deviation=DOUBLE_DEV, pivot_legs=2)),
               ('vol', lists_of(manual_frame(VOL_HIGH, VOL_LOW)), dict(deviation=3.0,
                                                                       pivot_legs=10))]
    for name, (high, low, close), params in sources:
        full, _ = confirm_states(high, low, close, **params)
        sizes = range(1, len(high) + 1) if name != 'csv' else [1, 9, 10, 11, 36, 100, 500, BARS]
        for size in sizes:
            part, _ = confirm_states(high[:size], low[:size], close[:size], **params)
            assert part[-1] == full[size - 1], (name, size)


MUTANT_DATASETS = {
    'extreme-bar threshold': dict(threshold='extreme'),
    'last ATR for the whole history': dict(threshold='constant'),
    'early constant ATR': dict(threshold='constant_early'),
    'percent scale as fraction': dict(threshold='percent'),
    'fraction read as percent': dict(threshold='fraction_as_percent'),
    'skipped relocation': dict(relocate=False),
    'skipped double event': dict(allow_double=False),
    'wrong ATR seed': dict(atr_seed='first'),
    'wrong ATR warmup index': dict(atr_warmup=1),
}


def _mutant_diverges(dataset, kwargs, params=(3.0, 10)):
    high, low, close = dataset
    deviation, pivot_legs = params
    base = level_rows(confirm_states(high, low, close, deviation=deviation,
                                     pivot_legs=pivot_legs)[0])
    mutant = level_rows(confirm_states(high, low, close, deviation=deviation,
                                       pivot_legs=pivot_legs, **kwargs)[0])
    for name in LEVEL_NAMES:
        want = np.asarray(base[name], dtype=np.float64)
        got = np.asarray(mutant[name], dtype=np.float64)
        if not np.array_equal(np.isnan(want), np.isnan(got)):
            return True
        finite = ~np.isnan(want)
        if finite.any() and not np.allclose(want[finite], got[finite], rtol=1e-12, atol=0.0):
            return True
    return False


MUTANT_PROFILE_FOR_DATASET = {'csv': (3.0, 10), 'vol': (3.0, 10), 'double': (2.0, 2),
                              'warm': (2.0, 2), 'seed': (2.0, 2)}


@pytest.mark.parametrize('mutant', sorted(MUTANT_DATASETS),
                         ids=sorted(MUTANT_DATASETS))
def test_each_named_mutation_fails_to_reproduce_the_contract(mutant):
    """A wrong rule must visibly change some row: keeps every product check non-vacuous."""
    kwargs = MUTANT_DATASETS[mutant]
    datasets = {'csv': csv_columns(),
                'vol': lists_of(manual_frame(VOL_HIGH, VOL_LOW)),
                'double': lists_of(manual_frame(DOUBLE_HIGH, DOUBLE_LOW)),
                'warm': lists_of(manual_frame(WARM_HIGH, WARM_LOW)),
                'seed': lists_of(seed_frame())}
    if not any(_mutant_diverges(datasets[name], kwargs, MUTANT_PROFILE_FOR_DATASET[name])
               for name in datasets):
        pytest.fail(f'{mutant}: the mutation never changes any level row, the controls '
                    'would be vacuous')


@pytest.mark.parametrize('threshold_mode', ['extreme', 'constant', 'constant_early'],
                         ids=['extreme-bar-ATR', 'last-ATR-for-all-history',
                              'early-constant-ATR'])
def test_threshold_timing_alternatives_are_distinguishable_on_the_controls(threshold_mode):
    for label, (high, low, close) in (('csv', csv_columns()),
                                      ('vol', lists_of(manual_frame(VOL_HIGH, VOL_LOW)))):
        base = oracle_frame_levels(high, low, close)
        alternative = oracle_frame_levels(high, low, close, threshold=threshold_mode)
        if any(not np.allclose(base[name], alternative[name], rtol=1e-12, atol=0.0,
                               equal_nan=True) for name in LEVEL_NAMES):
            return
    pytest.fail(f'{threshold_mode}: indistinguishable from the contract rule on every tape')


def test_formula_mutations_swapped_and_retroactive_diverge():
    high, low, close = lists_of(manual_frame(VOL_HIGH, VOL_LOW))
    states, _ = confirm_states(high, low, close, deviation=3.0, pivot_legs=10)
    base = {n: np.asarray(v, dtype=np.float64) for n, v in level_rows(states).items()}
    swapped = {n: np.asarray(v, dtype=np.float64)
               for n, v in level_rows(states, formula='swapped').items()}
    retro = {n: np.asarray(v, dtype=np.float64)
             for n, v in level_rows(states, ratio='retroactive').items()}
    assert any(not np.allclose(base[n], swapped[n], rtol=1e-12, atol=0.0, equal_nan=True)
               for n in LEVEL_NAMES), 'the reversed formula must differ'
    assert any(not np.allclose(base[n], retro[n], rtol=1e-12, atol=0.0, equal_nan=True)
               for n in LEVEL_NAMES), 'retroactive final-polyline reconstruction must differ'


# ============================================================ existing ATR vs Pine (base GREEN)

@pytest.mark.parametrize('name', ['sawtooth96', 'volatile160', 'flat40'])
def test_existing_public_atr_matches_the_pine_reference_including_warmup(name):
    """The spec orders an independent check of the ready-made ATR, including the warmup."""
    if name == 'volatile160':
        frame = manual_frame(VOL_HIGH, VOL_LOW)
    elif name == 'flat40':
        frame = manual_frame([101.0] * 40, [99.0] * 40)
    else:
        i = np.arange(96)
        opening = 100.0 + i % 16
        closing = opening + np.where(i % 2, 0.5, -0.5)
        frame = manual_frame(np.maximum(opening, closing) + 2,
                             np.minimum(opening, closing) - 2)
    high, low, close = lists_of(frame)
    ref_atr = atr_wilder(true_range(high, low, close))
    ref_tr = true_range(high, low, close)
    out = Indicators(frame, print_log=False).ATR(smooth=10, ma_type='mma')
    tr = np.asarray(out.tr, dtype=np.float64)
    atr = np.asarray(out.atr, dtype=np.float64)
    np.testing.assert_array_equal(tr, np.asarray(ref_tr), err_msg=f'{name}: TR differs')
    assert np.array_equal(np.isnan(atr), np.asarray([math.isnan(v) for v in ref_atr])), \
        f'{name}: ATR warmup mask differs from Pine'
    assert not math.isnan(atr[ATR_LENGTH - 1]), f'{name}: Pine seeds at bar {ATR_LENGTH - 1}'
    finite = np.isfinite(atr)
    max_rel = max(abs(atr[i] - ref_atr[i]) / abs(ref_atr[i]) for i in np.nonzero(finite)[0])
    assert max_rel <= 1e-12, f'{name}: ATR deviates from Pine by {max_rel:.3e}'


# ============================================================== product: catalog and public API

def test_catalog_lists_fibonacci_retracement():
    assert 'FibonacciRetracement' in lti.indicators_list(), \
        'the FibonacciRetracement product is absent on this HEAD'


def test_public_help_documents_fibonacci_retracement():
    content = str(lti.help())
    assert 'FibonacciRetracement' in content
    entry = importlib.import_module(
        'live_trading_indicators.indicators_set.FibonacciRetracement')
    doc = entry.__doc__ or ''
    header = doc.splitlines()[0] if doc else ''
    assert header.startswith('FibonacciRetracement('), repr(header[:60])
    for parameter in ('deviation=3.0', 'pivot_legs=10', 'reverse=False'):
        assert parameter in header, (parameter, header)


def test_result_shape_axis_dtypes_and_eleven_level_names():
    frame = manual_frame(ASC_HIGH, ASC_LOW)
    out = run_fib(frame)
    assert out.name == 'FibonacciRetracement'
    assert sorted(out.data_keys()) == sorted(['time', *LEVEL_NAMES])
    np.testing.assert_array_equal(np.asarray(out.time),
                                  frame['time'].to_numpy('datetime64[ms]'))
    assert np.asarray(out.time).dtype == np.dtype('datetime64[ms]')
    for name in LEVEL_NAMES:
        values = np.asarray(out.data[name])
        assert values.dtype == np.dtype('float64'), name
        assert len(values) == len(frame), name


@pytest.mark.parametrize('params,want', [
    pytest.param({}, {'deviation': 3.0, 'pivot_legs': 10, 'reverse': False},
                 id='defaults-kept'),
    pytest.param({'deviation': 1.5, 'pivot_legs': 4, 'reverse': True},
                 {'deviation': 1.5, 'pivot_legs': 4, 'reverse': True}, id='explicit-kept'),
])
def test_result_keeps_the_actual_parameters(params, want):
    out = run_fib(manual_frame(ASC_HIGH, ASC_LOW), **params)
    saved = dict(out.data['parameters'])
    for key, value in want.items():
        assert key in saved, (key, saved)
        assert saved[key] == value and type(saved[key]) is type(value), (key, saved)


# ================================================================ product: frozen anchor tables

def _fib_manual(high, low, deviation, pivot_legs, reverse):
    return run_fib(manual_frame(high, low), deviation=deviation, pivot_legs=pivot_legs,
                   reverse=reverse)


def _assert_manual_table(rows, literals, confirm):
    for name, want in literals.items():
        value = float(rows[name][confirm])
        assert abs(value - want) <= 1e-9, (name, value, want)
        # rows are held to the end of the tape after the confirmation bar
        assert float(rows[name][-1]) == value


def test_anchor_ascending_forward_all_eleven_levels():
    out = _fib_manual(ASC_HIGH, ASC_LOW, 3.0, 10, False)
    rows = product_levels(out)
    _assert_manual_table(rows, ANCHOR_ASC_LITERALS, ASC_CONFIRM)
    assert all(math.isnan(float(rows['level_0'][t])) for t in range(ASC_CONFIRM))


def test_anchor_ascending_reverse_all_eleven_levels():
    out = _fib_manual(ASC_HIGH, ASC_LOW, 3.0, 10, True)
    rows = product_levels(out)
    _assert_manual_table(rows, ANCHOR_ASC_REVERSE_LITERALS, ASC_CONFIRM)


def test_anchor_descending_forward_and_reverse_all_eleven_levels():
    want_desc = hand_table(110.0, 100.0, False)
    want_desc_rev = hand_table(110.0, 100.0, True)
    rows = product_levels(_fib_manual(DESC_HIGH, DESC_LOW, 3.0, 10, False))
    for name in LEVEL_NAMES:
        assert abs(float(rows[name][ASC_CONFIRM]) - want_desc[name]) <= 1e-9, name
    rows = product_levels(_fib_manual(DESC_HIGH, DESC_LOW, 3.0, 10, True))
    for name in LEVEL_NAMES:
        assert abs(float(rows[name][ASC_CONFIRM]) - want_desc_rev[name]) <= 1e-9, name


def test_reverse_true_matches_the_independent_oracle_on_the_reference_csv():
    frame = csv_frame()
    assert_levels_equal_rows(oracle_frame_levels(*csv_columns(), reverse=True), BARS,
                             run_fib(frame, reverse=True), where='reference csv reverse')
    # the two families are the same pair read from the other end: on every closed row
    # forward + reverse equals A + B of that row's pair (derived from the same events)
    forward = product_levels(run_fib(frame))
    reverse = product_levels(run_fib(frame, reverse=True))
    states, _ = confirm_states(*csv_columns(), deviation=3.0, pivot_legs=10)
    for t, state in enumerate(states):
        if len(state) < 2:
            continue
        pair_sum = state[-2][2] + state[-1][2]
        for name in LEVEL_NAMES:
            total = forward[name][t] + reverse[name][t]
            assert abs(total - pair_sum) <= 1e-9 * max(1.0, abs(pair_sum)), (name, t)


# ================================================================ product: the reference CSV

def test_first_finite_level_0_618_anchor_on_the_reference_csv():
    out = run_fib(csv_frame())
    rows = product_levels(out)
    l618 = rows['level_0_618']
    finite = np.nonzero(~np.isnan(l618))[0]
    assert len(finite) and int(finite[0]) == CSV_FIRST_FIBONACCI_BAR, \
        f'first finite level_0_618 at {finite[:3] if len(finite) else None}'
    assert abs(float(l618[CSV_FIRST_FIBONACCI_BAR]) - CSV_FIRST_LEVEL_0_618) <= 1e-6
    assert abs(float(rows['level_0'][CSV_FIRST_FIBONACCI_BAR]) - CSV_SUPPORT_LOW[1]) <= 1e-6
    assert abs(float(rows['level_1'][CSV_FIRST_FIBONACCI_BAR]) - CSV_SUPPORT_HIGH[1]) <= 1e-6


def test_all_eleven_rows_match_the_independent_oracle_on_the_reference_csv():
    assert_levels_equal_rows(oracle_frame_levels(*csv_columns()), BARS, run_fib(csv_frame()),
                             where='reference csv')


# =================================================================== product: prefix causality

@pytest.fixture
def single_bar_online(monkeypatch, lti_environment):
    """The real public online path for the first prefix: local adapter + explicit bounds."""
    row = reference_rows()[0]
    bar = (np.datetime64(int(row['time_ms']), 'ms'), float(row['open']), float(row['high']),
           float(row['low']), float(row['close']), float(row['ref_volume']))
    source = LocalSource([{(SYMBOL, '1h'): [bar]}], history_start='2026-10-11')
    database = lti_environment.work / 'fib-052-single.sqlite'
    pool = Indicators(source.install(monkeypatch), bar[0], bar[0],
                      quotation_database=str(database), print_log=False)
    try:
        yield pool, bar, source
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


PREFIX_PROFILES = [
    pytest.param((3.0, 10, False), id='defaults'),
    pytest.param((0.0, 2, True), id='dev0-legs2-reverse'),
]


@pytest.mark.parametrize('profile', PREFIX_PROFILES)
def test_growing_prefixes_match_the_full_history_rows(profile, single_bar_online):
    """Every closed row of every prefix equals the full-history row (causal, stable)."""
    deviation, pivot_legs, reverse = profile
    frame = csv_frame()
    full = product_levels(run_fib(frame, deviation=deviation, pivot_legs=pivot_legs,
                                  reverse=reverse))
    pool, bar, _ = single_bar_online
    out = pool.FibonacciRetracement(SYMBOL, '1h', bar[0], bar[0], deviation=deviation,
                                    pivot_legs=pivot_legs, reverse=reverse)
    assert len(out) == 1
    for name in LEVEL_NAMES:
        assert math.isnan(float(np.asarray(out.data[name])[0])), name
    pools = []  # keep every pool alive until the node finishes
    for size in range(2, BARS + 1):
        pool = Indicators(frame.iloc[:size], print_log=False)
        pools.append(pool)
        out = pool.FibonacciRetracement(deviation=deviation, pivot_legs=pivot_legs,
                                        reverse=reverse)
        for name in LEVEL_NAMES:
            values = np.asarray(out.data[name], dtype=np.float64)
            want = full[name][:size]
            assert np.array_equal(np.isnan(values), np.isnan(want)), (name, size)
            finite = ~np.isnan(want)
            if finite.any():
                np.testing.assert_allclose(values[finite], want[finite], rtol=1e-12, atol=0.0,
                                           err_msg=f'{name} at prefix {size}')


# ================================================================== product: event-shape controls

def test_double_point_on_one_candle_high_then_low_levels_on_the_confirm_bar():
    frame = manual_frame(DOUBLE_HIGH, DOUBLE_LOW)
    out = run_fib(frame, deviation=DOUBLE_DEV, pivot_legs=2)
    rows = product_levels(out)
    for name in LEVEL_NAMES:
        assert math.isnan(float(rows[name][DOUBLE_CONFIRM - 1])), name
        assert not math.isnan(float(rows[name][DOUBLE_CONFIRM])), name
    # after the double bar A is the high 110 and B the low 95 (high processed first)
    assert abs(float(rows['level_0'][DOUBLE_CONFIRM]) - 95.0) <= 1e-9
    assert abs(float(rows['level_1'][DOUBLE_CONFIRM]) - 110.0) <= 1e-9
    assert abs(float(rows['level_0_5'][DOUBLE_CONFIRM]) - 102.5) <= 1e-9
    assert_levels_equal_rows(oracle_frame_levels(*lists_of(frame), deviation=DOUBLE_DEV,
                                                 pivot_legs=2),
                             len(DOUBLE_HIGH), out, where='double tape')


def test_relocation_moves_B_and_never_rewrites_closed_rows():
    frame = manual_frame(REL_HIGH, REL_LOW)
    out = run_fib(frame, deviation=REL_DEV, pivot_legs=2)
    rows = product_levels(out)
    for name in LEVEL_NAMES:
        assert all(math.isnan(float(rows[name][t])) for t in range(REL_FIRST)), name
    mid = rows['level_0_5']
    assert all(abs(float(mid[t]) - 99.0) <= 1e-9 for t in range(REL_FIRST, REL_MOVE)), \
        'closed rows before the relocation keep the old pair'
    assert abs(float(mid[REL_MOVE]) - 101.0) <= 1e-9, 'the relocation lands on its own bar'
    assert_levels_equal_rows(oracle_frame_levels(*lists_of(frame), deviation=REL_DEV,
                                                 pivot_legs=2),
                             len(REL_HIGH), out, where='relocation tape')


def test_opposite_point_waits_for_the_atr_threshold_even_at_deviation_zero():
    h, l, _ = lists_of(manual_frame(WARM_HIGH, WARM_LOW))
    out = run_fib(manual_frame(WARM_HIGH, WARM_LOW), deviation=WARM_DEV, pivot_legs=2)
    rows = product_levels(out)
    first = next((t for t in range(len(h)) if not math.isnan(float(rows['level_0'][t]))), None)
    assert first == WARM_FIRST, \
        f'first finite level bar {first} != the ATR seed bar {WARM_FIRST}'
    zero = run_fib(manual_frame(WARM_HIGH, WARM_LOW), deviation=0.0, pivot_legs=2)
    zero_rows = product_levels(zero)
    assert all(math.isnan(float(zero_rows['level_0'][t])) for t in range(ATR_LENGTH - 1)), \
        'deviation=0 must not accept an opposite point while ATR is undefined'


def test_variable_volatility_uses_the_confirmation_bar_atr():
    frame = manual_frame(VOL_HIGH, VOL_LOW)
    data = lists_of(frame)
    out = run_fib(frame)
    contract = oracle_frame_levels(*data)
    # the product must equal the contract threshold timing; the alternatives named in the
    # acceptance criterion (extreme-bar ATR, constant, last-ATR-for-all-history) are proven
    # distinguishable from that rule by test_threshold_timing_alternatives_... below
    assert_levels_equal_rows(contract, len(VOL_HIGH), out, where='volatile tape')


# ==================================================================== product: slices and cache

def test_slice_uses_the_history_before_trim_and_subrange_refetches_on_its_own_axis():
    frame = manual_frame(VOL_HIGH, VOL_LOW)
    out = run_fib(frame)
    time = np.asarray(out.time)
    window = out[time[40]:time[100] + HOUR]
    assert len(window) == 61
    full = product_levels(out)
    for name, values in product_levels(window).items():
        np.testing.assert_array_equal(values, full[name][40:101], name)

    # a pool whose history really starts at bar 4 of the warmup tape answers on its own
    # warmup: the first opposite point can only arrive at window bar 9, and its only
    # in-window corner leaves one pivot, so this subrange stays all-NaN while the
    # full-history rows on the same axis are already finite from bar 9
    warm = manual_frame(WARM_HIGH, WARM_LOW)
    full_warm = product_levels(run_fib(warm, deviation=WARM_DEV, pivot_legs=2))
    sub = run_fib(warm.iloc[4:], deviation=WARM_DEV, pivot_legs=2)
    sub_rows = product_levels(sub)
    assert_levels_equal_rows(oracle_frame_levels(*lists_of(warm.iloc[4:]), deviation=WARM_DEV,
                                                 pivot_legs=2),
                             len(WARM_HIGH) - 4, sub, where='subrange warmup tape')
    assert not np.array_equal(np.isnan(sub_rows['level_0']), np.isnan(full_warm['level_0'][4:])), \
        'the subrange warmup must be its own, not the trimmed full-history mask'


def test_cache_isolates_parameter_triples_and_repeats_are_identical():
    frame = manual_frame(VOL_HIGH, VOL_LOW)
    pool = Indicators(frame, print_log=False)
    a = pool.FibonacciRetracement()
    again = pool.FibonacciRetracement()
    b = pool.FibonacciRetracement(deviation=1.5)
    c = pool.FibonacciRetracement(pivot_legs=20)
    d = pool.FibonacciRetracement(reverse=True)
    for name in LEVEL_NAMES:
        np.testing.assert_array_equal(np.asarray(again.data[name]), np.asarray(a.data[name]))
    pairs = [(a, b, 'deviation 3.0 vs 1.5'), (a, c, 'legs 10 vs 20'), (a, d, 'reverse False/True')]
    for first, other, why in pairs:
        differs = any(not np.array_equal(np.asarray(first.data[name]),
                                         np.asarray(other.data[name])) for name in LEVEL_NAMES)
        assert differs, f'{why} must not collide in one pool'


# ============================================================== product: parameter validation

BAD_DEVIATION = [
    pytest.param(-0.001, id='negative'),
    pytest.param(-3.0, id='negative-large'),
    pytest.param(math.nan, id='nan'),
    pytest.param(math.inf, id='inf'),
    pytest.param(-math.inf, id='minus-inf'),
    pytest.param('3.0', id='str-3.0'),
    pytest.param('', id='str-empty'),
    pytest.param([3.0], id='list'),
]

BAD_PIVOT_LEGS = [
    pytest.param(True, id='bool-True'),
    pytest.param(False, id='bool-False'),
    pytest.param(1, id='int-1'),
    pytest.param(0, id='int-0'),
    pytest.param(-5, id='negative'),
    pytest.param(2.0, id='float-2.0'),
    pytest.param(math.nan, id='nan'),
    pytest.param('10', id='str-10'),
]


@pytest.mark.parametrize('value', BAD_DEVIATION)
def test_deviation_must_be_a_finite_nonnegative_number(value):
    pool = Indicators(manual_frame(ASC_HIGH, ASC_LOW), print_log=False)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.FibonacciRetracement(deviation=value)
    assert [key for key in pool.cache if key[0] == 'FibonacciRetracement'] == []


@pytest.mark.parametrize('value', BAD_PIVOT_LEGS)
def test_pivot_legs_follows_the_accepted_task_051_domain(value):
    pool = Indicators(manual_frame(ASC_HIGH, ASC_LOW), print_log=False)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.FibonacciRetracement(pivot_legs=value)
    assert [key for key in pool.cache if key[0] == 'FibonacciRetracement'] == []


@pytest.mark.parametrize('legs', [pytest.param(2, id='int'),
                                  pytest.param(np.int64(2), id='int64'),
                                  pytest.param(np.int16(4), id='int16')])
def test_numpy_integer_pivot_legs_and_int_deviation_behave_like_plain_numbers(legs):
    frame = manual_frame(DOUBLE_HIGH, DOUBLE_LOW)
    plain = run_fib(frame, deviation=2, pivot_legs=2)
    numpy_out = run_fib(frame, deviation=2.0, pivot_legs=legs)
    if legs == 2:
        for name in LEVEL_NAMES:
            np.testing.assert_array_equal(np.asarray(numpy_out.data[name]),
                                          np.asarray(plain.data[name]), name)
    saved = dict(numpy_out.data['parameters'])
    assert saved['pivot_legs'] == int(legs)


def test_huge_pivot_legs_stay_on_the_axis_with_all_nan():
    frame = manual_frame(ASC_HIGH, ASC_LOW)
    out = run_fib(frame, pivot_legs=10 ** 6)
    assert len(out) == len(frame)
    for name in LEVEL_NAMES:
        values = np.asarray(out.data[name])
        assert values.dtype == np.float64 and len(values) == len(frame), name
        assert np.isnan(values).all(), name


def test_short_and_flat_history_answer_all_nan_on_the_axis():
    short = manual_frame(ASC_HIGH[:10], ASC_LOW[:10])
    out = run_fib(short)
    assert len(out) == 10
    for name in LEVEL_NAMES:
        values = np.asarray(out.data[name])
        assert values.dtype == np.float64 and np.isnan(values).all(), name
    flat_high = [100.0] * 60
    flat = manual_frame(flat_high, [98.0] * 60)
    out = run_fib(flat)
    for name in LEVEL_NAMES:
        assert np.isnan(np.asarray(out.data[name])).all(), name
    np.testing.assert_array_equal(np.asarray(out.time),
                                  flat['time'].to_numpy('datetime64[ms]'))


# ================================================================ product: metadata and plot

def test_drawing_declares_eleven_price_lines_for_the_actual_result():
    out = run_fib(manual_frame(ASC_HIGH, ASC_LOW))
    series = out.data['output_series']
    names = [item['name'] for item in series]
    assert sorted(names) == sorted(LEVEL_NAMES), names
    metadata = out.drawing_metadata()
    assert metadata['schema_version'] == 1
    for name in LEVEL_NAMES:
        entry = metadata['series'][name]
        assert entry['unit'] == 'price', (name, entry)
        assert entry['scale'] == 'price', (name, entry)
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == len(LEVEL_NAMES), metadata['layers']
    blob = json.dumps(lines)
    for name in LEVEL_NAMES:
        assert name in blob, (name, 'declared line for every level row')


def test_plot_in_agg_draws_every_level_row():
    out = run_fib(manual_frame(ASC_HIGH, ASC_LOW))
    rows = product_levels(out)
    try:
        figure = out.plot()
        matched = set()
        for axis in figure.axes:
            for line in axis.get_lines():
                ydata = np.asarray(line.get_ydata(), dtype=np.float64)
                keep = np.isfinite(ydata)
                if not keep.any():
                    continue
                for name in LEVEL_NAMES:
                    want = rows[name]
                    finite = np.isfinite(want)
                    if finite.sum() != keep.sum():
                        continue
                    if np.allclose(ydata[keep], want[finite], rtol=1e-12, atol=0.0):
                        matched.add(name)
        assert matched == set(LEVEL_NAMES), sorted(set(LEVEL_NAMES) - matched)
    finally:
        plt.close('all')


# ==================================================== ZigZag constant-delta regressions (GREEN)

def test_zigzag_constant_delta_rows_are_untouched_on_this_head():
    """TASK-051 regressions must survive the Fibonacci delivery unchanged."""
    pool = Indicators(csv_frame(), print_log=False)
    assert zigzag_arrays_sha256(pool.ZigZag()) == ZIGZAG_LEGACY_SHA256['defaults']
    assert zigzag_arrays_sha256(pool.ZigZag(delta=0.05, depth=10)) == \
        ZIGZAG_LEGACY_SHA256['d05_h10']
    legs = pool.ZigZag(delta=0.05, pivot_legs=10, end_points=False)
    assert len(legs) == BARS
    assert sorted(legs.data_keys()) == ['pivot_highs', 'pivot_lows', 'pivot_types', 'pivots',
                                        'time']
    assert np.asarray(legs.data['pivot_highs']).dtype == np.float64
