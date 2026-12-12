"""Ordinary-run contract: the current checkout executes and history stays out.

Replaces the historical F3/H140 projection controls. Every run here is a
bounded focused pytest inside the current checkout; none of them is a full
offline gate. The controls are black-box: JUnit artifacts, exit codes, witness
plugins and a profile trap around the source-context runner entry points.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[2]
# Captured before any nested run replaces HOME with a disposable directory.
_ORIGINAL_HOME = str(Path.home())

# A pytest bootstrap that fails the moment an ordinary run enters a historical
# source-context runner, enters the personal ~/.lti cache, or opens a socket.
TRAP_DRIVER = r'''
import os
import runpy
import sys
from pathlib import Path

trap = Path(os.environ["ORDINARY_TRAP"])
personal = Path(os.environ["LTI_ORIGINAL_HOME"]) / ".lti"
entry_points = {"run_contexts", "_run_contexts", "_execute", "_child", "_environment"}
def trace(frame, event, arg):
    if event == 'call' and frame.f_code.co_name in entry_points:
        filename = Path(frame.f_code.co_filename)
        if 'source_contexts' in filename.parts:
            trap.write_text(str(filename) + ':' + frame.f_code.co_name)
            raise AssertionError('ORDINARY_RUN_EXECUTED_SOURCE_CONTEXT_PAYLOAD')
    return trace
sys.setprofile(trace)

def _audit(event, args):
    # platform.uname() uses a local hostname lookup on Windows.
    if event.startswith("socket.") and event not in {"socket.__new__", "socket.gethostname"}:
        raise AssertionError('ORDINARY_RUN_OPENED_SOCKET: ' + event)
    if event == 'open' or event in {'os.listdir', 'os.scandir', 'os.mkdir'}:
        for value in args:
            if isinstance(value, (str, bytes, os.PathLike)):
                try:
                    resolved = Path(os.fsdecode(value)).absolute()
                except (TypeError, ValueError):
                    continue
                if resolved == personal or personal in resolved.parents:
                    raise AssertionError('PERSONAL_CACHE_ACCESSED: ' + str(resolved))
sys.addaudithook(_audit)
runpy.run_module('pytest', run_name='__main__')
'''

WITNESS = '''
import json
import os
from pathlib import Path

import pytest

@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    import live_trading_indicators as lti
    Path(os.environ["ORDINARY_WITNESS"]).write_text(json.dumps({
        "lti_file": str(Path(lti.__file__).resolve()),
        "items": [item.nodeid for item in session.items],
        "exitstatus": int(exitstatus),
    }))
'''

INJECTOR = '''
import os

TARGET = os.environ["INJECT_SETUP_FAILURE"]

def pytest_runtest_setup(item):
    if item.nodeid == TARGET:
        raise RuntimeError("injected single-node setup failure")
'''


def environment(directory, *, extra_path=None, extra=None):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PYTHON", "PYTEST", "GIT_", "LTI_", "NUMBA_", "MPL", "XDG_"))}
    paths = [str(ROOT), str(ROOT / "src"), str(ROOT / "tests")]
    if extra_path:
        paths.insert(0, str(extra_path))
    env.update(PYTHONPATH=os.pathsep.join(paths), PYTHONDONTWRITEBYTECODE="1",
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", MPLBACKEND="Agg",
               # local fixture transports stay possible; ssh/http fetches are refused
               GIT_ALLOW_PROTOCOL="file", LTI_ORIGINAL_HOME=_ORIGINAL_HOME,
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    for key in ("TMPDIR", "NUMBA_CACHE_DIR", "MPLCONFIGDIR", "XDG_CACHE_HOME",
                "XDG_CONFIG_HOME", "XDG_DATA_HOME", "HOME"):
        location = directory / key
        location.mkdir(parents=True, exist_ok=True)
        env[key] = str(location)
    env.update(extra or {})
    return env


def invoke(argv, directory, *, label, plugins=None, env_extra=None, timeout=240):
    extra_path = None
    if plugins:
        extra_path = directory / "plugins"
        extra_path.mkdir(exist_ok=True)
        for name, source in plugins.items():
            (extra_path / (name + ".py")).write_text(source, encoding="utf-8")
    result = subprocess.run(argv, cwd=ROOT, env=environment(directory, extra_path=extra_path,
                                                             extra=env_extra),
                            capture_output=True, text=True, timeout=timeout)
    (directory / f"{label}.stdout").write_text(result.stdout, encoding="utf-8")
    (directory / f"{label}.stderr").write_text(result.stderr, encoding="utf-8")
    (directory / f"{label}.process.json").write_text(json.dumps(
        {"argv": argv, "cwd": str(ROOT), "head": git("rev-parse", "HEAD"),
         "exit": result.returncode}, indent=2), encoding="utf-8")
    return result


def git(*arguments):
    return subprocess.check_output(["git", "-C", str(ROOT), *arguments], text=True).strip()


def require_success(result):
    assert result.returncode == 0, f"exit={result.returncode}\n{result.stdout}\n{result.stderr}"


def junit_cases(report):
    root = ET.parse(report).getroot()
    return list(root.iter("testcase"))


def junit_nodeids(cases):
    return [case.get("classname").replace(".", "/") + ".py::" + case.get("name") for case in cases]


def assert_no_history_artifacts(*directories):
    for directory in directories:
        assert not list(Path(directory).rglob("*.producer.json")), \
            "ordinary run wrote a producer sidecar"


@pytest.fixture(scope="module")
def bounded_ordinary_run(tmp_path_factory):
    """One real bounded pytest (tests/testdata/test_schema.py) with witness and trap."""
    directory = tmp_path_factory.mktemp("ordinary-contract-bounded")
    report = directory / "bounded.xml"
    result = invoke([sys.executable, "-B", "-c", TRAP_DRIVER, "tests/testdata/test_schema.py",
                     "-q", "-p", "no:cacheprovider", "-p", "ordinary_witness",
                     "--junitxml=" + str(report)],
                    directory, label="bounded",
                    plugins={"ordinary_witness": WITNESS},
                    env_extra={"ORDINARY_TRAP": str(directory / "history-trap.txt"),
                               "ORDINARY_WITNESS": str(directory / "witness.json")},
                    timeout=600)
    require_success(result)
    assert report.is_file()
    return directory, report


def test_bounded_run_executes_current_checkout_ids(bounded_ordinary_run):
    directory, report = bounded_ordinary_run
    assert not (directory / "history-trap.txt").exists(), \
        "an ordinary run executed a source-context runner entry point: " \
        + (directory / "history-trap.txt").read_text()
    witness = json.loads((directory / "witness.json").read_text())
    assert witness["exitstatus"] == 0
    assert Path(witness["lti_file"]) == ROOT / "src/live_trading_indicators/__init__.py", \
        "ordinary execution imported a foreign live_trading_indicators"
    cases = junit_cases(report)
    assert witness["items"], "nothing executed"
    assert junit_nodeids(cases) == witness["items"], \
        "JUnit IDs do not match the node IDs actually executed in this interpreter"
    assert all(nodeid.startswith("tests/testdata/test_schema.py::") for nodeid in witness["items"])
    assert not any(case.find(tag) is not None for case in cases for tag in ("failure", "error", "skipped"))
    passed = [token for token in (bounded_ordinary_run[0] / "bounded.stdout").read_text().split()
              if token.isdigit()]
    assert str(len(cases)) in passed, "JUnit case count disagrees with the pytest summary line"


def test_bounded_run_leaves_no_routing_projection(bounded_ordinary_run):
    directory, report = bounded_ordinary_run
    assert_no_history_artifacts(directory)
    root = ET.parse(report).getroot()
    properties = [p.get("name", "") for p in root.iter("property")]
    assert not [name for name in properties if name.startswith("lti.")], \
        "an ordinary JUnit carries routing/sidecar properties"


def test_single_failing_node_does_not_cascade_to_foreign_ids(tmp_path):
    report = tmp_path / "cascade.xml"
    first = "tests/testdata/test_schema.py::test_valid_schema_is_read_only"
    second = "tests/testdata/test_schema.py::test_empty_corpus_cannot_claim_coverage"
    result = invoke([sys.executable, "-B", "-c", TRAP_DRIVER, "tests/testdata/test_schema.py",
                     "-q", "-p", "no:cacheprovider", "-p", "ordinary_injector",
                     "-k", "test_valid_schema_is_read_only or test_empty_corpus_cannot_claim_coverage",
                     "--junitxml=" + str(report)],
                    tmp_path, label="cascade",
                    plugins={"ordinary_injector": INJECTOR},
                    env_extra={"ORDINARY_TRAP": str(tmp_path / "history-trap.txt"),
                               "INJECT_SETUP_FAILURE": first},
                    timeout=600)
    assert result.returncode != 0, result.stdout + result.stderr
    cases = junit_cases(report)
    assert sorted(junit_nodeids(cases)) == sorted([first, second])
    errored = [c for c in cases if c.find("error") is not None]
    failed = [c for c in cases if c.find("failure") is not None]
    skipped = [c for c in cases if c.find("skipped") is not None]
    assert len(errored) == 1 and junit_nodeids(errored) == [first], \
        "the injected failure was not confined to its own node ID"
    assert not failed and not skipped, "a single fixture failure multiplied into foreign outcomes"
    assert not (tmp_path / "history-trap.txt").exists()
    assert_no_history_artifacts(tmp_path)


def test_source_contexts_collection_is_inert(tmp_path):
    result = invoke([sys.executable, "-B", "-c", TRAP_DRIVER, "tests/source_contexts",
                     "--collect-only", "-q", "-p", "no:cacheprovider"],
                    tmp_path, label="collect-source-contexts",
                    env_extra={"ORDINARY_TRAP": str(tmp_path / "history-trap.txt")},
                    timeout=300)
    require_success(result)
    assert not (tmp_path / "history-trap.txt").exists(), \
        "collecting source contexts executed a runner entry point"
    assert_no_history_artifacts(tmp_path)


def test_full_collection_only_resolves_to_existing_test_files(tmp_path):
    result = invoke([sys.executable, "-B", "-c", TRAP_DRIVER, "--collect-only", "-q",
                     "-p", "no:cacheprovider"],
                    tmp_path, label="collect-all",
                    env_extra={"ORDINARY_TRAP": str(tmp_path / "history-trap.txt")},
                    timeout=600)
    require_success(result)
    assert not (tmp_path / "history-trap.txt").exists(), \
        "root collection executed a source-context runner entry point"
    collected = [line.split(" ")[0] for line in result.stdout.splitlines() if "::" in line]
    assert collected, "default collection is empty"
    files = {nodeid.split("::")[0] for nodeid in collected}
    for relative in files:
        assert (ROOT / relative).is_file(), f"collected ID has no file in this checkout: {relative}"
    assert not any("deferred_zigzag.py" in relative for relative in files)
    assert_no_history_artifacts(tmp_path)


def test_history_artifact_check_ignores_sidecars_outside_run_directory(tmp_path):
    tox_directory = tmp_path / ".tox"
    directory = tox_directory / "current-run"
    directory.mkdir(parents=True)
    (directory / "report.xml").write_text("<testsuites/>\n", encoding="utf-8")

    for stale_directory in (tox_directory / "previous-run", tmp_path / "external-reports"):
        stale_directory.mkdir()
        (stale_directory / "report.xml.producer.json").write_text("{}\n", encoding="utf-8")

    assert_no_history_artifacts(directory)


@pytest.mark.parametrize("sidecar_directory", [".", "nested/reports"],
                         ids=["next-to-junit", "nested"])
def test_history_artifact_check_detects_sidecars_inside_run_directory(tmp_path, sidecar_directory):
    directory = tmp_path / ".tox" / "current-run"
    sidecar_parent = directory / sidecar_directory
    sidecar_parent.mkdir(parents=True)
    (directory / "report.xml").write_text("<testsuites/>\n", encoding="utf-8")
    (sidecar_parent / "report.xml.producer.json").write_text("{}\n", encoding="utf-8")

    with pytest.raises(AssertionError, match="ordinary run wrote a producer sidecar"):
        assert_no_history_artifacts(directory)
