"""Two complete real invocations only; report mutations live in validator unit tests."""
import importlib
import json
from pathlib import Path
import subprocess

import pytest

PRODUCER = '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'
RUNTIME = '2caa056e8ef3f6f29504c6ee40a6bd66f18d908e'
PROCESSING_TREE = '91fabe65a103072ed2f26bf4b2e312a3a4c92ba2'
RUNTIME_TREE = '21ffd5fc7091755dac0f085a784edff2ad787d0b'
RUNTIME_NODES = [
    'tests/source_contexts/current_cases.py::test_actual_runtime_modules_and_source_bytes',
    'tests/source_contexts/current_cases.py::test_assert_source_actual_relation',
    'tests/source_contexts/current_cases.py::test_isolated_lti_rejects_foreign_before_cache',
    'tests/source_contexts/current_cases.py::test_fetch_inputs_rejects_foreign_before_output_cache_http',
    'tests/source_contexts/current_cases.py::test_distinct_pinned_checkout_rejects_foreign_loaded_module',
    'tests/source_contexts/current_cases.py::test_runtime_configuration_is_external',
    'tests/source_contexts/current_cases.py::test_actual_runtime_corpus_remains_readable[legacy]',
    'tests/source_contexts/current_cases.py::test_actual_runtime_corpus_remains_readable[current-processing]',
]


@pytest.fixture(scope='module')
def complete_invocations(parent_repo, tmp_path_factory):
    api = importlib.import_module('tests.source_contexts.context')
    output = tmp_path_factory.mktemp('real-task012-integration')
    producer_nodes = json.loads(Path(__file__).with_name('producer_nodes.json').read_text())
    protected = subprocess.check_output(['git', '-C', str(parent_repo), 'status', '--porcelain=v1', '--',
                                         'src', 'tools/testdata', 'tests/testdata', 'tests/data', 'tests/conftest.py'])
    reports = []
    foreign = output / 'unaudited-import-root'
    (foreign / 'live_trading_indicators').mkdir(parents=True)
    (foreign / 'live_trading_indicators/__init__.py').write_text(
        "raise AssertionError('inherited foreign import path used')\n")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('PYTHONPATH', str(foreign))
        patch.setenv('PYTEST_ADDOPTS', '-k task012_no_nodes_should_match')
        patch.setenv('PYTEST_PLUGINS', 'task012_nonexistent_inherited_plugin')
        for reverse in (False, True):
            report = api.run_contexts(parent_repo, RUNTIME, report_dir=output / ('reverse' if reverse else 'normal'), reverse=reverse)
            assert api.validate_report(report, expected_producer_nodes=producer_nodes,
                                       expected_runtime_nodes=RUNTIME_NODES, expected_identity=report['identity']) == {'producer': 140, 'runtime': 8}
            reports.append(report)
    assert subprocess.check_output(['git', '-C', str(parent_repo), 'status', '--porcelain=v1', '--',
                                    'src', 'tools/testdata', 'tests/testdata', 'tests/data', 'tests/conftest.py']) == protected
    return reports, producer_nodes


def _assert_context(context, expected_head, expected_tree, expected_nodes, parent_repo):
    assert context['head'] == expected_head
    assert context['src_tree'] == expected_tree
    assert Path(context['root']).resolve() != parent_repo
    assert context['exit_code'] == 0
    collected = context['collection']
    records = context['results']
    executed = [r['nodeid'] for r in records]
    assert len(collected) == len(set(collected)) == len(expected_nodes)
    assert set(collected) == set(expected_nodes)
    assert len(executed) == len(set(executed)) == len(expected_nodes)
    assert set(executed) == set(expected_nodes)
    assert all(record['outcome'] == 'passed' for record in records)
    assert context['source_files'], 'missing same-interpreter module audit'


def test_actual_complete_producer_and_foreign_runtime_in_both_orders(complete_invocations, parent_repo):
    reports, producer_nodes = complete_invocations
    for report in reports:
        assert report['schemaVersion'] == 1
        _assert_context(report['producer'], PRODUCER, PROCESSING_TREE, producer_nodes, parent_repo)
        _assert_context(report['runtime'], RUNTIME, RUNTIME_TREE, RUNTIME_NODES, parent_repo)
        assert report['summary']['producer'] == 140
        assert report['summary']['runtime'] == 8
        assert report['producer']['root'] != report['runtime']['root']


def test_fresh_invocation_identity_and_checkouts_prevent_report_replay(complete_invocations):
    normal, reverse = complete_invocations[0]
    assert normal['identity'] != reverse['identity']
    assert normal['producer']['root'] != reverse['producer']['root']
    assert normal['runtime']['root'] != reverse['runtime']['root']
    api = importlib.import_module('tests.source_contexts.context')
    with pytest.raises(api.ContextError):
        api.validate_report(normal, expected_producer_nodes=complete_invocations[1],
                            expected_runtime_nodes=RUNTIME_NODES, expected_identity=reverse['identity'])
