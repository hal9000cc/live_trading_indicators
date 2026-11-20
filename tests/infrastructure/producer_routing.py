"""Project H140 outcomes into their original root IDs and retain execution provenance.

Only selected producer items execute the source-context runner. Collection and
checker imports never execute a payload or allocate an invocation directory.
"""

from collections import Counter
import datetime as dt
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

import pytest

BASELINE_SHA256 = "5ccf2027fac6fe00ec54617b076b97bf0fe25fd99e8db6ee5f8b06349a4ee036"
SOURCE_FILES = {"lti": "src/live_trading_indicators/__init__.py",
                "config": "src/live_trading_indicators/config.py", "prepare": "tools/testdata/prepare.py"}
ROUTING_FILES = ("conftest.py", "tests/infrastructure/producer_routing.py", "tools/testing/check_offline_run.py")
MODULES = {"lti": "live_trading_indicators", "config": "live_trading_indicators.config",
           "prepare": "tools.testdata.prepare"}
RUNTIME_NODES = ["tests/source_contexts/current_cases.py::" + name for name in (
    "test_actual_runtime_modules_and_source_bytes", "test_assert_source_actual_relation",
    "test_isolated_lti_rejects_foreign_before_cache", "test_fetch_inputs_rejects_foreign_before_output_cache_http",
    "test_distinct_pinned_checkout_rejects_foreign_loaded_module", "test_runtime_configuration_is_external",
    "test_actual_runtime_corpus_remains_readable[legacy]",
    "test_actual_runtime_corpus_remains_readable[current-processing]",
)]
_STATE = pytest.StashKey()


class RoutingError(ValueError):
    """The root/child evidence does not describe this executed candidate."""


def require(condition, message):
    if not condition:
        raise RoutingError(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def load(path):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, f"duplicate JSON key: {key}")
            value[key] = item
        return value
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def producer_nodes(root):
    raw = (root / "tests/source_contexts/producer_nodes.json").read_bytes()
    require(digest(raw) == BASELINE_SHA256, "producer baseline hash mismatch")
    nodes = json.loads(raw)
    require(len(nodes) == len(set(nodes)) == 140, "invalid producer inventory")
    return nodes


def root_imports(root):
    result = {}
    for name, module_name in MODULES.items():
        module = sys.modules.get(module_name)
        if module is None:
            require(name == "prepare", f"missing root import: {name}")
            result[name] = None
            continue
        path = Path(module.__file__).resolve()
        require(path == root / SOURCE_FILES[name], f"foreign root import: {name}: {path}")
        result[name] = {"path": str(path), "sha256": digest(path.read_bytes())}
    return result


class ProducerModule(pytest.Module):
    def collect(self):
        relative = self.path.relative_to(self.config.rootpath).as_posix()
        for node in producer_nodes(self.config.rootpath):
            if node.split("::", 1)[0] == relative:
                yield ProducerItem.from_parent(self, name=node.split("::", 1)[1])


class ProducerItem(pytest.Item):
    def runtest(self):
        state = self.config.stash[_STATE]
        state.execute()
        require(state.error is None, f"source-context execution failed: {state.error}")
        outcome = [row for row in state.report["producer"]["results"] if row["nodeid"] == self.nodeid]
        require(outcome == [{"nodeid": self.nodeid, "outcome": "passed"}], f"nonpassing producer: {self.nodeid}")
        state.projected.append(self.nodeid)

    def reportinfo(self):
        return self.path, 0, self.name


def pytest_pycollect_makemodule(module_path, parent):
    root = parent.config.rootpath
    relative = module_path.relative_to(root).as_posix()
    if relative in {node.split("::", 1)[0] for node in producer_nodes(root)}:
        return ProducerModule.from_parent(parent, path=module_path)


def pytest_configure(config):
    config.stash[_STATE] = RoutingSession(config)


class RoutingSession:
    def __init__(self, config):
        self.config = config
        # TestEnvironment changes cwd during execution. Resolve the destination
        # against pytest's invocation directory before any test can do so.
        xml_path = config.getoption("xmlpath", default=None)
        self.xml_path = None
        if xml_path:
            destination = Path(os.path.expandvars(os.path.expanduser(xml_path)))
            if not destination.is_absolute():
                destination = config.invocation_params.dir / destination
            self.xml_path = Path(os.path.abspath(destination))
        self.report = None
        self.error = None
        self.attempted = False
        self.projected = []
        self.directory = None
        self.identity = None

    def execute(self):
        if self.attempted:
            return
        self.attempted = True
        root = self.config.rootpath.resolve()
        try:
            head = git(root, "rev-parse", "HEAD").decode().strip()
            self.directory = Path(tempfile.mkdtemp(prefix="lti-root-producer-"))
            self.identity = {"run_id": uuid.uuid4().hex, "cwd": str(self.config.invocation_params.dir), "head": head,
                             "executable": sys.executable, "python_version": sys.version,
                             "argv": list(self.config.invocation_params.args), "pid": os.getpid(),
                             "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                             "imports": {},
                             "xml_path": str(self.xml_path) if self.xml_path else None}
            self.identity["imports"] = root_imports(root)
            self.identity["routing_files"] = {name: digest((root / name).read_bytes()) for name in ROUTING_FILES}
            require(all(self.identity["routing_files"][name] == digest(git(root, "show", head + ":" + name))
                        for name in ROUTING_FILES), "routing code differs from candidate HEAD")
            write(self.directory / "root-invocation.json", self.identity)
            api = importlib.import_module("tests.source_contexts.context")
            self.report = api.run_contexts(root, head, report_dir=self.directory)
            check_context(root, self.report, self.identity, self.directory)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    state = session.config.stash[_STATE]
    if state.attempted and state.error is not None:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    xml_path = state.xml_path
    if state.attempted and xml_path:
        from _pytest.junitxml import xml_key
        xml = session.config.stash.get(xml_key, None)
        if xml is not None:
            for name, value in (("run_id", state.identity["run_id"]), ("head", state.identity["head"]),
                                ("sidecar", str(Path(str(xml_path) + ".producer.json").absolute()))):
                xml.add_global_property("lti.routing." + name, value)
    yield
    if not state.attempted or not xml_path:
        return
    try:
        report_path = Path(xml_path).absolute()
        sidecar = {"schemaVersion": 1, "root": state.identity, "root_exit": int(session.exitstatus),
                   "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                   "root_xml_sha256": digest(report_path.read_bytes()), "error": state.error,
                   "selected": [item.nodeid for item in session.items if isinstance(item, ProducerItem)],
                   "projected": state.projected, "context_report": None, "cleanup": None,
                   "root_environments": [str(p._environment.root) for p in session.config.pluginmanager.get_plugins()
                                         if hasattr(p, "_environment")]}
        if state.report is not None:
            path = Path(state.report["identity"]["report_dir"]) / "report.json"
            roots = [state.report[label]["root"] for label in ("producer", "runtime")]
            sidecar["context_report"] = {"path": str(path), "sha256": digest(path.read_bytes())}
            sidecar["cleanup"] = {"fixture_roots": roots, "removed": all(not Path(p).exists() for p in roots)}
        write(str(report_path) + ".producer.json", sidecar)
    except Exception as exc:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        print(f"producer routing finalization failed: {exc}", file=sys.stderr)


def check_context(root, report, root_identity, directory):
    """Use unchanged TASK012 validator plus caller-owned Git/runtime expectations."""
    api = importlib.import_module("tests.source_contexts.context")
    identity = load(Path(report["identity"]["report_dir"]) / "invocation.json")
    require(report["identity"] == identity, "context identity differs from retained invocation")
    require(Path(identity["report_dir"]).parent == directory, "foreign context directory")
    require(identity["executable"] == root_identity["executable"] == sys.executable, "interpreter mismatch")
    require(identity["python_version"] == root_identity["python_version"] == sys.version, "Python version mismatch")
    require(identity["code"]["head"] == root_identity["head"], "context code SHA mismatch")
    require(identity["reverse"] is False, "unexpected root context order")
    start, finish = (dt.datetime.fromisoformat(identity[key]) for key in ("started_at", "finished_at"))
    require(dt.datetime.fromisoformat(root_identity["started_at"]) <= start <= finish, "stale context time")
    expected_code = {"tests/source_contexts/" + name for name in (
        "context.py", "run_contexts.py", "producer_nodes.json", "current_cases.py", "conftest.py", "__init__.py")}
    require(set(identity["code"]["files"]) == expected_code, "incomplete context code identity")
    for name, value in identity["code"]["files"].items():
        require(value == digest(git(root, "show", root_identity["head"] + ":" + name)), "context code hash mismatch")
    for label, head in (("producer", "435d6d8b70fa8a880b53b290b30969fbe3a0e1a3"),
                        ("runtime", root_identity["head"])):
        ctx = identity["contexts"][label]
        require(ctx["head"] == head, f"{label}: wrong candidate SHA")
        require(ctx["src_tree"] == git(root, "rev-parse", head + ":src").decode().strip(), "wrong source tree")
        for name, relative in SOURCE_FILES.items():
            require(ctx["source_files"][name] == {"path": str(Path(ctx["root"]) / relative),
                                                "sha256": digest(git(root, "show", head + ":" + relative))},
                    f"{label}: foreign source import")
        for artifact in report[label]["artifacts"].values():
            raw = Path(artifact["path"]).read_bytes()
            require(raw == artifact["content"].encode() and digest(raw) == artifact["sha256"],
                    "raw context artifact mismatch")
        for phase in ("collection", "execution"):
            spec = load(Path(identity["report_dir"]) / f"{label}-{phase}-spec.json")
            require(spec["root"] == ctx["root"] and spec["run_id"] == identity["run_id"], "child spec mismatch")
    api.validate_report(report, expected_producer_nodes=producer_nodes(root), expected_runtime_nodes=RUNTIME_NODES,
                        expected_identity=identity)
    require(all(not Path(report[label]["root"]).exists() for label in ("producer", "runtime")),
            "context fixture cleanup incomplete")


def validate_routing(report_path, inventory, *, profile="full"):
    """Read retained root and raw child evidence; no pytest execution or collection."""
    try:
        return _validate_routing(Path(report_path).resolve(), inventory, profile)
    except RoutingError:
        raise
    except (KeyError, TypeError, ValueError, OSError, ET.ParseError) as exc:
        raise RoutingError(f"malformed routing evidence: {exc}") from exc


def _validate_routing(report_path, inventory, profile):
    require(profile in ("full", "producer-smoke"), "unknown routing profile")
    root = Path(__file__).resolve().parents[2]
    side_path = Path(str(report_path) + ".producer.json")
    side = load(side_path)
    require(side["schemaVersion"] == 1 and type(side["schemaVersion"]) is int, "invalid sidecar schema")
    identity = side["root"]
    require(identity["cwd"] == str(root), "foreign root cwd")
    require(identity["xml_path"] == str(report_path), "root report path mismatch")
    require(bool(side["root_environments"]) and all(not Path(p).exists() for p in side["root_environments"]),
            "root environment cleanup incomplete")
    head = git(root, "rev-parse", "HEAD").decode().strip()
    require(identity["head"] == head, "stale root SHA")
    require(identity["routing_files"] == {name: digest(git(root, "show", head + ":" + name))
                                          for name in ROUTING_FILES}, "root routing code identity mismatch")
    require(all(digest((root / name).read_bytes()) == identity["routing_files"][name] for name in ROUTING_FILES),
            "dirty routing implementation")
    require(identity["executable"] == sys.executable and identity["python_version"] == sys.version,
            "foreign root interpreter")
    require(type(identity["pid"]) is int and identity["pid"] > 0, "invalid root process")
    require(len(identity["run_id"]) == 32 and all(c in "0123456789abcdef" for c in identity["run_id"]),
            "invalid root nonce")
    require(type(identity["argv"]) is list and bool(identity["argv"]), "missing root invocation")
    require(dt.datetime.fromisoformat(side["finished_at"]) >= dt.datetime.fromisoformat(identity["started_at"]),
            "invalid root times")
    for name, relative in SOURCE_FILES.items():
        record = identity["imports"][name]
        if record is None:
            require(name == "prepare", "missing root import")
        else:
            expected_import = {"path": str(root / relative),
                               "sha256": digest(git(root, "show", head + ":" + relative))}
            require(record == expected_import, "foreign root import/hash")
            require(digest((root / relative).read_bytes()) == record["sha256"], "dirty root source")
    xml = report_path.read_bytes()
    require(digest(xml) == side["root_xml_sha256"], "root XML hash mismatch")
    document = ET.fromstring(xml)
    properties = [(p.get("name"), p.get("value")) for p in document.findall(".//testsuite/properties/property")]
    if document.tag == "testsuite":
        properties = [(p.get("name"), p.get("value")) for p in document.findall("./properties/property")]
    for key, value in (("run_id", identity["run_id"]), ("head", head), ("sidecar", str(side_path))):
        require([v for k, v in properties if k == "lti.routing." + key] == [value], "root property binding mismatch")
    require(side["root_exit"] == 0 and type(side["root_exit"]) is int and side["error"] is None,
            "root execution failed or incomplete")
    expected = Counter(producer_nodes(root))
    require(Counter(side["selected"]) == expected and Counter(side["projected"]) == expected,
            "missing/extra/duplicate/unexecuted producer ID")
    require(Counter(row["nodeid"] for row in inventory if row["nodeid"] in expected) == expected,
            "producer collection mismatch")
    link = side["context_report"]
    path = Path(link["path"])
    require(path.is_absolute() and path.name == "report.json", "invalid context report path")
    require(not path.is_relative_to(root), "context artifacts inside checkout")
    require(digest(path.read_bytes()) == link["sha256"], "context report hash mismatch")
    directory = path.parent.parent
    require(load(directory / "root-invocation.json") == identity, "foreign/stale root invocation")
    report = load(path)
    check_context(root, report, identity, directory)
    child_finish = dt.datetime.fromisoformat(report["identity"]["finished_at"])
    require(child_finish <= dt.datetime.fromisoformat(side["finished_at"]), "child outlived root completion")
    roots = [report[label]["root"] for label in ("producer", "runtime")]
    require(side["cleanup"] == {"fixture_roots": roots, "removed": True}, "missing cleanup receipt")
    return {"producer": 140, "runtime": 8, "profile": profile, "head": head}
