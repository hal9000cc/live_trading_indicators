"""External contract controls for tools/testing/check_offline_run.py.

Synthetic XML documents exercise the structural validator only and are labeled
as such; they are never an execution gate. The single real-run positive below
is a bounded focused pytest (one small file) validated by the pure API and
must not be read as the full offline gate, which belongs to root acceptance.
Controls are black-box: the public ``collect_inventory``/``validate_report``
API, the CLI exit status and the absence of sidecar artifacts.
"""

import codecs
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "tools/testing/check_offline_run.py"
# Contract responsibilities of the ordinary suite; deliberately not a total count.
REQUIRED_GROUPS = ("adapters", "core", "indicators", "infrastructure", "scenarios",
                   "source_contexts", "testdata")
NETWORK_REASON = "network test requires explicit --run-network (network remains blocked)"
BENCHMARK_REASON = "explicit benchmark exclusion"
INVENTORY_DRIVER = r'''
import importlib.util
import json
import os
from pathlib import Path
import sys

output = Path(sys.argv[1])
trap = output.with_suffix('.trap')
personal = Path(os.environ["LTI_ORIGINAL_HOME"]) / ".lti"
def trace(frame, event, arg):
    if event == 'call' and frame.f_code.co_name in {'run_contexts', '_run_contexts',
                                                    '_execute', '_child', '_environment'}:
        filename = Path(frame.f_code.co_filename)
        if 'source_contexts' in filename.parts:
            trap.write_text(str(filename) + ':' + frame.f_code.co_name)
            raise AssertionError('COLLECTION_EXECUTED_SOURCE_CONTEXT_PAYLOAD')
    return trace
sys.setprofile(trace)

def _audit(event, args):
    if event.startswith("socket.") and event not in {"socket.__new__"}:
        raise AssertionError('CHECKER_COLLECTION_OPENED_SOCKET: ' + event)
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
spec = importlib.util.spec_from_file_location('offline_checker_under_test', Path(sys.argv[2]))
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)
rows = api.collect_inventory(Path(sys.argv[3]), profile=sys.argv[4])
for row in rows:
    assert {'nodeid', 'classname', 'name', 'file'} <= set(row), row
output.write_text(json.dumps(rows))
'''
VALIDATE_DRIVER = r'''
import json
from pathlib import Path
import sys
from tools.testing.check_offline_run import validate_report

inventory = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
try:
    counts = validate_report(Path(sys.argv[2]).read_bytes(), inventory)
except Exception as exc:
    print(f"Synthetic structural report rejected: {exc}", file=sys.stderr)
    raise SystemExit(1)
print("Complete synthetic structural report: " + json.dumps(counts, sort_keys=True))
'''


def environment(directory):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PYTHON", "PYTEST", "GIT_", "LTI_", "NUMBA_", "MPL", "XDG_"))}
    # GIT_ALLOW_PROTOCOL=file keeps local fixture clones possible while the
    # ssh/http origins cannot be fetched implicitly during ordinary tests.
    env.update(PYTHONPATH=os.pathsep.join(map(str, (ROOT, ROOT / "src", ROOT / "tests"))),
               PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               PYTHONIOENCODING="utf-8:strict",
               MPLBACKEND="Agg", GIT_ALLOW_PROTOCOL="file",
               LTI_ORIGINAL_HOME=str(Path.home()),
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    for key in ("TMPDIR", "NUMBA_CACHE_DIR", "MPLCONFIGDIR", "XDG_CACHE_HOME",
                "XDG_CONFIG_HOME", "XDG_DATA_HOME", "HOME"):
        location = directory / key
        location.mkdir(parents=True, exist_ok=True)
        env[key] = str(location)
    return env


def invoke(argv, directory, *, label, cwd=ROOT, timeout=180):
    result = subprocess.run(argv, cwd=cwd, env=environment(directory),
                            capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    (directory / f"{label}.stdout").write_text(result.stdout, encoding="utf-8")
    (directory / f"{label}.stderr").write_text(result.stderr, encoding="utf-8")
    (directory / f"{label}.process.json").write_text(json.dumps(
        {"argv": argv, "cwd": str(cwd), "exit": result.returncode}, indent=2), encoding="utf-8")
    return result


def require_success(result):
    assert result.returncode == 0, f"exit={result.returncode}\n{result.stdout}\n{result.stderr}"


def test_python_child_keeps_utf8_failure_diagnostics(tmp_path):
    child_dir = tmp_path / "проверка"
    child_dir.mkdir()
    ini = child_dir / "pytest.ini"
    ini.write_text("[pytest]\n", encoding="utf-8")
    child_test = child_dir / "test_child_utf8.py"
    child_test.write_text(
        """import json
import os
from pathlib import Path
import sys

import pytest


def test_failure():
    print(f"Вывод: {Path.cwd().name}", flush=True)
    print(f"Ошибка: {Path(__file__).parent.name}", file=sys.stderr, flush=True)
    print(json.dumps({
        "declared": os.environ.get("PYTHONIOENCODING"),
        "stdout": sys.stdout.encoding,
        "stderr": sys.stderr.encoding,
        "stdout_errors": sys.stdout.errors,
    }))
    pytest.fail("Преднамеренный сбой", pytrace=False)
""",
        encoding="utf-8",
    )
    report = child_dir / "child.xml"
    argv = [sys.executable, "-B", "-m", "pytest", "-q", "-s", "-p", "no:cacheprovider",
            "--noconftest", "-c", str(ini), f"--junitxml={report}", str(child_test)]
    result = invoke(argv, tmp_path, label="child", cwd=child_dir)
    assert result.returncode == 1
    process = json.loads((tmp_path / "child.process.json").read_text(encoding="utf-8"))
    assert process == {"argv": argv, "cwd": str(child_dir), "exit": 1}

    stdout = (tmp_path / "child.stdout").read_text(encoding="utf-8")
    stderr = (tmp_path / "child.stderr").read_text(encoding="utf-8")
    assert (stdout, stderr) == (result.stdout, result.stderr)
    stdout_lines = stdout.splitlines()
    assert "Вывод: проверка" in stdout_lines
    assert stderr == "Ошибка: проверка\n"
    assert "Преднамеренный сбой" in stdout_lines
    for diagnostic in ("UnicodeDecodeError", "PytestUnhandledThreadExceptionWarning"):
        assert diagnostic not in stdout + stderr
    encoding_record, = (json.loads(line) for line in stdout_lines if line.startswith("{"))
    assert encoding_record["declared"], "The child needs an explicit stream encoding"
    for encoding in (encoding_record["declared"].split(":")[0],
                     encoding_record["stdout"], encoding_record["stderr"]):
        assert codecs.lookup(encoding).name == "utf-8"
    assert encoding_record["stdout_errors"] == "strict"

    suite, = ET.parse(report).getroot().findall("testsuite")
    assert {key: suite.get(key) for key in ("tests", "failures", "errors", "skipped")} == {
        "tests": "1", "failures": "1", "errors": "0", "skipped": "0",
    }
    case, = suite.findall("testcase")
    assert (case.get("classname"), case.get("name")) == ("test_child_utf8", "test_failure")
    failure, = list(case)
    assert failure.tag == "failure"
    assert failure.get("message") == "Failed: Преднамеренный сбой"


def recount(root):
    """Truthful pytest-style counters, except in tests explicitly corrupting them."""
    for suite in root.findall("testsuite") if root.tag == "testsuites" else [root]:
        cases = suite.findall("testcase")
        suite.attrib.update(tests=str(len(cases)), failures=str(sum(c.find("failure") is not None for c in cases)),
                            errors=str(sum(c.find("error") is not None for c in cases)),
                            skipped=str(sum(c.find("skipped") is not None for c in cases)))


@pytest.fixture(scope="module")
def inventory(tmp_path_factory, request):
    """One real current-checkout collection via the public checker API, kept as JSON."""
    directory = tmp_path_factory.mktemp("offline-contract-inventory")
    output = directory / "inventory.json"
    profile = getattr(request, "param", "ordinary")
    result = invoke([sys.executable, "-B", "-c", INVENTORY_DRIVER, str(output), str(CHECKER), str(ROOT), profile],
                    directory, label="collect", timeout=300)
    require_success(result)
    assert not output.with_suffix(".trap").exists(), "checker import/collection executed a source-context payload"
    rows = json.loads(output.read_text(encoding="utf-8"))
    assert rows, "empty inventory"
    assert len({row["nodeid"] for row in rows}) == len(rows)
    for group in REQUIRED_GROUPS:
        assert any(row["file"].startswith(f"tests/{group}/") for row in rows), group
    assert not any("deferred_zigzag.py" in row["file"] for row in rows)
    assert not any(row["xfail"] for row in rows)
    assert not list(directory.glob("*.producer.json"))
    return rows


def ordinary(row):
    return not row["network"] and not row["benchmark"]


@pytest.mark.parametrize("inventory", ["windows"], indirect=True)
def test_required_fibonacci_deviation_cases_are_collected_without_exclusions(inventory):
    # The Windows inventory exposes skip/skipif and notebook-only marks on both platforms.
    required = (
        "test_deviation_must_be_a_finite_nonnegative_number",
        "test_deviation_rejection_names_the_parameter_and_does_not_format_the_value",
        "test_rejected_deviation_never_touches_the_source_or_the_cache",
    )
    by_id = {row["nodeid"]: row for row in inventory}
    for name in required:
        nodeid = f"tests/indicators/test_fibonacci_retracement.py::{name}[negative-rounds-to-negative-zero]"
        assert nodeid in by_id, f"required Fibonacci case absent from inventory: {nodeid}"
        row = by_id[nodeid]
        assert ordinary(row) and not row["xfail"] and not row["skip"] and not row["notebook_only"], row


@pytest.fixture
def complete_report(inventory):
    """Synthetic complete JUnit for the real current collection (validator input only)."""
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", name="pytest", time="0")
    for row in inventory:
        case = ET.SubElement(suite, "testcase", classname=row["classname"], name=row["name"],
                             file=row["file"], time="0")
        if row["network"]:
            ET.SubElement(case, "skipped", type="pytest.skip", message=NETWORK_REASON).text = NETWORK_REASON
        elif row["benchmark"]:
            ET.SubElement(case, "skipped", type="pytest.skip", message=BENCHMARK_REASON).text = BENCHMARK_REASON
    recount(root)
    return root


@pytest.fixture
def check_api(tmp_path, inventory):
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")

    def invoke_validator(document):
        # Every negative also requires the checker module; absence cannot yield a
        # misleading green merely because Python returned a nonzero exit code.
        assert CHECKER.is_file(), f"checker is not implemented: {CHECKER}"
        report = tmp_path / "synthetic-report.xml"
        if isinstance(document, ET.Element):
            report.write_bytes(ET.tostring(document, encoding="utf-8", xml_declaration=True))
        elif document is not None:
            report.write_text(document, encoding="utf-8")
        result = invoke([sys.executable, "-B", "-c", VALIDATE_DRIVER, str(inventory_path), str(report)],
                        tmp_path, label="validate-api", timeout=60)
        assert not list(tmp_path.glob("synthetic-report.xml.producer.json")), \
            "the pure report API must not require or consult a producer sidecar"
        return result
    return invoke_validator


def require_exit(result, success):
    assert (result.returncode == 0) == success, (
        f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")


@pytest.mark.parametrize("root_tag", ["testsuites", "testsuite"])
def test_complete_synthetic_current_collection_is_accepted_without_sidecar(inventory, complete_report,
                                                                           check_api, root_tag):
    document = complete_report if root_tag == "testsuites" else complete_report.find("testsuite")
    require_exit(check_api(document), True)


def test_report_api_is_inventory_driven_not_a_frozen_140_baseline(inventory, tmp_path):
    """A self-consistent smaller inventory (one real file) validates on its own."""
    rows = [row for row in inventory if row["nodeid"].startswith("tests/testdata/test_schema.py::")]
    assert rows and len(rows) != 140
    root = ET.Element("testsuite", name="pytest", time="0")
    for row in rows:
        ET.SubElement(root, "testcase", classname=row["classname"], name=row["name"],
                      file=row["file"], time="0")
    recount(root)
    inventory_path = tmp_path / "subset-inventory.json"
    inventory_path.write_text(json.dumps(rows), encoding="utf-8")
    report = tmp_path / "synthetic-subset.xml"
    report.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
    assert CHECKER.is_file(), f"checker is not implemented: {CHECKER}"
    result = invoke([sys.executable, "-B", "-c", VALIDATE_DRIVER, str(inventory_path), str(report)],
                    tmp_path, label="validate-subset", timeout=60)
    require_exit(result, True)


@pytest.mark.parametrize("group", REQUIRED_GROUPS)
def test_missing_required_group_is_rejected(complete_report, check_api, group):
    suite = complete_report.find("testsuite")
    for case in list(suite):
        if case.get("classname", "").startswith(f"tests.{group}."):
            suite.remove(case)
    recount(complete_report)
    require_exit(check_api(complete_report), False)


def test_one_passing_proxy_per_group_is_not_a_complete_run(complete_report, check_api):
    suite = complete_report.find("testsuite")
    kept = set()
    for case in list(suite):
        group = case.get("classname", "").split(".")[1]
        if group in kept or case.find("skipped") is not None:
            suite.remove(case)
        else:
            kept.add(group)
    assert set(REQUIRED_GROUPS) <= kept
    recount(complete_report)
    require_exit(check_api(complete_report), False)


@pytest.mark.parametrize("mutation", ["missing", "extra", "duplicate"])
def test_missing_unknown_or_duplicate_testcase_is_rejected(inventory, complete_report, check_api, mutation):
    suite = complete_report.find("testsuite")
    row = next(r for r in inventory if ordinary(r))
    case = next(c for c in suite.findall("testcase")
                if (c.get("classname"), c.get("name")) == (row["classname"], row["name"]))
    if mutation == "missing":
        suite.remove(case)
    else:
        ET.SubElement(suite, "testcase", classname=case.get("classname"),
                     name="test_not_in_current_collection" if mutation == "extra" else case.get("name"),
                     file=row["file"], time="0")
    recount(complete_report)
    require_exit(check_api(complete_report), False)


@pytest.mark.parametrize("outcome", ["skip", "xfail", "failure", "error"])
def test_nonpassing_ordinary_case_is_rejected(inventory, complete_report, check_api, outcome):
    suite = complete_report.find("testsuite")
    row = next(r for r in inventory if ordinary(r) and r["file"].startswith("tests/testdata/"))
    case = next(c for c in suite.findall("testcase")
                if (c.get("classname"), c.get("name")) == (row["classname"], row["name"]))
    tag = "skipped" if outcome in {"skip", "xfail"} else outcome
    kind = "pytest.xfail" if outcome == "xfail" else "pytest.skip"
    ET.SubElement(case, tag, type=kind, message="intentional synthetic negative")
    recount(complete_report)
    require_exit(check_api(complete_report), False)


@pytest.mark.parametrize("xml", [
    "", "<", "<testsuites>", "<testsuite><testcase></testsuite>", "<report/>", "<testcase/>",
    "<testsuites/>", '<testsuite tests="99999" failures="0" errors="0" skipped="0"/>',
    '<testsuites><testsuite tests="99999" failures="0" errors="0" skipped="0"/></testsuites>',
])
def test_empty_broken_or_summary_only_report_is_rejected(check_api, xml):
    require_exit(check_api(xml), False)


def test_missing_report_file_is_rejected(check_api):
    require_exit(check_api(None), False)


def test_cli_advertises_no_producer_profile(tmp_path):
    # The ordinary CLI surface must not offer the historical producer profile.
    assert CHECKER.is_file(), f"checker is not implemented: {CHECKER}"
    result = invoke([sys.executable, "-B", str(CHECKER), "--help"], tmp_path,
                    label="cli-help", timeout=60)
    require_success(result)
    combined = (result.stdout + result.stderr).lower()
    assert "producer-smoke" not in combined, "the CLI still exposes the historical producer profile"


@pytest.mark.parametrize("counter,value", [("tests", "0"), ("tests", "99999"),
                                           ("failures", "1"), ("errors", "1"), ("skipped", "99999")])
def test_misleading_summary_counters_are_rejected(complete_report, check_api, counter, value):
    complete_report.find("testsuite").set(counter, value)
    require_exit(check_api(complete_report), False)


def test_failure_cannot_be_hidden_by_zero_summary(complete_report, check_api):
    suite = complete_report.find("testsuite")
    case = next(c for c in suite.findall("testcase") if c.find("skipped") is None)
    ET.SubElement(case, "failure", message="counterfeit passing summary")
    # Deliberately leave failures=0.
    require_exit(check_api(complete_report), False)


def test_network_skip_with_exact_reason_is_accepted(complete_report, check_api):
    require_exit(check_api(complete_report), True)


def test_executed_network_case_is_not_an_offline_run(inventory, complete_report, check_api):
    network = [row for row in inventory if row["network"]]
    assert network, "the ordinary contract requires explicitly excluded network tests in collection"
    suite = complete_report.find("testsuite")
    row = network[0]
    case = next(c for c in suite.findall("testcase")
                if (c.get("classname"), c.get("name")) == (row["classname"], row["name"]))
    case.remove(case.find("skipped"))
    recount(complete_report)
    require_exit(check_api(complete_report), False)


@pytest.mark.parametrize("disguise", ["foreign reason", "network reason on ordinary row"])
def test_exclusion_label_does_not_authorize_skipping_ordinary_case(inventory, complete_report,
                                                                    check_api, disguise):
    suite = complete_report.find("testsuite")
    row = next(r for r in inventory if ordinary(r) and r["file"].startswith("tests/core/"))
    case = next(c for c in suite.findall("testcase")
                if (c.get("classname"), c.get("name")) == (row["classname"], row["name"]))
    assert case.find("skipped") is None
    if disguise == "network reason on ordinary row":
        props = ET.SubElement(case, "properties")
        ET.SubElement(props, "property", name="network", value="true")
        ET.SubElement(case, "skipped", type="pytest.skip", message=NETWORK_REASON)
    else:
        ET.SubElement(case, "skipped", type="pytest.skip", message="unrelated skip text")
    recount(complete_report)
    require_exit(check_api(complete_report), False)


def test_default_profile_requires_saved_notebook_test(inventory, complete_report, check_api):
    nodeid = (
        "tests/showcase/test_notebook.py::test_saved_notebook_outputs_are_executed_and_nonempty"
    )
    row, = [entry for entry in inventory if entry["nodeid"] == nodeid]
    assert ordinary(row), nodeid
    suite = complete_report.find("testsuite")
    case, = [case for case in suite.findall("testcase")
             if (case.get("classname"), case.get("name")) == (row["classname"], row["name"])]
    assert case.find("skipped") is None
    suite.remove(case)
    recount(complete_report)
    result = check_api(complete_report)
    require_exit(result, False)
    assert nodeid in result.stderr


@pytest.fixture(scope="module")
def bounded_real_run(tmp_path_factory):
    """Real focused pytest over one small file; bounded evidence, never a full gate."""
    directory = tmp_path_factory.mktemp("offline-contract-bounded")
    report = directory / "focused.xml"
    result = invoke([sys.executable, "-B", "-m", "pytest", "tests/testdata/test_schema.py", "-q",
                     "-p", "no:cacheprovider", "--junitxml=" + str(report)],
                    directory, label="focused-pytest", timeout=600)
    require_success(result)
    assert report.is_file()
    return directory, report


def test_real_bounded_report_is_accepted_by_pure_api_without_sidecar(inventory, bounded_real_run, tmp_path):
    """The agreed interface has no scoped CLI profile; a focused real JUnit is
    validated by the pure API against the matching filtered collection rows."""
    directory, report = bounded_real_run
    rows = [row for row in inventory
            if row["nodeid"].startswith("tests/testdata/test_schema.py::")]
    assert rows
    inventory_path = tmp_path / "focused-inventory.json"
    inventory_path.write_text(json.dumps(rows), encoding="utf-8")
    result = invoke([sys.executable, "-B", "-c", VALIDATE_DRIVER, str(inventory_path), str(report)],
                    tmp_path, label="api-real-focused", timeout=60)
    require_success(result)
    assert not Path(str(report) + ".producer.json").exists(), "the report API must not require a sidecar"


def test_real_bounded_report_is_not_admitted_as_full_run(bounded_real_run, tmp_path):
    directory, report = bounded_real_run
    result = invoke([sys.executable, "-B", str(CHECKER), str(report)],
                    tmp_path, label="cli-full-negative", timeout=300)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "rejected" in (result.stdout + result.stderr).lower()
