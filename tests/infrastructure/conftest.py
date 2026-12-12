"""Black-box policy checks in fresh pytest processes, with no real transport."""

from pathlib import Path
import os
import shlex
import shutil
import subprocess
import sys
import textwrap

import pytest


TESTS = Path(__file__).resolve().parents[1]
PROJECT = TESTS.parent

# Installed AFTER the policy hook. If a network operation passes the policy,
# this independent hook raises before CPython can enter a resolver or the OS.
TRANSPORT_SENTINEL = '''
import builtins
import sys

class TransportReached(RuntimeError):
    pass

builtins.TransportReached = TransportReached

def no_real_transport(event, args):
    if event.startswith("socket.") and event not in {"socket.__new__"}:
        raise TransportReached("TRANSPORT_SENTINEL: " + event)

sys.addaudithook(no_real_transport)
'''

DRIVER = '''
import builtins
import os
from pathlib import Path
import runpy
import socket
import sys

builtins.original_home_env = os.environ.get("HOME")
builtins.original_path_home = Path.home()
builtins.cached_connect = socket.socket.connect
builtins.cached_resolver = socket.getaddrinfo
real_lti = Path.home() / ".lti"
original_isfile = os.path.isfile

def is_personal(value):
    if isinstance(value, (str, bytes, os.PathLike)):
        return Path(os.fsdecode(value)).absolute().is_relative_to(real_lti)
    return False

def checked_isfile(value):
    if is_personal(value):
        raise AssertionError("PERSONAL_CONFIG_PROBED")
    return original_isfile(value)

os.path.isfile = checked_isfile

def protect_personal(event, args):
    if event in {"open", "os.listdir", "os.scandir", "os.mkdir", "os.remove", "os.rmdir"}:
        if args and is_personal(args[0]):
            raise AssertionError("PERSONAL_CONFIG_ACCESSED")

sys.addaudithook(protect_personal)
sys.argv = ["pytest"] + sys.argv[1:]
runpy.run_module("pytest", run_name="__main__")
'''


@pytest.fixture
def nested(tmp_path):
    suite = tmp_path / "policy suite"
    test_dir = suite / "tests"
    test_dir.mkdir(parents=True)
    config = suite / "pytest.ini"
    config.write_text("[pytest]\n", encoding="utf-8")
    pythonpath = shlex.join((test_dir.as_posix(), (PROJECT / "src").as_posix()))
    shutil.copytree(TESTS / "support", test_dir / "support",
                    ignore=shutil.ignore_patterns("__pycache__"))
    bootstrap = (TESTS / "conftest.py").read_text()
    bootstrap += ("\nassert Path(lti.__file__).resolve() == "
                  f"Path({str(PROJECT / 'src/live_trading_indicators/__init__.py')!r})\n")
    (test_dir / "conftest.py").write_text(bootstrap + "\n" + TRANSPORT_SENTINEL)
    env = os.environ.copy()
    for name in ("PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(name, None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"

    def run(source, *options, extra_conftest="", files=None):
        (test_dir / "test_probe.py").write_text(textwrap.dedent(source))
        (test_dir / "conftest.py").write_text(
            bootstrap + "\n" + TRANSPORT_SENTINEL + "\n" + textwrap.dedent(extra_conftest))
        for name, contents in (files or {}).items():
            (test_dir / name).write_text(textwrap.dedent(contents))
        args = [sys.executable, "-c", DRIVER, "-c", str(config),
                "--rootdir", str(suite), "--confcutdir", str(suite),
                "-o", f"pythonpath={pythonpath}",
                "-o", "markers=network: explicit network test\nbenchmark: performance\nslow: slow\nlive: live",
                "-o", "addopts=", "-p", "no:cacheprovider", "-q", "-rs", "--disable-warnings",
                *options, str(test_dir)]
        result = subprocess.run(args, cwd=suite, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45)
        assert "PERSONAL_CONFIG_" not in result.stdout, result.stdout
        return result

    run.suite = suite
    run.test_dir = test_dir
    return run
