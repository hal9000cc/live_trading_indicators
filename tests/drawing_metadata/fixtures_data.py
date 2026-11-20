"""Small offline inputs and independent arithmetic for the public API matrix.

The approved JSON is verbatim from interface revision 7e46ac18 (approval
8afc582). The structured styling examples were published before implementation
as TASK-026-implementation-20261120/STRUCTURED-STYLES.json. Legacy snapshots
come from public calls on b4d1b38 and the Agg backend. The capture script and raw
run are in TASK-026-independent-tests-20261120.
"""
import csv
import math
from pathlib import Path

import numpy as np
import pandas as pd

FIXTURES = Path(__file__).with_name("fixtures")
SYMBOL = "FIX/USDT"
FIELDS = ("time", "open", "high", "low", "close", "volume")
HOUR = np.timedelta64(1, "h")
MINUTE = np.timedelta64(1, "m")


def utc(value):
    return np.datetime64(value, "ms")


def hour_frame(*, gap=False):
    hours = np.arange(240)
    base = 100 + 12 * np.sin(hours / 9) + 7 * np.cos(hours / 23)
    close = base + np.sin(hours / 3)
    frame = pd.DataFrame({
        "time": utc("2024-01-01") + hours * HOUR,
        "open": base, "high": np.maximum(base, close) + 2,
        "low": np.minimum(base, close) - 2, "close": close,
        "volume": (hours % 17 + 1).astype(float),
    })
    if gap:
        frame.loc[108, ["open", "high", "low", "close"]] = np.nan
        frame.loc[108, "volume"] = 0
    return frame


def minute_rows(start="2024-01-01", hours=240):
    # The upper endpoint belongs to the final bin, while the low points win.
    result = []
    for i in range(hours * 60):
        base = 100. + (i // 60) % 7
        price, volume = (base + 12., 6.) if i % 60 == 59 else (base, 3.)
        result.append((utc(start) + i * MINUTE, price, price, price, price, volume))
    return result


def rollup(rows):
    return (rows[0][0].astype("datetime64[h]").astype("datetime64[ms]"),
            rows[0][1], max(row[2] for row in rows), min(row[3] for row in rows),
            rows[-1][4], math.fsum(row[5] for row in rows))


def hourly_rows(rows):
    return [rollup(rows[i:i + 60]) for i in range(0, len(rows), 60)]


def task025_minutes(*, flat):
    # The final sixty inputs are the verbatim TASK-025 BarView tape rows for
    # 2024-01-11 12:00–12:59 UTC, from archive b53e435, data/125959-1m.csv.
    # The earlier hours are synthetic. They establish the 29-row public window.
    earlier = minute_rows("2024-01-09", 60)
    with (FIXTURES / "task025-last-hour.csv").open(newline="") as file:
        final = [(np.datetime64(int(row[0]), "ms"), *map(float, row[1:]))
                 for row in list(csv.reader(file))[1:]]
    rows = earlier + final
    if flat:
        return [(time, 17.5, 17.5, 17.5, 17.5, volume) for time, _, _, _, _, volume in rows]
    return rows


def histogram_oracle(rows, bins):
    # Independent bin assignment using searchsorted on interior edges. For
    # zero-width bins this deliberately assigns every sample to the last bin.
    _, high, low, close, volume = np.array([row[1:] for row in rows]).T
    edges = np.linspace(min(low), max(high), bins + 1)
    interior = edges[1:-1]
    indices = np.searchsorted(interior, np.r_[high, low, close], side="right")
    weights = np.bincount(indices, np.tile(volume / 3, 3), minlength=bins)
    winner = weights.argmax()
    return edges, weights, (edges[winner] + edges[winner + 1]) / 2


CALLS = {
    "ADL": {"ma_period": None},
    "ADL14": {"ma_period": 14},
    "CCI": {"period": 14},
    "EMA": {"period": 14, "value": "volume"},
    "MA": {"period": 14, "value": "volume"},
    "MACD": {"period_short": 12, "period_long": 26, "period_signal": 9},
    "RSI": {"period": 14},
    "SMA": {"period": 14, "value": "volume"},
    "Stochastic": {"period": 14, "period_d": 3},
    "TEMA": {"period": 14},
    "TRIX": {"period": 14},
    "VWMA": {"period": 14},
}


def indicator_name(case):
    return "ADL" if case == "ADL14" else case


def result_for(case, regular_pool, minute_pool=None):
    params = CALLS.get(case, {})
    if case in ("OHLCVM", "VolumeClusters"):
        return getattr(minute_pool, case)(SYMBOL, "1h", timeframe_low="1m", bars_on_bins=5)
    return getattr(regular_pool, indicator_name(case))(**params)
