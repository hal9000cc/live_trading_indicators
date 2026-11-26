"""Independent controlled launch and exact product launcher checks."""
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

import live_trading_indicators as lti
import pytest

from artifacts import assert_index, read_json
from lifecycle import ROOT, SCRIPT, controlled_run, gone
from tape import SMALL_NAMES, digest, write_snapshot


def environment(root, transport):
    for name in ("temp", "ipython", "jupyter", "trace"):
        (root / name).mkdir()
    return {
        "PYTHONPATH": os.pathsep.join(map(str, [
            SCRIPT.parent / "offline", SCRIPT.parent, ROOT / "tests", ROOT / "src",
            *[p for p in sys.path if p.endswith("/site-packages")],
        ])),
        "TZ": "UTC",
        "MPLBACKEND": "Agg",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TASK056_KERNEL_TRANSPORT": transport,
        "TMPDIR": str(root / "temp"),
        "MPLCONFIGDIR": str(root / "matplotlib"),
        "IPYTHONDIR": str(root / "ipython"),
        "JUPYTER_CONFIG_DIR": str(root / "jupyter"),
        "JUPYTER_DATA_DIR": str(root / "jupyter-data"),
        "JUPYTER_RUNTIME_DIR": str(root / "jupyter-runtime"),
        "XDG_CACHE_HOME": str(root / "xdg-cache"),
    }


def notebook_python():
    python = Path(os.environ.get("TASK056_NOTEBOOK_PYTHON", sys.executable))
    assert python.is_file(), (
        "Provide an isolated nbclient/ipykernel interpreter in TASK056_NOTEBOOK_PYTHON"
    )
    return str(python)


def test_controlled_notebook_exercises_public_path_and_sqlite_lifecycle(tmp_path, monkeypatch):
    for key, value in environment(tmp_path, "ipc").items():
        monkeypatch.setenv(key, value)
    controlled_run(tmp_path, notebook_python(), lti.__version__)
    assert read_json(tmp_path / "cleanup.json")["databaseRemoved"]


def launcher():
    assert (ROOT / "tools/examples/showcase.py").is_file() or (
        ROOT / "tools/examples/showcase/__main__.py"
    ).is_file(), "missing approved showcase launcher: python -m tools.examples.showcase"
    return [notebook_python(), "-B", "-m", "tools.examples.showcase"]


def invoke(argv, env, expected_success=True):
    completed = subprocess.run(argv, cwd=ROOT, env={**os.environ, **env}, capture_output=True,
                               text=True, timeout=160)
    if expected_success:
        assert completed.returncode == 0, completed.stdout + completed.stderr
    else:
        assert completed.returncode != 0, completed.stdout
    return completed


def test_product_small_matches_independent_input_public_calls_and_outputs(tmp_path):
    cli = launcher()
    snapshot, run = tmp_path / "snapshot.json", tmp_path / "run"
    data = write_snapshot(snapshot)
    env = environment(tmp_path, "tcp")
    env["TASK056_PUBLIC_TRACE"] = str(tmp_path / "trace")
    invoke([*cli, "run", "--profile", "small", "--snapshot", str(snapshot), "--output", str(run)], env)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    index = assert_index(run, run / "executed.ipynb", snapshot, SMALL_NAMES, "small",
                         lti.__version__, commit=head)
    database = run / "cache.sqlite3"
    identity = (database.stat().st_ino, digest(database.read_bytes()))
    assert database.read_bytes().startswith(b"SQLite format 3\x00")
    width = index["RangeBars"]["parameters"]
    assert any(width.get(key) == data["rangeWidth"] for key in ("range_size", "rangeWidth"))
    events = [json.loads(line) for path in (tmp_path / "trace").glob("*.jsonl")
              for line in path.read_text().splitlines()]
    plots = [entry for entry in events if entry["kind"] == "plot"]
    assert Counter(entry["name"] for entry in plots) == Counter(SMALL_NAMES)
    assert len({entry["pid"] for entry in plots}) == 1
    pid = plots[0]["pid"]
    assert gone(pid), "launch returned with the plotting kernel still alive"
    shutdown = [entry for entry in events if entry["kind"] == "shutdown" and entry["pid"] == pid]
    assert shutdown and len({entry["session"] for entry in shutdown}) == 1
    assert all(entry["session"] and not entry["figures"] for entry in shutdown), shutdown
    assert {entry["name"] for entry in events if entry["kind"] == "range_call"} == {"OHLCV"}
    for entry in plots:
        assert Path(entry["file"]).is_relative_to(ROOT / "src"), entry
        assert entry["rows"] == index[entry["name"]]["rows"]
        if entry["name"] in {"MACD", "VolumeClusters", "OHLCV"}:
            assert entry["axes"] >= 2
        else:
            assert entry["axes"] == 1
    reader_env = {**env, "TASK056_KERNEL_TRANSPORT": "ipc", "TASK056_PUBLIC_TRACE": ""}
    invoke([cli[0], "-B", str(SCRIPT), "read-product-db", str(run), str(snapshot)], reader_env)
    independent = read_json(run / "independent-sqlite-reader.json")
    assert independent["integrity"] == "ok" and independent["sha256"] == identity[1]
    for stage in ("read-db", "observe", "seal"):
        invoke([*cli, stage, "--snapshot", str(snapshot), "--output", str(run)], env)
        assert (database.stat().st_ino, digest(database.read_bytes())) == identity, stage
    assert read_json(run / "sqlite-reader.json")
    assert read_json(run / "observer.json")
    database.unlink()


def test_full_profile_rejects_controlled_synthetic_input(tmp_path):
    cli = launcher()
    snapshot, run = tmp_path / "synthetic.json", tmp_path / "run"
    write_snapshot(snapshot)
    result = invoke([*cli, "run", "--profile", "full", "--snapshot", str(snapshot),
                     "--output", str(run)], environment(tmp_path, "tcp"), expected_success=False)
    report = (result.stderr + result.stdout).lower()
    assert "market" in report or "synthetic" in report, report
    assert not (run / "executed.ipynb").exists()
    assert not list(run.glob("png/*.png"))
