"""A bounded independent transport tape. Every price and volume is synthetic."""
from datetime import datetime, timezone
import hashlib
import json

FIELDS = ("time", "open", "high", "low", "close", "volume")
SMALL_NAMES = {"OHLCV", "MACD", "VolumeClusters", "RangeBars"}
DAY = 86_400_000
DURATIONS = {"1m": 60_000, "1h": 3_600_000}


def epoch_ms(value):
    instant = datetime.fromisoformat(value)
    elapsed = instant - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return elapsed.days * DAY + elapsed.seconds * 1000 + elapsed.microseconds // 1000


def utc(value):
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_snapshot(path):
    start = epoch_ms("2024-02-03T00:00:00+00:00")
    end = start + 3 * DAY
    minutes = []
    hours = []
    for hour in range(72):
        opening = 300 + 3 * (hour % 11) + (hour // 11) * 5
        for minute in range(60):
            price = opening + ((minute + 3 * hour) % 13) - 6
            close = price + (-2 if minute % 3 == 0 else 1)
            volume = ((hour + 4 * minute) % 19) * 3
            low, high = min(price, close) - 1, max(price, close) + 1
            if hour == 25:
                price = close = low = high = opening
            stamp = start + hour * DURATIONS["1h"] + minute * DURATIONS["1m"]
            minutes.append([stamp, price, high, low, close, volume])
        block = minutes[-60:]
        hours.append([block[0][0], block[0][1], max(row[2] for row in block),
                      min(row[3] for row in block), block[-1][4], sum(row[5] for row in block)])
    snapshot = {
        "schemaVersion": 1,
        "kind": "synthetic",
        "source": "Independent controlled UTC tape",
        "symbol": "task056",
        "provenance": {"description": "Generated test tape, no market data"},
        "windows": {
            "display": [utc(end - DAY), utc(end)],
            "clusters": [utc(start + DAY), utc(start + 2 * DAY)],
            "range": [utc(end - DAY + 5 * DURATIONS["1h"]), utc(end - DAY + 6 * DURATIONS["1h"])],
        },
        "rangeWidth": 8.0,
        "bars": {"1h": hours, "1m": minutes},
    }
    path.write_text(json.dumps(snapshot, separators=(",", ":"), allow_nan=False) + "\n")
    return snapshot
