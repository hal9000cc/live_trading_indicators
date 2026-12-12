"""Network policy checked through nested pytest processes."""

import pytest


PROBE = '''
import socket

def probe():
    with socket.socket() as connection:
        connection.connect(("192.0.2.1", 9))
'''

SENDMSG_CASE = 'datagram.sendmsg([b"x"], [], 0, ("192.0.2.1", 9))'

DATAGRAM_PROBE = '''
import _socket
import socket
import sys

destination = ("192.0.2.1", 9)
if sys.platform == "win32":
    # Windows CPython exposes sendto but has no native sendmsg.
    assert not hasattr(_socket.socket, "sendmsg")
    assert not hasattr(socket.socket, "sendmsg")
    datagram_event = "socket.sendto"

    def send_datagram(datagram):
        datagram.sendto(b"x", destination)
else:
    datagram_event = "socket.sendmsg"

    def send_datagram(datagram):
        datagram.sendmsg([b"x"], [], 0, destination)
'''


@pytest.mark.parametrize("options", [(), ("--run-network",)])
def test_collection_is_always_offline(nested, options):
    result = nested(PROBE + '''
import pytest
pytestmark = pytest.mark.network
probe()
def test_unreachable():
    pass
''', *options)
    assert result.returncode == 2, result.stdout
    assert "Network blocked during socket.connect" in result.stdout
    assert "TRANSPORT_SENTINEL" not in result.stdout


@pytest.mark.parametrize("phase", ["setup", "call", "teardown"])
@pytest.mark.parametrize("options", [(), ("--run-network",)])
def test_unmarked_network_is_an_error_in_each_phase(nested, phase, options):
    source = PROBE + '''
import pytest
@pytest.fixture
def resource():
    SETUP
    yield
    TEARDOWN

def test_probe(resource):
    CALL
'''
    for placeholder in ("SETUP", "CALL", "TEARDOWN"):
        source = source.replace(placeholder, "probe()" if placeholder.lower() == phase else "pass")
    result = nested(source, *options)
    assert result.returncode == 1, result.stdout
    assert "Network blocked during socket.connect" in result.stdout
    assert "TRANSPORT_SENTINEL" not in result.stdout
    assert ("1 failed" if phase == "call" else "1 error") in result.stdout


def test_marker_without_flag_reports_skip_before_fixtures(nested):
    result = nested('''
from pathlib import Path
import pytest
@pytest.fixture(autouse=True)
def forbidden_setup():
    raise AssertionError("FIXTURE_MUST_NOT_RUN")

@pytest.mark.network
def test_network():
    raise AssertionError("BODY_MUST_NOT_RUN")
''')
    assert result.returncode == 0, result.stdout
    assert "1 skipped" in result.stdout
    assert "network test requires explicit --run-network" in result.stdout
    assert "AssertionError" not in result.stdout


def test_marker_and_flag_allow_all_phases_and_revoke_after_failure(nested):
    result = nested(PROBE + '''
import builtins
import contextvars
import pytest

def allowed_probe():
    with pytest.raises(builtins.TransportReached, match="TRANSPORT_SENTINEL"):
        probe()

@pytest.fixture
def resource():
    allowed_probe()
    yield
    allowed_probe()
    raise ValueError("intentional finalizer failure")

@pytest.mark.network
def test_01_allowed(resource):
    builtins.saved_context = contextvars.copy_context()
    allowed_probe()
    raise ValueError("intentional body failure")

def test_02_denied():
    from support.network import NetworkAccessError
    with pytest.raises(NetworkAccessError):
        probe()
    # A copied context from an earlier item cannot keep an old permission alive.
    with pytest.raises(NetworkAccessError):
        builtins.saved_context.run(probe)
''', "--run-network")
    assert result.returncode == 1, result.stdout
    assert "1 failed, 1 passed, 1 error" in result.stdout
    assert "intentional finalizer failure" in result.stdout
    assert "intentional body failure" in result.stdout


@pytest.mark.parametrize("marker", ["live", "slow"])
def test_live_and_slow_do_not_authorize_network(nested, marker):
    result = nested(PROBE + f'''
import pytest
@pytest.mark.{marker}
def test_probe():
    probe()
''', "--run-network")
    assert result.returncode == 1, result.stdout
    assert "Network blocked" in result.stdout
    assert "TRANSPORT_SENTINEL" not in result.stdout


def test_network_permission_is_not_inherited_by_threads(nested):
    result = nested(PROBE + '''
import builtins
import contextvars
import threading
import pytest
from support.network import NetworkAccessError

@pytest.mark.network
def test_thread():
    outcomes = []
    def worker():
        try:
            probe()
        except NetworkAccessError:
            outcomes.append("blocked")
    copied = contextvars.copy_context()
    for target in (worker, lambda: copied.run(worker)):
        thread = threading.Thread(target=target)
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
    assert outcomes == ["blocked", "blocked"]
    with pytest.raises(builtins.TransportReached):
        probe()
''', "--run-network")
    assert result.returncode == 0, result.stdout
    assert "1 passed" in result.stdout


def test_setup_failure_revokes_permission_before_reporting_and_next_item(nested):
    result = nested(PROBE + '''
import builtins
import pytest
from support.network import NetworkAccessError

@pytest.fixture
def broken_setup():
    with pytest.raises(builtins.TransportReached):
        probe()
    raise ValueError('intentional network setup failure')

@pytest.mark.network
def test_01_setup(broken_setup):
    raise AssertionError('body must not run')

def test_02_offline():
    with pytest.raises(NetworkAccessError):
        probe()
''', "--run-network", extra_conftest='''
def pytest_runtest_logreport(report):
    import socket
    from support.network import NetworkAccessError
    with socket.socket() as connection, pytest.raises(NetworkAccessError):
        connection.connect(('192.0.2.1', 9))
''')
    assert result.returncode == 1, result.stdout
    assert "1 passed, 1 error" in result.stdout
    assert "intentional network setup failure" in result.stdout


def test_allowed_body_has_no_permission_in_collection_or_reporting(nested):
    result = nested(PROBE + '''
import builtins
import pytest
@pytest.mark.network
def test_allowed():
    with pytest.raises(builtins.TransportReached):
        probe()
''', "--run-network", extra_conftest='''
def check_offline():
    import socket
    from support.network import NetworkAccessError
    with socket.socket() as connection, pytest.raises(NetworkAccessError):
        connection.connect(('192.0.2.1', 9))

def pytest_collection_finish(session):
    check_offline()

def pytest_runtest_logstart(nodeid, location):
    check_offline()

def pytest_runtest_logreport(report):
    check_offline()

def pytest_runtest_logfinish(nodeid, location):
    check_offline()
''')
    assert result.returncode == 0, result.stdout
    assert "1 passed" in result.stdout


@pytest.mark.parametrize("operation", [
    'socket.getaddrinfo("invalid.example", 80)',
    'socket.gethostbyname("invalid.example")',
    'socket.gethostbyname_ex("invalid.example")',
    'socket.gethostbyaddr("192.0.2.1")',
    'socket.getnameinfo(("192.0.2.1", 80), 0)',
    'connection.connect_ex(("192.0.2.1", 9))',
    'connection.bind(("127.0.0.1", 0))',
    'connection.send(b"x")',
    'connection.sendall(b"x")',
    'datagram.sendto(b"x", ("192.0.2.1", 9))',
    SENDMSG_CASE,
    'builtins.cached_connect(connection, ("192.0.2.1", 9))',
    'builtins.cached_resolver("invalid.example", 80)',
])
def test_transport_entrypoints_and_cached_references_are_denied(nested, operation):
    match = '"Network blocked"'
    source = ""
    if operation == SENDMSG_CASE:
        source = DATAGRAM_PROBE
        operation = "send_datagram(datagram)"
        match = 'r"^Network blocked during " + re.escape(datagram_event) + ";"'
    result = nested(source + f'''
import builtins
import re
import socket
import pytest
from support.network import NetworkAccessError
def test_transport():
    with socket.socket() as connection, socket.socket(type=socket.SOCK_DGRAM) as datagram:
        with pytest.raises(NetworkAccessError, match={match}):
            {operation}
''')
    assert result.returncode == 0, result.stdout
    assert "1 passed" in result.stdout


def test_native_datagram_reaches_transport_sentinel_only_when_allowed(nested):
    result = nested(DATAGRAM_PROBE + '''
import builtins
import re
import pytest
from support.network import NetworkAccessError

@pytest.mark.network
def test_01_allowed():
    with socket.socket(type=socket.SOCK_DGRAM) as datagram:
        with pytest.raises(builtins.TransportReached,
                           match=r"^TRANSPORT_SENTINEL: " + re.escape(datagram_event) + "$"):
            send_datagram(datagram)

def test_02_offline():
    with socket.socket(type=socket.SOCK_DGRAM) as datagram:
        with pytest.raises(NetworkAccessError,
                           match=r"^Network blocked during " + re.escape(datagram_event) + ";"):
            send_datagram(datagram)
''', "--run-network")
    assert result.returncode == 0, result.stdout
    assert "2 passed" in result.stdout


def test_nested_pytest_uses_its_own_config_with_spaces(nested):
    result = nested('''
def test_layout(pytestconfig):
    from pathlib import Path

    test_dir = Path(__file__).resolve().parent
    suite = test_dir.parent
    assert " " in suite.name
    assert pytestconfig.invocation_params.dir == pytestconfig.rootpath == suite
    assert Path(pytestconfig.getoption("--confcutdir")) == suite
    assert pytestconfig.inipath == suite / "pytest.ini"
    assert pytestconfig.inipath.read_text(encoding="utf-8").splitlines() == ["[pytest]"]
    paths = pytestconfig.getini("pythonpath")
    assert len(paths) == 2 and paths[0] == test_dir
    import live_trading_indicators as lti
    assert Path(lti.__file__).resolve() == paths[1] / "live_trading_indicators" / "__init__.py"
''', files={"pytest.ini": "[pytest]\naddopts = --unknown-config-must-not-be-loaded\n"})
    assert result.returncode == 0, result.stdout
    assert "1 passed" in result.stdout


def test_benchmark_exclusion_keeps_functional_checks(nested):
    result = nested('''
def test_functional_benchmark_word():
    pass
''', "-m", "not benchmark", files={"test_benchmark.py": '''
def test_performance():
    raise AssertionError("benchmark must be deselected")
'''})
    assert result.returncode == 0, result.stdout
    assert "1 passed, 1 deselected" in result.stdout
