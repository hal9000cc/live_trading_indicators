"""Validate a candidate's pytest JUnit report without network or Git access.

``validate_report(xml, expected_commit)`` is the pure, in-memory API. It returns
passed testcase counts keyed by REQUIRED_SOURCES, or raises NetworkReportError.
Importing this module performs no report, filesystem, network, or Git operations.

The supported report has a testsuite or testsuites root. Every testcase must
identify tests/network through a classname starting with ``tests.network.`` or
a repository-relative file under ``tests/network/``. If both are present, both
must identify that directory. Test names never determine source coverage.
Each testcase needs exactly one direct properties block containing unique,
nonempty properties, including ``lti_commit`` and ``lti_source`` as value
attributes. Suite properties may describe the environment but cannot supply
these two fields. SHA values are full 40- or 64-digit hex strings (case
insensitive); source IDs are exact. A JUnit pass has no skipped/failure/error
element; explicit status/result attributes, if used, must also indicate a pass.
Summary counters are ignored in favor of the actual testcase elements.
"""

import argparse
from pathlib import Path
import re
import sys
from typing import Dict, Optional, Sequence, Union
import xml.etree.ElementTree as ET


REQUIRED_SOURCES = (
    "binance_spot",
    "binance_usdm",
    "binance_coinm",
    "ccxt_binance",
    "ccxt_binanceusdm",
    "ccxt_binancecoinm",
    "ccxt_bybit",
    "ccxt_bitget",
)

_COMMIT_PATTERN = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")
_CASE_METADATA = frozenset({"lti_commit", "lti_source"})
_UNSUCCESSFUL = frozenset({"skipped", "failure", "error"})


class NetworkReportError(ValueError):
    """The report cannot establish successful coverage of the candidate."""


class _ReportTreeBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise NetworkReportError("DOCTYPE declarations are not supported in network reports")


def _commit(value: str, context: str) -> str:
    if not isinstance(value, str) or _COMMIT_PATTERN.fullmatch(value) is None:
        raise NetworkReportError(f"{context}: expected a full 40- or 64-digit hexadecimal SHA")
    return value.lower()


def _text_only(element: ET.Element, context: str) -> None:
    if len(element):
        raise NetworkReportError(f"{context}: unexpected nested XML in {element.tag}")


def _properties(element: ET.Element, context: str) -> Dict[str, str]:
    blocks = element.findall("properties")
    if len(blocks) > 1:
        raise NetworkReportError(f"{context}: duplicate properties blocks")

    values = {}
    for block in blocks:
        if block.text and block.text.strip():
            raise NetworkReportError(f"{context}: unexpected text in properties")
        for prop in block:
            if prop.tag != "property":
                raise NetworkReportError(f"{context}: unexpected element {prop.tag!r} in properties")
            _text_only(prop, context)
            name = prop.get("name")
            value = prop.get("value")
            if not name or not name.strip() or value is None or not value.strip():
                raise NetworkReportError(f"{context}: property name and value must be nonempty attributes")
            if prop.text and prop.text.strip():
                raise NetworkReportError(f"{context}: property {name!r} must use only a value attribute")
            if name in values:
                raise NetworkReportError(f"{context}: duplicate property {name!r}")
            values[name] = value

    return values


def _network_case(element: ET.Element, context: str) -> None:
    classname = element.get("classname")
    filename = element.get("file")
    if classname is None and filename is None:
        raise NetworkReportError(f"{context}: missing tests/network provenance (classname or file)")

    if classname is not None:
        parts = classname.split(".")
        if len(parts) < 3 or parts[:2] != ["tests", "network"] or not all(parts):
            raise NetworkReportError(f"{context}: classname {classname!r} is outside tests/network")

    if filename is not None:
        parts = filename.split("/")
        if len(parts) < 3 or parts[:2] != ["tests", "network"] or any(p in {"", ".", ".."} for p in parts):
            raise NetworkReportError(f"{context}: file {filename!r} is outside tests/network")
        if "\\" in filename:
            raise NetworkReportError(f"{context}: file must use repository-relative forward slashes")


def _testcase(element: ET.Element, expected_commit: str, counts: Dict[str, int]) -> None:
    name = element.get("name")
    context = f"testcase {name!r}"
    if not name or not name.strip():
        raise NetworkReportError("testcase: missing nonempty name")
    _network_case(element, context)

    for attribute, allowed in (("status", {"run", "passed"}), ("result", {"passed"})):
        value = element.get(attribute)
        if value is not None and value not in allowed:
            raise NetworkReportError(f"{context}: unsuccessful {attribute}={value!r}")

    for child in element:
        if child.tag in _UNSUCCESSFUL:
            reason = child.get("message") or child.text or "no reason supplied"
            raise NetworkReportError(f"{context}: {child.tag}: {reason.strip()}")
        if child.tag in {"system-out", "system-err"}:
            _text_only(child, context)
        elif child.tag != "properties":
            raise NetworkReportError(f"{context}: unsupported testcase element {child.tag!r}")

    properties = _properties(element, context)
    missing = _CASE_METADATA.difference(properties)
    if missing:
        raise NetworkReportError(f"{context}: missing per-testcase metadata: {', '.join(sorted(missing))}")

    commit = _commit(properties["lti_commit"], f"{context} lti_commit")
    if commit != expected_commit:
        raise NetworkReportError(
            f"{context}: lti_commit {commit} does not match expected commit {expected_commit}"
        )

    source = properties["lti_source"]
    if source not in counts:
        raise NetworkReportError(f"{context}: unknown lti_source {source!r}")
    counts[source] += 1


def _suite(element: ET.Element, expected_commit: str, counts: Dict[str, int]) -> int:
    context = f"{element.tag} {element.get('name', '')!r}"
    metadata = _properties(element, context)
    misplaced = _CASE_METADATA.intersection(metadata)
    if misplaced:
        raise NetworkReportError(f"{context}: {', '.join(sorted(misplaced))} must be per-testcase properties")

    total = 0
    for child in element:
        if child.tag == "testcase" and element.tag == "testsuite":
            _testcase(child, expected_commit, counts)
            total += 1
        elif child.tag == "testsuite":
            total += _suite(child, expected_commit, counts)
        elif child.tag in {"system-out", "system-err"}:
            _text_only(child, context)
        elif child.tag != "properties":
            raise NetworkReportError(f"{context}: unsupported suite element {child.tag!r}")

    if total == 0:
        raise NetworkReportError(f"{context}: zero testcases; no successful network results")
    return total


def validate_report(xml: Union[str, bytes], expected_commit: str) -> Dict[str, int]:
    """Validate XML in memory; return per-source pass counts or raise NetworkReportError.

    No report counters, global metadata, testcase names, filesystem state, or
    repository state are used to infer successful source coverage.
    """
    expected_commit = _commit(expected_commit, "expected_commit")
    if not isinstance(xml, (str, bytes)):
        raise TypeError("xml must be str or bytes")

    try:
        root = ET.fromstring(xml, parser=ET.XMLParser(target=_ReportTreeBuilder()))
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise NetworkReportError(f"invalid JUnit XML: {exc}") from exc

    if root.tag not in {"testsuite", "testsuites"}:
        raise NetworkReportError(f"expected testsuite or testsuites root, got {root.tag!r}")

    counts = dict.fromkeys(REQUIRED_SOURCES, 0)
    _suite(root, expected_commit, counts)
    missing = [source for source, count in counts.items() if count == 0]
    if missing:
        raise NetworkReportError(f"missing successful network sources: {', '.join(missing)}")
    return counts


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI: 0 for complete coverage, 1 for invalid/unreadable reports, 2 for usage errors."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("report", type=Path, metavar="REPORT", help="pytest tests/network JUnit XML")
    parser.add_argument("--expected-commit", required=True, metavar="FULL_SHA", help="full candidate Git SHA")
    args = parser.parse_args(argv)

    try:
        expected_commit = _commit(args.expected_commit, "--expected-commit")
    except NetworkReportError as exc:
        parser.error(str(exc))

    try:
        counts = validate_report(args.report.read_bytes(), expected_commit)
    except (OSError, NetworkReportError) as exc:
        print(f"network report rejected: {exc}", file=sys.stderr)
        return 1

    print(f"network report passed: {sum(counts.values())} testcases, {len(counts)} sources, commit {expected_commit}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
