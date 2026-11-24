"""Independent TASK-052 FibonacciRetracement checks, written from the approved contract only.

Observation sources (contract `testRequirements`, never the implementation):

* the approved TASK-052.json canon (sha256
  26350681ee5e926746fe715b1c61e325aae0779a26aab8833d2422368cadbd8d; the user-approved
  scope extension only appended `tests/indicators/test_zigzag_pivot_legs.py` to
  scope.testPaths — product requirements, check argv and base unchanged; previous canons:
  d5bfcb6436379745357b4885ea4641039cf1bc4b502ad29218d07c4550fd3d20 base-synced to accepted
  base 127cfdd742dc8fa3e85b41ed9281ee377ad50018, and d6326b4ddce1ae955e5d271c4ee9892d7a88e864c163fb054cb7f90061cc42ec
  pre-sync — only technical fields changed across the base sync, no scope or requirement)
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

TASK-052 FIX1 (tests-only harness repair, 2026-11-24, candidate 992b8b813d49f6597f6181cc3407632ef303d60b):

* The reference-CSV nodes (eleven rows forward, eleven rows reverse, first-finite anchor,
  growing prefixes, and the sub-range half of the slice node) are served through the
  ACCEPTED public ONLINE path — LocalSource over the exact 999-bar tape with explicit pool
  bounds and a real SQLite database under lti_environment — because the accepted core
  plumbing floors every full_data request to whole days and raises a bare ValueError for
  offline frames that do not start at a day boundary (the CSV starts at 17:00 and the
  warmup sub-frame at 04:00; accepted RSI/SMA/ATR/Supertrend fail identically offline on
  the same construction). What the accepted online path actually loads and answers was
  verified with independent probes recorded in the task evidence
  (evidence/TASK-052-fix1-tests-20261124/diag/probeB..F): the adapter is requested from
  floor(time_begin, 'D') to floor(time_end, 'D') end-of-day, the calculation uses that
  prior history before the trim, and the public axis is exactly the requested pool bounds.
  On a partial-day grid smaller than the accepted ATR(10) warmup floor (first finite true
  range at grid slot 18, accepted iema floor 18 + 10 = 28 bars) the public answer is
  LTIExceptionTooLittleData — asserted here, not hidden, and not masked by core changes.
* The ascending-anchor node no longer claims all-NaN rows before bar 30: this file's own
  contract oracle confirms the second pivot 100.0@15 on bar 20 (move (100.0-108.0)/108.0 =
  -7.4074 % against the confirmation-bar threshold 3.0 * ATR10[20] / close[20] = 0.03714),
  so the node compares every row against that oracle, and
  test_ascending_tape_second_pivot_confirms_on_bar_20_by_explicit_events pins the event
  arithmetic (no expectation is derived from the product).
* Every pool a helper creates is kept by an explicit owner for exactly as long as the
  owning test needs its results (fixture-owned list with teardown close), because
  IndicatorData references the pool only weakly; the plot nodes run a full gc pass to
  prove it, and nothing outlives the test.
* All frozen contract numbers, oracle rules, tolerances, parameters and previously existing
  node IDs are unchanged; only two new control nodes were added (see the FIX1 report).
"""
import csv
import functools
import gc
import hashlib
import importlib
import json
import math
import sys
from pathlib import Path
from types import ModuleType

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import (LTIExceptionBadParameterValue,
                                                LTIExceptionTooLittleData)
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


# --------------------------------------------------------------------- pool lifetime and online
# IndicatorData references the Indicators pool only weakly; out.plot() and out.source_ohlcv()
# raise LTIException("Can't get the prices. The Indicators object has been destroyed.") once
# the pool is garbage-collected (evidence/TASK-052-product-green-20261124/diag/probe4 and
# own diag/probeG reproduce the mechanism deterministically with a bare gc.collect()). Every
# pool a helper creates here therefore gets an explicit narrow owner for exactly as long as
# the owning test consumes its results, and the owner is released at test teardown.

_HELPER_POOLS = []


@pytest.fixture(autouse=True)
def _helper_pool_owner():
    """Fixture-owned lifetime: strong references during each test of this file, cleared after."""
    _HELPER_POOLS.clear()
    yield
    _HELPER_POOLS.clear()


def run_fib(frame, size=None, **params):
    """Public offline call over exactly the first `size` bars (no future bar can leak in)."""
    pool = Indicators(frame if size is None else frame.iloc[:size], print_log=False)
    _HELPER_POOLS.append(pool)
    return pool.FibonacciRetracement(**params)


class TapeSource(LocalSource):
    """A LocalSource over one exact tape with its own module slot, so two different tapes can
    be installed inside one node (the base LocalSource always installs under one shared id)."""

    def __init__(self, bars, history_start, source_id):
        super().__init__([{(SYMBOL, '1h'): bars}], history_start=history_start)
        self.source_id = source_id

    def datasource_name(self):
        return self.source_id

    def install(self, monkeypatch):
        module = ModuleType(f'live_trading_indicators.datasources.{self.source_id}')
        module.get_source = lambda config, datasource_id, exchange_params: self
        monkeypatch.setitem(sys.modules, module.__name__, module)
        return self.source_id


class OnlineTape:
    """The accepted public ONLINE path over one tape: explicit pool bounds, a real SQLite
    database under lti_environment and fixture-owned pool lifetime (teardown closes every
    handle). Requests issued by the core are visible through source.requests."""

    def __init__(self, source, work):
        self.source = source
        self.source_id = source.source_id
        self.work = work
        self.pools = []

    def open_pool(self, time_begin, time_end, label, register=True):
        pool = Indicators(self.source_id, time_begin, time_end,
                          quotation_database=str(self.work / f'fib-052-{label}.sqlite'),
                          print_log=False)
        if register:
            self.pools.append(pool)
        return pool

    def close_pool(self, pool):
        pool.source_data.sql_bars_cache.sl3base.close()

    def fib(self, time_begin, time_end, label, **params):
        pool = self.open_pool(time_begin, time_end, label)
        return pool.FibonacciRetracement(SYMBOL, '1h', **params)

    def close(self):
        while self.pools:
            self.close_pool(self.pools.pop())


@pytest.fixture
def online_tapes(monkeypatch, lti_environment):
    """Build named tapes on demand; the fixture owns every pool and closes every SQLite."""
    built = []

    def tape(name, bars, history_start):
        source = TapeSource(bars, history_start, name)
        source.install(monkeypatch)
        owner = OnlineTape(source, lti_environment.work)
        built.append(owner)
        return owner

    yield tape
    for owner in built:
        owner.close()


def tape_bars_of(frame):
    """Bars of a frame as raw LocalSource tuples (time, open, high, low, close, volume)."""
    times = np.asarray(frame['time'], dtype='datetime64[ms]')
    return [(times[i], float(frame['open'][i]), float(frame['high'][i]), float(frame['low'][i]),
             float(frame['close'][i]), float(frame['volume'][i])) for i in range(len(frame))]


def csv_tape_bars():
    """The exact 999 CSV bars as raw LocalSource tuples; no value is transformed."""
    return [(np.datetime64(int(r['time_ms']), 'ms'), float(r['open']), float(r['high']),
             float(r['low']), float(r['close']), float(r['ref_volume'])) for r in reference_rows()]


@functools.lru_cache(maxsize=1)
def csv_tape_times():
    return np.array([int(r['time_ms']) for r in reference_rows()], dtype='datetime64[ms]')


CSV_HISTORY_START = '2026-10-11'   # the day of the tape's first bar (17:00 UTC)


def day_floor(time):
    """00:00.000 UTC of the day containing `time` — the accepted full_data bound floor."""
    return time.astype('datetime64[D]').astype('datetime64[ms]')


def day_end(time):
    """23:59:59.999 of the day containing `time` — the accepted full_data ceiling bound."""
    return day_floor(time) + np.timedelta64(1, 'D') - np.timedelta64(1, 'ms')


# The CSV's first bar sits at 17:00, so pools ending inside the first day load only the
# 24-slot day-1 grid; the accepted warmup floor of that grid is 18 + 10 = 28 bars (first
# finite true range is slot 18, the accepted iema floor is first-index + period), so the
# public answer below 8 bars is LTIExceptionTooLittleData and every size >= 8 computes.
PREFIX_COMPUTES_FROM = 8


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
    # FIX1: this node used to demand all-NaN rows before ASC_CONFIRM=30, contradicting this
    # file's own contract oracle: the second pivot low 100.0@15 passes the confirmation-bar
    # threshold on bar 20 (test_ascending_tape_second_pivot_confirms_on_bar_20... pins the
    # event arithmetic independently), so the exact expectation is the oracle's own rows on
    # this tape — NaN before bar 20, the (A=108, B=100) pair from bar 20, the literal
    # (A=100, B=110) table from bar 30, every row held to the tape end.
    h, l, c = lists_of(manual_frame(ASC_HIGH, ASC_LOW))
    states, _ = confirm_states(h, l, c, deviation=3.0, pivot_legs=10)
    assert_levels_equal_rows(level_rows(states), len(ASC_HIGH), out,
                             where='ascending forward tape')


def test_ascending_tape_second_pivot_confirms_on_bar_20_by_explicit_events():
    """Explicit first-confirmation-20 event check on the ascending tape, contract arithmetic
    only; nothing here reads the product before the expectations are fixed.

    k = max(2, 10 // 2) = 5 legs. The literal tape has the high corner 108.0 at j=5, the
    low corner 100.0 at j=15 and no corner for 6 <= j <= 14, so the first point (a high,
    kept unconditionally) registers on its confirmation bar 5 + 5 = 10 and the opposite
    low can only be processed on bar 15 + 5 = 20. It passes exactly when
    (100.0 - 108.0) / |108.0| = -7.4074 % <= -threshold(20) with threshold(20) =
    3.0 * ATR10[20] / close[20] over the literal tape prices. The product must then show
    its first finite rows on bar 20 with the frozen formula for the pair A = 108.0 (older),
    B = 100.0 (newer): level_0 = B = 100.0 and level_1 = A = 108.0 on bars 20..29."""
    h, l, c = lists_of(manual_frame(ASC_HIGH, ASC_LOW))
    assert pivot_legs_window(10) == 5
    assert ASC_HIGH[5] == 108.0 and ASC_LOW[15] == 100.0 and ASC_HIGH[25] == 110.0
    assert _corner(h, 5, 5, True) and _corner(l, 15, 5, False) and _corner(h, 25, 5, True)
    for j in range(6, 15):
        assert not _corner(h, j, 5, True) and not _corner(l, j, 5, False), j
    states, atr = confirm_states(h, l, c, deviation=3.0, pivot_legs=10)
    assert states[9] == []
    assert states[10] == [(5, 1, 108.0)]
    assert states[19] == [(5, 1, 108.0)]
    assert states[20] == [(5, 1, 108.0), (15, -1, 100.0)]
    thr20 = threshold_for('confirm', 20, 15, atr, c, 3.0)
    assert thr20 == 3.0 * atr_wilder(true_range(h, l, c))[20] / c[20]
    fraction = (100.0 - 108.0) / abs(108.0)
    assert 0.03 < float(thr20) < 0.04          # the confirmation-bar threshold is ~3.71 %
    assert fraction < -0.074                   # the move is -7.4074 %, not a knife edge
    assert fraction <= -thr20                  # so the low point passes on bar 20
    rows = product_levels(_fib_manual(ASC_HIGH, ASC_LOW, 3.0, 10, False))
    for name in LEVEL_NAMES:
        assert all(math.isnan(float(v)) for v in rows[name][:20]), name
        assert not math.isnan(float(rows[name][20])), name
    for t in range(20, ASC_CONFIRM):
        assert float(rows['level_0'][t]) == 100.0, t
        assert float(rows['level_1'][t]) == 108.0, t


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


def test_reverse_true_matches_the_independent_oracle_on_the_reference_csv(online_tapes):
    # accepted public online path over the exact 999-bar tape with explicit bounds and real
    # SQLite; the oracle, the 1e-12 tolerance and every number are unchanged.
    bars = csv_tape_bars()
    tape = online_tapes('rev', bars, CSV_HISTORY_START)
    out = tape.fib(bars[0][0], bars[-1][0], 'rev', reverse=True)
    assert_levels_equal_rows(oracle_frame_levels(*csv_columns(), reverse=True), BARS, out,
                             where='reference csv reverse')
    # the two families are the same pair read from the other end: on every closed row
    # forward + reverse equals A + B of that row's pair (derived from the same events)
    forward = product_levels(tape.fib(bars[0][0], bars[-1][0], 'rev-fwd'))
    reverse = product_levels(out)
    states, _ = confirm_states(*csv_columns(), deviation=3.0, pivot_legs=10)
    for t, state in enumerate(states):
        if len(state) < 2:
            continue
        pair_sum = state[-2][2] + state[-1][2]
        for name in LEVEL_NAMES:
            total = forward[name][t] + reverse[name][t]
            assert abs(total - pair_sum) <= 1e-9 * max(1.0, abs(pair_sum)), (name, t)


# ================================================================ product: the reference CSV

def test_first_finite_level_0_618_anchor_on_the_reference_csv(online_tapes):
    # accepted public online path over the exact tape with explicit bounds + real SQLite;
    # the anchor 83084.39412 on bar 36 and the two supports 84352.00@13 / 81033.66@31 are
    # the frozen contract control and are asserted unchanged.
    bars = csv_tape_bars()
    tape = online_tapes('anchor', bars, CSV_HISTORY_START)
    times = csv_tape_times()
    out = tape.fib(bars[0][0], bars[-1][0], 'anchor')
    np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'), times)
    # what history the accepted path actually loaded, from the adapter's own request log:
    # from day_floor(first bar) to day_end(last bar) — here exactly the whole 999-bar tape.
    request = tape.source.requests[0]
    assert request.start == day_floor(times[0]) and request.end == day_end(times[-1])
    assert request.response_rows == BARS
    rows = product_levels(out)
    l618 = rows['level_0_618']
    finite = np.nonzero(~np.isnan(l618))[0]
    assert len(finite) and int(finite[0]) == CSV_FIRST_FIBONACCI_BAR, \
        f'first finite level_0_618 at {finite[:3] if len(finite) else None}'
    assert abs(float(l618[CSV_FIRST_FIBONACCI_BAR]) - CSV_FIRST_LEVEL_0_618) <= 1e-6
    assert abs(float(rows['level_0'][CSV_FIRST_FIBONACCI_BAR]) - CSV_SUPPORT_LOW[1]) <= 1e-6
    assert abs(float(rows['level_1'][CSV_FIRST_FIBONACCI_BAR]) - CSV_SUPPORT_HIGH[1]) <= 1e-6


def test_all_eleven_rows_match_the_independent_oracle_on_the_reference_csv(online_tapes):
    # accepted public online path over the exact tape with explicit bounds + real SQLite;
    # all 999 source OHLC bars and all 11 rows are compared against the independent oracle.
    bars = csv_tape_bars()
    tape = online_tapes('all11', bars, CSV_HISTORY_START)
    times = csv_tape_times()
    out = tape.fib(bars[0][0], bars[-1][0], 'all11')
    np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'), times)
    request = tape.source.requests[0]
    assert request.start == day_floor(times[0]) and request.end == day_end(times[-1])
    assert request.response_rows == BARS
    assert_levels_equal_rows(oracle_frame_levels(*csv_columns()), BARS, out,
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
def test_growing_prefixes_match_the_full_history_rows(profile, single_bar_online, online_tapes):
    """Every closed row of every prefix equals the full-history row (causal, stable), served
    through the accepted public online path over the exact tape with explicit bounds and real
    SQLite under lti_environment. A pool is bounded to the prefix's last bar, while the
    accepted day-grid loader may serve later bars of that same day. Strictly truncated
    sources are therefore needed separately to prove absence of future-data access."""
    deviation, pivot_legs, reverse = profile
    bars = csv_tape_bars()
    times = csv_tape_times()
    # the accepted online pattern for the first prefix (single_bar_online): a real LocalSource
    # over explicit bounds + real SQLite under lti_environment. The pool bounds carry exactly
    # one bar, and the adapter served exactly one bar — no future data exists for this prefix.
    # The accepted public answer below the day-grid warmup floor is LTIExceptionTooLittleData
    # (own diag/probeH), asserted here rather than masked.
    pool, bar, first_source = single_bar_online
    with pytest.raises(LTIExceptionTooLittleData):
        pool.FibonacciRetracement(SYMBOL, '1h', bar[0], bar[0], deviation=deviation,
                                  pivot_legs=pivot_legs, reverse=reverse)
    request = first_source.requests[0]
    assert request.start == day_floor(times[0]) and request.end == day_end(times[0])
    assert request.response_rows == 1
    # a dot-free source id: the accepted loader truncates a datasource name at '.'
    tape = online_tapes('pref' + ''.join(ch for ch in repr(profile) if ch.isalnum()), bars,
                        CSV_HISTORY_START)
    full = product_levels(tape.fib(bars[0][0], bars[-1][0], 'full', deviation=deviation,
                                   pivot_legs=pivot_legs, reverse=reverse))
    for size in range(2, BARS + 1):
        prefix = tape.open_pool(bars[0][0], bars[size - 1][0], f'p{size}', register=False)
        try:
            if size < PREFIX_COMPUTES_FROM:
                # below the accepted first-day grid warmup floor the public answer is the
                # documented LTIExceptionTooLittleData, not a silent all-NaN mask.
                with pytest.raises(LTIExceptionTooLittleData):
                    prefix.FibonacciRetracement(SYMBOL, '1h', deviation=deviation,
                                                pivot_legs=pivot_legs, reverse=reverse)
                continue
            out = prefix.FibonacciRetracement(SYMBOL, '1h', deviation=deviation,
                                              pivot_legs=pivot_legs, reverse=reverse)
            assert len(out) == size
            for name in LEVEL_NAMES:
                values = np.asarray(out.data[name], dtype=np.float64)
                want = full[name][:size]
                assert np.array_equal(np.isnan(values), np.isnan(want)), (name, size)
                finite = ~np.isnan(want)
                if finite.any():
                    np.testing.assert_allclose(values[finite], want[finite], rtol=1e-12,
                                               atol=0.0, err_msg=f'{name} at prefix {size}')
        finally:
            tape.close_pool(prefix)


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

def test_slice_uses_the_history_before_trim_and_subrange_refetches_on_its_own_axis(online_tapes):
    frame = manual_frame(VOL_HIGH, VOL_LOW)
    out = run_fib(frame)
    time = np.asarray(out.time)
    window = out[time[40]:time[100] + HOUR]
    assert len(window) == 61
    full = product_levels(out)
    for name, values in product_levels(window).items():
        np.testing.assert_array_equal(values, full[name][40:101], name)

    # FIX1: the 04:00 warmup sub-frame goes through the accepted public online path with
    # explicit bounds (an offline pool starting mid-day hits the accepted core's day-floor
    # ValueError). What the accepted path actually does, pinned from its own adapter request
    # log rather than assumed (own diag/probeF): it requests from floor(begin, 'D') to
    # floor(end, 'D') end-of-day, so the FULL 15-bar warm history (available from 00:00) is
    # loaded as prior history, the calculation uses that prior history before the trim, and
    # the answer comes on exactly the requested window bars 04:00..14:00. The window rows
    # therefore equal the oracle on the loaded prefix — and NOT an oracle re-warmed from the
    # window start alone (that hypothesis differs: warm-up from 04:00 keeps every row NaN).
    warm = manual_frame(WARM_HIGH, WARM_LOW)
    warm_bars = tape_bars_of(warm)
    warm_times = np.array([b[0] for b in warm_bars], dtype='datetime64[ms]')
    tape = online_tapes('warm', warm_bars, '2024-01-01')
    sub = tape.fib(warm_times[4], warm_times[14], 'warmsub', deviation=WARM_DEV, pivot_legs=2)
    np.testing.assert_array_equal(np.asarray(sub.time, dtype='datetime64[ms]'), warm_times[4:15])
    request = tape.source.requests[0]
    assert request.start == day_floor(warm_times[4]) and request.end == day_end(warm_times[14])
    assert request.response_rows == len(WARM_HIGH)
    h, l, c = lists_of(warm)
    loaded = oracle_frame_levels(h, l, c, deviation=WARM_DEV, pivot_legs=2)
    assert_levels_equal_rows({name: list(loaded[name][4:15]) for name in LEVEL_NAMES}, 11, sub,
                             where='subrange warmup tape on the loaded day-floor prefix')
    own = oracle_frame_levels(h[4:], l[4:], c[4:], deviation=WARM_DEV, pivot_legs=2)
    assert any(not np.array_equal(np.isnan(sub.data[name]), np.isnan(np.asarray(own[name],
                                                                                dtype=np.float64)))
               for name in LEVEL_NAMES), \
        'the window must use the prior day-floor history, not its own re-warmup'

    # The same guarantee on the multi-day CSV tape, where the three history hypotheses are
    # distinguishable: a pool bounded to bars 400..500 answers on its own 101 bars and its
    # rows equal the independent oracle computed from exactly the day floor of bar 400
    # (bar 391). Neither the whole-tape prefix nor an exact-window warmup reproduces them,
    # so the loaded history is the day grid from floor(begin), independently verified.
    times = csv_tape_times()
    assert day_floor(times[400]) == times[391]
    csv_tape = online_tapes('csvsub', csv_tape_bars(), CSV_HISTORY_START)
    sub2 = csv_tape.fib(times[400], times[500], 'csv400')
    np.testing.assert_array_equal(np.asarray(sub2.time, dtype='datetime64[ms]'),
                                  times[400:501])
    request = csv_tape.source.requests[0]
    assert request.start == day_floor(times[400]) and request.end == day_end(times[500])
    assert request.response_rows == int(np.count_nonzero(
        (times >= day_floor(times[400])) & (times <= day_end(times[500]))))
    hc, lc, cc = csv_columns()
    level = 'level_0_618'
    got = np.asarray(sub2.data[level], dtype=np.float64)

    def rows_from(start_bar):
        off = 400 - start_bar
        orow = oracle_frame_levels(hc[start_bar:501], lc[start_bar:501], cc[start_bar:501])
        return np.asarray(orow[level], dtype=np.float64)[off:off + 101]

    from_floor = rows_from(391)
    assert np.array_equal(np.isnan(got), np.isnan(from_floor))
    np.testing.assert_allclose(got[~np.isnan(from_floor)], from_floor[~np.isnan(from_floor)],
                               rtol=1e-12, atol=0.0)

    def same(a, b):
        return (np.array_equal(np.isnan(a), np.isnan(b))
                and np.allclose(a[~np.isnan(b)], b[~np.isnan(b)], rtol=1e-12, atol=0.0))

    assert not same(got, rows_from(400)), 'not an exact-window warmup'
    assert not same(got, rows_from(0)), 'not a slice of the whole-tape computation'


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
        # a full cyclic gc pass must NOT destroy the pool behind the result's weakref while
        # this test (the intended owner) is alive: run_fib registered it with the fixture-
        # owned _HELPER_POOLS owner; without it this line fails exactly like the accepted-
        # 051 run_new helper (evidence diag/probe4, own diag/probeG).
        gc.collect()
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


def test_result_plot_survives_a_full_gc_pass_while_the_owner_fixture_lives():
    """Added FIX1 control for the weakref pool-lifecycle family.

    Without the explicit owner in run_fib/_helper_pool_owner, the unregistered pool is
    unreachable and a full gc pass collects it, after which out.plot() raises
    LTIException("Can't get the prices. The Indicators object has been destroyed.") —
    reproduced deterministically in own diag/probeG and in the accepted-evidence
    diag/probe4 for the 051 run_new helper. With the fixture-owned owner, the same gc
    pass must be harmless and the plot must draw."""
    out = run_fib(manual_frame(ASC_HIGH, ASC_LOW))
    gc.collect()
    try:
        figure = out.plot()
        assert any(len(axis.get_lines()) > 0 for axis in figure.axes), \
            'the plotted figure must draw with the pool surviving the gc pass'
        assert out.source_ohlcv().time is not None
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
