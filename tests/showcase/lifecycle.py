"""Separate producer, kernel, raw-reader and post-parent observer stages."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from artifacts import assert_index, read_json
from tape import DAY, DURATIONS, FIELDS, SMALL_NAMES, digest, write_snapshot

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[2]


def write(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def gone(pid):
    return not Path(f"/proc/{pid}").exists()


def assert_network_blocked():
    try:
        sys.audit("socket.getaddrinfo", "198.51.100.1", 443, 0, 0, 0)
    except RuntimeError as error:
        assert "Showcase network blocked" in str(error)
    else:
        raise AssertionError("offline network guard was not installed")


def child(python, cwd, stage, *args):
    argv = [str(python), "-B", str(SCRIPT), stage, *map(str, args)]
    with (cwd / f"{stage}.log").open("wb") as log:
        process = subprocess.Popen(argv, cwd=cwd, stdout=log, stderr=subprocess.STDOUT)
        try:
            rc = process.wait(timeout=220)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        finally:
            write(cwd / f"{stage}-process.json", {
                "argv": argv, "cwd": str(cwd), "pid": process.pid, "exit": process.returncode,
                "gone": gone(process.pid),
            })
    assert rc == 0, (cwd / f"{stage}.log").read_text()
    assert gone(process.pid)
    return process.pid


def producer(directory, snapshot):
    from public_small import export, run_kernel
    commit = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    source = {name: digest((ROOT / "tests/showcase" / name).read_bytes())
              for name in ("public_small.py", "lifecycle.py", "tape.py", "offline/sitecustomize.py")}
    run_kernel(directory, snapshot, source)
    metadata = read_json(directory / "executed.ipynb")["metadata"]["showcase"]
    export(directory, commit, metadata)


def check_storage(directory, snapshot_path, *, product=False):
    # This process must not import LTI or load the quotation transport/loader.
    assert_network_blocked()
    import bz2
    import zlib

    import numpy as np

    snapshot = read_json(snapshot_path)
    expected = {
        (tf_ms, day): np.asarray(rows[begin:begin + DAY // tf_ms], dtype=object)
        for tf, rows in snapshot["bars"].items() for tf_ms in [DURATIONS[tf]]
        for begin in range(0, len(rows), DAY // tf_ms)
        for day in [rows[begin][0] // DAY]
    }
    database = directory / "cache.sqlite3"
    sha_before = digest(database.read_bytes())
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        assert db.execute("PRAGMA query_only").fetchone() == (1,)
        integrity = db.execute("PRAGMA integrity_check").fetchone()
        quick = db.execute("PRAGMA quick_check").fetchone()
        assert integrity == quick == ("ok",)
        try:
            db.execute("CREATE TABLE forbidden_write (id INTEGER)")
        except sqlite3.OperationalError as error:
            rejection = str(error)
            assert "readonly" in rejection.lower()
        else:
            raise AssertionError("reader was able to write SQLite")
        records = []
        for source, symbol, tf_ms, day, compression, *blobs in db.execute(
            "SELECT source, symbol, timeframe, day, compression_type, time, open, high, low, close, volume "
            "FROM quotes JOIN series USING (series_id) ORDER BY timeframe, day"
        ):
            if not product:
                assert source == "scenario_local" and symbol == snapshot["symbol"], (source, symbol)
                assert compression == 0, "controlled harness requested uncompressed storage"
            decompressor = {0: bytes, 1: zlib.decompress, 2: bz2.decompress}
            if compression == 3:
                from lz4.frame import decompress
            else:
                decompress = decompressor[compression]
            oracle = expected.pop((tf_ms, day))
            hashes = {}
            for i, (field, blob) in enumerate(zip(FIELDS, blobs, strict=True)):
                dtype = "int64" if i == 0 else "float64"
                field_bytes = decompress(blob)
                actual = np.frombuffer(field_bytes, dtype=dtype)
                np.testing.assert_array_equal(actual, oracle[:, i].astype(dtype), err_msg=field)
                hashes[field] = digest(field_bytes)
            records.append(dict(source=source, symbol=symbol, timeframeMs=tf_ms, day=day,
                                fields=hashes, rows=len(oracle)))
    assert {record["timeframeMs"] for record in records} == set(DURATIONS.values())
    if not product:
        assert not expected, sorted(expected)
    assert not any(name == "live_trading_indicators" or name.startswith("live_trading_indicators.")
                   for name in sys.modules), "reader imported the product"
    assert digest(database.read_bytes()) == sha_before
    name = "independent-sqlite-reader.json" if product else "sqlite-reader.json"
    write(directory / name, dict(integrity=integrity[0], quickCheck=quick[0],
          queryOnly=True, writeRejection=rejection, sha256=sha_before, records=records))


def parent(directory, snapshot):
    pid = child(sys.executable, directory, "producer", directory, snapshot)
    kernel = read_json(directory / "kernel.json")
    assert kernel["exit"] == 0 and kernel["session"] and gone(kernel["pid"])
    child(sys.executable, directory, "read-db", directory, snapshot)
    assert gone(pid) and gone(kernel["pid"])
    assert (directory / "cache.sqlite3").is_file()


def observe(directory, snapshot_path, parent_pid):
    from support.environment import TestEnvironment
    import numpy as np

    assert_network_blocked()
    assert gone(int(parent_pid)), "observer started before parent exited"
    environment = TestEnvironment()
    from public_small import fields_digest, new_pool
    snapshot = read_json(snapshot_path)
    database = directory / "cache.sqlite3"
    pool, refusing = new_pool(snapshot, database, refusing=True)
    fields_by_timeframe = {}
    try:
        for tf, rows in snapshot["bars"].items():
            out = pool.OHLCV(snapshot["symbol"], tf)
            columns = [out.data[field] for field in FIELDS]
            fields_by_timeframe[tf] = fields_digest(columns)
            for i, (field, column) in enumerate(zip(FIELDS, columns, strict=True)):
                expected = np.array([row[i] for row in rows], dtype="int64" if i == 0 else "float64")
                actual = column.astype("int64") if i == 0 else column
                np.testing.assert_array_equal(actual, expected, err_msg=field)
        assert refusing.fetches == 0
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()
        environment.close()
    write(directory / "observer.json", {"parent": int(parent_pid), "fetches": refusing.fetches,
          "fields": fields_by_timeframe, "sha256": digest(database.read_bytes())})


def controlled_run(directory, python, version):
    snapshot = directory / "snapshot.json"
    write_snapshot(snapshot)
    parent_pid = child(python, directory, "parent", directory, snapshot)
    database = directory / "cache.sqlite3"
    inode = database.stat().st_ino
    sha = digest(database.read_bytes())
    child(python, directory, "observe", directory, snapshot, parent_pid)
    assert database.stat().st_ino == inode
    receipts = {name: read_json(directory / f"{name}.json")
                for name in ("kernel", "sqlite-reader", "observer")}
    assert sha == receipts["observer"]["sha256"] == receipts["sqlite-reader"]["sha256"]
    assert digest(database.read_bytes()) == sha
    assert receipts["observer"]["parent"] == parent_pid and receipts["observer"]["fetches"] == 0
    index = assert_index(directory, directory / "executed.ipynb", snapshot, SMALL_NAMES,
                         "small", version)
    assert len({row["sha256"] for row in index.values()}) == len(index)
    assert index["OHLCV"]["rows"] == index["MACD"]["rows"] == index["VolumeClusters"]["rows"] == 24
    assert index["RangeBars"]["parameters"]["range_size"] == 8
    assert all(gone(receipt["pid"]) and receipt["exit"] == 0 for receipt in
               [receipts["kernel"], *map(read_json, directory.glob("*-process.json"))])
    sealed_names = ["executed.ipynb", "index.json", "snapshot.json", "cache.sqlite3",
                    "kernel.json", "sqlite-reader.json", "observer.json",
                    *[row["image"] for row in index.values()]]
    seal = {name: digest((directory / name).read_bytes()) for name in sealed_names}
    write(directory / "seal.json", seal)
    assert all(digest((directory / name).read_bytes()) == sha for name, sha in seal.items())
    for suffix in ("-wal", "-journal", "-shm"):
        assert not database.with_name(database.name + suffix).exists()
    database.unlink()
    write(directory / "cleanup.json", {"databaseRemoved": not database.exists(), "inode": inode,
          "allProcessesGone": True})


if __name__ == "__main__":
    stage, directory, *args = sys.argv[1:]
    directory = Path(directory)
    if stage == "observe":
        observe(directory, Path(args[0]), int(args[1]))
    elif stage == "read-product-db":
        check_storage(directory, Path(args[0]), product=True)
    elif stage == "control":
        controlled_run(directory, sys.executable, args[0])
    else:
        {"parent": parent, "producer": producer, "read-db": check_storage}[stage](
            directory, Path(args[0]))
