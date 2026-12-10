"""Independent report contract tests, not a producer/product calculation oracle.

The positive document is authored from the approved interfaces with synthetic
commits, literal inventories, timestamps and index descriptors; no runner or
validator helper constructs expected values. It is synthetic, so real execution
controls remain in test_integration.py; these tests prove the validation
boundary only, without requiring any Git object.
"""
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pytest

PRODUCER = '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'
RUNTIME = 'cc7ba6576e772f9878acb3162a414733d5a6ed88'
PROCESSING = '87560a164a3e1e9fbd1afdab4728e000cab70878'
LEGACY = '8b0287ec427898abead5a15e6c5042e019ab3b75'
PROCESSING_TREE = '91fabe65a103072ed2f26bf4b2e312a3a4c92ba2'
RUNTIME_TREE = '21ffd5fc7091755dac0f085a784edff2ad787d0b'
ABSENT = '0' * 40  # the only forgery value for 40-hex identity fields
CONTRACT = 'b3f2a0b4ef75bb2c56f316e5ba2d29f4c0c17aecb6f5f2c8ba99ee3b99f2c4e8'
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
GUARDS = dict(network=True, user_cache=True, sleep=True, dotnet=True,
              bytecode=True, plugin_autoload_disabled=True, home_unchanged=True)
SOURCES = dict(lti='src/live_trading_indicators/__init__.py',
               config='src/live_trading_indicators/config.py', prepare='tools/testdata/prepare.py')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def artifact(directory, name, text):
    return dict(path=str(directory / name), content=text, sha256=digest(text.encode()))


def junit(nodes):
    # Pytest JUnit convention, independently assembled from expected file IDs.
    suite = ET.Element('testsuite', name='independent-control', tests=str(len(nodes)),
                       failures='0', errors='0', skipped='0')
    for node in nodes:
        filename, address = node.split('::', 1)
        ET.SubElement(suite, 'testcase', classname=filename.removesuffix('.py').replace('/', '.'),
                      name=address, file=filename, time='0.001')
    return ET.tostring(suite, encoding='unicode')


@pytest.fixture
def api():
    return importlib.import_module('tests.source_contexts.context')


def hnodes():
    return ['tests/testdata/test_synthetic_%02d.py::test_case_%03d' % (index // 7, index % 7)
            for index in range(140)]


@pytest.fixture
def valid_document(tmp_path):
    """Separate caller expectations before creating a report from the same inputs."""
    h_inventory = hnodes()
    assert len(h_inventory) == len(set(h_inventory)) == 140
    rnodes = list(RUNTIME_NODES)
    directory = tmp_path / 'independent-report'
    code_raw = {f'tests/source_contexts/{name}': ('independent code bytes: ' + name).encode()
                for name in ('context.py', 'run_contexts.py', 'producer_nodes.json', 'current_cases.py',
                             'conftest.py')}
    code_raw['tests/source_contexts/__init__.py'] = b''
    identity = dict(run_id='38be591967554a15adc5fc291775fc17',
                    started_at='2026-11-16T10:00:00+00:00', finished_at='2026-11-16T10:00:20+00:00',
                    report_dir=str(directory), reverse=False, executable=sys.executable,
                    python_version=sys.version, contract_sha256=CONTRACT,
                    pins=dict(producer=PRODUCER, processing=PROCESSING, legacy=LEGACY,
                              processing_src_tree=PROCESSING_TREE),
                    code=dict(head=RUNTIME, files={name: digest(raw) for name, raw in code_raw.items()}),
                    contexts={})
    contexts = {}
    for label, head, tree, nodes, relation in (
            ('producer', PRODUCER, PROCESSING_TREE, h_inventory, 'pinned'),
            ('runtime', RUNTIME, RUNTIME_TREE, rnodes, 'foreign')):
        root = tmp_path / ('independent-' + label)
        raw_files = {relative: (label + ': source bytes: ' + relative).encode() for relative in SOURCES.values()}
        raw_files.update({name: ('accepted bootstrap: ' + name).encode() for name in
                          ('tests/conftest.py', 'tests/support/network.py', 'tests/support/environment.py')})
        payload = ({name: raw for name, raw in code_raw.items() if Path(name).name in
                    ('current_cases.py', 'conftest.py', '__init__.py')} if label == 'runtime' else
                   {name: ('historical test payload: ' + name).encode() for name in dict.fromkeys(
                       node.split('::', 1)[0] for node in h_inventory)})
        raw_files.update(payload)
        files = {name: dict(sha256=digest(raw), mode=0o644, size=len(raw), mtime_ns=123456789, kind='file')
                 for name, raw in raw_files.items()}
        index_entries = ''.join('H 100644 ' + hashlib.sha1(raw).hexdigest() + ' 0\t' + name + '\n'
                                for name, raw in sorted(raw_files.items()))
        inventory = dict(head=head, src_tree=tree, index_sha256=digest(index_entries.encode()),
                         index_entries=index_entries, files=files)
        source_files = {name: dict(path=str(root / relative), sha256=digest(raw_files[relative]))
                        for name, relative in SOURCES.items()}
        trusted = dict(head=head, src_tree=tree, root=str(root), source_files=source_files,
                       payload={name: digest(raw) for name, raw in payload.items()},
                       relation=relation, inventory_sha256=digest(canonical(inventory)))
        identity['contexts'][label] = deepcopy(trusted)
        ctx = {key: deepcopy(value) for key, value in trusted.items() if key != 'inventory_sha256'}
        ctx.update(collection=list(nodes), results=[dict(nodeid=node, outcome='passed') for node in nodes],
                   exit_code=0, before=deepcopy(inventory), after=deepcopy(inventory), audit={}, artifacts={},
                   commands=[[sys.executable, '-I', '-B', str(tmp_path / 'context.py'), '--child', phase]
                             for phase in ('collection', 'execution')])
        for phase in ('collection', 'execution'):
            audit = dict(run_id=identity['run_id'], phase=phase, root=str(root), head=head, src_tree=tree,
                         source_files=deepcopy(source_files), source_before=deepcopy(source_files),
                         pytest_source_files=deepcopy(source_files), pytest_import_attempts=list(SOURCES),
                         audit_imports=[],
                         code_sha256=identity['code']['files']['tests/source_contexts/context.py'], exit_code=0,
                         python_version=sys.version, pythonpath=[str(directory / 'bootstrap'), str(root),
                                                                 str(root / 'src'), str(root / 'tests')],
                         guard=deepcopy(GUARDS), root_conftest=dict(path=str(root / 'tests/conftest.py'),
                                                                    sha256=files['tests/conftest.py']['sha256'],
                                                                    network_module=str(
                                                                        root / 'tests/support/network.py'),
                                                                    environment_module=str(
                                                                        root / 'tests/support/environment.py')))
            if label == 'runtime' and phase == 'collection':
                audit['pytest_source_files']['prepare'] = None
                audit['pytest_import_attempts'] = ['lti', 'config']
                audit['audit_imports'] = ['prepare']
            ctx['audit'][phase] = audit
            ctx['artifacts'][phase + '_audit'] = artifact(directory, label + '-' + phase + '.json', json.dumps(audit))
        ctx['artifacts'].update(
            collection_log=artifact(directory, label + '-collect.log',
                                    '\n'.join(nodes) + f'\n\n{len(nodes)} tests collected\n'),
            execution_log=artifact(directory, label + '-execute.log', f'{len(nodes)} passed in 1.00s\n'),
            xml=artifact(directory, label + '.xml', junit(nodes)))
        contexts[label] = ctx
    # Retain a caller-owned copy; never derive expected_identity from a mutated report.
    expected = deepcopy(identity)
    report = dict(schemaVersion=1, identity=deepcopy(identity), **contexts,
                  summary=dict(producer=len(h_inventory), runtime=len(rnodes)))
    return report, expected, h_inventory, rnodes


def validate(api, report, expected, h, rnodes):
    return api.validate_report(report, expected_producer_nodes=h,
                               expected_runtime_nodes=rnodes, expected_identity=expected)


def test_complete_independently_authored_report_is_accepted(api, valid_document):
    report, identity, h, rnodes = valid_document
    assert validate(api, report, identity, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    assert len(h) == 140 and len(rnodes) == 8


def replace_content(entry, content):
    entry.update(content=content, sha256=digest(content.encode()))


def bind_audit(ctx, phase):
    # Rehash altered embedded audit so hash failure cannot hide audit semantics.
    replace_content(ctx['artifacts'][phase + '_audit'], json.dumps(ctx['audit'][phase]))


CONTEXT_MUTATIONS = [
    'missing-collection-node', 'duplicate-collection-node', 'extra-collection-node', 'renamed-collection-node',
    'missing-result', 'duplicate-result', 'extra-result', 'renamed-result', 'collection-vs-results',
    'failed', 'error', 'skipped', 'xfail', 'xpass', 'nonzero', 'boolean-exit',
    'collection-log-mismatch', 'execution-deselected', 'collection-deselected',
    'execution-skipped', 'execution-xfailed', 'execution-xpassed', 'missing-xml', 'bad-xml',
    'xml-wrong-classname', 'xml-wrong-file', 'xml-wrong-name', 'xml-counter-lie',
    'xml-duplicate', 'xml-missing-node', 'xml-extra-node', 'xml-failure', 'xml-error', 'xml-skipped',
    'forged-head', 'forged-src', 'forged-root', 'forged-payload', 'forged-module-file', 'forged-module-hash',
    'raw-bytes', 'raw-index', 'index-entries', 'file-mode', 'before-after', 'cache-created',
    'artifact-hash', 'artifact-escape', 'artifact-parent-traversal', 'artifact-reuse',
]
AUDIT_MUTATIONS = [
    'absent', 'nonce', 'head', 'src', 'root', 'actual-file', 'actual-hash', 'source-before',
    'driver-hash', 'exit', 'python-version', 'inherited-root', 'missing-conftest',
    'wrong-conftest', 'foreign-network', 'foreign-environment', 'unbound-audit',
    'missing-pytest-state', 'missing-pytest-lti', 'missing-pytest-config', 'foreign-pytest-file',
    'foreign-pytest-hash', 'missing-audit-imports', 'hidden-audit-import', 'missing-attempts',
    'unknown-attempt', 'bad-attempt-shape',
] + ['guard-' + name for name in GUARDS]


def mutate_context(ctx, mutation):
    if mutation.endswith('-collection-node'):
        nodes = ctx['collection']
        action = mutation.removesuffix('-collection-node')
        if action == 'missing':
            nodes.pop()
        elif action == 'duplicate':
            nodes.append(nodes[0])
        elif action == 'extra':
            nodes.append('tests/source_contexts/extra.py::test_unexpected')
        else:
            nodes[0] += '_renamed'
    elif mutation in ('missing-result', 'duplicate-result', 'extra-result', 'renamed-result'):
        records = ctx['results']
        if mutation == 'missing-result':
            records.pop()
        elif mutation == 'duplicate-result':
            records.append(deepcopy(records[0]))
        elif mutation == 'extra-result':
            records.append(dict(nodeid='tests/source_contexts/extra.py::test_extra', outcome='passed'))
        else:
            records[0]['nodeid'] += '_renamed'
    elif mutation == 'collection-vs-results':
        ctx['collection'][0] += '_only_collected'
    elif mutation in ('failed', 'error', 'skipped', 'xfail', 'xpass'):
        ctx['results'][0]['outcome'] = mutation
    elif mutation in ('nonzero', 'boolean-exit'):
        ctx['exit_code'] = 1 if mutation == 'nonzero' else False
    elif mutation == 'collection-log-mismatch':
        replace_content(ctx['artifacts']['collection_log'], '\n'.join(ctx['collection'][1:]))
    elif mutation.startswith(('execution-', 'collection-')):
        phase, status = mutation.split('-', 1)
        entry = ctx['artifacts'][phase + '_log']
        replace_content(entry, entry['content'] + '1 ' + status + '\n')
    elif mutation == 'missing-xml':
        del ctx['artifacts']['xml']
    elif mutation == 'bad-xml':
        replace_content(ctx['artifacts']['xml'], '<broken')
    elif mutation.startswith('xml-'):
        entry = ctx['artifacts']['xml']
        root = ET.fromstring(entry['content'])
        suite = root if root.tag == 'testsuite' else root.find('testsuite')
        assert suite is not None
        case = suite.find('testcase')
        if mutation == 'xml-wrong-classname':
            case.set('classname', 'foreign.source.module')
        elif mutation == 'xml-wrong-file':
            case.set('file', 'foreign/source.py')
        elif mutation == 'xml-wrong-name':
            case.set('name', 'test_forged')
        elif mutation == 'xml-counter-lie':
            suite.set('tests', str(len(ctx['collection']) + 1))
        elif mutation == 'xml-duplicate':
            suite.append(deepcopy(case))
            suite.set('tests', str(len(suite)))
        elif mutation == 'xml-missing-node':
            suite.remove(case)
            suite.set('tests', str(len(suite)))
        elif mutation == 'xml-extra-node':
            ET.SubElement(suite, 'testcase', classname='tests.foreign', name='test_extra')
            suite.set('tests', str(len(suite)))
        else:
            status = mutation.removeprefix('xml-')
            ET.SubElement(case, status)
            suite.set(dict(failure='failures', error='errors', skipped='skipped')[status], '1')
        replace_content(entry, ET.tostring(root, encoding='unicode'))
    elif mutation.startswith('forged-'):
        field = mutation.removeprefix('forged-')
        if field == 'head':
            ctx['head'] = ABSENT
        elif field == 'src':
            ctx['src_tree'] = ABSENT
        elif field == 'root':
            ctx['root'] += '-foreign'
        elif field == 'payload':
            ctx['payload'][next(iter(ctx['payload']))] = 'ad' * 32
        elif field == 'module-file':
            ctx['source_files']['prepare']['path'] += '-foreign'
        else:
            ctx['source_files']['lti']['sha256'] = 'ae' * 32
    elif mutation in ('raw-bytes', 'raw-index', 'index-entries', 'file-mode', 'before-after', 'cache-created'):
        inv = ctx['after']
        if mutation == 'raw-index':
            inv['index_sha256'] = 'af' * 32
        elif mutation == 'index-entries':
            inv['index_entries'] += 'H forged entry\n'
        elif mutation == 'cache-created':
            inv['files']['.cache/forbidden'] = dict(sha256=digest(b'cache'), mode=0o644, size=5, mtime_ns=1,
                                                    kind='file')
        elif mutation == 'file-mode':
            inv['files'][SOURCES['lti']]['mode'] = 0o755
        elif mutation == 'before-after':
            inv['files'][SOURCES['lti']]['mtime_ns'] += 1
        else:
            inv['files'][SOURCES['lti']]['sha256'] = 'ba' * 32
        # Some attacks forge BOTH snapshots, trying to hide change equality.
        if mutation != 'before-after':
            ctx['before'] = deepcopy(inv)
    elif mutation == 'artifact-hash':
        ctx['artifacts']['xml']['sha256'] = 'bb' * 32
    elif mutation == 'artifact-escape':
        ctx['artifacts']['xml']['path'] = '/foreign/report.xml'
    elif mutation == 'artifact-parent-traversal':
        entry = ctx['artifacts']['xml']
        entry['path'] = str(Path(entry['path']).parent / '..' / 'report.xml')
    elif mutation == 'artifact-reuse':
        ctx['artifacts']['xml']['path'] = ctx['artifacts']['execution_log']['path']
    else:
        raise AssertionError('unknown mutation: ' + mutation)


def mutate_audit(ctx, phase, mutation):
    audit = ctx['audit'][phase]
    if mutation == 'absent':
        del ctx['audit'][phase]
        return
    if mutation == 'nonce':
        audit['run_id'] = 'de' * 16
    elif mutation == 'head':
        audit['head'] = ABSENT
    elif mutation == 'src':
        audit['src_tree'] = ABSENT
    elif mutation == 'root':
        audit['root'] += '-foreign'
    elif mutation == 'actual-file':
        audit['source_files']['lti']['path'] += '-foreign'
    elif mutation == 'actual-hash':
        audit['source_files']['config']['sha256'] = 'bc' * 32
    elif mutation == 'source-before':
        audit['source_before']['lti']['sha256'] = 'bd' * 32
    elif mutation == 'driver-hash':
        audit['code_sha256'] = 'be' * 32
    elif mutation == 'exit':
        audit['exit_code'] = 2
    elif mutation == 'python-version':
        audit['python_version'] = 'foreign interpreter'
    elif mutation == 'inherited-root':
        audit['pythonpath'].insert(0, '/inherited/import/injection')
    elif mutation == 'missing-conftest':
        del audit['root_conftest']
    elif mutation == 'wrong-conftest':
        audit['root_conftest']['sha256'] = 'bf' * 32
    elif mutation == 'foreign-network':
        audit['root_conftest']['network_module'] = '/foreign/network.py'
    elif mutation == 'foreign-environment':
        audit['root_conftest']['environment_module'] = '/foreign/environment.py'
    elif mutation == 'missing-pytest-state':
        del audit['pytest_source_files']
    elif mutation == 'missing-pytest-lti':
        audit['pytest_source_files']['lti'] = None
    elif mutation == 'missing-pytest-config':
        audit['pytest_source_files']['config'] = None
    elif mutation == 'foreign-pytest-file':
        audit['pytest_source_files']['lti']['path'] += '-foreign'
    elif mutation == 'foreign-pytest-hash':
        audit['pytest_source_files']['lti']['sha256'] = 'ef' * 32
    elif mutation == 'missing-audit-imports':
        del audit['audit_imports']
    elif mutation == 'hidden-audit-import':
        audit['audit_imports'] = ['lti']
    elif mutation == 'missing-attempts':
        del audit['pytest_import_attempts']
    elif mutation == 'unknown-attempt':
        audit['pytest_import_attempts'].append('foreign')
    elif mutation == 'bad-attempt-shape':
        audit['pytest_import_attempts'] = 'prepare'
    elif mutation.startswith('guard-'):
        audit['guard'][mutation.removeprefix('guard-')] = False
    elif mutation == 'unbound-audit':
        # Intentionally leave the embedded artifact unchanged.
        audit['run_id'] = 'cc' * 16
        return
    else:
        raise AssertionError('unknown mutation: ' + mutation)
    bind_audit(ctx, phase)


@pytest.mark.parametrize('label', ['producer', 'runtime'])
@pytest.mark.parametrize('mutation', CONTEXT_MUTATIONS)
def test_context_mutation_rejected_from_valid_control(api, valid_document, label, mutation):
    report, expected, h, rnodes = valid_document
    assert validate(api, report, expected, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    mutate_context(report[label], mutation)
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


@pytest.mark.parametrize('label', ['producer', 'runtime'])
@pytest.mark.parametrize('phase', ['collection', 'execution'])
@pytest.mark.parametrize('mutation', AUDIT_MUTATIONS)
def test_child_audit_mutation_rejected_from_valid_control(api, valid_document, label, phase, mutation):
    report, expected, h, rnodes = valid_document
    assert validate(api, report, expected, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    mutate_audit(report[label], phase, mutation)
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


@pytest.mark.parametrize('mutation', ['nonce', 'stale-time', 'driver-head', 'driver-hash', 'contract',
                                      'reverse', 'report-directory', 'summary-lie', 'summary-bool',
                                      'reverse-contexts', 'mixed-context-identity', 'pins-shape',
                                      'pins-producer', 'pins-tree'])
def test_trusted_invocation_identity_cannot_be_replaced(api, valid_document, mutation):
    report, expected, h, rnodes = valid_document
    assert validate(api, report, expected, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    identity = report['identity']
    if mutation == 'nonce':
        identity['run_id'] = 'dd' * 16
    elif mutation == 'stale-time':
        identity['started_at'] = '2025-01-01T00:00:00+00:00'
    elif mutation == 'driver-head':
        identity['code']['head'] = ABSENT
    elif mutation == 'driver-hash':
        identity['code']['files']['tests/source_contexts/context.py'] = 'cf' * 32
    elif mutation == 'contract':
        identity['contract_sha256'] = 'da' * 32
    elif mutation == 'reverse':
        identity['reverse'] = True
    elif mutation == 'report-directory':
        identity['report_dir'] += '-previous-run'
    elif mutation == 'summary-lie':
        report['summary']['producer'] += 1
    elif mutation == 'summary-bool':
        report['summary']['runtime'] = True
    elif mutation == 'reverse-contexts':
        report['producer'], report['runtime'] = report['runtime'], report['producer']
    elif mutation == 'pins-shape':
        del identity['pins']['processing']
    elif mutation == 'pins-producer':
        identity['pins']['producer'] = 'not-a-commit'
    elif mutation == 'pins-tree':
        identity['pins']['processing_src_tree'] = 'de' * 20
    else:
        identity['contexts']['producer'], identity['contexts']['runtime'] = (
            identity['contexts']['runtime'], identity['contexts']['producer'])
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


@pytest.mark.parametrize('mutation', ['duplicate-h', 'empty-h', 'missing-h', 'bad-h', 'duplicate-r', 'empty-r',
                                      'missing-r', 'bad-r', 'wrong-r', 'wrong-h'])
def test_caller_inventories_are_mandatory_independent_inputs(api, valid_document, mutation):
    report, expected, h, rnodes = valid_document
    assert validate(api, report, expected, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    nodes = h if mutation.endswith('-h') else rnodes
    action = mutation[:-2]
    if action == 'duplicate':
        nodes.append(nodes[0])
    elif action == 'empty':
        nodes.clear()
    elif action == 'missing':
        nodes.pop()
    elif action == 'bad':
        nodes[0] = None
    else:
        nodes[0] += '-not-the-approved-node'
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


@pytest.mark.parametrize('report', [None, [], '', 0, True, {}, {'schemaVersion': 1},
                                    {'schemaVersion': 1, 'identity': {}, 'producer': {}, 'runtime': {},
                                     'summary': {'producer': 140, 'runtime': 8}}],
                         ids=['null', 'list', 'string', 'integer', 'boolean', 'empty', 'schema-only',
                              'counters-without-records'])
def test_malformed_report_raises_declared_error(api, valid_document, report):
    _, expected, h, rnodes = valid_document
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


@pytest.mark.parametrize('field', ['producer', 'identity', 'summary', 'producer.results', 'producer.audit',
                                   'producer.before', 'producer.source_files', 'producer.artifacts.xml'])
def test_bad_nested_json_shape_raises_declared_error(api, valid_document, field):
    report, expected, h, rnodes = valid_document
    parts = field.split('.')
    owner = report
    for key in parts[:-1]:
        owner = owner[key]
    owner[parts[-1]] = None
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


def test_context_error_is_the_documented_value_error(api):
    assert issubclass(api.ContextError, ValueError)


@pytest.mark.parametrize('defect', ['execution-repair', 'attempted-missing-prepare', 'hidden-collection-probe',
                                    'unnecessary-collection-probe'])
def test_lazy_collection_audit_cannot_repair_execution_or_failed_import(api, valid_document, defect):
    report, expected, h, rnodes = valid_document
    assert validate(api, report, expected, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    phase = 'execution' if defect == 'execution-repair' else 'collection'
    ctx = report['runtime']
    audit = ctx['audit'][phase]
    if defect == 'execution-repair':
        audit['pytest_source_files']['prepare'] = None
        audit['pytest_import_attempts'] = ['lti', 'config']
        audit['audit_imports'] = ['prepare']
    elif defect == 'attempted-missing-prepare':
        audit['pytest_import_attempts'].append('prepare')
    elif defect == 'hidden-collection-probe':
        audit['audit_imports'] = []
    else:
        audit['pytest_source_files']['prepare'] = deepcopy(ctx['source_files']['prepare'])
    bind_audit(ctx, phase)
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


@pytest.mark.parametrize('counter', ['tests', 'failures', 'errors', 'skipped'])
def test_xml_aggregate_counters_cannot_hide_a_lie(api, valid_document, counter):
    report, expected, h, rnodes = valid_document
    entry = report['runtime']['artifacts']['xml']
    root = ET.Element('testsuites', tests=str(len(rnodes)), failures='0', errors='0', skipped='0')
    root.append(ET.fromstring(entry['content']))
    replace_content(entry, ET.tostring(root, encoding='unicode'))
    assert validate(api, report, expected, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    root.set(counter, str(int(root.get(counter)) + 1))
    replace_content(entry, ET.tostring(root, encoding='unicode'))
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


def test_xml_nested_unexpected_testcase_cannot_be_ignored(api, valid_document):
    report, expected, h, rnodes = valid_document
    assert validate(api, report, expected, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    entry = report['runtime']['artifacts']['xml']
    suite = ET.fromstring(entry['content'])
    nested = ET.SubElement(suite, 'testsuite', tests='1', failures='0', errors='1', skipped='0')
    case = ET.SubElement(nested, 'testcase', classname='tests.foreign', name='test_hidden_error')
    ET.SubElement(case, 'error', message='unreported nested child error')
    replace_content(entry, ET.tostring(suite, encoding='unicode'))
    with pytest.raises(api.ContextError):
        validate(api, report, expected, h, rnodes)


@pytest.mark.parametrize('defect', ['bad-contract', 'bad-nonce', 'invalid-finish', 'naive-start', 'nonbool-order',
                                    'invalid-code-hash', 'relative-report-dir', 'unsafe-inventory-path',
                                    'invalid-file-mode', 'invalid-index-hash'])
def test_intrinsically_invalid_schema_is_rejected_even_when_identity_matches(api, valid_document, defect):
    report, expected, h, rnodes = valid_document
    assert validate(api, report, expected, h, rnodes) == dict(producer=len(h), runtime=len(rnodes))
    identity = report['identity']
    if defect == 'bad-contract':
        identity['contract_sha256'] = 'da' * 32
    elif defect == 'bad-nonce':
        identity['run_id'] = 'not-a-fresh-nonce'
    elif defect == 'invalid-finish':
        identity['finished_at'] = '2026-11-15T10:00:20+00:00'
    elif defect == 'naive-start':
        identity['started_at'] = '2026-11-16T10:00:00'
    elif defect == 'nonbool-order':
        identity['reverse'] = 0
    elif defect == 'invalid-code-hash':
        identity['code']['files']['tests/source_contexts/context.py'] = 'bad hash'
    elif defect == 'relative-report-dir':
        identity['report_dir'] = 'relative/report'
    else:
        ctx = report['runtime']
        inv = ctx['before']
        if defect == 'unsafe-inventory-path':
            inv['files']['../outside'] = deepcopy(next(iter(inv['files'].values())))
        elif defect == 'invalid-file-mode':
            inv['files'][SOURCES['lti']]['mode'] = '644'
        else:
            inv['index_sha256'] = 'missing raw index hash'
        ctx['after'] = deepcopy(inv)
        identity['contexts']['runtime']['inventory_sha256'] = digest(canonical(inv))
    # This tests schema validity in addition to caller equality. It is not a
    # forged identity attack claim; real callers must retain their own identity.
    with pytest.raises(api.ContextError):
        validate(api, report, deepcopy(identity), h, rnodes)
