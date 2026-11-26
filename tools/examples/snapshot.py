"""Bounded inputs for the notebook showcase."""

import csv
import hashlib
import io
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile


FIELDS = ("time", "open", "high", "low", "close", "volume")
DAY = 86_400_000
CADENCE = {"1h": 3_600_000, "1m": 60_000, "1d": DAY}
MAX_DAYS = 31
ARCHIVE_ORIGINS = {
    "vision": "https://data.binance.vision",
    "s3": "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision",
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    return sha256(path.read_bytes())


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def millis(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() != UTC.utcoffset(None):
        raise ValueError(f"Expected a UTC datetime: {value}")
    return int(timestamp.timestamp() * 1000)


def utc(millisecond):
    return datetime.fromtimestamp(millisecond / 1000, UTC).isoformat().replace("+00:00", "Z")


def load_snapshot(path):
    snapshot = json.loads(path.read_bytes())
    if snapshot["schemaVersion"] != 1 or snapshot["kind"] not in {"synthetic", "market"}:
        raise ValueError("Invalid snapshot schema or kind")
    if not snapshot["source"] or not snapshot["symbol"] or not isinstance(snapshot["provenance"], dict):
        raise ValueError("The snapshot needs source, symbol and provenance")
    if snapshot["kind"] == "market" and not snapshot["provenance"]:
        raise ValueError("Market provenance is required")
    width = snapshot["rangeWidth"]
    if type(width) not in (int, float) or not math.isfinite(width) or width <= 0:
        raise ValueError("rangeWidth must be a positive finite number")
    bars = snapshot["bars"]
    if bars.keys() != {"1h", "1m"}:
        raise ValueError("Expected 1h and 1m bar tables")
    for timeframe, rows in bars.items():
        cadence = CADENCE[timeframe]
        if not rows or len(rows) * cadence > MAX_DAYS * DAY:
            raise ValueError(f"Empty or unbounded {timeframe} table")
        start = rows[0][0]
        if start % DAY or len(rows) * cadence % DAY:
            raise ValueError(f"Expected complete UTC days of {timeframe} bars")
        for index, (time, opening, high, low, closing, volume) in enumerate(rows):
            if type(time) is not int or time != start + index * cadence:
                raise ValueError(f"Invalid UTC grid in {timeframe} row {index}")
            values = (opening, high, low, closing, volume)
            if (not all(type(v) in (int, float) and math.isfinite(v) for v in values)
                    or not 0 < low <= min(opening, closing) <= max(opening, closing) <= high
                    or volume < 0):
                raise ValueError(f"Invalid OHLCV values in {timeframe} row {index}")

    for key, timeframes in {"display": ("1h",), "clusters": ("1h", "1m"), "range": ("1m",)}.items():
        begin, end = map(millis, snapshot["windows"][key])
        for timeframe in timeframes:
            rows = bars[timeframe]
            cadence = CADENCE[timeframe]
            if not rows[0][0] <= begin < end <= rows[-1][0] + cadence or begin % cadence or end % cadence:
                raise ValueError(f"Window {key} is outside the aligned {timeframe} snapshot")

    # OHLCVM and VolumeClusters both calculate their lower timeframe over the hourly pool horizon.
    if bars["1m"][0][0] > bars["1h"][0][0] or bars["1m"][-1][0] + CADENCE["1m"] < bars["1h"][-1][0] + CADENCE["1h"]:
        raise ValueError("The minute table must cover the complete hourly calculation horizon")
    return snapshot


def aggregate(rows, group_size):
    output = []
    for index in range(0, len(rows), group_size):
        group = rows[index:index + group_size]
        output.append([group[0][0], group[0][1], max(row[2] for row in group),
                       min(row[3] for row in group), group[-1][4], sum(row[5] for row in group)])
    return output


def quote_tables(snapshot, profile):
    tables = snapshot["bars"].copy()
    if profile == "full":
        tables["1d"] = aggregate(tables["1h"], 24)
    return tables


def make_small(path):
    start = millis("2022-07-01T00:00:00Z")
    minutes = []
    previous = 1000
    for i in range(3 * 1440):
        close = round(1000 + 18 * math.sin(i / 95) + 5 * math.sin(i / 11), 3)
        high, low = max(previous, close) + 0.4, min(previous, close) - 0.4
        volume = (i % 39) + 1
        if i == 1445:
            high += 18
        if 1499 <= i < 1560:
            close = high = low = previous
            volume = 0 if i < 1559 else 5000
        minutes.append([start + i * CADENCE["1m"], previous, high, low, close, volume])
        previous = close
    windows = {"display": [utc(start + DAY), utc(start + 3 * DAY)],
               "clusters": [utc(start + DAY), utc(start + 2 * DAY)],
               "range": [utc(start + DAY), utc(start + DAY + 6 * CADENCE["1h"])]}
    write_json(path, {"schemaVersion": 1, "kind": "synthetic", "source": "Deterministic synthetic fixture",
                      "symbol": "DEMO", "provenance": {"generator": "tools.examples.snapshot.make_small"},
                      "rangeWidth": 4, "windows": windows,
                      "bars": {"1h": aggregate(minutes, 60), "1m": minutes}})


def acquire_binance(path, archives, host):
    """Acquire two fixed month archives, retaining only the original example's dates."""
    archives.mkdir()
    start = millis("2022-06-25T00:00:00Z")
    stop = millis("2022-07-11T00:00:00Z")
    root = ARCHIVE_ORIGINS[host] + "/data/futures/um/monthly/klines/BTCUSDT/1m/"
    minutes, inputs = [], []
    for month in ("2022-06", "2022-07"):
        filename = f"BTCUSDT-1m-{month}.zip"
        url = root + filename
        print(url, flush=True)
        with urlopen(url, timeout=30) as response:
            data = response.read(8_000_001)
        with urlopen(url + ".CHECKSUM", timeout=30) as response:
            checksum = response.read(1024)
        (archives / filename).write_bytes(data)
        (archives / (filename + ".CHECKSUM")).write_bytes(checksum)
        hash_value = sha256(data)
        if len(data) > 8_000_000 or hash_value != checksum.decode("ascii").split()[0]:
            raise ValueError(f"Archive size or checksum mismatch: {url}")
        inputs.append({"url": url, "sha256": hash_value, "bytes": len(data)})
        with ZipFile(io.BytesIO(data)) as archive:
            csv_file = archive.getinfo(filename.removesuffix(".zip") + ".csv")
            if csv_file.file_size > 16_000_000:
                raise ValueError(f"Unbounded CSV member: {url}")
            with archive.open(csv_file) as stream:
                for row in csv.reader(io.TextIOWrapper(stream, encoding="utf-8")):
                    if row[0] == "open_time":
                        continue
                    time = int(row[0])
                    if start <= time < stop:
                        minutes.append([time, *map(float, row[1:6])])

    windows = {"display": ["2022-07-01T00:00:00Z", "2022-07-06T00:00:00Z"],
               "clusters": ["2022-07-02T00:00:00Z", "2022-07-03T00:00:00Z"],
               "range": ["2022-07-04T00:00:00Z", "2022-07-05T00:00:00Z"]}
    write_json(path, {"schemaVersion": 1, "kind": "market", "source": "Binance USD-M Futures (public archive)",
                      "symbol": "BTCUSDT", "provenance": {"archives": inputs, "market": "um/btcusdt",
                                                           "retained": [utc(start), utc(stop)],
                                                           "hourly": "Aggregate consecutive archived 1m klines"},
                      "rangeWidth": 140, "windows": windows,
                      "bars": {"1h": aggregate(minutes, 60), "1m": minutes}})
    load_snapshot(Path(path))
