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
  [FIX2: that assertion of the loader's arithmetic as the product's contract is withdrawn — the
  canon defines the answer before the second accepted point, see the FIX2 section below.]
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

TASK-052 FIX2 (tests-only regression coverage for the four reproduced public defects,
2026-11-24, base 80e275fc00a877a2a1a513a33d83e7f325043e9d; expectations derived from the
approved canon and the reviewer's literal witnesses under
evidence/TASK-052-fix1-review-20261124/ (REPORT.md, witness.py, literal-witness.json,
observations.json), never from any implementation):

1. HIGH — history start offset. The same fifteen candles starting at 00:00 and at 17:00 UTC
   must give identical relative masks and values for all eleven rows, both `reverse` forms.
   A missing previous close means high−low for the FIRST REAL true range, so the Wilder seed
   and the recursion count actual observations, not calendar padding slots. Nodes:
   test_the_same_candles_give_the_same_rows_at_midnight_and_at_1700_utc[...],
   test_the_atr_recurrence_counts_actual_observations_at_1700_utc[...] (a tape where a
   padding-shifted ATR changes the accepted pair, i.e. the row VALUES, at bars 12..18 and, for
   reverse=True, through bar 21),
   test_offline_warm_tape_at_1700_utc_matches_the_midnight_rows, and the base-GREEN oracle
   control test_padded_grid_atr_is_distinguishable_from_the_actual_observations.
2. HIGH — short physically truncated histories. A source that physically holds only the first
   N candles must answer N timestamps and eleven float64 rows (all NaN while no pair exists),
   instead of LTIExceptionTooLittleData, which the FIX1 nodes wrongly demanded for N < 8.
   FIX2 replaces those expectations in test_growing_prefixes_match_the_full_history_rows and
   adds test_strictly_truncated_prefixes_answer_on_the_available_axis[...] plus
   test_source_read_errors_reach_the_caller_instead_of_an_all_nan_result. The prefix >= 8
   causal comparisons against the independent oracle are preserved unchanged.
3. MEDIUM — the ordinary public offline call. `Indicators(csv_frame()).FibonacciRetracement()`
   over the accepted 999-row frame that starts at 17:00 must return the full actual axis, all
   eleven oracle rows and the 83084.39412@36 anchor, and an offline sub-range must use the
   table's own history before the trim:
   test_offline_call_on_the_accepted_csv_frame_returns_the_full_axis,
   test_offline_subrange_uses_the_available_table_history_before_the_trim.
   The accepted core's offline *one-row* constructor limitation is not exercised here and is
   not claimed to change; the supported one-row route under test is the public online one.
4. MEDIUM — parameter validation before the type narrowing. A finite negative value that
   narrows to -0.0 must still be rejected, and both signs of a Python integer beyond the
   float range must raise LTIExceptionBadParameterValue naming `deviation` (no unhandled
   OverflowError, no giant-integer formatting) before any OHLCV read or cache write, on a
   cold and on a warm pool:
   test_extended_precision_negative_deviation_is_rejected_before_the_float_narrowing,
   test_rejected_deviation_never_touches_the_source_or_the_cache[...],
   test_deviation_rejection_names_the_parameter_and_does_not_format_the_value[...],
   while test_huge_pivot_legs_beyond_the_float_range_is_still_accepted and
   test_valid_deviation_values_still_compute_after_the_sign_check forbid over-narrowing.

On this unchanged production HEAD the new product nodes are the honest RED baseline for the
four defects (own evidence run TASK-052-fix2-independent-tests-20261124); the oracle,
mutation, fixture and offset-invariance *control* nodes are GREEN, and every previously
passing node in this file keeps its ID and its expectation unless the canon shows that
expectation to be wrong — which is the case only for the prefix N < 8 exception demands that
node 2 above replaces. A standalone online day-floor pool is the history the adapter of that
pool actually serves; it is not the full source archive, and no node here assumes otherwise.
"""
import csv
import functools
import gc
import hashlib
import importlib
import json
import math
import sys
from fractions import Fraction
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
                                                LTIExceptionQuotationDataNotFound)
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

def true_range(high, low, close, missing_first_predecessor=False):
    """Pine ta.tr: first bar high-low, then max(h-l, |h-prev_close|, |l-prev_close|).

    missing_first_predecessor=True is a NAMED MUTATION used only by the controls below: it
    models what a NaN-padded calendar grid does to the first real candle — that candle's
    predecessor slot is padding, so its true range becomes NaN instead of the contract's
    high-low. The contract rule (the default) has no such option.
    """
    out = []
    for i in range(len(high)):
        if i == 0:
            out.append(NAN if missing_first_predecessor else high[i] - low[i])
        else:
            pc = close[i - 1]
            out.append(max(high[i] - low[i], abs(high[i] - pc), abs(low[i] - pc)))
    return out


def atr_wilder_skipping_missing(tr, length=ATR_LENGTH):
    """Wilder smoothing over the AVAILABLE ranges only (a NaN-padded grid's own view).

    The seed is the mean of the first `length` non-NaN ranges and the recursion continues over
    the non-NaN observations, so one undefined leading range shifts the whole warmup by one
    observation. Like `true_range(missing_first_predecessor=True)` this exists only as a named
    mutation control: the contract warms up on the actual observations.
    """
    out = [NAN] * len(tr)
    available = [i for i, value in enumerate(tr) if not math.isnan(value)]
    if len(available) < length:
        return out
    seed_at = available[length - 1]
    out[seed_at] = sum(tr[i] for i in available[:length]) / length
    for i in range(seed_at + 1, len(tr)):
        if math.isnan(tr[i]):
            continue
        out[i] = out[i - 1] + (tr[i] - out[i - 1]) / length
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
                   atr_seed='mean', atr_warmup=0, atr_padded_grid=False):
    """Accepted-point list after every closed bar; per-prefix states, lookahead impossible.

    atr_padded_grid=True is the FIX2 named mutation described on `true_range` and
    `atr_wilder_skipping_missing`; the contract path (the default) warms up on the actual
    observations of the tape it is given, wherever that tape starts.
    """
    high = [float(v) for v in high]
    low = [float(v) for v in low]
    close = [float(v) for v in close]
    if atr_padded_grid:
        atr = atr_wilder_skipping_missing(true_range(high, low, close,
                                                     missing_first_predecessor=True))
    else:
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


def offline_pool(frame):
    """A public OFFLINE pool kept by the fixture-owned owner while the node reads its results.

    `run_fib` hides the pool, but the FIX2 offline nodes must issue several calls (full axis,
    `reverse`, an explicit sub-range) against one and the same pool, because the requirement
    under test is that the sub-range uses the history this pool's table already holds.
    """
    pool = Indicators(frame, print_log=False)
    _HELPER_POOLS.append(pool)
    return pool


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


def columns_of_bars(bars):
    """High / low / close lists of raw LocalSource tape tuples, in tape order, untransformed."""
    return ([float(b[2]) for b in bars], [float(b[3]) for b in bars], [float(b[4]) for b in bars])


def tape_times(bars):
    return np.array([b[0] for b in bars], dtype='datetime64[ms]')


def offset_tape_bars(highs, lows, offset_hour, close_ratio=0.75):
    """The literal candles of `manual_frame` as raw LocalSource tuples, shifted by `offset_hour`.

    Offset 0 puts the first candle at midnight, offset 17 at 17:00 UTC of the same day: the
    same real candles, only a different position inside the loader's day grid.
    """
    low = np.asarray(lows, dtype=np.float64)
    high = np.asarray(highs, dtype=np.float64)
    span = high - low
    times = START + HOUR * np.arange(offset_hour, offset_hour + len(low))
    return [(times[i], float(low[i] + (1.0 - close_ratio) * span[i]), float(high[i]),
             float(low[i]), float(low[i] + close_ratio * span[i]), 7.0)
            for i in range(len(low))]


CSV_HISTORY_START = '2026-10-11'   # the day of the tape's first bar (17:00 UTC)


def day_floor(time):
    """00:00.000 UTC of the day containing `time` — the accepted full_data bound floor."""
    return time.astype('datetime64[D]').astype('datetime64[ms]')


def day_end(time):
    """23:59:59.999 of the day containing `time` — the accepted full_data ceiling bound."""
    return day_floor(time) + np.timedelta64(1, 'D') - np.timedelta64(1, 'ms')


# The CSV's first bar sits at 17:00, so pools ending inside the first day load the 24-slot
# day-1 grid: 17 calendar slots in front of the first real candle. Those slots are what a
# warmup must look through, not extra observations — FIX2 removed this file's old
# PREFIX_COMPUTES_FROM = 8 constant, which encoded the loader's arithmetic (a smoothing floor of
# 18 + 10 grid positions) as if it were the contract's minimum history. The contract minimum is
# whatever the served candles provide: below the second accepted point the answer is the actual
# axis with eleven undefined rows (see test_strictly_truncated_prefixes_answer_on_the_..._axis).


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
# its accepted pair: low 10.0 at bar 2 (confirmed on 4) and high 10.35 at bar 7 (confirmed on 9)
WARM_SUPPORT_LOW = (2, 10.0)
WARM_SUPPORT_HIGH = (7, 10.35)
# the reviewer's literal witnesses for the first defined row, one per orientation (4 decimals)
WARM_LEVEL_0_618 = {False: 10.1337, True: 10.2163}

# offset tape O (FIX2 defect 1, the VALUES of the rows): 26 candles whose accepted pair at
# bars 12..21 depends on the ATR VALUE, so an ATR warmed on one observation too few relocates
# B from the low 99.0@8 to the high 103.65@10 and changes all eleven rows at bars 12..18, while
# the first defined row (bar 10) stays the same. Both numbers below come from this file's own
# oracle, never from the product (test_padded_grid_atr_is_distinguishable... pins them).
PAD_HIGH = [104.0, 105.5, 105.65, 107.15, 108.0, 105.5, 103.0, 102.5, 102.0, 102.5, 103.65,
            101.5, 100.65, 100.15, 99.65, 100.5, 102.0, 98.15, 99.65, 101.5, 105.0, 101.5,
            101.65, 104.5, 103.65, 106.5]
PAD_LOW = [101.0, 104.5, 105.35, 106.85, 105.0, 104.5, 102.0, 99.5, 99.0, 99.5, 103.35, 100.5,
           100.35, 99.85, 99.35, 99.5, 99.0, 97.85, 99.35, 100.5, 102.0, 100.5, 101.35, 103.5,
           103.35, 103.5]
PAD_DEV = 2.0
PAD_LEGS = 2
PAD_FIRST = 10                        # first defined row of the contract rows
PAD_DISCRIMINATING = (12, 18)         # all eleven rows disagree with the padded mutation here
PAD_LEVEL_0 = {False: (99.0, 103.65), True: (108.0, 99.0)}   # (contract, padded-grid mutation)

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
    'padded calendar grid ATR': dict(atr_padded_grid=True),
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
                              'warm': (2.0, 2), 'seed': (2.0, 2), 'pad26': (2.0, 2)}


@pytest.mark.parametrize('mutant', sorted(MUTANT_DATASETS),
                         ids=sorted(MUTANT_DATASETS))
def test_each_named_mutation_fails_to_reproduce_the_contract(mutant):
    """A wrong rule must visibly change some row: keeps every product check non-vacuous."""
    kwargs = MUTANT_DATASETS[mutant]
    datasets = {'csv': csv_columns(),
                'vol': lists_of(manual_frame(VOL_HIGH, VOL_LOW)),
                'double': lists_of(manual_frame(DOUBLE_HIGH, DOUBLE_LOW)),
                'warm': lists_of(manual_frame(WARM_HIGH, WARM_LOW)),
                'seed': lists_of(seed_frame()),
                'pad26': lists_of(manual_frame(PAD_HIGH, PAD_LOW))}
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


@pytest.mark.parametrize('kind', ['large-integers', 'subnormal-longdouble'])
@pytest.mark.parametrize('descending', [False, True], ids=['forward-order', 'reverse-order'])
def test_distinct_accepted_deviations_keep_exact_values_in_cached_metadata(kind, descending):
    """Numeric rounding for the formula must not erase the accepted argument or its cache key."""
    native_subnormals = ()
    if kind == 'large-integers':
        pair = (2 ** 53, 2 ** 53 + 1)
    else:
        info = np.finfo(np.longdouble)
        double = np.finfo(np.float64)
        subnormal = np.longdouble(info.smallest_subnormal)
        assert Fraction(*subnormal.as_integer_ratio()) == Fraction(2) ** (info.minexp - info.nmant)
        if info.minexp - info.nmant < double.minexp - double.nmant:
            pair = (np.longdouble(0), subnormal)
        else:
            # The native subnormal survives float conversion. The mixed pair supplies the collision.
            native_subnormals = (subnormal,)
            assert 0.0 < float(subnormal) < np.finfo(np.float64).tiny
            pair = (np.longdouble(2 ** 54), 2 ** 54 + 1)
    exact_pair = tuple(Fraction(*value.as_integer_ratio()) for value in pair)
    assert exact_pair[0] != exact_pair[1]
    assert float(pair[0]) == float(pair[1]), 'the inputs deliberately share one float64 value'
    ordered = tuple(reversed(pair)) if descending else pair
    frame = csv_frame()
    time = frame['time'].to_numpy('datetime64[ms]')
    pool = offline_pool(frame)
    results = []
    for value in (*ordered, *ordered, *native_subnormals, *native_subnormals):
        out = pool.FibonacciRetracement(deviation=value)
        saved = out.data['parameters']['deviation']
        exact = Fraction(*value.as_integer_ratio())
        assert Fraction(*saved.as_integer_ratio()) == exact, (kind, descending, exact)
        results.append((out, exact))
    keys = _fib_cache_keys(pool)
    assert len(keys) == 2 + len(native_subnormals), 'unequal arguments must have separate cached metadata'
    for out, exact in results:
        saved = out.data['parameters']['deviation']
        assert Fraction(*saved.as_integer_ratio()) == exact
        np.testing.assert_array_equal(out.time, time)
    for name in LEVEL_NAMES:
        np.testing.assert_array_equal(results[0][0].data[name], results[1][0].data[name])
    if native_subnormals:
        expected = oracle_frame_levels(*csv_columns(), deviation=float(subnormal))
        for out, _ in results[-2:]:
            assert_levels_equal_rows(expected, len(time), out, where='native longdouble subnormal')


@pytest.mark.parametrize('descending', [False, True], ids=['forward-order', 'reverse-order'])
def test_mixed_numpy_float_and_integer_keep_exact_cached_metadata(descending):
    pair = (np.float64(2 ** 115), 2 ** 115 + 2 ** 61 - 1)
    assert int(pair[0]) != int(pair[1])
    assert hash(pair[0]) == hash(pair[1]), 'this pair reproduces the scalar dictionary collision'
    ordered = tuple(reversed(pair)) if descending else pair
    pool = offline_pool(csv_frame())
    outputs = []
    for requested in (*ordered, *ordered):
        out = pool.FibonacciRetracement(deviation=requested)
        saved = out.data['parameters']['deviation']
        assert int(saved) == int(requested)
        assert '_deviation_identity' not in out.data['parameters']
        outputs.append((out, requested))
    assert len([key for key in pool.cache if key[0] == 'FibonacciRetracement']) == 2
    assert all(int(out.data['parameters']['deviation']) == int(requested)
               for out, requested in outputs)
    for name in LEVEL_NAMES:
        np.testing.assert_array_equal(outputs[0][0].data[name], outputs[1][0].data[name])


def test_equal_deviations_of_different_numeric_types_share_one_cache_entry():
    pool = offline_pool(csv_frame())
    for requested in (3, 3.0, np.int64(3), np.float32(3), np.float64(3), np.longdouble(3)):
        out = pool.FibonacciRetracement(deviation=requested)
        assert int(out.data['parameters']['deviation']) == 3
    assert len([key for key in pool.cache if key[0] == 'FibonacciRetracement']) == 1


@pytest.mark.parametrize('longdouble_first', [False, True],
                         ids=['int-first', 'longdouble-first'])
def test_equal_exact_int_and_longdouble_share_one_cache_entry(longdouble_first):
    wide = np.finfo(np.longdouble).nmant > np.finfo(np.float64).nmant
    lower = 2 ** 53
    integer, neighbor = (lower + 1, lower) if wide else (lower, lower + 1)
    extended = np.longdouble(str(integer))
    assert extended.as_integer_ratio() == (integer, 1)
    assert neighbor != integer and float(neighbor) == float(extended)
    # Keep the original float neighbor on the wide ABI, and request its exact int too.
    neighbors = (float(neighbor), float(neighbor), neighbor, neighbor) if wide else (neighbor, neighbor)

    pair = (extended, integer) if longdouble_first else (integer, extended)
    frame = csv_frame()
    time = frame['time'].to_numpy('datetime64[ms]')
    expected_rows = oracle_frame_levels(*csv_columns(), deviation=integer)
    pool = offline_pool(frame)
    outputs = []
    counts = []
    cached = {}
    # The neighboring number shares the rounded formula input and needs its own cache entry.
    for requested in (*pair, *pair, *neighbors):
        out = pool.FibonacciRetracement(deviation=requested)
        assert all(pool.cache[key] is item for key, item in cached.items())
        cached = {key: pool.cache[key] for key in _fib_cache_keys(pool)}
        counts.append(len(cached))
        outputs.append((out, requested.as_integer_ratio()))
        assert out.time.dtype == time.dtype
        np.testing.assert_array_equal(out.time, time)
        for name in LEVEL_NAMES:
            assert out.data[name].dtype == np.dtype('float64'), name
        assert_levels_equal_rows(expected_rows, len(time), out, where=type(requested).__name__)

    for out, expected in outputs:
        saved = out.data['parameters']['deviation']
        exact = (int(saved), 1) if isinstance(saved, (int, np.integer)) else saved.as_integer_ratio()
        assert exact == expected
    assert counts == [1, 1, 1, 1] + [2] * len(neighbors)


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


# ======================================= product: the same candles at any start of history
# FIX2 defect 1 (HIGH). The contract fixes the ATR warmup on the ACTUAL observations of the
# history that is served: a missing previous close means high−low for the FIRST REAL true
# range, so the Wilder seed lands on the tenth real candle and the recursion runs from there.
# The accepted loader may prepend calendar slots in front of the first candle of the day it
# floors a request to (the accepted CSV tape starts at 17:00 for exactly that reason), and a
# calendar slot is not an observation: feeding padding into the warmup moves the seed, delays
# every confirmation and, on tape O below, relocates the accepted pair itself. Reproduced by
# the reviewer with 15 candles at 00:00 and at 17:00 UTC — see
# evidence/TASK-052-fix1-review-20261124/{witness.py,literal-witness.json}.


def test_padded_grid_atr_is_distinguishable_from_the_actual_observations():
    """Base-GREEN control for the three nodes below: the named 'padded calendar grid ATR'
    mutation must be distinguishable from the contract on both offset tapes and in both
    orientations, otherwise those nodes could pass while the defect stays in place.

    Tape W (15 candles) separates on the MASK: the contract confirms the pair on the ATR seed
    bar 9, the mutation first defines a row on bar 14 and leaves rows 9..13 undefined — the
    shape the reviewer observed on the product. Tape O (26 candles) separates on the VALUES:
    both warmups define their first row on bar 10, but from bar 12 the mutation has relocated
    the pair, so all eleven rows disagree through bar 18. Every number here is this file's own
    oracle arithmetic; the product is not read.
    """
    tapes = {'warm': (lists_of(manual_frame(WARM_HIGH, WARM_LOW)),
                      (WARM_DEV, 2), WARM_FIRST),
             'pad26': (lists_of(manual_frame(PAD_HIGH, PAD_LOW)),
                       (PAD_DEV, PAD_LEGS), PAD_FIRST)}
    for tape_name, (data, (deviation, legs), first) in tapes.items():
        for reverse in (False, True):
            params = dict(deviation=deviation, pivot_legs=legs, reverse=reverse)
            contract = oracle_frame_levels(*data, **params)
            padded = oracle_frame_levels(*data, atr_padded_grid=True, **params)
            first_contract = next((i for i, v in enumerate(contract['level_0'])
                                   if not math.isnan(v)), None)
            first_padded = next((i for i, v in enumerate(padded['level_0'])
                                 if not math.isnan(v)), None)
            assert first_contract == first, (tape_name, reverse, first_contract)
            if tape_name == 'warm':
                assert first_padded == first + 5, (reverse, first_padded)
                assert all(math.isnan(padded[name][bar]) for name in LEVEL_NAMES
                           for bar in range(first, first + 5)), reverse
                assert all(not math.isnan(contract[name][bar]) for name in LEVEL_NAMES
                           for bar in range(first, len(WARM_LOW))), reverse
            else:
                assert first_padded == first, (reverse, first_padded)
                contract_level_0, padded_level_0 = PAD_LEVEL_0[reverse]
                begin, end = PAD_DISCRIMINATING
                for bar in range(begin, end + 1):
                    assert all(not math.isclose(padded[name][bar], contract[name][bar],
                                                rel_tol=1e-12) for name in LEVEL_NAMES), bar
                    assert contract['level_0'][bar] == contract_level_0, (reverse, bar)
                    assert padded['level_0'][bar] == padded_level_0, (reverse, bar)


@pytest.mark.parametrize('reverse', [pytest.param(False, id='forward'),
                                     pytest.param(True, id='reverse')])
def test_the_same_candles_give_the_same_rows_at_midnight_and_at_1700_utc(reverse, online_tapes):
    """Eleven rows, masks and values, on one shared RELATIVE axis for both start offsets.

    Both pools are served by their own real adapter over exactly the same 15 candles with a
    real SQLite database, so the 17:00 pool is loaded from the midnight day floor (17 calendar
    slots in front of the first candle) while the midnight pool has none. The contract answers
    on the actual candles in both cases: rows 0..8 undefined, the pair (low 10.0@2 confirmed on
    4, high 10.35@7 confirmed on 9) from bar 9 to the end, and the reviewer's literal witnesses
    10.1337 forward / 10.2163 reverse for level_0_618 on bar 9.
    """
    data = lists_of(manual_frame(WARM_HIGH, WARM_LOW))
    oracle = oracle_frame_levels(*data, deviation=WARM_DEV, pivot_legs=2, reverse=reverse)
    got = {}
    for offset in (0, 17):
        bars = offset_tape_bars(WARM_HIGH, WARM_LOW, offset)
        times = tape_times(bars)
        tape = online_tapes(f'warmoff{offset}', bars, '2024-01-01')
        out = tape.fib(times[0], times[-1], f'warmoff{offset}', deviation=WARM_DEV, pivot_legs=2,
                       reverse=reverse)
        np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'), times)
        request = tape.source.requests[0]
        assert request.start == day_floor(times[0]) and request.end == day_end(times[-1])
        assert request.response_rows == len(WARM_LOW), 'only these candles exist for the adapter'
        assert_levels_equal_rows(oracle, len(WARM_LOW), out,
                                 where=f'warm tape served at {offset}:00 UTC')
        got[offset] = product_levels(out)
    for name in LEVEL_NAMES:
        midnight, shifted = got[0][name], got[17][name]
        assert np.array_equal(np.isnan(midnight), np.isnan(shifted)), (name, 'mask differs')
        np.testing.assert_allclose(midnight, shifted, rtol=1e-12, atol=0.0, equal_nan=True,
                                   err_msg=f'{name} differs between 00:00 and 17:00 UTC')
    table = hand_table(WARM_SUPPORT_LOW[1], WARM_SUPPORT_HIGH[1], reverse)
    witness = WARM_LEVEL_0_618[reverse]
    for offset in (0, 17):
        for name in LEVEL_NAMES:
            values = [float(v) for v in got[offset][name]]
            assert all(math.isnan(v) for v in values[:WARM_FIRST]), (offset, name, values[:9])
            held = values[WARM_FIRST:]
            assert held and not any(math.isnan(v) for v in held), (offset, name, held[:3])
            assert all(v == held[0] for v in held), (offset, name, held)
            assert abs(held[0] - table[name]) <= 1e-9, (offset, name, held[0], table[name])
        assert abs(got[offset]['level_0_618'][WARM_FIRST] - witness) <= 1e-9, (
            offset, got[offset]['level_0_618'][WARM_FIRST], witness)


@pytest.mark.parametrize('reverse', [pytest.param(False, id='forward'),
                                     pytest.param(True, id='reverse')])
def test_the_atr_recurrence_counts_actual_observations_at_1700_utc(reverse, online_tapes):
    """The Wilder recursion must consume the actual candles, not the grid slots in front.

    Tape O is built so the two warmups disagree on the accepted pair, i.e. on the row VALUES:
    the contract keeps (A = high 108.0@4, B = low 99.0@8) through bars 12..18, while an ATR
    seeded one observation late accepts the high 103.65@10 as the new B there. Both pools answer
    on the same 26 candles, the first defined row is bar 10 for both offsets, and the padded
    mutation is additionally rejected row by row at the discriminating bars.
    """
    data = lists_of(manual_frame(PAD_HIGH, PAD_LOW))
    oracle = oracle_frame_levels(*data, deviation=PAD_DEV, pivot_legs=PAD_LEGS, reverse=reverse)
    got = {}
    for offset in (0, 17):
        bars = offset_tape_bars(PAD_HIGH, PAD_LOW, offset)
        times = tape_times(bars)
        tape = online_tapes(f'padoff{offset}', bars, '2024-01-01')
        out = tape.fib(times[0], times[-1], f'padoff{offset}', deviation=PAD_DEV,
                       pivot_legs=PAD_LEGS, reverse=reverse)
        assert len(out) == len(PAD_HIGH)
        np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'), times)
        assert tape.source.requests[0].response_rows == len(PAD_HIGH)
        assert_levels_equal_rows(oracle, len(PAD_HIGH), out,
                                 where=f'tape O served at {offset}:00 UTC')
        got[offset] = product_levels(out)
    for name in LEVEL_NAMES:
        assert np.array_equal(np.isnan(got[0][name]), np.isnan(got[17][name])), name
        np.testing.assert_allclose(got[0][name], got[17][name], rtol=1e-12, atol=0.0,
                                   equal_nan=True, err_msg=name)
    contract_level_0, padded_level_0 = PAD_LEVEL_0[reverse]
    begin, end = PAD_DISCRIMINATING
    for offset in (0, 17):
        values = [float(v) for v in got[offset]['level_0']]
        first = next((i for i, v in enumerate(values) if not math.isnan(v)), None)
        assert first == PAD_FIRST, (offset, first)
        for bar in range(begin, end + 1):
            assert abs(values[bar] - contract_level_0) <= 1e-9, (offset, bar, values[bar])
            assert abs(values[bar] - padded_level_0) > 1e-6, (offset, bar, values[bar])
            for name in LEVEL_NAMES:
                assert abs(float(got[offset][name][bar]) - float(oracle[name][bar])) <= 1e-9, (
                    offset, bar, name)


def test_offline_warm_tape_at_1700_utc_matches_the_midnight_rows():
    """The same requirement on the ordinary public OFFLINE call over one DataFrame.

    `Indicators(frame).FibonacciRetracement()` is the usage README documents, and the accepted
    CSV tape itself starts at 17:00, so a frame whose first candle is not at midnight is the
    normal case, not an exotic one. Rows, masks and the axis must not depend on the offset; on
    this HEAD the 17:00 frame never reaches the calculation at all (the accepted core day-floor
    slice raises a bare ValueError), which is the same public defect family as node 3 below.
    """
    data = lists_of(manual_frame(WARM_HIGH, WARM_LOW))
    for reverse in (False, True):
        oracle = oracle_frame_levels(*data, deviation=WARM_DEV, pivot_legs=2, reverse=reverse)
        rows = {}
        for offset in (0, 17):
            frame = manual_frame(WARM_HIGH, WARM_LOW, start=START + HOUR * offset)
            out = run_fib(frame, deviation=WARM_DEV, pivot_legs=2, reverse=reverse)
            np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'),
                                          frame['time'].to_numpy('datetime64[ms]'))
            assert_levels_equal_rows(oracle, len(WARM_LOW), out,
                                     where=f'offline warm tape at {offset}:00 UTC')
            rows[offset] = product_levels(out)
        for name in LEVEL_NAMES:
            assert np.array_equal(np.isnan(rows[0][name]), np.isnan(rows[17][name])), name
            np.testing.assert_allclose(rows[0][name], rows[17][name], rtol=1e-12, atol=0.0,
                                       equal_nan=True, err_msg=name)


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
    accepted day-grid loader may serve later bars of that same day; causality makes that
    harmless, and the strictly truncated nodes below prove no future bar is ever needed.

    FIX2 replaces this node's expectation for the shortest prefixes. The contract states the
    answer before the second accepted point — the actual axis with eleven undefined rows — so a
    pool that cannot complete the ATR warmup must return it instead of raising
    LTIExceptionTooLittleData; the FIX1 node demanded that exception below 8 candles, which is
    the wrong answer (own probe and evidence/TASK-052-fix1-review-20261124/observations.json
    show the request being refused inside `iema_calculate` after the OHLCV was already served).
    """
    deviation, pivot_legs, reverse = profile
    bars = csv_tape_bars()
    times = csv_tape_times()
    # the accepted online pattern for the one-bar history (single_bar_online): a real
    # LocalSource, explicit pool bounds and a real SQLite file. The adapter holds and served
    # exactly one bar, so this is the supported public one-row route: one timestamp plus eleven
    # float64 rows that are NaN.
    pool, bar, first_source = single_bar_online
    only = pool.FibonacciRetracement(SYMBOL, '1h', bar[0], bar[0], deviation=deviation,
                                     pivot_legs=pivot_legs, reverse=reverse)
    assert len(only) == 1
    np.testing.assert_array_equal(np.asarray(only.time, dtype='datetime64[ms]'),
                                  np.array([bar[0]], dtype='datetime64[ms]'))
    for name in LEVEL_NAMES:
        values = np.asarray(only.data[name])
        assert values.dtype == np.dtype('float64') and len(values) == 1, name
        assert math.isnan(float(values[0])), name
    request = first_source.requests[0]
    assert request.start == day_floor(times[0]) and request.end == day_end(times[0])
    assert request.response_rows == 1
    # a dot-free source id: the accepted loader truncates a datasource name at '.'
    tape = online_tapes('pref' + ''.join(ch for ch in repr(profile) if ch.isalnum()), bars,
                        CSV_HISTORY_START)
    full = product_levels(tape.fib(bars[0][0], bars[-1][0], 'full', deviation=deviation,
                                   pivot_legs=pivot_legs, reverse=reverse))
    for size in range(1, BARS + 1):
        prefix = tape.open_pool(bars[0][0], bars[size - 1][0], f'p{size}', register=False)
        try:
            out = prefix.FibonacciRetracement(SYMBOL, '1h', deviation=deviation,
                                              pivot_legs=pivot_legs, reverse=reverse)
            assert len(out) == size
            np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'),
                                          times[:size])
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


STRICT_PREFIX_SIZES = [pytest.param(size, id=f'physically-{size}-bars') for size in
                       (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 37, 38, 100, 501)]


@pytest.mark.parametrize('size', STRICT_PREFIX_SIZES)
def test_strictly_truncated_prefixes_answer_on_the_available_axis(size, online_tapes):
    """A source that physically holds only the first N candles must answer N timestamps.

    Each node installs its own real adapter loaded with exactly the prefix (so no later bar of
    the same day exists to borrow) and its own SQLite file, then compares both public profiles —
    defaults and deviation=0 / pivot_legs=2 / reverse=True — against this file's oracle over
    exactly those candles. For N <= 9 no accepted pair can exist yet, so the required answer is
    the whole axis with eleven float64 rows that are entirely NaN. The same pools keep serving
    the public OHLCV over N rows, which is the axis those rows sit on.
    """
    bars = csv_tape_bars()[:size]
    times = tape_times(bars)
    tape = online_tapes(f'trunc{size}', bars, CSV_HISTORY_START)
    # the adapter really holds nothing but the prefix: every column has exactly `size` values
    assert all(len(column) == size for column in tape.source.states[0][(SYMBOL, '1h')])
    pool = tape.open_pool(times[0], times[-1], f'phys{size}')
    assert len(pool.OHLCV(SYMBOL, '1h')) == size
    for params in (dict(), dict(deviation=0.0, pivot_legs=2, reverse=True)):
        out = pool.FibonacciRetracement(SYMBOL, '1h', **params)
        assert len(out) == size, (params, len(out))
        np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'), times)
        assert sorted(out.data_keys()) == sorted(['time', *LEVEL_NAMES])
        rows = product_levels(out)
        for name in LEVEL_NAMES:
            assert rows[name].dtype == np.dtype('float64') and len(rows[name]) == size, name
        assert_levels_equal_rows(oracle_frame_levels(*columns_of_bars(bars), **params), size,
                                 out, where=f'physically truncated prefix {size} {params}')
        if size <= ATR_LENGTH - 1:
            for name in LEVEL_NAMES:
                assert np.isnan(rows[name]).all(), (size, name)
    for request in tape.source.requests:
        inside = int(np.count_nonzero((times >= request.start) & (times <= request.end)))
        assert request.response_rows == inside <= size


def test_source_read_errors_reach_the_caller_instead_of_an_all_nan_result(online_tapes):
    """An undefined warmup is not an excuse to swallow a read failure.

    For a window with no bars at all, `FibonacciRetracement` must surface exactly what the
    public `OHLCV` raises for the same read (the reviewer's closure requires every source error
    to reach the calling side), instead of turning it into an all-NaN result on an empty axis.
    """
    first = csv_tape_bars()[0]
    tape = online_tapes('noreadyet', [first], '2020-01-01')   # history far before the tape
    times = tape_times([first])
    pool = tape.open_pool(times[0] - 48 * HOUR, times[0] - 47 * HOUR, 'emptywindow')
    with pytest.raises(LTIExceptionQuotationDataNotFound) as ohlcv_error:
        pool.OHLCV(SYMBOL, '1h')
    with pytest.raises(LTIExceptionQuotationDataNotFound) as fib_error:
        pool.FibonacciRetracement(SYMBOL, '1h')
    assert str(fib_error.value) == str(ohlcv_error.value)
    assert tape.source.requests and all(request.response_rows == 0
                                        for request in tape.source.requests)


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


# ================================================ product: the ordinary public offline call
# FIX2 defect 3 (MEDIUM). README documents `Indicators(frame).<Indicator>(...)`, with an optional
# sub-range over exactly the bars of that frame, and no "the first candle must sit at midnight"
# condition. The accepted CSV frame's first candle is at 17:00, so the ordinary offline call on
# the very data the contract names is the normal case here. On this HEAD OHLCV and ZigZag answer
# all 999 rows of that frame while FibonacciRetracement dies inside the shared day-floor slice
# with a bare ValueError (evidence/TASK-052-fix1-review-20261124/observations.json, key
# 'offline'). FIX1 routed its own nodes to the online path and left this public route uncovered,
# so an online workaround alone does not close the defect. The accepted core's offline *one-row*
# constructor limitation is deliberately not exercised here and is not claimed to change.


def test_offline_call_on_the_accepted_csv_frame_returns_the_full_axis():
    """`Indicators(csv_frame()).FibonacciRetracement()` over all 999 accepted candles.

    The axis is exactly the frame's own timestamps, every one of the eleven rows equals this
    file's independent oracle (masks included) in both orientations, and the frozen contract
    control still holds: the first defined level_0_618 is 83084.39412 on bar 36 between the
    supports 84352.00@13 and 81033.66@31. Explicit full-frame bounds must give the same answer.
    """
    frame = csv_frame()
    times = frame['time'].to_numpy('datetime64[ms]')
    pool = offline_pool(frame)
    assert len(pool.OHLCV()) == BARS, 'the same frame already serves the public OHLCV'
    assert len(pool.ZigZag(pivot_legs=10)) == BARS, 'and the accepted ZigZag'
    out = pool.FibonacciRetracement()
    assert len(out) == BARS
    np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'), times)
    assert_levels_equal_rows(oracle_frame_levels(*csv_columns()), BARS, out,
                             where='offline call over the accepted csv frame')
    rows = product_levels(out)
    finite = np.nonzero(~np.isnan(rows['level_0_618']))[0]
    assert len(finite) and int(finite[0]) == CSV_FIRST_FIBONACCI_BAR, \
        f'first finite level_0_618 at {finite[:3] if len(finite) else None}'
    assert abs(float(rows['level_0_618'][CSV_FIRST_FIBONACCI_BAR]) - CSV_FIRST_LEVEL_0_618) <= 1e-6
    assert abs(float(rows['level_0'][CSV_FIRST_FIBONACCI_BAR]) - CSV_SUPPORT_LOW[1]) <= 1e-6
    assert abs(float(rows['level_1'][CSV_FIRST_FIBONACCI_BAR]) - CSV_SUPPORT_HIGH[1]) <= 1e-6
    reversed_out = pool.FibonacciRetracement(reverse=True)
    assert_levels_equal_rows(oracle_frame_levels(*csv_columns(), reverse=True), BARS, reversed_out,
                             where='offline call over the accepted csv frame, reverse=True')
    explicit = pool.FibonacciRetracement(times[0], times[-1])
    np.testing.assert_array_equal(np.asarray(explicit.time, dtype='datetime64[ms]'), times)
    assert_levels_equal_rows(oracle_frame_levels(*csv_columns()), BARS, explicit,
                             where='offline call with explicit full-frame bounds')


def test_offline_subrange_uses_the_available_table_history_before_the_trim():
    """A sub-range inside an offline pool must warm up on the table it already holds.

    The spec requires the available prior history to be used before the sub-range is chosen, so
    the bars 400..500 of the accepted frame answer exactly like the same window of the whole
    table (this file's oracle from bar 0, 101 defined rows). The two rival hypotheses are pinned
    as different, so the node cannot pass by trimming first and warming up afterwards: the
    online day-floor-only history (this tape's day floor is bar 391) gives 92 defined rows and a
    window-only warmup gives 79.
    """
    frame = csv_frame()
    times = frame['time'].to_numpy('datetime64[ms]')
    pool = offline_pool(frame)
    sub = pool.FibonacciRetracement(times[400], times[500])
    assert len(sub) == 101
    np.testing.assert_array_equal(np.asarray(sub.time, dtype='datetime64[ms]'), times[400:501])
    hc, lc, cc = csv_columns()

    def rows_from(start_bar):
        off = 400 - start_bar
        orow = oracle_frame_levels(hc[start_bar:501], lc[start_bar:501], cc[start_bar:501])
        return {name: np.asarray(orow[name], dtype=np.float64)[off:off + 101]
                for name in LEVEL_NAMES}

    def same(a, b):
        return (np.array_equal(np.isnan(a), np.isnan(b))
                and np.allclose(a[~np.isnan(b)], b[~np.isnan(b)], rtol=1e-12, atol=0.0))

    from_zero = rows_from(0)
    assert_levels_equal_rows(from_zero, 101, sub, where='offline sub-range 400..500')
    got = product_levels(sub)
    assert int(np.isfinite(got['level_0']).sum()) == 101
    for start_bar, why in ((391, 'a day-floor-only history'), (400, 'a window-only warmup')):
        rival = rows_from(start_bar)
        assert any(not same(got[name], rival[name]) for name in LEVEL_NAMES), \
            f'the sub-range must not be computed as {why}'
        assert int(np.isfinite(rival['level_0']).sum()) != 101, why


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

class NegativeFloatWithZeroConversion(float):
    """Validation-order probe for an ABI with no native value below the float64 minimum."""

    def __float__(self):
        return -0.0

    def __str__(self):
        raise AssertionError('deviation must be rejected without formatting its value')

    __repr__ = __str__

    def __format__(self, spec):
        return self.__str__()


NEGATIVE_DOUBLE_SUBNORMAL = -1e-320


def negative_deviation_with_zero_conversion():
    """Use a native rounding witness where possible and a controlled conversion otherwise."""
    extended = np.finfo(np.longdouble)
    double = np.finfo(np.float64)
    if extended.minexp - extended.nmant < double.minexp - double.nmant:
        return -np.longdouble(extended.smallest_subnormal)
    return NegativeFloatWithZeroConversion(NEGATIVE_DOUBLE_SUBNORMAL)


NEGATIVE_DEVIATION_WITH_ZERO_CONVERSION = negative_deviation_with_zero_conversion()
# a 5001-digit integer: outside the float range, so float(value) raises OverflowError. Nothing
# in this file ever formats it (CPython refuses int -> str above 4300 digits and every parameter
# id below is literal), which is what the message-shape node pins.
HUGE_INT = 10 ** 5000

BAD_DEVIATION = [
    pytest.param(-0.001, id='negative'),
    pytest.param(-3.0, id='negative-large'),
    pytest.param(math.nan, id='nan'),
    pytest.param(math.inf, id='inf'),
    pytest.param(-math.inf, id='minus-inf'),
    pytest.param('3.0', id='str-3.0'),
    pytest.param('', id='str-empty'),
    pytest.param([3.0], id='list'),
    pytest.param(NEGATIVE_DOUBLE_SUBNORMAL, id='negative-double-subnormal'),
    pytest.param(HUGE_INT, id='huge-int-positive'),
    pytest.param(-HUGE_INT, id='huge-int-negative'),
    pytest.param(NEGATIVE_DEVIATION_WITH_ZERO_CONVERSION, id='negative-rounds-to-negative-zero'),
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


# --- FIX2 defect 4 (MEDIUM): the sign check must run before the value is narrowed to float ---

def _fib_cache_keys(pool):
    return [key for key in pool.cache if key[0] == 'FibonacciRetracement']


DEV_PROBE_BARS = 60


def deviation_probe_pool(online_tapes, label):
    """A real adapter over 60 accepted candles + its own SQLite file, for order-of-check probes.

    The adapter keeps its own request log, so "the parameter was refused before any data was
    read" is a fact observed on the public path rather than an assumption about the internals.
    `label` is a dot-free source id (the accepted loader truncates a datasource name at '.').
    """
    bars = csv_tape_bars()[:DEV_PROBE_BARS]
    times = tape_times(bars)
    tape = online_tapes(label, bars, CSV_HISTORY_START)
    pool = tape.open_pool(times[0], times[-1], label)
    return tape, pool


def assert_deviation_rejected_before_data_access(tape, pool, value, stage):
    """One refusal: a parameter error naming `deviation`, no source read, no cache entry.

    `stage` only labels the messages: 'cold' runs against a pool that has read nothing yet,
    'warm' against a pool whose valid Fibonacci result is already cached, so a fix that checks
    the parameter only on the cache-miss path cannot pass this helper.
    """
    reads_before = tuple(tape.source.requests)
    cache_before = pool.cache.copy()
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.FibonacciRetracement(SYMBOL, '1h', deviation=value)
    message = str(error.value)
    assert 'deviation' in message, (stage, message[:120])
    assert len(message) < 200, (stage, len(message))
    if value is NEGATIVE_DEVIATION_WITH_ZERO_CONVERSION and isinstance(value, np.longdouble):
        assert str(value) not in message and '-0.0' not in message
    assert tuple(tape.source.requests) == reads_before, \
        f'{stage}: an invalid multiplier must never reach the source'
    assert tuple(pool.cache) == tuple(cache_before), \
        f'{stage}: an invalid multiplier must never enter the cache'
    assert all(pool.cache[key] is cached for key, cached in cache_before.items())


INVALID_DEVIATIONS_BEFORE_DATA = [
    pytest.param(('negsub', NEGATIVE_DOUBLE_SUBNORMAL), id='negative-double-subnormal'),
    pytest.param(('hugeintpos', HUGE_INT), id='huge-int-positive'),
    pytest.param(('hugeintneg', -HUGE_INT), id='huge-int-negative'),
    pytest.param(('roundnegzero', NEGATIVE_DEVIATION_WITH_ZERO_CONVERSION),
                 id='negative-rounds-to-negative-zero'),
]


@pytest.mark.parametrize('case', INVALID_DEVIATIONS_BEFORE_DATA)
def test_rejected_deviation_never_touches_the_source_or_the_cache(case, online_tapes):
    """The parameter check runs before OHLCV and before the cache, cold and warm.

    An invalid multiplier is refused from the arguments alone: the adapter's request log must
    stay untouched and no result may be created or disturbed, both on a pool that never read
    anything and on one that already caches a valid Fibonacci result (the warm path is where a
    lookup-first implementation would silently answer from the cache instead of refusing).
    """
    label, value = case
    tape, pool = deviation_probe_pool(online_tapes, label)
    assert tape.source.requests == [], 'the pool starts without any read'
    assert_deviation_rejected_before_data_access(tape, pool, value, 'cold')
    out = pool.FibonacciRetracement(SYMBOL, '1h')
    assert len(out) == DEV_PROBE_BARS and tape.source.requests
    assert len(_fib_cache_keys(pool)) == 1
    assert_deviation_rejected_before_data_access(tape, pool, value, 'warm')
    assert len(_fib_cache_keys(pool)) == 1
    assert len(pool.FibonacciRetracement(SYMBOL, '1h')) == DEV_PROBE_BARS


def test_extended_precision_negative_deviation_is_rejected_before_the_float_narrowing(
        online_tapes):
    """Reject the original negative value before conversion, on both cold and warm paths."""
    value = NEGATIVE_DEVIATION_WITH_ZERO_CONVERSION
    assert -np.finfo(np.float64).tiny < NEGATIVE_DOUBLE_SUBNORMAL < 0.0
    if isinstance(value, NegativeFloatWithZeroConversion):
        extended = np.finfo(np.longdouble)
        double = np.finfo(np.float64)
        assert (extended.minexp, extended.nmant) == (double.minexp, double.nmant)
        underlying = float.__float__(value)
        assert math.isfinite(underlying) and underlying == NEGATIVE_DOUBLE_SUBNORMAL
        assert math.copysign(1.0, underlying) < 0.0
    else:
        assert isinstance(value, np.longdouble) and np.isfinite(value) and np.signbit(value)
    assert value < 0
    assert float(value).hex() == '-0x0.0p+0'
    tape, pool = deviation_probe_pool(online_tapes, 'roundnegwarm')
    assert tape.source.requests == [], 'the pool starts without any read'
    assert_deviation_rejected_before_data_access(tape, pool, value, 'cold')
    out = pool.FibonacciRetracement(SYMBOL, '1h', deviation=0)
    assert len(out) == DEV_PROBE_BARS and len(_fib_cache_keys(pool)) == 1
    assert_deviation_rejected_before_data_access(tape, pool, value, 'warm')
    assert len(_fib_cache_keys(pool)) == 1


@pytest.mark.parametrize('case', INVALID_DEVIATIONS_BEFORE_DATA)
def test_deviation_rejection_names_the_parameter_and_does_not_format_the_value(case):
    """The refusal must name `deviation` and stay a short diagnostic.

    An unsupportable multiplier is reported as a bad parameter for THAT parameter, so a caller
    can find it; dumping the value is both useless here (a 5001-digit integer) and unsafe, since
    CPython refuses to convert such an integer to a string at all. Only the message length and
    the parameter name are asserted — never the value, and this file never formats it either.
    """
    label, value = case
    pool = offline_pool(manual_frame(ASC_HIGH, ASC_LOW))
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.FibonacciRetracement(deviation=value)
    message = str(error.value)
    assert 'deviation' in message, label
    assert len(message) < 200, (label, len(message))
    assert _fib_cache_keys(pool) == []


def test_huge_pivot_legs_beyond_the_float_range_is_still_accepted(online_tapes):
    """pivot_legs is a length, not an ATR multiplier: an enormous positive int stays valid.

    A narrowing fix must not sweep the accepted TASK-051 domain away. With a leg window far
    wider than the served history nothing can be confirmed, so the answer is the full axis with
    all eleven float64 rows undefined, and the parameter is retained exactly, digit for digit,
    on both public routes.
    """
    bars = csv_tape_bars()[:DEV_PROBE_BARS]
    tape, pool = deviation_probe_pool(online_tapes, 'huglegs')
    out = pool.FibonacciRetracement(SYMBOL, '1h', pivot_legs=HUGE_INT)
    assert len(out) == DEV_PROBE_BARS
    np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'), tape_times(bars))
    rows = product_levels(out)
    for name in LEVEL_NAMES:
        assert rows[name].dtype == np.dtype('float64') and len(rows[name]) == DEV_PROBE_BARS
        assert np.isnan(rows[name]).all(), name
    assert dict(out.data['parameters'])['pivot_legs'] == HUGE_INT
    offline = run_fib(manual_frame(ASC_HIGH, ASC_LOW), pivot_legs=HUGE_INT)
    assert len(offline) == len(ASC_HIGH)
    assert dict(offline.data['parameters'])['pivot_legs'] == HUGE_INT
    for name in LEVEL_NAMES:
        assert np.isnan(np.asarray(offline.data[name], dtype=np.float64)).all(), name


@pytest.mark.parametrize('value', [pytest.param(0.0, id='zero-float'),
                                   pytest.param(0, id='zero-int'),
                                   pytest.param(2, id='int'),
                                   pytest.param(2.0, id='float'),
                                   pytest.param(np.float64(2.0), id='float64'),
                                   pytest.param(np.longdouble(2.0), id='longdouble')])
def test_valid_deviation_values_still_compute_after_the_sign_check(value):
    """Zero stays a valid multiplier and so do the other accepted numeric types.

    The contract lists zero explicitly, and TASK-051 already accepts plain and NumPy numbers, so
    tightening the sign and finiteness check must keep all of them working — with the oracle's
    rows, not merely without an exception. An offline midnight frame is used on purpose: this
    node guards the validation domain alone and must not depend on the start-offset defect.
    """
    frame = manual_frame(DOUBLE_HIGH, DOUBLE_LOW)
    out = run_fib(frame, deviation=value, pivot_legs=2)
    assert len(out) == len(DOUBLE_HIGH)
    np.testing.assert_array_equal(np.asarray(out.time, dtype='datetime64[ms]'),
                                  frame['time'].to_numpy('datetime64[ms]'))
    assert_levels_equal_rows(oracle_frame_levels(*lists_of(frame), deviation=2.0, pivot_legs=2),
                             len(DOUBLE_HIGH), out, where=f'deviation {value!r}')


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
