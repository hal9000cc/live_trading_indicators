"""Independent controlled launch, shutdown boundary controls, and product launcher checks."""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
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
    """Keep live Linux stand facts and record unavailable portable facts as unknown."""
    system = platform.uname()
    cpu_model = "unknown"
    memory_bytes = None
    pretty = system.system or "unknown"
    if system.system == "Linux":
        cpu_model = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                          if line.startswith("model name")), "unknown")
        memory_bytes = int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                                if line.startswith("MemTotal:"))) * 1024
        try:
            pretty = platform.freedesktop_os_release().get("PRETTY_NAME", pretty)
        except OSError:
            pass
    return {
        "hardware": {
            "collectedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "cpu": {"model": cpu_model},
            "memory": {"totalBytes": memory_bytes},
            "operatingSystem": {"pretty": pretty, "kernel": system.release or "unknown",
                                "machine": system.machine or "unknown"},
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

    This is test-side instrumentation only: every event carries the stage name,
    the monotonic clock, wall-clock time, the recording thread id, and whatever
    identifiers the recording site knows (pids, session, request and reply
    message ids, exit codes). Events are kept raw: nothing here deduplicates or
    collapses repeats, so stage counts stay auditable.
    """

    def __init__(self, path, control):
        self.path = path
        self.control = control
        self.correlation = {}
        self.events = []

    def record(self, stage, **detail):
        self.events.append(dict(stage=stage, monotonic=time.monotonic(),
                                wall=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                                threadId=threading.get_ident(), **detail))

    def events_for(self, stage):
        return [event for event in self.events if event["stage"] == stage]

    def flush(self):
        self.path.write_text(json.dumps(
            {"control": self.control, "correlation": self.correlation, "events": self.events},
            indent=2) + "\n")


# Installed into each dedicated K kernel process, inside the same test cell that
# arms the exit-boundary delay. The wrapper is transparent: every socket send is
# delegated exactly once with unchanged arguments and result. A record is made
# only after a successful delegated return, only when the calling thread is the
# kernel's own ControlThread, and only when the socket object is the socket of
# the kernel's control stream - so the socket identity is inspected only from
# the thread that owns the socket, and the IOPub broadcast copy of the shutdown
# reply (another stream/socket) is excluded by construction. The frames of the
# already-sent message are read-only decoded following the standard
# [idents..., DELIM, HMAC, header, parent_header, metadata, content] layout with
# the session's configured unpack; nothing here receives, and no extra client,
# socket, context or thread is introduced. Each recorded event is republished
# into one complete small local file (atomic replace) before the armed atexit
# delay can run, and repeats are retained so raw counts stay auditable.
KERNEL_SHUTDOWN_SEND_HOOK = '''
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import zmq
from jupyter_client.session import DELIM as _SHUTDOWN_DELIM

_kernel = get_ipython().kernel
_control_thread = _kernel.control_thread
_control_stream_socket = _kernel.control_stream.socket
_kernel_session = _kernel.session.session
_install_thread_ident = threading.get_ident()
_shutdown_reply_events = []
_shutdown_events_path = Path(__KERNEL_SHUTDOWN_EVENTS_PATH__)


def _publish_shutdown_reply_events():
    payload = {
        "control": __KERNEL_SHUTDOWN_CONTROL__,
        "kernelPid": os.getpid(),
        "kernelSession": _kernel_session,
        "controlThreadId": _control_thread.ident,
        "installThreadId": _install_thread_ident,
        "replyEvents": _shutdown_reply_events,
    }
    temporary = _shutdown_events_path.with_name(_shutdown_events_path.name + ".partial")
    temporary.write_text(json.dumps(payload, indent=2) + "\\n")
    os.replace(temporary, _shutdown_events_path)


def _record_control_shutdown_reply(msg_parts):
    frames = [bytes(frame) for frame in msg_parts]
    try:
        delimiter = frames.index(_SHUTDOWN_DELIM)
    except ValueError:
        return
    if len(frames) < delimiter + 6:
        return
    header = _kernel.session.unpack(frames[delimiter + 2])
    if header.get("msg_type") != "shutdown_reply":
        return
    parent_header = _kernel.session.unpack(frames[delimiter + 3])
    content = _kernel.session.unpack(frames[delimiter + 5])
    _shutdown_reply_events.append({
        "stage": "kernel_shutdown_reply_sent",
        "monotonic": time.monotonic(),
        "wall": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "kernelPid": os.getpid(),
        "threadId": threading.get_ident(),
        "replySession": header.get("session"),
        "replyMsgId": header.get("msg_id"),
        "parentSession": parent_header.get("session"),
        "parentMsgId": parent_header.get("msg_id"),
        "status": content.get("status"),
    })
    _publish_shutdown_reply_events()


_real_send_multipart = zmq.Socket.send_multipart


def _send_multipart_then_record(self, *args, **kwargs):
    result = _real_send_multipart(self, *args, **kwargs)
    if (threading.current_thread() is _control_thread
            and args and isinstance(args[0], (list, tuple))
            and self is _control_stream_socket):
        try:
            _record_control_shutdown_reply(args[0])
        except Exception as error:  # observation must never alter the real send
            _shutdown_reply_events.append({
                "stage": "kernel_shutdown_reply_decode_failed",
                "monotonic": time.monotonic(),
                "errorType": type(error).__name__,
                "message": str(error),
            })
            _publish_shutdown_reply_events()
    return result


zmq.Socket.send_multipart = _send_multipart_then_record
print("kernel shutdown send hook armed", flush=True)
'''


def kernel_shutdown_send_hook_source(events_path, control):
    """The shared kernel-side observation installed in the dedicated K kernels."""
    return (KERNEL_SHUTDOWN_SEND_HOOK
            .replace("__KERNEL_SHUTDOWN_EVENTS_PATH__", json.dumps(str(events_path)))
            .replace("__KERNEL_SHUTDOWN_CONTROL__", json.dumps(control)))


class ShutdownObservation:
    """Instruments the real jupyter_client shutdown boundary for one control.

    Every shutdown_request passed through the manager's own Session is recorded
    twice - at the send-call entry and at its successful return - always from
    the single thread that owns the manager control socket. Signal escalation
    attempted through the local provisioner, the immediate-teardown trait
    assignment on the notebook client, each observed provisioner poll result and
    the kernel exit code are journaled with monotonic timestamps. Test code
    never polls, receives from or closes the manager's control socket: the proof
    that the kernel really sent its shutdown_reply is recorded inside the kernel
    process by kernel_shutdown_send_hook_source (see above), so this thread also
    never shares that socket with the manager's send or teardown.
    """

    def __init__(self, journal):
        from jupyter_client import KernelManager
        from jupyter_client.provisioning.local_provisioner import LocalProvisioner
        from jupyter_client.session import Session

        self.journal = journal
        session_send, signal_send, poll_provisioner = (Session.send,
                                                       LocalProvisioner.send_signal,
                                                       LocalProvisioner.poll)

        def send(self, stream, msg_or_type, *args, **kwargs):
            header = msg_or_type.get("header") if isinstance(msg_or_type, dict) else None
            is_request = bool(header) and header.get("msg_type") == "shutdown_request"
            if is_request:
                journal.record("shutdown_request_send_entered", msgId=header.get("msg_id"),
                               session=self.session)
            result = session_send(self, stream, msg_or_type, *args, **kwargs)
            if is_request:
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
                journal.record("kernel_exit_observed", exitCode=result)
            return result

        start_kernel = KernelManager.start_kernel
        shutdown_kernel = KernelManager.shutdown_kernel

        def starting(km, *args, **kwargs):
            result = start_kernel(km, *args, **kwargs)
            journal.correlation.update(managerPid=os.getpid(),
                                       managerSession=km.session.session,
                                       kernelPid=km.provisioner.process.pid)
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


class ClientBoundary:
    """Passes through to the real notebook client while journaling the boundary.

    The shutdown stage must set the client's emergency teardown trait to
    "immediate" before the manager's single shutdown_request; the assignment is
    visible in the journal as client_teardown_flag_set ahead of the request.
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
        self.journal.record("process_exit_observed", exitCode=exit_code)
        return exit_code

    def __getattr__(self, name):
        return getattr(self.process, name)


class ArmedSigtermWait(WaitObserver):
    """Real wait plus one externally delivered SIGTERM to the live kernel pid.

    The signal is delivered only after the kernel-side shutdown send hook has
    published the complete, correlated shutdown_reply record into its small
    local file (bounded wait on that file inside the existing grace budget) and
    the recorded target pid is still alive according to /proc. The delivery
    thread touches only that file, /proc and os.kill - never ZMQ, never the
    manager's sockets. The timer is cancelled and actually joined before this
    wait returns, so no helper thread outlives the shutdown boundary or the
    journal flush that consumes its events.
    """

    def __init__(self, process, journal, after_seconds, kernel_events_path,
                 publication_budget_seconds=3.0):
        super().__init__(process, journal)
        self.after_seconds = after_seconds
        self.kernel_events_path = kernel_events_path
        self.publication_budget_seconds = publication_budget_seconds

    def wait(self, timeout=None):
        requests = self.journal.events_for("shutdown_request_sent")
        assert len(requests) == 1, \
            "the armed signal must follow exactly one recorded shutdown_request"
        request_msg_id, = [event["msgId"] for event in requests]
        self.journal.record("process_wait_started", timeoutSeconds=timeout,
                            armedAfterSeconds=self.after_seconds)
        timer = threading.Timer(self.after_seconds, self._deliver, args=(request_msg_id,))
        timer.daemon = True
        timer.start()
        try:
            exit_code = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.journal.record("process_wait_expired")
            raise
        finally:
            timer.cancel()
            timer.join(timeout=5.0)
            self.journal.record("armed_sigterm_timer_joined", alive=timer.is_alive())
        self.journal.record("process_exit_observed", exitCode=exit_code)
        return exit_code

    def _deliver(self, request_msg_id):
        if not self._await_published_reply(request_msg_id):
            self.journal.record("kernel_reply_publication_missing",
                                waitedSeconds=self.publication_budget_seconds,
                                kernelEventsPath=str(self.kernel_events_path))
            return
        if not Path(f"/proc/{self.process.pid}").exists():
            self.journal.record("external_sigterm_missed")
            return
        try:
            os.kill(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            self.journal.record("external_sigterm_missed")
            return
        self.journal.record("external_sigterm_sent")

    def _await_published_reply(self, request_msg_id):
        """Bounded read-only wait for the kernel's complete published reply record."""
        deadline = time.monotonic() + self.publication_budget_seconds
        manager_session = self.journal.correlation.get("managerSession")
        while True:
            try:
                published = json.loads(self.kernel_events_path.read_text())
            except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, OSError):
                published = None
            for event in (published or {}).get("replyEvents", ()):
                if (event.get("stage") == "kernel_shutdown_reply_sent"
                        and event.get("parentMsgId") == request_msg_id
                        and event.get("parentSession") == manager_session
                        and event.get("status") == "ok"):
                    self.journal.record("kernel_reply_published",
                                        kernelPid=event["kernelPid"],
                                        kernelThread=event["threadId"],
                                        kernelMonotonic=event["monotonic"])
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)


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


def delay_armed_notebook(delay_seconds, kernel_events_path, control):
    import nbformat
    code = kernel_shutdown_send_hook_source(kernel_events_path, control) + (
        "\nimport atexit\nimport time\n"
        f"atexit.register(time.sleep, {delay_seconds})\n"
        "print('kernel exit delay armed', flush=True)")
    return nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(code)])


def record_helper_outcome(journal, call):
    try:
        exit_code = call()
    except RuntimeError as error:
        journal.record("helper_failure", errorType=type(error).__name__, message=str(error),
                       causeType=type(error.__cause__).__name__ if error.__cause__ else None)
    else:
        journal.record("helper_success", exitCode=exit_code)


def run_kernel_shutdown_control(journal, mode, directory, delay_seconds, kernel_events_path):
    """Child-process body: the real client, kernel, request and wait boundary."""
    from nbclient import NotebookClient

    manager = ipc_kernel_manager(directory)
    client = NotebookClient(delay_armed_notebook(delay_seconds, kernel_events_path, mode),
                            km=manager, timeout=90, allow_errors=False)

    def boundary():
        process = manager.provisioner.process
        client.execute(cleanup_kc=False)
        observer = (ArmedSigtermWait(process, journal, 1.0, kernel_events_path)
                    if mode == "external-sigterm" else WaitObserver(process, journal))
        return public_small._graceful_shutdown(manager, ClientBoundary(journal, client), observer)

    try:
        with client.setup_kernel(cleanup_kc=True, cwd=str(directory)):
            record_helper_outcome(journal, boundary)
    except RuntimeError as error:  # the notebook client re-raises the stage failure
        if not journal.events_for("helper_failure"):
            journal.record("helper_failure", errorType=type(error).__name__, message=str(error),
                           causeType=type(error.__cause__).__name__ if error.__cause__ else None)


def run_producer_shutdown_control(journal, directory, delay_seconds, kernel_events_path):
    """Child-process body: the real producer, only the exit-boundary delay injected."""
    real_code_cells = public_small.code_cells

    def delay_before_exit(spec_directory, path):
        setup_code, charts, finish = real_code_cells(spec_directory, path)
        return setup_code, charts, finish + "\n" \
            + kernel_shutdown_send_hook_source(kernel_events_path, "producer-grace-expiry") \
            + "import atexit\nimport time\n" + f"atexit.register(time.sleep, {delay_seconds})\n"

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


def kernel_shutdown_send_path(directory, mode):
    """The kernel-side send-proof file for one control, next to the control journal."""
    return directory / f"kernel-shutdown-send-{mode}.json"


def shutdown_control_main(argv):
    """Child entry point for one real-process shutdown control."""
    mode, journal_path, directory = argv[0], Path(argv[1]), Path(argv[2])
    delays = {"delayed-real-exit": 3.2, "external-sigterm": 8.0, "producer-grace-expiry": 30.0}
    journal = ShutdownJournal(journal_path, mode)
    journal.correlation.update(managerThreadId=threading.get_ident())
    observation = ShutdownObservation(journal)
    kernel_events_path = kernel_shutdown_send_path(journal_path.parent, mode)
    try:
        if mode == "producer-grace-expiry":
            run_producer_shutdown_control(journal, directory, delays[mode], kernel_events_path)
        else:
            run_kernel_shutdown_control(journal, mode, directory, delays[mode], kernel_events_path)
    finally:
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


def stage_events(events, stage):
    """Raw stage count source: a plain scan of the event list, never a stage dict."""
    return [event for event in events if event["stage"] == stage]


def shutdown_request_core(journal, manager_pid):
    """Checks the manager-side boundary shape: ids, one request, one socket owner.

    The control must run the real jupyter_client in its own child process. The
    single shutdown_request is bracketed by its send-call entry and successful
    return; both, like every other manager-side event, belong to the one thread
    that owns the manager control socket. The kernel's proof that it really sent
    the correlated reply is separate: see kernel_reply_proof.
    """
    correlation = journal["correlation"]
    assert correlation["managerPid"] == manager_pid != os.getpid(), \
        "the control must run the boundary in its own child process"
    assert correlation["kernelPid"] > 0 and correlation["managerSession"]
    entered = stage_events(journal["events"], "shutdown_request_send_entered")
    sent = stage_events(journal["events"], "shutdown_request_sent")
    assert len(entered) == 1 and len(sent) == 1, "the shutdown stage must send exactly one request"
    request = sent[0]
    assert entered[0]["msgId"] == request["msgId"], "the send bounds must bracket one message"
    assert request["session"] == correlation["managerSession"]
    owner = correlation["managerThreadId"]
    # The single thread that owns the manager control socket must also carry
    # every instrumented boundary step: arming the trait, bracketing the one
    # request, the wait itself and the helper outcome. Internal provisioner
    # callbacks (poll, kill, teardown) run on the stack's own task-runner
    # thread, touch only Popen/process state and never a ZMQ socket; the
    # instrumented diff never polls, receives from or closes the control
    # socket from any thread, which is what the scoped diff proves.
    owner_stages = {"client_teardown_flag_set", "shutdown_request_send_entered",
                    "shutdown_request_sent", "process_wait_started", "process_wait_expired",
                    "process_exit_observed", "helper_failure", "helper_success",
                    "producer_completed"}
    foreign = {event["stage"] for event in journal["events"]
               if event["stage"] in owner_stages and event["threadId"] != owner}
    assert not foreign, f"manager lifecycle events must stay on the single socket owner thread: {foreign}"
    return entered[0], request


def kernel_reply_proof(tmp_path, mode, journal):
    """The kernel-process proof: one real shutdown_reply send on the control stream.

    This file is written by the kernel itself: it proves the kernel-side send,
    not the client-side receipt and not the process exit - those are observed
    separately on the manager side.
    """
    events = read_json(kernel_shutdown_send_path(tmp_path, mode))
    assert events["control"] == mode
    assert events["kernelPid"] == journal["correlation"]["kernelPid"], \
        "the send proof must come from the provisioned kernel process"
    assert events["kernelSession"] and events["controlThreadId"] != events["installThreadId"]
    replies = [event for event in events["replyEvents"]
               if event["stage"] == "kernel_shutdown_reply_sent"]
    assert not [event for event in events["replyEvents"]
                if event["stage"] == "kernel_shutdown_reply_decode_failed"]
    assert len(replies) == 1, "exactly one shutdown_reply may be sent on the control stream"
    reply, = replies
    assert reply["status"] == "ok"
    assert reply["threadId"] == events["controlThreadId"], \
        "the control reply must be sent from the kernel control thread"
    assert reply["replySession"] == events["kernelSession"]
    assert reply["parentSession"] == journal["correlation"]["managerSession"], \
        "the reply must answer the manager's own session"
    return reply


def teardown_armed_before_request(journal):
    """The immediate-teardown trait must be assigned strictly before the request."""
    events = journal["events"]
    flags = stage_events(events, "client_teardown_flag_set")
    requests = stage_events(events, "shutdown_request_sent")
    assert len(flags) == 1 and flags[0]["value"] == "immediate"
    assert events.index(flags[0]) < events.index(requests[0])


def no_provisioner_signals(journal):
    assert not stage_events(journal["events"], "forced_signal_via_provisioner")


def test_single_request_six_second_grace_accepts_real_exit_after_reply_delay(tmp_path, monkeypatch):
    """The kernel replies in time but its real process exits late: success needs the full grace.

    A real ipykernel process registers the exit delay inside the kernel itself,
    so the actual exit crosses the old half-budget SIGTERM fallback point (2.5 s)
    yet stays inside the six-second grace - the healthy case the previous
    shutdown path killed with its own fallback signal. The reply evidence is the
    kernel's own send proof; the exit evidence is the real bounded wait.
    """
    for key, value in environment(tmp_path, "ipc").items():
        monkeypatch.setenv(key, value)
    assert public_small.SHUTDOWN_GRACE_SECONDS == 6.0, "the shutdown stage gets an explicit six-second grace"
    directory = tmp_path / "stand"  # created by environment() as the isolated stand root
    journal, manager_pid = launch_shutdown_control(tmp_path, "delayed-real-exit", directory)
    entered, request = shutdown_request_core(journal, manager_pid)
    reply = kernel_reply_proof(tmp_path, "delayed-real-exit", journal)
    assert reply["parentMsgId"] == request["msgId"], "the reply must correlate with the request"
    assert entered["monotonic"] < reply["monotonic"], \
        "the kernel send proof must postdate the manager entering its request send"
    teardown_armed_before_request(journal)
    events = {event["stage"]: event for event in journal["events"]}
    assert len(stage_events(journal["events"], "helper_success")) == 1 and "helper_failure" not in events
    assert events["helper_success"]["exitCode"] == 0
    assert len(stage_events(journal["events"], "process_wait_started")) == 1
    assert len(stage_events(journal["events"], "process_exit_observed")) == 1
    assert events["process_wait_started"]["timeoutSeconds"] == public_small.SHUTDOWN_GRACE_SECONDS
    exit_event = events["process_exit_observed"]
    assert exit_event["exitCode"] == 0
    assert reply["monotonic"] - entered["monotonic"] < 1.0, "the real kernel answers in time"
    # The real process outlives the kernel-side send proof: past the old 2.5 s
    # fallback and inside the six-second grace the shutdown stage must cover.
    assert 2.5 < exit_event["monotonic"] - request["monotonic"] < public_small.SHUTDOWN_GRACE_SECONDS
    assert exit_event["monotonic"] - reply["monotonic"] > 2.5
    no_provisioner_signals(journal)
    assert gone(journal["correlation"]["kernelPid"])


def test_grace_expiry_fails_even_though_the_real_process_exits_zero_later(tmp_path):
    """A late genuine exit 0 after the wait boundary is evidence of failure, never success.

    The helper failure, the live process after the real TimeoutExpired and the
    later exit 0 are all distinguished in the journal, which is written only
    after the late wait: the final JSON carries the real pid, timestamps and
    exit code 0. Counts use the raw event list, because a stage dictionary
    would hide duplicates.
    """
    journal = ShutdownJournal(tmp_path / "shutdown-control-grace-expiry-late-zero.json",
                              "grace expiry at the single wait boundary, late real exit 0")
    process = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(1.5)"])
    client = SimpleNamespace(shutdown_kernel="graceful")

    class RecordingManager:
        def request_shutdown(self):
            journal.record("client_flag_at_request", value=client.shutdown_kernel,
                           managerPid=os.getpid())

    try:
        with pytest.raises(RuntimeError) as failure:
            public_small._graceful_shutdown(RecordingManager(), ClientBoundary(journal, client),
                                            WaitObserver(process, journal), grace_seconds=0.4)
        alive_after_expiry = process.poll() is None
        assert alive_after_expiry, "grace expiry itself must not force or collect the process"
        late_exit = process.wait()
        journal.record("late_process_exit_observed", pid=process.pid, exitCode=late_exit,
                       timeoutExpiredCause=type(failure.value.__cause__).__name__)
    finally:
        journal.flush()
    message = str(failure.value)
    assert "kernel shutdown stage failed" in message, message
    assert "0.4 s" in message and "single shutdown_request" in message, message
    assert isinstance(failure.value.__cause__, subprocess.TimeoutExpired)
    assert client.shutdown_kernel == "immediate"
    assert late_exit == 0, "the process did exit with 0 - only too late to be a success"
    for stage, expected in {"client_teardown_flag_set": 1, "client_flag_at_request": 1,
                            "process_wait_started": 1, "process_wait_expired": 1,
                            "late_process_exit_observed": 1, "process_exit_observed": 0}.items():
        assert len(journal.events_for(stage)) == expected, \
            f"raw count for {stage}: {journal.events_for(stage)}"
    events = {event["stage"]: event for event in journal.events}
    assert events["client_teardown_flag_set"]["value"] == "immediate"
    assert journal.events.index(events["client_teardown_flag_set"]) \
        < journal.events.index(events["client_flag_at_request"]), \
        "emergency teardown must be armed before the single request"
    started, expired = events["process_wait_started"], events["process_wait_expired"]
    assert started["timeoutSeconds"] == 0.4
    assert 0.4 <= expired["monotonic"] - started["monotonic"] < 1.4, \
        "the failure is deterministic at the single bounded wait"
    final = read_json(journal.path)  # the saved journal postdates the late wait
    late = [event for event in final["events"] if event["stage"] == "late_process_exit_observed"]
    assert len(late) == 1 and late[0]["exitCode"] == 0 and late[0]["pid"] == process.pid
    assert late[0]["timeoutExpiredCause"] == "TimeoutExpired"
    assert late[0]["monotonic"] > expired["monotonic"]


def test_external_sigterm_death_after_the_reply_is_a_failed_exit(tmp_path, monkeypatch):
    """A real kernel killed by SIGTERM after answering must fail with its negative exit code.

    The external SIGTERM is delivered only after the kernel's complete send
    proof was published, inside the existing bounded arm delay, against a live
    target pid; the delivery thread never touches ZMQ and is joined before the
    wait returns.
    """
    for key, value in environment(tmp_path, "ipc").items():
        monkeypatch.setenv(key, value)
    directory = tmp_path / "stand"
    journal, manager_pid = launch_shutdown_control(tmp_path, "external-sigterm", directory)
    entered, request = shutdown_request_core(journal, manager_pid)
    reply = kernel_reply_proof(tmp_path, "external-sigterm", journal)
    assert reply["parentMsgId"] == request["msgId"], "the reply must correlate with the request"
    teardown_armed_before_request(journal)
    events = {event["stage"]: event for event in journal["events"]}
    failure = events["helper_failure"]
    assert "kernel shutdown stage failed" in failure["message"] and "exited -15" in failure["message"], \
        failure["message"]
    assert "graceful exit 0 is required" in failure["message"] and "6.0 s" in failure["message"]
    assert failure["causeType"] is None, "the exit code, not a wait timeout, is the reason"
    assert not stage_events(journal["events"], "helper_success")
    published = events["kernel_reply_published"]
    assert published["kernelPid"] == journal["correlation"]["kernelPid"]
    assert published["kernelThread"] == reply["threadId"]
    assert reply["monotonic"] <= published["monotonic"], \
        "the signal may arm only on the already-published kernel send proof"
    delivered = events["external_sigterm_sent"]
    assert published["monotonic"] < delivered["monotonic"], \
        "the signal must follow the published reply, never race it"
    armed = events["process_wait_started"]
    assert 0.9 <= delivered["monotonic"] - armed["monotonic"] < 3.0
    assert len(stage_events(journal["events"], "external_sigterm_sent")) == 1
    assert not stage_events(journal["events"], "external_sigterm_missed")
    signal_thread = delivered["threadId"]
    assert signal_thread != journal["correlation"]["managerThreadId"], \
        "the signal mechanism must run outside the manager socket-owner thread"
    assert all(event["threadId"] == signal_thread
               for event in stage_events(journal["events"], "kernel_reply_published"))
    joined = events["armed_sigterm_timer_joined"]
    assert joined["alive"] is False and joined["threadId"] == journal["correlation"]["managerThreadId"], \
        "the armed timer thread must finish before the journal and resources are released"
    assert journal["events"].index(joined) < journal["events"].index(events["process_exit_observed"])
    assert events["process_exit_observed"]["exitCode"] == -15
    assert not stage_events(journal["events"], "forced_signal_via_provisioner"), \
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
    entered, request = shutdown_request_core(journal, manager_pid)
    reply = kernel_reply_proof(tmp_path, "producer-grace-expiry", journal)
    assert reply["parentMsgId"] == request["msgId"], "the reply must correlate with the request"
    events = {event["stage"]: event for event in journal["events"]}
    assert "producer_completed" not in events and "helper_success" not in events
    failure = events["helper_failure"]
    assert "kernel shutdown stage failed" in failure["message"], failure["message"]
    assert "6.0 s" in failure["message"] and "no graceful exit" in failure["message"]
    assert failure["causeType"] == "TimeoutExpired"
    escalation = [event for event in stage_events(journal["events"], "forced_signal_via_provisioner")
                  if event["kernelWasAlive"]]
    assert escalation, "emergency cleanup must force the still-living kernel and record it"
    assert {event["signal"] for event in escalation} <= {"SIGINT", "SIGKILL"}
    assert events["manager_teardown_invoked"]["now"] is True, \
        "a kernel still living after grace must go through the immediate emergency teardown"
    exits = stage_events(journal["events"], "kernel_exit_observed")
    assert exits and all(event["exitCode"] == exits[0]["exitCode"] for event in exits)
    assert exits[0]["exitCode"] != 0, "the collected kernel must show a nonzero forced exit"
    assert 6.0 <= exits[0]["monotonic"] - request["monotonic"] < 20.0, \
        "the kernel survived the six-second grace and was collected shortly after"
    assert reply["monotonic"] < exits[0]["monotonic"], \
        "the kernel must have answered before the forced cleanup collected it"
    receipt = read_json(run / "kernel.json")
    assert receipt["pid"] == journal["correlation"]["kernelPid"]
    assert receipt["session"] == journal["correlation"]["managerSession"]
    assert receipt["exit"] == exits[0]["exitCode"], "the real teardown outcome must be observable in the receipt"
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
