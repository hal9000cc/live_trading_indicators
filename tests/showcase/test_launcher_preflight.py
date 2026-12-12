"""Offline regression tests for the full showcase CLI's preflight boundary."""

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools.examples.snapshot import load_snapshot, make_small, write_json


ROOT = Path(__file__).resolve().parents[2]
SYNTHETIC_ERROR = "ValueError: The full profile requires a market snapshot"
PORTABLE_HANDOFF = "RuntimeError: Stand import reached after portable preflight"
LOCKED_HANDOFF = "RuntimeError: Source identity reached under the real stand lock"

# Python loads this before the real module entry point. Keep the network guard
# and boundary probes in the CLI process so an unexpected launch fails safely.
BOOTSTRAP = r"""
import os
from pathlib import Path
import socket
import sys
import traceback


def install():
    from support.network import NetworkAccessError, NetworkGuard

    snapshot = Path(sys.argv[-3])
    output = Path(sys.argv[-1])
    trace = Path(os.environ["PREFLIGHT_TRACE"])
    launcher = Path.cwd() / "tools/examples/showcase.py"
    lock_path = Path(os.environ["LTI_STAND_ROOT"]) / "stand.lock"
    mode = os.environ["PREFLIGHT_MODE"]
    replacement = os.environ["PREFLIGHT_REPLACEMENT"]
    stand_module = "tools.notebooks.environment"
    locked = False

    def record(event):
        with trace.open("a", encoding="utf-8") as file:
            print(event, file=file)

    NetworkGuard().install()
    try:
        socket.getaddrinfo("localhost", 80)
    except NetworkAccessError:
        record("network-blocked")
    else:
        raise AssertionError("The offline CLI allowed DNS")

    class ObserveStandImport:
        def find_spec(self, fullname, path=None, target=None):
            if fullname == stand_module:
                record("stand-import")
                if mode == "portable-handoff":
                    raise RuntimeError("Stand import reached after portable preflight")
            return None

    def require_held_lock():
        # A separate open file description must contend with the launcher's.
        with lock_path.open("r+b") as contender:
            try:
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
        raise AssertionError("The launcher does not hold the stand flock")

    def observe_lock(frame, event, handle):
        nonlocal locked
        # The context manager yields only after acquiring the real flock.
        if (event != "return" or frame.f_code.co_name != "stand_lock"
                or frame.f_globals.get("__name__") != stand_module or handle is None):
            return
        sys.setprofile(None)
        assert os.path.samestat(os.fstat(handle.fileno()), lock_path.stat())
        assert lock_path.read_text(encoding="ascii").strip() == str(os.getpid())
        require_held_lock()
        locked = True
        record("stand-flock-held")
        if replacement:
            os.replace(replacement, snapshot)
            record("snapshot-replaced")

    def observe_boundary(event, args):
        if event == "exec" and Path(args[0].co_filename) == launcher:
            record("launcher")
        if event == "open" and isinstance(args[0], str) and Path(args[0]) == snapshot:
            if locked:
                require_held_lock()
                record("snapshot-read-under-lock")
            else:
                record("snapshot-read")
        if event == "os.mkdir" and isinstance(args[0], str) and Path(args[0]) == output:
            record("output-attempt")
            raise RuntimeError("Unexpected CLI output directory")
        if event == "subprocess.Popen":
            if mode == "locked-handoff" and locked and args[1][:2] == ["git", "rev-parse"]:
                require_held_lock()
                record("source-identity-under-lock")
                raise RuntimeError("Source identity reached under the real stand lock")
            record("child-attempt")
            raise RuntimeError("Unexpected CLI child process")

    assert stand_module not in sys.modules
    sys.meta_path.insert(0, ObserveStandImport())
    if mode in {"locked-handoff", "locked-swap"}:
        import fcntl
        sys.setprofile(observe_lock)
    sys.addaudithook(observe_boundary)


try:
    install()
except BaseException:
    traceback.print_exc()
    os._exit(90)
"""


@pytest.fixture
def synthetic(tmp_path):
    snapshot = tmp_path / "synthetic.json"
    make_small(snapshot)
    data = load_snapshot(snapshot)
    assert data["kind"] == "synthetic"
    return snapshot, data


@pytest.fixture
def market(tmp_path, synthetic):
    _, data = synthetic
    snapshot = tmp_path / "market.json"
    write_json(snapshot, {**data, "kind": "market", "provenance": {"fixture": "local preflight control"}})
    assert load_snapshot(snapshot)["kind"] == "market"
    return snapshot


def invoke(tmp_path, snapshot, mode="reject", replacement=None):
    snapshot = snapshot.resolve(strict=True)
    probe = tmp_path.resolve() / mode
    probe.mkdir()
    stand = probe / "stand"
    stand.mkdir()
    bootstrap = probe / "sitecustomize.py"
    bootstrap.write_text(BOOTSTRAP, encoding="utf-8")
    trace = probe / "events.txt"
    output = probe / "output"
    environment = {name: value for name, value in os.environ.items()
                   if name not in {"PYTHONHOME", "PYTHONOPTIMIZE", "LTI_STAND_LOCK_FD"}}
    environment.update(
        PYTHONPATH=os.pathsep.join(map(str, (probe, ROOT, ROOT / "src", ROOT / "tests"))),
        PYTHONUTF8="1", LTI_STAND_ROOT=str(stand), PREFLIGHT_TRACE=str(trace),
        PREFLIGHT_MODE=mode, PREFLIGHT_REPLACEMENT=str(replacement) if replacement else "",
    )
    argv = [sys.executable, "-s", "-B", "-m", "tools.examples.showcase", "run",
            "--profile", "full", "--snapshot", str(snapshot), "--output", str(output)]
    started = datetime.now(UTC)
    child = subprocess.run(argv, cwd=ROOT, env=environment, timeout=30, capture_output=True,
                           encoding="utf-8")
    finished = datetime.now(UTC)
    events = trace.read_text(encoding="utf-8").splitlines() if trace.exists() else []
    print("showcase-cli " + json.dumps({
        "argv": argv, "cwd": str(ROOT), "started": started.isoformat(), "finished": finished.isoformat(),
        "exit": child.returncode, "stdout": child.stdout, "stderr": child.stderr, "events": events,
    }))
    assert child.returncode == 1, child.stdout + child.stderr
    assert events[:2] == ["network-blocked", "launcher"], (events, child.stderr)
    assert not output.exists()
    assert not {"output-attempt", "child-attempt"}.intersection(events), events
    expected_files = {bootstrap, trace}
    if mode in {"locked-handoff", "locked-swap"}:
        expected_files.add(stand / "stand.lock")
    actual_files = {path for path in probe.rglob("*") if path.is_file()}
    assert actual_files == expected_files, actual_files
    return child.stderr, events, stand


def assert_portable_refusal(stderr, events, diagnostic):
    assert stderr.splitlines()[-1:] == [diagnostic], stderr
    assert set(events[2:]) == {"snapshot-read"}, events


def assert_portable_handoff(tmp_path, market):
    stderr, events, _ = invoke(tmp_path, market, "portable-handoff")
    assert stderr.splitlines()[-1:] == [PORTABLE_HANDOFF], stderr
    assert events[2:-1] and set(events[2:-1]) == {"snapshot-read"}, events
    assert events[-1] == "stand-import", events


def assert_lock_released(stand):
    import fcntl

    with (stand / "stand.lock").open("r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_full_rejects_valid_synthetic_before_stand(tmp_path, synthetic):
    snapshot, _ = synthetic
    stderr, events, _ = invoke(tmp_path, snapshot)
    assert_portable_refusal(stderr, events, SYNTHETIC_ERROR)


@pytest.mark.parametrize(
    ("change", "diagnostic"),
    [
        pytest.param("ohlcv", "ValueError: Invalid OHLCV values in 1m row 0", id="invalid-ohlcv"),
        pytest.param("provenance", "ValueError: Market provenance is required", id="missing-market-provenance"),
    ],
)
def test_full_reports_snapshot_validation_before_stand(tmp_path, synthetic, change, diagnostic):
    snapshot, data = synthetic
    if change == "ohlcv":
        data["bars"]["1m"][0][3] = 0
    else:
        data.update(kind="market", provenance={})
    write_json(snapshot, data)
    stderr, events, _ = invoke(tmp_path, snapshot)
    assert_portable_refusal(stderr, events, diagnostic)


def test_qualified_market_reaches_launch_boundary(tmp_path, market):
    if os.name == "nt":
        assert_portable_handoff(tmp_path, market)
        return

    stderr, events, stand = invoke(tmp_path, market, "locked-handoff")
    assert stderr.splitlines()[-1:] == [LOCKED_HANDOFF], stderr
    assert events.index("snapshot-read") < events.index("stand-import") < events.index("stand-flock-held"), events
    assert events[-1] == "source-identity-under-lock", events
    assert_lock_released(stand)


def test_full_rejects_replaced_market_snapshot(tmp_path, synthetic, market):
    replacement, _ = synthetic
    if os.name == "nt":
        # Exercise both portable decisions on the same path without entering
        # the POSIX stand. The live under-lock exchange is the POSIX control.
        assert_portable_handoff(tmp_path, market)
        replacement.replace(market)
        stderr, events, _ = invoke(tmp_path, market)
        assert_portable_refusal(stderr, events, SYNTHETIC_ERROR)
        return

    stderr, events, stand = invoke(tmp_path, market, "locked-swap", replacement)
    assert stderr.splitlines()[-1:] == [SYNTHETIC_ERROR], stderr
    assert events.index("snapshot-read") < events.index("stand-import") < events.index("stand-flock-held"), events
    assert events.index("stand-flock-held") < events.index("snapshot-replaced") < events.index(
        "snapshot-read-under-lock"
    ), events
    assert load_snapshot(market)["kind"] == "synthetic"
    assert_lock_released(stand)
