"""Two complete real invocations only; report mutations live in validator unit tests."""
import importlib
from copy import deepcopy
import datetime as dt
import hashlib
import json
from pathlib import Path
import subprocess
import sys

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


def _expected_identity(parent_repo, output, report, reverse, started, finished):
    """Bind real reports to persisted invocation and independent Git/payload inputs.

    Paths/nonce/times are invocation observations, not constants; source identities,
    module hashes, H/R inventories and code hashes are supplied independently.
    Child spec files were written before pytest and retain the audited real roots.
    """
    directories = list(output.glob('source-context-report-*'))
    assert len(directories) == 1, 'one fresh invocation directory is required'
    directory = directories[0]
    trusted = json.loads((directory / 'invocation.json').read_text())
    assert trusted['report_dir'] == str(directory)
    assert trusted['reverse'] is reverse
    assert trusted['executable'] == sys.executable and trusted['python_version'] == sys.version
    assert started <= dt.datetime.fromisoformat(trusted['started_at']) <= dt.datetime.fromisoformat(trusted['finished_at']) <= finished
    assert trusted['contract_sha256'] == 'b3f2a0b4ef75bb2c56f316e5ba2d29f4c0c17aecb6f5f2c8ba99ee3b99f2c4e8'
    head = subprocess.check_output(['git', '-C', str(parent_repo), 'rev-parse', 'HEAD'], text=True).strip()
    files = ['context.py', 'run_contexts.py', 'producer_nodes.json', 'current_cases.py', 'conftest.py', '__init__.py']
    expected_code = {'tests/source_contexts/' + name: hashlib.sha256(
        (parent_repo / 'tests/source_contexts' / name).read_bytes()).hexdigest() for name in files}
    assert trusted['code'] == dict(head=head, files=expected_code)
    for relative in expected_code:
        assert (parent_repo / relative).read_bytes() == subprocess.check_output(
            ['git', '-C', str(parent_repo), 'show', head + ':' + relative])
    for label, source_head, tree, relation in (
            ('producer', PRODUCER, PROCESSING_TREE, 'pinned'), ('runtime', RUNTIME, RUNTIME_TREE, 'foreign')):
        identity = trusted['contexts'][label]
        assert (identity['head'], identity['src_tree'], identity['relation']) == (source_head, tree, relation)
        for phase in ('collection', 'execution'):
            spec = json.loads((directory / f'{label}-{phase}-spec.json').read_text())
            assert spec['root'] == identity['root']
            assert spec['run_id'] == trusted['run_id']
        for name, relative in dict(lti='src/live_trading_indicators/__init__.py',
                                   config='src/live_trading_indicators/config.py',
                                   prepare='tools/testdata/prepare.py').items():
            raw = subprocess.check_output(['git', '-C', str(parent_repo), 'show', source_head + ':' + relative])
            assert identity['source_files'][name] == dict(path=str(Path(identity['root']) / relative),
                                                        sha256=hashlib.sha256(raw).hexdigest())
        if label == 'runtime':
            payload = {name: expected_code[name] for name in expected_code
                       if Path(name).name in ('current_cases.py', 'conftest.py', '__init__.py')}
        else:
            names = subprocess.check_output(['git', '-C', str(parent_repo), 'ls-tree', '-r', '--name-only',
                                             PRODUCER, '--', 'tests/testdata'], text=True).splitlines()
            payload = {name: hashlib.sha256(subprocess.check_output(
                ['git', '-C', str(parent_repo), 'show', PRODUCER + ':' + name])).hexdigest() for name in names}
        assert identity['payload'] == payload
    # Copy before mutations; passing report['identity'] itself would not test binding.
    assert report['identity'] == trusted
    return deepcopy(trusted)


@pytest.fixture(scope='module')
def complete_invocations(parent_repo, tmp_path_factory):
    api = importlib.import_module('tests.source_contexts.context')
    output = tmp_path_factory.mktemp('real-task012-integration')
    producer_nodes = json.loads(Path(__file__).with_name('producer_nodes.json').read_text())
    protected = subprocess.check_output(['git', '-C', str(parent_repo), 'status', '--porcelain=v1', '--',
                                         'src', 'tools/testdata', 'tests/testdata', 'tests/data', 'tests/conftest.py'])
    reports = []
    identities = []
    failures = []
    foreign = output / 'unaudited-import-root'
    (foreign / 'live_trading_indicators').mkdir(parents=True)
    (foreign / 'live_trading_indicators/__init__.py').write_text(
        "raise AssertionError('inherited foreign import path used')\n")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('PYTHONPATH', str(foreign))
        patch.setenv('PYTEST_ADDOPTS', '-k task012_no_nodes_should_match')
        patch.setenv('PYTEST_PLUGINS', 'task012_nonexistent_inherited_plugin')
        patch.setenv('PYTHONHOME', str(foreign))
        patch.setenv('PYTHONUSERBASE', str(foreign))
        patch.setenv('PYTHONSTARTUP', str(foreign / 'must-not-be-executed.py'))
        for reverse in (False, True):
            directory = output / ('reverse' if reverse else 'normal')
            started = dt.datetime.now(dt.timezone.utc)
            try:
                report = api.run_contexts(parent_repo, RUNTIME, report_dir=directory, reverse=reverse)
            except api.ContextError as exc:
                # Attempt both actual orders, retaining hard failure. Never make a
                # missing report into a success or a skipped integration check.
                failures.append(f'reverse={reverse}: {exc}')
                continue
            identity = _expected_identity(parent_repo, directory, report, reverse, started, dt.datetime.now(dt.timezone.utc))
            assert api.validate_report(report, expected_producer_nodes=producer_nodes,
                                       expected_runtime_nodes=RUNTIME_NODES, expected_identity=identity) == {
                                           'producer': len(producer_nodes), 'runtime': len(RUNTIME_NODES)}
            reports.append(report)
            identities.append(identity)
    assert subprocess.check_output(['git', '-C', str(parent_repo), 'status', '--porcelain=v1', '--',
                                    'src', 'tools/testdata', 'tests/testdata', 'tests/data', 'tests/conftest.py']) == protected
    assert not failures, '\n'.join(failures)
    assert len(reports) == 2
    return reports, producer_nodes, identities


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
    reports, producer_nodes, _ = complete_invocations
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
                            expected_runtime_nodes=RUNTIME_NODES, expected_identity=complete_invocations[2][1])


def test_real_accepted_reports_reject_mutations_against_retained_caller_identity(complete_invocations):
    from .test_report_validation import mutate_context
    reports, hnodes, identities = complete_invocations
    api = importlib.import_module('tests.source_contexts.context')
    assert len(reports) == len(identities), 'each report must retain its own caller identity'
    for report, identity in zip(reports, identities):
        assert api.validate_report(report, expected_producer_nodes=hnodes, expected_runtime_nodes=RUNTIME_NODES,
                                   expected_identity=identity) == dict(producer=len(hnodes), runtime=len(RUNTIME_NODES))
        for label in ('producer', 'runtime'):
            for mutation in ('missing-result', 'duplicate-result', 'renamed-result', 'xml-wrong-classname',
                             'raw-index', 'file-mode', 'cache-created', 'artifact-escape', 'xpass'):
                damaged = deepcopy(report)
                mutate_context(damaged[label], mutation)
                with pytest.raises(api.ContextError):
                    api.validate_report(damaged, expected_producer_nodes=hnodes, expected_runtime_nodes=RUNTIME_NODES,
                                        expected_identity=identity)
