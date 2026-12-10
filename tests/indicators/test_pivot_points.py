"""Independent TASK-050 Pivot Points (Traditional) checks written from the approved contract only.

Every expected number comes from one of the approved oracles, never from the implementation:

* the hand-fixed contract vector (H=120, L=90, C=108 -> p=106, r1..r5=[122,136,152,168,184],
  s1..s5=[92,76,62,48,34]) and the hand-pinned 5m/1h, 1m/15m and 5m/5m acceptance rows;
* an independent pure Python scalar oracle: it groups the raw UTC bars by real calendar
  boundaries (midnight-anchored fixed grids, Monday weeks, months, quarters, years, leap
  Februarys), excludes the partial period at the left edge of the loaded history, binds the
  previous period strictly by its period key (a missing key is never replaced by an older
  candle) and applies the Traditional formulas to (max high, min low, last close) of that
  previous closed period candle only;
* the same grid rules also decide TF compatibility structurally (5m/15m, 5m/1h, 5m/5m, 1d/1M
  and 1M/3M nest; 10m/15m, 1w/1M and 1h/5m do not), so a rejection may never depend on how
  short or how benign the loaded sample happens to be.

The oracle never imports the PivotPoints module and never calls its numerical core. The
accepted lti.Timeframe grid is the canonical boundary authority; the pure Python period math
is cross-checked against it (base GREEN), and PivotPoints expectations derive from the pure
Python oracle alone.

On the approved execution base 80374b63 the PivotPoints module does not exist yet, so every
module-dependent check is RED (LTIExceptionIndicatorNotFound / ModuleNotFoundError / the strict
catalog), while the oracle self-checks and the negative controls stay GREEN. That split is
recorded in TASK-050-independent-tests-20261122.
"""
import datetime as dt
import importlib
import math
from collections import OrderedDict

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import (LTIExceptionBadParameterValue,
                                                LTIExceptionBadTimeframeValue)
from live_trading_indicators.timeframe import Timeframe
from support.source import LocalSource, SOURCE_ID

MODULE = 'live_trading_indicators.indicators_set.PivotPoints'
SYMBOL = 'pivot/test'
ATOL = 1e-9
RTOL = 1e-12

# The 11 price outputs of the contract, in the order of the public output list.
NAMES = ('p', 'r1', 'r2', 'r3', 'r4', 'r5', 's1', 's2', 's3', 's4', 's5')

# The acceptance vector of the approved contract, verbatim.
MANUAL_P = 106.0
MANUAL_R = (122.0, 136.0, 152.0, 168.0, 184.0)
MANUAL_S = (92.0, 76.0, 62.0, 48.0, 34.0)
MANUAL_LEVELS = [MANUAL_P, *MANUAL_R, *MANUAL_S]

# --------------------------------------------------------------------------- oracle: grids
#
# Pure Python UTC calendar math, independent of PivotPoints. Fixed grids are anchored at
# 1970-01-01T00:00Z (their real anchor is midnight, and every supported sub-daily length
# divides one day); weeks start on Monday; months, quarters and years are calendar ones.

SUBDAY_SECONDS = {
    '1s': 1, '1m': 60, '3m': 180, '5m': 300, '10m': 600, '15m': 900, '30m': 1800,
    '1h': 3600, '2h': 7200, '4h': 14400, '6h': 21600, '8h': 28800, '12h': 43200, '1d': 86400,
}
CALENDAR_MONTHS = {'1M': 1, '3M': 3, '1Y': 12}
ALL_TFS = list(SUBDAY_SECONDS) + ['1w'] + list(CALENDAR_MONTHS)
WEEK_SECONDS = 7 * 86400
_EPOCH = dt.datetime(1970, 1, 1)
_MICRO = dt.timedelta(microseconds=1)


def grids_nest(output, pivot):
    """True iff EVERY bar of the `output` UTC grid lies wholly inside one `pivot` period.

    This is a structural property of the two grids, never of a loaded sample:
    * equal timeframes are allowed;
    * a midnight-anchored sub-daily bar nests into a calendar month/quarter/year and into
      every fixed grid whose length is an integer multiple of the bar (both anchored at
      midnight), and into the Monday week because every such length divides one day;
    * Monday weeks cross month, quarter and year borders (the week of 2024-04-29 runs into
      May), so 1w never nests into a calendar period, and week bars are longer than any
      fixed sub-daily period, so 1w nests nowhere except into itself;
    * calendar bars never nest into fixed grids and only into coarser calendar periods
      whose month count is a multiple (1M into 3M/1Y, 3M into 1Y).
    """
    if output == pivot:
        return True
    if output in SUBDAY_SECONDS:
        if pivot in CALENDAR_MONTHS:
            return True
        if pivot == '1w':
            return 86400 % SUBDAY_SECONDS[output] == 0
        return SUBDAY_SECONDS[pivot] % SUBDAY_SECONDS[output] == 0
    if output == '1w':
        return False
    if pivot in CALENDAR_MONTHS:
        return (CALENDAR_MONTHS[pivot] > CALENDAR_MONTHS[output]
                and CALENDAR_MONTHS[pivot] % CALENDAR_MONTHS[output] == 0)
    return False


def period_start(name, when):
    """Start of the period of grid `name` that contains the UTC instant `when` (naive UTC)."""
    if name in SUBDAY_SECONDS:
        step_ms = SUBDAY_SECONDS[name] * 1000
        epoch_ms = int((when - _EPOCH) // dt.timedelta(milliseconds=1))
        epoch_ms -= epoch_ms % step_ms  # Python % is floor for a positive step
        return _EPOCH + dt.timedelta(milliseconds=epoch_ms)
    if name == '1w':
        return dt.datetime(when.year, when.month, when.day) - dt.timedelta(days=when.weekday())
    if name == '1Y':
        return dt.datetime(when.year, 1, 1)
    months = CALENDAR_MONTHS[name]
    first = (when.month - 1) // months * months + 1
    return dt.datetime(when.year, first, 1)


def period_end(name, start):
    """End (exclusive) of the period that starts at `start`."""
    if name in SUBDAY_SECONDS:
        return start + dt.timedelta(seconds=SUBDAY_SECONDS[name])
    if name == '1w':
        return start + dt.timedelta(seconds=WEEK_SECONDS)
    if name == '1Y':
        return dt.datetime(start.year + 1, 1, 1)
    total = start.year * 12 + (start.month - 1) + CALENDAR_MONTHS[name]
    return dt.datetime(total // 12, total % 12 + 1, 1)


def previous_key(name, start):
    """Key of the period immediately before the period that starts at `start`."""
    return period_start(name, start - _MICRO)


def to_naive(time):
    """datetime64 -> naive UTC datetime without any timezone shifting."""
    return np.datetime64(time, 'ms').astype(dt.datetime)


# --------------------------------------------------------------------------- oracle: math

def traditional_levels(high, low, close):
    """The contract formulas in the documented order of operations, plain float64."""
    p = (high + low + close) / 3
    r = [2 * p - low]
    s = [2 * p - high]
    for j in range(2, 6):
        k = j - 1
        r.append(k * p + high - k * low)
        s.append(k * p - k * high + low)
    return [p] + r + s


def pivot_candles(times, highs, lows, closes, pivot_tf, *, include_partial_left=False):
    """Period key -> (max high, min low, last close), left partial period excluded by rule.

    A period without a single known high, low and close provides no candle at all, so the
    next period sees a missing previous key (never an older candle)."""
    buckets = OrderedDict()
    for when, high, low, close in zip(times, highs, lows, closes):
        buckets.setdefault(period_start(pivot_tf, when), []).append((high, low, close))
    first = times[0]
    first_key = period_start(pivot_tf, first)
    candles = {}
    for key, members in buckets.items():
        if not include_partial_left and key == first_key and first > key:
            continue  # the partial period on the left edge of the loaded history is excluded
        known_h = [float(h) for h, _, _ in members if math.isfinite(h)]
        known_l = [float(low) for _, low, _ in members if math.isfinite(low)]
        known_c = [float(close) for _, _, close in members if math.isfinite(close)]
        if not known_h or not known_l or not known_c:
            continue  # an all-NaN period cannot provide the three contract fields
        candles[key] = (max(known_h), min(known_l), known_c[-1])
    return candles


def pivot_oracle(times, highs, lows, closes, output_tf, pivot_tf):
    """Per-row expected {field: list} on the original axis, pure Python, no current-period data.

    `times` are naive UTC datetimes ordered on the output grid. Rows of the first usable
    period have no previous closed period and stay NaN; a missing previous key stays NaN."""
    candles = pivot_candles(times, highs, lows, closes, pivot_tf)
    rows = {name: [] for name in NAMES}
    for when in times:
        candle = candles.get(previous_key(pivot_tf, period_start(pivot_tf, when)))
        if candle is None:
            for name in NAMES:
                rows[name].append(math.nan)
            continue
        for name, value in zip(NAMES, traditional_levels(*candle)):
            rows[name].append(value)
    return rows


def oracle_vectors(times, highs, lows, closes, output_tf, pivot_tf):
    """The oracle answer as exact float64 arrays (NaN masks included)."""
    rows = pivot_oracle([to_naive(t) for t in times], highs, lows, closes, output_tf, pivot_tf)
    return {name: np.array(rows[name], dtype=np.float64) for name in NAMES}


# --------------------------------------------------------------------------- comparisons

def vector_problems(actual, expected, *, exact):
    """dtype/shape/NaN mask always exact; finite values bit-identical or within tolerance."""
    if not isinstance(actual, np.ndarray):
        return [f'type={type(actual).__name__} expected numpy.ndarray']
    problems = []
    if actual.dtype != np.dtype('float64'):
        problems.append(f'dtype={actual.dtype} expected float64')
    if actual.ndim != 1:
        problems.append(f'ndim={actual.ndim} expected 1')
    if actual.shape != expected.shape:
        return problems + [f'shape={actual.shape} expected {expected.shape}']
    actual_nan = np.isnan(actual)
    expected_nan = np.isnan(expected)
    if not np.array_equal(actual_nan, expected_nan):
        first = int(np.flatnonzero(actual_nan != expected_nan)[0])
        problems.append(f'nan_mask index={first} actual_nan={bool(actual_nan[first])} '
                        f'expected_nan={bool(expected_nan[first])}')
    both = ~actual_nan & ~expected_nan
    if both.any():
        if exact:
            if not np.array_equal(actual[both], expected[both]):
                position = int(np.flatnonzero(actual[both] != expected[both])[0])
                problems.append(f'value index={position} actual={actual[both][position]!r} '
                                f'expected={expected[both][position]!r}')
        else:
            delta = float(np.abs(actual[both] - expected[both]).max())
            if delta > max(ATOL, RTOL * float(np.abs(expected[both]).max())):
                problems.append(f'delta={delta!r} exceeds tolerance')
    return problems


def assert_levels(result, expected, *, time_axis, pivot_tf, label, exact):
    """All 11 rows, the axis, the length and the effective pivot timeframe parameter."""
    problems = []
    for name in NAMES:
        problems += [f'{name}: {problem}'
                     for problem in vector_problems(getattr(result, name), expected[name], exact=exact)]
    if len(result) != len(expected['p']):
        problems.append(f'length={len(result)} expected {len(expected["p"])}')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append(f'time axis first={result.time[0]!r} last={result.time[-1]!r}')
    parameters = dict(result.parameters or {})
    stored = parameters.get('pivot_timeframe')
    if not isinstance(stored, Timeframe) or stored != Timeframe.cast(pivot_tf):
        problems.append(f'parameters pivot_timeframe={stored!r} expected {Timeframe.cast(pivot_tf)!r}')
    assert not problems, f'{label}: ' + '; '.join(problems)


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def same_values(left, right):
    """array_equal with NaN equal to NaN: the levels carry NaN rows before the first period."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


# ------------------------------------------------------------------------------- fixtures

def frame_from(rows):
    """rows = (naive UTC datetime, open, high, low, close, volume) -> offline OHLCV frame."""
    times = np.array([np.datetime64(row[0], 'ms') for row in rows], dtype='datetime64[ms]')
    columns = list(zip(*rows))[1:]
    return pd.DataFrame({'time': times, 'open': columns[0], 'high': columns[1],
                         'low': columns[2], 'close': columns[3], 'volume': columns[4]})


def bars(start, step, count, high_of, low_of, close_of, open_of=None, volume_of=None):
    """Grid bars from per-index field callables (keeps fixtures explicit and hand-checkable)."""
    out = []
    for index in range(count):
        high = float(high_of(index))
        low = float(low_of(index))
        close = float(close_of(index))
        opening = float(index if open_of is None else open_of(index))
        opening = min(max(opening, low), high)  # valid OHLC: the open never moves a level anyway
        volume = 1.0 if volume_of is None else float(volume_of(index))
        out.append((start + index * step, opening, high, low, close, volume))
    return out


def distinct_fields(index):
    opening = 100.0 + (index * 3) % 17
    closing = opening + 2.0 + 0.25 * (index % 9)
    return {
        'open': opening,
        'high': max(opening, closing) + 1.0 + 0.125 * (index % 11),
        'low': min(opening, closing) - 1.0 - 0.0625 * (index % 9),
        'close': closing,
        'volume': 5.0 + (index * 13) % 23,
    }


def distinct_rows(start, step, count):
    rows = []
    for position in range(count):
        fields = distinct_fields(float(position))
        rows.append((start + position * step, fields['open'], fields['high'], fields['low'],
                     fields['close'], fields['volume']))
    return rows


def offline_pool(rows, **config):
    return lti.Indicators(frame_from(rows), print_log=False, **config)


def expected_levels(rows, output_tf, pivot_tf):
    times = [row[0] for row in rows]
    return oracle_vectors(np.array([np.datetime64(t, 'ms') for t in times], dtype='datetime64[ms]'),
                          [row[2] for row in rows], [row[3] for row in rows],
                          [row[4] for row in rows], output_tf, pivot_tf)


def flat_day(day, count=288):
    """A complete UTC day of 5m flat bars, distinct enough per day by the `day` fraction."""
    price = 50.0 + float(day.toordinal())
    return bars(day, dt.timedelta(minutes=5), count, lambda i: price + 1.0,
                lambda i: price - 1.0, lambda i: price + 0.5)


def manual_day(day):
    """One full UTC day of 5m bars whose aggregate is exactly (H=120, L=90, C=108)."""
    return bars(day, dt.timedelta(minutes=5), 288,
                lambda i: 120.0 if i == 7 else 115.0,
                lambda i: 90.0 if i == 11 else 100.0,
                lambda i: 108.0 if i == 287 else 104.0)


def spike_day(day):
    """Full day with a new period-high 150 at 12:00 and aggregate (H=150, L=95, C=110)."""
    return bars(day, dt.timedelta(minutes=5), 288,
                lambda i: 150.0 if i == 144 else 115.0,
                lambda i: 95.0 if i == 30 else 101.0,
                lambda i: 110.0 if i == 287 else 105.0)


def plain_day(day, high, low, close):
    """Full UTC day of 5m bars with pinned max high at 00:15, min low at 00:35 and last close."""
    return bars(day, dt.timedelta(minutes=5), 288,
                lambda i: high if i == 3 else high - 10.0,
                lambda i: low if i == 7 else low + 10.0,
                lambda i: close if i == 287 else close - 3.0)


# --------------------------------------------------------------- shared hand fixtures
#
# Every fixture below is built so that each period candle has its max high, min low and
# LAST close at spelled-out positions, and the wrong alternatives (mean close, first close,
# open, current-period data) produce provably different numbers.

DAY_2024_03_04 = dt.datetime(2024, 3, 4)   # a Monday inside a 31-day month of a leap year
MONDAY_2024_04_29 = dt.datetime(2024, 4, 29)  # a week that runs into May


def hourly_target_rows():
    """Full UTC day 2024-03-04 of 5m bars: hour 09 aggregates to exactly (120, 90, 108),
    hour 10 to (130, 100, 112) and hour 11 to (150, 105, 118); other hours are benign."""
    day = DAY_2024_03_04
    rows = []
    for hour in range(24):
        start = day + dt.timedelta(hours=hour)
        if hour == 9:
            part = bars(start, dt.timedelta(minutes=5), 12,
                        lambda i: 120.0 if i == 1 else 110.0,
                        lambda i: 90.0 if i == 3 else 100.0,
                        lambda i: 108.0 if i == 11 else 104.0)
        elif hour == 10:
            part = bars(start, dt.timedelta(minutes=5), 12,
                        lambda i: 130.0 if i == 3 else 115.0,
                        lambda i: 100.0 if i == 7 else 106.0,
                        lambda i: 112.0 if i == 11 else 111.0)
        elif hour == 11:
            part = bars(start, dt.timedelta(minutes=5), 12,
                        lambda i: 150.0 if i == 5 else 120.0,
                        lambda i: 105.0 if i == 6 else 110.0,
                        lambda i: 118.0 if i == 11 else 117.0)
        else:
            benign = 90.0 + hour
            part = bars(start, dt.timedelta(minutes=5), 12, lambda i: benign,
                        lambda i: benign - 8.0, lambda i: benign - 3.0)
        rows += part
    return rows


# The three hand-pinned hourly candles and their exact Traditional levels.
HOUR_09_LEVELS = MANUAL_LEVELS                                        # (120, 90, 108)
HOUR_10_LEVELS = [114.0, 128.0, 144.0, 158.0, 172.0, 186.0,
                  98.0, 84.0, 68.0, 52.0, 36.0]                       # (130, 100, 112)
HOUR_11_LEVELS = traditional_levels(150.0, 105.0, 118.0)              # (150, 105, 118)


def quarter_hour_rows():
    """Full UTC day of 1m bars: the 11:45 quarter aggregates to (120, 90, 108), 12:00 to
    (130, 100, 112); earlier quarters are benign flat (101, 99, 100). Offline frames start
    at midnight because the accepted OHLCV axis of the whole pool is day-anchored."""
    start = DAY_2024_03_04
    benign = bars(start, dt.timedelta(minutes=1), 705,          # 00:00 .. 11:44
                  lambda i: 101.0, lambda i: 99.0, lambda i: 100.0)
    first = bars(start + dt.timedelta(minutes=705), dt.timedelta(minutes=1), 15,
                 lambda i: 120.0 if i == 5 else 110.0,
                 lambda i: 90.0 if i == 7 else 100.0,
                 lambda i: 108.0 if i == 14 else 104.0)
    second = bars(start + dt.timedelta(minutes=720), dt.timedelta(minutes=1), 15,
                  lambda i: 130.0 if i == 2 else 115.0,
                  lambda i: 100.0 if i == 4 else 106.0,
                  lambda i: 112.0 if i == 14 else 111.0)
    tail = bars(start + dt.timedelta(minutes=735), dt.timedelta(minutes=1), 6,
                lambda i: 150.0, lambda i: 105.0, lambda i: 118.0)
    return benign + first + second + tail


def equal_timeframe_rows():
    """Five consecutive 5m bars used for the 5m/5m previous-row rule."""
    day = DAY_2024_03_04
    return [
        (day, 95.0, 120.0, 90.0, 108.0, 1.0),
        (day + dt.timedelta(minutes=5), 101.0, 130.0, 100.0, 112.0, 2.0),
        (day + dt.timedelta(minutes=10), 106.0, 150.0, 105.0, 118.0, 3.0),
        (day + dt.timedelta(minutes=15), 108.0, 140.0, 95.0, 120.0, 4.0),
        (day + dt.timedelta(minutes=20), 109.0, 142.0, 96.0, 121.0, 5.0),
    ]


def three_day_rows():
    """manual_day, spike_day, plain_day: the default 1d story of the contract."""
    day = DAY_2024_03_04
    return (manual_day(day) + spike_day(day + dt.timedelta(days=1))
            + plain_day(day + dt.timedelta(days=2), 150.0, 85.0, 125.0))


def month_shape_rows(start=dt.datetime(2024, 1, 1), first_day_high=200.0):
    """Daily bars Jan..first days of April 2024 with per-month pinned H/L/C extremes.

    Jan aggregates to (200, 50, 175), leap Feb to (444.4, 20, 90) with Feb 29 carrying both
    the max high and the last close, Mar to (170, 60, 91); the April stub only needs to
    exist so that March is a previous period of something."""
    rows = []
    day = start
    end = dt.datetime(2024, 2, 1)
    while day < end:
        rows.append((day, 100.0,
                     first_day_high if day.day == 1 else 150.0,
                     50.0 if day.day == 20 else 60.0,
                     175.0 if day.day == 31 else 70.0, 1.0))
        day += dt.timedelta(days=1)
    while day < dt.datetime(2024, 3, 1):
        rows.append((day, 80.0,
                     444.4 if day == dt.datetime(2024, 2, 29) else 160.0,
                     20.0 if day.day == 2 else 55.0,
                     90.0 if day == dt.datetime(2024, 2, 29) else 80.0, 1.0))
        day += dt.timedelta(days=1)
    while day < dt.datetime(2024, 4, 1):
        # Mar 1 owns the monthly low (60) and Mar 31 the last close (91): a bucket grid
        # shifted by a day cannot reproduce both witnesses together with the monthly max.
        rows.append((day, 85.0, 170.0, 60.0 if day.day == 1 else 65.0,
                     91.0 if day.day == 31 else 85.0, 1.0))
        day += dt.timedelta(days=1)
    for offset in range(3):
        rows.append((dt.datetime(2024, 4, 1) + dt.timedelta(days=offset), 95.0, 180.0, 70.0, 95.0, 1.0))
    return rows


JAN_P, FEB_P, MAR_P = (traditional_levels(200.0, 50.0, 175.0)[0],
                       traditional_levels(444.4, 20.0, 90.0)[0],
                       traditional_levels(170.0, 60.0, 91.0)[0])


def week_shape_rows():
    """Daily bars Mon 2024-04-22 .. Fri 2024-05-03: the loaded weeks are (22..28) and
    (29 .. May 3). Week1 aggregates to (120, 90, 108); May 1 is a month boundary that must
    NOT change the levels because the week continues."""
    rows = []
    day = dt.datetime(2024, 4, 22)
    while day <= dt.datetime(2024, 5, 3):
        if day < MONDAY_2024_04_29:
            rows.append((day, 100.0, 120.0 if day.day != 23 else 118.0,
                         90.0 if day.day == 25 else 95.0,
                         108.0 if day == dt.datetime(2024, 4, 28) else 101.0, 1.0))
        else:
            rows.append((day, 111.0, 130.0, 100.0, 112.0, 1.0))
        day += dt.timedelta(days=1)
    return rows


def year_shape_rows():
    """Daily bars 2023-01-01 .. 2025-01-19: 2023 aggregates to (100, 5, 90) and leap 2024
    to (555, 40, 333): the leap-day low 40 and the Dec-31 high/close are the witnesses."""
    rows = []
    day = dt.datetime(2023, 1, 1)
    while day <= dt.datetime(2025, 1, 19):
        high = 555.0 if day == dt.datetime(2024, 12, 31) else 100.0
        low = 5.0 if day == dt.datetime(2023, 6, 6) else 50.0
        close = 333.0 if day == dt.datetime(2024, 12, 31) else 90.0
        if day == dt.datetime(2024, 2, 29):
            high, low, close = 444.0, 40.0, 44.0
        rows.append((day, 90.0, high, low, close, 1.0))
        day += dt.timedelta(days=1)
    return rows


def day_index(rows, moment):
    position = rows.index(next(row for row in rows if row[0] == moment))
    return position


# ---------------------------------------------------------------- oracle self-checks (base GREEN)

def test_oracle_reproduces_the_contract_vector_exactly():
    """The 11 hand values of the approved contract, bit for bit (base GREEN)."""
    assert traditional_levels(120.0, 90.0, 108.0) == MANUAL_LEVELS
    assert NAMES == ('p', 'r1', 'r2', 'r3', 'r4', 'r5', 's1', 's2', 's3', 's4', 's5')
    # The generic loop must equal the closed forms spelled out in the contract.
    p = (120.0 + 90.0 + 108.0) / 3
    closed = [p, 2 * p - 90.0, p + 120.0 - 90.0, 2 * p + 120.0 - 2 * 90.0,
              3 * p + 120.0 - 3 * 90.0, 4 * p + 120.0 - 4 * 90.0,
              2 * p - 120.0, p - 120.0 + 90.0, 2 * p - 2 * 120.0 + 90.0,
              3 * p - 3 * 120.0 + 90.0, 4 * p - 4 * 120.0 + 90.0]
    assert traditional_levels(120.0, 90.0, 108.0) == closed
    # Flat prices collapse every line onto the same price.
    assert traditional_levels(7.5, 7.5, 7.5) == [7.5] * 11


def test_oracle_grid_matches_the_accepted_timeframe_boundaries():
    """The pure oracle grid == the accepted lti.Timeframe UTC grid (base GREEN control).

    PivotPoints must use the same real boundaries; the cross-check exists so that a wrong
    oracle could not silently define the PivotPoints expectations."""
    import random
    random.seed(20261122)
    samples = [dt.datetime(2016, 1, 1) + dt.timedelta(seconds=random.randrange(10 * 366 * 86400))
               for _ in range(800)]
    samples += [dt.datetime(2024, 2, 29, 23, 59, 59), dt.datetime(2024, 3, 1),
                dt.datetime(2024, 4, 29), dt.datetime(2024, 1, 1), dt.datetime(2000, 2, 29, 12),
                dt.datetime(1970, 1, 1), dt.datetime(2024, 6, 30, 23, 59, 59, 999000)]
    for name in ALL_TFS:
        grid = Timeframe.cast(name)
        for stamp in samples:
            clean = stamp.replace(microsecond=0)
            when = np.datetime64(clean, 'ms')
            mine = period_start(name, stamp)
            assert mine == grid.begin_of_tf(when).astype(dt.datetime), (name, stamp, mine)
            assert period_end(name, mine) == grid.next_bar_time(when).astype(dt.datetime)
            assert previous_key(name, mine) == grid.prev_bar_time(when).astype(dt.datetime)


def test_nesting_rule_accepts_the_canonical_pairs():
    for pair in (('5m', '15m'), ('5m', '1h'), ('5m', '5m'), ('1d', '1M'), ('1M', '3M'),
                 ('1m', '15m'), ('1d', '1w'), ('12h', '1w'), ('1M', '1Y'), ('3M', '1Y'),
                 ('10m', '30m'), ('1s', '1Y'), ('1d', '3M'), ('1d', '1Y'), ('12h', '1d')):
        assert grids_nest(*pair), pair


def test_nesting_rule_rejects_the_canonical_pairs():
    for pair in (('10m', '15m'), ('1w', '1M'), ('1h', '5m'), ('3m', '10m'), ('1w', '1d'),
                 ('1w', '1Y'), ('1M', '1d'), ('1M', '1w'), ('3M', '1M'), ('1Y', '3M'),
                 ('1d', '10m'), ('1Y', '1d')):
        assert not grids_nest(*pair), pair


def test_nesting_rule_full_table_is_the_documented_structure():
    """Every supported (timeframe, pivot_timeframe) pair counted per the grid structure."""
    counts = {pivot: sum(grids_nest(output, pivot) for output in ALL_TFS) for pivot in ALL_TFS}
    assert counts == {
        '1s': 1, '1m': 2, '3m': 3, '5m': 3, '10m': 4, '15m': 5, '30m': 7, '1h': 8, '2h': 9,
        '4h': 10, '6h': 10, '8h': 11, '12h': 12, '1d': 14, '1w': 15, '1M': 15, '3M': 16, '1Y': 17,
    }
    assert set(t for t in ALL_TFS if grids_nest(t, '15m')) == {'1s', '1m', '3m', '5m', '15m'}
    assert set(t for t in ALL_TFS if grids_nest(t, '10m')) == {'1s', '1m', '5m', '10m'}


def test_witness_dates_prove_the_rejected_structures():
    """The rejections are calendar facts, not sample accidents (base GREEN)."""
    # A Monday week running into May kills 1w/1M even though April weeks can be month-safe.
    assert period_start('1w', dt.datetime(2024, 4, 30)) == MONDAY_2024_04_29
    assert period_start('1w', dt.datetime(2024, 5, 1)) == MONDAY_2024_04_29
    # The 10m bar 10:40..10:50 leaves the 15m quarter -> 10m/15m grids are incompatible.
    inside = dt.datetime(2024, 3, 4, 10, 40)
    assert period_start('15m', inside) < inside
    assert period_end('15m', period_start('15m', inside)) < inside + dt.timedelta(minutes=10)
    # 3m bars do not tile a 10m period: 00:09..00:12 leaves the period 00:00..00:10.
    crossing = dt.datetime(2024, 3, 4, 0, 9)
    assert period_end('10m', period_start('10m', crossing)) < crossing + dt.timedelta(minutes=3)


def _variant_oracle(rows, *, key_of=None, prev_of=None, mode='correct'):
    """Rule variants used only as negative controls; `mode` picks the deviation under test."""
    key_of = key_of or (lambda when: period_start('1M', when))
    prev_of = prev_of or (lambda start: previous_key('1M', start))
    buckets = OrderedDict()
    for row in rows:
        buckets.setdefault(key_of(row[0]), []).append(row)
    ordered = list(buckets)
    first = rows[0][0]
    candles = OrderedDict()
    for key in ordered:
        members = buckets[key]
        if key == key_of(first) and first > key and mode != 'keep_partial_left':
            continue
        closes = [float(row[4]) for row in members]
        candles[key] = (max(float(row[2]) for row in members), min(float(row[3]) for row in members),
                        sum(closes) / len(closes) if mode == 'mean_close' else closes[-1])
    out = []
    for row in rows:
        key = key_of(row[0])
        if mode == 'current_period':
            candle = candles.get(key)  # the wrong rule: a period prices from itself
        else:
            candle = candles.get(prev_of(key))
            if candle is None and mode == 'older_fallback':
                older = [c for c in ordered if c < key]
                candle = candles.get(older[-1]) if older else None
        out.append(math.nan if candle is None else traditional_levels(*candle)[0])
    return out


def test_negative_controls_distinguish_every_wrong_rule():
    """Each canonical defect must change at least one pinned row versus the oracle (GREEN)."""
    rows = month_shape_rows()
    feb15 = day_index(rows, dt.datetime(2024, 2, 15))
    apr1 = day_index(rows, dt.datetime(2024, 4, 1))
    correct = _variant_oracle(rows)
    assert correct[feb15] == JAN_P and correct[apr1] == MAR_P
    assert _variant_oracle(rows, mode='current_period')[feb15] == FEB_P != JAN_P
    assert _variant_oracle(rows, mode='mean_close')[apr1] != MAR_P

    # Missing February: the oracle keeps March NaN, the fallback variant answers from January.
    no_feb = [row for row in rows if not (dt.datetime(2024, 2, 1) <= row[0] < dt.datetime(2024, 3, 1))]
    mar1 = day_index(no_feb, dt.datetime(2024, 3, 1))
    assert _variant_oracle(no_feb)[mar1] != _variant_oracle(no_feb, mode='older_fallback')[mar1]
    assert math.isnan(_variant_oracle(no_feb)[mar1])
    assert _variant_oracle(no_feb, mode='older_fallback')[mar1] == JAN_P

    # Partial January (history starts Jan 2, the 200.0 high is gone): February must stay NaN.
    short = [row for row in rows if row[0] > dt.datetime(2024, 1, 1)]
    feb1 = day_index(short, dt.datetime(2024, 2, 1))
    assert math.isnan(_variant_oracle(short)[feb1])
    assert _variant_oracle(short, mode='keep_partial_left')[feb1] == (150.0 + 50.0 + 175.0) / 3

    # Sunday-anchored weeks and a fixed 30-day month are different grids, provably.
    week_rows = week_shape_rows()
    may1 = day_index(week_rows, dt.datetime(2024, 5, 1))
    correct_week = _variant_oracle(week_rows, key_of=lambda w: period_start('1w', w),
                                   prev_of=lambda s: previous_key('1w', s))
    sunday = _variant_oracle(week_rows, key_of=lambda w: w - dt.timedelta(days=(w.weekday() + 1) % 7),
                             prev_of=lambda s: s - dt.timedelta(days=7), mode='keep_partial_left')
    assert correct_week[may1] == MANUAL_P  # May 1 keeps the Apr-29 week level
    assert sunday[may1] != MANUAL_P
    anchor = dt.datetime(2024, 1, 1)
    thirty_key = lambda w: anchor + dt.timedelta(days=(w - anchor).days // 30 * 30)
    thirty = _variant_oracle(rows, key_of=thirty_key,
                             prev_of=lambda s: s - dt.timedelta(days=30), mode='keep_partial_left')
    assert thirty[apr1] != MAR_P  # 29-day February shifts the fixed-30-day buckets


# ------------------------------------------------------- catalog / help (RED on base: absent)

def test_pivot_points_is_listed_and_documented():
    assert 'PivotPoints' in lti.indicators_list()
    assert 'PivotPoints(' in str(lti.help(2)), 'the one-line help misses the indicator'


def test_module_docstring_documents_the_period_contract():
    doc = str(importlib.import_module(MODULE).__doc__ or '')
    lowered = doc.lower()
    assert 'pivotpoints(' in lowered, doc
    assert 'pivot_timeframe' in lowered, 'the public help never explains pivot_timeframe'
    assert '"1d"' in lowered or "'1d'" in lowered, 'the default pivot timeframe must be visible'
    assert 'previous' in lowered, 'the help must name the previous closed period as the source'
    assert 'nan' in lowered, 'the help must state the missing-previous rule'
    import re
    assert re.search(r'(nest|wholly inside|entirely inside|fits inside)', lowered), \
        'the help must describe the timeframe nesting requirement'


# --------------------------------------------------------- manual vectors through the public API

def test_manual_vector_prices_the_next_day():
    """The contract vector H=120/L=90/C=108: all 11 fields, exact, day 2; day 1 stays NaN."""
    day = DAY_2024_03_04
    rows = manual_day(day) + flat_day(day + dt.timedelta(days=1))
    frame = frame_from(rows)
    untouched = frame.copy(deep=True)
    pool = offline_pool(rows)
    result = pool.PivotPoints()  # pivot_timeframe defaults to "1d"

    assert_levels(result, expected_levels(rows, '5m', '1d'), time_axis=time_of(frame),
                  pivot_tf='1d', label='manual vector', exact=True)
    for name, value in zip(NAMES, MANUAL_LEVELS):
        column = getattr(result, name)
        assert np.all(np.isnan(column[:288])), f'{name}: day 1 must have no previous period'
        assert np.all(column[288:] == value), f'{name}: day 2 must equal {value!r}'
        assert column.dtype == np.dtype('float64') and column.ndim == 1
    # One calculation per period: the whole day shares one value.
    assert len(set(result.p[288:])) == 1
    pd.testing.assert_frame_equal(frame, untouched)


def test_new_high_in_current_period_only_prices_the_next_day():
    """The contract scenario: a new 150.0 high inside the day keeps today's levels and is
    used only by the following day."""
    day = DAY_2024_03_04
    tomorrow = day + dt.timedelta(days=1)
    after = day + dt.timedelta(days=2)
    with_spike = manual_day(day) + spike_day(tomorrow) + flat_day(after)
    without = manual_day(day) + plain_day(tomorrow, 120.0, 95.0, 110.0) + flat_day(after)
    result_a = offline_pool(with_spike).PivotPoints()
    result_b = offline_pool(without).PivotPoints()

    # Today's rows are priced by the closed previous day and must ignore today's spike.
    for name in NAMES:
        assert np.array_equal(getattr(result_a, name)[288:576], getattr(result_b, name)[288:576]), \
            f'{name}: the current-period spike leaked into the current day'
    assert same_values(result_a.p[288:576], np.full(288, MANUAL_P))
    assert np.all(np.isnan(result_a.p[:288])) and np.all(np.isnan(result_b.p[:288]))

    # The next day sees the spike (H=150), while the control day is priced by (120, 95, 110).
    spike_levels = traditional_levels(150.0, 95.0, 110.0)
    plain_levels = traditional_levels(120.0, 95.0, 110.0)
    assert spike_levels[0] != plain_levels[0]
    for name in NAMES:
        assert not math.isnan(getattr(result_a, name)[576]), name
        assert not math.isnan(getattr(result_b, name)[576]), name
    assert_levels(result_a, expected_levels(with_spike, '5m', '1d'),
                  time_axis=time_of(frame_from(with_spike)), pivot_tf='1d',
                  label='spike day', exact=False)
    assert_levels(result_b, expected_levels(without, '5m', '1d'),
                  time_axis=time_of(frame_from(without)), pivot_tf='1d',
                  label='control day', exact=False)
    for name, value in zip(NAMES, spike_levels):
        assert np.allclose(getattr(result_a, name)[576:], value), name
    for name, value in zip(NAMES, plain_levels):
        assert np.allclose(getattr(result_b, name)[576:], value), name


def test_five_minute_bars_follow_the_closed_hour_with_pinned_rows():
    """5m/1h acceptance row: bars 10:00..10:55 all price from 09:00..10:00 and the answer
    switches exactly at 11:00 (hour 10 -> HOUR_10_LEVELS) and 12:00 (hour 11)."""
    rows = hourly_target_rows()
    frame = frame_from(rows)
    pool = offline_pool(rows)
    result = pool.PivotPoints(pivot_timeframe='1h')
    assert_levels(result, expected_levels(rows, '5m', '1h'), time_axis=time_of(frame),
                  pivot_tf='1h', label='5m/1h', exact=False)

    def row_of(hour, minute=0):
        return hour * 12 + minute // 5

    # The first hour of the loaded day has no previous hour inside the history.
    assert np.all(np.isnan(result.p[:12]))
    # Hour 10: every one of the twelve bars carries the hand-fixed manual vector, exactly.
    for name, value in zip(NAMES, HOUR_09_LEVELS):
        assert np.all(getattr(result, name)[row_of(10):row_of(11)] == value), name
    # Hour 11: switched to the hour 10 candle (130, 100, 112) -> (114, 128, ..., 36), exactly.
    for name, value in zip(NAMES, HOUR_10_LEVELS):
        assert np.all(getattr(result, name)[row_of(11):row_of(12)] == value), name
    # Hour 12: switched again to (150, 105, 118).
    for name, value in zip(NAMES, HOUR_11_LEVELS):
        assert np.allclose(getattr(result, name)[row_of(12):row_of(13)], value), name
    assert result.p[row_of(11)] != result.p[row_of(10)]
    # Within a period every bar repeats the same 11 numbers.
    for name in NAMES:
        assert len(set(getattr(result, name)[row_of(10):row_of(11)])) == 1, name


def test_one_minute_quarter_hour_switch():
    """1m/15m: the answer changes on the quarter boundary, never on the wall-clock 5/10."""
    rows = quarter_hour_rows()
    pool = offline_pool(rows)
    result = pool.PivotPoints(pivot_timeframe='15m')
    assert_levels(result, expected_levels(rows, '1m', '15m'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='15m', label='1m/15m', exact=False)
    assert np.all(np.isnan(result.p[:15])), 'the first quarter has no previous quarter'
    assert np.all(result.p[15:705] == 100.0)          # benign quarters price (101+99+100)/3
    for name, value in zip(NAMES, HOUR_09_LEVELS):     # 12:00..12:14 from the 11:45 quarter
        assert np.all(getattr(result, name)[720:735] == value), name
    for name, value in zip(NAMES, HOUR_10_LEVELS):     # 12:15..12:20 from the 12:00 quarter
        assert np.all(getattr(result, name)[735:] == value), name
    # The 11:45 quarter itself carries benign levels: the switch happens on 15m borders.
    assert result.p[705] == 100.0 and result.p[719] == 100.0


def test_equal_timeframe_prices_every_row_from_the_previous_row():
    """5m/5m: row i carries the levels of bar i-1; row 0 has no previous bar and is NaN."""
    rows = equal_timeframe_rows()
    pool = offline_pool(rows)
    result = pool.PivotPoints(pivot_timeframe='5m')
    assert_levels(result, expected_levels(rows, '5m', '5m'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='5m', label='5m/5m', exact=False)
    assert all(math.isnan(getattr(result, name)[0]) for name in NAMES)
    for name, value in zip(NAMES, HOUR_09_LEVELS):   # bar 0 is the (120, 90, 108) candle
        assert getattr(result, name)[1] == value, name
    for name, value in zip(NAMES, HOUR_10_LEVELS):   # bar 1 is the (130, 100, 112) candle
        assert getattr(result, name)[2] == value, name
    for name, value in zip(NAMES, traditional_levels(150.0, 105.0, 118.0)):
        assert math.isclose(getattr(result, name)[3], value), name
    for name, value in zip(NAMES, traditional_levels(140.0, 95.0, 120.0)):
        assert math.isclose(getattr(result, name)[4], value), name


def test_default_pivot_timeframe_is_one_day_on_intraday_offline_data():
    rows = three_day_rows()
    pool = offline_pool(rows)
    default = pool.PivotPoints()
    explicit = pool.PivotPoints(pivot_timeframe='1d')
    for name in NAMES:
        assert same_values(getattr(default, name), getattr(explicit, name)), name
    assert_levels(default, expected_levels(rows, '5m', '1d'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='1d', label='default 1d', exact=False)
    # The contract vector reappears as the day-2 story on the 3-day default pool.
    for name, value in zip(NAMES, MANUAL_LEVELS):
        assert np.all(getattr(default, name)[288:576] == value), name


# ------------------------------------------------------------------------- history structure

def test_missing_previous_period_stays_nan_and_never_falls_back():
    """A skipped period key is NaN; the closest OLDER candle must not be substituted."""
    day = DAY_2024_03_04
    rows = (manual_day(day) + spike_day(day + dt.timedelta(days=1))
            + plain_day(day + dt.timedelta(days=3), 140.0, 95.0, 120.0)   # Mar 6 fully absent
            + plain_day(day + dt.timedelta(days=4), 150.0, 85.0, 125.0))
    pool = offline_pool(rows)
    result = pool.PivotPoints()
    assert_levels(result, expected_levels(rows, '5m', '1d'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='1d', label='missing day', exact=False)
    mar_7 = 576
    # Controls: day 2 is finite (the previous day exists), so the NaN block below is a real
    # missing-key answer and not an empty calculation.
    assert not math.isnan(result.p[288]) and result.p[288] == MANUAL_P
    for name in NAMES:
        assert np.all(np.isnan(getattr(result, name)[mar_7:mar_7 + 288])), \
            f'{name}: the skipped day was replaced by an older candle'
    # Mar 8 closes the gap: its previous key (Mar 7) exists again.
    for name, value in zip(NAMES, traditional_levels(140.0, 95.0, 120.0)):
        assert math.isclose(getattr(result, name)[-1], value), name


def test_week_gap_never_falls_back_to_an_older_week():
    """The same key-binding rule on a weekly pivot with a whole week missing."""
    week0 = bars(dt.datetime(2024, 4, 15), dt.timedelta(days=1), 7,
                 lambda i: 118.0, lambda i: 92.0, lambda i: 105.0)
    week1 = [row for row in week_shape_rows() if row[0] < MONDAY_2024_04_29]
    week3 = bars(dt.datetime(2024, 5, 6), dt.timedelta(days=1), 7,
                 lambda i: 135.0, lambda i: 102.0, lambda i: 115.0)
    rows = week0 + week1 + week3   # the week Apr 29..May 5 is absent
    pool = offline_pool(rows)
    result = pool.PivotPoints(pivot_timeframe='1w')
    assert_levels(result, expected_levels(rows, '1d', '1w'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='1w', label='week gap', exact=True)
    assert np.all(np.isnan(result.p[:7]))
    for name, value in zip(NAMES, traditional_levels(118.0, 92.0, 105.0)):
        assert np.all(getattr(result, name)[7:14] == value), name   # Apr 22..28 from week0
    for name in NAMES:
        assert np.all(np.isnan(getattr(result, name)[14:])), \
            f'{name}: May 6..12 reused the Apr 22..28 candle across the missing week'


def test_partial_period_at_left_edge_never_prices_the_next_period():
    """The partial period at the left edge of the loaded history is excluded as a source
    candle: shifting the same tape's start by one day (out of the month border) flips the
    next period from priced to NaN."""
    partial = month_shape_rows(start=dt.datetime(2024, 1, 2))   # January is truncated
    pool = offline_pool(partial)
    result = pool.PivotPoints(pivot_timeframe='1M')
    assert_levels(result, expected_levels(partial, '1d', '1M'),
                  time_axis=time_of(frame_from(partial)), pivot_tf='1M',
                  label='partial month left', exact=False)
    feb15 = day_index(partial, dt.datetime(2024, 2, 15))
    mar1 = day_index(partial, dt.datetime(2024, 3, 1))
    assert np.all(np.isnan(result.p[day_index(partial, dt.datetime(2024, 2, 1)):mar1])), \
        'February was priced from the partial January'
    assert math.isclose(result.p[mar1], FEB_P), 'the rule must exclude only the partial period'
    assert math.isclose(result.p[day_index(partial, dt.datetime(2024, 4, 1))], MAR_P)

    # Flip control: the identical tape starting exactly at the month border prices February.
    control_rows = month_shape_rows()
    control = offline_pool(control_rows).PivotPoints(pivot_timeframe='1M')
    feb15_control = day_index(control_rows, dt.datetime(2024, 2, 15))
    assert math.isclose(control.p[feb15_control], JAN_P), \
        'a complete first month must price the next month'


def test_partial_week_at_left_edge_is_excluded():
    """Same rule on the Monday grid: a frame starting Wednesday loses its first week."""
    days_wedge = bars(dt.datetime(2024, 4, 24), dt.timedelta(days=1), 5,   # Wed .. Sun
                      lambda i: 130.0, lambda i: 100.0, lambda i: 112.0)
    week_next = bars(MONDAY_2024_04_29, dt.timedelta(days=1), 7,
                     lambda i: 125.0, lambda i: 95.0, lambda i: 110.0)
    week_after = bars(dt.datetime(2024, 5, 6), dt.timedelta(days=1), 7,
                      lambda i: 140.0, lambda i: 95.0, lambda i: 120.0)
    partial = days_wedge + week_next + week_after
    result = offline_pool(partial).PivotPoints(pivot_timeframe='1w')
    assert_levels(result, expected_levels(partial, '1d', '1w'),
                  time_axis=time_of(frame_from(partial)), pivot_tf='1w',
                  label='partial week left', exact=True)
    apr29 = day_index(partial, MONDAY_2024_04_29)
    may6 = day_index(partial, dt.datetime(2024, 5, 6))
    assert np.all(np.isnan(result.p[apr29:may6])), 'Apr 29 week was priced from the partial week'
    # May 6 sees the complete Apr 29 week: (125+95+110)/3 = 110 exactly.
    assert np.all(result.p[may6:] == 110.0)

    # Flip control: starting two days earlier (Monday) the same week is a valid candle.
    full = bars(dt.datetime(2024, 4, 22), dt.timedelta(days=1), 2,
                lambda i: 130.0, lambda i: 100.0, lambda i: 112.0) + partial
    control = offline_pool(full).PivotPoints(pivot_timeframe='1w')
    apr29_control = day_index(full, MONDAY_2024_04_29)
    assert np.all(control.p[apr29_control:apr29_control + 7] == 114.0), \
        'a complete first week must price the next week'


def test_week_levels_switch_on_monday_and_ignore_the_month_border():
    rows = week_shape_rows()
    pool = offline_pool(rows)
    result = pool.PivotPoints(pivot_timeframe='1w')
    assert_levels(result, expected_levels(rows, '1d', '1w'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='1w', label='Monday week', exact=True)
    first = day_index(rows, MONDAY_2024_04_29)
    assert np.all(np.isnan(result.p[:first]))
    for name, value in zip(NAMES, MANUAL_LEVELS):
        assert np.all(getattr(result, name)[first:] == value), name
    may1 = day_index(rows, dt.datetime(2024, 5, 1))
    assert result.p[may1] == MANUAL_P, 'May 1 must keep the Apr 29 week level'
    # A Sunday-anchored week would price Apr 29..May 3 from a different candle; the exact
    # MANUAL block above rules it out (witness: the Sunday variant is shown in
    # test_negative_controls_distinguish_every_wrong_rule).


def test_month_levels_use_the_whole_previous_month_including_leap_day():
    rows = month_shape_rows()
    pool = offline_pool(rows)
    result = pool.PivotPoints(pivot_timeframe='1M')
    assert_levels(result, expected_levels(rows, '1d', '1M'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='1M', label='calendar month', exact=False)
    feb15 = day_index(rows, dt.datetime(2024, 2, 15))
    mar1 = day_index(rows, dt.datetime(2024, 3, 1))
    apr1 = day_index(rows, dt.datetime(2024, 4, 1))
    assert np.all(np.isnan(result.p[:31])), 'January has no previous month here'
    assert math.isclose(result.p[feb15], JAN_P)
    assert math.isclose(result.p[mar1], FEB_P), 'February 2024 must be priced by all 29 days'
    assert math.isclose(result.p[apr1], MAR_P)
    # Witnesses against 28-day / fixed-30-day month bugs on the leap February.
    wrong_28 = traditional_levels(160.0, 20.0, 80.0)[0]     # February without Feb 29
    assert abs(result.p[mar1] - wrong_28) > 1.0


def test_quarter_and_year_boundaries_span_leap_february():
    rows = month_shape_rows()[:-3]
    q2 = bars(dt.datetime(2024, 4, 1), dt.timedelta(days=1), 91,
              lambda i: 300.0 if i == 38 else 170.0,       # May 9 is index 38
              lambda i: 30.0 if i == 71 else 65.0,         # Jun 11 is index 71
              lambda i: 130.0 if i == 90 else 85.0)        # Jun 30 is the last day
    jul = bars(dt.datetime(2024, 7, 1), dt.timedelta(days=1), 14,
               lambda i: 175.0, lambda i: 70.0, lambda i: 88.0)
    rows = rows + q2 + jul
    pool = offline_pool(rows)
    result = pool.PivotPoints(pivot_timeframe='3M')
    assert_levels(result, expected_levels(rows, '1d', '3M'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='3M', label='quarter', exact=False)
    apr1 = day_index(rows, dt.datetime(2024, 4, 1))
    jul1 = day_index(rows, dt.datetime(2024, 7, 1))
    q1_p = traditional_levels(444.4, 20.0, 91.0)[0]        # Q1 = Jan + Feb(leap) + Mar
    q2_p = traditional_levels(300.0, 30.0, 130.0)[0]
    assert np.all(np.isnan(result.p[:apr1])), 'Q1 2024 must wait for a previous quarter'
    assert math.isclose(result.p[apr1], q1_p)
    assert math.isclose(result.p[jul1], q2_p)

    year_rows = year_shape_rows()
    year_result = offline_pool(year_rows).PivotPoints(pivot_timeframe='1Y')
    assert_levels(year_result, expected_levels(year_rows, '1d', '1Y'),
                  time_axis=time_of(frame_from(year_rows)), pivot_tf='1Y',
                  label='year', exact=False)
    y24 = day_index(year_rows, dt.datetime(2024, 1, 1))
    y25 = day_index(year_rows, dt.datetime(2025, 1, 1))
    assert np.all(np.isnan(year_result.p[:y24]))
    assert np.all(year_result.p[y24:y25] == 65.0)          # (100 + 5 + 90) / 3 = 65 exactly
    assert math.isclose(year_result.p[y25], traditional_levels(555.0, 40.0, 333.0)[0]), \
        '2025 must see the leap-day low 40 and the Dec-31 close 333 of 2024'


def test_prefix_and_slice_use_the_full_available_history():
    day = DAY_2024_03_04
    rows_b = three_day_rows()
    rows_a = rows_b[:430]                                  # cut inside day 2 (11:35)
    pool_a = offline_pool(rows_a)
    pool_b = offline_pool(rows_b)
    result_a = pool_a.PivotPoints()
    result_b = pool_b.PivotPoints()
    for name in NAMES:
        assert same_values(getattr(result_a, name), getattr(result_b, name)[:430]), \
            f'{name}: historical rows depend on future bars'
    assert_levels(result_a, expected_levels(rows_a, '5m', '1d'),
                  time_axis=time_of(frame_from(rows_a)), pivot_tf='1d',
                  label='prefix', exact=False)

    axis = time_of(frame_from(rows_b))
    sliced = pool_b.PivotPoints(axis[480])                 # day 2 16:00 .. end
    assert len(sliced) == 864 - 480
    assert np.array_equal(time_of(sliced), axis[480:])
    assert sliced.p[0] == MANUAL_P, 'the slice reset the history warmup'
    for name in NAMES:
        assert same_values(getattr(sliced, name), getattr(result_b, name)[480:]), name

    bounded = pool_b.PivotPoints(axis[288], axis[575])
    assert len(bounded) == 288
    assert np.array_equal(time_of(bounded), axis[288:576])
    for name in NAMES:
        assert same_values(getattr(bounded, name), getattr(result_b, name)[288:576]), name

    # A pool that really lacks the previous day must answer NaN, not borrow from nowhere.
    rows_c = rows_b[288:]
    restricted = offline_pool(rows_c).PivotPoints()
    assert np.all(np.isnan(restricted.p[:288])), 'a pool without day 1 invented levels for day 2'
    for name, value in zip(NAMES, traditional_levels(150.0, 95.0, 110.0)):
        assert math.isclose(getattr(restricted, name)[288], value), name


def test_flat_prices_collapse_every_level_onto_the_same_price():
    day = DAY_2024_03_04
    rows = bars(day, dt.timedelta(days=1), 4, lambda i: 7.5, lambda i: 7.5, lambda i: 7.5)
    pool = offline_pool(rows)
    result = pool.PivotPoints()
    assert np.all(np.isnan(result.p[:1]))
    for name in NAMES:
        assert getattr(result, name)[1:].size == 3
        assert np.all(getattr(result, name)[1:] == 7.5), name
    assert_levels(result, expected_levels(rows, '1d', '1d'), time_axis=time_of(frame_from(rows)),
                  pivot_tf='1d', label='flat', exact=True)


def test_period_candle_is_max_high_min_low_last_close():
    """The three fields come from pinned positions of the previous period, never from the
    open, the mean close or the first close."""
    day = DAY_2024_03_04
    day1 = bars(day, dt.timedelta(minutes=5), 288,
                lambda i: 120.0 if i == 3 else 112.0,
                lambda i: 90.0 if i == 7 else 98.0,
                lambda i: 108.0 if i == 287 else 104.0,
                open_of=lambda i: 118.0 if i % 2 else 90.5)
    rows = day1 + flat_day(day + dt.timedelta(days=1))
    result = offline_pool(rows).PivotPoints()
    for name, value in zip(NAMES, MANUAL_LEVELS):
        assert np.all(getattr(result, name)[288:] == value), name
    # Controls: mean close, first close and open-based candles all give different numbers,
    # so equality with the manual vector above is a real witness for the three rules.
    mean_close = traditional_levels(120.0, 90.0, 104.0 + 4.0 / 288)[0]
    open_based = traditional_levels(118.0, 90.5, 108.0)[0]
    assert abs(MANUAL_P - mean_close) > 1e-9 and abs(MANUAL_P - open_based) > 1e-9


def test_open_and_volume_never_move_the_levels():
    day = DAY_2024_03_04
    base = three_day_rows()
    changed = [(when, low + ((index * 7) % 11) * 0.1, high, low, close, 3.0 + (index % 5))
               for index, (when, _, high, low, close, _) in enumerate(base)]
    first = offline_pool(base).PivotPoints()
    second = offline_pool(changed).PivotPoints()
    for name in NAMES:
        assert same_values(getattr(second, name), getattr(first, name)), name
    # The fixtures really differ in open and volume...
    assert not np.array_equal(frame_from(base).open.to_numpy(), frame_from(changed).open.to_numpy())
    assert not np.array_equal(frame_from(base).volume.to_numpy(), frame_from(changed).volume.to_numpy())
    # ...and moving only the previous day's HIGH moves day 3: the comparison is sensitive.
    moved_day2 = bars(day + dt.timedelta(days=1), dt.timedelta(minutes=5), 288,
                      lambda i: 151.0 if i == 144 else 115.0,
                      lambda i: 95.0 if i == 30 else 101.0,
                      lambda i: 110.0 if i == 287 else 105.0)
    moved = offline_pool(manual_day(day) + moved_day2 + flat_day(day + dt.timedelta(days=2)))
    third = moved.PivotPoints()
    for name in NAMES:
        assert same_values(getattr(third, name)[:576], getattr(first, name)[:576]), name
    assert np.all(np.isfinite(third.p[576:]))
    assert not same_values(third.p[576:], first.p[576:]), 'a high change did not move the levels'


# --------------------------------------------------------------------- parameter validation

class _UnhashableInt(int):
    __hash__ = None


class _UnhashableStr(str):
    __hash__ = None


INVALID_PIVOT = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(1, id='int-one'),
    pytest.param(86400000, id='raw-int-milliseconds'),
    pytest.param(2 ** 70, id='huge-int'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(np.float64(1.0), id='numpy-float'),
    pytest.param(3.5, id='non-integer-float'),
    pytest.param(complex(1, 0), id='complex'),
    pytest.param(None, id='none'),
    pytest.param(b'1d', id='bytes'),
    pytest.param(bytearray(b'1d'), id='bytearray'),
    pytest.param(np.datetime64('2024-01-01'), id='datetime64'),
    pytest.param(np.timedelta64(1, 'D'), id='timedelta64-day'),
    pytest.param(np.timedelta64(1000000, 'ns'), id='timedelta64-ns'),
    pytest.param([1], id='unhashable-list'),
    pytest.param({'1d': 1}, id='unhashable-dict'),
    pytest.param({1}, id='unhashable-set'),
    pytest.param(np.array([1]), id='unhashable-array'),
    pytest.param(np.array(86400000), id='zero-dimensional-array'),
    pytest.param(_UnhashableInt(1), id='unhashable-int-subclass'),
    pytest.param(_UnhashableStr('1d'), id='unhashable-str-subclass'),
]

UNKNOWN_STRINGS = ['2d', '7m', '1D', '4w', '1w0', 'd1', 'M1', '', ' 1d', '1d ', '1 h']


def _expect_no_cache_lookup(pool, monkeypatch):
    """Fail loudly if a rejected request ever reaches the shared indicator cache.

    Returns the lookup list; the guard is active only while the caller's `with
    monkeypatch.context()` block runs, so later valid calls use the real cache."""
    lookups = []

    def guard(*args, **kwargs):
        lookups.append(args)
        raise AssertionError('an invalid pivot_timeframe reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', guard)
    return lookups


@pytest.mark.parametrize('bad', INVALID_PIVOT)
def test_invalid_pivot_timeframe_is_rejected_before_the_cache(bad, monkeypatch):
    pool = offline_pool(three_day_rows())
    warm = pool.PivotPoints(pivot_timeframe='1d')
    snapshot = {name: getattr(warm, name).copy() for name in NAMES}
    lookups = _expect_no_cache_lookup(pool, monkeypatch)
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.PivotPoints(pivot_timeframe=bad)
    assert 'pivot' in str(caught.value).lower(), caught.value
    assert lookups == [], 'invalid pivot_timeframe reached the indicator cache'
    monkeypatch.undo()
    after = pool.PivotPoints(pivot_timeframe='1d')
    for name in NAMES:
        assert same_values(getattr(after, name), snapshot[name]), name


@pytest.mark.parametrize('bad', UNKNOWN_STRINGS)
def test_unknown_timeframe_strings_follow_the_framework_cast(bad, monkeypatch):
    """Unsupported names surface as the accepted LTIExceptionBadTimeframeValue, before cache."""
    pool = offline_pool(three_day_rows())
    lookups = _expect_no_cache_lookup(pool, monkeypatch)
    with pytest.raises(LTIExceptionBadTimeframeValue):
        pool.PivotPoints(pivot_timeframe=bad)
    assert lookups == [], 'an unknown string reached the indicator cache'


def test_str_and_enum_forms_produce_identical_rows():
    pool = offline_pool(three_day_rows())
    by_str = pool.PivotPoints(pivot_timeframe='4h')
    by_enum = pool.PivotPoints(pivot_timeframe=Timeframe.t4h)
    for name in NAMES:
        assert same_values(getattr(by_str, name), getattr(by_enum, name)), name
    expected = expected_levels(three_day_rows(), '5m', '4h')
    axis = time_of(frame_from(three_day_rows()))
    assert_levels(by_str, expected, time_axis=axis, pivot_tf='4h', label='str 4h', exact=False)
    assert_levels(by_enum, expected, time_axis=axis, pivot_tf='4h', label='enum 4h', exact=False)


# ------------------------------------------------------------------- TF pair matrices (public)

OFFLINE_OUTPUT_TFS = [name for name in ALL_TFS if name not in CALENDAR_MONTHS]


def tiny_rows(output_tf, count=3):
    grid_step = dt.timedelta(milliseconds=int(Timeframe.cast(output_tf).value))
    start = dt.datetime(2024, 2, 26) if output_tf == '1w' else DAY_2024_03_04  # both Mondays
    return distinct_rows(start, grid_step, count)


OFFLINE_MATRIX_PAIRS = [(output, pivot) for output in OFFLINE_OUTPUT_TFS for pivot in ALL_TFS
                        if not (output == '1w' and pivot == '1w')]
CALENDAR_ONLINE_OUTPUTS = ('1M', '3M', '1Y', '1w')


@pytest.mark.parametrize('output_tf,pivot_tf', OFFLINE_MATRIX_PAIRS)
def test_grid_pair_matrix_offline(output_tf, pivot_tf, monkeypatch):
    """The offline matrix over every output/pivot pair except the single 1w/1w acceptance.

    A weekly single offline series cannot be served as the accepted OHLCV axis at all
    (LTI aggregates 1w from daily online; verified on the base), so the one accepted pair
    with a 1w OUTPUT axis runs exactly once in the online calendar matrix below against
    the local daily adapter. Rejections with a 1w output still run here because
    validation must precede any data access."""
    rows = tiny_rows(output_tf)
    pool = offline_pool(rows)
    if not grids_nest(output_tf, pivot_tf):
        lookups = _expect_no_cache_lookup(pool, monkeypatch)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.PivotPoints(pivot_timeframe=pivot_tf)
        assert lookups == [], 'a rejected grid pair reached the indicator cache'
        return
    result = pool.PivotPoints(pivot_timeframe=pivot_tf)
    assert_levels(result, expected_levels(rows, output_tf, pivot_tf),
                  time_axis=time_of(frame_from(rows)), pivot_tf=pivot_tf,
                  label=f'{output_tf}/{pivot_tf}', exact=False)


def test_single_weekly_pair_moves_to_online_matrix_without_skip():
    """1w/1w is the only accepted weekly-output pair and it never appears in offline bodies."""
    assert ('1w', '1w') not in OFFLINE_MATRIX_PAIRS
    assert (OFFLINE_MATRIX_PAIRS.count(('1w', '1w')),
            len([pair for pair in OFFLINE_MATRIX_PAIRS if pair[0] == '1w'])) == (0, len(ALL_TFS) - 1)
    online_pairs = [(output, pivot) for output in CALENDAR_ONLINE_OUTPUTS for pivot in ALL_TFS]
    assert len(online_pairs) == len(set(online_pairs))
    accepted_weekly = [pair for pair in online_pairs if pair[0] == '1w' and grids_nest(*pair)]
    assert accepted_weekly == [('1w', '1w')], 'exactly one supported weekly output axis'


def test_rejections_ignore_the_benign_loaded_sample():
    """The canonical rejects must fail even when the loaded bars never cross a bad edge."""
    # 10m bars 10:20 and 10:30 each lie wholly inside one 15m quarter... yet 10m/15m fails.
    safe_10m = distinct_rows(DAY_2024_03_04.replace(hour=10, minute=20), dt.timedelta(minutes=10), 2)
    assert period_start('15m', safe_10m[0][0]) == DAY_2024_03_04.replace(hour=10, minute=15)
    assert period_end('15m', period_start('15m', safe_10m[1][0])) >= safe_10m[1][0] + dt.timedelta(minutes=10)
    # Mondays Apr 1..22 2024: every loaded week stays inside April... yet 1w/1M fails.
    safe_weeks = distinct_rows(dt.datetime(2024, 4, 1), dt.timedelta(days=7), 4)
    assert all(period_start('1M', period_start('1w', row[0])) == dt.datetime(2024, 4, 1)
               and period_end('1w', period_start('1w', row[0])) <= dt.datetime(2024, 5, 1)
               for row in safe_weeks)
    # 3m bars 00:03 and 00:06 both fit into the 10m period 00:00..00:10... yet 3m/10m fails.
    safe_3m = distinct_rows(DAY_2024_03_04 + dt.timedelta(minutes=3), dt.timedelta(minutes=3), 2)

    samples = [('10m', '15m', safe_10m), ('1w', '1M', safe_weeks), ('1h', '5m', distinct_rows(
                   DAY_2024_03_04.replace(hour=10), dt.timedelta(hours=1), 2)),
               ('3m', '10m', safe_3m), ('1w', '1Y', safe_weeks), ('1d', '10m', distinct_rows(
                   DAY_2024_03_04, dt.timedelta(days=1), 2))]
    for output_tf, pivot_tf, rows in samples:
        assert not grids_nest(output_tf, pivot_tf), (output_tf, pivot_tf)
        pool = offline_pool(rows)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.PivotPoints(pivot_timeframe=pivot_tf)


# ------------------------------------------------------------------------- pool behaviors

def test_independent_answers_per_pivot_timeframe_in_one_pool():
    rows = three_day_rows()
    pool = offline_pool(rows)
    answers = {}
    for pivot_tf in ('15m', '1h', '4h', '1d', '1w', '1M'):
        result = pool.PivotPoints(pivot_timeframe=pivot_tf)
        assert_levels(result, expected_levels(rows, '5m', pivot_tf),
                      time_axis=time_of(frame_from(rows)), pivot_tf=pivot_tf,
                      label=f'pool {pivot_tf}', exact=False)
        answers[pivot_tf] = result
    # Intraday pivots give finite rows; the week and month pivots see only a partial month
    # and a single (incomplete) week, so they must answer NaN: a shared cache entry cannot
    # hide behind identical call kwargs.
    assert math.isfinite(answers['1h'].p[700]) and math.isfinite(answers['1d'].p[700])
    for name in NAMES:
        assert np.all(np.isnan(getattr(answers['1M'], name))), 'the partial month produced levels'
        assert np.all(np.isnan(getattr(answers['1w'], name))), 'one week produced levels'
    # A second call for one pivot is stable and equals the first.
    again = pool.PivotPoints(pivot_timeframe='1h')
    for name in NAMES:
        assert same_values(getattr(again, name), getattr(answers['1h'], name)), name


def test_result_has_exactly_eleven_price_outputs():
    pool = offline_pool(three_day_rows())
    result = pool.PivotPoints()
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == set(NAMES), numeric
    for name in NAMES:
        values = getattr(result, name)
        assert values.dtype == np.dtype('float64') and values.ndim == 1

    module = importlib.import_module(MODULE)
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    assert [item['name'] for item in module.OUTPUT_SERIES] == list(NAMES)
    for item in module.OUTPUT_SERIES:
        assert item == {'name': item['name'], 'type': 'price', 'range': None}, item

    for view_name, view in (('slice', result[:100]), ('copy', result.copy())):
        numeric_view = {key for key, data in view.data.items()
                        if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
        assert numeric_view == set(NAMES), (view_name, numeric_view)
        assert view.data['output_series'] == module.OUTPUT_SERIES, view_name
    for name in NAMES:
        assert same_values(getattr(result[:576], name), getattr(result, name)[:576]), name


# -------------------------------------------------------------------- online local profile

def aggregate(rows, minutes):
    """Nested-bar rollup of the raw tape: first open, max high, min low, last close, sum vol."""
    out = []
    for start in range(0, len(rows), minutes):
        window = rows[start:start + minutes]
        out.append((window[0][0], window[0][1], max(row[2] for row in window),
                    min(row[3] for row in window), window[-1][4],
                    sum(row[5] for row in window)))
    return out


def daily_tape_rows(first=dt.datetime(2023, 1, 1), last=dt.datetime(2025, 2, 28)):
    rows = []
    day = first
    position = 0
    while day <= last:
        fields = distinct_fields(float(position))
        rows.append((day, fields['open'], fields['high'], fields['low'], fields['close'],
                     fields['volume']))
        day += dt.timedelta(days=1)
        position += 1
    return rows


def tape_axis(rows):
    return np.array([np.datetime64(row[0], 'ms') for row in rows], dtype='datetime64[ms]')


def tape_column(rows, index):
    return [float(row[index]) for row in rows]


def oracle_on_axis(axis, rows, pivot_tf):
    """Expected rows on a given output axis, computed from the raw daily tape only."""
    candles = pivot_candles([row[0] for row in rows], tape_column(rows, 2), tape_column(rows, 3),
                            tape_column(rows, 4), pivot_tf)
    expected = {name: [] for name in NAMES}
    for stamp in axis:
        when = to_naive(stamp)
        candle = candles.get(previous_key(pivot_tf, period_start(pivot_tf, when)))
        values = [math.nan] * 11 if candle is None else traditional_levels(*candle)
        for name, value in zip(NAMES, values):
            expected[name].append(value)
    return {name: np.array(values, dtype=np.float64) for name, values in expected.items()}


@pytest.fixture
def daily_online(monkeypatch, lti_environment):
    """Real online path: local adapter, LTI's own SQLite producer and cache, daily tape."""
    rows = daily_tape_rows()
    source = LocalSource([{(SYMBOL, '1d'): [(np.datetime64(row[0], 'ms'), *row[1:]) for row in rows]}],
                         history_start='2023-01-01')
    database = lti_environment.work / 'pivot-online-daily.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), '2023-01-01', '2025-02-28',
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source, rows
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


@pytest.mark.parametrize('output_tf', CALENDAR_ONLINE_OUTPUTS)
@pytest.mark.parametrize('pivot_tf', ALL_TFS)
def test_grid_pair_matrix_calendar_outputs_online(output_tf, pivot_tf, daily_online, monkeypatch):
    """1M/3M/1Y/1w outputs aggregate from the daily tape; only nesting pivots are accepted."""
    pool, source, rows = daily_online
    if not grids_nest(output_tf, pivot_tf):
        lookups = _expect_no_cache_lookup(pool, monkeypatch)
        requests_before = len(source.requests)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.PivotPoints(SYMBOL, output_tf, '2023-01-01', '2025-02-28', pivot_timeframe=pivot_tf)
        assert len(source.requests) == requests_before, 'a rejected pair queried the source'
        assert lookups == []
        return
    axis = pool.OHLCV(SYMBOL, output_tf, '2023-01-01', '2025-02-28').time
    result = pool.PivotPoints(SYMBOL, output_tf, '2023-01-01', '2025-02-28', pivot_timeframe=pivot_tf)
    assert np.array_equal(time_of(result), np.asarray(axis, dtype='datetime64[ms]'))
    expected = oracle_on_axis(time_of(result), rows, pivot_tf)
    assert_levels(result, expected, time_axis=axis, pivot_tf=pivot_tf,
                  label=f'online {output_tf}/{pivot_tf}', exact=False)
    if output_tf == '1w' and pivot_tf == '1w':
        # The first calendar week has no completed preceding week; every later weekly
        # axis row has one on this contiguous daily tape: one NaN prefix, then finite.
        first_finite = next(i for i, value in enumerate(result.p) if math.isfinite(value))
        assert 0 < first_finite == 1, 'exactly the incomplete first week must answer NaN'
        for name in NAMES:
            values = getattr(result, name)
            assert np.all(np.isnan(values[:first_finite])), name
            assert np.isfinite(values[first_finite:]).all(), name


def test_online_daily_axis_over_monthly_pivot(daily_online):
    """1d/1M over the real SQLite path: leap February levels and first-period NaN."""
    pool, source, rows = daily_online
    result = pool.PivotPoints(SYMBOL, '1d', '2023-01-01', '2025-02-28', pivot_timeframe='1M')
    axis = tape_axis(rows)
    assert np.array_equal(time_of(result), axis)
    expected = oracle_on_axis(axis, rows, '1M')
    assert_levels(result, expected, time_axis=axis, pivot_tf='1M',
                  label='online 1d/1M', exact=False)
    index_of = {row[0]: position for position, row in enumerate(rows)}
    jan_rows = [row for row in rows if row[0].year == 2024 and row[0].month == 1]
    feb_rows = [row for row in rows if row[0].year == 2024 and row[0].month == 2]
    jan_candle = (max(row[2] for row in jan_rows), min(row[3] for row in jan_rows), jan_rows[-1][4])
    feb_candle = (max(row[2] for row in feb_rows), min(row[3] for row in feb_rows), feb_rows[-1][4])
    assert len(feb_rows) == 29, 'the tape must carry the leap February'
    assert math.isclose(result.p[index_of[dt.datetime(2024, 2, 15)]], traditional_levels(*jan_candle)[0])
    assert math.isclose(result.p[index_of[dt.datetime(2024, 3, 1)]], traditional_levels(*feb_candle)[0])
    assert np.all(np.isnan(result.p[index_of[dt.datetime(2023, 1, 1)]:index_of[dt.datetime(2023, 2, 1)]]))
    assert source.requests, 'the local adapter was never asked for bars'

    # A subrange recomputes nothing: the slice equals the full-axis suffix.
    axis_ms = time_of(result)
    sliced = pool.PivotPoints(SYMBOL, '1d', axis_ms[index_of[dt.datetime(2024, 1, 15)]],
                              axis_ms[index_of[dt.datetime(2024, 6, 30)]], pivot_timeframe='1M')
    assert len(sliced) == index_of[dt.datetime(2024, 6, 30)] - index_of[dt.datetime(2024, 1, 15)] + 1
    for name in NAMES:
        assert same_values(getattr(sliced, name),
                           getattr(result, name)[index_of[dt.datetime(2024, 1, 15)]:
                                                 index_of[dt.datetime(2024, 6, 30)] + 1]), name


def test_online_incompatible_pair_never_queries_the_source(daily_online):
    pool, source, _ = daily_online
    warm = pool.PivotPoints(SYMBOL, '1M', '2023-01-01', '2025-02-28', pivot_timeframe='3M')
    snapshot = {name: getattr(warm, name).copy() for name in NAMES}
    requests_before = len(source.requests)
    for pivot_tf in ('1d', '1w', '5m', '4h'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.PivotPoints(SYMBOL, '1M', '2023-01-01', '2025-02-28', pivot_timeframe=pivot_tf)
    assert len(source.requests) == requests_before, 'a rejected call re-read the source'
    after = pool.PivotPoints(SYMBOL, '1M', '2023-01-01', '2025-02-28', pivot_timeframe='3M')
    for name in NAMES:
        assert same_values(getattr(after, name), snapshot[name]), name


@pytest.fixture
def hourly_online(monkeypatch, lti_environment):
    """LocalSource serving a full UTC day of 5m bars plus its consistent hourly rollup."""
    five = hourly_target_rows()
    rows_5m = [(np.datetime64(row[0], 'ms'), *row[1:]) for row in five]
    rows_1h = aggregate(rows_5m, 12)
    source = LocalSource([{(SYMBOL, '5m'): rows_5m, (SYMBOL, '1h'): rows_1h}],
                         history_start='2024-03-04')
    database = lti_environment.work / 'pivot-online-5m.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), '2024-03-04',
                          np.datetime64('2024-03-04T23:55', 'ms'),
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source, five
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def test_online_five_minute_over_hourly_pivot(hourly_online):
    pool, source, five = hourly_online
    axis = tape_axis(five)
    result = pool.PivotPoints(SYMBOL, '5m', '2024-03-04', np.datetime64('2024-03-04T23:55', 'ms'),
                              pivot_timeframe='1h')
    assert np.array_equal(time_of(result), axis)
    expected = oracle_on_axis(axis, five, '1h')
    assert_levels(result, expected, time_axis=axis, pivot_tf='1h',
                  label='online 5m/1h', exact=False)
    for name, value in zip(NAMES, HOUR_09_LEVELS):
        assert np.all(getattr(result, name)[120:132] == value), name
    assert result.p[132] == 114.0  # 11:00 switches to the 10:00 hour

    # A request for the second half is computed from the FULL history: warmup is not reset.
    sliced = pool.PivotPoints(SYMBOL, '5m', axis[120], np.datetime64('2024-03-04T23:55', 'ms'),
                              pivot_timeframe='1h')
    assert sliced.p[0] == MANUAL_P
    for name in NAMES:
        assert same_values(getattr(sliced, name), getattr(result, name)[120:]), name
    assert source.requests, 'the local adapter was never asked for bars'
    again = pool.PivotPoints(SYMBOL, '5m', '2024-03-04', np.datetime64('2024-03-04T23:55', 'ms'),
                             pivot_timeframe='1h')
    for name in NAMES:
        assert same_values(getattr(again, name), getattr(result, name)), name


def test_online_missing_pivot_period_gives_nan_without_fallback(monkeypatch, lti_environment):
    """The 10:00 hour is absent from BOTH adapter keys: 11:00..11:55 must stay NaN and the
    12:00 hour must return to the 11:00 candle (never back to the 09:00 manual candle)."""
    five = hourly_target_rows()
    without_hour10 = [row for row in five if not (10 <= row[0].hour < 11)]
    rows_5m = [(np.datetime64(row[0], 'ms'), *row[1:]) for row in without_hour10]
    source = LocalSource([{(SYMBOL, '5m'): rows_5m,
                           (SYMBOL, '1h'): aggregate(rows_5m, 12)}], history_start='2024-03-04')
    database = lti_environment.work / 'pivot-online-gap.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), '2024-03-04',
                          np.datetime64('2024-03-04T23:55', 'ms'),
                          quotation_database=str(database), print_log=False,
                          restore_empty_bars=False)
    try:
        result = pool.PivotPoints(SYMBOL, '5m', '2024-03-04',
                                  np.datetime64('2024-03-04T23:55', 'ms'), pivot_timeframe='1h')
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()
    assert len(result) == 288, 'the hourly gap must stay on the source axis, not shrink it'
    # 10:00 itself is still priced by the closed 09:00 candle (anti-leak witness).
    for name, value in zip(NAMES, HOUR_09_LEVELS):
        assert np.all(getattr(result, name)[120:132] == value), name
    for name in NAMES:
        assert np.all(np.isnan(getattr(result, name)[132:144])), \
            f'{name}: the missing 10:00 hour was replaced by the 09:00 candle'
    for name, value in zip(NAMES, HOUR_11_LEVELS):
        assert np.allclose(getattr(result, name)[144:156], value), name
    assert math.isfinite(result.p[108])  # control: 09:00 hour is priced by 08:00


# ---------------------------------------------------------------------- drawing metadata

def _resolve_panels(metadata):
    """Resolve drawing panels the way plotting._plot_layout does."""
    series = metadata['series']
    resolved = []
    for layer in metadata['layers']:
        kind = layer['kind']
        if kind == 'line':
            scale = series[layer['field']]['scale'] if layer['field'] in series else None
            resolved.append((layer, layer.get('panel') or scale or layer.get('group') or 'price'))
    return resolved


def test_drawing_declares_eleven_price_lines():
    pool = offline_pool(three_day_rows())
    metadata = pool.PivotPoints().drawing_metadata()
    for name in NAMES:
        described = metadata['series'][name]
        assert described['unit'] == 'price' and described['scale'] == 'price', (name, described)
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert sorted(layer['field'] for layer in lines) == sorted(NAMES), metadata['layers']
    assert len(metadata['layers']) == 11, 'PivotPoints declares price lines only'
    for layer, panel in _resolve_panels(metadata):
        assert panel == 'price', f'{layer["field"]} left the price panel: {panel!r}'


def test_plot_on_agg_draws_eleven_price_lines(tmp_path):
    rows = three_day_rows()
    pool = offline_pool(rows)
    result = pool.PivotPoints()
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) == 2, 'price lines must not add a panel'
        ax_price, ax_volume = fig.axes
        drawn = []
        for line in ax_price.lines:
            ydata = np.asarray(line.get_ydata(), dtype=np.float64)
            for name in NAMES:
                if same_values(ydata, getattr(result, name)):
                    drawn.append(name)
        assert sorted(drawn) == sorted(NAMES), f'the 11 level lines are not all on price: {drawn}'
        for line in ax_volume.lines:
            ydata = np.asarray(line.get_ydata(), dtype=np.float64)
            for name in NAMES:
                assert not same_values(ydata, getattr(result, name)), f'{name} leaked to volume'
        fig.savefig(tmp_path / 'pivot.png')
        assert (tmp_path / 'pivot.png').read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


@pytest.mark.parametrize('first,last,pivot_tf,finite_rows', [
    ('2024-03-01', '2024-03-05', '1M', 0),
    ('2024-03-04', '2024-03-08', '1w', 0),
    ('2024-03-01', '2024-04-05', '1M', 5),
    ('2024-02-13', '2024-04-05', '1M', 5),
])
def test_online_available_daily_axis_without_completed_pivot(
        first, last, pivot_tf, finite_rows, monkeypatch, lti_environment):
    """Missing pivot candles preserve the axis; a closed March still supplies April."""
    start, end = dt.datetime.fromisoformat(first), dt.datetime.fromisoformat(last)
    rows = [(start + dt.timedelta(days=i), 100., 120., 90., 108., 1.)
            for i in range((end - start).days + 1)]
    source = LocalSource([{(SYMBOL, '1d'): [(np.datetime64(t, 'ms'), *fields)
                                          for t, *fields in rows]}], history_start=first)
    database = lti_environment.work / 'pivot-missing-candle.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), first, last,
                          quotation_database=str(database), print_log=False)
    try:
        axis = pool.OHLCV(SYMBOL, '1d').time
        assert np.array_equal(axis, tape_axis(rows))
        result = pool.PivotPoints(SYMBOL, '1d', pivot_timeframe=pivot_tf)
        expected = oracle_on_axis(axis, rows, pivot_tf)
        assert np.isfinite(expected['p']).sum() == finite_rows
        assert_levels(result, expected, time_axis=axis, pivot_tf=pivot_tf,
                      label='available daily axis', exact=True)
        for name in NAMES:
            assert getattr(result, name).dtype == np.dtype('float64')
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


@pytest.mark.parametrize('failed_tf,error_type', [
    ('1d', lti.exceptions.LTIExceptionTooLittleData),
    ('1d', RuntimeError),
    ('1M', RuntimeError),
])
def test_missing_pivot_handling_preserves_other_read_errors(
        failed_tf, error_type, daily_online, monkeypatch):
    """Only an unavailable pivot is optional; output-axis and source errors propagate."""
    from live_trading_indicators.indicators_set import IndicatorProxy
    pool, _, _ = daily_online
    original = IndicatorProxy.full_data
    error = error_type('read failure sentinel')

    def read(proxy, symbols, timeframe, **kwargs):
        if proxy.indicator_name == 'OHLCV' and Timeframe.cast(timeframe) == Timeframe.cast(failed_tf):
            raise error
        return original(proxy, symbols, timeframe, **kwargs)

    monkeypatch.setattr(IndicatorProxy, 'full_data', read)
    with pytest.raises(error_type) as caught:
        pool.PivotPoints(SYMBOL, '1d', pivot_timeframe='1M')
    assert caught.value is error
