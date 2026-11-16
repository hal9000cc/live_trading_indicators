"""Public validation boundary: malformed reports must raise the declared error.

Detailed record/audit mutations need the agreed complete nested v1 schema; they
must have a valid positive control, not an invalid baseline that rejects everything.
"""
import importlib

import pytest

# Literal small IDs deliberately independent of runner-generated collections.
PRODUCER_NODES = ['tests/testdata/example.py::test_producer[a::b]',
                  'tests/testdata/example.py::test_producer[c]']
RUNTIME_NODES = ['tests/source_contexts/current_cases.py::test_runtime_contract']
IDENTITY = {'nonce': 'independent-validator-unit-invocation', 'run_id': 'unit-v1'}


@pytest.fixture
def api():
    return importlib.import_module('tests.source_contexts.context')


@pytest.mark.parametrize('report', [None, [], '', 0, True, {},
    {'schemaVersion': 1, 'identity': IDENTITY},
    {'schemaVersion': 1, 'identity': IDENTITY, 'producer': {}, 'runtime': {},
     'summary': {'producer': 2, 'runtime': 1}},
    {'schemaVersion': 1, 'identity': IDENTITY, 'producer': {'exit_code': 0},
     'runtime': {'exit_code': 0}, 'summary': {'producer': 140, 'runtime': 1}},
], ids=['null', 'list', 'string', 'integer', 'boolean', 'empty',
        'identity-only', 'counters-without-records', 'exit-zero-is-not-completeness'])
def test_incomplete_or_malformed_report_is_never_a_valid_run(api, report):
    with pytest.raises(api.ContextError):
        api.validate_report(report, expected_producer_nodes=PRODUCER_NODES,
                            expected_runtime_nodes=RUNTIME_NODES, expected_identity=IDENTITY)


def test_context_error_is_the_documented_value_error(api):
    assert issubclass(api.ContextError, ValueError)
