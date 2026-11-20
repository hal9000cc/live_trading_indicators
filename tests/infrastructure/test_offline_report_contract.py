"""Structural TASK-008 report checks; generated JUnit is explicitly synthetic.

The acceptance fixture uses the real default collection, never checker internals
or a hand-picked green subset. It proves report validation, not test execution.
F3 execution provenance is checked separately by test_producer_routing_contract;
synthetic positives exercise the public pure validator, never CLI admission.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "tools/testing/check_offline_run.py"
PRIMARY_GROUPS = ("adapters", "core", "indicators", "infrastructure", "scenarios", "testdata")
# These accepted regressions are part of root pytest too, not optional profiles.
REQUIRED_GROUPS = PRIMARY_GROUPS + (
    "adx_regression", "closed_bar_stability", "history_bounds", "library_regressions",
    "live_bar_boundaries", "offline_date_regression", "pandas_source_regression",
    "plotting_group_regression", "source_contexts", "volume_clusters_regression",
)
NETWORK_REASON = "network test requires explicit --run-network (network remains blocked)"
STRUCTURAL_CHECK = '''
import json
from pathlib import Path
import sys
from tools.testing.check_offline_run import collect_inventory, validate_report

try:
    counts = validate_report(Path(sys.argv[2]).read_bytes(), collect_inventory(Path(sys.argv[1])))
except Exception as exc:
    print(f"Synthetic structural report rejected: {exc}", file=sys.stderr)
    raise SystemExit(1)
print("Complete synthetic structural report: " + json.dumps(counts, sort_keys=True))
'''
COLLECT_PLUGIN = '''
import json
import os
from pathlib import Path
import sys

def pytest_collection_finish(session):
    roots = [str(p._environment.root) for p in session.config.pluginmanager.get_plugins()
             if hasattr(p, '_environment')]
    Path(os.environ['OFFLINE_CONTRACT_COLLECTION']).write_text(json.dumps({
        'items': [{'id': i.nodeid, 'marks': [m.name for m in i.iter_markers()]}
                  for i in session.items],
        'import': str(Path(sys.modules['live_trading_indicators'].__file__).resolve()),
        'roots': roots}))
'''


def child_environment():
    env = os.environ.copy()
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(key, None)
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join(map(str, (ROOT / "src", ROOT / "tests", ROOT))))
    return env


@pytest.fixture(scope="module")
def default_collection(tmp_path_factory):
    folder = tmp_path_factory.mktemp("offline-report-collection")
    (folder / "offline_contract_collect.py").write_text(COLLECT_PLUGIN, encoding="utf-8")
    env = child_environment()
    env["PYTHONPATH"] += os.pathsep + str(folder)
    output = folder / "items.json"
    env["OFFLINE_CONTRACT_COLLECTION"] = str(output)
    argv = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p",
            "offline_contract_collect", "-o", f"cache_dir={folder / 'cache'}"]
    result = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=90)
    (folder / "stdout.txt").write_text(result.stdout, encoding="utf-8")
    (folder / "stderr.txt").write_text(result.stderr, encoding="utf-8")
    (folder / "invocation.json").write_text(json.dumps(
        {"argv": argv, "cwd": str(ROOT), "env": env, "exit": result.returncode}, indent=2))
    assert result.returncode == 0, result.stdout + result.stderr
    profile = json.loads(output.read_text(encoding="utf-8"))
    assert profile["import"] == str(ROOT / "src/live_trading_indicators/__init__.py")
    assert profile["roots"] and all(not Path(p).exists() for p in profile["roots"])
    items = profile["items"]
    assert len({item["id"] for item in items}) == len(items) > 0
    assert all("deferred_zigzag.py" not in item["id"] for item in items)
    assert all(not {"skip", "skipif", "xfail", "benchmark"} & set(item["marks"]) for item in items)
    for group in REQUIRED_GROUPS:
        assert any(i["id"].startswith(f"tests/{group}/") for i in items), group
    return items


def recount(root):
    """Truthful pytest-style counters, except in tests explicitly corrupting them."""
    for suite in root.findall("testsuite") if root.tag == "testsuites" else [root]:
        cases = suite.findall("testcase")
        suite.attrib.update(tests=str(len(cases)), failures=str(sum(c.find("failure") is not None for c in cases)),
                            errors=str(sum(c.find("error") is not None for c in cases)),
                            skipped=str(sum(c.find("skipped") is not None for c in cases)))


@pytest.fixture
def complete_report(default_collection):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", name="pytest", time="0")
    for item in default_collection:
        module, *parts = item["id"].split("::")
        classname = module[:-3].replace("/", ".")
        if len(parts) > 1:
            classname += "." + ".".join(parts[:-1])
        case = ET.SubElement(suite, "testcase", classname=classname, name=parts[-1], time="0")
        if "network" in item["marks"]:
            ET.SubElement(case, "skipped", type="pytest.skip", message=NETWORK_REASON).text = NETWORK_REASON
    recount(root)
    return root


@pytest.fixture
def check(tmp_path):
    def invoke(document):
        # Every negative also requires the executable; absence cannot yield a
        # misleading green merely because Python returned a nonzero exit code.
        assert CHECKER.is_file(), f"TASK-008 checker is not implemented: {CHECKER}"
        report = tmp_path / "synthetic-report.xml"
        if isinstance(document, ET.Element):
            report.write_bytes(ET.tostring(document, encoding="utf-8", xml_declaration=True))
        elif document is not None:
            report.write_text(document, encoding="utf-8")
        argv = [sys.executable, "-c", STRUCTURAL_CHECK, str(ROOT), str(report)]
        env = child_environment()
        result = subprocess.run(argv, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
        (tmp_path / "stdout.txt").write_text(result.stdout, encoding="utf-8")
        (tmp_path / "stderr.txt").write_text(result.stderr, encoding="utf-8")
        (tmp_path / "invocation.json").write_text(json.dumps(
            {"synthetic": True, "structural_only": True,
             "argv": argv, "cwd": str(tmp_path), "env": env,
             "exit": result.returncode}, indent=2))
        return result
    return invoke


def require_exit(result, success):
    assert (result.returncode == 0) == success, (
        f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")


@pytest.mark.parametrize("root_tag", ["testsuites", "testsuite"])
def test_complete_synthetic_default_report_is_accepted(check, complete_report, root_tag):
    document = complete_report if root_tag == "testsuites" else complete_report.find("testsuite")
    require_exit(check(document), True)


@pytest.mark.parametrize("group", REQUIRED_GROUPS)
def test_missing_required_group_is_rejected(check, complete_report, group):
    suite = complete_report.find("testsuite")
    for case in list(suite):
        if case.get("classname", "").startswith(f"tests.{group}."):
            suite.remove(case)
    recount(complete_report)
    require_exit(check(complete_report), False)


@pytest.mark.parametrize("classname", ["tests.indicators.test_archive", "tests.test_ZigZag",
                                       "tests.scenarios.test_indicator_ranges"])
def test_mandatory_subset_cannot_be_lost_inside_present_group(check, complete_report, classname):
    suite = complete_report.find("testsuite")
    removed = [c for c in suite.findall("testcase") if c.get("classname") == classname]
    assert removed, classname
    for case in removed:
        suite.remove(case)
    recount(complete_report)
    require_exit(check(complete_report), False)


def test_one_passing_proxy_per_group_is_not_a_complete_run(check, complete_report):
    suite = complete_report.find("testsuite")
    kept = set()
    for case in list(suite):
        group = case.get("classname").split(".")[1]
        if group in kept or case.find("skipped") is not None:
            suite.remove(case)
        else:
            kept.add(group)
    assert set(REQUIRED_GROUPS) <= kept
    recount(complete_report)
    require_exit(check(complete_report), False)


def test_single_missing_mandatory_archive_case_is_rejected(check, complete_report):
    suite = complete_report.find("testsuite")
    case = next(c for c in suite.findall("testcase")
                if c.get("classname") == "tests.indicators.test_archive")
    suite.remove(case)
    recount(complete_report)
    require_exit(check(complete_report), False)


@pytest.mark.parametrize("group", PRIMARY_GROUPS)
@pytest.mark.parametrize("outcome", ["skip", "xfail", "failure", "error"])
def test_nonpassing_mandatory_case_is_rejected(check, complete_report, group, outcome):
    case = next(c for c in complete_report.iter("testcase")
                if c.get("classname", "").startswith(f"tests.{group}."))
    tag = "skipped" if outcome in {"skip", "xfail"} else outcome
    kind = "pytest.xfail" if outcome == "xfail" else "pytest.skip"
    ET.SubElement(case, tag, type=kind, message="intentional synthetic negative")
    recount(complete_report)
    require_exit(check(complete_report), False)


@pytest.mark.parametrize("xml", [
    "", "<", "<testsuites>", "<testsuite><testcase></testsuite>", "<report/>", "<testcase/>",
    "<testsuites/>", '<testsuite tests="99999" failures="0" errors="0" skipped="0"/>',
    '<testsuites><testsuite tests="99999" failures="0" errors="0" skipped="0"/></testsuites>',
])
def test_empty_broken_or_summary_only_report_is_rejected(check, xml):
    require_exit(check(xml), False)


def test_missing_report_is_rejected(check):
    require_exit(check(None), False)


@pytest.mark.parametrize("counter,value", [("tests", "0"), ("tests", "99999"),
                                           ("failures", "1"), ("errors", "1"), ("skipped", "99999")])
def test_misleading_summary_counters_are_rejected(check, complete_report, counter, value):
    complete_report.find("testsuite").set(counter, value)
    require_exit(check(complete_report), False)


def test_failure_cannot_be_hidden_by_zero_summary(check, complete_report):
    case = next(c for c in complete_report.iter("testcase") if c.find("skipped") is None)
    ET.SubElement(case, "failure", message="counterfeit passing summary")
    # Deliberately leave failures=0.
    require_exit(check(complete_report), False)


def test_explicit_network_exclusion_does_not_require_release_execution(check, complete_report):
    network = [c for c in complete_report.iter("testcase")
               if c.get("classname", "").startswith("tests.network.")]
    assert network and all(c.find("skipped") is not None for c in network)
    require_exit(check(complete_report), True)


def test_network_deselection_keeps_complete_offline_coverage(check, complete_report):
    suite = complete_report.find("testsuite")
    for case in list(suite):
        if case.get("classname", "").startswith("tests.network."):
            suite.remove(case)
    recount(complete_report)
    require_exit(check(complete_report), True)


def test_explicit_benchmark_exclusion_keeps_complete_offline_coverage(check, complete_report):
    suite = complete_report.find("testsuite")
    case = ET.SubElement(suite, "testcase", classname="tests.core.test_benchmark", name="test_benchmark", time="0")
    ET.SubElement(case, "skipped", type="pytest.skip", message="explicit benchmark exclusion")
    recount(complete_report)
    require_exit(check(complete_report), True)


@pytest.mark.parametrize("disguise", ["network reason", "benchmark reason", "network property"])
def test_exclusion_label_does_not_authorize_skipping_mandatory_case(check, complete_report, disguise):
    case = next(c for c in complete_report.iter("testcase")
                if c.get("classname", "").startswith("tests.core.") and c.find("skipped") is None)
    if disguise == "network property":
        props = ET.SubElement(case, "properties")
        ET.SubElement(props, "property", name="network", value="true")
    reason = NETWORK_REASON if disguise != "benchmark reason" else "explicit benchmark exclusion"
    ET.SubElement(case, "skipped", type="pytest.skip", message=reason)
    recount(complete_report)
    require_exit(check(complete_report), False)


def test_excluded_cases_cannot_replace_required_group(check, complete_report):
    suite = complete_report.find("testsuite")
    for case in list(suite):
        if case.get("classname", "").startswith("tests.indicators."):
            case.set("classname", "tests.network.test_smoke")
            ET.SubElement(case, "skipped", type="pytest.skip", message=NETWORK_REASON)
    recount(complete_report)
    require_exit(check(complete_report), False)


@pytest.mark.parametrize("outcome", ["failure", "error", "xfail"])
def test_exclusion_does_not_hide_failed_or_xfailed_network_case(check, complete_report, outcome):
    case = next(c for c in complete_report.iter("testcase")
                if c.get("classname", "").startswith("tests.network."))
    case.remove(case.find("skipped"))
    ET.SubElement(case, "skipped" if outcome == "xfail" else outcome,
                  type="pytest.xfail" if outcome == "xfail" else "synthetic", message="negative network fixture")
    recount(complete_report)
    require_exit(check(complete_report), False)
