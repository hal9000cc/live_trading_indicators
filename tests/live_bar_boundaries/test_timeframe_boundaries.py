from dataclasses import dataclass

import numpy as np
import pytest

from live_trading_indicators import Timeframe

from .helpers import DAY, assert_upper_label, price_row, result_rows, utc


SYMBOL = "boundary-matrix"


@dataclass(frozen=True)
class Period:
    tf: str
    previous: str
    begin: str
    end: str
    inside: str
    exact_only: bool = False


# P, B and E are explicit UTC labels. In particular, weeks start Monday,
# February 2024 has 29 days, and the previous year in the year case has 366.
DIRECT = [
    Period("1s", "2024-02-29T00:00:00", "2024-02-29T00:00:01", "2024-02-29T00:00:02", "2024-02-29T00:00:01.500"),
    Period("1m", "2024-02-29T00:00", "2024-02-29T00:01", "2024-02-29T00:02", "2024-02-29T00:01:30"),
    Period("3m", "2024-02-29T00:00", "2024-02-29T00:03", "2024-02-29T00:06", "2024-02-29T00:04"),
    Period("5m", "2024-02-29T00:00", "2024-02-29T00:05", "2024-02-29T00:10", "2024-02-29T00:07"),
    Period("10m", "2024-02-29T00:00", "2024-02-29T00:10", "2024-02-29T00:20", "2024-02-29T00:15"),
    Period("15m", "2024-02-29T00:00", "2024-02-29T00:15", "2024-02-29T00:30", "2024-02-29T00:29:59.999"),
    Period("30m", "2024-02-29T00:00", "2024-02-29T00:30", "2024-02-29T01:00", "2024-02-29T00:45"),
    Period("1h", "2024-02-29T00:00", "2024-02-29T01:00", "2024-02-29T02:00", "2024-02-29T01:30"),
    Period("2h", "2024-02-29T00:00", "2024-02-29T02:00", "2024-02-29T04:00", "2024-02-29T03:00"),
    Period("4h", "2024-02-29T00:00", "2024-02-29T04:00", "2024-02-29T08:00", "2024-02-29T06:00"),
    Period("6h", "2024-02-29T00:00", "2024-02-29T06:00", "2024-02-29T12:00", "2024-02-29T09:00"),
    Period("8h", "2024-02-29T00:00", "2024-02-29T08:00", "2024-02-29T16:00", "2024-02-29T12:00"),
    Period("12h", "2024-02-29T00:00", "2024-02-29T12:00", "2024-03-01T00:00", "2024-02-29T18:00"),
    Period("1d", "2024-02-28", "2024-02-29", "2024-03-01", "2024-02-29T12:00"),
]

AGGREGATED = [
    Period("1w", "2024-02-26", "2024-03-04", "2024-03-11", "2024-03-06T23:59:59.999"),
    Period("1M", "2024-01-01", "2024-02-01", "2024-03-01", "2024-02-29T23:59:59.999"),
    Period("1M", "2024-02-01", "2024-03-01", "2024-04-01", "2024-03-03T12:00", exact_only=True),
    Period("3M", "2024-01-01", "2024-04-01", "2024-07-01", "2024-04-03T23:59:59.999"),
    Period("1Y", "2024-01-01", "2025-01-01", "2026-01-01", "2025-01-03T23:59:59.999"),
]


def phases(periods):
    return [
        pytest.param(period, exact, id=f"{period.tf}-{phase}{'-after-leap-February' if period.exact_only else ''}")
        for period in periods
        for phase, exact in (("inside", False), ("transition", True))
        if exact or not period.exact_only
    ]


def test_matrix_covers_every_supported_timeframe():
    assert {period.tf for period in DIRECT + AGGREGATED} == {str(tf) for tf in Timeframe}


def record_comparison(pool, period, upper, expected, evidence):
    evidence("expected_rows", expected)
    actual = result_rows(pool.OHLCV(SYMBOL, period.tf))
    evidence("public_rows", actual)
    assert_upper_label(actual, upper)
    assert actual == expected


@pytest.mark.parametrize("period,exact", phases(DIRECT))
@pytest.mark.parametrize("present", [False, True], ids=["absent", "zero-volume-data"])
@pytest.mark.parametrize("incomplete", [False, True], ids=["closed-only", "include-current"])
def test_direct_source_boundary(period, exact, present, incomplete, clock, local_source, pools, evidence):
    previous, begin, end, inside = map(utc, (period.previous, period.begin, period.end, period.inside))
    assert previous < begin < inside < end
    clock.set(begin if exact else inside)
    closed = price_row(previous, 100, 29)
    current = price_row(begin, 240, 0)
    future = price_row(end, 900, 997)
    supplied = [closed, current, future] if present else [closed, future]
    local_source({(SYMBOL, period.tf): supplied})
    pool = pools(previous, with_incomplete_bar=incomplete, restore_empty_bars=True)
    expected = [closed, current] if incomplete and present else [closed]
    record_comparison(pool, period, expected[-1][0], expected, evidence)


def input_days(start, stop, price, *, current=False):
    rows = [
        price_row(label, price + i % 19, (7 * i if current else 11 + i))
        for i, label in enumerate(np.arange(start, stop, DAY))
    ]
    # Distinguish interval extrema from the opening and closing prices.
    if len(rows) >= 3:
        label, open_, _, _, close, volume = rows[1]
        rows[1] = (label, open_, price + 42, price - 13, close, volume)
    return rows


def aggregate(label, inputs):
    return (label, inputs[0][1], max(row[2] for row in inputs), min(row[3] for row in inputs),
            inputs[-1][4], sum(row[5] for row in inputs))


@pytest.mark.parametrize("period,exact", phases(AGGREGATED))
@pytest.mark.parametrize("present", [False, True], ids=["absent", "daily-data"])
@pytest.mark.parametrize("incomplete", [False, True], ids=["closed-only", "include-current"])
def test_aggregation_boundary(period, exact, present, incomplete, clock, local_source, pools, evidence):
    previous, begin, end, inside = map(utc, (period.previous, period.begin, period.end, period.inside))
    assert previous < begin < inside < end
    now = begin if exact else inside
    clock.set(now)

    previous_days = input_days(previous, begin, 100)
    tomorrow = utc(now.astype("datetime64[D]") + DAY)
    current_days = input_days(begin, tomorrow, 260, current=True) if present else []
    # Inside cases put this quote only 1 ms after now. In the week, quarter,
    # and year it can contaminate the current aggregate without adding a label.
    later_day = price_row(tomorrow, 900, 997)
    local_source({(SYMBOL, "1d"): previous_days + current_days + [later_day]})

    expected = [aggregate(previous, previous_days)]
    if incomplete and present:
        expected.append(aggregate(begin, current_days))

    pool = pools(previous, with_incomplete_bar=incomplete, restore_empty_bars=True)
    record_comparison(pool, period, expected[-1][0], expected, evidence)


@pytest.mark.parametrize("period", [case for case in AGGREGATED if not case.exact_only], ids=lambda period: f"{period.tf}-{period.begin}")
def test_aggregate_uses_first_available_current_day(period, clock, local_source, pools, evidence):
    previous, begin = map(utc, (period.previous, period.begin))
    clock.set(begin + 3 * DAY)
    previous_days = input_days(previous, begin, 100)
    later_days = [price_row(begin + DAY, 300, 0), price_row(begin + 2 * DAY, 250, 53)]
    local_source({(SYMBOL, "1d"): previous_days + later_days})

    expected = [aggregate(previous, previous_days), aggregate(begin, later_days)]
    pool = pools(previous, with_incomplete_bar=True, restore_empty_bars=False)
    record_comparison(pool, period, begin, expected, evidence)
