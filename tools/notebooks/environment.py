"""Permanent Jupyter stand for LTI notebooks with one retained quotation database.

The stand lives outside any temporary checkout: a venv with JupyterLab, a non-editable LTI wheel,
project kernelspecs, a stand-scoped LTI home and a quotation database that cleanup never removes.
Installation belongs to `setup`; `verify` only reports readiness and records the simplified state.

Approved simplification of 2026-11-28: the database is created once and stays in the directory.
SQLite transactions are the only durability mechanism. This tool has no backup, restore, archive,
operation journal or recovery protocol; files that earlier revisions left on disk are kept as they
are and readiness never depends on them.
"""

import argparse
from contextlib import closing, contextmanager
from datetime import UTC, datetime
import fcntl
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib


SCHEMA_VERSION = 2
DAY = 86_400_000
FIELDS = ("time", "open", "high", "low", "close", "volume")
CADENCE_NAMES = {60_000: "1m", 300_000: "5m", 3_600_000: "1h", 86_400_000: "1d"}
CADENCE_MS = {name: cadence for cadence, name in CADENCE_NAMES.items()}
MAX_TAPE_DAYS = 31
PACKAGES = ("jupyterlab", "jupyter-server", "jupyter-client", "ipykernel", "nbclient", "nbconvert", "nbformat",
            "matplotlib-inline", "matplotlib", "numpy", "numba", "pandas", "pillow", "lz4",
            "live_trading_indicators")
LOCAL_SOURCE_NAME = "lti_stand_local"
KERNEL_STAND = "lti-notebooks"
KERNEL_SHOWCASE = "lti-showcase"
STAND_DISPLAY = "LTI notebooks (stand)"
SHOWCASE_DISPLAY = "LTI showcase (isolated)"
MAIN_DATABASE = "data/quotation.db"
MIN_PYTHON = (3, 11)
DATABASE_SIDECARS = ("-wal", "-shm", "-journal")
DIRECTORY_ROLES = {
    "venv": "venv", "wheels": "wheels", "jupyterData": "jupyter-data", "jupyterConfig": "jupyter-config",
    "kernels": "jupyter-data/kernels", "kernelHome": "home", "data": "data", "raw": "data/raw",
    "sources": "data/sources", "timeframeData": "data/timeframe_data", "results": "results", "logs": "logs",
    "runs": "runs", "inventory": "inventory",
}
REPO = Path(__file__).resolve().parents[2]


def utc_now():
    return datetime.now(UTC).isoformat()


def paths(root):
    root = Path(root).resolve()
    return {role: (root / relative if relative else root) for role, relative in DIRECTORY_ROLES.items()} | {
        "root": root, "python": root / "venv/bin/python", "registry": root / "environment.json",
        "lock": root / "stand.lock", "freeze": root / "requirements-lock.txt",
        "provenance": root / "wheels/provenance.json",
    }


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def digest(path):
    return sha256_file(path)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def read_json(path):
    return json.loads(Path(path).read_bytes())


def process_identity(pid=None):
    pid = os.getpid() if pid is None else pid
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
    return {"pid": pid, "session": int(stat[3]), "startTicks": int(stat[19]),
            "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}


def require_exited(process):
    try:
        current = process_identity(process["pid"])
    except FileNotFoundError:
        return
    if current == process:
        raise RuntimeError(f"Process still exists: {process}")


def require_session_exited(process):
    require_exited(process)
    if process["session"] != process["pid"]:
        return
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal() or not entry.is_dir():
            continue
        try:
            current = process_identity(int(entry.name))
        except (FileNotFoundError, ProcessLookupError):
            continue
        if current["bootId"] == process["bootId"] and current["session"] == process["session"]:
            raise RuntimeError(f"Process remains in session {process['session']}: {current['pid']}")


def block_network():
    def deny(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                     "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto"}:
            raise PermissionError(f"Network blocked for this role: {event}")

    sys.addaudithook(deny)
    try:
        socket.getaddrinfo("localhost", 80)
    except PermissionError:
        return
    raise RuntimeError("The network guard did not reject DNS")


@contextmanager
def stand_lock(root):
    """One simple writer lock. The flock lives as long as any process holds this open file descriptor.

    Commands pass the descriptor to the managed writer, so the lock keeps covering the real writer
    even after the manager process exits, and it is released automatically when the last holder dies.
    """
    lock = paths(root)["lock"]
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RuntimeError(f"The stand lock must be a regular file: {lock}")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            holder = handle.read().strip() or "unknown"
            raise RuntimeError(f"Another stand writer holds {lock} (recorded pid {holder})") from error
        try:
            os.ftruncate(fd, 0)
            handle.write(str(os.getpid()))
            handle.flush()
        except OSError as error:
            print(f"Could not record the stand lock holder: {error}", file=sys.stderr)
        yield handle


_STAND_LOCK_CONTEXTS = []


def hold_stand_lock_for_writer(root):
    """Return a descriptor that holds the stand lock for the lifetime of this process."""
    inherited = os.environ.get("LTI_STAND_LOCK_FD")
    if inherited is not None:
        fd = int(inherited)
        lock = paths(root)["lock"]
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or not os.path.samestat(os.fstat(fd), os.stat(lock)):
                raise RuntimeError(f"The inherited descriptor {fd} does not refer to {lock}")
            # fdinfo reports the flock on this open file description, including after the manager exits.
            info = Path(f"/proc/self/fdinfo/{fd}").read_text()
            if not re.search(r"^lock:\s+\d+: FLOCK\s+ADVISORY\s+WRITE\s", info, re.MULTILINE):
                raise RuntimeError(f"The inherited stand lock descriptor {fd} does not hold the flock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError(f"Invalid inherited stand lock descriptor {fd}: {error}") from error
        return fd
    context = stand_lock(root)
    handle = context.__enter__()
    # Keep the context alive: dropping its reference would close the descriptor and release the flock.
    _STAND_LOCK_CONTEXTS.append(context)
    return handle.fileno()


def stand_environment(root, runtime, checkout=None, library="installed", base=None):
    layout = paths(root)
    runtime = Path(runtime)
    for directory in (runtime, runtime / "jupyter-runtime", runtime / "logs"):
        directory.mkdir(parents=True, exist_ok=True)
    pythonpath = [str(REPO)]
    if library == "src":
        pythonpath.insert(0, str(Path(checkout).resolve() / "src"))
    recorded = {
        "HOME": str(layout["kernelHome"]),
        "MPLCONFIGDIR": str(layout["kernelHome"] / ".matplotlib"),
        "NUMBA_CACHE_DIR": str(layout["kernelHome"] / ".numba"),
        "XDG_CACHE_HOME": str(layout["kernelHome"] / ".cache"),
        "IPYTHONDIR": str(runtime / "ipython"),
        "JUPYTER_CONFIG_DIR": str(layout["jupyterConfig"]),
        "JUPYTER_DATA_DIR": str(layout["jupyterData"]),
        "JUPYTER_RUNTIME_DIR": str(runtime / "jupyter-runtime"),
        "PYTHONPATH": os.pathsep.join(pythonpath),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "MPLBACKEND": "Agg",
        "TZ": "UTC",
    }
    environment = {**(base if base is not None else os.environ), **recorded}
    return environment, recorded


def hardware(data_volume=None):
    """Collect the real machine configuration; virtual resources are labelled as virtual."""
    blocks = Path("/proc/cpuinfo").read_text().split("\n\n")
    cpu = {}
    for line in blocks[0].splitlines():
        key, _, value = line.partition(":")
        cpu[key.strip()] = value.strip()
    memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        memory[key.strip()] = int(value.split()[0]) * 1024
    virtual = subprocess.run(["systemd-detect-virt"], capture_output=True, text=True, check=False)
    detection = virtual.stdout.strip() if virtual.returncode == 0 else "unknown"
    hypervisor = "hypervisor" in cpu.get("flags", "").split()
    dmi = {}
    for name in ("sys_vendor", "product_name", "bios_vendor"):
        try:
            dmi[name] = Path(f"/sys/class/dmi/id/{name}").read_text().strip() or "empty"
        except (FileNotFoundError, PermissionError, OSError):
            dmi[name] = "unreadable"
    disks = []
    for block in sorted(Path("/sys/block").iterdir()):
        if block.name.startswith(("loop", "ram", "sr", "zram")):
            continue
        try:
            capacity = int(Path(block / "size").read_text().strip()) * 512
            rotational = Path(block / "queue/rotational").read_text().strip() == "1"
            model = (Path(block / "device/model").read_text().strip()
                     if (block / "device/model").exists() else "") or "unknown"
        except (FileNotFoundError, PermissionError, ValueError, OSError):
            continue
        disks.append({"name": block.name, "bytes": capacity, "rotational": rotational,
                      "physicalModel": model,
                      "note": "virtual block device; host physical model is not exposed to the guest"})
    volume = Path(data_volume) if data_volume else Path.home()
    while not volume.exists() and volume.parent != volume:
        volume = volume.parent
    usage = shutil.disk_usage(volume)
    release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    return {
        "collectedAt": utc_now(),
        "operatingSystem": {"pretty": release.get("PRETTY_NAME", "unknown").strip('"'),
                            "kernel": platform.release(), "machine": platform.machine(),
                            "platform": platform.platform()},
        "cpu": {"model": cpu.get("model name", "unknown"), "logicalProcessors": os.cpu_count(),
                "affinityProcessors": len(os.sched_getaffinity(0)),
                "flagsVirtualization": hypervisor},
        "memory": {"totalBytes": memory.get("MemTotal"), "availableBytes": memory.get("MemAvailable")},
        "virtualization": {"detected": detection, "isVirtualMachine": detection not in {"none", "unknown"}
                           or hypervisor,
                           "note": "Virtual machine: the values describe allocated virtual resources only."},
        "dmi": dmi,
        "blockDevices": disks,
        "dataVolume": {"path": str(volume), "totalBytes": usage.total, "usedBytes": usage.used,
                       "freeBytes": usage.free},
        "bootId": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
    }


def package_versions():
    versions = {}
    for package in PACKAGES:
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = None
    return versions


def open_readonly(database, *, immutable=False):
    uri = Path(database).resolve().as_uri() + "?mode=ro"
    if immutable:
        uri += "&immutable=1"
    return sqlite3.connect(uri, uri=True, isolation_level=None)


def database_sidecars(database):
    candidates = {suffix: database.with_name(database.name + suffix) for suffix in DATABASE_SIDECARS}
    return {suffix: path for suffix, path in candidates.items() if os.path.lexists(path)}


def refuse_sidecars(database):
    if sidecars := database_sidecars(database):
        raise RuntimeError(f"Refusing SQLite access with existing sidecars: {sidecars}")


def decompress(blob, compression_type):
    if compression_type == 0:
        return blob
    if compression_type == 1:
        return zlib.decompress(blob)
    if compression_type == 2:
        import bz2

        return bz2.decompress(blob)
    if compression_type == 3:
        import lz4.frame

        return lz4.frame.decompress(blob)
    raise ValueError(f"Unknown stored compression type: {compression_type}")


def stored_quotes_sql(fields, series_schema):
    if not series_schema:
        return f"SELECT {fields}, '', '{{}}' FROM quotes"
    return (f"SELECT {fields}, market_id, series_params FROM quotes JOIN series USING (series_id) "
            f"UNION ALL SELECT {fields}, '', '{{}}' FROM quotes_legacy")


def database_summary(database, limit=5000, *, immutable=False):
    path = Path(database)
    with closing(open_readonly(path, immutable=immutable)) as connection:
        connection.execute("PRAGMA query_only = ON")
        integrity = connection.execute("PRAGMA integrity_check").fetchall()
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        config = dict(connection.execute("SELECT name, value FROM config")) if "config" in tables else {}
        version, revision = config.get("version"), config.get("revision")
        series_schema = (str(version), str(revision)) == ("4", "2")
        rows, groups = 0, []
        if "quotes" in tables:
            rows = connection.execute("SELECT count(*) FROM quotes").fetchone()[0]
            if series_schema:
                rows += connection.execute("SELECT count(*) FROM quotes_legacy").fetchone()[0]
            fields = "source, symbol, timeframe, day, compression_type, length(time), time = x''"
            sql = stored_quotes_sql(fields, series_schema) + " ORDER BY 1, 2, 8, 3, 9, 4 LIMIT ?"
            for source, symbol, timeframe, day, compression, blob_bytes, empty, market_id, params in (
                    connection.execute(sql, (limit,))):
                groups.append({"source": source, "symbol": symbol, "timeframeMs": timeframe, "epochDay": day,
                               "compression": compression, "timeBytes": blob_bytes, "emptyDay": bool(empty),
                               "marketId": market_id, "seriesParams": params})
    stat_value = path.stat()
    return {"path": str(path.resolve()), "device": stat_value.st_dev, "inode": stat_value.st_ino,
            "bytes": stat_value.st_size, "mtimeNs": stat_value.st_mtime_ns,
            "sha256": sha256_file(path), "integrity": integrity, "configVersion": version, "configRevision": revision,
            "rowGroups": rows, "groups": groups, "groupsListed": len(groups),
            "sidecarFiles": {suffix: str(sidecar) for suffix, sidecar in database_sidecars(path).items()}}


def database_in_stand(root, database):
    """Resolve a target database inside the stand data directory without touching it."""
    root = Path(root).resolve()
    database = Path(database)
    if not database.is_absolute():
        raise ValueError(f"The quotation database must be an absolute path: {database}")
    resolved = database.resolve()
    if not str(resolved).startswith(f"{root / 'data'}{os.sep}"):
        raise RuntimeError(f"The quotation database must live under {root / 'data'}: {resolved}")
    return resolved


def kernel_database(root, database):
    """Resolve inside the stand and refuse a personal or temporary fallback; role HOME must be the stand."""
    root = Path(root).resolve()
    home = Path(os.path.expanduser("~")).resolve()
    if home != (root / "home").resolve():
        raise RuntimeError(f"The role HOME must be the stand home {root / 'home'}, found {home}")
    resolved = database_in_stand(root, database)
    import live_trading_indicators as lti

    default = Path(lti.config_load()["quotation_database"]).resolve()
    if default != (root / MAIN_DATABASE).resolve():
        raise RuntimeError(f"The LTI default database resolves outside the stand main path: {default}")
    return resolved


def same_database_file(first, second):
    """Match canonical paths and existing hardlinks without opening SQLite."""
    first, second = Path(first).resolve(), Path(second).resolve()
    if first == second:
        return True
    try:
        return first.samefile(second)
    except FileNotFoundError:
        return False


def require_writer_database(database, recorded):
    """Require the original path and inode recorded after the writer exited."""
    database = Path(database).resolve(strict=True)
    current = database.stat()
    if (str(database) != recorded["path"]
            or current.st_dev != recorded.get("device")
            or current.st_ino != recorded.get("inode")):
        raise ValueError("The reader target differs from the writer database identity")
    return database


def reject_synthetic_target(tape, database, root):
    """Refuse a synthetic tape against the main database before any writer, database or sidecar I/O.

    The real market and a synthetic control share one local source key, so a synthetic bar written
    under a real instrument key into ``data/quotation.db`` would contaminate retained quotations.
    The resolved target is canonicalised so an equivalent path through symlinks or ``..`` is caught.
    """
    main = (Path(root).resolve() / MAIN_DATABASE).resolve()
    resolved = Path(database).resolve()
    if tape.get("kind") == "synthetic" and same_database_file(resolved, main):
        raise ValueError(f"A synthetic tape may not write to the main quotation database {main}; "
                         f"use a separate control database under {Path(root).resolve() / 'data'} instead")
    return resolved


def check_writer_target(tape, database, root, crash_after_days):
    resolved = reject_synthetic_target(tape, database, root)
    if crash_after_days is not None and same_database_file(resolved, Path(root).resolve() / MAIN_DATABASE):
        raise RuntimeError("A controlled abnormal exit must never target the main quotation database")
    return resolved


def local_source_classes():
    """Build the local transports on the public LTI source API only when a role needs them."""
    if "classes" not in local_source_classes.__dict__:
        import numpy as np
        from live_trading_indicators.datasources.online_source import OnlineSource

        class LocalSource(OnlineSource):
            """Bounded local transport over a retained tape; LTI owns history handling and SQLite."""

            def __init__(self, symbol, tables):
                self.symbol = symbol
                self.columns = {str(tf): tuple(np.asarray(column, dtype=dtype) for column, dtype in
                                               zip(zip(*rows), ("datetime64[ms]",) + ("float64",) * 5))
                                for tf, rows in tables.items()}
                self.history_start = np.datetime64(min(rows[0][0] for rows in tables.values()), "ms")
                self.requests = []

            @staticmethod
            def datasource_name():
                return LOCAL_SOURCE_NAME

            def bars_online_request(self, symbol, timeframe, time_start, time_end):
                if symbol != self.symbol:
                    raise ValueError(f"Unexpected instrument: {symbol}")
                columns = self.columns[str(timeframe)]
                mask = (columns[0] >= time_start) & (columns[0] <= time_end)
                count = int(mask.sum())
                self.requests.append({"timeframe": str(timeframe), "start": str(time_start),
                                      "end": str(time_end), "rows": count})
                if not count:
                    self._confirm_empty_window(symbol, timeframe, time_start, time_end)
                    return None
                return tuple(field[mask] for field in columns)

        class RefusingSource(LocalSource):
            """Reader-only role: any source request is a durability failure of the retained database."""

            def __init__(self, symbol, history_start):
                self.symbol = symbol
                self.history_start = np.datetime64(history_start, "ms")
                self.fetches = 0

            def bars_online_request(self, symbol, timeframe, time_start, time_end):
                self.fetches += 1
                raise AssertionError(f"Observer attempted to fetch {symbol} {timeframe} {time_start}-{time_end}")

        local_source_classes.__dict__["classes"] = (LocalSource, RefusingSource)
    return local_source_classes.__dict__["classes"]


def validate_tape(tape):
    """Validate the bounded tape: whole UTC days on exact cadences with sane OHLCV values."""
    if tape.get("schemaVersion") != SCHEMA_VERSION or tape.get("kind") not in {"market", "synthetic"}:
        raise ValueError("Invalid tape schemaVersion or kind")
    if not tape.get("source") or not tape.get("symbol") or not isinstance(tape.get("provenance"), dict):
        raise ValueError("The tape needs source, symbol and provenance")
    tables = tape.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise ValueError("The tape needs at least one bar table")
    for cadence, rows in tables.items():
        cadence = int(cadence)
        if cadence not in CADENCE_NAMES:
            raise ValueError(f"Unsupported tape cadence: {cadence}")
        if not rows or len(rows) * cadence > MAX_TAPE_DAYS * DAY:
            raise ValueError(f"Empty or unbounded {CADENCE_NAMES[cadence]} table")
        start = rows[0][0]
        if start % DAY or len(rows) * cadence % DAY:
            raise ValueError(f"Expected complete UTC days of {CADENCE_NAMES[cadence]} bars")
        for index, (time, opening, high, low, closing, volume) in enumerate(rows):
            if type(time) is not int or time != start + index * cadence:
                raise ValueError(f"Invalid UTC grid in {CADENCE_NAMES[cadence]} row {index}")
            values = (opening, high, low, closing, volume)
            if (not all(type(value) in (int, float) and math.isfinite(value) for value in values)
                    or not 0 < low <= min(opening, closing) <= max(opening, closing) <= high or volume < 0):
                raise ValueError(f"Invalid OHLCV values in {CADENCE_NAMES[cadence]} row {index}")
    return tape


def make_tape(output, symbol, start, tables):
    """Write a deterministic synthetic tape; it is the literal oracle for the control runs."""
    output = Path(output)
    if output.exists():
        raise RuntimeError(f"The tape output must be a new file, not overwriting: {output}")
    start_ms = int(datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=UTC).timestamp() * 1000)
    rows = {}
    index_base = 0
    for cadence_name, days in tables:
        cadence = CADENCE_MS[cadence_name]
        count = days * DAY // cadence
        columns = []
        for step in range(count):
            base = 100.0 + 7.0 * math.sin((index_base + step) / 97.0) + (index_base + step) * 0.01
            opening = round(base, 6)
            closing = round(base + 0.5 * math.cos((index_base + step) / 13.0), 6)
            high = round(max(opening, closing) + 0.25 + 0.1 * ((index_base + step) % 7), 6)
            low = round(min(opening, closing) - 0.25 - 0.1 * ((index_base + step) % 5), 6)
            volume = round(1.0 + ((index_base + step) % 13) * 0.5, 6)
            columns.append([start_ms + step * cadence, opening, high, low, closing, volume])
        rows[str(cadence)] = columns
        index_base += count
    tape = {"schemaVersion": SCHEMA_VERSION, "kind": "synthetic", "source": LOCAL_SOURCE_NAME,
            "symbol": symbol,
            "provenance": {"generator": "tools.notebooks.environment make-tape", "deterministic": True,
                           "start": start, "tables": {name: days for name, days in tables},
                           "note": "Deterministic synthetic control data; not market quotations."},
            "tables": rows}
    validate_tape(tape)
    write_json(output, tape)
    return tape


def load_tape(path):
    return validate_tape(json.loads(Path(path).read_bytes()))


def build_pool(source, database, log_folder, begin, end, data_folders):
    import numpy as np
    import live_trading_indicators as lti
    from types import ModuleType

    adapter = ModuleType(source.datasource_name())
    adapter.get_source = lambda config, datasource_id, exchange_params: source
    return lti.Indicators(adapter, np.datetime64(begin, "ms"), np.datetime64(end - 1, "ms"),
                          print_log=True, log_level="INFO", log_folder=str(log_folder),
                          quotation_database=str(database), cache_folder=str(data_folders["cache"]),
                          sources_folder=str(data_folders["sources"]), compression_type="auto",
                          restore_empty_bars=False, request_trys=1)


def data_folders(root):
    layout = paths(root)
    return {"cache": layout["timeframeData"], "sources": layout["sources"], "logs": layout["logs"]}


def tape_groups(tape):
    groups = {}
    for cadence, rows in tape["tables"].items():
        for row in rows:
            groups.setdefault((int(cadence), row[0] // DAY), []).append(row)
    return groups


def days_of(rows, cadence):
    return sorted({row[0] // DAY for row in rows})


def git_identity(checkout):
    """Record the checkout identity a run imported from; missing Git is reported, not guessed."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=str(checkout), capture_output=True, text=True,
                              check=False).stdout.strip()

    return {"path": str(checkout), "head": git("rev-parse", "HEAD"),
            "srcTree": git("rev-parse", "HEAD:src/live_trading_indicators"),
            "worktreeClean": git("status", "--porcelain", "--", "src") == ""}


def kernel_identity():
    root = stand_root_from_env()
    checkout = Path(os.environ["LTI_STAND_CHECKOUT"]).resolve()
    mode = os.environ["LTI_STAND_LIBRARY"]
    import live_trading_indicators as lti

    library = Path(lti.__file__).resolve()
    expected = (root / "venv").resolve() if mode == "installed" else (checkout / "src").resolve()
    if expected not in library.parents:
        raise RuntimeError(f"Unexpected library import {library}; expected under {expected}")
    default = Path(lti.config_load()["quotation_database"]).resolve()
    if default != (root / MAIN_DATABASE).resolve():
        raise RuntimeError(f"The kernel default database {default} is not the stand main database")
    return {"process": process_identity(), "cwd": os.getcwd(), "home": os.path.expanduser("~"),
            "python": sys.executable, "pythonVersion": platform.python_version(),
            "library": {"name": "live_trading_indicators", "file": str(library), "version": lti.__version__,
                        "mode": mode, "expectedUnder": str(expected), "git": git_identity(checkout)},
            "packages": package_versions(), "defaultDatabase": str(default),
            "mainDatabase": str((root / MAIN_DATABASE).resolve())}


def stand_root_from_env():
    return Path(os.environ["LTI_STAND_ROOT"]).resolve()


def numeric_probe():
    """Import and really run NumPy, Numba and Matplotlib in the current kernel."""
    import matplotlib
    import numba
    import numpy as np

    @numba.njit("f8(f8)")
    def square(value):
        return value * value

    value = float(square(3.5))
    if value != 12.25:
        raise RuntimeError(f"Numba returned {value}")
    array = np.arange(8, dtype=np.float64)
    return {"numpy": np.__version__, "numba": numba.__version__, "matplotlib": matplotlib.__version__,
            "numbaResult": value, "numpySum": float(array.sum())}


def plot_probe():
    """Run the public Indicators(dataframe).OHLCV().plot() path and save the PNG into the run."""
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas

    import live_trading_indicators as lti

    root = stand_root_from_env()
    run = Path(os.environ["LTI_STAND_RUN"])
    runtime = Path(os.environ["LTI_STAND_RUNTIME"])
    count = 180
    step = np.arange(count)
    base = 100.0 + 5.0 * np.sin(step / 7.0) + step / 60.0
    rng = np.random.default_rng(20261128)
    wiggle = rng.normal(0.0, 0.35, size=count)
    dataframe = pandas.DataFrame({
        "time": np.datetime64("2022-06-30T00:00:00", "ms") + step.astype("timedelta64[ms]") * 3_600_000,
        "open": base,
        "high": base + np.abs(wiggle) + 0.5,
        "low": base - np.abs(wiggle) - 0.5,
        "close": base + wiggle,
        "volume": 10.0 + np.abs(rng.normal(0.0, 2.0, size=count)),
    })
    indicators = lti.Indicators(dataframe, print_log=False, log_folder=str(runtime / "logs"))
    result = indicators.OHLCV()
    figure = result.plot()
    png = run / "smoke-ohlcv.png"
    figure.savefig(png, format="png", dpi=120)
    plt.close(figure)
    if plt.get_fignums():
        raise RuntimeError("The smoke plot leaked a figure")
    return {"rows": len(result), "fields": list(FIELDS), "png": str(png), "pngSha256": digest(png),
            "syntheticPlotInput": True, "databaseTouched": False, "root": str(root),
            "pythonVersion": platform.python_version()}


def smoke_finish():
    run = Path(os.environ["LTI_STAND_RUN"])
    identity = kernel_identity()
    write_json(run / "kernel.json", identity["process"])
    return {"status": "ok", "process": identity["process"], "library": identity["library"]}


def observer_kernel():
    """Read the retained database through the public LTI API with a refusing source."""
    import numpy as np

    root = stand_root_from_env()
    hold_stand_lock_for_writer(root)
    database = kernel_database(root, os.environ["LTI_STAND_DB"])
    refuse_sidecars(database)
    tape = load_tape(os.environ["LTI_STAND_TAPE"])
    run = Path(os.environ["LTI_STAND_RUN"])
    require_writer_database(database, read_json(run / "run.json")["database"])
    write_json(run / "observer-kernel.json", process_identity())
    before = database_summary(database)
    _, RefusingSource = local_source_classes()
    folders = data_folders(root)
    results = {}
    fetches = 0
    for cadence, rows in sorted(tape["tables"].items(), key=lambda item: int(item[0])):
        cadence = int(cadence)
        name = CADENCE_NAMES[cadence]
        source = RefusingSource(tape["symbol"], min(row[0] for row in rows))
        pool = build_pool(source, database, run / "logs" / "lti", rows[0][0], rows[-1][0] + cadence, folders)
        result = pool.OHLCV(tape["symbol"], name, np.datetime64(rows[0][0], "ms"),
                            np.datetime64(rows[-1][0] + cadence - 1, "ms"))
        if len(result) != len(rows):
            raise ValueError(f"Observer row count differs for {name}: {len(result)} != {len(rows)}")
        for index, field in enumerate(FIELDS):
            dtype = "datetime64[ms]" if field == "time" else "float64"
            expected = np.asarray([row[index] for row in rows], dtype=dtype)
            np.testing.assert_array_equal(result.data[field], expected, err_msg=f"{name}.{field}")
        results[name] = len(result)
        fetches += source.fetches
    after = database_summary(database)
    if after["sha256"] != before["sha256"]:
        raise ValueError("The observer changed the retained database")
    if before["integrity"] != [("ok",)]:
        raise ValueError(f"SQLite integrity failed: {before['integrity']}")
    return {"status": "ok", "process": process_identity(), "source": "RefusingSource", "fetches": fetches,
            "rows": results, "database": before["path"], "databaseSha256": after["sha256"],
            "databaseMtimeNs": after["mtimeNs"], "integrity": after["integrity"],
            "library": kernel_identity()["library"]}


def writer_kernel(tape_path, database, crash_after_days=None, pause_after_days=None, pause_seconds=20.0):
    """Write tape quotes through the public LTI path and confirm each retained day."""
    root = stand_root_from_env()
    tape = load_tape(tape_path)
    check_writer_target(tape, database, root, crash_after_days)
    lock_fd = hold_stand_lock_for_writer(root)
    resolved = kernel_database(root, database)
    if resolved.exists():
        refuse_sidecars(resolved)
    import numpy as np

    run = Path(os.environ["LTI_STAND_RUN"])
    write_json(run / "writer-kernel.json", process_identity())
    progress = (run / "progress.jsonl").open("a", encoding="utf-8")
    LocalSource, _ = local_source_classes()
    folders = data_folders(root)
    confirmed = 0
    for cadence, rows in sorted(tape["tables"].items(), key=lambda item: int(item[0])):
        cadence = int(cadence)
        name = CADENCE_NAMES[cadence]
        source = LocalSource(tape["symbol"], {name: rows})
        pool = build_pool(source, resolved, run / "logs" / "lti", rows[0][0], rows[-1][0] + cadence, folders)
        for day in days_of(rows, cadence):
            begin, end = day * DAY, (day + 1) * DAY
            result = pool.OHLCV(tape["symbol"], name, np.datetime64(begin, "ms"),
                                np.datetime64(end - 1, "ms"))
            expected = len([row for row in rows if row[0] // DAY == day])
            if len(result) != expected:
                raise ValueError(f"{name} day {day} returned {len(result)} bars, expected {expected}")
            record = {"timeframe": name, "epochDay": day, "rows": len(result), "confirmedAt": utc_now()}
            progress.write(json.dumps(record) + "\n")
            progress.flush()
            os.fsync(progress.fileno())
            print(f"CONFIRMED {json.dumps(record, sort_keys=True)}", flush=True)
            confirmed += 1
            if crash_after_days is not None and confirmed >= crash_after_days:
                progress.close()
                print(f"CONTROLLED ABNORMAL EXIT after {confirmed} confirmed days", flush=True)
                os.kill(os.getpid(), signal.SIGKILL)
            if pause_after_days is not None and confirmed >= pause_after_days:
                print(f"HOLDING LOCK for {pause_seconds}s after {confirmed} confirmed days", flush=True)
                time.sleep(pause_seconds)
                pause_after_days = None
    progress.close()
    return {"status": "ok", "process": process_identity(), "database": str(resolved),
            "confirmedDays": confirmed, "standLockFd": lock_fd, "library": kernel_identity()["library"]}


def load(root, tape, database, output, crash_after_days=None, pause_after_days=None, pause_seconds=20.0,
         checkout=None, allow_existing=False):
    """Managed writer: hold the stand lock and run the writer as a separate process session."""
    root = Path(root).resolve()
    layout = paths(root)
    tape = Path(tape).resolve(strict=True)
    check_writer_target(json.loads(tape.read_bytes()), database, root, crash_after_days)
    output = Path(output).resolve()
    if output.exists():
        raise RuntimeError(f"The run directory must be new: {output}")
    with stand_lock(root) as handle:
        database = database_in_stand(root, database)
        if database.exists() and not allow_existing:
            raise RuntimeError(f"The database already exists; pass --allow-existing to continue a confirmed "
                               f"load: {database}")
        if not database.exists() and allow_existing:
            raise RuntimeError(f"--allow-existing requires an existing retained database: {database}")
        if database.exists():
            refuse_sidecars(database)
        before = database_summary(database) if database.exists() else None
        if before is not None and before["integrity"] != [("ok",)]:
            raise RuntimeError(f"The existing database failed integrity: {before['integrity']}")
        main = layout["root"] / MAIN_DATABASE
        main_before = (database_summary(main, immutable=True) if main.exists()
                       and not database_sidecars(main) else None)
        output.mkdir(parents=True)
        runtime = output / ".runtime"
        environment, recorded = stand_environment(root, runtime, checkout=checkout, library="installed")
        recorded.update(LTI_STAND_ROOT=str(root), LTI_STAND_RUN=str(output), LTI_STAND_DB=str(database),
                        LTI_STAND_TAPE=str(tape), LTI_STAND_LIBRARY="installed",
                        LTI_STAND_CHECKOUT=str(Path(checkout or REPO).resolve()))
        environment.update(recorded)
        lock_fd = handle.fileno()
        environment["LTI_STAND_LOCK_FD"] = str(lock_fd)
        recorded["LTI_STAND_LOCK_FD"] = str(lock_fd)
        argv = [str(layout["python"]), "-B", "-m", "tools.notebooks.environment", "_writer-kernel",
                "--tape", str(tape), "--database", str(database)]
        if crash_after_days is not None:
            argv += ["--crash-after-days", str(crash_after_days)]
        if pause_after_days is not None:
            argv += ["--pause-after-days", str(pause_after_days), "--pause-seconds", str(pause_seconds)]
        with (output / "writer.log").open("wb") as log:
            child = subprocess.Popen(argv, env=environment, cwd=str(REPO), stdout=log,
                                     stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(lock_fd,))
            writer = process_identity(child.pid)
            write_json(output / "launch.json", {"argv": argv, "cwd": str(REPO), "env": recorded,
                                                "parent": process_identity(), "writer": writer,
                                                "standLockFd": lock_fd, "startedAt": utc_now()})
            status = child.wait()
        write_json(output / "writer-exit.json", {"process": writer, "exitCode": status,
                                                 "finishedAt": utc_now()})
        expected_exit = 0 if crash_after_days is None else -signal.SIGKILL
        if status != expected_exit:
            raise RuntimeError(f"Writer exited {status}, expected {expected_exit}; see {output / 'writer.log'}")
        require_session_exited(writer)
        summary = database_summary(database)
        confirmed = [json.loads(line) for line in (output / "progress.jsonl").read_text().splitlines() if line]
        run = {"schemaVersion": SCHEMA_VERSION, "role": "writer", "crashAfterDays": crash_after_days,
               "expectedAbnormalExit": crash_after_days is not None, "allowExisting": allow_existing,
               "pauseAfterDays": pause_after_days, "pauseSeconds": pause_seconds,
               "parent": process_identity(), "writer": writer, "writerExit": status, "argv": argv,
               "cwd": str(REPO), "env": recorded,
               "standLock": {"fd": lock_fd, "holder": str(process_identity()["pid"]),
                             "path": str(layout["lock"])},
               "tapePath": str(tape), "tapeSha256": digest(tape), "database": summary, "databaseBefore": before,
               "confirmedDays": len(confirmed), "mainDatabase": main_before,
               "startedAt": read_json(output / "launch.json")["startedAt"], "finishedAt": utc_now()}
        write_json(output / "run.json", run)
        print(f"Writer exit {status}; {len(confirmed)} confirmed day writes into {summary['path']}", flush=True)


def read_database(root, tape, database, output):
    """Independent adapterless reader: network blocked, read-only SQLite, all six fields vs the tape."""
    with stand_lock(root):
        return _read_database(root, tape, database, output)


def _read_database(root, tape, database, output):
    block_network()
    run = read_json(Path(output) / "run.json")
    if "live_trading_indicators" in sys.modules:
        raise RuntimeError("The reader must not import LTI")
    tape_value = load_tape(tape)
    if digest(tape) != run["tapeSha256"]:
        raise ValueError("The tape changed since the writer run")
    database = Path(database).resolve()
    require_writer_database(database, run["database"])
    groups = tape_groups(tape_value)
    confirmed = {}
    progress = Path(output) / "progress.jsonl"
    if progress.exists():
        for line in progress.read_text().splitlines():
            if line:
                record = json.loads(line)
                confirmed.setdefault(record["timeframe"], set()).add(record["epochDay"])
    before = sha256_file(database)
    refuse_sidecars(database)
    with closing(open_readonly(database, immutable=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        integrity = connection.execute("PRAGMA integrity_check").fetchall()
        config = dict(connection.execute("SELECT name, value FROM config"))
        version = str(config.get("version")), str(config.get("revision", 0))
        series_schema = version == ("4", "2")
        if integrity != [("ok",)] or not (series_schema or version == ("3", "0")):
            raise ValueError(f"Unexpected SQLite integrity or schema: {integrity}, {version}")
        try:
            connection.execute("CREATE TABLE lti_stand_write_probe (value INTEGER)")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_READONLY:
                raise
            rejection = str(error)
        else:
            raise RuntimeError("The query-only connection accepted a write")

        seen = {}
        fields_sha = {}
        fields = "source, symbol, timeframe, day, compression_type, time, open, high, low, close, volume"
        for source, symbol, timeframe, day, compression, *data in connection.execute(
                stored_quotes_sql(fields, series_schema) + " ORDER BY 1, 2, 3, 4"):
            *blobs, market_id, params = data
            key = (timeframe, day)
            if key in seen:
                raise ValueError(f"Duplicate SQLite key: {key}")
            if (source, symbol, market_id, params) != (LOCAL_SOURCE_NAME, tape_value["symbol"].lower(), "", "{}"):
                raise ValueError(f"Unexpected SQLite key: {source}, {symbol}")
            if key not in groups:
                raise ValueError(f"SQLite key is not in the tape: {timeframe}, {day}")
            expected = groups[key]
            hashes = {}
            for index, (field, blob) in enumerate(zip(FIELDS, blobs, strict=True)):
                raw = decompress(blob, compression)
                packing = struct.Struct(f"={len(expected)}{'q' if field == 'time' else 'd'}")
                actual = packing.unpack(raw)
                if any(value != row[index] for value, row in zip(actual, expected, strict=True)):
                    raise ValueError(f"SQLite values differ from the tape: {timeframe}, {day}, {field}")
                hashes[field] = sha256(raw)
            seen[key] = len(expected)
            fields_sha[f"{timeframe}/{day}"] = hashes
        query_only = connection.execute("PRAGMA query_only").fetchone() == (1,)
    if "live_trading_indicators" in sys.modules:
        raise RuntimeError("The SQLite reader imported LTI")
    after = sha256_file(database)
    if after != before or not query_only:
        raise ValueError("The reader changed the database file or disabled query_only")
    missing = []
    for name, days in confirmed.items():
        cadence = CADENCE_MS[name]
        missing += [day for day in days if (cadence, day) not in seen]
    if missing:
        raise ValueError(f"Confirmed days are missing from SQLite: {missing}")
    coverage = sorted(({"timeframeMs": timeframe, "epochDay": day, "rows": rows}
                       for (timeframe, day), rows in seen.items()),
                      key=lambda item: (item["timeframeMs"], item["epochDay"]))
    receipt = {"schemaVersion": SCHEMA_VERSION, "role": "reader", "process": process_identity(),
               "completedAt": utc_now(), "status": "ok", "networkBlocked": True, "adapterImported": False,
               "database": str(database), "dbSha256": after, "integrity": "ok", "queryOnly": query_only,
               "writeRejected": rejection, "tapeSha256": run["tapeSha256"], "coverage": coverage,
               "groupsRead": len(seen), "rowsRead": sum(seen.values()),
               "fields": list(FIELDS), "fieldSha256": fields_sha}
    write_json(Path(output) / "sqlite-reader.json", receipt)
    print(f"Independent reader decoded {sum(seen.values())} bars in {len(seen)} retained days", flush=True)


def derive_scope_tape(tape, output, run):
    """Restrict a tape to the days a crashed writer confirmed, so the observer needs no fetch."""
    value = load_tape(tape)
    confirmed = {}
    for line in (output / "progress.jsonl").read_text().splitlines():
        if line:
            record = json.loads(line)
            confirmed.setdefault(record["timeframe"], set()).add(record["epochDay"])
    if not confirmed:
        raise ValueError("No confirmed days to scope the observer to")
    tables = {}
    for name, days in confirmed.items():
        cadence = CADENCE_MS[name]
        rows = [row for row in value["tables"][str(cadence)] if row[0] // DAY in days]
        span = {row[0] // DAY for row in rows}
        if span != set(range(min(days), max(days) + 1)):
            raise ValueError(f"Confirmed {name} days are not contiguous: {sorted(days)}")
        tables[str(cadence)] = rows
    scoped = {"schemaVersion": SCHEMA_VERSION, "kind": value["kind"], "source": value["source"],
              "symbol": value["symbol"],
              "provenance": {**value["provenance"], "scopedTo": "confirmed-days", "primaryTape": str(tape),
                             "primaryTapeSha256": run["tapeSha256"], "derivedAt": utc_now()},
              "tables": tables}
    validate_tape(scoped)
    target = output / "observe-scope.json"
    write_json(target, scoped)
    return target


def observe(root, tape, database, output, kernel=KERNEL_STAND, checkout=None, coverage="all"):
    """Brand-new kernel reads the same retained database; a refused fetch would abort the cell."""
    with stand_lock(root) as handle:
        return _observe(root, tape, database, output, kernel, checkout, coverage, handle.fileno())


def _observe(root, tape, database, output, kernel, checkout, coverage, lock_fd):
    root = Path(root).resolve()
    output = Path(output).resolve()
    run = read_json(output / "run.json")
    tape = Path(tape).resolve(strict=True)
    database = Path(database).resolve()
    require_writer_database(database, run["database"])
    if digest(tape) != run["tapeSha256"] or run["database"]["sha256"] != sha256_file(database):
        raise RuntimeError("Tape or database identity changed before the observer started")
    kernel_tape = tape
    if coverage == "confirmed":
        kernel_tape = derive_scope_tape(tape, output, run)
    runtime = output / ".runtime" / "observe"
    environment, recorded = stand_environment(root, runtime, checkout=checkout, library="installed")
    recorded.update(LTI_STAND_ROOT=str(root), LTI_STAND_RUN=str(output), LTI_STAND_DB=str(database),
                    LTI_STAND_TAPE=str(kernel_tape), LTI_STAND_LIBRARY="installed",
                    LTI_STAND_CHECKOUT=str(Path(checkout or REPO).resolve()))
    environment.update(recorded, LTI_STAND_LOCK_FD=str(lock_fd))
    argv = [str(paths(root)["python"]), "-B", "-m", "tools.notebooks.environment", "_observe-kernel",
            "--kernel", kernel]
    with (output / "observe.log").open("wb") as log:
        child = subprocess.Popen(argv, env=environment, cwd=str(REPO), stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True, pass_fds=(lock_fd,))
        observer = process_identity(child.pid)
        status = child.wait()
    if status != 0:
        raise RuntimeError(f"Observer exited {status}; see {output / 'observe.log'}")
    require_session_exited(observer)
    require_session_exited(run["writer"])
    receipt = read_json(output / "observer.json")
    after = database_summary(database)
    if receipt["databaseSha256"] != after["sha256"] or after["mtimeNs"] != receipt["databaseMtimeNs"]:
        raise ValueError("The retained database changed around the observer")
    print(f"Observer kernel read {receipt['rows']} with {receipt['fetches']} fetches", flush=True)


def observe_kernel_main(kernel_name):
    from nbclient import NotebookClient
    from jupyter_client import KernelManager
    from jupyter_client.kernelspec import KernelSpecManager
    import nbformat

    root = stand_root_from_env()
    lock_fd = hold_stand_lock_for_writer(root)
    os.environ["LTI_STAND_LOCK_FD"] = str(lock_fd)
    layout = paths(root)
    run = Path(os.environ["LTI_STAND_RUN"])
    tape = Path(os.environ["LTI_STAND_TAPE"])
    database = Path(os.environ["LTI_STAND_DB"])
    runtime = run / ".runtime" / "observe"
    connection_file = runtime / "kernel-connection.json"
    runtime.mkdir(parents=True, exist_ok=True)
    cells = [new_code_cell(
        "from tools.notebooks.environment import observer_kernel\n"
        "import json\n"
        "result = observer_kernel()\n"
        "print('OBSERVE ' + json.dumps(result, sort_keys=True))\n", "observer")]
    notebook = new_notebook(cells, {"role": "observer", "database": str(database), "tapeSha256": digest(tape)},
                            kernel_name)
    manager = KernelManager(kernel_name=kernel_name, ip="127.0.0.1", connection_file=str(connection_file),
                            kernel_spec_manager=KernelSpecManager(kernel_dirs=[str(layout["kernels"])]))
    client = NotebookClient(notebook, km=manager, timeout=600, startup_timeout=120, allow_errors=False,
                            record_timing=False, shutdown_kernel="graceful")
    try:
        client.execute(cwd=str(REPO), cleanup_kc=True, pass_fds=(lock_fd,))
    finally:
        nbformat.write(notebook, run / "observer-executed.ipynb")
    payload, = [json.loads(line.removeprefix("OBSERVE ")) for line in
                "".join("".join(output.get("text", "")) for output in notebook["cells"][0]["outputs"]
                        if output["output_type"] == "stream").splitlines()
                if line.startswith("OBSERVE ")]
    payload["notebookSha256"] = digest(run / "observer-executed.ipynb")
    payload["kernelSpec"] = kernel_name
    write_json(run / "observer.json", payload)
    print(f"Observer notebook executed {len(notebook.cells)} cells", flush=True)


def new_code_cell(source, cell_id):
    from nbformat import v4

    return v4.new_code_cell(source, id=cell_id)


def new_notebook(cells, metadata, kernel_name=KERNEL_STAND):
    from nbformat import v4

    display = {KERNEL_STAND: STAND_DISPLAY, KERNEL_SHOWCASE: SHOWCASE_DISPLAY}[kernel_name]
    return v4.new_notebook(cells=cells, metadata={
        "kernelspec": {"display_name": display, "name": kernel_name, "language": "python"},
        "ltiStand": metadata})


def smoke(root, output, checkout=None, library="installed", kernel=KERNEL_STAND):
    root = Path(root).resolve()
    layout = paths(root)
    output = Path(output).resolve()
    if output.exists():
        raise RuntimeError(f"The run directory must be new: {output}")
    output.mkdir(parents=True)
    runtime = output / ".runtime" / "smoke"
    environment, recorded = stand_environment(root, runtime, checkout=checkout, library=library)
    recorded.update(LTI_STAND_ROOT=str(root), LTI_STAND_RUN=str(output), LTI_STAND_RUNTIME=str(runtime),
                    LTI_STAND_LIBRARY=library, LTI_STAND_CHECKOUT=str(Path(checkout or REPO).resolve()))
    environment.update(recorded)
    argv = [str(layout["python"]), "-B", "-m", "tools.notebooks.environment", "_smoke-kernel",
            "--kernel", kernel]
    parent = process_identity()
    with (output / "smoke.log").open("wb") as log:
        child = subprocess.Popen(argv, env=environment, cwd=str(REPO), stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        producer = process_identity(child.pid)
        write_json(output / "launch.json", {"argv": argv, "cwd": str(REPO), "env": recorded, "parent": parent,
                                            "producer": producer, "startedAt": utc_now()})
        status = child.wait()
    write_json(output / "producer-exit.json", {"process": producer, "exitCode": status, "finishedAt": utc_now()})
    if status != 0:
        raise RuntimeError(f"Smoke kernel exited {status}; see {output / 'smoke.log'}")
    require_session_exited(producer)
    kernel_identity_receipt = read_json(output / "kernel.json")
    require_session_exited(kernel_identity_receipt)
    print(f"Smoke run executed in kernel pid {kernel_identity_receipt['pid']}; exit {status}", flush=True)


def smoke_kernel_main(kernel_name):
    from nbclient import NotebookClient
    from jupyter_client import KernelManager
    from jupyter_client.kernelspec import KernelSpecManager
    import nbformat

    root = stand_root_from_env()
    layout = paths(root)
    run = Path(os.environ["LTI_STAND_RUN"])
    runtime = Path(os.environ["LTI_STAND_RUNTIME"])
    connection_file = runtime / "kernel-connection.json"
    cells = [
        new_code_cell("from tools.notebooks.environment import kernel_identity\n"
                      "import json\n"
                      "print('IDENTITY ' + json.dumps(kernel_identity(), sort_keys=True))\n", "identity"),
        new_code_cell("from tools.notebooks.environment import numeric_probe\n"
                      "import json\n"
                      "print('STACK ' + json.dumps(numeric_probe(), sort_keys=True))\n", "stack"),
        new_code_cell("from tools.notebooks.environment import plot_probe\n"
                      "import json\n"
                      "print('PLOT ' + json.dumps(plot_probe(), sort_keys=True))\n", "plot"),
        new_code_cell("from tools.notebooks.environment import smoke_finish\n"
                      "import json\n"
                      "print('FINISH ' + json.dumps(smoke_finish(), sort_keys=True))\n", "finish"),
    ]
    notebook = new_notebook(cells, {"role": "smoke", "kernel": kernel_name, "runtime": str(runtime)}, kernel_name)
    manager = KernelManager(kernel_name=kernel_name, ip="127.0.0.1", connection_file=str(connection_file),
                            kernel_spec_manager=KernelSpecManager(kernel_dirs=[str(layout["kernels"])]))
    client = NotebookClient(notebook, km=manager, timeout=600, startup_timeout=120, allow_errors=False,
                            record_timing=False, shutdown_kernel="graceful")
    try:
        client.execute(cwd=str(REPO), cleanup_kc=True)
    finally:
        nbformat.write(notebook, run / "executed.ipynb")
    outputs = {}
    for name in ("identity", "stack", "plot", "finish"):
        cell = notebook["cells"][["identity", "stack", "plot", "finish"].index(name)]
        text = "".join("".join(output.get("text", "")) for output in cell["outputs"]
                       if output["output_type"] == "stream")
        prefix = {"identity": "IDENTITY ", "stack": "STACK ", "plot": "PLOT ", "finish": "FINISH "}[name]
        records = [json.loads(line.removeprefix(prefix)) for line in text.splitlines() if line.startswith(prefix)]
        if len(records) != 1:
            raise RuntimeError(f"Cell {name} produced {len(records)} result lines")
        outputs[name] = records[0]
    if outputs["plot"]["pngSha256"] != digest(run / "smoke-ohlcv.png"):
        raise RuntimeError("The saved PNG differs from the kernel receipt")
    write_json(run / "smoke.json", {"schemaVersion": SCHEMA_VERSION, "role": "smoke", "status": "ok",
                                    "completedAt": utc_now(), "notebookSha256": digest(run / "executed.ipynb"),
                                    "outputs": outputs, "runtime": str(runtime)})
    print("Smoke notebook completed with real execution counts", flush=True)


def inspect_run(root, output):
    """Independent re-read of a smoke run: notebook counts, PNG decode, kernel exit and identity."""
    from PIL import Image

    root = Path(root).resolve()
    output = Path(output).resolve()
    record = read_json(output / "smoke.json")
    notebook = read_json(output / "executed.ipynb")
    if digest(output / "executed.ipynb") != record["notebookSha256"]:
        raise ValueError("Executed notebook digest differs from the run receipt")
    counts = [cell["execution_count"] for cell in notebook["cells"] if cell["cell_type"] == "code"]
    if any(type(count) is not int for count in counts) or counts != sorted(counts):
        raise ValueError(f"Real execution counts are missing or unordered: {counts}")
    if any(output_block.get("output_type") == "error" for cell in notebook["cells"]
           for output_block in cell.get("outputs", [])):
        raise ValueError("The executed notebook has an error output")
    png = output / "smoke-ohlcv.png"
    if sha256_file(png) != record["outputs"]["plot"]["pngSha256"]:
        raise ValueError("PNG digest differs from the kernel receipt")
    with Image.open(png, formats=["PNG"]) as picture:
        picture.verify()
    with Image.open(png) as picture:
        picture.load()
        width, height = picture.size
        extrema = picture.convert("RGB").getextrema()
        samples = picture.convert("L").tobytes()
        distinct = len({samples[index] for index in range(0, len(samples), max(1, len(samples) // 4096))})
    if width < 100 or height < 100 or any(low == high for low, high in extrema) or distinct < 3:
        raise ValueError(f"Decoded PNG is blank: {width}x{height} {extrema} {distinct}")
    kernel = read_json(output / "kernel.json")
    require_session_exited(kernel)
    producer = read_json(output / "producer-exit.json")
    if producer["exitCode"] != 0:
        raise ValueError("The smoke producer did not exit normally")
    identity = record["outputs"]["identity"]["library"]
    expected = (root / "venv").resolve() if identity["mode"] == "installed" \
        else Path(record["outputs"]["identity"]["cwd"]).resolve()
    decoded = {"status": "ok", "inspectedAt": utc_now(), "inspector": process_identity(),
               "notebookSha256": record["notebookSha256"], "executionCounts": counts,
               "png": {"path": str(png), "sha256": sha256_file(png), "width": width, "height": height,
                       "extrema": [[low, high] for low, high in extrema], "distinctSamples": distinct},
               "kernelExited": True, "kernel": kernel, "library": identity,
               "identityExpectedUnder": str(expected)}
    write_json(output / "inspect.json", decoded)
    print(f"Inspected smoke run: {len(counts)} executed cells, PNG {width}x{height} decoded", flush=True)


def cleanup_run(root, output):
    """Remove only transient runtime of a run; databases and sidecars must never be inside."""
    root = Path(root).resolve()
    output = Path(output).resolve()
    runs = root / "runs"
    if not output.is_relative_to(runs) or output == runs or runs.is_symlink():
        raise RuntimeError(f"Cleanup refused: the run must belong to {runs}: {output}")
    with stand_lock(root):
        return _cleanup_run(root, output)


def _cleanup_run(root, output):
    launch = output / "launch.json"
    trial = output / "lab-trial.json"
    if launch.is_file():
        record = read_json(launch)
        environment = record["env"]
        if (environment["LTI_STAND_ROOT"] != str(root)
                or environment["LTI_STAND_RUN"] != str(output)):
            raise RuntimeError("Cleanup refused: the launch belongs to another stand or run")
        for role in ("parent", "producer", "writer"):
            if role in record:
                require_session_exited(record[role])
    elif trial.is_file():
        record = read_json(trial)
        if record["config"] != str(paths(root)["jupyterConfig"]):
            raise RuntimeError("Cleanup refused: the trial belongs to another stand")
        require_session_exited(record["process"])
    else:
        raise RuntimeError(f"Cleanup refused: no launch identifies this run: {output}")
    for name in ("kernel.json", "observer-kernel.json"):
        receipt = output / name
        if receipt.is_file():
            require_session_exited(read_json(receipt))
    runtime = output / ".runtime"
    if runtime.is_symlink() or any(path.is_symlink() for path in runtime.rglob("*")):
        raise RuntimeError("Cleanup refused: runtime contains a symbolic link")
    guarded = [str(path) for path in output.rglob("*")
               if path.is_file() and (path.suffix in {".db", ".sqlite3"}
                                      or path.name.endswith(DATABASE_SIDECARS))]
    if guarded:
        raise RuntimeError(f"Cleanup refused: quotation data inside the run directory {output}: {guarded}")
    removed, kept = [], []
    for child in sorted(runtime.iterdir()) if runtime.exists() else []:
        size = (sum(file.stat().st_size for file in child.rglob("*") if file.is_file())
                if child.is_dir() else child.stat().st_size)
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
        removed.append({"path": str(child), "bytes": size})
    for path in sorted(output.iterdir()):
        kept.append(path.name)
    write_json(output / "cleanup.json", {"status": "ok", "cleanedAt": utc_now(), "process": process_identity(),
                                         "removed": removed, "kept": kept,
                                         "policy": "transient runtime only; the stand, database, sidecars, "
                                                   "raw inputs, results and historical files are retained"})
    print(f"Cleanup removed {len(removed)} runtime directories; kept receipts and results", flush=True)


def kernelspec_document(root):
    layout = paths(root)
    return {
        KERNEL_STAND: {"argv": [str(layout["python"]), "-B", "-m", "ipykernel_launcher", "-f",
                                "{connection_file}"],
                       "display_name": STAND_DISPLAY, "language": "python", "interrupt_mode": "signal",
                       "env": {"HOME": str(layout["kernelHome"]),
                               "MPLCONFIGDIR": str(layout["kernelHome"] / ".matplotlib"),
                               "NUMBA_CACHE_DIR": str(layout["kernelHome"] / ".numba"),
                               "XDG_CACHE_HOME": str(layout["kernelHome"] / ".cache"),
                               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}},
        KERNEL_SHOWCASE: {"argv": [str(layout["python"]), "-B", "-m", "ipykernel_launcher", "-f",
                                   "{connection_file}"],
                          "display_name": SHOWCASE_DISPLAY, "language": "python", "interrupt_mode": "signal",
                          "env": {"HOME": str(layout["kernelHome"]),
                                  "MPLCONFIGDIR": str(layout["kernelHome"] / ".matplotlib"),
                                  "NUMBA_CACHE_DIR": str(layout["kernelHome"] / ".numba"),
                                  "XDG_CACHE_HOME": str(layout["kernelHome"] / ".cache"),
                                  "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}},
    }


def lti_home_config(root):
    layout = paths(root)
    return {"cache_folder": str(layout["timeframeData"]), "sources_folder": str(layout["sources"]),
            "log_folder": str(layout["logs"]), "endpoints_required": False, "max_empty_bars_fraction": 1,
            "max_empty_bars_consecutive": -1, "restore_empty_bars": True, "print_log": True,
            "log_level": "INFO", "request_timeout": 30, "request_trys": 3, "request_retry_delay": 1,
            "quotation_database": str(layout["root"] / MAIN_DATABASE), "compression_type": "auto"}


def write_server_config(root):
    layout = paths(root)
    layout["jupyterConfig"].mkdir(parents=True, exist_ok=True)
    (layout["jupyterConfig"] / "jupyter_server_config.py").write_text(
        '"""Stand Jupyter server: loopback only, ordinary token authentication, no browser."""\n\n'
        'c.ServerApp.ip = "127.0.0.1"\n'
        'c.ServerApp.open_browser = False\n'
        'c.ServerApp.allow_root = False\n'
        'c.ServerApp.allow_remote_access = False\n', encoding="utf-8")
    return layout["jupyterConfig"] / "jupyter_server_config.py"


def init_database(root):
    """Create the stand main database through the library, or report an existing one without changing it."""
    root = Path(root).resolve()
    layout = paths(root)
    hold_stand_lock_for_writer(root)
    database = kernel_database(root, layout["root"] / MAIN_DATABASE)
    if database.exists():
        summary = database_summary(database)
        if (summary["configVersion"] not in (None, "3")
                and (str(summary["configVersion"]), str(summary["configRevision"])) != ("4", "2")):
            raise RuntimeError(f"Unsupported existing database version {summary['configVersion']}; "
                               f"this stand neither migrates nor replaces an existing database")
        return summary
    from live_trading_indicators.datasources.sqlite_cache import Sqlite3Cache

    cache = Sqlite3Cache({"quotation_database": str(database), "compression_type": "auto"})
    cache.sl3base.close()
    return database_summary(database)


def run_logged(argv, env, cwd, log_path, *, pass_fds=()):
    with Path(log_path).open("wb") as log:
        process = subprocess.run(argv, env=env, cwd=str(cwd), stdout=log, stderr=subprocess.STDOUT,
                                 pass_fds=pass_fds)
    return process.returncode


def clean_environment():
    """Environment for install and build steps: no inherited import path overrides."""
    environment = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "LTI_STAND_LOCK_FD"):
        environment.pop(name, None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def build_wheel(root, checkout, commit):
    """Build a non-editable LTI wheel from a recorded revision, outside the checkout."""
    layout = paths(root)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=str(checkout), text=True).strip()

    commit = git("rev-parse", commit)
    tree = git("rev-parse", f"{commit}:src/live_trading_indicators")
    layout["wheels"].mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f"lti-build-{commit[:8]}-", dir="/tmp/opencode"))
    try:
        source = temporary / "project"
        source.mkdir()
        archive = temporary / "source.tar"
        with archive.open("wb") as handle:
            subprocess.run(["git", "archive", "--format=tar", commit], cwd=str(checkout), check=True,
                           stdout=handle)
        subprocess.run(["tar", "-xf", str(archive), "-C", str(source)], check=True)
        exit_code = run_logged([str(layout["python"]), "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
                                "-w", str(layout["wheels"]), str(source)],
                               clean_environment(), source, temporary / "pip-wheel.log")
        if exit_code != 0:
            raise RuntimeError(f"pip wheel exited {exit_code}; see {temporary / 'pip-wheel.log'}")
        wheels = sorted(layout["wheels"].glob("live_trading_indicators-*.whl"))
        if len(wheels) != 1:
            raise RuntimeError(f"Expected exactly one built wheel, found {[str(w) for w in wheels]}")
        provenance = {"builtAt": utc_now(), "commit": commit, "libraryTree": tree,
                      "buildDirectoryRemoved": str(temporary), "wheel": wheels[0].name,
                      "wheelPath": str(wheels[0]), "wheelSha256": digest(wheels[0]),
                      "archiveSha256": digest(archive), "checkout": str(checkout),
                      "note": "Non-editable install; the stand does not depend on this checkout afterwards."}
        write_json(layout["provenance"], provenance)
        return provenance
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def inventory(root, databases, notes=None):
    """Read-only identity of explicitly named databases; originals are never copied or modified."""
    layout = paths(root)
    layout["inventory"].mkdir(parents=True, exist_ok=True)
    with stand_lock(root):
        receipts = []
        for index, candidate in enumerate(databases):
            candidate = Path(candidate).resolve()
            entry = {"path": str(candidate), "note": (notes[index] if notes else "") or "",
                     "inventoriedAt": utc_now()}
            if not candidate.is_file():
                entry["status"] = "missing"
                receipts.append(entry)
                continue
            entry["sizeBytes"] = candidate.stat().st_size
            entry["sha256Before"] = digest(candidate)
            try:
                if database_sidecars(candidate):
                    raise RuntimeError(f"sidecars present: {database_sidecars(candidate)}")
                entry["database"] = database_summary(candidate, limit=200, immutable=True)
                entry["status"] = "ok"
            except (RuntimeError, ValueError, sqlite3.DatabaseError) as error:
                entry["status"] = f"unreadable: {error}"
            entry["sha256After"] = digest(candidate)
            if entry["sha256Before"] != entry["sha256After"]:
                raise RuntimeError(f"The inventory changed the database it read: {candidate}")
            receipts.append(entry)
        receipt = {"schemaVersion": SCHEMA_VERSION, "role": "inventory", "process": process_identity(),
                   "readOnly": True, "entries": receipts, "completedAt": utc_now()}
        name = f"inventory-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
        write_json(layout["inventory"] / name, receipt)
        print(json.dumps(receipt, indent=2)[:4000])
        return layout["inventory"] / name


def _check_readiness(root):
    layout = paths(root)
    issues = []
    checks = {}
    if Path(sys.executable).resolve() != layout["python"].resolve():
        issues.append(f"Run verify with the stand interpreter {layout['python']}, found {sys.executable}")
    checks["interpreter"] = {"running": sys.executable, "stand": str(layout["python"])}
    version = sys.version_info[:3]
    checks["pythonVersion"] = ".".join(map(str, version))
    if version < MIN_PYTHON:
        issues.append(f"Python {'.'.join(map(str, version))} is below the supported {MIN_PYTHON[0]}.{MIN_PYTHON[1]}")
    for role in sorted(DIRECTORY_ROLES):
        if not layout[role].is_dir():
            issues.append(f"Missing stand directory: {layout[role]}")
    pip_check = subprocess.run([sys.executable, "-m", "pip", "check"], capture_output=True, text=True, check=False)
    checks["pipCheck"] = {"returnCode": pip_check.returncode, "stdout": pip_check.stdout.strip(),
                          "stderr": pip_check.stderr.strip()}
    if pip_check.returncode != 0:
        issues.append(f"pip check failed: {pip_check.stdout.strip() or pip_check.stderr.strip()}")
    versions = package_versions()
    missing = [package for package in PACKAGES if versions[package] is None]
    if missing:
        issues.append(f"Missing packages: {missing}")
    global_kernels = Path.home() / ".local/share/jupyter/kernels"
    clash = sorted(name.name for name in global_kernels.glob("lti-*")) if global_kernels.is_dir() else []
    if clash:
        issues.append(f"The stand kernelspecs must not live in the global directory: {clash}")
    for name, document in kernelspec_document(root).items():
        spec = layout["kernels"] / name / "kernel.json"
        if not spec.is_file():
            issues.append(f"Missing kernelspec {spec}")
            continue
        live = read_json(spec)
        if live != document:
            issues.append(f"Kernelspec {name} differs from the stand layout: {live.get('argv')}")
    if not layout["provenance"].is_file():
        issues.append(f"Missing wheel provenance {layout['provenance']}")
    else:
        provenance = read_json(layout["provenance"])
        wheel = Path(provenance["wheelPath"])
        if not wheel.is_file():
            issues.append(f"Missing built wheel {wheel}")
        elif digest(wheel) != provenance["wheelSha256"]:
            issues.append("The built wheel digest differs from the recorded provenance")
    installed = subprocess.run([sys.executable, "-B", "-c",
                                "import json, live_trading_indicators as lti;"
                                "print(json.dumps({'file': lti.__file__, 'version': lti.__version__}))"],
                               capture_output=True, text=True, cwd=str(layout["root"]),
                               env={**os.environ, "PYTHONPATH": "", "HOME": str(layout["kernelHome"])}, check=False)
    if installed.returncode != 0:
        issues.append(f"Installed LTI import failed outside the checkout: {installed.stderr.strip()}")
    else:
        payload = json.loads(installed.stdout)
        checks["installedLibrary"] = payload
        if not Path(payload["file"]).resolve().is_relative_to(layout["venv"]):
            issues.append(f"Installed LTI is outside the stand venv: {payload['file']}")
    config_file = layout["kernelHome"] / ".lti/config.json"
    if not config_file.is_file():
        issues.append(f"Missing stand LTI configuration {config_file}")
    elif read_json(config_file)["quotation_database"] != str(layout["root"] / MAIN_DATABASE):
        issues.append("The stand LTI configuration does not point at the main quotation database")
    main = layout["root"] / MAIN_DATABASE
    if not main.is_file():
        issues.append(f"Missing main quotation database {main}")
    else:
        sidecars = database_sidecars(main)
        summary = database_summary(main, limit=200, immutable=not sidecars)
        checks["mainDatabase"] = {key: summary[key] for key in
                                  ("path", "bytes", "mtimeNs", "sha256", "integrity", "configVersion",
                                   "rowGroups", "sidecarFiles")}
        if summary["integrity"] != [("ok",)]:
            issues.append(f"Main database integrity failed: {summary['integrity']}")
        version = str(summary["configVersion"]), str(summary["configRevision"] or 0)
        if version not in (("3", "0"), ("4", "2")):
            issues.append(f"Unsupported main database format: {version}")
        if sidecars:
            issues.append(f"Main database has sidecar files: {sidecars}")
    checks["standLock"] = "held by verify"
    autostart = [str(hit) for directory in (Path.home() / ".config/autostart", Path.home() / ".config/systemd/user")
                 if directory.is_dir() for hit in directory.glob("*lti*")]
    if autostart:
        issues.append(f"Unexpected autostart entries reference the stand: {autostart}")
    return {"ready": not issues, "issues": issues, "checks": checks,
            "state": _registry_state(root, versions, checks)}


def _registry_state(root, versions, checks):
    """Simplified readiness registry: paths, interpreter, kernelspecs, versions, database identity."""
    layout = paths(root)
    kernelspecs = {}
    for name in kernelspec_document(root):
        spec = layout["kernels"] / name / "kernel.json"
        kernelspecs[name] = {"file": str(spec), "exists": spec.is_file(),
                             **({"argv": read_json(spec)["argv"]} if spec.is_file() else {})}
    library = dict(checks.get("installedLibrary", {}))
    if layout["provenance"].is_file():
        provenance = read_json(layout["provenance"])
        library.update({"mode": "installed", "commit": provenance.get("commit"),
                        "libraryTree": provenance.get("libraryTree"), "wheel": provenance.get("wheel"),
                        "wheelSha256": provenance.get("wheelSha256")})
    main = layout["root"] / MAIN_DATABASE
    quotation = {"path": str(main), "exists": main.is_file()}
    if main.is_file():
        stat_value = main.stat()
        quotation.update({"bytes": stat_value.st_size, "mtimeNs": stat_value.st_mtime_ns,
                          **{key: checks["mainDatabase"][key] for key in
                             ("sha256", "integrity", "configVersion", "rowGroups", "sidecarFiles")
                             if "mainDatabase" in checks}})
    return {
        "schemaVersion": SCHEMA_VERSION,
        "note": "Simplified readiness registry per the 2026-11-28 revision. Backup, restore and recovery "
                "are excluded by the user decision; files left on disk by earlier revisions are retained.",
        "root": str(layout["root"]), "python": str(layout["python"]),
        "pythonVersion": ".".join(map(str, sys.version_info[:3])),
        "paths": {role: str(layout[role]) for role in sorted(DIRECTORY_ROLES)},
        "kernelspecs": kernelspecs,
        "ltiConfig": str(layout["kernelHome"] / ".lti/config.json"),
        "serverConfig": str(layout["jupyterConfig"] / "jupyter_server_config.py"),
        "library": library, "packages": versions,
        "quotationDatabase": quotation,
        "freezeFile": str(layout["freeze"]), "lock": str(layout["lock"]),
    }


def verify(root):
    layout = paths(root)
    try:
        with stand_lock(root):
            result = _check_readiness(root)
            state = result.pop("state")
            state.update({"ready": result["ready"], "verifyResult": "ok" if result["ready"] else "failed",
                          "verifiedAt": utc_now(), "verifyIssues": result["issues"],
                          "verifyChecks": result["checks"], "hardware": hardware(layout["data"])})
            write_json(layout["registry"], state)
    except (OSError, RuntimeError, ValueError, sqlite3.DatabaseError) as error:
        result = {"ready": False, "issues": [str(error)]}
    print(json.dumps({"ready": result["ready"], "issues": result["issues"],
                      "registry": str(layout["registry"])}, indent=2))
    return 0 if result["ready"] else 1


def run_verify(layout):
    """Report readiness through the stand interpreter itself, so the recorded identity is exact."""
    environment = {**clean_environment(), "PYTHONPATH": str(REPO), "TZ": "UTC"}
    argv = [str(layout["python"]), "-B", "-m", "tools.notebooks.environment", "verify", "--root",
            str(layout["root"])]
    print(" ".join(argv), flush=True)
    return subprocess.run(argv, env=environment, cwd=str(REPO)).returncode


PROBE_SCRIPT = """
import importlib.metadata
import json


def version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


missing = [name for name in PACKAGES if version(name) is None]
try:
    import live_trading_indicators
except ModuleNotFoundError as error:
    missing.append(f"live_trading_indicators ({error})")
print(json.dumps(missing))
"""


def installed_probe(layout):
    """Return the packages the stand interpreter cannot import."""
    script = PROBE_SCRIPT.replace("PACKAGES", repr(list(PACKAGES)))
    result = subprocess.run([str(layout["python"]), "-B", "-c", script], capture_output=True, text=True,
                            env=clean_environment(), check=False)
    if result.returncode != 0:
        return list(PACKAGES)
    return json.loads(result.stdout)


def setup_stand(root, checkout, source_ref, base_python=None, install_missing=False):
    """Prepare the stand idempotently; a healthy environment is reused, never silently changed."""
    layout = paths(root)
    layout["root"].mkdir(parents=True, exist_ok=True)
    with stand_lock(root) as handle:
        _setup_stand(root, checkout, source_ref, base_python, install_missing, handle.fileno())
    return run_verify(layout)


def _setup_stand(root, checkout, source_ref, base_python, install_missing, lock_fd):
    layout = paths(root)
    occupied = sorted(entry.name for entry in layout["root"].iterdir()) if layout["root"].exists() else []
    occupied = [name for name in occupied if name != layout["lock"].name]
    if occupied and not layout["python"].exists():
        raise RuntimeError(f"Stand root is occupied without a venv; not overwriting: {occupied}")
    for role in ("raw", "sources", "timeframeData", "results", "logs", "runs", "inventory", "kernelHome",
                 "jupyterData", "jupyterConfig", "wheels"):
        layout[role].mkdir(parents=True, exist_ok=True)
    if layout["python"].exists():
        missing = installed_probe(layout)
        if missing and not install_missing:
            raise RuntimeError(f"The existing stand environment lacks {missing}; "
                               f"rerun setup with --install-missing to change it deliberately")
        if missing:
            requirements = REPO / "tools/notebooks/requirements.in"
            argv = [str(layout["python"]), "-m", "pip", "install", "-r", str(requirements)]
            if run_logged(argv, clean_environment(), layout["root"], layout["root"] / "setup-install-missing.log") \
                    != 0:
                raise RuntimeError("Installation failed; see setup-install-missing.log")
        else:
            print(f"Reusing the existing stand environment at {layout['venv']}; no packages were installed",
                  flush=True)
    else:
        base = base_python or sys.executable
        if run_logged([base, "-B", "-m", "venv", str(layout["venv"])], clean_environment(), layout["root"],
                      layout["root"] / "setup-venv.log") != 0:
            raise RuntimeError("venv creation failed; see setup-venv.log")
        requirements = REPO / "tools/notebooks/requirements.in"
        steps = [[str(layout["python"]), "-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel"],
                 [str(layout["python"]), "-m", "pip", "install", "-r", str(requirements)]]
        for index, argv in enumerate(steps, start=1):
            if run_logged(argv, clean_environment(), layout["root"], layout["root"] / f"setup-install-{index}.log") \
                    != 0:
                raise RuntimeError(f"Installation failed: {' '.join(argv)}; see setup-install-{index}.log")
    if layout["provenance"].exists() and Path(read_json(layout["provenance"])["wheelPath"]).exists():
        provenance = read_json(layout["provenance"])
        print(f"Reusing the built wheel {provenance['wheel']}", flush=True)
    else:
        provenance = build_wheel(root, checkout, source_ref)
    library = subprocess.run([str(layout["python"]), "-B", "-c", "import live_trading_indicators"],
                             capture_output=True, text=True, env=clean_environment(), check=False)
    if library.returncode != 0:
        if run_logged([str(layout["python"]), "-m", "pip", "install", "--no-deps", provenance["wheelPath"]],
                      clean_environment(), layout["root"], layout["root"] / "setup-install-3.log") != 0:
            raise RuntimeError("Installing the built wheel failed; see setup-install-3.log")
    write_server_config(root)
    write_json(layout["kernelHome"] / ".lti/config.json", lti_home_config(root))
    for name, document in kernelspec_document(root).items():
        directory = layout["kernels"] / name
        directory.mkdir(parents=True, exist_ok=True)
        write_json(directory / "kernel.json", document)
    freeze = subprocess.run([str(layout["python"]), "-m", "pip", "freeze"], capture_output=True, text=True,
                            check=True, env=clean_environment())
    layout["freeze"].write_text(freeze.stdout, encoding="utf-8")
    environment = {**clean_environment(), "LTI_STAND_ROOT": str(layout["root"]),
                   "HOME": str(layout["kernelHome"]), "PYTHONPATH": str(REPO), "TZ": "UTC",
                   "LTI_STAND_LOCK_FD": str(lock_fd)}
    if run_logged([str(layout["python"]), "-B", "-m", "tools.notebooks.environment", "_init-database"],
                  environment, str(REPO), layout["root"] / "setup-database.log", pass_fds=(lock_fd,)) != 0:
        raise RuntimeError("Main database initialization failed; see setup-database.log")
    write_json(layout["root"] / "setup.json", {"status": "ok", "preparedAt": utc_now(), "root": str(layout["root"]),
                                               "basePython": base_python or sys.executable,
                                               "venvPython": str(layout["python"]),
                                               "requirements": str(REPO / "tools/notebooks/requirements.in"),
                                               "wheel": provenance["wheelPath"],
                                               "sourceCommit": provenance["commit"],
                                               "process": process_identity()})
    print(f"Stand prepared at {layout['root']}", flush=True)


def lab(root, checkout=None, port=None):
    layout = paths(root)
    environment, _ = stand_environment(root, layout["root"] / "runs" / "lab-runtime")
    environment["LTI_STAND_ROOT"] = str(layout["root"])
    argv = [str(layout["python"]), "-B", "-m", "jupyterlab", "--no-browser",
            f"--ServerApp.port={port or 8888}"]
    print("JupyterLab binds 127.0.0.1 with a generated token; the token is printed by Jupyter, not stored.",
          flush=True)
    return subprocess.run(argv, env=environment, cwd=str(Path(checkout or Path.cwd()).resolve())).returncode


def scrub(text):
    return re.sub(r"(token=)[A-Za-z0-9_\-]+", r"\1<redacted>", text)


def lab_trial(root, output, checkout=None, timeout=180):
    """Start the stand JupyterLab, confirm loopback and token auth, then shut it down; tokens are not stored."""
    layout = paths(root)
    output = Path(output).resolve()
    if output.exists():
        raise RuntimeError(f"The trial output directory must be new: {output}")
    output.mkdir(parents=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    environment, _ = stand_environment(root, output / ".runtime", checkout=checkout)
    environment["LTI_STAND_ROOT"] = str(layout["root"])
    raw_log = output / "server-output.unstored.log"
    argv = [str(layout["python"]), "-B", "-m", "jupyterlab", "--no-browser", f"--ServerApp.port={port}"]
    status_code = None
    login_page = None
    reason = ""
    with raw_log.open("wb") as log:
        server = subprocess.Popen(argv, env=environment, cwd=str(Path(checkout or REPO).resolve()), stdout=log,
                                  stderr=subprocess.STDOUT, start_new_session=True)
        identity = process_identity(server.pid)
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if server.poll() is not None:
                    reason = f"server exited early with {server.returncode}"
                    break
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as response:
                        status_code = response.status
                    break
                except urllib.error.HTTPError as error:
                    status_code = error.code
                    break
                except (ConnectionResetError, ConnectionRefusedError, urllib.error.URLError, TimeoutError):
                    time.sleep(1.0)
            listener = subprocess.run(["ss", "-ltnH"], capture_output=True, text=True, check=False).stdout
            lines = [line.strip() for line in listener.splitlines() if len(line.split()) > 3
                     and line.split()[3].endswith(f":{port}")]
            loopback_only = bool(lines) and all(line.split()[3].startswith("127.0.0.1:") for line in lines)
            if status_code == 403:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/login", timeout=5) as response:
                    login_page = response.status
            server.terminate()
            exit_code = server.wait(timeout=60)
        finally:
            if server.poll() is None:
                os.killpg(os.getpgid(server.pid), signal.SIGKILL)
                server.wait(timeout=30)
    require_session_exited(identity)
    diagnostics = scrub(raw_log.read_text(encoding="utf-8", errors="replace"))
    raw_log.unlink()
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
            released = True
        except OSError:
            released = False
    checks = {"statusWithoutToken": status_code, "loginPage": login_page, "loopbackOnly": loopback_only,
              "listenerLines": lines, "portReleased": released, "tokenRecorded": False,
              "serverOutputStored": False, "reason": reason}
    if not loopback_only:
        raise RuntimeError(f"The trial server is not loopback only: {diagnostics[-2000:]}")
    if status_code != 403:
        raise RuntimeError(f"The trial server did not enforce authentication ({status_code}): {reason}")
    if exit_code != 0:
        raise RuntimeError(f"The trial server exited {exit_code}: {reason}")
    (output / "server-output.scrubbed.log").write_text(diagnostics[-4000:], encoding="utf-8")
    write_json(output / "lab-trial.json", {"status": "ok", "triedAt": utc_now(), "process": identity,
                                           "exitCode": exit_code, "port": port, "checks": checks,
                                           "command": argv, "config": str(layout["jupyterConfig"])})
    print(f"Trial server on 127.0.0.1:{port} answered {status_code} without a token and shut down cleanly",
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def add_root(target):
        target.add_argument("--root", type=Path, required=True)

    setup = sub.add_parser("setup", help="Create the persistent stand: venv, packages, wheel, kernelspecs, database")
    add_root(setup)
    setup.add_argument("--checkout", type=Path, default=REPO)
    setup.add_argument("--source-ref", default="HEAD", help="Recorded accepted revision to build LTI from")
    setup.add_argument("--base-python", default=None, help="Interpreter used to create the venv")
    setup.add_argument("--install-missing", action="store_true",
                       help="Deliberately install into an existing stand environment that lacks packages")

    verify_parser = sub.add_parser("verify", help="Readiness only: never installs, downloads quotes or changes a DB")
    add_root(verify_parser)

    hardware_parser = sub.add_parser("hardware", help="Collect the real machine configuration")
    add_root(hardware_parser)
    hardware_parser.add_argument("--output", type=Path)

    inventory_parser = sub.add_parser("inventory", help="Read-only identity of named databases")
    add_root(inventory_parser)
    inventory_parser.add_argument("--database", type=Path, action="append", required=True)
    inventory_parser.add_argument("--note", action="append")

    lab_parser = sub.add_parser("lab", help="Run JupyterLab on loopback with token auth (foreground)")
    add_root(lab_parser)
    lab_parser.add_argument("--checkout", type=Path, default=None, help="Directory with the notebooks to open")
    lab_parser.add_argument("--port", type=int)

    trial_parser = sub.add_parser("lab-trial", help="Start, check and stop a trial JupyterLab without secrets")
    add_root(trial_parser)
    trial_parser.add_argument("--output", type=Path, required=True)
    trial_parser.add_argument("--checkout", type=Path)

    tape_parser = sub.add_parser("make-tape", help="Write a deterministic synthetic control tape")
    tape_parser.add_argument("--output", type=Path, required=True)
    tape_parser.add_argument("--symbol", default="synthetic-control")
    tape_parser.add_argument("--start", default="2022-06-25", help="UTC date of the first whole day")
    tape_parser.add_argument("--table", action="append", required=True,
                             help="cadence:days, e.g. --table 1m:1 --table 1h:3")

    smoke_parser = sub.add_parser("smoke", help="Fresh kernel: NumPy/Numba/Matplotlib and OHLCV().plot()")
    add_root(smoke_parser)
    smoke_parser.add_argument("--output", type=Path, required=True)
    smoke_parser.add_argument("--checkout", type=Path)
    smoke_parser.add_argument("--library", choices=["installed", "src"], default="installed")
    smoke_parser.add_argument("--kernel", default=KERNEL_STAND)

    inspect_parser = sub.add_parser("inspect", help="Independently re-read a smoke run and decode its PNG")
    add_root(inspect_parser)
    inspect_parser.add_argument("--output", type=Path, required=True)

    load_parser = sub.add_parser("load", help="Managed writer: write bounded quotes through the public LTI path")
    add_root(load_parser)
    load_parser.add_argument("--tape", type=Path, required=True)
    load_parser.add_argument("--database", type=Path, required=True)
    load_parser.add_argument("--output", type=Path, required=True)
    load_parser.add_argument("--crash-after-days", type=int,
                             help="Controlled abnormal exit after N confirmed days; never the main database")
    load_parser.add_argument("--pause-after-days", type=int,
                             help="Hold the writer at N confirmed days so the lock lifetime can be checked")
    load_parser.add_argument("--pause-seconds", type=float, default=20.0)
    load_parser.add_argument("--checkout", type=Path)
    load_parser.add_argument("--allow-existing", action="store_true",
                             help="Continue a confirmed load into an existing retained database")

    read_parser = sub.add_parser("read-db", help="Independent read-only SQLite role (no LTI, no network)")
    add_root(read_parser)
    read_parser.add_argument("--tape", type=Path, required=True)
    read_parser.add_argument("--database", type=Path, required=True)
    read_parser.add_argument("--output", type=Path, required=True)

    observe_parser = sub.add_parser("observe", help="Fresh kernel reads the retained database with no fetch")
    add_root(observe_parser)
    observe_parser.add_argument("--tape", type=Path, required=True)
    observe_parser.add_argument("--database", type=Path, required=True)
    observe_parser.add_argument("--output", type=Path, required=True)
    observe_parser.add_argument("--kernel", default=KERNEL_STAND)
    observe_parser.add_argument("--checkout", type=Path)
    observe_parser.add_argument("--coverage", choices=["all", "confirmed"], default="all",
                                help="confirmed: read only the days a crashed writer confirmed")

    cleanup_parser = sub.add_parser("cleanup", help="Remove only transient runtime files of a run")
    add_root(cleanup_parser)
    cleanup_parser.add_argument("--output", type=Path, required=True)

    writer = sub.add_parser("_writer-kernel", help=argparse.SUPPRESS)
    writer.add_argument("--tape", type=Path, required=True)
    writer.add_argument("--database", type=Path, required=True)
    writer.add_argument("--crash-after-days", type=int)
    writer.add_argument("--pause-after-days", type=int)
    writer.add_argument("--pause-seconds", type=float, default=20.0)

    sub.add_parser("_smoke-kernel", help=argparse.SUPPRESS).add_argument("--kernel", default=KERNEL_STAND)
    sub.add_parser("_observe-kernel", help=argparse.SUPPRESS).add_argument("--kernel", default=KERNEL_STAND)
    sub.add_parser("_init-database", help=argparse.SUPPRESS)

    args = parser.parse_args()
    if args.command == "setup":
        return setup_stand(args.root, args.checkout.resolve(), args.source_ref, args.base_python,
                           args.install_missing)
    if args.command == "verify":
        return verify(args.root)
    if args.command == "hardware":
        payload = hardware(paths(args.root)["data"])
        if args.output:
            write_json(args.output, payload)
        print(json.dumps(payload, indent=2))
        return 0
    if args.command == "inventory":
        inventory(args.root, args.database, args.note)
        return 0
    if args.command == "lab":
        return lab(args.root, args.checkout, args.port)
    if args.command == "lab-trial":
        lab_trial(args.root, args.output, args.checkout)
        return 0
    if args.command == "make-tape":
        tables = []
        for item in args.table:
            name, _, days = item.partition(":")
            if name not in CADENCE_MS or not days.isdigit() or not 0 < int(days) <= MAX_TAPE_DAYS:
                raise ValueError(f"Invalid --table {item!r}; use cadence:days such as 1m:1")
            tables.append((name, int(days)))
        tape = make_tape(args.output, args.symbol, args.start, tables)
        print(json.dumps({"tape": str(args.output), "kind": tape["kind"],
                          "tables": {CADENCE_NAMES[int(key)]: len(value)
                                     for key, value in tape["tables"].items()}}))
        return 0
    if args.command == "smoke":
        smoke(args.root, args.output, args.checkout, args.library, args.kernel)
        return 0
    if args.command == "inspect":
        inspect_run(args.root, args.output)
        return 0
    if args.command == "load":
        load(args.root, args.tape, args.database, args.output, args.crash_after_days, args.pause_after_days,
             args.pause_seconds, args.checkout, args.allow_existing)
        return 0
    if args.command == "read-db":
        read_database(args.root, args.tape, args.database, args.output)
        return 0
    if args.command == "observe":
        observe(args.root, args.tape, args.database, args.output, args.kernel, args.checkout, args.coverage)
        return 0
    if args.command == "cleanup":
        cleanup_run(args.root, args.output)
        return 0
    if args.command == "_writer-kernel":
        payload = writer_kernel(args.tape, args.database, args.crash_after_days, args.pause_after_days,
                                args.pause_seconds)
        write_json(Path(os.environ["LTI_STAND_RUN"]) / "writer-kernel-result.json", payload)
        return 0
    if args.command == "_smoke-kernel":
        smoke_kernel_main(args.kernel)
        return 0
    if args.command == "_observe-kernel":
        observe_kernel_main(args.kernel)
        return 0
    if args.command == "_init-database":
        write_json(Path(os.environ["LTI_STAND_ROOT"]) / "setup-database.json", init_database(stand_root_from_env()))
        return 0
    raise AssertionError(f"Unhandled command {args.command}")


if __name__ == "__main__":
    sys.exit(main())
