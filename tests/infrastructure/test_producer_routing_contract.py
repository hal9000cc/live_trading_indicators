"""Independent F3 controls using real root pytest, raw H140/R8 and CLI readback.

The small outer profile is not a full offline gate. Negative artifacts are derived
from its real execution; historical tests, strict comparators and runner stay real.
"""

from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "tools/testing/check_offline_run.py"
PRODUCER = "435d6d8b70fa8a880b53b290b30969fbe3a0e1a3"
PROCESSING_TREE = "91fabe65a103072ed2f26bf4b2e312a3a4c92ba2"
INVENTORY_HASH = "5ccf2027fac6fe00ec54617b076b97bf0fe25fd99e8db6ee5f8b06349a4ee036"
RUNTIME_NODES = [
    "tests/source_contexts/current_cases.py::test_actual_runtime_modules_and_source_bytes",
    "tests/source_contexts/current_cases.py::test_assert_source_actual_relation",
    "tests/source_contexts/current_cases.py::test_isolated_lti_rejects_foreign_before_cache",
    "tests/source_contexts/current_cases.py::test_fetch_inputs_rejects_foreign_before_output_cache_http",
    "tests/source_contexts/current_cases.py::test_distinct_pinned_checkout_rejects_foreign_loaded_module",
    "tests/source_contexts/current_cases.py::test_runtime_configuration_is_external",
    "tests/source_contexts/current_cases.py::test_actual_runtime_corpus_remains_readable[legacy]",
    "tests/source_contexts/current_cases.py::test_actual_runtime_corpus_remains_readable[current-processing]",
]
COLLECTION_DRIVER = r'''
import importlib.util
import json
import os
from pathlib import Path
import sys
import pytest

output = Path(sys.argv[1])
trap = output.with_suffix('.trap')
def trace(frame, event, arg):
    if event == 'call' and frame.f_code.co_name in {'run_contexts', '_run_contexts', '_execute'}:
        filename = Path(frame.f_code.co_filename)
        if filename.name == 'context.py' and filename.parent.name == 'source_contexts':
            trap.write_text(str(filename) + ':' + frame.f_code.co_name)
            raise AssertionError('COLLECTION_EXECUTED_CONTEXT_PAYLOAD')
    return trace
sys.setprofile(trace)
class Inventory:
    def pytest_collection_finish(self, session):
        roots = [str(p._environment.root) for p in session.config.pluginmanager.get_plugins()
                 if hasattr(p, '_environment')]
        output.write_text(json.dumps({'items': [i.nodeid for i in session.items], 'roots': roots}))
if sys.argv[2] == 'checker':
    spec = importlib.util.spec_from_file_location('offline_checker_under_test',
                                                Path.cwd() / 'tools/testing/check_offline_run.py')
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    guard = output.parent / 'collection-startup-guard'
    guard.mkdir()
    source = "import sys\nfrom pathlib import Path\ntrap = Path(" + repr(str(trap)) + ")\n"
    source += "def trace(frame, event, arg):\n"
    source += "    if event == 'call' and frame.f_code.co_name in {'run_contexts', '_run_contexts', '_execute'}:\n"
    source += "        filename = Path(frame.f_code.co_filename)\n"
    source += "        if filename.name == 'context.py' and filename.parent.name == 'source_contexts':\n"
    source += "            trap.write_text(str(filename))\n"
    source += "            raise AssertionError('CHECKER_COLLECTION_EXECUTED_PAYLOAD')\n"
    source += "sys.setprofile(trace)\n"
    (guard / 'sitecustomize.py').write_text(source)
    os.environ['PYTHONPATH'] = str(guard) + os.pathsep + os.environ['PYTHONPATH']
    output.write_text(json.dumps(api.collect_inventory(Path.cwd())))
else:
    raise SystemExit(pytest.main(['--collect-only', '-q', '-p', 'no:cacheprovider'], plugins=[Inventory()]))
'''


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def producer_nodes():
    raw = (ROOT / "tests/source_contexts/producer_nodes.json").read_bytes()
    assert digest(raw) == INVENTORY_HASH
    nodes = json.loads(raw)
    assert len(nodes) == len(set(nodes)) == 140
    return nodes


def git(*arguments):
    return subprocess.check_output(["git", "-C", str(ROOT), *arguments], text=True).strip()


def environment(directory):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PYTHON", "PYTEST", "GIT_", "LTI_", "NUMBA_", "MPL", "XDG_"))}
    env.update(PYTHONPATH=os.pathsep.join(map(str, (ROOT, ROOT / "src", ROOT / "tests"))),
               PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", MPLBACKEND="Agg",
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
               GIT_OPTIONAL_LOCKS="0")
    for key in ("TMPDIR", "NUMBA_CACHE_DIR", "MPLCONFIGDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        location = directory / key
        location.mkdir(parents=True, exist_ok=True)
        env[key] = str(location)
    return env


def invoke(argv, directory, *, label, timeout=180):
    env = environment(directory)
    with subprocess.Popen(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
        try:
            stdout, stderr = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise
    (directory / f"{label}.stdout").write_text(stdout)
    (directory / f"{label}.stderr").write_text(stderr)
    metadata = {"argv": argv, "cwd": str(ROOT), "head": git("rev-parse", "HEAD"),
                "executable": sys.executable, "python_version": sys.version, "pid": child.pid,
                "parent_pid": os.getpid(), "exit": child.returncode,
                "env": {key: value for key, value in env.items()
                        if key.startswith(("PYTHON", "PYTEST", "TMP", "NUMBA", "MPL", "XDG", "GIT")) or key == "PATH"}}
    (directory / f"{label}.process.json").write_text(json.dumps(metadata, indent=2))
    return subprocess.CompletedProcess(argv, child.returncode, stdout, stderr)


def require_success(result):
    assert result.returncode == 0, f"exit={result.returncode}\n{result.stdout}\n{result.stderr}"


@pytest.mark.parametrize("collector", ["root", "checker"])
def test_collection_is_inert_and_preserves_original_inventory(tmp_path, collector):
    output = tmp_path / "inventory.json"
    result = invoke([sys.executable, "-B", "-c", COLLECTION_DRIVER, str(output), collector],
                    tmp_path, label=f"collect-{collector}")
    require_success(result)
    assert not output.with_suffix(".trap").exists(), "collection executed real context payload"
    collected = json.loads(output.read_text())
    if collector == "root":
        nodes = collected["items"]
        assert collected["roots"] and all(not Path(p).exists() for p in collected["roots"])
    else:
        nodes = [row["nodeid"] for row in collected]
    actual = [node for node in nodes if node.startswith("tests/testdata/")]
    assert Counter(actual) == Counter(producer_nodes())
    assert len(nodes) == len(set(nodes)), "root inventory double-counts logical IDs"
    assert not any("deferred_zigzag.py" in node for node in nodes)
    assert sum(node.startswith("tests/test_ZigZag.py::") for node in nodes) == 2
    archive = [node for node in nodes if node.startswith("tests/indicators/test_archive.py::")]
    manifest = json.loads((ROOT / "tests/data/reference/current-processing/manifest.json").read_text())
    zigzag = {case["id"] for case in manifest["cases"] if case["indicator"] == "ZigZag"}
    present = {node.rsplit("[", 1)[-1].removesuffix("]") for node in archive}
    assert len(zigzag) == 90 and len(zigzag & present) == 32
    assert len(zigzag - present) == 58
    mandatory = sorted(node for node in archive if node.rsplit("[", 1)[-1].removesuffix("]") in zigzag)
    # Frozen from the independent accepted-baseline collection, before routing.
    assert digest("\n".join(mandatory).encode()) == "ade9c9399fd661946f46cd66e292629cbe660b7df805637c5257a4c0acbcc615"


@pytest.fixture(scope="module")
def real_run(tmp_path_factory):
    directory = tmp_path_factory.mktemp("f3-independent-real-root")
    report = directory / "root.xml"
    before = git("status", "--porcelain=v1", "--untracked-files=all", "--ignored")
    result = invoke([sys.executable, "-B", "-m", "pytest", "tests/testdata", "-q", "-p", "no:cacheprovider",
                     "--junitxml=" + str(report)], directory, label="root", timeout=240)
    require_success(result)
    assert git("status", "--porcelain=v1", "--untracked-files=all", "--ignored") == before
    assert report.is_file() and Path(str(report) + ".producer.json").is_file(), "no executed F3 provenance"
    yield directory, report
    require_success(check_cli(report, directory, "checker-after-all-restores"))


def test_real_root_routes_all_individual_ids_and_checker_accepts_small_profile(real_run):
    directory, report = real_run
    cases = list(ET.parse(report).getroot().iter("testcase"))
    nodes = [case.get("classname").replace(".", "/") + ".py::" + case.get("name") for case in cases]
    assert Counter(nodes) == Counter(producer_nodes()), "wrapper PASS or double-counting replaced individual IDs"
    assert not any(case.find(tag) is not None for case in cases for tag in ("failure", "error", "skipped"))
    require_success(invoke([sys.executable, "-B", str(CHECKER), str(report), "--profile", "producer-smoke"],
                           directory, label="checker"))


def test_relative_junit_destination_survives_test_environment_chdir(tmp_path):
    report = tmp_path / "relative-root.xml"
    relative = os.path.relpath(report, ROOT)
    result = invoke([sys.executable, "-B", "-m", "pytest", "tests/testdata", "-q",
                     "-p", "no:cacheprovider", "--junitxml=" + relative],
                    tmp_path, label="root", timeout=240)
    require_success(result)
    side = json.loads(Path(str(report) + ".producer.json").read_text())
    assert side["root"]["xml_path"] == str(report)
    assert Counter(side["projected"]) == Counter(producer_nodes())
    assert side["root_exit"] == 0 and side["cleanup"]["removed"]
    properties = {p.get("name"): p.get("value")
                  for p in ET.parse(report).getroot().iter("property")}
    assert properties["lti.routing.sidecar"] == str(report) + ".producer.json"
    require_success(invoke([sys.executable, "-B", str(CHECKER), relative,
                            "--profile", "producer-smoke"], tmp_path, label="relative-checker"))


READBACK = r'''
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tests.source_contexts.context import validate_report

root, xml, nodes, runtime_nodes = Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3]), json.loads(sys.argv[4])
side = json.loads(Path(str(xml) + '.producer.json').read_text())
parent = json.loads((xml.parent / 'root.process.json').read_text())
assert parent['exit'] == side['root_exit'] == 0
assert parent['pid'] == side['root']['pid']
assert parent['argv'][4:] == side['root']['argv']
assert parent['cwd'] == side['root']['cwd'] == str(root)
link = side['context_report']
path = Path(link['path'])
assert hashlib.sha256(path.read_bytes()).hexdigest() == link['sha256']
report = json.loads(path.read_text())
identity = json.loads((path.parent / 'invocation.json').read_text())
head = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
assert identity == report['identity']
assert identity['code']['head'] == report['runtime']['head'] == head
assert identity['executable'] == side['root']['executable'] == sys.executable
assert identity['python_version'] == side['root']['python_version'] == sys.version
assert side['root_exit'] == 0 and side['error'] is None
assert report['producer']['head'] == '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'
assert report['producer']['src_tree'] == '91fabe65a103072ed2f26bf4b2e312a3a4c92ba2'
assert report['runtime']['relation'] == 'foreign'
assert report['runtime']['src_tree'] != report['producer']['src_tree']
counts = validate_report(report, expected_producer_nodes=nodes, expected_runtime_nodes=runtime_nodes,
                         expected_identity=identity)
assert counts == {'producer': 140, 'runtime': 8}
for label in ('producer', 'runtime'):
    context = report[label]
    assert context['exit_code'] == 0 and context['before'] == context['after']
    assert not Path(context['root']).exists(), 'fixture checkout was not removed'
    for artifact in context['artifacts'].values():
        raw = Path(artifact['path']).read_bytes()
        assert raw == artifact['content'].encode()
        assert hashlib.sha256(raw).hexdigest() == artifact['sha256']
    for phase in ('collection', 'execution'):
        audit = context['audit'][phase]
        assert audit['exit_code'] == 0
        for name, relative in {'lti': 'src/live_trading_indicators/__init__.py',
                               'config': 'src/live_trading_indicators/config.py',
                               'prepare': 'tools/testdata/prepare.py'}.items():
            expected = subprocess.check_output(['git', '-C', str(root), 'show', context['head'] + ':' + relative])
            assert context['source_files'][name] == {
                'path': str(Path(context['root']) / relative), 'sha256': hashlib.sha256(expected).hexdigest()}
            if phase == 'execution':
                assert audit['pytest_source_files'][name] == context['source_files'][name]
assert side['cleanup']['removed'] and all(not Path(p).exists() for p in side['cleanup']['fixture_roots'])
print(json.dumps({'counts': counts, 'head': head, 'executable': sys.executable,
                  'context_report': str(path), 'cleanup': True, 'root_exit': 0}))
'''


def test_separate_interpreter_reads_real_artifacts_after_root_exit(real_run):
    directory, report = real_run
    require_success(invoke([sys.executable, "-B", "-c", READBACK, str(ROOT), str(report),
                            json.dumps(producer_nodes()), json.dumps(RUNTIME_NODES)], directory, label="readback"))
    observed = json.loads((directory / "readback.stdout").read_text())
    assert observed["head"] == git("rev-parse", "HEAD")
    assert observed["counts"] == {"producer": 140, "runtime": 8} and observed["cleanup"]


@contextmanager
def disposable_artifacts(report):
    """Corrupt only this test invocation's artifacts, then restore byte for byte."""
    side_path = Path(str(report) + ".producer.json")
    side = json.loads(side_path.read_text())
    linked = Path(side["context_report"]["path"])
    paths = [report, side_path, *[p for p in linked.parent.parent.rglob("*") if p.is_file()]]
    original = {p: p.read_bytes() for p in paths}
    try:
        yield side, linked
    finally:
        for path, raw in original.items():
            path.write_bytes(raw)
        assert all(path.read_bytes() == raw for path, raw in original.items())


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def check_cli(report, directory, label):
    return invoke([sys.executable, "-B", str(CHECKER), str(report), "--profile", "producer-smoke"],
                  directory, label=label, timeout=90)


@pytest.mark.parametrize("mutation", [
    "missing-ID", "extra-ID", "duplicate-ID", "noexecute", "no-sidecar", "foreign-invocation", "stale-SHA",
    "foreign-interpreter", "foreign-import", "unfinished-root", "nonzero-root", "cleanup-missing",
])
def test_checker_rejects_damaged_root_binding_from_real_run(real_run, mutation):
    directory, report = real_run
    with disposable_artifacts(report) as (side, linked):
        if mutation == "missing-ID":
            side["projected"].pop()
        elif mutation == "extra-ID":
            side["projected"].append("tests/testdata/test_foreign.py::test_extra")
        elif mutation == "duplicate-ID":
            side["projected"].append(side["projected"][0])
        elif mutation == "noexecute":
            side["projected"] = []
            side["context_report"] = None
        elif mutation == "foreign-invocation":
            side["root"]["run_id"] = "f" * 32
        elif mutation == "stale-SHA":
            side["root"]["head"] = PRODUCER
        elif mutation == "foreign-interpreter":
            side["root"]["executable"] = "/foreign/bin/python"
        elif mutation == "foreign-import":
            side["root"]["imports"]["lti"]["path"] = "/foreign/src/live_trading_indicators/__init__.py"
        elif mutation == "unfinished-root":
            side.pop("finished_at")
        elif mutation == "nonzero-root":
            side["root_exit"] = 1
        elif mutation == "cleanup-missing":
            side["cleanup"]["removed"] = False
        elif mutation == "no-sidecar":
            pass
        else:
            raise AssertionError(mutation)
        if mutation == "no-sidecar":
            Path(str(report) + ".producer.json").unlink()
        else:
            write_json(Path(str(report) + ".producer.json"), side)
        result = check_cli(report, directory, "negative-root-" + mutation)
        assert result.returncode != 0, result.stdout + result.stderr
        assert "rejected" in (result.stdout + result.stderr).lower()


def recount(document):
    for suite in document.iter("testsuite"):
        cases = suite.findall("testcase")
        suite.attrib.update(tests=str(len(cases)), failures=str(sum(c.find("failure") is not None for c in cases)),
                            errors=str(sum(c.find("error") is not None for c in cases)),
                            skipped=str(sum(c.find("skipped") is not None for c in cases)))


@pytest.mark.parametrize("mutation", ["missing", "extra", "duplicate", "failure", "error", "skip", "xfail"])
def test_checker_rejects_root_junit_outcomes_without_double_counting(real_run, mutation):
    directory, report = real_run
    with disposable_artifacts(report) as (side, linked):
        xml = ET.parse(report)
        suite = next(xml.getroot().iter("testsuite"))
        case = suite.find("testcase")
        assert case is not None
        if mutation == "missing":
            suite.remove(case)
        elif mutation in {"extra", "duplicate"}:
            copy = deepcopy(case)
            if mutation == "extra":
                copy.set("name", "test_not_in_fixed_inventory")
            suite.append(copy)
        else:
            tag = "skipped" if mutation in {"skip", "xfail"} else mutation
            ET.SubElement(case, tag, type="pytest.xfail" if mutation == "xfail" else "pytest.skip",
                          message="independent mandatory outcome control")
        recount(xml.getroot())
        xml.write(report, encoding="utf-8", xml_declaration=True)
        side["root_xml_sha256"] = digest(report.read_bytes())
        write_json(Path(str(report) + ".producer.json"), side)
        result = check_cli(report, directory, "negative-junit-" + mutation)
        assert result.returncode != 0, result.stdout + result.stderr


def update_context_artifact(context, name, text):
    artifact = context["artifacts"][name]
    Path(artifact["path"]).write_text(text)
    artifact.update(content=text, sha256=digest(text.encode()))


@pytest.mark.parametrize("mutation", [
    "missing-ID", "extra-ID", "duplicate-ID", "failure", "error", "skip", "xfail", "noexecute",
    "nonzero-child", "unfinished-child", "foreign-invocation", "foreign-interpreter", "stale-runtime-SHA",
    "foreign-import", "foreign-raw-import", "foreign-source-before-read",
])
def test_checker_reads_raw_child_and_rejects_inconsistent_execution(real_run, mutation):
    directory, report = real_run
    with disposable_artifacts(report) as (side, linked):
        context_report = json.loads(linked.read_text())
        context = context_report["producer"]
        if mutation == "missing-ID":
            context["results"].pop()
        elif mutation == "extra-ID":
            context["results"].append({"nodeid": "tests/testdata/test_extra.py::test_extra", "outcome": "passed"})
        elif mutation == "duplicate-ID":
            context["results"].append(deepcopy(context["results"][0]))
        elif mutation in {"failure", "error", "skip", "xfail"}:
            # Change both the raw XML and its embedded copy/hash. The negative
            # must reach outcome validation instead of stopping at a file hash.
            xml = ET.fromstring(context["artifacts"]["xml"]["content"])
            case = next(xml.iter("testcase"))
            tag = "skipped" if mutation in {"skip", "xfail"} else mutation
            ET.SubElement(case, tag, type="pytest.xfail" if mutation == "xfail" else "pytest.skip",
                          message="independent child outcome control")
            recount(xml)
            update_context_artifact(context, "xml", ET.tostring(xml, encoding="unicode"))
            context["results"][0]["outcome"] = mutation
        elif mutation == "noexecute":
            context["results"] = []
        elif mutation == "nonzero-child":
            context["exit_code"] = 23
        elif mutation == "unfinished-child":
            context_report["identity"].pop("finished_at")
        elif mutation == "foreign-invocation":
            context_report["identity"]["run_id"] = "e" * 32
        elif mutation == "foreign-interpreter":
            context_report["identity"]["executable"] = "/foreign/bin/python"
        elif mutation == "stale-runtime-SHA":
            context_report["runtime"]["head"] = PRODUCER
            context_report["identity"]["contexts"]["runtime"]["head"] = PRODUCER
        elif mutation == "foreign-import":
            context_report["runtime"]["source_files"]["lti"]["path"] = "/foreign/src/__init__.py"
        elif mutation == "foreign-raw-import":
            artifact = context_report["runtime"]["artifacts"]["execution_audit"]
            audit = json.loads(Path(artifact["path"]).read_text())
            audit["pytest_source_files"]["lti"]["path"] = "/foreign/import/__init__.py"
            # Deliberately retain the embedded audit. Checker must consult raw bytes.
            write_json(Path(artifact["path"]), audit)
        elif mutation == "foreign-source-before-read":
            context_report["runtime"]["audit"]["execution"]["source_before"]["lti"]["sha256"] = "0" * 64
            update_context_artifact(context_report["runtime"], "execution_audit",
                                    json.dumps(context_report["runtime"]["audit"]["execution"]))
        else:
            raise AssertionError(mutation)
        # Identity mutations are copied into invocation.json deliberately: a
        # self-consistent foreign claim must still fail independent Git/root binding.
        write_json(linked.parent / "invocation.json", context_report["identity"])
        write_json(linked, context_report)
        side["context_report"]["sha256"] = digest(linked.read_bytes())
        write_json(Path(str(report) + ".producer.json"), side)
        result = check_cli(report, directory, "negative-child-" + mutation)
        assert result.returncode != 0, result.stdout + result.stderr


INTERRUPT_DRIVER = r'''
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import pytest

marker = Path(sys.argv[1])
def trace(frame, event, arg):
    if event == 'line' and frame.f_code.co_name == 'run' and frame.f_code.co_filename == subprocess.__file__:
        process = frame.f_locals.get('process')
        if process is not None and not marker.exists():
            args = process.args
            if isinstance(args, list) and '--child' in args and any(str(a).endswith('/context.py') for a in args):
                os.kill(process.pid, signal.SIGTERM)
                marker.write_text(json.dumps({'pid': process.pid, 'signal': 'SIGTERM', 'argv': args}))
    return trace
sys.settrace(trace)
raise SystemExit(pytest.main(sys.argv[2:]))
'''


def test_real_interrupted_child_makes_root_nonzero_and_retains_unfinished_evidence(tmp_path):
    marker = tmp_path / "interrupted.json"
    report = tmp_path / "interrupted.xml"
    result = invoke([sys.executable, "-B", "-c", INTERRUPT_DRIVER, str(marker), producer_nodes()[0],
                     "-q", "-p", "no:cacheprovider", "--junitxml=" + str(report)],
                    tmp_path, label="interrupted-root", timeout=120)
    assert marker.is_file(), "control did not interrupt an actual context child"
    assert result.returncode != 0, result.stdout + result.stderr
    failures = list(tmp_path.rglob("source-context-report-*/failure.json"))
    assert len(failures) == 1, "unfinished context failure evidence was lost"
    failure = json.loads(failures[0].read_text())
    assert "child exit -15" in failure["error"] and failure["parent_unchanged"]
    assert not (failures[0].parent / "report.json").exists(), "interrupted run was sealed as success"
    invocation = json.loads((failures[0].parent / "invocation.json").read_text())
    assert "finished_at" not in invocation
    assert all(not Path(ctx["root"]).exists() for ctx in invocation["contexts"].values())
    interrupted = json.loads(marker.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(interrupted["pid"], 0)


def test_valid_child_from_another_real_invocation_cannot_be_replayed(real_run, tmp_path):
    directory, report = real_run
    foreign = tmp_path / "foreign.xml"
    result = invoke([sys.executable, "-B", "-m", "pytest", producer_nodes()[0], "-q", "-p", "no:cacheprovider",
                     "--junitxml=" + str(foreign)], tmp_path, label="foreign-root", timeout=240)
    require_success(result)
    foreign_side = json.loads(Path(str(foreign) + ".producer.json").read_text())
    assert foreign_side["root_exit"] == 0 and foreign_side["error"] is None
    with disposable_artifacts(report) as (side, linked):
        assert foreign_side["root"]["run_id"] != side["root"]["run_id"]
        assert foreign_side["context_report"] != side["context_report"]
        side["context_report"] = foreign_side["context_report"]
        write_json(Path(str(report) + ".producer.json"), side)
        rejection = check_cli(report, directory, "negative-real-foreign-context")
        assert rejection.returncode != 0, rejection.stdout + rejection.stderr


CHILD_OUTCOME_DRIVER = r'''
import json
from pathlib import Path
import subprocess
import sys
import pytest

marker, outcome = Path(sys.argv[1]), sys.argv[2]
plugins = {
    'failure': ("def pytest_runtest_call(item):\n    if item.nodeid == TARGET:\n"
                "        pytest.fail('F3_REAL_CHILD_FAILURE')\n"),
    'error': ("def pytest_runtest_setup(item):\n    if item.nodeid == TARGET:\n"
              "        raise RuntimeError('F3_REAL_CHILD_ERROR')\n"),
    'skip': ("def pytest_runtest_setup(item):\n    if item.nodeid == TARGET:\n"
             "        pytest.skip('F3_REAL_CHILD_SKIP')\n"),
    'xfail': ("def pytest_runtest_setup(item):\n    if item.nodeid == TARGET:\n"
              "        pytest.xfail('F3_REAL_CHILD_XFAIL')\n"),
}
def trace(frame, event, arg):
    if event == 'call' and frame.f_code.co_name == 'run' and frame.f_code.co_filename == subprocess.__file__:
        args = frame.f_locals.get('popenargs', ())
        command = args[0] if args else []
        if isinstance(command, list) and '--child' in command and not marker.exists():
            spec_path = Path(command[-1])
            if spec_path.name == 'runtime-execution-spec.json':
                spec = json.loads(spec_path.read_text())
                bootstrap = Path(spec['pythonpath'][0])
                source = 'import pytest\nTARGET = ' + repr(sys.argv[3]) + '\n' + plugins[outcome]
                (bootstrap / 'f3_negative_child.py').write_text(source)
                spec['pytest_argv'] += ['-p', 'f3_negative_child']
                spec_path.write_text(json.dumps(spec))
                marker.write_text(str(spec_path))
    return trace
sys.settrace(trace)
raise SystemExit(pytest.main(sys.argv[4:]))
'''


@pytest.mark.parametrize("outcome", ["failure", "error", "skip", "xfail"])
def test_actual_nonpassing_mandatory_child_cannot_leave_root_green(tmp_path, outcome):
    marker = tmp_path / "negative-child-spec.txt"
    report = tmp_path / "negative-root.xml"
    result = invoke([sys.executable, "-B", "-c", CHILD_OUTCOME_DRIVER, str(marker), outcome, RUNTIME_NODES[0],
                     producer_nodes()[0], "-q", "-p", "no:cacheprovider", "--junitxml=" + str(report)],
                    tmp_path, label="actual-child-" + outcome, timeout=240)
    assert marker.is_file(), "negative control did not reach actual mandatory R8 execution"
    assert result.returncode != 0, result.stdout + result.stderr
    directory = Path(marker.read_text()).parent
    failures = json.loads((directory / "failure.json").read_text())
    assert failures["parent_unchanged"]
    raw = ET.parse(directory / "runtime.xml")
    case = next(c for c in raw.getroot().iter("testcase") if c.get("name") == RUNTIME_NODES[0].split("::")[1])
    tag = "skipped" if outcome in {"skip", "xfail"} else outcome
    assert case.find(tag) is not None, "child did not produce the requested real nonpassing JUnit outcome"
    assert not (directory / "report.json").exists(), "nonpassing runtime was sealed as success"
    identity = json.loads((directory / "invocation.json").read_text())
    assert "finished_at" not in identity
    assert all(not Path(context["root"]).exists() for context in identity["contexts"].values())
