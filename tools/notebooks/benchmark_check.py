"""Read-only verifier for TASK-061 demo benchmark evidence (schema v1).

Validates the evidence bundle described in
``docs/testing/demo-benchmark.md``: small portability runs (wheel + editable)
and one annual main run of ``benchmarks.ipynb``, bound to a concrete execution
commit.  The verifier never launches kernels, never downloads, never installs
and never deletes; it reads local files, Git objects and retained SQLite
databases strictly read-only.

Exit 0 requires the complete small+annual matrix with all checks passing; a
missing or failed annual main is always an honest FAIL.  ``--require-current-source``
additionally binds every run to the current HEAD (published notebook bytes and
working-tree package sources).
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tomllib
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
BASE = "f8dff31aa675384888fd260bbf4df9f33f8f39f0"
CONTRACT = "2ab0299e12fd0894bfa672713af2c514eb44957c06f63f6f34ef6b361f4510a3"
NOTEBOOK = "benchmarks.ipynb"
PACKAGE = "live_trading_indicators"
PACKAGE_PATH = f"src/{PACKAGE}"
GRID_BARS = 31_536_000
ANNUAL_START = dt.datetime(2021, 1, 1, tzinfo=dt.timezone.utc)
ANNUAL_END = dt.datetime(2021, 12, 31, tzinfo=dt.timezone.utc)
ANNUAL_MINUTES = 525_600
ANNUAL_HOURS = 8_760
SMALL_MAX_DAYS = 7
FIELDS = ("time", "open", "high", "low", "close", "volume")
MODES = {"small": {"wheel", "editable"}, "annual": {"wheel", "editable", "installed"}}
REQUIRED_ARGS = {
    "CCI": {"period": 14}, "EMA": {"period": 14}, "RSI": {"period": 14},
    "SMA": {"period": 14}, "VWMA": {"period": 14},
    "MA": {"period": 21}, "TEMA": {"period": 21}, "TRIX": {"period": 13},
    "MACD": {"period_short": 12, "period_long": 26, "period_signal": 9},
}
LOW_TIMEFRAME = {"OHLCVM", "VolumeClusters"}
CPU_SOURCES = {"proc-cpuinfo", "platform.processor", "sysfs", "declared", "none"}
STORAGE_SOURCES = {"sysfs-rotational", "lsblk", "declared", "none"}
STORAGE_TYPES = {"SSD", "HDD", "virtual", "unknown"}
RAM_SOURCES = {"smbios", "edac", "sysfs", "declared", "none"}
CPU_STATUSES = {"detected", "unknown", "declared"}
STORAGE_STATUSES = {"detected", "virtual", "unknown", "permission-denied", "missing", "declared"}
RAM_STATUSES = {"detected", "not-reported", "unknown", "permission-denied", "missing", "declared"}
FORBIDDEN_HARDWARE_KEYS = re.compile(
    r"^(capacity|size|total.*|.*capacity.*|.*memory.*|gb|gib|mib|tb|speed|frequency|dimm.*|modules?)$",
    re.I,
)
RAM_SIZE_VALUE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:GB|GiB|MiB|TB|MT/s)\b", re.I)
BOOT_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
SHA = re.compile(r"[0-9a-f]{64}")
GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
GIT_ENV.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")


class InvalidEvidence(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise InvalidEvidence(reason)


def git(*args, check=True):
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(ROOT), *args],
        env=GIT_ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if check:
        require(result.returncode == 0, f"git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def git_ok(*args):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(ROOT), *args],
        env=GIT_ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_digest(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unique_object(items):
    result = dict(items)
    require(len(result) == len(items), "duplicate JSON key")
    return result


def read_json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_object)


def inside(root, name):
    relative = Path(name)
    require(not relative.is_absolute() and ".." not in relative.parts and relative.parts,
            f"invalid evidence path {name!r}")
    path = root / relative
    require(path.resolve().is_relative_to(root), f"evidence path escapes bundle: {name}")
    return path


def artifact(root, record, label):
    path = inside(root, record["path"])
    require(path.is_file() and file_digest(path) == record["sha256"],
            f"{label}: missing artifact or SHA-256 mismatch: {path}")
    return path


def source(cell):
    value = cell["source"]
    return value if isinstance(value, str) else "".join(value)


def text_field(value):
    return value if isinstance(value, str) else "".join(value)


def code_cells(notebook):
    return [cell for cell in notebook["cells"] if cell["cell_type"] == "code"]


def notebook_source(notebook):
    require(notebook["nbformat"] == 4, "expected nbformat 4")
    metadata = dict(notebook["metadata"])
    require(metadata.get("kernelspec", {}).get("name") == "python3"
            and metadata["kernelspec"]["language"] == "python", "expected standard python3 kernel")
    metadata.pop("language_info", None)
    cells = []
    for cell in notebook["cells"]:
        stable = {k: v for k, v in cell.items() if k not in {"execution_count", "outputs"}}
        stable["source"] = source(cell)
        stable["metadata"] = {k: v for k, v in cell["metadata"].items() if k != "execution"}
        cells.append(stable)
    return metadata, cells


def check_executed(notebook):
    code = code_cells(notebook)
    require(bool(code), "no code cells")
    for count, cell in enumerate(code, 1):
        require(bool(source(cell).strip()) and type(cell["execution_count"]) is int
                and cell["execution_count"] == count, f"unexecuted/out-of-order code cell {count}")
        require(not {"skip-execution", "raises-exception", "skip"} & set(cell["metadata"].get("tags", [])),
                f"skip or error allowance in code cell {count}")
        for output in cell["outputs"]:
            require(output["output_type"] in {"stream", "display_data", "execute_result"},
                    f"error or unknown output in code cell {count}")
            if output["output_type"] == "execute_result":
                require(output["execution_count"] == count, f"stale execute_result in code cell {count}")


def events(notebook, prefix):
    return [json.loads(line.removeprefix(prefix), object_pairs_hook=unique_object)
            for cell in code_cells(notebook) for out in cell["outputs"] if out["output_type"] == "stream"
            for line in text_field(out["text"]).splitlines() if line.startswith(prefix)]


def utc(value):
    instant = dt.datetime.fromisoformat(value)
    require(instant.utcoffset() == dt.timedelta(0), "timestamp must have UTC timezone")
    return instant


def package_files(commit):
    names = git("ls-tree", "-r", "--name-only", "-z", commit, "--", PACKAGE_PATH).decode().split("\0")
    return {path.removeprefix(PACKAGE_PATH + "/"): digest(git("show", f"{commit}:{path}"))
            for path in names if path}


def catalogue(commit):
    names = git("ls-tree", "-r", "--name-only", "-z", commit, "--", f"{PACKAGE_PATH}/indicators_set")
    result = set()
    for path in names.decode().split("\0"):
        name = Path(path).stem
        if path.endswith(".py") and name not in {"__init__"} and re.fullmatch(r"[^_][^/]*", name):
            result.add(name)
    return result


def disk_package(directory):
    return {str(path.relative_to(directory)): file_digest(path) for path in directory.rglob("*")
            if path.is_file() and "__pycache__" not in path.relative_to(directory).parts}


def source_identity(run, head, require_current):
    commit = run["sourceCommit"]
    require(re.fullmatch(r"[a-f0-9]{40}", commit) and git("cat-file", "-t", commit) == b"commit\n"
            and git("rev-parse", f"{commit}^{{tree}}").decode().strip() == run["sourceTree"],
            "invalid execution commit/tree")
    require(git_ok("merge-base", "--is-ancestor", BASE, commit),
            "execution commit is not a descendant of the accepted base")
    require(git_ok("merge-base", "--is-ancestor", commit, head),
            "execution commit is not an ancestor of HEAD")
    blob = git("show", f"{commit}:{NOTEBOOK}")
    head_notebook = json.loads(git("show", f"{head}:{NOTEBOOK}"), object_pairs_hook=unique_object)
    if require_current:
        require(blob == git("show", f"{head}:{NOTEBOOK}"),
                "notebook blob changed between execution commit and HEAD")
        require((ROOT / NOTEBOOK).read_bytes() == git("show", f"{head}:{NOTEBOOK}"),
                "working notebook differs from HEAD")
        config_bytes = git("show", f"{commit}:pyproject.toml")
        require(config_bytes == git("show", f"{head}:pyproject.toml")
                and config_bytes == (ROOT / "pyproject.toml").read_bytes(),
                "build configuration changed")
        files = package_files(commit)
        require(bool(files) and package_files(head) == files and disk_package(ROOT / PACKAGE_PATH) == files,
                "package source changed between execution commit, HEAD and working tree")
        require(catalogue(commit) == catalogue(head), "catalogue differs between execution commit and HEAD")
        return blob, head_notebook, files
    files = package_files(commit)
    require(bool(files), "empty package")
    return blob, head_notebook, files


def inspect_notebook_code(notebook):
    code = "\n\n".join(map(source, code_cells(notebook)))
    require(not re.search(
        r"(?m)^\s*[!%]|sys\s*\.\s*path|os\s*\.\s*chdir|\bget_ipython\s*\(|PYTHONPATH|LTI_[A-Z_]+_(ROOT|STAND)"
        r"|/proc/|/home/t3agent|\ballow_errors\b|tools\.|tests\.",
        code), "notebook contains a forbidden launcher, stand path or repository import")
    modules = set()
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            modules.add((node.module or "").split(".")[0])
    require(PACKAGE in modules and not {"tools", "tests"} & modules,
            "expected LTI import and no repository service imports")


def check_process(root, record, label):
    require(type(record["pid"]) is int and record["pid"] > 1
            and type(record["exitCode"]) is int and record["exitCode"] == 0 and record["waited"] is True
            and utc(record["startedUtc"]) <= utc(record["endedUtc"])
            and Path(record["cwd"]).is_absolute() and bool(record["argv"])
            and BOOT_ID.fullmatch(record["bootId"])
            and type(record["startTicks"]) is int and record["startTicks"] > 0
            and record["session"] == record["pgid"] == record["pid"],
            f"{label}: invalid process lifecycle record")
    if "log" in record:
        artifact(root, record["log"], label)


def check_kernel(root, kernel, parent):
    check_process(root, kernel, "kernel")
    require(kernel["parentPid"] == parent["pid"] and kernel["pid"] != parent["pid"]
            and kernel["exited"] is True and kernel.get("kernelspec", {}).get("name") == "python3",
            "kernel is not an exited standard python3 child of the recorded parent")
    launch = read_json(artifact(root, kernel["launch"], "kernel"))
    require(utc(parent["startedUtc"]) <= utc(launch["capturedUtc"]) <= utc(kernel["startedUtc"]),
            "kernel launch snapshot is outside the parent lifetime")


def check_hardware(hardware, capture):
    require(set(hardware) >= {"cpu", "storage", "ram"}, "hardware block must contain cpu, storage and ram")

    def scan(value, trail):
        if isinstance(value, dict):
            for key, child in value.items():
                require(not FORBIDDEN_HARDWARE_KEYS.match(str(key)),
                        f"forbidden Hardware key {key!r} at {trail} (no RAM capacity or module details)")
                scan(child, f"{trail}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                scan(child, f"{trail}[{index}]")
        elif isinstance(value, str):
            require(not RAM_SIZE_VALUE.search(value),
                    f"forbidden capacity-like value in Hardware at {trail}: {value[:60]!r}")
    scan(hardware, "hardware")

    cpu, storage, ram = hardware["cpu"], hardware["storage"], hardware["ram"]
    require(cpu.get("status") in CPU_STATUSES and cpu.get("source") in CPU_SOURCES, "invalid CPU hardware source/status")
    require(storage.get("status") in STORAGE_STATUSES and storage.get("source") in STORAGE_SOURCES
            and storage.get("type") in STORAGE_TYPES, "invalid Storage type/source/status")
    require(ram.get("status") in RAM_STATUSES and ram.get("source") in RAM_SOURCES, "invalid RAM source/status")
    require(cpu.get("status") != "detected" or (isinstance(cpu.get("model"), str) and cpu["model"].strip()),
            "detected CPU must carry a non-empty model")
    if cpu.get("status") == "unknown":
        require(cpu.get("model") in {None, ""}, "unknown CPU must not carry a fabricated model")
    fields = capture.get("fields", {})
    require(set(fields) >= {"cpu", "storage", "ram"}, "hardware capture must cover cpu, storage and ram")
    captured_cpu, captured_storage, captured_ram = fields["cpu"], fields["storage"], fields["ram"]
    require(all({"status", "sources"} <= set(entry) for entry in (captured_cpu, captured_storage, captured_ram)),
            "hardware capture entries require status and tried sources")
    require(cpu.get("model") == captured_cpu.get("value") or cpu.get("status") == "declared",
            "CPU model differs from the raw capture")
    require(storage.get("type") == captured_storage.get("value") or storage.get("status") == "declared",
            "Storage type differs from the raw capture")
    require(ram.get("type") == captured_ram.get("value") or ram.get("status") == "declared",
            "RAM type differs from the raw capture")
    for name, entry, declared_source in (("cpu", captured_cpu, "declared"),
                                         ("storage", captured_storage, "declared"),
                                         ("ram", captured_ram, "declared")):
        statuses = [item.get("status") for item in entry["sources"]]
        require(statuses, f"{name}: capture lists no sources")
        if entry["status"] in {"permission-denied", "missing", "not-reported", "unknown"}:
            require(name != "cpu", "CPU capture must still resolve a model or explicit unknown, not a failed source")
        if hardware[name].get("status") == "declared":
            require(hardware[name].get("source") == declared_source
                    and any(item.get("status") == "declared" for item in entry["sources"]),
                    f"{name}: declared without a declared source in the capture")
        else:
            require(hardware[name].get("source") != "declared",
                    f"{name}: autodetected field must not claim a declared source")


def check_summary(summary, bench, run):
    require(summary["runId"] == bench["runId"] == run["runId"], "summary runId mismatch")
    require(summary["profile"] == bench["profile"] == run["profile"], "profile mismatch between summary/bench/run")
    policy = summary["policy"]
    require(policy["maxEmptyBarsConsecutive"] == -1 and summary["symbol"] == bench["symbol"],
            "annual seconds policy must keep the source policy max_empty_bars_consecutive=-1")
    if summary["profile"] == "annual":
        require(summary["timeframe"] == "1s" and bench["timeframe"] == "1s", "annual main must measure the 1s grid")
        require(summary["expectedGridBars"] == GRID_BARS, "annual expected grid must be 31,536,000 bars")
        require(utc(bench["windows"]["measureStart"]) == ANNUAL_START, "annual measure window must start 2021-01-01")
        require(utc(bench["windows"]["end"]).date() == ANNUAL_END.date(), "annual measure window must end 2021-12-31")
        actual, published = summary["actualBars"], summary["publishedBars"]
        require(type(actual) is int and 0 < actual <= GRID_BARS, "annual actual bars must fit the 2021 grid")
        require(0 < published <= actual, "published (real) candles cannot exceed actual grid bars")
        require(summary["missingBars"] == GRID_BARS - actual, "missing bars must equal grid minus actual bars")
        if policy["restoreEmptyBars"]:
            require(summary["restoredBars"] == GRID_BARS - actual,
                    "restored bars must equal the missing grid bars; a filled grid is not real data")
        require(float(policy["maxEmptyBarsFraction"]) <= 0.02, "annual source policy allows sparse <= 2% only")
    else:
        window = (utc(bench["windows"]["end"]) - utc(bench["windows"]["warmupStart"])).days + 1
        require(window <= SMALL_MAX_DAYS, f"small profile window must stay <= {SMALL_MAX_DAYS} days")
        require(summary["actualBars"] < GRID_BARS, "small bars cannot claim the annual grid")
        require(summary["expectedGridBars"] < GRID_BARS, "small must not report the annual expected grid")


def sqlite_check(root, record, label):
    path = inside(root, record["path"])
    require(path.is_file() and path.suffix in {".db", ".sqlite3"}, f"{label}: SQLite path invalid: {path}")
    require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", record["table"]), f"{label}: unsafe table name")
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        require(record["table"] in tables, f"{label}: retained SQLite lacks table {record['table']}")
        columns = [row[1] for row in connection.execute(f'PRAGMA table_info("{record["table"]}")')]
        require(columns == list(FIELDS),
                f"{label}: OHLCV table must store exactly the six fields {FIELDS}, got {columns}")
        rows, = connection.execute(f'SELECT COUNT(*) FROM "{record["table"]}"').fetchone()
        require(rows == record["rows"], f"{label}: SQLite rows {rows} differ from provenance {record['rows']}")
    finally:
        connection.close()


def check_inputs(root, provenance, data_digests):
    require(bool(provenance), "no LTI_INPUT provenance events")
    for event in provenance:
        address = urlsplit(event["source"])
        first, last = utc(event["firstUtc"]), utc(event["lastUtc"])
        require(address.scheme == "https" and address.hostname and event["symbol"] and event["timeframe"]
                and type(event["rows"]) is int and event["rows"] > 0 and first <= last
                and re.fullmatch(SHA.pattern, event["sha256"]), "invalid input provenance event")
        file_path = inside(root, event["file"])
        require(data_digests.get(event["file"]) == event["sha256"] and file_digest(file_path) == event["sha256"],
                "input event digest does not identify retained bytes")
        sqlite_check(root, event["sqlite"], "input provenance")


def check_rows(rows, expected_catalogue, summary, bench):
    require(bool(rows), "no LTI_ROW catalogue rows")
    for row in rows:
        require(row["runId"] == summary["runId"], "row belongs to another run")
        require(row["status"] == "ok", f"row {row['name']} is not ok")
        require(row["group"] in {"1s", "1h"}, f"row {row['name']} has an unknown group")
        require(utc(row["utcStart"]) < utc(row["utcEnd"]), f"row {row['name']} has inverted timing")
        timings = row["timings"]
        require(all(isinstance(timings[key], (int, float)) and timings[key] >= 0
                    for key in ("preloadSeconds", "firstSeconds", "repeatSeconds", "cachedSeconds"))
                and timings["firstSeconds"] > 0 and timings["repeatSeconds"] > 0,
                f"row {row['name']} misses separated preload/first/repeat timings")
        require(row["reset"]["ok"] is True
                and (row["reset"]["gcCollected"] is True or type(row["reset"]["gcCollected"]) is int),
                f"row {row['name']} lacks reset/gc evidence")
    annual = summary["profile"] == "annual"
    one_second = [row for row in rows if row["group"] == "1s"]
    hourly = [row for row in rows if row["group"] == "1h"]
    require({row["name"] for row in rows} == expected_catalogue and len(rows) == len(expected_catalogue),
            "catalogue rows must cover indicators_list exactly once, with no hidden exclusions")
    require({row["name"] for row in hourly} == LOW_TIMEFRAME,
            "the 1h group contains exactly OHLCVM and VolumeClusters")
    require({row["name"] for row in one_second} == expected_catalogue - LOW_TIMEFRAME,
            "every remaining catalogue indicator belongs to the base timeframe group")
    require("RangeBars" not in expected_catalogue and "OHLCV" in expected_catalogue,
            "catalogue basis changed")
    for row in hourly:
        require(row["timeframe"] == "1h" and row["inputTimeframe"] == "1m" and row["args"] == {}
                and row["argsSource"] == "defaults",
                f"1h row {row['name']} must use real defaults on minute input and hour output")
        require(row["inputRows"] > row["outputRows"] > 0, f"1h row {row['name']} counts are not minute to hour")
        if annual:
            require(abs(row["inputRows"] - ANNUAL_MINUTES) <= ANNUAL_MINUTES * 0.02
                    and abs(row["outputRows"] - ANNUAL_HOURS) <= ANNUAL_HOURS * 0.02,
                    f"1h row {row['name']} does not match the annual 2021 minute/hour volumes")
            require(row["outputRows"] < 100_000, f"1h row {row['name']} claims annual-size output")
    for row in one_second:
        require(row["timeframe"] == bench["timeframe"], f"row {row['name']} timeframe differs from the run")
        name, args = row["name"], row["args"]
        if name in REQUIRED_ARGS:
            require(row["argsSource"] == "benchmark-required" and args == REQUIRED_ARGS[name],
                    f"row {name} must pass exactly the required benchmark arguments {REQUIRED_ARGS[name]}")
        else:
            require(row["argsSource"] == "defaults" and args == {},
                    f"row {name} must rely on API defaults without overrides")
        require(all(count <= row["outputRows"] and count > 0 for count in row["outputFields"].values())
                and row["outputFields"], f"row {name} lacks plausible finite output field counts")
        if row["group"] == bench["timeframe"] and row["name"] != "OHLCV":
            require(row["outputRows"] == summary["actualBars"],
                    f"row {name} must return exactly the measured bars of the run")
    ordered = sorted(rows, key=lambda row: utc(row["utcStart"]))
    for before, after in zip(ordered, ordered[1:]):
        require(utc(before["utcEnd"]) <= utc(after["utcStart"]),
                f"row {before['name']} overlaps {after['name']}: the lifecycle must stay sequential")


def check_memory(receipt, kernel, rows):
    identity = receipt["kernel"]
    require(identity == {"pid": kernel["pid"], "startTicks": kernel["startTicks"], "bootId": kernel["bootId"]},
            "memory receipts belong to a different kernel process (foreign receipt)")
    samples = receipt["samples"]
    require(bool(samples) and receipt["peakRssBytes"] == max(sample["vmhwmBytes"] for sample in samples) >= 0,
            "peak RSS must equal the maximum observed VmHWM")
    require(all(utc(kernel["startedUtc"]) <= utc(sample["utc"]) <= utc(kernel["endedUtc"])
                and sample["vmrssBytes"] <= sample["vmhwmBytes"]
                and sample["source"] == f"/proc/{kernel['pid']}/status"
                and sample["phase"] in {"preload", "compute", "cleanup", "between"} for sample in samples),
            "memory sample outside the kernel lifetime or with a foreign source")
    observed = {(sample.get("name"), sample.get("group")) for sample in samples if sample["phase"] == "between"}
    required = {(row["name"], row["group"]) for row in rows}
    require(required <= observed, "every indicator row needs its own between-row memory sample")
    require({"cgroupMemoryMax", "cgroupMemoryCurrent", "observedUtc"} <= set(receipt["budget"]),
            "cgroup budget observation missing from memory receipts")


def check_events(root, output, run, bench, summary, provenance, rows, expected_catalogue):
    require(len(bench) == 1 and len(summary) == 1, "expected exactly one LTI_BENCH and one LTI_SUMMARY event")
    bench, summary = bench[0], summary[0]
    require(bench["runId"] == run["runId"] and bench["sourceCommit"] == run["sourceCommit"],
            "event run identity is not bound to the manifest run")
    require(bench.get("hardware") and bench.get("versions") and bench.get("ltiFile"),
            "LTI_BENCH must carry Hardware, versions and the loaded LTI file")
    capture = read_json(artifact(root, run["hardware"], "hardware"))
    check_hardware(bench["hardware"], capture)
    if "capturedUtc" in capture and "capturedUtc" in bench:
        require(utc(capture["capturedUtc"]) <= utc(bench["capturedUtc"]),
                "hardware capture happened after the notebook event")
    check_summary(summary, bench, run)
    check_inputs(root, provenance, {entry["path"]: entry["sha256"] for entry in run["data"]})
    check_rows(rows, expected_catalogue, summary, bench)


def check_data(root, run):
    entries = run["data"]
    require(bool(entries), "no retained run data")
    digests = {entry["path"]: entry["sha256"] for entry in entries}
    require(len(digests) == len(entries), "duplicate retained data paths")
    for entry in entries:
        require(entry["path"].startswith(("cwd/", "data/")) and entry["path"] != f"cwd/{NOTEBOOK}",
                f"invalid retained data path: {entry['path']}")
        artifact(root, entry, "retained data")
    on_disk = {str(path.relative_to(root)) for prefix in ("cwd", "data") if (root / prefix).is_dir()
               for path in (root / prefix).rglob("*")
               if path.is_file() and path != root / "cwd" / NOTEBOOK}
    require(set(digests) == on_disk, "retained data inventory differs from files on disk")
    return digests


def check_readback(root, run, output_path, output_bytes):
    command = read_json(artifact(root, run["readback"], "readback"))
    result = read_json(artifact(root, run["readbackResult"], "readback result"))
    check_process(root, command, "readback")
    require(result["pid"] == command["pid"] and result["outputSha256"] == run["output"]["sha256"]
            == file_digest(output_path), "readback output digest differs from the retained execution result")
    notebook = json.loads(output_bytes, object_pairs_hook=unique_object)
    require(result["codeSha256"] == run["codeSha256"] == json_digest([source(cell) for cell in code_cells(notebook)]),
            "readback code digest differs")
    outputs = [[normalized_output(out) for out in cell["outputs"]] for cell in code_cells(notebook)]
    require(result["outputsSha256"] == run["outputsSha256"] == json_digest(outputs),
            "readback outputs digest differs")
    require(result["errors"] == [] and result["executionCounts"]
            == [cell["execution_count"] for cell in code_cells(notebook)], "readback reports execution errors")
    bench = events(notebook, "LTI_BENCH ")
    require(result.get("runId", run["runId"]) == run["runId"], "readback belongs to another run")
    for key, prefix in (("benchEvents", "LTI_BENCH "), ("summaryEvents", "LTI_SUMMARY "),
                        ("inputEvents", "LTI_INPUT "), ("rowEvents", "LTI_ROW ")):
        if key in result:
            require(result[key] == events(notebook, prefix), f"readback {key} differ from retained outputs")
    return command, notebook, bench


def normalized_output(output):
    result = dict(output)
    if "text" in result:
        result["text"] = text_field(result["text"])
    return result


def check_cleanup(root, run, readback_command, digests):
    command = read_json(artifact(root, run["postCleanupCommand"], "post-cleanup command"))
    result = read_json(artifact(root, run["postCleanup"], "post-cleanup result"))
    check_process(root, command, "post-cleanup")
    require(utc(readback_command["endedUtc"]) <= utc(command["startedUtc"]),
            "post-cleanup started before the readback finished")
    require(result["liveSessionMembers"] == [] and result["dataUnchanged"] is True,
            "cleanup left live members or changed retained data")
    databases = sorted(name for name in digests if name.endswith((".sqlite3", ".db")))
    require(databases and result["sqlite"] == {name: ["ok"] for name in databases},
            "post-cleanup must report integrity ok for every retained SQLite")


def check_install(root, run, probe, files):
    mode = run["mode"]
    if mode == "installed":
        require(probe["mode"] == "installed", "probe mode differs from the installed run")
    else:
        command = read_json(artifact(root, run["install"], "install command"))
        check_process(root, command, "install")
        report = read_json(artifact(root, run["installReport"], "pip report"))
        require(mode in {"wheel", "editable"}
                and ("--editable" in command["argv"]) == (mode == "editable"),
                f"invalid install command for mode {mode}")
        packages = {re.sub(r"[-_.]+", "-", item["metadata"]["name"]).lower()
                    for item in report["install"] if item.get("requested")}
        require({"live-trading-indicators", "jupyter"} == packages, "pip report must request LTI and jupyter only")
    require(probe["packageFiles"] == files, "installed package files differ from the execution source")
    require(probe["ltiVersion"] and probe["indicatorsList"], "probe misses the installed version/catalogue")
    environment = read_json(artifact(root, run["installEnvironment"], "install environment"))
    require(environment["kernelspec"]["name"] == "python3"
            and environment["python"]["sha256"] == probe["interpreterSha256"],
            "installed kernelspec/interpreter differ from the probe")


def verify_run(root, run, head, expected_catalogue, require_current, published_digest):
    require(run["profile"] in MODES and run["mode"] in MODES[run["profile"]], "unknown profile/mode")
    require(run["notebook"] == NOTEBOOK, "only the root benchmark is verified here")
    case = inside(root, run["case"])
    require(case.is_dir(), f"missing case directory: {case}")
    input_path = artifact(case, run["input"], "input notebook")
    output_path = artifact(case, run["output"], "output notebook")
    blob, head_notebook, files = source_identity(run, head, require_current)
    blob_notebook = json.loads(blob, object_pairs_hook=unique_object)
    input_notebook = json.loads(input_path.read_bytes(), object_pairs_hook=unique_object)
    inspect_notebook_code(input_notebook)
    if run["profile"] == "annual":
        require(run["profileDelta"] is None, "annual main must execute the exact published notebook")
        require(input_path.read_bytes() == blob, "annual input is not the exact Git execution blob")
        require(notebook_source(input_notebook) == notebook_source(head_notebook),
                "annual input notebook differs from HEAD")
        if require_current:
            require(run["output"]["sha256"] == published_digest,
                    "annual main output differs from the current published notebook")
    else:
        delta = run["profileDelta"]
        require(delta and delta["kind"] == "profile", "small runs need exactly one declared profile delta")
        require(len(code_cells(head_notebook)) == len(code_cells(input_notebook)),
                "small profile changed the notebook structure")
        input_meta, input_cells = notebook_source(input_notebook)
        blob_meta, blob_cells = notebook_source(blob_notebook)
        require(input_meta == blob_meta and [c["source"] for c in input_cells if c["cell_type"] == "markdown"]
                == [c["source"] for c in blob_cells if c["cell_type"] == "markdown"],
                "small copy changed metadata or prose beyond the profile line")
        changed = []
        for index, (before, after) in enumerate(zip(code_cells(head_notebook), code_cells(input_notebook))):
            if source(before) != source(after):
                changed.append((index, source(before), source(after)))
        require(len(changed) == 1, "small profile must differ from the published notebook in exactly one code cell")
        index, before_text, after_text = changed[0]
        before_lines, after_lines = before_text.splitlines(), after_text.splitlines()
        require(len(before_lines) == len(after_lines)
                and sum(1 for a, b in zip(before_lines, after_lines) if a != b) == 1,
                "the declared profile delta must touch exactly one line")
        require(delta["cellIndex"] == index and delta["before"] == before_text
                and delta["after"] == after_text
                and digest(before_text.encode()) == delta["beforeSha256"]
                and digest(after_text.encode()) == delta["afterSha256"],
                "the declared profile delta does not describe the only real change")
    output_bytes = output_path.read_bytes()
    output = json.loads(output_bytes, object_pairs_hook=unique_object)
    require(notebook_source(output) == notebook_source(input_notebook), "executed notebook source changed")
    check_executed(output)
    execution = read_json(artifact(case, run["execution"], "execution"))
    parent = execution["parent"]
    kernel = read_json(artifact(case, run["kernel"], "kernel"))
    check_process(case, parent, "execution parent")
    check_kernel(case, kernel, parent)
    require(kernel["bootId"] == parent["bootId"] and utc(parent["startedUtc"]) <= utc(kernel["startedUtc"]),
            "kernel was observed on a different boot than the recorded parent")
    probe_record = read_json(artifact(case, run["probe"], "probe"))
    probe = probe_record["result"]
    require(probe["indicatorsList"] and set(probe["indicatorsList"]) == expected_catalogue,
            "installed catalogue differs from the current source")
    check_install(case, run, probe, files)
    check_memory(read_json(artifact(case, run["memory"], "memory")), kernel, events(output, "LTI_ROW "))
    digests = check_data(case, run)
    check_events(case, output, run, events(output, "LTI_BENCH "), events(output, "LTI_SUMMARY "),
                 events(output, "LTI_INPUT "), events(output, "LTI_ROW "), expected_catalogue)
    readback_command, _, _ = check_readback(case, run, output_path, output_bytes)
    check_cleanup(case, run, readback_command, digests)
    require(utc(parent["startedUtc"]) <= utc(kernel["startedUtc"]) <= utc(kernel["endedUtc"])
            <= utc(parent["endedUtc"]) <= utc(readback_command["startedUtc"]),
            "kernel/parent/readback chronology is impossible")
    return kernel["bootId"], utc(parent["startedUtc"])


def verify(root, require_current):
    manifest_path = root / "manifest.json"
    require(manifest_path.is_file(), "evidence bundle has no manifest.json")
    manifest = read_json(manifest_path)
    require(type(manifest["schemaVersion"]) is int and manifest["schemaVersion"] == 1
            and manifest["taskId"] == "TASK-061" and manifest["contractSha256"] == CONTRACT
            and manifest["executedModel"] is None, "foreign task, schema or unattested executedModel")
    runs = manifest["runs"]
    require(bool(runs) and len({run["runId"] for run in runs}) == len(runs), "duplicate run ids")
    require(len({inside(root, run["case"]).resolve() for run in runs}) == len(runs),
            "each run requires its own case directory")
    head = git("rev-parse", "HEAD").decode().strip()
    expected_catalogue = catalogue(head)
    require(bool(expected_catalogue), "catalogue is empty at HEAD")
    published_digest = file_digest(ROOT / NOTEBOOK)
    boot_ids, starts = set(), []
    for run in runs:
        try:
            boot, started = verify_run(root, run, head, expected_catalogue, require_current, published_digest)
            boot_ids.add(boot)
            starts.append((run["runId"], started))
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError,
                SyntaxError, IndexError, AttributeError, StopIteration) as error:
            raise InvalidEvidence(f"{run['profile']}/{run['mode']}: {error}") from error
    matrix = {(run["profile"], run["mode"]) for run in runs}
    require({("small", "wheel"), ("small", "editable")} <= matrix,
            "small portability evidence (wheel + editable) is missing")
    annual = [run for run in runs if run["profile"] == "annual"]
    require(len(annual) == 1, "exactly one annual main run is required; small never replaces it (NOTRUN means RED)")
    require(len(boot_ids) == 1, "runs were observed on different boot ids")
    annual_start = next(start for run_id, start in starts if run_id == annual[0]["runId"])
    small_start = max(start for run_id, start in starts if run_id != annual[0]["runId"])
    require(annual_start > small_start, "the annual main must have run after the small portability checks")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify")
    check.add_argument("--evidence", required=True, type=Path)
    check.add_argument("--require-current-source", action="store_true",
                       help="bind all runs to HEAD, the published notebook and working sources")
    args = parser.parse_args()
    try:
        verify(args.evidence.resolve(), args.require_current_source)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError,
            IndexError, AttributeError) as error:
        print(f"FAIL TASK-061 demo benchmark: {error}", file=sys.stderr)
        return 1
    print("PASS TASK-061 demo benchmark: small portability and the annual main match the current source")
    return 0


if __name__ == "__main__":
    sys.exit(main())
