"""Verify a separately acquired full market run without launching or acquiring data.

Pass the SHA-256 from the acquisition receipt and the paths to its persisted
snapshot, full launcher output, replay instructions, and final notebook.
A passing report covers machine-readable evidence. Origin and visual findings
still require independent verification against the acquisition and each PNG.
"""
import argparse
from datetime import datetime, timezone
import math
from pathlib import Path

import live_trading_indicators as lti

from artifacts import assert_index, assert_outputs, charts, image_outputs, read_json, utc_window
from tape import DAY, DURATIONS, digest, epoch_ms


def check_market(snapshot, acquisition_sha):
    assert digest(snapshot.read_bytes()) == acquisition_sha, "acquisition digest differs"
    data = read_json(snapshot)
    assert data["kind"] == "market", "full requires real market provenance"
    assert data["source"].strip() and data["symbol"].strip()
    assert isinstance(data["provenance"], dict) and data["provenance"], "missing source provenance"
    assert math.isfinite(data["rangeWidth"]) and data["rangeWidth"] > 0
    bounds = {}
    for timeframe, step in DURATIONS.items():
        rows = data["bars"][timeframe]
        assert rows, timeframe
        start = rows[0][0]
        assert type(start) is int and start % DAY == 0
        for i, row in enumerate(rows):
            stamp, opening, high, low, close, volume = row
            assert type(stamp) is int and stamp == start + i * step, (timeframe, i, stamp)
            assert all(type(v) in {int, float} and math.isfinite(v) for v in row[1:])
            assert 0 < low <= min(opening, close) <= max(opening, close) <= high
            assert volume >= 0
        end = rows[-1][0] + step
        assert end % DAY == 0 and end <= int(datetime.now(timezone.utc).timestamp() * 1000)
        bounds[timeframe] = (start, end)
    for name, timeframe in [("display", "1h"), ("clusters", "1m"), ("range", "1m")]:
        window = data["windows"][name]
        utc_window(window)
        a, b = map(epoch_ms, window)
        start, end = bounds[timeframe]
        assert start <= a < b <= end, name
    return data


def verify_full(run, snapshot, acquisition_sha, final_notebook, replay):
    source = check_market(snapshot, acquisition_sha)
    expected = {*lti.indicators_list(), "RangeBars"}
    execution = run / "executed.ipynb"
    index = assert_index(run, execution, snapshot, expected, "full", lti.__version__)
    final = read_json(final_notebook)
    assert_outputs(final)
    assert len(charts(final)) == len(index)
    for i, cell, name in charts(final):
        row = index[name]
        assert i == row["cellIndex"] and cell["id"] == row["cellId"], name
        assert digest(image_outputs(cell)[0]) == row["sha256"], name
    executed = read_json(execution)
    assert final["metadata"]["showcase"] == executed["metadata"]["showcase"]
    instructions = replay.read_text()
    assert source["source"].lower() in instructions.lower() or source["symbol"].lower() in instructions.lower()
    assert "full" in instructions and "snapshot" in instructions.lower()
    return len(index)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for option in ("run", "snapshot", "final-notebook", "replay"):
        cli.add_argument(f"--{option}", required=True, type=Path)
    cli.add_argument("--snapshot-sha256", required=True)
    args = cli.parse_args()
    total = verify_full(args.run, args.snapshot, args.snapshot_sha256, args.final_notebook, args.replay)
    print(f"Verified {total} full-market chart bindings and final notebook PNG digests.")
