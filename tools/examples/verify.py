"""Process and artifact receipts, including a reader independent of LTI."""

from base64 import b64decode
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import socket
import sqlite3
import struct
import sys
import zlib

from .snapshot import CADENCE, DAY, FIELDS, digest, load_snapshot, quote_tables, sha256, write_json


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
            raise PermissionError(f"Network blocked during snapshot replay: {event}")

    sys.addaudithook(deny)
    try:
        socket.getaddrinfo("localhost", 80)
    except PermissionError:
        return
    raise RuntimeError("The network guard did not reject DNS")


def read_json(path):
    return json.loads(path.read_bytes())


def notebook_images(notebook):
    cells = read_json(notebook)["cells"]
    if any(output["output_type"] == "error" for cell in cells for output in cell.get("outputs", [])):
        raise ValueError("The saved notebook has an error output")
    if any(type(cell.get("execution_count")) is not int for cell in cells if cell["cell_type"] == "code"):
        raise ValueError("The saved notebook contains an unexecuted code cell")
    for index, cell in enumerate(cells):
        tags = cell.get("metadata", {}).get("tags", [])
        if "showcase-example" not in tags:
            continue
        example = cell["metadata"]["showcase"]["example"]
        if f"showcase:{example}" not in tags:
            raise ValueError(f"Chart cell was not executed or is tagged incorrectly: {example}")
        outputs = cell["outputs"]
        png, = [b64decode(output["data"]["image/png"], validate=True)
                for output in outputs if "image/png" in output.get("data", {})]
        text = "".join("".join(output.get("text", "")) for output in outputs if output["output_type"] == "stream")
        details, = [json.loads(line.removeprefix("SHOWCASE ")) for line in text.splitlines()
                    if line.startswith("SHOWCASE ")]
        if details["example"] != example or details["status"] != "ok":
            raise ValueError(f"Chart identity mismatch: {example}")
        yield {"cellId": cell["id"], "cellIndex": index, **details}, png


def check_outputs(output, index):
    notebook = output / "executed.ipynb"
    if digest(notebook) != index["notebookSha256"]:
        raise ValueError("Notebook SHA-256 mismatch")
    metadata = read_json(notebook)["metadata"]["showcase"]
    if any(metadata[key] != index[key] for key in ("profile", "snapshotSha256", "sourceIdentity")):
        raise ValueError("Notebook and index identify different executions")
    names = set()
    for record, (details, png) in zip(index["examples"], notebook_images(notebook), strict=True):
        if any(record[key] != value for key, value in details.items()) or record["example"] in names:
            raise ValueError("Notebook/index chart identity mismatch")
        if sha256(png) != record["sha256"] or (output / record["image"]).read_bytes() != png:
            raise ValueError(f"Notebook/index/PNG bytes differ for {record['example']}")
        names.add(record["example"])


def post_exit(output, snapshot):
    run = read_json(output / "run.json")
    for process in ("parent", "producer", "kernel"):
        require_session_exited(run[process])
    if run["producerExit"] != 0 or run["snapshotSha256"] != digest(snapshot):
        raise ValueError("Process result or snapshot digest differs")
    if digest(output / "cache.sqlite3") != run["databaseSha256"]:
        raise ValueError("SQLite changed after the launcher readback")
    return run


def read_db(path, output):
    block_network()
    run = post_exit(output, path)
    snapshot = load_snapshot(path)
    groups = defaultdict(list)
    for timeframe, rows in quote_tables(snapshot, run["profile"]).items():
        for row in rows:
            groups[CADENCE[timeframe], row[0] // DAY].append(row)

    database = output / "cache.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, isolation_level=None)) as connection:
        connection.execute("PRAGMA query_only = ON")
        integrity = connection.execute("PRAGMA integrity_check").fetchall()
        version = connection.execute("SELECT value FROM config WHERE name='version'").fetchone()
        revision = connection.execute("SELECT value FROM config WHERE name='revision'").fetchone()
        series_schema = (version, revision) == (("4",), ("2",))
        if integrity != [("ok",)] or not (series_schema or (version, revision) == (("3",), None)):
            raise ValueError(f"Unexpected SQLite integrity/schema: {integrity}, {version}, {revision}")
        try:
            connection.execute("CREATE TABLE showcase_write_probe (value INTEGER)")
        except sqlite3.OperationalError as err:
            if err.sqlite_errorcode != sqlite3.SQLITE_READONLY:
                raise
            rejection = str(err)
        else:
            raise RuntimeError("The query-only connection accepted a write")

        fields = "source, symbol, timeframe, day, compression_type, time, open, high, low, close, volume"
        sql = f"SELECT {fields}, '', '{{}}' FROM quotes"
        if series_schema:
            sql = (f"SELECT {fields}, market_id, series_params FROM quotes JOIN series USING (series_id) "
                   f"UNION ALL SELECT {fields}, '', '{{}}' FROM quotes_legacy")
        counts, days = defaultdict(int), []
        for source, symbol, timeframe, day, compression, *data in connection.execute(sql + " ORDER BY 3, 4"):
            *blobs, market_id, params = data
            if (source, symbol, compression, market_id, params) != (
                    "showcase_snapshot", snapshot["symbol"].lower(), 1, "", "{}"):
                raise ValueError(f"Unexpected SQLite key or compression: {source}, {symbol}, {compression}")
            expected = groups.pop((timeframe, day))
            hashes = {}
            for i, (field, blob) in enumerate(zip(FIELDS, blobs, strict=True)):
                code = "q" if field == "time" else "d"
                raw = zlib.decompress(blob)
                packing = struct.Struct(f"={len(expected)}{code}")
                actual = packing.unpack(raw)
                if any(value != row[i] for value, row in zip(actual, expected, strict=True)):
                    raise ValueError(f"SQLite values differ from snapshot: {timeframe}, {day}, {field}")
                hashes[field] = sha256(raw)
            counts[timeframe] += len(expected)
            days.append({"timeframeMs": timeframe, "epochDay": day, "rows": len(expected), "fieldSha256": hashes})
        if groups:
            raise ValueError(f"SQLite is missing timeframe/day keys: {list(groups)}")
        query_only = connection.execute("PRAGMA query_only").fetchone() == (1,)

    if "live_trading_indicators" in sys.modules:
        raise RuntimeError("The SQLite reader imported LTI")
    after = digest(database)
    if after != run["databaseSha256"] or not query_only:
        raise ValueError("The reader changed the SQLite file or disabled query_only")
    write_json(output / "sqlite-reader.json",
               {"process": process_identity(), "completedAt": datetime.now(UTC).isoformat(), "status": "ok",
                "dbSha256": after, "integrity": "ok", "queryOnly": query_only, "writeRejected": rejection,
                "networkBlocked": True, "adapterImported": False, "rowsByCadenceMs": counts, "days": days})


def observe(path, output):
    block_network()
    run = post_exit(output, path)
    if not (output / "sqlite-reader.json").is_file():
        raise RuntimeError("Run the independent SQLite reader first")

    from .render import RefusingSource, compare_public, pool, span

    snapshot = load_snapshot(path)
    observer = RefusingSource(min(rows[0][0] for rows in snapshot["bars"].values()))
    results = {}
    for timeframe, rows in quote_tables(snapshot, run["profile"]).items():
        indicators = pool(observer, output, *span(rows, timeframe))
        results[timeframe] = compare_public(indicators, snapshot["symbol"], timeframe, rows)

    after = digest(output / "cache.sqlite3")
    if after != run["databaseSha256"] or observer.fetches:
        raise ValueError("Observer changed the cache or fetched from the source")
    write_json(output / "observer.json",
               {"process": process_identity(), "completedAt": datetime.now(UTC).isoformat(), "status": "ok",
                "dbSha256": after, "networkBlocked": True, "source": "RefusingSource", "fetches": observer.fetches,
                "rows": results, "fields": list(FIELDS)})


def seal(path, output):
    run = post_exit(output, path)
    for name in ("sqlite-reader.json", "observer.json"):
        receipt = read_json(output / name)
        require_exited(receipt["process"])
        if receipt["status"] != "ok" or receipt["dbSha256"] != run["databaseSha256"]:
            raise ValueError(f"SQLite receipt mismatch: {name}")
    index = read_json(output / "index.json")
    if any(index[key] != run[key] for key in ("profile", "sourceIdentity", "snapshotSha256", "notebookSha256")):
        raise ValueError("Run/index identity mismatch")
    check_outputs(output, index)
    names = ("executed.ipynb", "index.json", "run.json", "cache.sqlite3", "kernel.json", "transport.json",
             "sqlite-reader.json", "observer.json")
    write_json(output / "seal.json",
               {"status": "ok", "process": process_identity(), "completedAt": datetime.now(UTC).isoformat(),
                "snapshotSha256": run["snapshotSha256"], "sourceIdentity": run["sourceIdentity"],
                "artifacts": {name: digest(output / name) for name in names},
                "examples": len(index["examples"])})
