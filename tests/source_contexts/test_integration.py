"""Complete runner invocations on a self-contained fixture repository.

The full historical replay in the real repository is a maintenance command; this
ordinary suite proves the same public runner/validator loop end to end on an
explicit-bytes fixture. Report mutations live in validator unit tests.
"""
from copy import deepcopy
import datetime as dt
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

from .fixture_repos import build_fixture_repo
from .test_report_validation import mutate_context

CONTRACT = 'b3f2a0b4ef75bb2c56f316e5ba2d29f4c0c17aecb6f5f2c8ba99ee3b99f2c4e8'
# Never a literal: a deterministic SHA-1 of fixed text that exists in no repository.
ABSENT_HISTORY_OBJECT = hashlib.sha1(b'live-trading-indicators absent-object probe').hexdigest()
RUNNER_CODE = ('context.py', 'run_contexts.py', 'producer_nodes.json', 'current_cases.py',
               'conftest.py', '__init__.py')
SOURCES = {'lti': 'src/live_trading_indicators/__init__.py',
           'config': 'src/live_trading_indicators/config.py',
           'prepare': 'tools/testdata/prepare.py'}
RUNTIME_NODES = ['tests/source_contexts/current_cases.py::test_runtime_package_marker',
                 'tests/source_contexts/current_cases.py::test_runtime_configuration_module',
                 'tests/source_contexts/current_cases.py::test_runtime_preparation_module']


def _fixture_git(root, *arguments):
    return subprocess.check_output(['git', '-C', str(root), *arguments], text=True).strip()


def _load_fixture_context(root, name):
    spec = importlib.util.spec_from_file_location(name, root / 'tests/source_contexts/context.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope='module')
def complete_invocations(tmp_path_factory):
    base = tmp_path_factory.mktemp('fixture-context-gate')
    root = (base / 'context-fixture').resolve()
    info = build_fixture_repo(root)
    for absent in (ABSENT_HISTORY_OBJECT, '0' * 40):
        probe = subprocess.run(['git', '-C', str(root), 'cat-file', '-t', absent],
                               capture_output=True)
        assert probe.returncode != 0, 'fixture unexpectedly carries this object'
    protected = subprocess.check_output(['git', '-C', str(Path(__file__).resolve().parents[2]),
                                         'status', '--porcelain=v1', '--',
                                         'src', 'tools/testdata', 'tests/testdata', 'tests/data', 'tests/conftest.py'])
    api = _load_fixture_context(root, 'fixture_context_gate_module')
    producer_nodes = json.loads((root / 'tests/source_contexts/producer_nodes.json').read_text())
    reports, identities, failures = [], [], []
    foreign = base / 'unaudited-import-root'
    (foreign / 'live_trading_indicators').mkdir(parents=True)
    (foreign / 'live_trading_indicators/__init__.py').write_text(
        "raise AssertionError('inherited foreign import path used')\n")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('PYTHONPATH', str(foreign))
        patch.setenv('PYTEST_ADDOPTS', '-k no_nodes_should_match')
        patch.setenv('PYTEST_PLUGINS', 'nonexistent_inherited_plugin')
        patch.setenv('PYTHONHOME', str(foreign))
        patch.setenv('PYTHONUSERBASE', str(foreign))
        patch.setenv('PYTHONSTARTUP', str(foreign / 'must-not-be-executed.py'))
        for reverse in (False, True):
            directory = base / ('reverse' if reverse else 'normal')
            started = dt.datetime.now(dt.timezone.utc)
            try:
                report = api.run_contexts(root, info['runtime'], report_dir=directory,
                                          reverse=reverse, pins=info['pins'])
            except api.ContextError as exc:
                # Attempt both actual orders, retaining a hard failure. Never turn a
                # missing report into a success or a skipped integration check.
                failures.append(f'reverse={reverse}: {exc}')
                continue
            identity = _expected_identity(root, directory, report, reverse, info, started,
                                          dt.datetime.now(dt.timezone.utc))
            assert api.validate_report(report, expected_producer_nodes=producer_nodes,
                                       expected_runtime_nodes=report['runtime']['collection'],
                                       expected_identity=identity) == {
                                           'producer': len(producer_nodes),
                                           'runtime': len(report['runtime']['collection'])}
            reports.append(report)
            identities.append(identity)
    assert subprocess.check_output(['git', '-C', str(Path(__file__).resolve().parents[2]),
                                    'status', '--porcelain=v1', '--',
                                    'src', 'tools/testdata', 'tests/testdata', 'tests/data',
                                    'tests/conftest.py']) == protected
    assert not failures, '\n'.join(failures)
    assert len(reports) == 2
    return root, info, reports, producer_nodes, identities


def _expected_identity(root, output, report, reverse, info, started, finished):
    """Bind real reports to persisted invocation and independent Git/payload inputs.

    Paths/nonce/times are invocation observations, not constants; source
    identities, module hashes and inventories are supplied independently.
    """
    directories = list(Path(output).glob('source-context-report-*'))
    assert len(directories) == 1, 'one fresh invocation directory is required'
    directory = directories[0]
    trusted = json.loads((directory / 'invocation.json').read_text())
    assert trusted['report_dir'] == str(directory)
    assert trusted['reverse'] is reverse
    assert trusted['executable'] == sys.executable and trusted['python_version'] == sys.version
    assert started <= dt.datetime.fromisoformat(trusted['started_at']) <= \
        dt.datetime.fromisoformat(trusted['finished_at']) <= finished
    assert trusted['contract_sha256'] == CONTRACT
    processing_tree = _fixture_git(root, 'rev-parse', info['pins']['processing'] + ':src')
    assert trusted['pins'] == dict(info['pins'], processing_src_tree=processing_tree)
    head = _fixture_git(root, 'rev-parse', 'HEAD')
    expected_code = {'tests/source_contexts/' + name: hashlib.sha256(
        (root / 'tests/source_contexts' / name).read_bytes()).hexdigest() for name in RUNNER_CODE}
    assert trusted['code'] == dict(head=head, files=expected_code)
    for relative in expected_code:
        assert (root / relative).read_bytes() == subprocess.check_output(
            ['git', '-C', str(root), 'show', head + ':' + relative])
    for label, source_head, relation in (('producer', info['pins']['producer'], 'pinned'),
                                         ('runtime', info['runtime'], 'foreign')):
        identity = trusted['contexts'][label]
        assert (identity['head'], identity['src_tree'], identity['relation']) == (
            source_head, _fixture_git(root, 'rev-parse', source_head + ':src'), relation)
        for phase in ('collection', 'execution'):
            spec = json.loads((directory / f'{label}-{phase}-spec.json').read_text())
            assert spec['root'] == identity['root']
            assert spec['run_id'] == trusted['run_id']
        for name, relative in SOURCES.items():
            raw = subprocess.check_output(['git', '-C', str(root), 'show', source_head + ':' + relative])
            assert identity['source_files'][name] == dict(path=str(Path(identity['root']) / relative),
                                                          sha256=hashlib.sha256(raw).hexdigest())
        if label == 'runtime':
            payload = {name: expected_code[name] for name in expected_code
                       if Path(name).name in ('current_cases.py', 'conftest.py', '__init__.py')}
        else:
            names = _fixture_git(root, 'ls-tree', '-r', '--name-only', source_head,
                                 '--', 'tests/testdata').splitlines()
            payload = {name: hashlib.sha256(subprocess.check_output(
                ['git', '-C', str(root), 'show', source_head + ':' + name])).hexdigest() for name in names}
        assert identity['payload'] == payload
    # Copy before mutations; passing report['identity'] itself would not test binding.
    assert report['identity'] == trusted
    return deepcopy(trusted)


def _assert_context(context, expected_head, expected_nodes, fixture_root):
    assert context['head'] == expected_head
    assert Path(context['root']).resolve() != fixture_root
    assert context['exit_code'] == 0
    collected, records = context['collection'], context['results']
    executed = [record['nodeid'] for record in records]
    assert len(collected) == len(set(collected)) == len(expected_nodes)
    assert set(collected) == set(expected_nodes)
    assert len(executed) == len(set(executed)) == len(expected_nodes)
    assert set(executed) == set(expected_nodes)
    assert all(record['outcome'] == 'passed' for record in records)
    assert context['source_files'], 'missing same-interpreter module audit'


def test_actual_complete_producer_and_foreign_runtime_in_both_orders(complete_invocations):
    root, info, reports, producer_nodes, _ = complete_invocations
    for report in reports:
        assert report['schemaVersion'] == 1
        _assert_context(report['producer'], info['pins']['producer'], producer_nodes, root)
        _assert_context(report['runtime'], info['runtime'], report['runtime']['collection'], root)
        assert report['summary'] == {'producer': 140, 'runtime': 3}
        assert report['producer']['root'] != report['runtime']['root']


def test_fresh_invocation_identity_and_checkouts_prevent_report_replay(complete_invocations):
    _, info, (normal, reverse), producer_nodes, identities = complete_invocations
    assert normal['identity'] != reverse['identity']
    assert normal['producer']['root'] != reverse['producer']['root']
    assert normal['runtime']['root'] != reverse['runtime']['root']
    api = importlib.import_module('tests.source_contexts.context')
    with pytest.raises(api.ContextError):
        api.validate_report(normal, expected_producer_nodes=producer_nodes,
                            expected_runtime_nodes=normal['runtime']['collection'],
                            expected_identity=identities[1])


def test_real_accepted_reports_reject_mutations_against_retained_caller_identity(complete_invocations):
    _, info, reports, hnodes, identities = complete_invocations
    api = importlib.import_module('tests.source_contexts.context')
    assert len(reports) == len(identities), 'each report must retain its own caller identity'
    for report, identity in zip(reports, identities):
        runtime_nodes = report['runtime']['collection']
        assert api.validate_report(report, expected_producer_nodes=hnodes,
                                   expected_runtime_nodes=runtime_nodes,
                                   expected_identity=identity) == {'producer': len(hnodes),
                                                                   'runtime': len(runtime_nodes)}
        for label in ('producer', 'runtime'):
            for mutation in ('missing-result', 'duplicate-result', 'renamed-result', 'xml-wrong-classname',
                             'raw-index', 'file-mode', 'cache-created', 'artifact-escape', 'xpass'):
                damaged = deepcopy(report)
                mutate_context(damaged[label], mutation)
                with pytest.raises(api.ContextError):
                    api.validate_report(damaged, expected_producer_nodes=hnodes,
                                        expected_runtime_nodes=runtime_nodes, expected_identity=identity)


def test_fixture_repository_carries_no_remotes_and_no_fetch_evidence(complete_invocations):
    root = complete_invocations[0]
    assert _fixture_git(root, 'remote', '-v') == ''
    assert not (root / '.git' / 'FETCH_HEAD').exists()
