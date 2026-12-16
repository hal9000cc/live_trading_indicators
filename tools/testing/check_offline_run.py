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
import re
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

# Keep the checker's acceptance list independent of the marker producer.
WINDOWS_NOTEBOOK_REASONS = {
    "tests/showcase/test_notebook.py::test_saved_notebook_outputs_are_executed_and_nonempty":
        "saved cell execution counts and outputs",
    "tests/showcase/test_notebook.py::test_gallery_covers_live_catalog_and_a_separate_range_chart":
        "saved notebook chart gallery",
    "tests/showcase/test_notebook.py::test_saved_notebook_explains_actual_version_and_market_window_in_utc":
        "saved notebook provenance and stdout",
    "tests/showcase/test_notebook.py::test_notebook_never_silently_skips_catalog_entries":
        "saved notebook cell execution policy",
    "tests/showcase/test_execution.py::test_controlled_notebook_exercises_public_path_and_sqlite_lifecycle":
        "controlled notebook execution lifecycle",
    "tests/showcase/test_execution.py::test_single_request_six_second_grace_accepts_real_exit_after_reply_delay":
        "notebook kernel delayed shutdown",
    "tests/showcase/test_execution.py::test_grace_expiry_fails_even_though_the_real_process_exits_zero_later":
        "notebook shutdown timeout contract",
    "tests/showcase/test_execution.py::test_external_sigterm_death_after_the_reply_is_a_failed_exit":
        "notebook kernel exit after reply",
    "tests/showcase/test_execution.py::test_producer_aborts_before_export_when_grace_expires":
        "notebook execution stops before export on timeout",
    "tests/showcase/test_execution.py::test_product_small_matches_independent_input_public_calls_and_outputs":
        "product notebook execution and outputs",
    "tests/showcase/test_replay_identity.py::"
    "test_replay_accepts_true_distinct_git_history_with_identical_executed_sources":
        "saved and replayed notebook execution provenance",
    "tests/showcase/test_replay_identity.py::"
    "test_replay_rejects_falsified_execution_source_identity[baseTreeAtExecution]":
        "recorded notebook execution tree",
    "tests/showcase/test_replay_identity.py::test_replay_rejects_falsified_execution_source_identity[files]":
        "recorded notebook launcher source hashes",
    "tests/showcase/test_replay_identity.py::"
    "test_replay_rejects_falsified_execution_source_identity[libraryDiffSha256]":
        "recorded notebook execution library diff hash",
    "tests/showcase/test_replay_identity.py::test_replay_rejects_git_tree_in_place_of_execution_commit[saved]":
        "saved notebook execution commit type",
    "tests/showcase/test_replay_identity.py::test_replay_rejects_git_tree_in_place_of_execution_commit[replay]":
        "replayed notebook execution commit type",
    "tests/showcase/test_replay_identity.py::test_replay_rejects_a_commit_whose_library_tree_changed[saved]":
        "saved notebook execution library tree",
    "tests/showcase/test_replay_identity.py::test_replay_rejects_a_commit_whose_library_tree_changed[replay]":
        "replayed notebook execution library tree",
}

NETWORK_REASON = "network test requires explicit --run-network (network remains blocked)"
WINDOWS_NETWORK_FUNCTIONS = {
    "tests/network/test_smoke.py::test_exchange_smoke",
    "tests/network/test_history_bounds.py::test_february_2024_hourly",
    "tests/network/test_history_bounds.py::test_binance_global_hourly",
    "tests/network/test_history_bounds.py::test_binance_before_listing",
    "tests/network/test_history_bounds.py::test_bybit_global_start_is_proven_or_unknown",
}
WINDOWS_SMALL_NODES = {
    "tests/scenarios/test_small_path.py::test_history_update_close_next_and_restart",
    "tests/scenarios/test_small_path.py::test_comparator_detects_in_memory_mismatch",
    "tests/showcase/test_notebook.py::test_saved_notebook_outputs_are_executed_and_nonempty",
    "tests/network/test_smoke.py::test_exchange_smoke[binance_spot]",
}
PROFILES = ("ordinary", "windows", "windows-small")

_COLLECTOR = r'''
from collections import Counter
import json
from pathlib import Path
import sys
import pytest
from _pytest.junitxml import mangle_test_address

class Inventory:
    def __init__(self):
        self.windows = sys.argv[2] == "windows"
        self.collected = []

    def pytest_itemcollected(self, item):
        if self.windows:
            self.collected.append(item.nodeid)

    def pytest_collection_finish(self, session):
        import live_trading_indicators as lti
        root = session.config.rootpath
        if self.windows:
            if root.resolve() != Path.cwd().resolve():
                raise pytest.UsageError("unexpected collection root")
            if Counter(self.collected) != Counter(item.nodeid for item in session.items):
                raise pytest.UsageError("fresh inventory was filtered after collection")
        assert Path(lti.__file__).resolve() == root / "src/live_trading_indicators/__init__.py"
        rows = []
        for item in session.items:
            address = mangle_test_address(item.nodeid)
            row = {"nodeid": item.nodeid, "classname": ".".join(address[:-1]),
                   "name": address[-1], "file": item.path.relative_to(root).as_posix(),
                   "network": item.get_closest_marker("network") is not None,
                   "benchmark": item.get_closest_marker("benchmark") is not None,
                   "xfail": item.get_closest_marker("xfail") is not None}
            if self.windows:
                row["skip"] = any(mark.name in {"skip", "skipif"} for mark in item.iter_markers())
                row["notebook_only"] = [{"args": list(mark.args), "kwargs": mark.kwargs}
                                        for mark in item.iter_markers("notebook_only")]
            rows.append(row)
        Path(sys.argv[1]).write_text(json.dumps(rows), encoding="utf-8")

raise SystemExit(pytest.main(["tests", "--collect-only", "-q", "-o", "addopts=",
                             "-m", "", "-p", "no:cacheprovider"], plugins=[Inventory()]))
'''


class _TreeBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise OfflineReportError("DOCTYPE is not supported")


def collect_inventory(root, *, profile="ordinary"):
    """Collect all ordinary, network and benchmark IDs, without running any body."""
    if profile not in PROFILES:
        raise OfflineReportError(f"unknown offline profile: {profile!r}")
    environment = os.environ.copy()
    environment.pop("PYTEST_ADDOPTS", None)
    environment.pop("PYTEST_PLUGINS", None)
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    windows = profile != "ordinary"
    if windows:
        environment["PYTHONUTF8"] = "1"
    with TemporaryDirectory(prefix="lti-offline-inventory-") as directory:
        output = Path(directory) / "inventory.json"
        result = subprocess.run([sys.executable, "-c", _COLLECTOR, str(output), "windows" if windows else "ordinary"],
                                cwd=root, env=environment, capture_output=True, text=True,
                                encoding="utf-8" if windows else None)
        if result.returncode != 0 or not output.is_file():
            raise OfflineReportError(f"collection failed (exit {result.returncode}):\n"
                                     f"{result.stdout}\n{result.stderr}")
        inventory = json.loads(output.read_text(encoding="utf-8"))
    _check_inventory(root, inventory, windows=windows)
    return inventory


def _function_id(nodeid):
    return nodeid.partition("[")[0]


def _declared_tests(tree, prefix):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            yield prefix + node.name
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            yield from _declared_tests(node, prefix + node.name + "::")


def _check_inventory(root, inventory, *, windows=False):
    if not inventory:
        raise OfflineReportError("empty collection")
    files = {row["file"] for row in inventory}
    if windows:
        ordinary_files = {row["file"] for row in inventory if not _windows_skip_reason(row)}
        collected_functions = {_function_id(row["nodeid"]) for row in inventory}
    else:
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
        if windows:
            missing_functions = set(_declared_tests(tree, relative + "::")) - collected_functions
            if missing_functions:
                raise OfflineReportError(f"test function hidden from collection: {sorted(missing_functions)}")
        if not has_tests and path.parent == root / "tests" and relative not in legacy_map:
            raise OfflineReportError(f"unmapped original test file: {relative}")
    # The deferred wrapper deliberately does not match test_*.py. Do not run it.
    if any(row["file"].endswith("/deferred_zigzag.py") for row in inventory):
        raise OfflineReportError("the deferred ZigZag numeric profile is not ordinary offline coverage")
    endpoints = [row for row in inventory if row["file"] == "tests/test_ZigZag.py"]
    if len(endpoints) != 2 or any(row["network"] or row["benchmark"] for row in endpoints):
        raise OfflineReportError("both original ZigZag endpoint regressions are mandatory")
    for row in inventory:
        if row["xfail"]:
            raise OfflineReportError(f"unexpected xfail marker: {row['nodeid']}")
        if row["network"] and row["benchmark"]:
            raise OfflineReportError(f"conflicting exclusion markers: {row['nodeid']}")


def _windows_skip_reason(row):
    nodeid = row["nodeid"]
    reason = WINDOWS_NOTEBOOK_REASONS.get(nodeid)
    expected_marks = [] if reason is None else [{"args": [], "kwargs": {"reason": reason}}]
    if row.get("notebook_only") != expected_marks:
        raise OfflineReportError(f"incorrect notebook_only marker or reason: {nodeid}")
    if row.get("skip") is not False or row.get("xfail") is not False:
        raise OfflineReportError(f"unexpected skip/skipif/xfail marker: {nodeid}")
    network = _function_id(nodeid) in WINDOWS_NETWORK_FUNCTIONS
    if row["network"] != network or (network and row["benchmark"]):
        raise OfflineReportError(f"incorrect network marker: {nodeid}")
    if reason is not None:
        return "notebook-only on Windows: " + reason
    return NETWORK_REASON if network else None


def _windows_report_scope(inventory, profile):
    ids = {row["nodeid"] for row in inventory}
    if len(ids) != len(inventory):
        raise OfflineReportError("duplicate collected nodeid")
    missing = (WINDOWS_NOTEBOOK_REASONS.keys() | WINDOWS_SMALL_NODES) - ids
    missing |= WINDOWS_NETWORK_FUNCTIONS - {_function_id(nodeid) for nodeid in ids}
    if missing:
        raise OfflineReportError(f"expected profile nodes absent from inventory: {sorted(missing)}")
    skip_reasons = {row["nodeid"]: _windows_skip_reason(row) for row in inventory}
    if profile == "windows-small":
        inventory = [row for row in inventory if row["nodeid"] in WINDOWS_SMALL_NODES]
    return inventory, skip_reasons


def _counter(element, name, expected, *, required):
    value = element.get(name)
    if value is None and required:
        raise OfflineReportError(f"missing {name} counter on {element.tag}")
    if value is not None and (not value.isascii() or not value.isdecimal() or int(value) != expected):
        raise OfflineReportError(f"inconsistent {name} counter: {value!r}, actual {expected}")


def _validate_structure(element, *, windows):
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
        _validate_structure(child, windows=windows)
    if element.tag in {"testsuite", "testsuites"}:
        cases = list(element.iter("testcase"))
        required = windows and element.tag == "testsuite"
        _counter(element, "tests", len(cases), required=required)
        for counter, tag in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped")):
            _counter(element, counter, sum(len(case.findall(tag)) for case in cases), required=required)
        if not cases:
            raise OfflineReportError("empty test suite")


def validate_report(xml, inventory, *, profile="ordinary"):
    """Validate XML bytes/text against collected metadata; return group pass counts."""
    if profile not in PROFILES:
        raise OfflineReportError(f"unknown offline profile: {profile!r}")
    windows = profile != "ordinary"
    skip_reasons = {}
    if windows:
        inventory, skip_reasons = _windows_report_scope(inventory, profile)
    try:
        root = ET.fromstring(xml, parser=ET.XMLParser(target=_TreeBuilder()))
    except (ET.ParseError, ValueError) as exc:
        raise OfflineReportError(f"malformed report: {exc}") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise OfflineReportError("expected testsuite or testsuites root")
    _validate_structure(root, windows=windows)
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
        if windows:
            reason = skip_reasons[row["nodeid"]]
            if reason is None and not skipped:
                passed[row["file"].split("/")[1]] += 1
            elif (reason is None or len(skipped) != 1
                  or skipped[0].get("type") != "pytest.skip" or skipped[0].get("message") != reason):
                raise OfflineReportError(f"unexpected outcome or skip/xfail reason: {row['nodeid']}")
            continue
        if skipped:
            exclusion = (row["network"] and skipped[0].get("message") == NETWORK_REASON
                         or row["benchmark"] and skipped[0].get("message") == "explicit benchmark exclusion")
            if len(skipped) != 1 or skipped[0].get("type") != "pytest.skip" or not exclusion:
                raise OfflineReportError(f"unexpected skip/xfail: {row['nodeid']}")
        elif row["network"]:
            raise OfflineReportError(f"network execution is not an ordinary offline run: {row['nodeid']}")
        elif not row["benchmark"]:
            passed[row["file"].split("/")[1]] += 1
    missing = [row["nodeid"] for key, row in expected.items()
               if key not in seen and (windows or (not row["network"] and not row["benchmark"]))]
    if missing:
        missing_kind = "required JUnit row(s)" if windows else "mandatory testcase(s)"
        raise OfflineReportError(f"missing {len(missing)} {missing_kind}: {missing[:10]}")
    if not passed:
        raise OfflineReportError("no ordinary passed tests")
    return dict(sorted(passed.items()))


def _check_windows_checkout(root, expected_sha):
    if sys.platform != "win32" or sys.implementation.name != "cpython":
        raise OfflineReportError("the Windows CLI profiles require native Windows CPython")
    if Path.cwd().resolve() != root:
        raise OfflineReportError("run the Windows checker from the checkout root")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], encoding="utf-8").strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != root:
        raise OfflineReportError("checker is not in the Git checkout root")
    actual_sha = git("rev-parse", "--verify", "HEAD")
    if actual_sha != expected_sha:
        raise OfflineReportError(f"checkout SHA {actual_sha} does not match expected SHA {expected_sha}")
    if git("status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"):
        raise OfflineReportError("the Windows checkout is dirty")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, metavar="REPORT.xml")
    parser.add_argument("--profile", choices=PROFILES, default="ordinary")
    parser.add_argument("--expected-sha", help="full Git SHA for either Windows profile")
    args = parser.parse_args(argv)
    windows = args.profile != "ordinary"
    if windows and not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", args.expected_sha or ""):
        parser.error("--expected-sha must be a full lowercase Git SHA for Windows profiles")
    if not windows and args.expected_sha:
        parser.error("--expected-sha requires a Windows profile")
    root = Path(__file__).resolve().parents[2]
    try:
        if windows:
            _check_windows_checkout(root, args.expected_sha)
        xml = args.report.read_bytes()
        inventory = collect_inventory(root, profile=args.profile)
        if windows:
            _check_windows_checkout(root, args.expected_sha)
        counts = validate_report(xml, inventory, profile=args.profile)
    except (OSError, OfflineReportError, SyntaxError, json.JSONDecodeError, subprocess.CalledProcessError) as exc:
        print(f"Offline report rejected: {exc}", file=sys.stderr)
        return 1
    if windows:
        print(f"Complete {args.profile} offline report for {args.expected_sha}: "
              + json.dumps(counts, sort_keys=True))
        for nodeid, reason in sorted(WINDOWS_NOTEBOOK_REASONS.items()):
            if args.profile == "windows" or nodeid in WINDOWS_SMALL_NODES:
                print(f"Notebook exclusion: {nodeid} — {reason}")
    else:
        print("Complete ordinary offline report: " + json.dumps(counts, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
