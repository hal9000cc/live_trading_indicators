"""Independent controlled launch, shutdown boundary controls, and product launcher checks."""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import live_trading_indicators as lti
import pytest

import public_small
from artifacts import assert_index, read_json
from lifecycle import ROOT, SCRIPT, controlled_run, gone, producer
from tape import SMALL_NAMES, digest, write_snapshot


def hardware_facts():
    """Current-machine facts that hardware_markdown() cross-checks live, plus explicit unknowns."""
    cpu_model = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                      if line.startswith("model name")), "unknown")
    memory_bytes = int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                            if line.startswith("MemTotal:"))) * 1024
    pretty = next((line.partition("=")[2].strip().strip('"') for line in
                   Path("/etc/os-release").read_text().splitlines() if line.startswith("PRETTY_NAME=")), "unknown")
    system = os.uname()
    return {
        "hardware": {
            "collectedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "cpu": {"model": cpu_model},
            "memory": {"totalBytes": memory_bytes},
            "operatingSystem": {"pretty": pretty, "kernel": system.release, "machine": system.machine},
            "virtualization": {"detected": "unknown", "note": "not probed by the small isolated test profile"},
            "blockDevices": [],
        }
    }


def environment(root, transport):
    for name in ("temp", "ipython", "jupyter", "trace"):
        (root / name).mkdir()
    stand = root / "stand"
    stand.mkdir()
    (stand / "environment.json").write_text(json.dumps(hardware_facts(), indent=2) + "\n")
    return {
        "PYTHONPATH": os.pathsep.join(map(str, [
            SCRIPT.parent / "offline", SCRIPT.parent, ROOT / "tests", ROOT / "src",
            *[p for p in sys.path if p.endswith("/site-packages")],
        ])),
        "TZ": "UTC",
        "MPLBACKEND": "Agg",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TASK056_KERNEL_TRANSPORT": transport,
        "LTI_STAND_ROOT": str(stand),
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


class ShutdownJournal:
    """Monotonic-time shutdown timeline for external evidence, correlated by ids.

    This is test-side instrumentation only: events carry stage names, the
    monotonic clock, wall-clock time, and whatever identifiers the recording
    site knows (pids, session, request and reply message ids, exit codes).
    """

    def __init__(self, path, control):
        self.path = path
        self.control = control
        self.correlation = {}
        self.events = []
        self._once_keys = set()

    def record(self, stage, once_key=None, **detail):
        if once_key:
            if once_key in self._once_keys:
                return
            self._once_keys.add(once_key)
        self.events.append(dict(stage=stage, monotonic=time.monotonic(),
                                wall=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                                **detail))

    def events_for(self, stage):
        return [event for event in self.events if event["stage"] == stage]

    def first(self, stage):
        events = self.events_for(stage)
        assert events, f"missing recorded stage {stage!r} in {self.path.name}"
        return events[0]

    def monotonic(self, stage):
        return self.first(stage)["monotonic"]

    def flush(self):
        self.path.write_text(json.dumps(
            {"control": self.control, "correlation": self.correlation, "events": self.events},
            indent=2) + "\n")


class ReplyWatcher(threading.Thread):
    """Watches the manager's real control channel for the shutdown reply.

    jupyter_client never reads the shutdown_reply it provokes; this thread
    only observes the manager's own socket so the control can prove the kernel
    really answered, with timestamps. Observation never alters behaviour.
    """

    def __init__(self, manager, journal):
        super().__init__(daemon=True)
        self.socket = manager._control_socket
        self.session = manager.session
        self.journal = journal
        self.stop_requested = threading.Event()

    def run(self):
        import zmq
        while not self.stop_requested.is_set():
            try:
                if not self.socket.poll(25, zmq.POLLIN):
                    continue
                _, message = self.session.recv(self.socket)
            except Exception:  # the socket closes while the manager tears down
                return
            header = message.get("header", {})
            if header.get("msg_type") == "shutdown_reply":
                self.journal.record("shutdown_reply_arrived",
                                    msgId=header.get("msg_id"),
                                    parentMsgId=message.get("parent_header", {}).get("msg_id"),
                                    status=message.get("content", {}).get("status"))

    def stop(self):
        self.stop_requested.set()


class ShutdownObservation:
    """Instruments the real jupyter_client shutdown boundary for one control.

    Every shutdown_request message sent through any Session, every signal
    escalation attempted through the local provisioner, the immediate-teardown
    trait assignment on the notebook client, and the first observed kernel exit
    code are journaled with monotonic timestamps. Kernel controls run this in
    their dedicated child process, where installing class-level recorders and
    the control reply watcher for the process lifetime is harmless.
    """

    def __init__(self, journal):
        from jupyter_client import KernelManager
        from jupyter_client.provisioning.local_provisioner import LocalProvisioner
        from jupyter_client.session import Session

        self.journal = journal
        self.watchers = []
        session_send, signal_send, poll_provisioner = (Session.send,
                                                       LocalProvisioner.send_signal,
                                                       LocalProvisioner.poll)

        def send(self, stream, msg_or_type, *args, **kwargs):
            header = msg_or_type.get("header") if isinstance(msg_or_type, dict) else None
            result = session_send(self, stream, msg_or_type, *args, **kwargs)
            if header and header.get("msg_type") == "shutdown_request":
                journal.record("shutdown_request_sent", msgId=header.get("msg_id"),
                               session=self.session)
            return result

        async def send_signal(self, signum):
            journal.record("forced_signal_via_provisioner",
                           signal=signal.Signals(signum).name,
                           kernelWasAlive=self.process is not None and self.process.poll() is None)
            return await signal_send(self, signum)

        async def poll(self):
            result = await poll_provisioner(self)
            if result is not None:
                journal.record("kernel_exit_observed", once_key="exit", exitCode=result)
            return result

        start_kernel = KernelManager.start_kernel
        shutdown_kernel = KernelManager.shutdown_kernel
        observation = self

        def starting(km, *args, **kwargs):
            result = start_kernel(km, *args, **kwargs)
            journal.correlation.update(managerPid=os.getpid(),
                                       managerSession=km.session.session,
                                       kernelPid=km.provisioner.process.pid)
            watcher = ReplyWatcher(km, journal)
            observation.watchers.append(watcher)
            watcher.start()
            return result

        def stopping(km, *args, **kwargs):
            # only reached while the kernel is still alive: the emergency path,
            # whose "now" argument reflects the client's immediate-teardown trait
            now = kwargs.get("now", args[0] if args else None)
            journal.record("manager_teardown_invoked", now=now)
            return shutdown_kernel(km, *args, **kwargs)

        Session.send = send
        LocalProvisioner.send_signal = send_signal
        LocalProvisioner.poll = poll
        KernelManager.start_kernel = starting
        KernelManager.shutdown_kernel = stopping

    def stop_watchers(self):
        for watcher in self.watchers:
            watcher.stop()


class ClientBoundary:
    """Passes through to the real notebook client while journaling the boundary.

    The shutdown stage must set the client's emergency teardown trait to
    "immediate" before its single request_shutdown; the order is visible in
    the journal as client_teardown_flag_set followed by client_flag_at_request.
    """

    def __init__(self, journal, client):
        self.journal = journal
        self.client = client

    @property
    def shutdown_kernel(self):
        return self.client.shutdown_kernel

    @shutdown_kernel.setter
    def shutdown_kernel(self, value):
        self.journal.record("client_teardown_flag_set", value=value)
        self.client.shutdown_kernel = value

    def request_shutdown(self):
        self.journal.record("client_flag_at_request", value=self.client.shutdown_kernel)
        return self.client.request_shutdown()


class WaitObserver:
    """Passes through to the real Popen while journaling the wait boundary."""

    def __init__(self, process, journal):
        self.process = process
        self.journal = journal

    def wait(self, timeout=None):
        self.journal.record("process_wait_started", timeoutSeconds=timeout)
        try:
            exit_code = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.journal.record("process_wait_expired")
            raise
        self.journal.record("process_exit_observed", once_key="exit", exitCode=exit_code)
        return exit_code

    def __getattr__(self, name):
        return getattr(self.process, name)


class ArmedSigtermWait(WaitObserver):
    """Real wait plus one externally delivered SIGTERM to the kernel pid."""

    def __init__(self, process, journal, after_seconds):
        super().__init__(process, journal)
        self.after_seconds = after_seconds

    def wait(self, timeout=None):
        self.journal.record("process_wait_started", timeoutSeconds=timeout,
                            armedAfterSeconds=self.after_seconds)
        timer = threading.Timer(self.after_seconds, self._deliver)
        timer.daemon = True
        timer.start()
        try:
            exit_code = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.journal.record("process_wait_expired")
            raise
        finally:
            timer.cancel()
        self.journal.record("process_exit_observed", once_key="exit", exitCode=exit_code)
        return exit_code

    def _deliver(self):
        try:
            os.kill(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            self.journal.record("external_sigterm_missed")
            return
        self.journal.record("external_sigterm_sent")


def ipc_kernel_manager(directory):
    from jupyter_client import KernelManager
    from jupyter_client.kernelspec import KernelSpecManager

    spec = directory / "kernels" / "controlled"
    spec.mkdir(parents=True)
    (spec / "kernel.json").write_text(json.dumps({
        "argv": [sys.executable, "-B", "-m", "ipykernel_launcher", "-f", "{connection_file}"],
        "display_name": "Controlled shutdown control kernel", "language": "python"}))
    # The ipc endpoints must resolve identically for the manager process and
    # for the kernel, whose working directory the notebook client controls.
    return KernelManager(kernel_name="controlled", transport="ipc",
                         connection_file=str(directory / "connection.json"),
                         ip=str(directory / "ipc"),
                         kernel_spec_manager=KernelSpecManager(kernel_dirs=[str(spec.parent)]))


def delay_armed_notebook(delay_seconds):
    import nbformat
    return nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(
        "import atexit\nimport time\n"
        f"atexit.register(time.sleep, {delay_seconds})\n"
        "print('kernel exit delay armed', flush=True)")])


def record_helper_outcome(journal, call):
    try:
        exit_code = call()
    except RuntimeError as error:
        journal.record("helper_failure", errorType=type(error).__name__, message=str(error),
                       causeType=type(error.__cause__).__name__ if error.__cause__ else None)
    else:
        journal.record("helper_success", exitCode=exit_code)


def run_kernel_shutdown_control(journal, mode, directory, delay_seconds):
    """Child-process body: the real client, kernel, request and wait boundary."""
    from nbclient import NotebookClient

    manager = ipc_kernel_manager(directory)
    client = NotebookClient(delay_armed_notebook(delay_seconds), km=manager,
                            timeout=90, allow_errors=False)
    observer_class = ArmedSigtermWait if mode == "external-sigterm" else WaitObserver

    def boundary():
        process = manager.provisioner.process
        journal.correlation.update(kernelPid=process.pid)
        client.execute(cleanup_kc=False)
        observer = (observer_class(process, journal, 1.0) if mode == "external-sigterm"
                    else observer_class(process, journal))
        return public_small._graceful_shutdown(manager, ClientBoundary(journal, client), observer)

    try:
        with client.setup_kernel(cleanup_kc=True, cwd=str(directory)):
            record_helper_outcome(journal, boundary)
    except RuntimeError as error:  # the notebook client re-raises the stage failure
        if not journal.events_for("helper_failure"):
            journal.record("helper_failure", errorType=type(error).__name__, message=str(error),
                           causeType=type(error.__cause__).__name__ if error.__cause__ else None)


def run_producer_shutdown_control(journal, directory, delay_seconds):
    """Child-process body: the real producer, only the exit-boundary delay injected."""
    real_code_cells = public_small.code_cells

    def delay_before_exit(spec_directory, path):
        setup_code, charts, finish = real_code_cells(spec_directory, path)
        return setup_code, charts, finish + "\nimport atexit\nimport time\n" \
            f"atexit.register(time.sleep, {delay_seconds})\n"

    def export_must_not_run(*args, **kwargs):
        raise AssertionError("export must never run after a failed kernel shutdown")

    public_small.code_cells = delay_before_exit
    public_small.export = export_must_not_run
    try:
        producer(directory, directory / "snapshot.json")
    except RuntimeError as error:
        journal.record("helper_failure", errorType=type(error).__name__, message=str(error),
                       causeType=type(error.__cause__).__name__ if error.__cause__ else None)
    else:
        journal.record("producer_completed")


def shutdown_control_main(argv):
    """Child entry point for one real-process shutdown control."""
    mode, journal_path, directory = argv[0], Path(argv[1]), Path(argv[2])
    delays = {"delayed-real-exit": 3.2, "external-sigterm": 8.0, "producer-grace-expiry": 30.0}
    journal = ShutdownJournal(journal_path, mode)
    observation = ShutdownObservation(journal)
    try:
        if mode == "producer-grace-expiry":
            run_producer_shutdown_control(journal, directory, delays[mode])
        else:
            run_kernel_shutdown_control(journal, mode, directory, delays[mode])
    finally:
        observation.stop_watchers()
        journal.flush()
    return 0


CHILD_SHUTDOWN_ENTRY = ("import sys, test_execution as m; sys.exit(m.shutdown_control_main(sys.argv[1:]))")


def launch_shutdown_control(tmp_path, mode, directory):
    """Runs one shutdown control in its own child process; returns the journal and pid."""
    journal_path = tmp_path / f"shutdown-control-{mode}.json"
    log_path = tmp_path / f"shutdown-control-{mode}.log"
    with log_path.open("wb") as log:
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", CHILD_SHUTDOWN_ENTRY, mode, str(journal_path), str(directory)],
            cwd=directory, stdout=log, stderr=subprocess.STDOUT)
        try:
            exit_code = child.wait(timeout=150)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            raise AssertionError(f"{mode} control child timed out; see {log_path.name}")
    assert exit_code == 0, f"{mode} control child failed ({exit_code}):\n{(log_path.read_text())[-4000:]}"
    return read_json(journal_path), child.pid


def shutdown_journal_core(journal, manager_pid):
    """Checks the shared real-kernel boundary shape: ids, one request, correlated reply."""
    correlation = journal["correlation"]
    assert correlation["managerPid"] == manager_pid != os.getpid(), \
        "the control must run the boundary in its own child process"
    assert correlation["kernelPid"] > 0 and correlation["managerSession"]
    events = journal["events"]
    requests = [event for event in events if event["stage"] == "shutdown_request_sent"]
    assert len(requests) == 1, "the shutdown stage must send exactly one request"
    replies = [event for event in events if event["stage"] == "shutdown_reply_arrived"]
    assert len(replies) == 1
    request, reply = requests[0], replies[0]
    assert reply["parentMsgId"] == request["msgId"], "the reply must correlate with the request"
    assert reply["status"] == "ok"
    return request, reply


def teardown_armed_before_request(journal):
    """The immediate-teardown trait must be assigned strictly before the request."""
    events = journal["events"]
    flags = [event for event in events if event["stage"] == "client_teardown_flag_set"]
    requests = [event for event in events if event["stage"] == "shutdown_request_sent"]
    assert len(flags) == 1 and flags[0]["value"] == "immediate"
    assert events.index(flags[0]) < events.index(requests[0])


def no_provisioner_signals(journal):
    assert not [event for event in journal["events"]
                if event["stage"] == "forced_signal_via_provisioner"]


def test_single_request_six_second_grace_accepts_real_exit_after_reply_delay(tmp_path, monkeypatch):
    """The kernel replies in time but its real process exits late: success needs the full grace.

    A real ipykernel process registers the exit delay inside the kernel itself,
    so the actual exit crosses the old half-budget SIGTERM fallback point (2.5 s)
    yet stays inside the six-second grace - the healthy case the previous
    shutdown path killed with its own fallback signal.
    """
    for key, value in environment(tmp_path, "ipc").items():
        monkeypatch.setenv(key, value)
    assert public_small.SHUTDOWN_GRACE_SECONDS == 6.0, "the shutdown stage gets an explicit six-second grace"
    directory = tmp_path / "stand"  # created by environment() as the isolated stand root
    journal, manager_pid = launch_shutdown_control(tmp_path, "delayed-real-exit", directory)
    request, reply = shutdown_journal_core(journal, manager_pid)
    teardown_armed_before_request(journal)
    events = {event["stage"]: event for event in journal["events"]}
    assert events["helper_success"]["exitCode"] == 0
    assert "helper_failure" not in events
    assert events["process_wait_started"]["timeoutSeconds"] == public_small.SHUTDOWN_GRACE_SECONDS
    exit_event = events["process_exit_observed"]
    assert exit_event["exitCode"] == 0
    assert reply["monotonic"] - request["monotonic"] < 1.0, "the real kernel answers in time"
    # The real process outlives the reply: past the old 2.5 s fallback and
    # inside the six-second grace the shutdown stage must cover.
    assert 2.5 < exit_event["monotonic"] - request["monotonic"] < public_small.SHUTDOWN_GRACE_SECONDS
    assert exit_event["monotonic"] - reply["monotonic"] > 2.5
    no_provisioner_signals(journal)
    assert gone(journal["correlation"]["kernelPid"])


def test_grace_expiry_fails_even_though_the_real_process_exits_zero_later(tmp_path):
    """A late genuine exit 0 after the wait boundary is evidence of failure, never success."""
    journal = ShutdownJournal(tmp_path / "shutdown-control-grace-expiry-late-zero.json",
                              "grace expiry at the single wait boundary, late real exit 0")
    process = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(1.5)"])
    client = SimpleNamespace(shutdown_kernel="graceful")

    class RecordingManager:
        def request_shutdown(self):
            journal.record("client_flag_at_request", value=client.shutdown_kernel)

    try:
        with pytest.raises(RuntimeError) as failure:
            public_small._graceful_shutdown(RecordingManager(), ClientBoundary(journal, client),
                                            WaitObserver(process, journal), grace_seconds=0.4)
        alive_after_expiry = process.poll() is None
    finally:
        journal.flush()
        late_exit = process.wait()
    message = str(failure.value)
    assert "kernel shutdown stage failed" in message, message
    assert "0.4 s" in message and "single shutdown_request" in message, message
    assert isinstance(failure.value.__cause__, subprocess.TimeoutExpired)
    assert client.shutdown_kernel == "immediate"
    assert alive_after_expiry, "grace expiry itself must not force or collect the process"
    assert late_exit == 0, "the process did exit with 0 - only too late to be a success"
    events = {event["stage"]: event for event in journal.events}
    assert journal.events_for("client_teardown_flag_set")[0]["value"] == "immediate"
    assert journal.events.index(events["client_teardown_flag_set"]) \
        < journal.events.index(events["client_flag_at_request"]), \
        "emergency teardown must be armed before the single request"
    started, expired = events["process_wait_started"], events["process_wait_expired"]
    assert started["timeoutSeconds"] == 0.4
    assert 0.4 <= expired["monotonic"] - started["monotonic"] < 1.4, \
        "the failure is deterministic at the single bounded wait"
    assert "process_exit_observed" not in events


def test_external_sigterm_death_after_the_reply_is_a_failed_exit(tmp_path, monkeypatch):
    """A real kernel killed by SIGTERM after answering must fail with its negative exit code."""
    for key, value in environment(tmp_path, "ipc").items():
        monkeypatch.setenv(key, value)
    directory = tmp_path / "stand"
    journal, manager_pid = launch_shutdown_control(tmp_path, "external-sigterm", directory)
    request, reply = shutdown_journal_core(journal, manager_pid)
    teardown_armed_before_request(journal)
    events = {event["stage"]: event for event in journal["events"]}
    failure = events["helper_failure"]
    assert "kernel shutdown stage failed" in failure["message"] and "exited -15" in failure["message"], \
        failure["message"]
    assert "graceful exit 0 is required" in failure["message"] and "6.0 s" in failure["message"]
    assert failure["causeType"] is None, "the exit code, not a wait timeout, is the reason"
    assert "helper_success" not in events
    delivered = events["external_sigterm_sent"]
    assert reply["monotonic"] < delivered["monotonic"], "the reply must precede the forced death"
    armed = events["process_wait_started"]
    assert 0.9 <= delivered["monotonic"] - armed["monotonic"] < 3.0
    assert events["process_exit_observed"]["exitCode"] == -15
    assert not [event for event in journal["events"] if event["stage"] == "forced_signal_via_provisioner"], \
        "teardown must only collect an already exited kernel"
    assert gone(journal["correlation"]["kernelPid"])


def test_producer_aborts_before_export_when_grace_expires(tmp_path, monkeypatch):
    """Full real producer run: grace expiry aborts before export and emergency cleanup reaps the kernel.

    The only injected fault is the exit-boundary delay armed inside the real
    notebook itself, so the real six-second budget genuinely expires while the
    real kernel still holds the real cache SQLite.
    """
    for key, value in environment(tmp_path, "ipc").items():
        monkeypatch.setenv(key, value)
    assert public_small.SHUTDOWN_GRACE_SECONDS == 6.0, "the shutdown stage gets an explicit six-second grace"
    run = tmp_path / "run"
    run.mkdir()
    write_snapshot(run / "snapshot.json")
    journal, manager_pid = launch_shutdown_control(tmp_path, "producer-grace-expiry", run)
    request, reply = shutdown_journal_core(journal, manager_pid)
    events = {event["stage"]: event for event in journal["events"]}
    assert "producer_completed" not in events and "helper_success" not in events
    failure = events["helper_failure"]
    assert "kernel shutdown stage failed" in failure["message"], failure["message"]
    assert "6.0 s" in failure["message"] and "no graceful exit" in failure["message"]
    assert failure["causeType"] == "TimeoutExpired"
    escalation = [event for event in journal["events"]
                  if event["stage"] == "forced_signal_via_provisioner" and event["kernelWasAlive"]]
    assert escalation, "emergency cleanup must force the still-living kernel and record it"
    assert {event["signal"] for event in escalation} <= {"SIGINT", "SIGKILL"}
    assert events["manager_teardown_invoked"]["now"] is True, \
        "a kernel still living after grace must go through the immediate emergency teardown"
    exit_event = events["kernel_exit_observed"]
    assert 6.0 <= exit_event["monotonic"] - request["monotonic"] < 20.0, \
        "the kernel survived the six-second grace and was collected shortly after"
    receipt = read_json(run / "kernel.json")
    assert receipt["pid"] == journal["correlation"]["kernelPid"]
    assert receipt["session"] == journal["correlation"]["managerSession"]
    assert receipt["exit"] is not None, "the real teardown outcome must be observable in the receipt"
    assert gone(receipt["pid"]), "emergency cleanup must collect the kernel"
    executed = read_json(run / "executed.ipynb")
    assert [cell.get("execution_count") for cell in executed["cells"]] == [1, 2, 3, 4, 5, 6], \
        "the six real cells must have completed before the shutdown stage failed"
    assert (run / "cache.sqlite3").is_file()
    assert not (run / "index.json").exists() and not (run / "png").exists()
    for stage in ("sqlite-reader.json", "observer.json", "seal.json", "cleanup.json"):
        assert not (run / stage).exists(), f"shutdown failure must not reach {stage}"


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
    assert "The full profile requires a market snapshot" in result.stderr, result.stderr
    assert not run.exists(), "a rejected launch must fail before the kernel and create no execution artifacts"
    assert not list(tmp_path.rglob("executed.ipynb"))
    assert not list(tmp_path.rglob("png/*.png"))
