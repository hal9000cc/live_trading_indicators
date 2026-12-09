#!/usr/bin/env python3
"""Read-only smoke check of saved wheel/editable demo benchmark SMALL runs.

Uses only stdlib; does not execute notebooks, import LTI, or open their databases.
"""

import argparse
import datetime as dt
import json
import math
from pathlib import Path
import re
import sys

REPO = Path(__file__).resolve().parents[2]
HOURLY = {"OHLCVM", "VolumeClusters"}
SECONDS = {"1s": 1, "1m": 60, "1h": 3600}
SELECTOR = re.compile(r'^profile = "(annual|small)"$', re.MULTILINE)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def text(value):
    return "".join(value) if isinstance(value, list) else value


def code_cells(notebook):
    return [text(cell["source"]) for cell in notebook["cells"]
            if cell["cell_type"] == "code"]


def normalized_code(notebook, profile):
    cells = code_cells(notebook)
    matches = [match.group(1) for cell in cells for match in SELECTOR.finditer(cell)]
    require(matches == [profile], f"notebook must select profile {profile!r}")
    return [SELECTOR.sub('profile = "annual"', cell) for cell in cells]


def events(notebook):
    result = {tag: [] for tag in ("LTI_BENCH", "LTI_INPUT", "LTI_ROW", "LTI_SUMMARY")}
    for cell in notebook["cells"]:
        if cell["cell_type"] != "code":
            continue
        require(type(cell.get("execution_count")) is int, "unexecuted code cell")
        for output in cell.get("outputs", []):
            require(output.get("output_type") != "error", "notebook contains an execution error")
            if output.get("output_type") == "stream":
                for line in text(output.get("text", "")).splitlines():
                    tag, _, body = line.partition(" ")
                    if tag in result:
                        result[tag].append(json.loads(body))
    return result


def one(records, label):
    require(len(records) == 1, f"expected one {label}")
    return records[0]


def count(value, label, positive=False):
    require(type(value) is int and value >= (1 if positive else 0), f"invalid count: {label}")
    return value


def timing(value, label):
    require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
            f"invalid finite nonnegative timing: {label}")


def slots(start, end, timeframe):
    days = (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days + 1
    require(0 < days <= 7, "small window must contain 1..7 UTC days")
    return days * 86400 // SECONDS[timeframe]


def verify_run(root, run, catalogue, current_source):
    require(run["profile"] == "small", "only profile small is accepted")
    notebook = read_json(root / run["case"] / run["output"]["path"])
    executed_code = normalized_code(notebook, "small")
    if current_source is not None:
        require(executed_code == current_source,
                "executed code differs from current notebook beyond the small profile selector")
    records = events(notebook)
    bench = one(records["LTI_BENCH"], "LTI_BENCH")
    summary = one(records["LTI_SUMMARY"], "LTI_SUMMARY")
    require(bench["profile"] == summary["profile"] == "small", "wrong benchmark profile")
    require(bench["timeframe"] == "1s", "base timeframe must be 1s")
    require(bench["annualExecutedHere"] is False and summary["annualExecutedHere"] is False,
            "small cannot claim an annual execution")
    require(summary["status"] == "COMPLETE" and summary["failedRows"] == [],
            "benchmark is not COMPLETE or contains failed rows")
    start, measured, end = bench["warmupStart"], bench["measureStart"], bench["end"]
    require(start <= measured <= end, "invalid warmup/measurement window")
    pool_counts = {tf: slots(start, end, tf) for tf in SECONDS}
    measured_counts = {tf: slots(measured, end, tf) for tf in SECONDS}
    inputs = records["LTI_INPUT"]
    require(len(inputs) == 3 and {item["timeframe"] for item in inputs} == set(SECONDS),
            "expected 1s, 1m and 1h inputs")
    for item in inputs:
        tf = item["timeframe"]
        require(count(item["bars"], f"{tf} input", True) == pool_counts[tf],
                f"{tf} input count differs from the warmup-inclusive window")
        require(count(item["measuredWindowBars"], f"{tf} measured", True) == measured_counts[tf],
                f"{tf} measured count differs from the measurement window")
        for key in ("realPublished", "restoredBars", "emptyAfterRestore"):
            require(count(item[key], f"{tf} {key}") <= item["bars"], f"invalid {tf} {key}")
        timing(item["loadSeconds"], f"{tf} loadSeconds")
    rows = records["LTI_ROW"]
    names = [row["name"] for row in rows]
    require(len(names) == len(set(names)) and set(names) == catalogue,
            f"incomplete catalogue: missing={sorted(catalogue - set(names))}, "
            f"unexpected={sorted(set(names) - catalogue)}")
    for row in rows:
        name = row["name"]
        tf = "1h" if name in HOURLY else "1s"
        require(row["status"] == "ok" and row.get("error") is None, f"{name} contains an error")
        require(row["timeframe"] == row["group"] == tf, f"{name} has wrong timeframe/group")
        require(count(row["rows"], name, True) == measured_counts[tf], f"{name} has wrong output count")
        timing(row["firstSeconds"], f"{name} firstSeconds")
        timing(row["cachedSeconds"], f"{name} cachedSeconds")
        if name == "OHLCV":
            require(row["preloadSeconds"] is None, "OHLCV cold load must not claim a preload time")
        else:
            timing(row["preloadSeconds"], f"{name} preloadSeconds")
        if tf == "1h":
            require(count(row["minuteInputs"], name, True) == pool_counts["1m"]
                    and count(row["hourOutputs"], name, True) == measured_counts["1h"],
                    f"{name} has wrong minute/hour counts")
    require(summary["rowsTotal"] == summary["rowsOk"] == len(catalogue), "wrong summary row counts")
    counts = summary["counts"]
    require(counts["grid"] == pool_counts["1s"]
            and counts["measured"] == counts["expectedGrid"] == measured_counts["1s"],
            "wrong summary input/measured counts")
    return {"mode": run["mode"], "profile": "small", "rowsOk": len(rows),
            "inputSeconds": pool_counts["1s"], "measuredSeconds": measured_counts["1s"],
            "minuteInputs": pool_counts["1m"], "hourOutputs": measured_counts["1h"]}


def verify(root, require_current_source=False):
    manifest = read_json(root / "manifest.json")
    runs = manifest["runs"]
    require(len(runs) == 2 and {run["mode"] for run in runs} == {"wheel", "editable"},
            "expected both wheel and editable small runs")
    # This is the same built-in module discovery used by indicators_list(), without importing LTI.
    catalogue = {path.stem for path in (REPO / "src/live_trading_indicators/indicators_set").glob("*.py")
                 if not path.stem.startswith("_")}
    require(bool(catalogue), "indicator catalogue is empty")
    current_source = normalized_code(read_json(REPO / "benchmarks.ipynb"), "annual") if require_current_source else None
    return {"status": "PASS", "scope": "small smoke check; no annual performance claim",
            "runs": [verify_run(root, run, catalogue, current_source) for run in runs]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("verify")
    check.add_argument("--evidence", required=True, type=Path)
    check.add_argument("--require-current-source", action="store_true")
    args = parser.parse_args()
    try:
        result = verify(args.evidence, args.require_current_source)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
