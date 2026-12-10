"""The retained 140-node inventory is metadata, read without any Git object.

The baseline freezes which scenarios the historical generator produced; it is
an input declaration for the maintenance gate, not a claim about the current
tree and not a PASS oracle for ordinary runs.
"""
import hashlib
import json
from pathlib import Path

import pytest

BASELINE_SHA256 = '5ccf2027fac6fe00ec54617b076b97bf0fe25fd99e8db6ee5f8b06349a4ee036'
PRODUCER_NODES = Path(__file__).with_name('producer_nodes.json')
BASELINE_COUNTS = {
    'tests/testdata/test_acquisition.py': 11, 'tests/testdata/test_import.py': 28,
    'tests/testdata/test_inventory.py': 7, 'tests/testdata/test_offline.py': 4,
    'tests/testdata/test_processing.py': 32, 'tests/testdata/test_schema.py': 58,
}


@pytest.fixture
def routing(parent_repo):
    import importlib
    return importlib.import_module('infrastructure.producer_routing')


def test_baseline_is_the_exact_frozen_inventory_metadata():
    raw = PRODUCER_NODES.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == BASELINE_SHA256
    nodes = json.loads(raw)
    assert type(nodes) is list and len(nodes) == len(set(nodes)) == 140
    assert all(isinstance(node, str) and node.startswith('tests/testdata/test_')
               and '.py::test_' in node for node in nodes)
    counts = {}
    for node in nodes:
        counts[node.split('::', 1)[0]] = counts.get(node.split('::', 1)[0], 0) + 1
    assert counts == BASELINE_COUNTS


def test_producer_nodes_reads_metadata_without_git_objects(routing, tmp_path):
    # Only the JSON file is required; a repository directory with nothing else
    # proves the ordinary read path performs no Git object access.
    staging = tmp_path / 'metadata-only'
    (staging / 'tests/source_contexts').mkdir(parents=True)
    (staging / 'tests/source_contexts/producer_nodes.json').write_bytes(PRODUCER_NODES.read_bytes())
    assert routing.producer_nodes(staging) == json.loads(PRODUCER_NODES.read_bytes())
    assert routing.BASELINE_SHA256 == BASELINE_SHA256


def test_tampered_baseline_bytes_are_refused(routing, tmp_path):
    staging = tmp_path / 'hash'
    (staging / 'tests/source_contexts').mkdir(parents=True)
    (staging / 'tests/source_contexts/producer_nodes.json').write_bytes(
        PRODUCER_NODES.read_bytes().replace(b'test_', b'tast_', 1))
    with pytest.raises(routing.RoutingError, match='baseline hash mismatch'):
        routing.producer_nodes(staging)


def test_invalid_inventory_shape_is_refused_even_under_a_consistent_hash(routing, tmp_path, monkeypatch):
    nodes = json.loads(PRODUCER_NODES.read_bytes())
    for name, damaged in (('duplicate', nodes + [nodes[0]]), ('short', nodes[:139]),
                          ('not-list', {'nodes': nodes})):
        staging = tmp_path / name
        (staging / 'tests/source_contexts').mkdir(parents=True)
        raw = (json.dumps(damaged, indent=2) + '\n').encode()
        (staging / 'tests/source_contexts/producer_nodes.json').write_bytes(raw)
        monkeypatch.setattr(routing, 'BASELINE_SHA256', hashlib.sha256(raw).hexdigest())
        with pytest.raises(routing.RoutingError):
            routing.producer_nodes(staging)


def test_explicit_replay_rejects_unqualified_refs_without_git(routing, parent_repo):
    for bad_ref in ('HEAD~1', 'develop', 'main', '0' * 39, 'f' * 41, '', None, 435):
        with pytest.raises(routing.RoutingError):
            routing.replay(parent_repo, runtime_ref=bad_ref)
