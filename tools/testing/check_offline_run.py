"""Check ordinary offline JUnit coverage against a fresh collection of this checkout.

Import is inert and needs only the standard library. The CLI collects (never
executes) the unfiltered tests in a separate process using the same interpreter.
A report is evidence of outcomes, not a cryptographic attestation of execution;
keep its command, exact tree, environment and raw logs with acceptance evidence.
"""

import argparse
import ast
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET


class OfflineReportError(ValueError):
    """The report does not establish a complete ordinary offline run."""


# These are the accepted suite's responsibilities, not a total testcase count.
REQUIRED_GROUPS = (
    "adapters", "adx_regression", "closed_bar_stability", "core", "history_bounds",
    "indicators", "infrastructure", "library_regressions", "live_bar_boundaries",
    "offline_date_regression", "pandas_source_regression", "plotting_group_regression",
    "scenarios", "source_contexts", "testdata", "volume_clusters_regression",
)

_COLLECTOR = r'''
import json
from pathlib import Path
import sys
import pytest
from _pytest.junitxml import mangle_test_address

class Inventory:
    def pytest_collection_finish(self, session):
        import live_trading_indicators as lti
        root = session.config.rootpath
        assert Path(lti.__file__).resolve() == root / "src/live_trading_indicators/__init__.py"
        rows = []
        for item in session.items:
            address = mangle_test_address(item.nodeid)
            rows.append({"nodeid": item.nodeid, "classname": ".".join(address[:-1]),
                         "name": address[-1], "file": item.path.relative_to(session.config.rootpath).as_posix(),
                         "network": item.get_closest_marker("network") is not None,
                         "benchmark": item.get_closest_marker("benchmark") is not None,
                         "xfail": item.get_closest_marker("xfail") is not None})
        Path(sys.argv[1]).write_text(json.dumps(rows), encoding="utf-8")

raise SystemExit(pytest.main(["tests", "--collect-only", "-q", "-o", "addopts=",
                             "-m", "", "-p", "no:cacheprovider"], plugins=[Inventory()]))
'''


class _TreeBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise OfflineReportError("DOCTYPE is not supported")


def collect_inventory(root):
    """Collect all ordinary, network and benchmark IDs, without running any body."""
    environment = os.environ.copy()
    environment.pop("PYTEST_ADDOPTS", None)
    environment.pop("PYTEST_PLUGINS", None)
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    with TemporaryDirectory(prefix="lti-offline-inventory-") as directory:
        output = Path(directory) / "inventory.json"
        result = subprocess.run([sys.executable, "-c", _COLLECTOR, str(output)], cwd=root,
                                env=environment, capture_output=True, text=True)
        if result.returncode != 0 or not output.is_file():
            raise OfflineReportError(f"collection failed (exit {result.returncode}):\n"
                                     f"{result.stdout}\n{result.stderr}")
        inventory = json.loads(output.read_text(encoding="utf-8"))
    _check_inventory(root, inventory)
    return inventory


def _check_inventory(root, inventory):
    if not inventory:
        raise OfflineReportError("empty collection")
    files = {row["file"] for row in inventory}
    ordinary_files = {row["file"] for row in inventory if not row["network"] and not row["benchmark"]}
    missing_groups = [group for group in REQUIRED_GROUPS
                      if not any(name.startswith(f"tests/{group}/") for name in ordinary_files)]
    if missing_groups:
        raise OfflineReportError(f"missing required groups in collection: {missing_groups}")
    legacy_map = (root / "docs/testing/test-migration-map.md").read_text(encoding="utf-8")
    for path in sorted((root / "tests").rglob("test_*.py")):
        relative = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        has_tests = any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and node.name.startswith("test_") for node in ast.walk(tree))
        if has_tests and relative not in files:
            raise OfflineReportError(f"test file hidden from collection: {relative}")
        if not has_tests and path.parent == root / "tests" and relative not in legacy_map:
            raise OfflineReportError(f"unmapped original test file: {relative}")
    # The deferred wrapper deliberately does not match test_*.py. Do not run it.
    if any(row["file"].endswith("/deferred_zigzag.py") for row in inventory):
        raise OfflineReportError("TASK-024 deferred numeric profile is not ordinary offline coverage")
    endpoints = [row for row in inventory if row["file"] == "tests/test_ZigZag.py"]
    if len(endpoints) != 2 or any(row["network"] or row["benchmark"] for row in endpoints):
        raise OfflineReportError("both original ZigZag endpoint regressions are mandatory")
    for row in inventory:
        if row["xfail"]:
            raise OfflineReportError(f"unexpected xfail marker: {row['nodeid']}")
        if row["network"] and row["benchmark"]:
            raise OfflineReportError(f"conflicting exclusion markers: {row['nodeid']}")


def _counter(element, name, expected):
    value = element.get(name)
    if value is not None and (not value.isascii() or not value.isdecimal() or int(value) != expected):
        raise OfflineReportError(f"inconsistent {name} counter: {value!r}, actual {expected}")


def _validate_structure(element):
    allowed = {
        "testsuites": {"testsuite"},
        "testsuite": {"testcase", "properties", "system-out", "system-err"},
        "testcase": {"properties", "system-out", "system-err", "skipped", "failure", "error"},
        "properties": {"property"},
        "property": set(), "system-out": set(), "system-err": set(),
        "skipped": set(), "failure": set(), "error": set(),
    }
    if element.tag not in allowed:
        raise OfflineReportError(f"unexpected XML element: {element.tag}")
    for child in element:
        if child.tag not in allowed[element.tag]:
            raise OfflineReportError(f"unexpected {child.tag} inside {element.tag}")
        _validate_structure(child)
    if element.tag in {"testsuite", "testsuites"}:
        cases = list(element.iter("testcase"))
        _counter(element, "tests", len(cases))
        for counter, tag in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped")):
            _counter(element, counter, sum(len(case.findall(tag)) for case in cases))
        if not cases:
            raise OfflineReportError("empty test suite")


def validate_report(xml, inventory):
    """Validate XML bytes/text against collected metadata; return group pass counts."""
    try:
        root = ET.fromstring(xml, parser=ET.XMLParser(target=_TreeBuilder()))
    except (ET.ParseError, ValueError) as exc:
        raise OfflineReportError(f"malformed report: {exc}") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise OfflineReportError("expected testsuite or testsuites root")
    _validate_structure(root)
    expected = {}
    for row in inventory:
        key = (row["classname"], row["name"])
        if key in expected:
            raise OfflineReportError(f"ambiguous collected JUnit identity: {key}")
        expected[key] = row
    if not expected:
        raise OfflineReportError("empty required inventory")
    seen = set()
    passed = Counter()
    for case in root.iter("testcase"):
        key = (case.get("classname"), case.get("name"))
        if key in seen:
            raise OfflineReportError(f"duplicate testcase: {key}")
        seen.add(key)
        if key not in expected:
            raise OfflineReportError(f"unknown testcase (not collected from this checkout): {key}")
        row = expected[key]
        if case.get("file") not in (None, row["file"]):
            raise OfflineReportError(f"conflicting file provenance: {key}")
        if case.findall("failure") or case.findall("error"):
            raise OfflineReportError(f"failure/error: {row['nodeid']}")
        if any(case.get(attr, "passed").lower() not in {"passed", "pass"} for attr in ("status", "result")):
            raise OfflineReportError(f"non-passing status: {row['nodeid']}")
        skipped = case.findall("skipped")
        if skipped:
            reason = "network test requires explicit --run-network (network remains blocked)"
            exclusion = (row["network"] and skipped[0].get("message") == reason
                         or row["benchmark"] and skipped[0].get("message") == "explicit benchmark exclusion")
            if len(skipped) != 1 or skipped[0].get("type") != "pytest.skip" or not exclusion:
                raise OfflineReportError(f"unexpected skip/xfail: {row['nodeid']}")
        elif row["network"]:
            raise OfflineReportError(f"network execution is not an ordinary offline run: {row['nodeid']}")
        elif not row["benchmark"]:
            passed[row["file"].split("/")[1]] += 1
    missing = [row["nodeid"] for key, row in expected.items()
               if key not in seen and not row["network"] and not row["benchmark"]]
    if missing:
        raise OfflineReportError(f"missing {len(missing)} mandatory testcase(s): {missing[:10]}")
    if not passed:
        raise OfflineReportError("no ordinary passed tests")
    return dict(sorted(passed.items()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, metavar="REPORT.xml")
    parser.add_argument("--profile", choices=("full", "producer-smoke"), default="full",
                        help="producer-smoke checks H140/R8 only and is not a full offline gate")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    try:
        xml = args.report.read_bytes()
        inventory = collect_inventory(root)
        if args.profile == "producer-smoke":
            inventory = [row for row in inventory if row["file"].startswith("tests/testdata/")]
        counts = validate_report(xml, inventory)
        # Import only for CLI provenance validation; the structural API stays inert.
        sys.path.insert(0, str(root))
        sys.path.insert(0, str(root / "tests"))
        from infrastructure.producer_routing import RoutingError, validate_routing
        try:
            routing = validate_routing(args.report, inventory, profile=args.profile)
        except RoutingError as exc:
            raise OfflineReportError(str(exc)) from exc
    except (OSError, OfflineReportError, SyntaxError, json.JSONDecodeError) as exc:
        print(f"Offline report rejected: {exc}", file=sys.stderr)
        return 1
    label = ("Complete ordinary offline report" if args.profile == "full"
             else "Small producer-only report (not full gate)")
    print(label + ": " + json.dumps(counts, sort_keys=True))
    print("Executed source contexts: " + json.dumps(routing, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
