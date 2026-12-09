"""Read-only verifier for TASK-061 demo benchmark evidence (schema v3, small only).

Validates the evidence bundle documented in ``docs/testing/demo-benchmark.md``:
the complete ``small`` portability matrix (wheel + editable) of ``benchmarks.ipynb``
against real saved Binance quotes, plus a *static* readiness check of the annual
demonstration configuration.  The annual main is NOT run here by the user's latest
instruction ("Давай ограничимся малым прогоном. Большой я сделаю на хосте."), so
its absence is never a failure, and it is never substituted by a small run.

The verifier never launches kernels, never downloads, never installs and never
deletes: it reads local files, Git objects and the retained LTI SQLite strictly
read-only, with the standard library only (``lz4`` merely accelerates the
embedded frame decoder and is never required).

Schema v3 answers the DB-06/DB-07 findings of the independent reviews:

* every ``LTI_INPUT`` series is verified against **its own** window — the hourly
  group legitimately spans the measured day while the minute warmup series spans
  the whole pool window — and retained quote days outside a verified window are
  tolerated instead of demanded to be empty;
* an **observed** gap (``emptyConsecutiveMax``) is never confused with the
  seconds **source policy** (``max_empty_bars_consecutive=-1``): real, missing
  and restored bars are re-derived from stored *values* (NaN or zero close), and
  the raw stored digest and the library-restored digest stay separate;
* the bundle must report ``COMPLETE`` with every catalogue row OK — ``FAILED``,
  row errors and skipped rows are rejected — and the readback must actually
  carry the six-field per-day and per-group digests plus canonical path, device
  and inode matching the retained file, the kernel's own open fd and both
  independent readers (a basename comparison proves nothing);
* a small copy's profile delta is accepted only when it replaces exactly the
  ``profile`` selector line and nothing else;
* the read-only CLI needs no annual manifest, run or database, still rejects a
  small bundle presented as annual, and re-derives the annual 2021/1s/31 536 000
  expectations statically from the published notebook;
* Hardware may not present a known virtual block device as a physical SSD/HDD,
  RAM capacity may not leak into the header, and no OS source is mandatory.

``--require-current-source`` additionally binds every run to HEAD, the published
notebook and the working-tree sources.
"""
from __future__ import annotations

import argparse
import ast
import bisect
import bz2
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import sys
import zlib

ROOT = Path(__file__).resolve().parents[2]
BASE = "f8dff31aa675384888fd260bbf4df9f33f8f39f0"
CONTRACT = "fd5af98b85a29de6d84bf7a8e01aa9c73759b58ab9078825a95d021c033bd1c1"
SPECIFICATION_COMMIT = "497ea90fa036754e2b91dcec90b6d22a06ced5bc"
NOTEBOOK = "benchmarks.ipynb"
PACKAGE = "live_trading_indicators"
PACKAGE_PATH = f"src/{PACKAGE}"
GRID_BARS = 31_536_000          # 2021 one-second timeline (non-leap year)
ANNUAL_START, ANNUAL_END = dt.date(2021, 1, 1), dt.date(2021, 12, 31)
SMALL_MAX_DAYS = 7
FIELDS = ("time", "open", "high", "low", "close", "volume")
FILLABLE_FIELDS = ("open", "high", "low", "close")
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
EVENT_CONTRACT = re.compile(r"^TASK-061(?:-FIX\d+)?-v\d+$")
PROFILE_SELECTOR = re.compile(r"^(\s*)profile\s*=\s*([\"'])(small|annual)\2\s*$")
CPU_SOURCES = {"/proc/cpuinfo", "platform.processor", "sysctl", "sysfs", "none",
               "user override", "declared"}
DECLARED_SOURCES = {"user override", "declared"}
STORAGE_TYPES = {"SSD", "HDD", "virtual", "unknown"}
KNOWN_STATUSES = {"autodetected", "detected", "unknown", "not reported", "not-reported",
                  "virtual", "permission-denied", "missing", "declared"}
# /sys/block names that are virtual by definition: virtio (vd*), Xen (xvd*),
# device-mapper, NBD, DRBD, loop.  Their `rotational` flag is not media evidence.
VIRTUAL_BLOCK_DEVICE = re.compile(r"^(?:x?vd[a-z]+|dm-\d+|nbd\d+|drbd\d*|loop\d+)$")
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
# The main quotation database must never be a benchmark evidence input: a run
# uses its own private copy and this verifier stays read-only everywhere.
PROTECTED_DATABASES = {"/home/t3agent/.local/share/live-trading-indicators/jupyter/data/quotation.db"}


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
DAY_MS = 86_400_000


def ms_from_utc(value):
    return int((utc(value) - EPOCH) // dt.timedelta(milliseconds=1))


def day_int(moment):
    return int(moment.timestamp()) // 86_400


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


def file_identity(path):
    stat = path.stat()
    return {"path": str(path.resolve()), "device": stat.st_dev, "inode": stat.st_ino,
            "sizeBytes": stat.st_size}


def same_identity(record, expected, label):
    """Bind a reported file to the bytes on disk by measurable identity.

    A basename alone proves nothing, so the device and inode must match the file the
    checker is reading.  The recorded path must also be the same path string the run
    and every independent reader reported to each other (a renamed or substituted
    file fails), while the directory prefix may differ when a bundle is relocated
    for verification: it is the identity triple that ties events, the kernel's own
    open file description and the readers to one physical database.
    """
    require(isinstance(record, dict), f"{label}: no file identity reported")
    for field in ("path", "device", "inode"):
        require(field in record, f"{label}: file identity misses {field}")
    require(Path(str(record["path"])).name == Path(expected["path"]).name
            and int(record["device"]) == expected["device"]
            and int(record["inode"]) == expected["inode"],
            f"{label}: identity {record.get('path')!r}/{record.get('device')}/{record.get('inode')} is not "
            f"the retained file {expected['path']}/{expected['device']}/{expected['inode']} "
            "(a matching basename alone proves nothing)")


def consistent_paths(records, label):
    """Every witness of one file must name the same path string."""
    paths = {str(record.get("path")) for record in records if isinstance(record, dict)}
    require(len(paths) == 1, f"{label}: the witnesses name different files: {sorted(paths)}")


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


def notebook_kernelspec_meta(notebook):
    metadata = dict(notebook["metadata"])
    metadata.pop("language_info", None)
    return metadata


def notebook_unexecuted(notebook):
    """The committed pre-execution source carries neither outputs nor counts."""
    for index, cell in enumerate(code_cells(notebook), 1):
        require(not cell.get("outputs"), f"pre-execution code cell {index} already carries outputs")
        require(cell.get("execution_count") is None,
                f"pre-execution code cell {index} carries execution_count {cell.get('execution_count')!r} "
                "(execution counts belong to a real run)")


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
    for token in ("LTI_BENCH", "LTI_INPUT", "LTI_ROW", "LTI_SUMMARY"):
        require(token in code, f"notebook source must emit the {token} event itself")
    return code


def declared_event_contract(code):
    """The event contract id the computational source itself prints."""
    ids = set(re.findall(r'contract\s*=\s*"(TASK-061[^"]*)"', code))
    require(len(ids) == 1, f"the notebook must declare exactly one event contract id, found {sorted(ids)}")
    declared = ids.pop()
    require(EVENT_CONTRACT.match(declared), f"unrecognised event contract id {declared!r}")
    return declared


def event_lines(notebook, prefix):
    return [line for cell in code_cells(notebook) for out in cell["outputs"] if out["output_type"] == "stream"
            for line in text_field(out["text"]).splitlines() if line.startswith(prefix)]


def events(notebook, prefix):
    return [json.loads(line.removeprefix(prefix), object_pairs_hook=unique_object)
            for line in event_lines(notebook, prefix)]


def parse_events(output_notebook, expected_contract):
    """Split the four contract event families and bind them to one execution."""
    benches = events(output_notebook, "LTI_BENCH ")
    inputs = events(output_notebook, "LTI_INPUT ")
    rows = events(output_notebook, "LTI_ROW ")
    summaries = events(output_notebook, "LTI_SUMMARY ")
    require(len(benches) == 1, "expected exactly one LTI_BENCH event")
    require(len(summaries) == 1, "expected exactly one LTI_SUMMARY event")
    bench = benches[0]
    require(bench.get("contract") == expected_contract,
            f"LTI_BENCH contract id must be the id the source prints ({expected_contract}), "
            f"got {bench.get('contract')!r}")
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

    ``sourceCommit``/``sourceTree`` is the pre-execution commit: its notebook blob
    is the executed input (no outputs); pyproject.toml, the package tree and the
    code-cell computation must be identical between it and HEAD (plus the working
    tree under ``--require-current-source``).  The published HEAD notebook may
    differ only by outputs/prose, so committing the source before the real run and
    publishing outputs afterwards is accepted, while any change of package sources
    or notebook code between those commits still fails.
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
    notebook_unexecuted(blob_notebook)
    require(git("show", f"{commit}:pyproject.toml") == git("show", f"{head}:pyproject.toml"),
            "build configuration changed between execution commit and HEAD")
    files = package_files(commit)
    require(bool(files) and package_files(head) == files,
            "package sources changed between the execution commit and HEAD")
    require(catalogue(commit) == catalogue(head), "catalogue differs between execution commit and HEAD")
    code_sha = code_cells_sha256(blob_notebook)
    require(code_sha == code_cells_sha256(head_notebook),
            "notebook code cells changed between the execution commit and HEAD "
            "(only outputs/prose publication is allowed)")
    require(run.get("codeCellsSha256") == code_sha,
            "the recorded codeCellsSha256 differs from the pre-execution notebook blob")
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
    require(((_xxh32(descriptor) >> 8) & 0xFF) == data[index], "lz4 frame: header checksum mismatch")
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
    return DAY_MS // timeframe_ms


def day_from_int(day_int):
    return dt.date(1970, 1, 1) + dt.timedelta(days=day_int)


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


def is_empty_close(value):
    """The library treats a NaN close and a stored zero close as an empty bar."""
    return value != value or value == 0.0


def open_read_only(path):
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def check_schema(connection, label):
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    require({"config", "quotes"} <= tables, f"{label}: retained SQLite lacks the LTI config/quotes tables")
    config = dict(connection.execute("SELECT name, value FROM config"))
    require(int(config.get("version", -1)) == 3, f"{label}: unexpected LTI database version {config.get('version')}")
    columns = [row[1] for row in connection.execute("PRAGMA table_info(quotes)")]
    require(columns == ["source", "symbol", "timeframe", "day", "compression_type", *FIELDS],
            f"{label}: quotes must use the LTI key+codec+six-blob layout, got {columns}")
    integrity, = connection.execute("PRAGMA integrity_check").fetchone()
    require(str(integrity) == "ok", f"{label}: SQLite integrity check reported {integrity!r}")


def quotes_days(root, record, label):
    """Enumerate one key's retained days (metadata only, no blob payloads)."""
    path = inside(root, record["path"])
    require(path.is_file() and path.suffix in {".db", ".sqlite3"}, f"{label}: SQLite path invalid: {path}")
    require(str(path.resolve()) not in PROTECTED_DATABASES,
            f"{label}: the main quotation database must never be a benchmark evidence input")
    connection = open_read_only(path)
    try:
        check_schema(connection, label)
        timeframe_ms = int(record["timeframeMs"])
        rows = connection.execute(
            "SELECT day, compression_type, length(time), length(open), length(high), length(low),"
            " length(close), length(volume) FROM quotes"
            " WHERE source = ? AND symbol = ? AND timeframe = ? ORDER BY day",
            (record["source"], str(record["symbol"]).lower(), timeframe_ms),
        ).fetchall()
        require(bool(rows), f"{label}: no retained {record['source']}/{record['symbol']} "
                            f"{timeframe_ms}ms rows in the retained database")
        days, previous_day = [], None
        for day, codec, *lengths in rows:
            label_day = f"{label}: {timeframe_ms}ms day {day} ({day_from_int(int(day))})"
            require(int(codec) in CODEC_NAMES, f"{label_day}: unsupported compression_type {codec!r}")
            require(int(codec) == expected_codec(timeframe_ms),
                    f"{label_day}: codec {CODEC_NAMES[int(codec)]} contradicts the LTI auto rule "
                    f"for a {timeframe_ms}ms timeframe ({CODEC_NAMES[expected_codec(timeframe_ms)]})")
            compressed = [length or 0 for length in lengths]
            require(len({length == 0 for length in compressed}) == 1,
                    f"{label_day}: six field blobs must be all empty or all present")
            require(previous_day is None or int(day) > previous_day, f"{label_day}: duplicate or unsorted day key")
            previous_day = int(day)
            days.append({"day": int(day), "codec": int(codec), "empty": compressed[0] == 0})
        return days
    finally:
        connection.close()


def window_selection(days, start_day, stop_day, label):
    """Select only the required key and window; retained extra days stay outside.

    Returns ``(days_inside_window, all_retained_days)``.  A retained day beyond the
    verified window is legitimate quote history, not a defect: it must neither be
    demanded to be empty nor be folded into the series digest.
    """
    inside_window = sorted((row for row in days if start_day <= row["day"] <= stop_day),
                           key=lambda row: row["day"])
    require([row["day"] for row in inside_window] == list(range(start_day, stop_day + 1)),
            f"{label}: days {list(range(start_day, stop_day + 1))} are not all retained inside the window "
            f"(retained: {[row['day'] for row in days]})")
    require(not any(row["empty"] for row in inside_window),
            f"{label}: the verified window contains empty-day markers")
    return inside_window, [row["day"] for row in days]


def stream_key_fields(root, record, days, label):
    """Field-major streaming verification of one (source, symbol, timeframe) window.

    Every blob is decoded exactly once per field and the §3.5 continuous six-field
    digest (time,open,high,low,close,volume over the window in day order) is
    reproduced with one running hash, so memory stays proportional to one day.
    The gap story is re-derived from stored *values*: a sparse LTI grid keeps the
    full timestamp row with NaN (or zero) closes, so real, missing and restored
    bars are counted from closes and never inferred as ``grid - timestamps``.  Raw
    and library-restored digests are produced separately; restoration is the
    documented rule "a gap takes the previous valid close in open/high/low/close,
    volume stays as stored, a leading gap stays empty".
    """
    path = inside(root, record["path"])
    timeframe_ms = int(record["timeframeMs"])
    wanted = [row["day"] for row in days]
    codecs = {row["day"]: row["codec"] for row in days}

    def blob_of(field, day):
        connection = open_read_only(path)
        try:
            blob, = connection.execute(
                f"SELECT {field} FROM quotes WHERE source = ? AND symbol = ? AND timeframe = ? AND day = ?",
                (record["source"], str(record["symbol"]).lower(), timeframe_ms, day)).fetchone()
            return decode_blob(codecs[day], blob, f"{label}: day {day} field {field}")
        finally:
            connection.close()

    # Phase 1 — gaps from stored closes (window offsets, cross-day runs included).
    runs: list[list] = []            # [start, stop) window offsets + fill bytes
    slots = missing = 0
    for day in wanted:
        data = blob_of("close", day)
        require(len(data) % ELEMENT_BYTES == 0, f"{label}: day {day} close length is not element-aligned")
        bars = len(data) // ELEMENT_BYTES
        for offset, value in enumerate(struct.unpack(f"<{bars}d", data)):
            if is_empty_close(value):
                missing += 1
                if runs and runs[-1][1] == slots + offset:
                    runs[-1][1] = slots + offset + 1
                else:
                    fill = (data[(offset - 1) * ELEMENT_BYTES:offset * ELEMENT_BYTES]
                            if offset else None)      # a leading gap has no previous close
                    runs.append([slots + offset, slots + offset + 1, fill])
        slots += bars
    # Phase 2 — the six-field stream digest, grid continuity and per-day digests.
    stream = hashlib.sha256()
    per_day: dict[str, dict] = {}
    bars_by_day: dict[int, int] = {}
    first_ms = last_ms = None
    for field in FIELDS:  # whitelist: the six fixed column names
        previous_last = None
        for day in wanted:
            label_day = f"{label}: {timeframe_ms}ms day {day} ({day_from_int(day)})"
            data = blob_of(field, day)
            require(len(data) % ELEMENT_BYTES == 0, f"{label_day} field {field}: non-aligned length")
            bars = len(data) // ELEMENT_BYTES
            require(bars <= bars_per_day(timeframe_ms),
                    f"{label_day}: {bars} bars exceed one day of {timeframe_ms}ms slots")
            entry = per_day.setdefault(f"{timeframe_ms}/{day}",
                                       {"codec": codecs[day], "bars": bars, "fieldSha256": {}})
            require(entry["bars"] == bars, f"{label_day} field {field}: day shape differs between fields")
            if field == "time":
                day_first, day_last = time_grid_check(data, timeframe_ms, label_day)
                require(day_first // DAY_MS == day == day_last // DAY_MS,
                        f"{label_day}: timestamps escape the day key")
                if last_ms is not None:
                    require(day_first - last_ms == timeframe_ms,
                            f"{label_day}: the window grid is not continuous across the day boundary")
                first_ms = day_first if first_ms is None else first_ms
                last_ms = day_last
                bars_by_day[day] = bars
            else:
                require(bars_by_day.get(day) == bars,
                        f"{label_day} field {field}: {bars} bars disagree with the time field "
                        f"{bars_by_day.get(day)}")
            entry["fieldSha256"][field] = digest(data)
            stream.update(data)
    real = slots - missing
    longest = max((stop - start for start, stop, _ in runs), default=0)
    filled = filled_stream_digest(path, record, wanted, codecs, runs, stream.hexdigest(), label)
    return {"streamSha256": stream.hexdigest(), "filledSha256": filled, "bars": slots,
            "real": real, "missing": missing, "restored": missing,
            "longestMissingRun": longest, "emptyFraction": (missing / slots) if slots else 0.0,
            "gapRuns": len(runs), "firstMs": first_ms, "lastMs": last_ms,
            "perDay": per_day, "days": wanted}


def filled_stream_digest(path, record, days, codecs, runs, raw_digest, label):
    """Digest of the six fields as the library hands them to an indicator.

    ``runs`` are window offsets of empty bars collected from stored closes; each
    one takes the previous valid close in open/high/low/close, volume stays as
    stored, and a leading gap (no previous close inside the window) stays empty.
    With no restorable gap this is exactly the stored digest — the library's own
    restoration is a no-op then — otherwise it deliberately differs from it.
    """
    if not any(fill is not None for _, _, fill in runs):
        return raw_digest
    day_start = {}
    cursor = 0
    connection = open_read_only(path)
    try:
        for day in days:
            blob, = connection.execute(
                "SELECT time FROM quotes WHERE source = ? AND symbol = ? AND timeframe = ? AND day = ?",
                (record["source"], str(record["symbol"]).lower(), int(record["timeframeMs"]), day)).fetchone()
            day_start[day] = cursor
            cursor += len(decode_blob(codecs[day], blob, f"{label}: day {day} time")) // ELEMENT_BYTES
        boundaries = sorted(day_start.items(), key=lambda item: item[1])
        starts = [value for _, value in boundaries]
        # window offset -> fill bytes (only restorable runs)
        fill_at = {}
        for start, stop, fill in runs:
            if fill is None:
                continue
            for position in range(start, stop):
                fill_at[position] = fill
        by_day: dict[int, list[tuple[int, bytes]]] = {}
        for position, fill in fill_at.items():
            index = bisect.bisect_right(starts, position) - 1
            day = boundaries[index][0]
            by_day.setdefault(day, []).append((position - starts[index], fill))
        filled = hashlib.sha256()
        base = 0
        for field in FIELDS:
            for day in days:
                blob, = connection.execute(
                    f"SELECT {field} FROM quotes WHERE source = ? AND symbol = ? AND timeframe = ? AND day = ?",
                    (record["source"], str(record["symbol"]).lower(), int(record["timeframeMs"]), day)).fetchone()
                data = decode_blob(codecs[day], blob, f"{label}: day {day} field {field}")
                bars = len(data) // ELEMENT_BYTES
                if field in FILLABLE_FIELDS and by_day.get(day):
                    view = bytearray(data)
                    for local, fill in by_day[day]:
                        view[local * ELEMENT_BYTES:(local + 1) * ELEMENT_BYTES] = fill
                    data = bytes(view)
                filled.update(data)
                base += bars
        return filled.hexdigest()
    finally:
        connection.close()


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
    # A virtual machine has no proof of physical media: neither the virtual device
    # name nor its `rotational` flag may be presented as SSD/HDD, and an unknown
    # virtualisation state may not be claimed as bare metal either.
    def virtualised(text):
        match = re.search(r"virtualized=([^,/\s]+)", str(text or ""))
        if not match:
            return False
        return match.group(1).strip().lower() not in {"no", "none", "unknown", ""}
    source_text = f"{storage.get('source') or ''} {capture.get('context') or ''}"
    device = (re.search(r"device=([A-Za-z0-9_.-]+)", source_text)
              or re.search(r"/sys/block/([A-Za-z0-9_.-]+)/queue/rotational", source_text))
    virtual_context = virtualised(capture.get("context")) or virtualised(storage.get("source"))
    virtual_device = bool(device and VIRTUAL_BLOCK_DEVICE.match(device.group(1)))
    if virtual_context or virtual_device:
        require(storage_type in {"virtual", "unknown"},
                f"storage on a virtual platform (source {storage.get('source')!r}) must stay "
                f"virtual/unknown; '{storage_type}' from a virtual device flag is not media evidence")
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
                f"{name}: hardware event value differs from the rendered capture")
        require(str(entry.get("source")) == str(captured.get("source")),
                f"{name}: hardware event source differs from the rendered capture")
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
    """The run's own kernel memory, bound to the recorded kernel identity.

    Every live sample must carry RSS fields.  A terminal observation of the same
    pid (zombie/died before reap) legitimately has no RSS lines in ``/proc`` and is
    accepted as a process trace, never as a memory measurement.
    """
    path = artifact(case, record, "kernel memory")
    samples, terminal, declared_peak, sources = [], 0, None, set()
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
        if sample.get("utc"):
            require(utc(kernel["startedUtc"]) <= utc(sample["utc"]) <= utc(kernel["endedUtc"]),
                    "memory sample outside the kernel lifetime")
        if not any(key in sample for key in ("VmHWMKiB", "peakRssKiB", "VmRSSKiB")):
            require(str(sample.get("state")) in {"Z", "X", "x"},
                    "memory sample carries no RSS fields and is not a terminal process observation")
            terminal += 1
            continue
        if "VmRSSKiB" in sample and "VmHWMKiB" in sample:
            require(sample["VmRSSKiB"] <= sample["VmHWMKiB"], "VmRSS exceeds its own VmHWM")
        if sample.get("peakRssKiB"):
            declared_peak = sample["peakRssKiB"]
        samples.append(sample)
    require(bool(samples), "kernel memory file has no RSS samples")
    peaks = [sample["VmHWMKiB"] for sample in samples if "VmHWMKiB" in sample]
    if peaks:
        peak = max(peaks)
        require(declared_peak is None or declared_peak == peak,
                "declared peak differs from the maximum observed VmHWM")
    else:
        peak = declared_peak
    require(type(peak) is int and peak > 0, "kernel peak RSS (KiB) must be observed and positive")
    return peak, sorted(sources), len(samples), terminal


# ---------------------------------------------------------------------------
# Event rules: windows (DB-04), rows (DB-02), bench/summary (DB-01/DB-04)
# ---------------------------------------------------------------------------

def check_bench(bench, kernel):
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
    # The seconds source *policy* is checked here and nowhere else: it is a
    # configuration statement, never an observation of gaps in a series.
    require(policy.get("restoreEmptyBars") is True and float(policy.get("maxEmptyBarsFraction", 1)) <= 0.02
            and int(policy.get("maxEmptyBarsConsecutive", 0)) == -1,
            "the printed seconds source policy must keep restore/<=2%/max_empty_bars_consecutive=-1")


def series_window(bench, timeframe, event):
    """Verify one series' own measurement window (DB-06 finding 1).

    The base one-second series defines the loaded profile window.  The minute
    warmup series and the hourly measurement series may legitimately start later
    — the notebook loads the hourly inputs for the measured day only — but every
    series must stay inside the profile window and end at the run's end.
    """
    warm = day_int(utc(bench["warmupStart"]))
    measure = day_int(utc(bench["measureStart"]))
    end = day_int(utc(bench["end"]))
    require(utc(event["windowStart"]) >= utc(bench["warmupStart"])
            and utc(event["windowEnd"]) == utc(bench["end"]),
            f"{timeframe} LTI_INPUT window {event.get('windowStart')}..{event.get('windowEnd')} is outside "
            f"the executed profile {bench['warmupStart']}..{bench['end']}")
    start = day_int(utc(event["windowStart"]))
    require(start <= measure,
            f"{timeframe} LTI_INPUT must start no later than the measured start {bench['measureStart']}")
    if timeframe == "1s":
        require(start == warm,
                f"the 1s base series must cover the whole profile window from {bench['warmupStart']}, "
                f"got {event['windowStart']}")
    days = end - start + 1
    require(days * bars_per_day(TF_MS[timeframe]) == int(event["expectedGrid"]),
            f"{timeframe} LTI_INPUT expectedGrid {event['expectedGrid']} is not the {days}-day "
            f"{timeframe} grid")
    return start, end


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
    """Recompute the whole input story per series from the stored rows (DB-04/DB-06)."""
    require(run["sqlite"]["source"] == "binance" and run["sqlite"]["symbol"] == bench["symbol"]
            and int(run["sqlite"]["timeframeMs"]) == TF_MS["1s"],
            "the retained SQLite key must be this run's Binance ETHUSDT 1s source")
    record = dict(run["sqlite"])
    proofs, windows = {}, {}
    for timeframe in ("1s", "1m", "1h"):
        windows[timeframe] = series_window(bench, timeframe, inputs[timeframe])
    require(windows["1s"][0] <= windows["1m"][0] <= windows["1h"][0]
            and windows["1s"][1] == windows["1m"][1] == windows["1h"][1],
            "series windows must nest: the 1h window inside the minute warmup window inside the 1s window "
            f"(got 1s {windows['1s']}, 1m {windows['1m']}, 1h {windows['1h']})")
    require(windows["1h"][1] - windows["1h"][0] + 1 <= window_days(bench["measureStart"], bench["end"]),
            "the hourly measurement window may not be wider than the measured window")
    for timeframe in ("1s", "1m", "1h"):
        timeframe_ms = TF_MS[timeframe]
        event = inputs[timeframe]
        require(timeframe_ms in days_by_tf, f"the retained database has no {timeframe} store")
        start_day, stop_day = windows[timeframe]
        retained = days_by_tf[timeframe_ms]
        inside_window, all_days = window_selection(retained, start_day, stop_day,
                                                   f"retained {timeframe} SQLite")
        proofs[timeframe] = stream_key_fields(case, dict(record, timeframeMs=timeframe_ms),
                                              inside_window, f"retained {timeframe} SQLite")
        proof = proofs[timeframe]
        slots = (stop_day - start_day + 1) * bars_per_day(timeframe_ms)
        require(proof["bars"] == slots,
                f"{timeframe} LTI_INPUT bars {event.get('bars')} and stored {proof['bars']} bars must both "
                f"equal the {slots}-bar grid of the series window")
        require(event.get("bars") == slots,
                f"{timeframe} LTI_INPUT bars {event.get('bars')} differ from its own window grid {slots}")
        require(event.get("digestFields") == list(FIELDS),
                f"{timeframe} LTI_INPUT digestFields must be the six stored columns in order")
        # Real, missing and restored are re-derived from stored values; the
        # observed longest gap stays separate from the source policy (§DB-06-2).
        require(event.get("realPublished") == proof["real"],
                f"{timeframe} LTI_INPUT realPublished {event.get('realPublished')} differs from "
                f"{proof['real']} stored bars with a real close ({proof['missing']} empty of {slots})")
        require(event.get("restoredBars") == proof["restored"],
                f"{timeframe} LTI_INPUT restoredBars {event.get('restoredBars')} differs from the "
                f"{proof['missing']} empty bars the library restores")
        require(int(event.get("emptyConsecutiveMax", -1)) == proof["longestMissingRun"],
                f"{timeframe} LTI_INPUT emptyConsecutiveMax {event.get('emptyConsecutiveMax')!r} is not the "
                f"observed longest gap {proof['longestMissingRun']} (the policy "
                f"max_empty_bars_consecutive=-1 is a different statement)")
        require(abs(float(event.get("emptyFraction", 1.0)) - proof["emptyFraction"]) <= 1e-12,
                f"{timeframe} LTI_INPUT emptyFraction {event.get('emptyFraction')} differs from the "
                f"recomputed {proof['emptyFraction']}")
        require(event.get("sha256") in (proof["streamSha256"], proof["filledSha256"]),
                f"{timeframe} LTI_INPUT digest matches neither the stored six fields "
                f"({proof['streamSha256']}) nor the library-restored series ({proof['filledSha256']})")
        proof["digestKind"] = "raw" if event["sha256"] == proof["streamSha256"] else "filled"
        require(isinstance(event.get("loadSeconds"), (int, float)) and event["loadSeconds"] >= 0,
                f"{timeframe} LTI_INPUT must measure load/preparation outside every compute timer")
        require(ms_from_utc(event["firstUtc"]) == proof["firstMs"]
                and ms_from_utc(event["lastUtc"]) == proof["lastMs"],
                f"{timeframe} LTI_INPUT first/last UTC differ from the stored timestamps")
        same_identity(event.get("sqlite"), file_identity(inside(case, run["sqlite"])),
                      f"{timeframe} LTI_INPUT sqlite")
        proof["window"] = [start_day, stop_day]
        proof["retainedDays"] = all_days
    seconds = proofs["1s"]
    counts = summary["counts"]
    measured_slots = window_days(bench["measureStart"], bench["end"]) * bars_per_day(TF_MS["1s"])
    require(counts["measured"] == measured_slots,
            "LTI_SUMMARY measured count differs from the recomputed measured-day grid")
    require(counts["grid"] == seconds["bars"], "LTI_SUMMARY grid differs from the recomputed window grid")
    require(counts["realPublished"] == seconds["real"],
            f"LTI_SUMMARY realPublished {counts['realPublished']} differs from stored 1s real bars {seconds['real']}")
    require(counts["restored"] == seconds["restored"],
            f"LTI_SUMMARY restored {counts['restored']} differs from the {seconds['restored']} empty bars "
            "recomputed from stored closes")
    require(counts["realPublished"] + counts["restored"] == counts["grid"],
            "published + restored must equal the loaded grid")
    require(counts["expectedGrid"] == measured_slots,
            f"LTI_SUMMARY expectedGrid {counts['expectedGrid']} must be the measured grid {measured_slots}")
    if bench["profile"] == "annual":
        require(counts["expectedGrid"] == GRID_BARS and seconds["bars"] == GRID_BARS,
                "annual main must cover the 31,536,000 one-second grid")
        require(utc(bench["warmupStart"]).date() == ANNUAL_START
                and utc(bench["end"]).date() == ANNUAL_END,
                "annual main must cover the full 2021 calendar year")
    else:
        require(window_days(bench["warmupStart"], bench["end"]) <= SMALL_MAX_DAYS,
                f"small profile window must stay <= {SMALL_MAX_DAYS} days")
        require(seconds["bars"] < GRID_BARS, "small must never claim the annual grid")
    return {"proofs": proofs, "measuredBars": measured_slots, "windows": windows}


def check_summary(summary, bench, rows_all_ok, rows_total):
    """A published PASS must be an honest complete run (DB-06 finding 4)."""
    require(summary["profile"] == bench["profile"], "LTI_SUMMARY profile differs from LTI_BENCH")
    status = summary.get("status")
    require(status == "COMPLETE",
            f"LTI_SUMMARY status {status!r} is not COMPLETE; FAILED/error/skip evidence never passes "
            "(a failed run stays an honest FAIL, it is not relabelled)")
    require(rows_all_ok, "LTI_SUMMARY is COMPLETE while at least one catalogue row failed (DB-02)")
    require(summary.get("mainOk") is True and summary.get("highOk") is True,
            "COMPLETE requires both the base seconds catalogue and the 1h group to succeed")
    require(summary.get("rowsTotal") == rows_total,
            f"LTI_SUMMARY rowsTotal {summary.get('rowsTotal')} differs from the dynamic catalogue {rows_total}")
    require(summary.get("rowsOk") == rows_total,
            f"LTI_SUMMARY rowsOk {summary.get('rowsOk')} differs from the dynamic catalogue {rows_total}")
    require(summary.get("namespaceRetained") == [],
            "kernel globals/Out still retain arrays — the DB-03 no-retention requirement failed")
    require(bool(summary.get("lifetimeOk")) and bool(summary.get("exceptionCleanupOk")),
            "the lifetime/exception controls inside the notebook must have passed")


# ---------------------------------------------------------------------------
# Readback / cleanup witnesses (DB-05/DB-06)
# ---------------------------------------------------------------------------

def check_readback(case, run, proofs, kernel, parent, identity, peak_kib, memory_samples):
    record = read_json(artifact(case, run["readback"], "readback"))
    require(record["pid"] not in {kernel["pid"], parent["pid"]},
            "readback must run in a new process after the benchmark kernel")
    require(record.get("kernelGone") is True and record.get("parentGone") is True,
            "readback must observe that both kernel and parent have exited")
    require("ro" in str(record.get("mode", "")), "readback must use a read-only SQLite mode")
    require(str(record.get("integrity", record.get("sqliteIntegrity"))) == "ok",
            "readback must report SQLite integrity ok")
    same_identity(record, identity, "readback")
    require(record.get("sqliteSha256") == run["sqlite"]["sha256"] == identity_sha(case, run),
            "readback observed a different SQLite file than the retained artifact")
    require(utc(record["startedUtc"]) >= utc(parent["endedUtc"]),
            "readback started before the benchmark parent had exited")
    expected_per_day, expected_groups = {}, {}
    for timeframe, proof in proofs.items():
        expected_groups[str(TF_MS[timeframe])] = proof
        expected_per_day.update(proof["perDay"])
    stored_days = record.get("perDay")
    require(isinstance(stored_days, dict) and stored_days,
            "readback must carry the six-field per-day digests of every verified series window")
    require(set(stored_days) == set(expected_per_day),
            f"readback day digests cover {sorted(stored_days)}, expected {sorted(expected_per_day)}")
    for key, expected in expected_per_day.items():
        got = stored_days[key]
        require(got.get("bars") == expected["bars"] and got.get("codec") == expected["codec"],
                f"readback day {key} shape differs from the checker's own decode")
        require(got.get("fieldSha256") == expected["fieldSha256"],
                f"readback day {key} six-field digests differ from the checker's own decode")
    stored_groups = record.get("groups")
    require(isinstance(stored_groups, dict) and set(stored_groups) == set(expected_groups),
            f"readback group digests cover {sorted(stored_groups or {})}, expected {sorted(expected_groups)}")
    for key, proof in expected_groups.items():
        group = stored_groups[key]
        require(group.get("sha256") in (proof["streamSha256"], proof["filledSha256"]),
                f"readback group {key} digest matches neither the stored fields nor the restored series")
        require(group.get("bars") == proof["bars"], f"readback group {key} bars differ")
        if group.get("filledSha256") is not None:
            require(group["filledSha256"] == proof["filledSha256"],
                    f"readback group {key} restored digest differs from the checker's own re-derivation")
    require(record.get("maximumVmHWMKiB") == peak_kib,
            f"readback recomputed peak {record.get('maximumVmHWMKiB')} KiB differs from the run's own "
            f"observed maximum {peak_kib} KiB (foreign or edited memory receipt)")
    require(int(record.get("memorySamples") or 0) >= memory_samples,
            f"readback saw {record.get('memorySamples')} process observations, the run recorded at least "
            f"{memory_samples} RSS samples (the reader counts terminal trace lines too)")
    require(record.get("runId") == run["runId"] and record.get("profile") == run["profile"],
            "readback must name the same run and profile it reads back")
    require(str(record.get("network", "")).strip(), "readback must state how it excluded network access")
    require(record.get("databaseFd") is not None,
            "readback must witness the kernel's own open database file description")
    same_identity(record["databaseFd"], identity, "readback kernel database fd")
    return record


def identity_sha(case, run):
    return file_digest(inside(case, run["sqlite"]))


def check_cleanup(case, run, parent, identity, readback):
    record = read_json(artifact(case, run["postCleanup"], "post-cleanup"))
    require(record["pid"] not in {parent["pid"]} and record["pid"] != readback["pid"],
            "post-cleanup must be an independent reader, distinct from the run and from the readback")
    require(record.get("sqliteSha256") == run["sqlite"]["sha256"],
            "cleanup changed or misidentified the retained SQLite file")
    require(str(record.get("integrity", record.get("sqliteIntegrity"))) == "ok",
            "post-cleanup must report SQLite integrity ok")
    require(record.get("retainedUnchanged") is True, "post-cleanup must confirm retained data is unchanged")
    require(record.get("liveSessions") == [], "post-cleanup left live sessions of its own run")
    same_identity(record, identity, "post-cleanup")
    require(file_digest(inside(case, run["sqlite"])) == run["sqlite"]["sha256"],
            "retained SQLite digest changed after cleanup")
    require(utc(record["startedUtc"]) >= utc(parent["endedUtc"]),
            "post-cleanup started before the benchmark parent had exited")
    require(set(record.get("groups") or {}) == set(readback.get("groups") or {}),
            "post-cleanup series set differs from the readback")
    for key, group in (record.get("groups") or {}).items():
        require(group.get("sha256") == (readback["groups"][key] or {}).get("sha256"),
                f"post-cleanup {key} group digest differs from the readback (data changed?)")
    require(record.get("kernelGone") is True and record.get("parentGone") is True,
            "post-cleanup must also observe that kernel and parent have exited")
    require("ro" in str(record.get("mode", "")), "post-cleanup must use a read-only SQLite mode")
    return record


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
# Profile delta: exactly the selector line, nothing else (API.md §7)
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
    require(len(before_lines) == len(after_lines),
            "the declared profile delta must not add or remove lines")
    differing = [(position, before, after)
                 for position, (before, after) in enumerate(zip(before_lines, after_lines)) if before != after]
    require(len(differing) == 1, f"the declared profile delta must touch exactly one line, got {len(differing)}")
    position, before_line, after_line = differing[0]
    after_match = PROFILE_SELECTOR.match(after_line)
    before_match = PROFILE_SELECTOR.match(before_line)
    require(before_match and after_match,
            "the only changed line must be the profile selector, e.g. `profile = \"small\"`; "
            f"observed {before_line!r} -> {after_line!r} (extra statements, options or comments are rejected)")
    require(before_match.group(1) == after_match.group(1)
            and before_match.group(2) == after_match.group(2)
            and before_match.group(3) == "annual" and after_match.group(3) == "small",
            "the small copy must replace exactly the annual selector with the small selector")
    require(delta.get("cellIndex") == index and delta.get("before") == before_text
            and delta.get("after") == after_text
            and digest(before_text.encode()) == delta.get("beforeSha256")
            and digest(after_text.encode()) == delta.get("afterSha256"),
            "the declared profile delta does not describe the only real change")
    # the effective configuration must actually be the small profile
    effective = effective_profile(after_cells[index])
    require(effective == "small", f"the executed copy declares profile {effective!r}, not small")
    published = effective_profile(before_cells[index])
    require(published == "annual", f"the published notebook declares profile {published!r}, not annual")
    require(notebook_kernelspec_meta(input_notebook) == notebook_kernelspec_meta(blob_notebook),
            "small copy changed notebook metadata")
    require(notebook_prose(input_notebook) == notebook_prose(blob_notebook),
            "small copy changed prose beyond the profile line")


def effective_profile(cell):
    """Read the declared selector value from the AST, without executing it."""
    for node in ast.parse(source(cell)).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id == "profile":
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
    return None


# ---------------------------------------------------------------------------
# Annual demonstration readiness: static only, never executed here (DB-01)
# ---------------------------------------------------------------------------

def check_annual_readiness(head):
    """Static annual readiness of the published notebook (no annual manifest).

    Verifies from the Git blob of the published notebook: the annual profile is
    the effective default, its window is 2021-01-01..2021-12-31 UTC at 1s, the
    expected timeline grid is 31 536 000 bars, the catalogue is the dynamic
    ``lti.indicators_list()`` with the nine required argument sets, the two lower
    timeframes sit in a separate signed 1h group, and the published file carries
    no annual results (and never presents small outputs as annual).
    """
    notebook = json.loads(git("show", f"{head}:{NOTEBOOK}"), object_pairs_hook=unique_object)
    code = inspect_notebook_code(notebook)
    expected_contract = declared_event_contract(code)
    selector_cell = None
    for cell in code_cells(notebook):
        if effective_profile(cell) is not None:
            require(selector_cell is None, "more than one profile selector cell")
            selector_cell = cell
    require(selector_cell is not None, "the published notebook has no profile selector")
    require(effective_profile(selector_cell) == "annual",
            "the root benchmark must stay the annual demonstration profile")
    tree = ast.parse(source(selector_cell))
    profiles, options = {}, {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == "profiles":
                try:
                    profiles = {key.value: tuple(ast.literal_eval(value))
                                for key, value in zip(node.value.keys, node.value.values)}
                except (AttributeError, ValueError):
                    raise InvalidEvidence("the profiles table must be a literal mapping")
            if name == "options" and isinstance(node.value, ast.Dict):
                options = {key.value: value for key, value in zip(node.value.keys, node.value.values)
                           if isinstance(key, ast.Constant)}
    require({"annual", "small"} <= set(profiles), f"profiles table declares {sorted(profiles)}")
    warm, measure, end, timeframe = profiles["annual"]
    require((utc(warm).date(), utc(measure).date(), utc(end).date(), timeframe)
            == (ANNUAL_START, ANNUAL_START, ANNUAL_END, "1s"),
            f"the annual demonstration window must be 2021-01-01..2021-12-31 UTC at 1s, got {profiles['annual']}")
    expected_grid = window_days(warm, end) * bars_per_day(TF_MS["1s"])
    require(expected_grid == GRID_BARS,
            f"the annual expected timeline grid must be {GRID_BARS:,}, got {expected_grid:,}")
    small_warm, small_measure, small_end, small_tf = profiles["small"]
    require(utc(small_warm).date() <= utc(small_measure).date() and utc(small_end).date() <= utc(end).date()
            and window_days(small_warm, small_end) <= SMALL_MAX_DAYS and small_tf == "1s",
            f"the small verification profile must stay a bounded 1s window, got {profiles['small']}")
    for key in ("restore_empty_bars", "max_empty_bars_fraction", "max_empty_bars_consecutive"):
        require(key in options, f"the seconds source policy option {key} is missing")
    require(_constant(options["restore_empty_bars"]) is True
            and _number(options["max_empty_bars_consecutive"]) == -1
            and _number(options["max_empty_bars_fraction"]) is not None
            and _number(options["max_empty_bars_fraction"]) <= 0.02,
            "the published annual source policy must keep restore/<=2%/max_empty_bars_consecutive=-1")
    require(re.search(r"indicators_list\s*\(", code), "the catalogue must come from lti.indicators_list()")
    for name, args in REQUIRED_ARGS.items():
        for key, value in args.items():
            require(re.search(rf'"{name}"\s*:\s*\{{[^}}]*"{key}"\s*:\s*{value}\b', code)
                    or re.search(rf"'{name}'\s*:\s*{{[^}}]*'{key}'\s*:\s*{value}\b", code),
                    f"the benchmark-required argument {name}({key}={value}) is not declared in the source")
    require("timeframe_low" in code,
            "the lower-timeframe indicators (OHLCVM, VolumeClusters) must be discovered from the API and "
            "moved to the separate 1h group, not excluded")
    require('"1h"' in code or "'1h'" in code, "the separate hourly group is missing from the source")
    published = json.dumps(notebook)
    require(any(form in published for form in ("31 536 000", "31,536,000", "31536000", "31_536_000")),
            "the annual expected timeline grid (31 536 000 bars) must be stated by the notebook itself")
    require(GRID_BARS == window_days(ANNUAL_START.isoformat(), ANNUAL_END.isoformat()) * bars_per_day(1000),
            "the annual expectation constant itself is not a full 2021 one-second grid")
    # Honesty of the published file: it may carry no annual results, and small
    # outputs may never be published in it as annual ones.
    benches = events(notebook, "LTI_BENCH ")
    for event in benches:
        require(event.get("profile") == "annual",
                "the published root notebook carries a non-annual executed event: small outputs must "
                "never be published as the annual demonstration")
        require(event.get("contract") == expected_contract,
                "the published root notebook event contract differs from the source")
    for event in events(notebook, "LTI_SUMMARY "):
        require(event.get("profile") == "annual",
                "small summary outputs must not be published in the root annual notebook")
        require((event.get("counts") or {}).get("expectedGrid") in (GRID_BARS, None)
                and (event.get("counts") or {}).get("grid") in (GRID_BARS, None),
                "the root notebook may not publish a non-annual grid as the annual demonstration")
    if not benches:
        notebook_unexecuted(notebook)
    return {"expectedGrid": expected_grid, "window": [warm, measure, end], "timeframe": timeframe,
            "catalogue": len(catalogue(head)), "eventContract": expected_contract,
            "executedOutputsPresent": bool(benches)}


def _constant(node):
    return node.value if isinstance(node, ast.Constant) else None


def _number(node):
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
        return -node.operand.value
    return node.value if isinstance(node, ast.Constant) else None


# ---------------------------------------------------------------------------
# Whole-run verification
# ---------------------------------------------------------------------------

def verify_run(root, run, head, expected_catalogue, require_current, expected_contract):
    require(run["profile"] in MODES and run["mode"] in MODES[run["profile"]], "unknown profile/mode")
    case = inside(root, run["case"])
    require(case.is_dir(), f"missing case directory: {case}")
    input_path = artifact(case, run["input"], "input notebook")
    output_path = artifact(case, run["output"], "output notebook")
    stdout_path = artifact(case, run["stdout"], "stdout capture")

    blob, blob_notebook, files = source_binding(run, head, require_current)
    require(declared_event_contract(inspect_notebook_code(blob_notebook)) == expected_contract,
            "the execution's notebook source declares a different event contract than the published one")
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
    peak_kib, memory_sources, memory_samples, terminal_samples = check_kernel_memory(
        case, run["kernelMemory"], kernel)

    bench, inputs, rows, summary = parse_events(output_notebook, expected_contract)
    require(bench["runId"] == run["runId"], "the notebook runId differs from the manifest run identity")
    require(bench["profile"] == run["profile"], "LTI_BENCH profile differs from the manifest run")
    require(utc(kernel["startedUtc"]) <= utc(bench["runStartedUtc"]) <= utc(kernel["endedUtc"]),
            "LTI_BENCH was not emitted inside the recorded kernel lifetime")
    check_bench(bench, kernel)
    check_hardware(bench["hardware"], hardware_capture)
    require(str(bench.get("ltiFile")) == str(install["ltiFile"]),
            "the loaded lti.__file__ differs from the installed package under test")
    sqlite_path = artifact(case, run["sqlite"], "retained SQLite")
    identity = file_identity(sqlite_path)
    require(Path(str(bench.get("database"))).name == Path(identity["path"]).name,
            f"LTI_BENCH database {bench.get('database')!r} is not the retained pool database "
            f"{identity['path']}")
    require(int(inputs["1s"]["sqlite"]["sizeBytes"]) == identity["sizeBytes"],
            "the LTI_INPUT sqlite sizeBytes differ from the retained database")

    connection = open_read_only(sqlite_path)
    try:
        timeframes = [int(row[0]) for row in connection.execute(
            "SELECT DISTINCT timeframe FROM quotes WHERE source=? AND symbol=?",
            (run["sqlite"]["source"], str(run["sqlite"]["symbol"]).lower()))]
    finally:
        connection.close()
    days_by_tf = {}
    for timeframe_ms in timeframes:
        days_by_tf[timeframe_ms] = quotes_days(case, dict(run["sqlite"], timeframeMs=timeframe_ms),
                                               f"retained {timeframe_ms}ms SQLite")
    result = check_sqlite_inputs(case, run, bench, inputs, summary, days_by_tf)
    measured_bars, proofs, windows = result["measuredBars"], result["proofs"], result["windows"]
    rows_all_ok = row_rules(rows, bench, measured_bars, expected_catalogue)
    hour_grid = (windows["1h"][1] - windows["1h"][0] + 1) * bars_per_day(TF_MS["1h"])
    for row in rows:
        if row["group"] == "1h":
            require(row["minuteInputs"] == proofs["1m"]["bars"],
                    f"1h row {row['name']} minuteInputs differ from the loaded 1m series "
                    f"({proofs['1m']['bars']} bars over {windows['1m'][1] - windows['1m'][0] + 1} days)")
            require(row["hourOutputs"] == row["rows"] == proofs["1h"]["bars"] == hour_grid,
                    f"1h row {row['name']} hourOutputs differ from the measured 1h grid {hour_grid}")
        else:
            require(0 < row["rows"] <= proofs["1s"]["bars"],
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

    readback = check_readback(case, run, proofs, kernel, parent, identity, peak_kib, memory_samples)
    require(readback.get("rowsTotal") == len(expected_catalogue),
            f"readback saw {readback.get('rowsTotal')} catalogue rows, expected {len(expected_catalogue)}")
    require(readback.get("summaryStatus") == "COMPLETE",
            f"readback saw LTI_SUMMARY status {readback.get('summaryStatus')!r}")
    cleanup_record = check_cleanup(case, run, parent, identity, readback)
    consistent_paths([{"path": bench["database"]}]
                     + [inputs[timeframe]["sqlite"] for timeframe in TF_MS]
                     + [{"path": readback.get("path")}, readback.get("databaseFd") or {},
                        {"path": cleanup_record.get("path")}],
                     "retained pool database")

    require(utc(parent["startedUtc"]) <= utc(kernel["startedUtc"]) <= utc(kernel["endedUtc"])
            <= utc(parent["endedUtc"]), "kernel/parent chronology is impossible")
    return {"bootId": kernel["bootId"], "parentStart": utc(parent["startedUtc"]), "profile": run["profile"],
            "mode": run["mode"], "runId": run["runId"], "peakKiB": peak_kib,
            "memorySources": memory_sources, "memorySamples": memory_samples,
            "terminalObservations": terminal_samples, "decodePath": LZ4_PATH,
            "digestKinds": {tf: proof["digestKind"] for tf, proof in proofs.items()},
            "catalogue": len(expected_catalogue), "rowsOk": summary["rowsOk"]}


def verify(root, require_current):
    manifest_path = root / "manifest.json"
    require(manifest_path.is_file(), "evidence bundle has no manifest.json")
    manifest = read_json(manifest_path)
    require(type(manifest["schemaVersion"]) is int and manifest["schemaVersion"] == 3,
            f"expected evidence schema 3, got {manifest.get('schemaVersion')!r}")
    require(manifest["taskId"] == "TASK-061", "foreign task id in the evidence bundle")
    require(manifest["contractSha256"] == CONTRACT,
            "the bundle is bound to a different TASK-061 contract revision")
    require(manifest.get("executedModel") is None,
            "executedModel must stay null while no model attestation exists")
    runtime = manifest.get("runtime", {})
    require(runtime.get("mode") == "small-only" and runtime.get("annualExecutedHere") is False,
            "the bundle must declare the approved small-only runtime (annual never executed here)")
    require(runtime.get("annualStatus") == "NOTRUN" and str(runtime.get("annualReason", "")).strip(),
            "the bundle must record the annual main as NOTRUN with the user's directive")
    require(manifest.get("specificationCommit") in (None, SPECIFICATION_COMMIT),
            "the bundle cites a different approved specification revision")
    runs = manifest["runs"]
    require(bool(runs) and len({run["runId"] for run in runs}) == len(runs), "duplicate run ids")
    require(len({inside(root, run["case"]).resolve() for run in runs}) == len(runs),
            "each run requires its own case directory")
    matrix = {(run["profile"], run["mode"]) for run in runs}
    require({("small", "wheel"), ("small", "editable")} <= matrix,
            "small portability evidence (wheel + editable) is missing")
    require(not any(run["profile"] == "annual" for run in runs),
            "a bundle for the approved small-only runtime may not present an annual main: the annual "
            "demonstration is executed by the user on the host, and a small run relabelled as annual is "
            "never accepted (DB-06)")
    head = git("rev-parse", "HEAD").decode().strip()
    annual = check_annual_readiness(head)
    expected_contract = annual["eventContract"]
    expected_catalogue = catalogue(head)
    require(bool(expected_catalogue), "catalogue is empty at HEAD")
    require(annual["catalogue"] == len(expected_catalogue),
            "the annual readiness block disagrees with the current catalogue size")
    observations = []
    for run in runs:
        try:
            observations.append(verify_run(root, run, head, expected_catalogue, require_current,
                                           expected_contract))
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError,
                SyntaxError, IndexError, AttributeError, StopIteration) as error:
            raise InvalidEvidence(f"{run['profile']}/{run['mode']}: {error}") from error
    require(len({obs["bootId"] for obs in observations}) == 1, "runs were observed on different boot ids")
    small = [obs for obs in observations if obs["profile"] == "small"]
    require(len(small) >= 2, "the small matrix needs both the wheel and the editable run")
    require(sorted({obs["mode"] for obs in small}) == ["editable", "wheel"],
            "small portability requires exactly the wheel and editable installations")
    for obs in observations:
        require(obs["rowsOk"] == obs["catalogue"], "a run did not complete every catalogue row")
    return observations, annual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify")
    check.add_argument("--evidence", required=True, type=Path)
    check.add_argument("--require-current-source", action="store_true",
                       help="bind all runs to HEAD, the published notebook and working sources")
    args = parser.parse_args()
    try:
        observations, annual = verify(args.evidence.resolve(), args.require_current_source)
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, subprocess.SubprocessError,
            IndexError, AttributeError) as error:
        print(f"FAIL TASK-061 demo benchmark: {error}", file=sys.stderr)
        return 1
    decode_paths = sorted({obs["decodePath"] for obs in observations})
    modes = ", ".join(sorted(f"{obs['profile']}/{obs['mode']}" for obs in observations))
    print(f"PASS TASK-061 demo benchmark (small only): {len(observations)} runs ({modes}) match the "
          f"current source; whole catalogue {annual['catalogue']} rows, annual "
          f"{annual['window'][0]}..{annual['window'][2]} {annual['timeframe']} "
          f"expected grid {annual['expectedGrid']:,} verified statically and NOT RUN here "
          f"(sqlite lz4 decode via {', '.join(decode_paths)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
