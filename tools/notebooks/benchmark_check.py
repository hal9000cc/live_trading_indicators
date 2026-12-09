"""Read-only verifier for TASK-061 demo benchmark evidence (schema v2).

Validates the evidence bundle documented in ``docs/testing/demo-benchmark.md``:
two small portability runs (wheel + editable) and exactly one annual main run
of ``benchmarks.ipynb``.  The verifier never launches kernels, never downloads,
never installs and never deletes; it reads local files, Git objects and the
retained LTI SQLite quotation strictly read-only.

The notebook-side contract is the CODE role FIX1 ``API.md`` (events
``LTI_BENCH``/``LTI_INPUT``/``LTI_ROW``/``LTI_SUMMARY``, compact JSON scalars
printed by the committed computational source itself).  Schema v2 answers the
attempt-1 DB-06 findings of the independent review:

* optional OS sources (``/proc`` CPU model fallback, ``/proc``/``resource`` RSS
  sampling, nullable ``pid``/``bootId``/``peakRssMb``) are allowed; what stays
  mandatory is that every receipt and memory sample is bound to the executed
  kernel identity (runId + pid + startTicks + boot id from the runner);
* SQLite is validated against the real LTI storage schema — table ``quotes``
  keyed by ``(source, symbol, timeframe, day)`` with ``compression_type`` and
  six compressed blobs — decoding with stdlib zlib/bz2 plus an embedded
  pure-Python LZ4 frame decoder (the ``lz4`` package only accelerates it and is
  never required); the §3.5 input digest is recomputed independently per
  timeframe;
* published candles, restored placeholders, loaded grid and expected grid stay
  distinct and are re-derived from the stored rows — restoration is never
  derived as ``grid - actual``;
* the computational source (code cells + installed package tree) binds to the
  pre-execution commit; the executed file and the published root notebook bind
  separately, so committing the source before the real run and publishing
  outputs afterwards is accepted, while any change of package sources or
  notebook code between those commits still fails.

Exit 0 requires the complete small + annual matrix with every check passing.
A missing or failed annual main is always an honest FAIL (NOTRUN means RED);
no annual fixture is ever substituted or fabricated.  ``--require-current-source``
additionally binds every run to the current HEAD and working tree.
"""
from __future__ import annotations

import argparse
import ast
import bz2
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import zlib

ROOT = Path(__file__).resolve().parents[2]
BASE = "f8dff31aa675384888fd260bbf4df9f33f8f39f0"
CONTRACT = "2ab0299e12fd0894bfa672713af2c514eb44957c06f63f6f34ef6b361f4510a3"
EVENT_SCHEMA = "TASK-061-FIX1-v1"
NOTEBOOK = "benchmarks.ipynb"
PACKAGE = "live_trading_indicators"
PACKAGE_PATH = f"src/{PACKAGE}"
GRID_BARS = 31_536_000          # 2021 one-second timeline
ANNUAL_MINUTES = 525_600
ANNUAL_HOURS = 8_760
SMALL_MAX_DAYS = 7
FIELDS = ("time", "open", "high", "low", "close", "volume")
ELEMENT_BYTES = 8               # datetime64[ms] / float64 little-endian
CODEC_NAMES = {0: "none", 1: "zlib", 2: "bz2", 3: "lz4-frame"}
TF_MS = {"1s": 1000, "1m": 60_000, "1h": 3_600_000}
MODES = {"small": {"wheel", "editable"}, "annual": {"wheel", "editable", "installed"}}
REQUIRED_ARGS = {
    "CCI": {"period": 14}, "EMA": {"period": 14}, "RSI": {"period": 14},
    "SMA": {"period": 14}, "VWMA": {"period": 14},
    "MA": {"period": 21}, "TEMA": {"period": 21}, "TRIX": {"period": 13},
    "MACD": {"period_short": 12, "period_long": 26, "period_signal": 9},
}
LOW_TIMEFRAME = {"OHLCVM", "VolumeClusters"}
CPU_SOURCES = {"/proc/cpuinfo", "platform.processor", "sysctl", "sysfs", "none",
               "user override", "declared"}
DECLARED_SOURCES = {"user override", "declared"}
STORAGE_TYPES = {"SSD", "HDD", "virtual", "unknown"}
KNOWN_STATUSES = {"autodetected", "detected", "unknown", "not reported", "not-reported",
                  "virtual", "permission-denied", "missing", "declared"}
FORBIDDEN_HARDWARE_KEYS = re.compile(
    r"^(capacity|size|total.*|.*capacity.*|.*memory.*|gb|gib|mib|tb|speed|frequency|dimm.*|modules?)$",
    re.I,
)
RAM_SIZE_VALUE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:GB|GiB|MiB|TB|MT/s)\b", re.I)
BOOT_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
RUN_ID = re.compile(r"[0-9a-f]{32}")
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


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unique_object(items):
    result = dict(items)
    require(len(result) == len(items), "duplicate JSON key")
    return result


def read_json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_object)


def utc(value):
    text = str(value)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):  # calendar dates are UTC-midnight bound
        text += "T00:00:00+00:00"
    elif text.endswith("Z"):
        text = text[:-1] + "+00:00"
    instant = dt.datetime.fromisoformat(text)
    require(instant.utcoffset() == dt.timedelta(0), f"timestamp must have UTC timezone: {value}")
    return instant


EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)


def ms_from_utc(value):
    return int((utc(value) - EPOCH) // dt.timedelta(milliseconds=1))


def inside(root, name):
    if isinstance(name, dict):  # accept a {"path", "sha256"} artifact record
        name = name["path"]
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


# ---------------------------------------------------------------------------
# Notebook structure, code gate and machine events (CODE API.md §2–§3)
# ---------------------------------------------------------------------------

def source(cell):
    value = cell["source"]
    return value if isinstance(value, str) else "".join(value)


def text_field(value):
    return value if isinstance(value, str) else "".join(value)


def code_cells(notebook):
    return [cell for cell in notebook["cells"] if cell["cell_type"] == "code"]


def notebook_kernelspec(notebook):
    require(notebook["nbformat"] == 4, "expected nbformat 4")
    spec = notebook["metadata"].get("kernelspec", {})
    require(spec.get("name") == "python3" and spec.get("language") == "python",
            "expected standard python3 kernel")


def code_cells_sha256(notebook):
    """NBc of the CODE contract §5: the code-cell computation, no outputs."""
    payload = [{"id": cell.get("id"), "cell_type": cell["cell_type"], "source": source(cell)}
               for cell in notebook["cells"] if cell["cell_type"] == "code"]
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return digest(blob.encode("utf-8"))


def notebook_prose(notebook):
    return [cell["source"] for cell in notebook["cells"] if cell["cell_type"] == "markdown"]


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


def inspect_notebook_code(notebook):
    """Forbidden constructs per the approved standalone-notebook contract.

    Optional OS sources (``/proc/cpuinfo``, ``/proc/self/status`` …) are allowed
    best-effort fallbacks and are deliberately NOT forbidden here.
    """
    code = "\n\n".join(map(source, code_cells(notebook)))
    require(not re.search(
        r"(?m)^\s*[!%]|sys\s*\.\s*path|os\s*\.\s*chdir|\bget_ipython\s*\(|PYTHONPATH|LTI_[A-Z_]+_(ROOT|STAND)"
        r"|/home/t3agent|\ballow_errors\b|tools\.|tests\.",
        code), "notebook contains a forbidden launcher, stand path or repository import")
    modules = set()
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            modules.add((node.module or "").split(".")[0])
    require(PACKAGE in modules and not {"tools", "tests"} & modules,
            "expected LTI import and no repository service imports")
    # The machine events must be emitted by the committed computational source
    # itself (compact JSON scalars), never injected into saved outputs later.
    # The exact print form is CODE's; event truth is bound by the outputs/stdout
    # equality and the pre-execution code identity — this is the tripwire.
    for token in ("LTI_BENCH", "LTI_INPUT", "LTI_ROW", "LTI_SUMMARY"):
        require(token in code, f"notebook source must emit the {token} event itself")


def event_lines(notebook, prefix):
    return [line for cell in code_cells(notebook) for out in cell["outputs"] if out["output_type"] == "stream"
            for line in text_field(out["text"]).splitlines() if line.startswith(prefix)]


def events(notebook, prefix):
    return [json.loads(line.removeprefix(prefix), object_pairs_hook=unique_object)
            for line in event_lines(notebook, prefix)]


def parse_events(output_notebook):
    """Split the four contract event families and bind them to one execution."""
    benches = events(output_notebook, "LTI_BENCH ")
    inputs = events(output_notebook, "LTI_INPUT ")
    rows = events(output_notebook, "LTI_ROW ")
    summaries = events(output_notebook, "LTI_SUMMARY ")
    require(len(benches) == 1, "expected exactly one LTI_BENCH event")
    require(len(summaries) == 1, "expected exactly one LTI_SUMMARY event")
    bench = benches[0]
    require(bench.get("contract") == EVENT_SCHEMA,
            f"LTI_BENCH contract id must be {EVENT_SCHEMA}, got {bench.get('contract')!r}")
    run_id = bench.get("runId")
    require(RUN_ID.fullmatch(str(run_id)), "LTI_BENCH runId must be 32-hex")
    started = utc(bench["runStartedUtc"])
    for name, group in (("LTI_INPUT", inputs), ("LTI_ROW", rows), ("LTI_SUMMARY", summaries)):
        for event in group:
            require(event.get("runId") == run_id, f"{name} event carries a foreign runId")
            if "runStartedUtc" in event:
                require(utc(event["runStartedUtc"]) == started, f"{name} event runStartedUtc differs")
    require({event["timeframe"] for event in inputs} == set(TF_MS),
            "expected one LTI_INPUT per timeframe: 1s, 1m, 1h")
    require(len(inputs) == 3, "expected exactly three LTI_INPUT events")
    return bench, {event["timeframe"]: event for event in inputs}, rows, summaries[0]


# ---------------------------------------------------------------------------
# Git source identity (CODE API.md §5): three separate bindings
# ---------------------------------------------------------------------------

def package_files(commit):
    names = git("ls-tree", "-r", "--name-only", "-z", commit, "--", PACKAGE_PATH).decode().split("\0")
    return {path.removeprefix(PACKAGE_PATH + "/"): digest(git("show", f"{commit}:{path}"))
            for path in names if path}


def catalogue(commit):
    names = git("ls-tree", "-r", "--name-only", "-z", commit, "--", f"{PACKAGE_PATH}/indicators_set")
    result = set()
    for path in names.decode().split("\0"):
        name = Path(path).stem
        if path.endswith(".py") and name != "__init__" and re.fullmatch(r"[^_][^/]*", name):
            result.add(name)
    return result


def disk_package(directory):
    return {str(path.relative_to(directory)): file_digest(path) for path in directory.rglob("*")
            if path.is_file() and "__pycache__" not in path.relative_to(directory).parts}


def source_binding(run, head, require_current):
    """Bind the computational source to the pre-execution commit (§5.1, §5.3).

    ``sourceCommit``/``sourceTree`` is the pre-execution commit: its notebook
    blob is the executed input (no outputs), pyproject.toml, the package tree
    and the code-cell computation must be identical between it and HEAD (plus
    the working tree under ``--require-current-source``).  The published HEAD
    notebook may differ only by outputs/prose (an outputs-only publication
    commit is accepted); a code change under a run always fails.
    """
    commit = run["sourceCommit"]
    require(re.fullmatch(r"[a-f0-9]{40}", commit) and git("cat-file", "-t", commit) == b"commit\n"
            and git("rev-parse", f"{commit}^{{tree}}").decode().strip() == run["sourceTree"],
            "invalid execution commit/tree")
    require(git_ok("merge-base", "--is-ancestor", BASE, commit),
            "execution commit is not a descendant of the accepted base")
    require(git_ok("merge-base", "--is-ancestor", commit, head),
            "execution commit is not an ancestor of HEAD")
    blob = git("show", f"{commit}:{NOTEBOOK}")
    head_blob = git("show", f"{head}:{NOTEBOOK}")
    blob_notebook = json.loads(blob, object_pairs_hook=unique_object)
    head_notebook = json.loads(head_blob, object_pairs_hook=unique_object)
    require(git("show", f"{commit}:pyproject.toml") == git("show", f"{head}:pyproject.toml"),
            "build configuration changed between execution commit and HEAD")
    files = package_files(commit)
    require(bool(files) and package_files(head) == files,
            "package sources changed between the execution commit and HEAD")
    require(catalogue(commit) == catalogue(head), "catalogue differs between execution commit and HEAD")
    require(code_cells_sha256(blob_notebook) == code_cells_sha256(head_notebook),
            "notebook code cells changed between the execution commit and HEAD "
            "(only outputs/prose publication is allowed)")
    require(run.get("codeCellsSha256") in (None, code_cells_sha256(blob_notebook)),
            "the recorded codeCellsSha256 differs from the pre-execution blob")
    if require_current:
        require(package_files(head) == disk_package(ROOT / PACKAGE_PATH),
                "working-tree package sources differ from HEAD")
        require((ROOT / "pyproject.toml").read_bytes() == git("show", f"{head}:pyproject.toml"),
                "working pyproject.toml differs from HEAD")
        require((ROOT / NOTEBOOK).read_bytes() == head_blob, "working notebook differs from HEAD")
    return blob, blob_notebook, files


# ---------------------------------------------------------------------------
# Real LTI `quotes` storage (CODE API.md §6): schema, codecs, field-major stream
# ---------------------------------------------------------------------------

_XXH = (2654435761, 2246822519, 3266489917, 668265263, 374761393)
_U32 = 0xFFFFFFFF


def _rotl32(value, count):
    return ((value << count) | (value >> (32 - count))) & _U32


def _xxh32(data, seed=0):
    p1, p2, p3, p4, p5 = _XXH
    length = len(data)
    index = 0
    if length >= 16:
        acc1 = (seed + p1 + p2) & _U32
        acc2 = (seed + p2) & _U32
        acc3 = seed & _U32
        acc4 = (seed - p1) & _U32
        while index + 16 <= length:
            acc1 = _rotl32((acc1 + int.from_bytes(data[index:index + 4], "little") * p2) & _U32, 13) * p1 & _U32
            acc2 = _rotl32((acc2 + int.from_bytes(data[index + 4:index + 8], "little") * p2) & _U32, 13) * p1 & _U32
            acc3 = _rotl32((acc3 + int.from_bytes(data[index + 8:index + 12], "little") * p2) & _U32, 13) * p1 & _U32
            acc4 = _rotl32((acc4 + int.from_bytes(data[index + 12:index + 16], "little") * p2) & _U32, 13) * p1 & _U32
            index += 16
        result = (_rotl32(acc1, 1) + _rotl32(acc2, 7) + _rotl32(acc3, 12) + _rotl32(acc4, 18)) & _U32
    else:
        result = (seed + p5) & _U32
    result = (result + length) & _U32
    while index + 4 <= length:
        result = (_rotl32((result + int.from_bytes(data[index:index + 4], "little") * p3) & _U32, 17) * p4) & _U32
        index += 4
    while index < length:
        result = (_rotl32((result + data[index] * p5) & _U32, 11) * p1) & _U32
        index += 1
    result ^= result >> 15
    result = (result * p2) & _U32
    result ^= result >> 13
    result = (result * p3) & _U32
    result ^= result >> 16
    return result


require(_xxh32(b"") == 0x02CC5D05 and _xxh32(b"a") == 0x550D7456,
        "internal XXH32 self-test failed — refusing to run with a broken decoder")


def _lz4_block_decompress(block, prefix=b""):
    """Decode one LZ4 block.  ``prefix`` is the still-valid lookback window of a
    linked-block frame (BlockIndependence flag clear); empty for independent blocks."""
    buf = bytearray(prefix)
    base = len(buf)
    index = 0
    size = len(block)
    while index < size:
        token = block[index]
        index += 1
        literal = token >> 4
        if literal == 15:
            while True:
                byte = block[index]
                index += 1
                literal += byte
                if byte != 255:
                    break
        if literal:
            require(index + literal <= size, "lz4 block: literal run beyond block end")
            buf += block[index:index + literal]
            index += literal
        if index >= size:
            break  # the last sequence of a block carries literals only
        require(index + 2 <= size, "lz4 block: truncated match offset")
        offset = int.from_bytes(block[index:index + 2], "little")
        index += 2
        require(0 < offset <= len(buf), "lz4 block: offset beyond the frame lookback window")
        match = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while True:
                byte = block[index]
                index += 1
                match += byte
                if byte != 255:
                    break
        start = len(buf) - offset
        remaining = match
        while remaining:
            step = min(offset, remaining)
            buf += bytes(buf[start:start + step])
            start += step
            remaining -= step
    return bytes(buf[base:])


def _lz4_frame_decompress(data):
    require(data[:4] == b"\x04\x22\x4d\x18", "lz4 frame: bad magic")
    flg = data[4]
    require((flg >> 6) & 0x03 == 1, "lz4 frame: unsupported version")
    independent = bool(flg & 0x20)
    has_size = bool(flg & 0x08)
    has_block_checksum = bool(flg & 0x10)
    has_checksum = bool(flg & 0x04)
    has_dict = bool(flg & 0x01)
    block_max = 4 << ((data[5] >> 4) & 0x07) << 10
    index = 6
    content_size = None
    if has_size:
        content_size = int.from_bytes(data[index:index + 8], "little")
        index += 8
    if has_dict:
        index += 4
    descriptor = data[4:index]
    require((( _xxh32(descriptor) >> 8) & 0xFF) == data[index], "lz4 frame: header checksum mismatch")
    index += 1
    out = bytearray()
    while True:
        require(index + 4 <= len(data), "lz4 frame: truncated block header")
        block_size = int.from_bytes(data[index:index + 4], "little")
        index += 4
        if block_size == 0:
            break
        raw = bool(block_size & 0x80000000)
        block = data[index:index + (block_size & 0x7FFFFFFF)]
        require(len(block) == block_size & 0x7FFFFFFF, "lz4 frame: truncated block body")
        index += len(block)
        if raw:
            out += block
        else:
            prefix = b"" if independent else bytes(out[-block_max:])
            out += _lz4_block_decompress(block, prefix)
        if has_block_checksum:
            index += 4
    if has_checksum:
        require(index + 4 <= len(data) and int.from_bytes(data[index:index + 4], "little") == _xxh32(bytes(out)),
                "lz4 frame: content checksum mismatch")
    if content_size is not None:
        require(len(out) == content_size, "lz4 frame: content size mismatch")
    return bytes(out)


try:  # optional accelerator only; correctness never depends on it
    import lz4.frame as _lz4_frame  # type: ignore
    LZ4_PATH = "lz4-frame(library)"
except ImportError:  # pragma: no cover - environment dependent
    _lz4_frame = None
    LZ4_PATH = "lz4-frame(embedded)"


def decode_blob(codec, blob, label):
    if codec == 0:
        return blob
    if codec == 1:
        try:
            return zlib.decompress(blob)
        except zlib.error as error:
            raise InvalidEvidence(f"{label}: zlib stream corrupt: {error}") from error
    if codec == 2:
        try:
            return bz2.decompress(blob)
        except OSError as error:
            raise InvalidEvidence(f"{label}: bz2 stream corrupt: {error}") from error
    if codec == 3:
        try:
            if _lz4_frame is not None:
                return _lz4_frame.decompress(blob)
            return _lz4_frame_decompress(blob)
        except InvalidEvidence:
            raise
        except Exception as error:
            raise InvalidEvidence(f"{label}: lz4 stream corrupt: {error}") from error
    raise InvalidEvidence(f"{label}: unknown compression_type {codec!r}")


def expected_codec(timeframe_ms):
    """The library's documented auto rule for the benchmark sources."""
    if timeframe_ms <= 1000:
        return 3
    if timeframe_ms <= 300_000:
        return 1
    return 2


def bars_per_day(timeframe_ms):
    return (24 * 3600 * 1000) // timeframe_ms


def day_from_int(day_int):
    return dt.date(1970, 1, 1) + dt.timedelta(days=day_int)


def day_int(moment):
    return int(moment.timestamp()) // 86_400


def window_days(start_iso, end_iso):
    start = utc(start_iso).date()
    end = utc(end_iso).date()
    require(end >= start, "window end precedes start")
    return (end - start).days + 1


def time_grid_check(time_bytes, timeframe_ms, label):
    """Verify a strictly consecutive timestamp grid; return (first_ms, last_ms)."""
    step = int(timeframe_ms)
    count = len(time_bytes) // ELEMENT_BYTES
    require(count >= 1, f"{label}: empty time grid")
    first = int.from_bytes(time_bytes[:ELEMENT_BYTES], "little", signed=True)
    last = int.from_bytes(time_bytes[-ELEMENT_BYTES:], "little", signed=True)
    require(last - first == (count - 1) * step, f"{label}: timestamps are not a consecutive {step}ms grid")
    for offset in range(1, count, max(1, count // 64)):
        value = int.from_bytes(time_bytes[offset * ELEMENT_BYTES:(offset + 1) * ELEMENT_BYTES], "little", signed=True)
        require(value == first + offset * step, f"{label}: timestamp grid broken at bar {offset}")
    return first, last


def quotes_days(root, record, label):
    """Read the real LTI schema read-only and enumerate one key's day rows.

    Blobs stay in SQLite until the field-major streaming pass decodes each one
    exactly once: the whole annual store is verified without ever holding a
    second copy of it in RAM.
    """
    path = inside(root, record["path"])
    require(path.is_file() and path.suffix in {".db", ".sqlite3"}, f"{label}: SQLite path invalid: {path}")
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        require({"config", "quotes"} <= tables, f"{label}: retained SQLite lacks the LTI config/quotes tables")
        config = dict(connection.execute("SELECT name, value FROM config"))
        require(int(config.get("version", -1)) == 3,
                f"{label}: unexpected LTI database version {config.get('version')}")
        columns = [row[1] for row in connection.execute("PRAGMA table_info(quotes)")]
        require(columns == ["source", "symbol", "timeframe", "day", "compression_type", *FIELDS],
                f"{label}: quotes must use the LTI key+codec+six-blob layout, got {columns}")
        integrity, = connection.execute("PRAGMA integrity_check").fetchone()
        require(str(integrity) == "ok", f"{label}: SQLite integrity check reported {integrity!r}")
        timeframe_ms = int(record["timeframeMs"])
        rows = connection.execute(
            "SELECT day, compression_type, length(time), length(open), length(high), length(low),"
            " length(close), length(volume) FROM quotes"
            " WHERE source = ? AND symbol = ? AND timeframe = ? ORDER BY day",
            (record["source"], str(record["symbol"]).lower(), timeframe_ms),
        ).fetchall()
        require(bool(rows), f"{label}: no retained {record['source']}/{record['symbol']} "
                            f"{timeframe_ms}ms rows in the retained database")
        days = []
        previous_day = None
        for day, codec, *lengths in rows:
            label_day = f"{label}: {timeframe_ms}ms day {day} ({day_from_int(int(day))})"
            require(int(codec) in CODEC_NAMES, f"{label_day}: unsupported compression_type {codec!r}")
            require(int(codec) == expected_codec(timeframe_ms),
                    f"{label_day}: codec {CODEC_NAMES[int(codec)]} contradicts the LTI auto rule "
                    f"for a {timeframe_ms}ms timeframe ({CODEC_NAMES[expected_codec(timeframe_ms)]})")
            compressed_lengths = [length or 0 for length in lengths]
            emptiness = {length == 0 for length in compressed_lengths}
            require(len(emptiness) == 1, f"{label_day}: six field blobs must be all empty or all present")
            require(previous_day is None or int(day) > previous_day, f"{label_day}: duplicate or unsorted day key")
            previous_day = int(day)
            days.append({"day": int(day), "codec": int(codec), "empty": compressed_lengths[0] == 0})
        return days
    finally:
        connection.close()


def stream_key_fields(root, record, days, label):
    """Field-major streaming verification of one (source, symbol, timeframe) key.

    Decodes every blob exactly once, reproduces the §3.5 continuous six-field
    digest (order time,open,high,low,close,volume over the window in day
    order), checks timestamp grids and returns per-day digests for the
    readback cross-check.  Memory stays proportional to one day.
    """
    path = inside(root, record["path"])
    timeframe_ms = int(record["timeframeMs"])
    stream = hashlib.sha256()
    bars_by_day: dict[int, int] = {}
    first_ms = last_ms = None
    per_day: dict[str, dict] = {}
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        for field in FIELDS:  # field is one of the six fixed column names (whitelist)
            selected = connection.execute(
                f"SELECT day, compression_type, {field} FROM quotes"
                " WHERE source = ? AND symbol = ? AND timeframe = ? ORDER BY day",
                (record["source"], str(record["symbol"]).lower(), timeframe_ms),
            ).fetchall()
            by_day = {int(day): (int(codec), blob) for day, codec, blob in selected}
            require(set(by_day) == {row["day"] for row in days}, f"{label}: day set changed mid-verification")
            for row in days:
                day = row["day"]
                label_day = f"{label}: {timeframe_ms}ms day {day} ({day_from_int(day)})"
                codec, blob = by_day[day]
                require(codec == row["codec"], f"{label_day}: codec changed between passes")
                if row["empty"]:
                    require(not blob, f"{label_day}: empty-day marker blob is not empty")
                    continue
                entry = per_day.setdefault(f"{timeframe_ms}/{day}", {"codec": codec, "bars": 0, "fieldSha256": {}})
                data = decode_blob(codec, blob, f"{label_day} field {field}")
                require(len(data) % ELEMENT_BYTES == 0, f"{label_day} field {field}: non-aligned length")
                bars = len(data) // ELEMENT_BYTES
                if field == "time":
                    require(bars <= bars_per_day(timeframe_ms),
                            f"{label_day}: {bars} bars exceed one day of {timeframe_ms}ms slots")
                    day_first, day_last = time_grid_check(data, timeframe_ms, label_day)
                    require(day_first // 86_400_000 == day == day_last // 86_400_000,
                            f"{label_day}: timestamps escape the day key")
                    first_ms = day_first if first_ms is None else first_ms
                    last_ms = day_last
                    bars_by_day[day] = bars
                else:
                    require(bars_by_day.get(day) == bars,
                            f"{label_day} field {field}: {bars} bars disagree with the time field "
                            f"{bars_by_day.get(day)}")
                entry["bars"] = bars
                entry["fieldSha256"][field] = digest(data)
                stream.update(data)
    finally:
        connection.close()
    return {"streamSha256": stream.hexdigest(), "bars": sum(bars_by_day.values()),
            "firstMs": first_ms, "lastMs": last_ms, "perDay": per_day}


# ---------------------------------------------------------------------------
# Hardware (DB-07, API.md §4) and process/memory binding (DB-04/DB-05)
# ---------------------------------------------------------------------------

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
    require(cpu.get("status") in KNOWN_STATUSES and cpu.get("source") in CPU_SOURCES,
            f"invalid CPU source/status: {cpu.get('source')!r}/{cpu.get('status')!r}")
    require(isinstance(cpu.get("value"), str) and cpu["value"].strip(),
            "CPU field must carry a model or explicit unknown")
    require(storage.get("status") in KNOWN_STATUSES and str(storage.get("source") or "").strip(),
            f"invalid Storage source/status: {storage.get('source')!r}/{storage.get('status')!r}")
    storage_type = str(storage.get("value", "")).split(" (")[0]
    require(storage_type in STORAGE_TYPES,
            f"Storage must stay type-only (SSD/HDD/virtual/unknown), got {storage.get('value')!r}")
    require(ram.get("status") in KNOWN_STATUSES and str(ram.get("source") or "").strip(),
            f"invalid RAM source/status: {ram.get('source')!r}/{ram.get('status')!r}")
    for name, entry in (("cpu", cpu), ("storage", storage), ("ram", ram)):
        if entry.get("status") == "declared":
            require(entry.get("source") in DECLARED_SOURCES,
                    f"{name}: declared without a declared/user-override source")
        else:
            require(entry.get("source") not in DECLARED_SOURCES,
                    f"{name}: autodetected field must not claim a declared source")
    fields = capture.get("fields", {})
    require(set(fields) >= {"cpu", "storage", "ram"}, "hardware capture must cover cpu, storage and ram")
    for name, entry in (("cpu", cpu), ("storage", storage), ("ram", ram)):
        captured = fields[name]
        require(str(entry.get("value")) == str(captured.get("value")),
                f"{name}: hardware event value differs from the raw capture")
        require(str(entry.get("source")) == str(captured.get("source")),
                f"{name}: hardware event source differs from the raw capture")
        require(str(captured.get("status")) in KNOWN_STATUSES,
                f"{name}: capture reports an unknown status {captured.get('status')!r}")


def check_process(record, label, parent_pid=None):
    require(type(record["pid"]) is int and record["pid"] > 1
            and type(record.get("startTicks")) is int and record["startTicks"] > 0
            and BOOT_ID.fullmatch(str(record.get("bootId", "")))
            and isinstance(record.get("argv"), list) and bool(record["argv"])
            and Path(str(record.get("cwd", ""))).is_absolute()
            and type(record["exitCode"]) is int and record["exitCode"] == 0
            and record.get("waited") is True
            and utc(record["startedUtc"]) <= utc(record["endedUtc"]),
            f"{label}: invalid process record")
    if parent_pid is not None:
        require(record.get("parentPid") == parent_pid and record["pid"] != parent_pid,
                f"{label}: process is not a distinct child of the recorded parent")


def check_kernel_memory(case, record, kernel):
    path = artifact(case, record, "kernel memory")
    samples = []
    declared_peak = None
    sources = set()
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        sample = json.loads(line, object_pairs_hook=unique_object)
        sources.add(str(sample.get("source", "proc/status")))
        require(str(sample.get("source", "proc/status")).startswith(("proc", "/proc", "resource")),
                "memory source must name its origin (proc status or resource usage), "
                f"got {sample.get('source')!r}")
        require(sample.get("pid") == kernel["pid"] and sample.get("startTicks") == kernel["startTicks"]
                and sample.get("bootId") == kernel["bootId"],
                "memory sample belongs to a foreign process (must be the run's own kernel)")
        require("VmHWMKiB" in sample or "peakRssKiB" in sample or "VmRSSKiB" in sample,
                "memory sample carries no RSS fields")
        if "VmRSSKiB" in sample and "VmHWMKiB" in sample:
            require(sample["VmRSSKiB"] <= sample["VmHWMKiB"], "VmRSS exceeds its own VmHWM")
        if sample.get("utc"):
            require(utc(kernel["startedUtc"]) <= utc(sample["utc"]) <= utc(kernel["endedUtc"]),
                    "memory sample outside the kernel lifetime")
        if "peakRssKiB" in sample:
            declared_peak = sample["peakRssKiB"]
        samples.append(sample)
    require(bool(samples), "kernel memory file has no samples")
    peaks = [sample["VmHWMKiB"] for sample in samples if "VmHWMKiB" in sample]
    if peaks:
        peak = max(peaks)
        require(declared_peak is None or declared_peak == peak,
                "declared peak differs from the maximum observed VmHWM")
    else:
        peak = declared_peak
    require(type(peak) is int and peak > 0, "kernel peak RSS (KiB) must be observed and positive")
    return peak, sorted(sources)


# ---------------------------------------------------------------------------
# Event rules: rows (DB-02), bench/summary (DB-01/DB-04), SQLite recompute
# ---------------------------------------------------------------------------

def check_bench(bench, kernel, inputs):
    require(bench.get("symbol") == "ethusdt" and bench.get("timeframe") == "1s",
            "the demonstration source must stay Binance ETHUSDT one-second bars")
    require(utc(bench["warmupStart"]) <= utc(bench["measureStart"]) <= utc(bench["end"]),
            "LTI_BENCH windows are out of order")
    require(bench.get("ltiVersion") and bench.get("ltiFile") and bench.get("python"),
            "LTI_BENCH must carry versions and the loaded lti.__file__")
    require(bench.get("pid") == kernel["pid"], "LTI_BENCH pid differs from the recorded kernel pid")
    if bench.get("bootId") is not None:
        require(bench["bootId"] == kernel["bootId"], "LTI_BENCH bootId differs from the recorded boot")
    policy = bench.get("policy", {})
    require(policy.get("restoreEmptyBars") is True and float(policy.get("maxEmptyBarsFraction", 1)) <= 0.02
            and int(policy.get("maxEmptyBarsConsecutive", 0)) == -1,
            "the printed seconds source policy must keep restore/<=2%/max_empty_bars_consecutive=-1")
    identities = []
    for timeframe, event in sorted(inputs.items()):
        require(event.get("windowStart") == bench["warmupStart"] and event.get("windowEnd") == bench["end"],
                f"{timeframe} LTI_INPUT window differs from the executed profile")
        sqlite_identity = event.get("sqlite", {})
        require(str(sqlite_identity.get("path", "")).endswith((".db", ".sqlite3")),
                f"{timeframe} LTI_INPUT misses the SQLite identity of the loaded pool")
        identities.append((sqlite_identity.get("device"), sqlite_identity.get("inode"),
                           sqlite_identity.get("path")))
    require(len(set(identities)) == 1, "the three LTI_INPUT events report different pool databases")


def row_rules(rows, bench, measured_bars, expected_catalogue):
    require(bool(rows), "no LTI_ROW catalogue events in the executed notebook")
    names = [row["name"] for row in rows]
    require(len(names) == len(set(names)), "duplicate catalogue rows")
    require(set(names) == expected_catalogue,
            "catalogue rows must cover indicators_list exactly once, with no hidden exclusions")
    require("RangeBars" not in expected_catalogue and "OHLCV" in expected_catalogue, "catalogue basis changed")
    one_second = [row for row in rows if row["group"] == "1s"]
    hourly = [row for row in rows if row["group"] == "1h"]
    require({row["name"] for row in hourly} == LOW_TIMEFRAME,
            "the 1h group contains exactly OHLCVM and VolumeClusters")
    require({row["name"] for row in one_second} == expected_catalogue - LOW_TIMEFRAME,
            "every remaining catalogue indicator belongs to the base seconds group")
    for row in rows:
        require(row["runStartedUtc"] == bench["runStartedUtc"], f"row {row['name']} belongs to another run")
        require(row["status"] in {"ok", "error"}, f"row {row['name']} has an unknown status")
        require(row["error"] is None if row["status"] == "ok" else str(row.get("error", "")).strip(),
                f"row {row['name']} status/error combination is inconsistent")
        require(type(row["rows"]) is int and row["rows"] >= 0, f"row {row['name']} has invalid rows")
        require(isinstance(row.get("outputFloatColumns"), int) and row["outputFloatColumns"] >= 1,
                f"row {row['name']} misses its float output column count")
        require(row.get("lifetimeReleased") is True and row.get("lifetimeRetained") == [],
                f"row {row['name']} lacks the DB-03 lifetime proof (weakref owners released)")
        preload, first = row.get("preloadSeconds"), row.get("firstSeconds")
        if row["name"] == "OHLCV":
            require(preload is None and str(row.get("preloadNote", "")).strip(),
                    "the OHLCV baseline is itself the cold load: preloadSeconds must be null "
                    "with a note, never a cached lookup presented as preparation")
        else:
            require(isinstance(preload, (int, float)) and preload >= 0,
                    f"row {row['name']} must report the out-of-timer preload separately")
        require(isinstance(first, (int, float)) and first > 0,
                f"row {row['name']} misses a positive calculation time")
        if row.get("cachedSeconds") is not None:
            require(isinstance(row["cachedSeconds"], (int, float)) and row["cachedSeconds"] >= 0,
                    f"row {row['name']} has an invalid cached lookup time")
        if row.get("peakRssMb") is not None:
            require(isinstance(row["peakRssMb"], (int, float)) and row["peakRssMb"] > 0,
                    f"row {row['name']} has an invalid process peak sample")
        require(utc(row["startedUtc"]) < utc(row["endedUtc"]), f"row {row['name']} has inverted timing")
    for row in one_second:
        name, args = row["name"], row["args"]
        require(row["timeframe"] == "1s", f"row {name} must report the run timeframe 1s")
        require(row["rows"] == measured_bars,
                f"row {name} must return exactly the measured bars of the run ({measured_bars})")
        if name in REQUIRED_ARGS:
            require(row["argsSource"] == "benchmark-required" and args == REQUIRED_ARGS[name],
                    f"row {name} must pass exactly the benchmark-required arguments {REQUIRED_ARGS[name]}")
        else:
            require(row["argsSource"] == "api-defaults" and args == {},
                    f"row {name} must rely on API defaults without overrides")
    for row in hourly:
        require(row["timeframe"] == "1h" and row["argsSource"] == "api-defaults" and row["args"] == {}
                and "1m" in str(row.get("defaultsNote", "")) and "bars_on_bins=5" in str(row.get("defaultsNote", "")),
                f"1h row {row['name']} must use the real defaults (timeframe_low=1m, bars_on_bins=5) "
                "and carry the defaultsNote")
        require(row["minuteInputs"] > row["hourOutputs"] > 0 and row["rows"] == row["hourOutputs"],
                f"1h row {row['name']} counts are not minute to hour")
        require(row["rows"] < 100_000, f"1h row {row['name']} claims an annual-size output")
    ordered = sorted(rows, key=lambda row: utc(row["startedUtc"]))
    for before, after in zip(ordered, ordered[1:]):
        require(utc(before["endedUtc"]) <= utc(after["startedUtc"]),
                f"row {before['name']} overlaps {after['name']}: the lifecycle must stay sequential")
    return all(row["status"] == "ok" for row in rows)


def check_sqlite_inputs(case, run, bench, inputs, summary, days_by_tf):
    """Recompute the whole input story from the stored rows (DB-04/DB-06 core)."""
    require(run["sqlite"]["source"] == "binance" and run["sqlite"]["symbol"] == bench["symbol"]
            and int(run["sqlite"]["timeframeMs"]) == TF_MS["1s"],
            "the retained SQLite key must be this run's Binance ETHUSDT 1s source")
    record = dict(run["sqlite"])
    window_start, window_end = day_int(utc(bench["warmupStart"])), day_int(utc(bench["end"]))
    measured_days = window_days(bench["measureStart"], bench["end"])
    total_days = window_days(bench["warmupStart"], bench["end"])
    proofs = {}
    for timeframe, timeframe_ms in (("1s", 1000), ("1m", 60_000), ("1h", 3_600_000)):
        require(timeframe_ms in days_by_tf, f"the retained database has no {timeframe} store")
        days = days_by_tf[timeframe_ms]
        require(all(row["empty"] for row in days if not window_start <= row["day"] <= window_end),
                f"the retained {timeframe} store holds candles outside the run window (identity changed)")
        in_window = [row for row in days if window_start <= row["day"] <= window_end]
        require(bool(in_window), f"the retained database holds no {timeframe} days inside the run window")
        proofs[timeframe] = stream_key_fields(case, dict(record, timeframeMs=timeframe_ms),
                                              in_window, f"retained {timeframe} SQLite")
        event = inputs[timeframe]
        slots = total_days * bars_per_day(timeframe_ms)
        stored = proofs[timeframe]["bars"]
        restored = slots - stored
        require(event.get("digestFields") == list(FIELDS),
                f"{timeframe} LTI_INPUT digestFields must be the six stored columns in order")
        require(event.get("bars") == slots,
                f"{timeframe} LTI_INPUT bars {event.get('bars')} must equal the loaded grid {slots} "
                "(the series covers the whole window after restore)")
        require(event.get("expectedGrid") == slots,
                f"{timeframe} LTI_INPUT expectedGrid {event.get('expectedGrid')} differs from the window slots {slots}")
        require(event.get("realPublished") == stored,
                f"{timeframe} LTI_INPUT realPublished {event.get('realPublished')} differs from stored bars {stored}")
        require(event.get("restoredBars") == restored,
                f"{timeframe} LTI_INPUT restoredBars {event.get('restoredBars')} differs from grid-stored {restored}; "
                "published/restored/grid stay distinct — a filled grid is not zero restoration by formula")
        require(int(event.get("emptyConsecutiveMax", 0)) == -1
                and float(event.get("emptyFraction", 1)) <= 0.02,
                f"{timeframe} LTI_INPUT must keep the seconds source policy (max_empty_bars_consecutive=-1, <=2%)")
        require(isinstance(event.get("loadSeconds"), (int, float)) and event["loadSeconds"] >= 0,
                f"{timeframe} LTI_INPUT must measure load/preparation outside every compute timer")
        require(event.get("sha256") == proofs[timeframe]["streamSha256"],
                f"{timeframe} LTI_INPUT digest differs from the stored six decoded fields "
                "(§3.5: field-major time,open,high,low,close,volume over the window in day order)")
        if stored:
            require(ms_from_utc(event["firstUtc"]) == proofs[timeframe]["firstMs"]
                    and ms_from_utc(event["lastUtc"]) == proofs[timeframe]["lastMs"],
                    f"{timeframe} LTI_INPUT first/last UTC differ from the stored timestamps")
        proofs[timeframe]["slots"] = slots
        proofs[timeframe]["restored"] = restored
    seconds, minutes, hours = proofs["1s"], proofs["1m"], proofs["1h"]
    counts = summary["counts"]
    measured_slots = measured_days * bars_per_day(1000)
    require(counts["measured"] == measured_slots,
            "LTI_SUMMARY measured count differs from the recomputed measured-day grid")
    require(counts["grid"] == seconds["slots"], "LTI_SUMMARY grid differs from the recomputed window grid")
    require(counts["realPublished"] == seconds["bars"],
            f"LTI_SUMMARY realPublished {counts['realPublished']} differs from stored 1s bars {seconds['bars']}")
    require(counts["restored"] == seconds["restored"],
            f"LTI_SUMMARY restored {counts['restored']} differs from grid-minus-stored {seconds['restored']}")
    require(counts["realPublished"] + counts["restored"] == counts["grid"],
            "published + restored must equal the loaded grid")
    require(counts["expectedGrid"] == measured_slots or counts["expectedGrid"] == seconds["slots"],
            "LTI_SUMMARY expectedGrid must be the run grid (measured window or loaded window)")
    if bench["profile"] == "annual":
        require(counts["expectedGrid"] == GRID_BARS and seconds["slots"] == GRID_BARS,
                "annual expected/loaded grid must be 31,536,000 one-second bars")
        require(utc(bench["warmupStart"]).date() == dt.date(2021, 1, 1)
                and utc(bench["end"]).date() == dt.date(2021, 12, 31),
                "annual main must cover the full 2021 calendar year")
        require(abs(minutes["bars"] - ANNUAL_MINUTES) <= ANNUAL_MINUTES * 0.02
                and abs(hours["bars"] - ANNUAL_HOURS) <= ANNUAL_HOURS * 0.02,
                f"stored 1m/1h bars {minutes['bars']}/{hours['bars']} do not match the annual volumes")
    else:
        require(total_days <= SMALL_MAX_DAYS, f"small profile window must stay <= {SMALL_MAX_DAYS} days")
        require(seconds["slots"] < GRID_BARS, "small must never claim the annual grid")
    return {"proofs": proofs, "measuredBars": measured_slots}


def check_summary(summary, bench, rows_all_ok, rows_total):
    require(summary["profile"] == bench["profile"], "LTI_SUMMARY profile differs from LTI_BENCH")
    require(summary.get("rowsTotal") == rows_total,
            f"LTI_SUMMARY rowsTotal {summary.get('rowsTotal')} differs from the dynamic catalogue {rows_total}")
    require(summary.get("rowsOk") <= summary.get("rowsTotal", -1), "rowsOk exceeds rowsTotal")
    require(summary.get("namespaceRetained") == [],
            "kernel globals/Out still retain arrays — the DB-03 no-retention requirement failed")
    require(bool(summary.get("lifetimeOk")) and bool(summary.get("exceptionCleanupOk")),
            "the lifetime/exception controls inside the notebook must have passed")
    status = summary.get("status")
    require(status in {"COMPLETE", "FAILED"}, "LTI_SUMMARY status must be COMPLETE or FAILED")
    require(status != "COMPLETE" or (rows_all_ok and summary.get("mainOk") and summary.get("highOk")),
            "COMPLETE requires every catalogue row OK (DB-02: a whole-run success needs all rows)")


# ---------------------------------------------------------------------------
# Readback / cleanup witnesses
# ---------------------------------------------------------------------------

def check_readback(case, run, proofs, kernel, parent):
    record = read_json(artifact(case, run["readback"], "readback"))
    require(record["pid"] not in {kernel["pid"], parent["pid"]},
            "readback must run in a new process after the benchmark kernel")
    require(record.get("kernelGone") is True and record.get("parentGone") is True,
            "readback must observe that both kernel and parent have exited")
    require("ro" in str(record.get("mode", "")), "readback must use a read-only SQLite mode")
    require(str(record.get("integrity", record.get("sqliteIntegrity"))) == "ok",
            "readback must report SQLite integrity ok")
    require(record.get("sqliteSha256") == run["sqlite"]["sha256"]
            == file_digest(inside(case, run["sqlite"])),
            "readback observed a different SQLite file than the retained artifact")
    require(utc(record["startedUtc"]) >= utc(parent["endedUtc"]),
            "readback started before the benchmark parent had exited")
    expected_per_day = {}
    for proof in proofs.values():
        expected_per_day.update(proof["perDay"])
    stored = record.get("perDay")
    if stored is not None:
        require(stored == expected_per_day, "readback per-day digests differ from the checker's own decode")
    groups = record.get("groups") or {}
    for timeframe, tf_ms in (("1s", 1000), ("1m", 60_000), ("1h", 3_600_000)):
        group = groups.get(str(tf_ms))
        if group is not None:
            require(group.get("sha256") == proofs[timeframe]["streamSha256"],
                    f"readback {timeframe} group digest differs from the checker's recomputed input digest")


def check_cleanup(case, run, parent):
    record = read_json(artifact(case, run["postCleanup"], "post-cleanup"))
    require(record.get("sqliteSha256") == run["sqlite"]["sha256"],
            "cleanup changed or misidentified the retained SQLite file")
    require(str(record.get("integrity", record.get("sqliteIntegrity"))) == "ok",
            "post-cleanup must report SQLite integrity ok")
    require(record.get("retainedUnchanged") is True, "post-cleanup must confirm retained data is unchanged")
    require(record.get("liveSessions") == [], "post-cleanup left live sessions of its own run")
    require(file_digest(inside(case, run["sqlite"])) == run["sqlite"]["sha256"],
            "retained SQLite digest changed after cleanup")
    require(utc(record["startedUtc"]) >= utc(parent["endedUtc"]),
            "post-cleanup started before the benchmark parent had exited")


# ---------------------------------------------------------------------------
# Install identity
# ---------------------------------------------------------------------------

def check_install(case, run, files, expected_catalogue):
    install = read_json(artifact(case, run["install"], "install"))
    mode = run["mode"]
    require(install.get("mode") == mode, "install record mode differs from the run")
    require(install.get("packageFiles") == files,
            "the installed package tree differs from the computational source commit")
    require(install.get("indicatorsList") and set(install["indicatorsList"]) == expected_catalogue,
            "the installed catalogue differs from the current source")
    require(install.get("ltiVersion") and str(install.get("ltiFile", "")).endswith(f"{PACKAGE}/__init__.py"),
            "install record misses the loaded version or lti.__file__")
    require(install.get("kernelspec") == "python3", "runs must use the standard python3 kernel")
    if mode == "wheel":
        require(SHA_RE.fullmatch(str(install.get("wheelSha256", ""))),
                "wheel runs must record the wheel archive sha256")
    if mode == "editable":
        require(re.fullmatch(r"[a-f0-9]{40}", str(install.get("editableSourceCommit", ""))),
                "editable runs must record the exported source commit they were installed from")
    return install


# ---------------------------------------------------------------------------
# Profile delta (small copies differ in exactly one declared line, API.md §7)
# ---------------------------------------------------------------------------

def check_profile_delta(run, input_notebook, blob_notebook):
    delta = run.get("profileDelta")
    require(delta and delta.get("kind") == "profile", "small runs need exactly one declared profile delta")
    before_cells, after_cells = code_cells(blob_notebook), code_cells(input_notebook)
    require(len(before_cells) == len(after_cells), "small profile changed the notebook structure")
    changed = [(index, source(before), source(after))
               for index, (before, after) in enumerate(zip(before_cells, after_cells))
               if source(before) != source(after)]
    require(len(changed) == 1, "small profile must differ from the published notebook in exactly one code cell")
    index, before_text, after_text = changed[0]
    before_lines, after_lines = before_text.splitlines(), after_text.splitlines()
    require(len(before_lines) == len(after_lines)
            and sum(1 for a, b in zip(before_lines, after_lines) if a != b) == 1,
            "the declared profile delta must touch exactly one line")
    require(delta["cellIndex"] == index and delta["before"] == before_text and delta["after"] == after_text
            and digest(before_text.encode()) == delta["beforeSha256"]
            and digest(after_text.encode()) == delta["afterSha256"],
            "the declared profile delta does not describe the only real change")
    require(notebook_kernelspec_meta(input_notebook) == notebook_kernelspec_meta(blob_notebook),
            "small copy changed notebook metadata")
    require(notebook_prose(input_notebook) == notebook_prose(blob_notebook),
            "small copy changed prose beyond the profile line")


def notebook_kernelspec_meta(notebook):
    metadata = dict(notebook["metadata"])
    metadata.pop("language_info", None)
    return metadata


# ---------------------------------------------------------------------------
# Whole-run verification
# ---------------------------------------------------------------------------

def verify_run(root, run, head, expected_catalogue, require_current):
    require(run["profile"] in MODES and run["mode"] in MODES[run["profile"]], "unknown profile/mode")
    case = inside(root, run["case"])
    require(case.is_dir(), f"missing case directory: {case}")
    input_path = artifact(case, run["input"], "input notebook")
    output_path = artifact(case, run["output"], "output notebook")
    stdout_path = artifact(case, run["stdout"], "stdout capture")

    blob, blob_notebook, files = source_binding(run, head, require_current)
    input_notebook = json.loads(input_path.read_bytes(), object_pairs_hook=unique_object)
    output_bytes = output_path.read_bytes()
    output_notebook = json.loads(output_bytes, object_pairs_hook=unique_object)

    notebook_kernelspec(input_notebook)
    notebook_kernelspec(output_notebook)
    inspect_notebook_code(input_notebook)
    if run["profile"] == "annual":
        require(run.get("profileDelta") is None, "annual main must execute the exact published notebook")
        require(input_path.read_bytes() == blob, "annual input is not the exact pre-execution Git blob")
        if require_current:
            require(output_bytes == (ROOT / NOTEBOOK).read_bytes(),
                    "annual main output differs from the published notebook (HEAD/working tree)")
    else:
        check_profile_delta(run, input_notebook, blob_notebook)

    require(code_cells_sha256(output_notebook) == code_cells_sha256(input_notebook),
            "executed notebook code changed from the input")
    check_executed(output_notebook)

    # The stdout capture must mirror the executed outputs event lines exactly.
    stdout_capture = stdout_path.read_bytes().decode(errors="replace")
    for prefix in ("LTI_BENCH ", "LTI_INPUT ", "LTI_ROW ", "LTI_SUMMARY "):
        require(event_lines(output_notebook, prefix)
                == [line for line in stdout_capture.splitlines() if line.startswith(prefix)],
                f"{prefix.strip()} lines differ between the executed notebook and the stdout capture")

    run_record = read_json(artifact(case, run["run"], "run.json"))
    require(run_record["runId"] == run["runId"] and run_record["profile"] == run["profile"]
            and run_record["mode"] == run["mode"]
            and run_record["executionCommit"] == run["sourceCommit"],
            "run.json identity differs from the manifest run")
    parent, kernel = run_record["parent"], run_record["kernel"]
    check_process(parent, "execution parent")
    check_process(kernel, "kernel", parent_pid=parent["pid"])
    require(kernel.get("exited") is True, "kernel did not report a clean exit")
    require(parent["bootId"] == kernel["bootId"], "kernel observed on a different boot than the parent")

    hardware_capture = read_json(artifact(case, run["hardware"], "hardware capture"))
    install = check_install(case, run, files, expected_catalogue)
    peak_kib, memory_sources = check_kernel_memory(case, run["kernelMemory"], kernel)

    bench, inputs, rows, summary = parse_events(output_notebook)
    require(bench["runId"] == run["runId"], "the notebook runId differs from the manifest run identity")
    require(bench["profile"] == run["profile"], "LTI_BENCH profile differs from the manifest run")
    require(utc(kernel["startedUtc"]) <= utc(bench["runStartedUtc"]) <= utc(kernel["endedUtc"]),
            "LTI_BENCH was not emitted inside the recorded kernel lifetime")
    check_bench(bench, kernel, inputs)
    check_hardware(bench["hardware"], hardware_capture)
    require(str(bench.get("ltiFile")) == str(install["ltiFile"]),
            "the loaded lti.__file__ differs from the installed package under test")
    require(str(bench["database"]).endswith(Path(run["sqlite"]["path"]).name),
            "the LTI_BENCH database path is not the retained pool database")
    require(int(inputs["1s"]["sqlite"]["sizeBytes"]) == inside(case, run["sqlite"]).stat().st_size,
            "the LTI_INPUT sqlite sizeBytes differ from the retained database")

    sqlite_path = artifact(case, run["sqlite"], "retained SQLite")
    connection = sqlite3.connect(sqlite_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        timeframes = [int(row[0]) for row in connection.execute(
            "SELECT DISTINCT timeframe FROM quotes WHERE source=? AND symbol=?",
            (run["sqlite"]["source"], str(run["sqlite"]["symbol"]).lower()))]
    finally:
        connection.close()
    days_by_tf = {}
    for timeframe_ms in timeframes:
        record = dict(run["sqlite"], timeframeMs=timeframe_ms)
        days_by_tf[timeframe_ms] = quotes_days(case, record, f"retained {timeframe_ms}ms SQLite")
    result = check_sqlite_inputs(case, run, bench, inputs, summary, days_by_tf)
    measured_bars = result["measuredBars"]
    proofs = result["proofs"]
    rows_all_ok = row_rules(rows, bench, measured_bars, expected_catalogue)
    measured_hourly = (measured_bars // 86_400) * 24
    for row in rows:
        if row["group"] == "1h":
            require(row["minuteInputs"] == inputs["1m"]["bars"] == proofs["1m"]["slots"],
                    f"1h row {row['name']} minuteInputs differ from the loaded 1m store")
            require(measured_hourly is not None and row["hourOutputs"] == row["rows"] == measured_hourly,
                    f"1h row {row['name']} hourOutputs differ from the measured 1h grid")
        else:
            require(0 < row["rows"] <= proofs["1s"]["bars"] + proofs["1s"]["restored"],
                    f"row {row['name']} claims {row['rows']} bars beyond the run timeline")
    check_summary(summary, bench, rows_all_ok, len(expected_catalogue))

    peak_mib = peak_kib / 1024.0
    for row in rows:
        if row.get("peakRssMb") is not None:
            require(row["peakRssMb"] <= peak_mib * 1.05 + 16,
                    f"row {row['name']} peak MB are not explained by this kernel's own peak RSS (foreign receipt?)")
    if summary.get("peakRssMb") is not None:
        require(summary["peakRssMb"] <= peak_mib * 1.05 + 16,
                "the summary's final peak RSS is not explained by this kernel's own samples")

    check_readback(case, run, proofs, kernel, parent)
    check_cleanup(case, run, parent)

    require(utc(parent["startedUtc"]) <= utc(kernel["startedUtc"]) <= utc(kernel["endedUtc"])
            <= utc(parent["endedUtc"]), "kernel/parent chronology is impossible")
    return {"bootId": kernel["bootId"], "parentStart": utc(parent["startedUtc"]), "profile": run["profile"],
            "mode": run["mode"], "runId": run["runId"], "peakKiB": peak_kib,
            "memorySources": memory_sources, "decodePath": LZ4_PATH}


def verify(root, require_current):
    manifest_path = root / "manifest.json"
    require(manifest_path.is_file(),
            "evidence bundle has no manifest.json (nothing published yet — the annual main is NOTRUN)")
    manifest = read_json(manifest_path)
    require(type(manifest["schemaVersion"]) is int and manifest["schemaVersion"] == 2
            and manifest["taskId"] == "TASK-061" and manifest["contractSha256"] == CONTRACT
            and manifest["executedModel"] is None, "foreign task, schema or unattested executedModel")
    runs = manifest["runs"]
    require(bool(runs) and len({run["runId"] for run in runs}) == len(runs), "duplicate run ids")
    require(len({inside(root, run["case"]).resolve() for run in runs}) == len(runs),
            "each run requires its own case directory")
    matrix = {(run["profile"], run["mode"]) for run in runs}
    require({("small", "wheel"), ("small", "editable")} <= matrix,
            "small portability evidence (wheel + editable) is missing")
    require(sum(1 for run in runs if run["profile"] == "annual") == 1,
            "exactly one annual main run is required; small never replaces it (annual main NOTRUN means RED)")
    head = git("rev-parse", "HEAD").decode().strip()
    expected_catalogue = catalogue(head)
    require(bool(expected_catalogue), "catalogue is empty at HEAD")
    observations = []
    for run in runs:
        try:
            observations.append(verify_run(root, run, head, expected_catalogue, require_current))
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError,
                SyntaxError, IndexError, AttributeError, StopIteration) as error:
            raise InvalidEvidence(f"{run['profile']}/{run['mode']}: {error}") from error
    require(len({obs["bootId"] for obs in observations}) == 1, "runs were observed on different boot ids")
    annual = next(obs for obs in observations if obs["profile"] == "annual")
    small_start = max(obs["parentStart"] for obs in observations if obs["profile"] != "annual")
    require(annual["parentStart"] > small_start, "the annual main must have run after the small portability checks")
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify")
    check.add_argument("--evidence", required=True, type=Path)
    check.add_argument("--require-current-source", action="store_true",
                       help="bind all runs to HEAD, the published notebook and working sources")
    args = parser.parse_args()
    try:
        observations = verify(args.evidence.resolve(), args.require_current_source)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError,
            IndexError, AttributeError) as error:
        print(f"FAIL TASK-061 demo benchmark: {error}", file=sys.stderr)
        return 1
    decode_paths = sorted({obs["decodePath"] for obs in observations})
    print("PASS TASK-061 demo benchmark: small portability and the annual main match the current source "
          f"({len(observations)} runs; sqlite lz4 decode via {', '.join(decode_paths)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
