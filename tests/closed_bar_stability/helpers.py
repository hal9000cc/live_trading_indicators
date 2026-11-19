import math
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np


class Candle(NamedTuple):
    time: str
    open: float
    high: float
    low: float
    close: float
    volume: float


FIELDS = Candle._fields
DAY = np.timedelta64(1, "D")


def utc_label(time):
    label = np.datetime_as_string(np.datetime64(time), unit="auto", timezone="UTC")
    if "T" not in label:
        return f"{label}T00:00:00.000Z"
    return str(label)


def candles_from_columns(columns):
    return [Candle(utc_label(time), *map(float, values)) for time, *values in zip(*columns)]


@dataclass(frozen=True)
class Period:
    timeframe: str
    begin: str
    end: str
    last_close: int
    next_close: int
    expected: Candle

    @property
    def last_day(self):
        return str(np.datetime64(self.end) - DAY)

    def daily_rows(self):
        days = np.arange(self.begin, self.end, dtype="datetime64[D]")
        index = np.arange(len(days))
        opens = 21 + index % 5
        highs = 35 + index % 7
        lows = 11 + index % 3
        closes = 24 + index % 4
        volumes = 100 + 3 * index

        opens[0] = 27
        highs[2] = 79
        lows[4] = 3
        closes[-1] = self.last_close
        return candles_from_columns((days, opens, highs, lows, closes, volumes))

    def next_day(self):
        return Candle(utc_label(self.end), 38, 120, 1, self.next_close, 9_000)


# Open and close come from the endpoints, high and low from days 3 and 5.
# The volumes are 100*n + 3*n*(n-1)/2 for n = 7, 29, 91, and 366 days.
PERIODS = (
    Period("1w", "2025-01-06", "2025-01-13", 17, 18, Candle("2025-01-06T00:00:00.000Z", 27, 79, 3, 17, 763)),
    Period("1M", "2024-02-01", "2024-03-01", 32, 44, Candle("2024-02-01T00:00:00.000Z", 27, 79, 3, 32, 4_118)),
    Period("3M", "2024-01-01", "2024-04-01", 33, 45, Candle("2024-01-01T00:00:00.000Z", 27, 79, 3, 33, 21_385)),
    Period("1Y", "2024-01-01", "2025-01-01", 34, 46, Candle("2024-01-01T00:00:00.000Z", 27, 79, 3, 34, 236_985)),
)


def assert_candle(actual, expected):
    differences = [
        f"{field}: actual={got!r}, expected={want!r}"
        for field, got, want in zip(FIELDS, actual, expected)
        if got != want
    ]
    assert not differences, "; ".join(differences)


def closed_candle(rows, begin):
    matches = [row for row in rows if row.time == begin]
    assert len(matches) == 1, f"expected one bar at {begin}, got {len(matches)} (labels: {[row.time for row in rows]})"
    return matches[0]


def record_candle(row):
    return {
        field: str(value) if isinstance(value, float) and not math.isfinite(value) else value
        for field, value in row._asdict().items()
    }
