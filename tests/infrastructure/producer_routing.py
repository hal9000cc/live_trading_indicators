"""Frozen historical-corpus metadata plus the explicit maintainer replay entry.

This module registers no pytest hooks and is never imported by ordinary
collection, session configuration or the offline report checker. Default pytest
runs verify the current checkout only; executing the historical generator is a
separate maintenance command with explicitly declared inputs (see
docs/testing/source-contexts.md). Importing this module uses only the standard
library.
"""

import hashlib
import importlib
import json
from pathlib import Path
import re

BASELINE_SHA256 = "5ccf2027fac6fe00ec54617b076b97bf0fe25fd99e8db6ee5f8b06349a4ee036"
PRODUCER_NODES_FILE = "tests/source_contexts/producer_nodes.json"


class RoutingError(ValueError):
    """The retained inventory or an explicit replay request is invalid."""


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


def producer_nodes(root):
    """Read the retained 140-node inventory; metadata only, no Git object access."""
    raw = (Path(root) / PRODUCER_NODES_FILE).read_bytes()
    require(digest(raw) == BASELINE_SHA256, "producer baseline hash mismatch")
    nodes = load(Path(root) / PRODUCER_NODES_FILE)
    require(type(nodes) is list and len(nodes) == len(set(nodes)) == 140, "invalid producer inventory")
    require(all(type(node) is str and re.match(r"^tests/[^:]+\.py::.+", node) for node in nodes),
            "invalid producer node identity")
    return nodes


def replay(root, *, runtime_ref, report_dir=None, reverse=False, pins=None):
    """Run the historical/current source-context gate for one explicit caller request.

    ``runtime_ref`` must be ``HEAD`` or a full local commit SHA; objects are never
    fetched. ``pins`` may explicitly declare replacement historical commits.
    Results are returned as the runner report; they are never projected onto
    ordinary root test identities.
    """
    require(type(runtime_ref) is str and (runtime_ref == "HEAD" or re.fullmatch("[0-9a-f]{40}", runtime_ref)),
            "runtime-ref must be a full existing local SHA or HEAD; no fetch")
    api = importlib.import_module("tests.source_contexts.context")
    return api.run_contexts(Path(root), runtime_ref, report_dir=report_dir, reverse=reverse, pins=pins)
