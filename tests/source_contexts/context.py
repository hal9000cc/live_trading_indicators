"""Disposable source-context fixtures and a strict, self-contained report gate.

Importing this module uses only the standard library and never imports LTI.
"""

import contextlib
import datetime as dt
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET


_PRODUCER = '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'
_PROCESSING = '87560a164a3e1e9fbd1afdab4728e000cab70878'
_LEGACY = '8b0287ec427898abead5a15e6c5042e019ab3b75'
DEFAULT_PINS = {'producer': _PRODUCER, 'processing': _PROCESSING, 'legacy': _LEGACY}
_CONTRACT = 'b3f2a0b4ef75bb2c56f316e5ba2d29f4c0c17aecb6f5f2c8ba99ee3b99f2c4e8'
_SOURCE = {'lti': 'src/live_trading_indicators/__init__.py',
           'config': 'src/live_trading_indicators/config.py', 'prepare': 'tools/testdata/prepare.py'}
_MODULES = {'lti': 'live_trading_indicators', 'config': 'live_trading_indicators.config',
            'prepare': 'tools.testdata.prepare'}
_PAYLOAD = ('current_cases.py', 'conftest.py', '__init__.py')
_GUARD_POLICY = dict.fromkeys(('network', 'user_cache', 'sleep', 'dotnet', 'bytecode',
                              'plugin_autoload_disabled', 'home_unchanged'), True)

# The same bootstrap also covers Python subprocesses started by unchanged H tests.
_GUARD = r'''
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

_forbidden = str(Path.home() / '.lti')

def _check(value):
    if isinstance(value, (str, bytes, os.PathLike)):
        path = os.path.abspath(os.fsdecode(value))
        if path == _forbidden or path.startswith(_forbidden + os.sep):
            raise RuntimeError('source-context guard: user cache forbidden: ' + path)

def _audit(event, args):
    if event in {'socket.connect', 'socket.bind', 'socket.getaddrinfo', 'socket.gethostbyname',
                 'socket.gethostbyaddr', 'socket.getnameinfo', 'socket.sendto', 'socket.sendmsg',
                 'urllib.Request'}:
        raise RuntimeError('source-context guard: network forbidden: ' + event)
    if event == 'import' and args[0].split('.')[0] in {'clr', 'pythonnet', 'stock_indicators'}:
        raise RuntimeError('source-context guard: .NET forbidden')
    if event == 'open' or event.startswith(('os.', 'pathlib.')):
        for value in args:
            _check(value)
    if event == 'subprocess.Popen':
        command = args[1]
        words = [str(word) for word in command] if isinstance(command, (list, tuple)) else [str(command)]
        if any(Path(word).name in {'pip', 'pip3', 'dotnet', 'uv', 'curl', 'wget'} for word in words):
            raise RuntimeError('source-context guard: external network/install command forbidden')

sys.addaudithook(_audit)
for _name in ('stat', 'lstat', 'access'):
    _original = getattr(os, _name)
    def _wrapped(path, *args, _original=_original, **kwargs):
        _check(path)
        return _original(path, *args, **kwargs)
    setattr(os, _name, _wrapped)

def _denied(*args, **kwargs):
    raise RuntimeError('source-context guard: network/sleep forbidden')

socket.socket.send = _denied
socket.socket.sendall = _denied
_process_wait_code = subprocess.Popen._wait.__code__
_poll_wait = threading.Event().wait

def _guarded_sleep(delay):
    # POSIX Popen.wait(timeout) polls with sleep; retain its real deadline/exit semantics
    # using an Event wait, without permitting application sleep or calling time.sleep.
    if sys._getframe(1).f_code is _process_wait_code:
        return _poll_wait(delay)
    return _denied()

time.sleep = _guarded_sleep
'''


class ContextError(ValueError):
    """Incomplete execution, source identity violation, or invalid report."""


def _require(condition, message):
    if not condition:
        raise ContextError(message)


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def _digest(path):
    return _hash(Path(path).read_bytes())


def _write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')


def _load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            _require(key not in result, f'duplicate JSON key: {key}')
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding='utf-8'), object_pairs_hook=unique)


def _git(root, *args, input_bytes=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run(['git', '-C', str(root), *args], input=input_bytes,
                            capture_output=True, env=env, check=False)
    _require(result.returncode == 0, f'git {args!r}: {result.stderr.decode(errors="replace")}')
    return result.stdout


def _git_text(root, *args):
    return _git(root, *args).decode().strip()


def _inventory(root):
    root = Path(root)
    files = {}
    for base, directories, names in os.walk(root, followlinks=False):
        directories[:] = sorted(name for name in directories if name != '.git')
        for name in sorted(directories + names):
            path = Path(base) / name
            info = path.lstat()
            mode = stat.S_IMODE(info.st_mode)
            if path.is_symlink():
                raw, kind = os.fsencode(os.readlink(path)), 'symlink'
            elif path.is_dir():
                files[path.relative_to(root).as_posix()] = {
                    'sha256': _hash(b''), 'mode': mode, 'size': 0, 'mtime_ns': 0, 'kind': 'directory'}
                continue
            else:
                raw, kind = path.read_bytes(), 'file'
            files[path.relative_to(root).as_posix()] = {
                'sha256': _hash(raw), 'mode': mode, 'size': len(raw), 'mtime_ns': info.st_mtime_ns, 'kind': kind}
    index = Path(_git_text(root, 'rev-parse', '--path-format=absolute', '--git-path', 'index'))
    return {'head': _git_text(root, 'rev-parse', 'HEAD'), 'src_tree': _git_text(root, 'rev-parse', 'HEAD:src'),
            'index_sha256': _digest(index), 'index_entries': _git(root, 'ls-files', '--stage', '-v').decode(),
            'files': files}


def _assert_checkout(root, head):
    _require(_git_text(root, 'rev-parse', 'HEAD') == head, 'wrong checkout HEAD')
    _require(not _git_text(root, 'status', '--porcelain', '--untracked-files=all'), 'unclean fixture checkout')
    for entry in _git(root, 'ls-tree', '-rz', head).split(b'\0'):
        if not entry:
            continue
        metadata, name = entry.split(b'\t')
        mode, kind, blob = metadata.decode().split()
        _require(kind == 'blob', 'unsupported checkout entry')
        path = Path(root) / os.fsdecode(name)
        raw = os.fsencode(os.readlink(path)) if mode == '120000' else path.read_bytes()
        _require(raw == _git(root, 'cat-file', 'blob', blob), f'raw Git blob mismatch: {path}')
        if mode != '120000':
            _require(bool(path.stat().st_mode & 0o111) == (mode == '100755'), f'Git mode mismatch: {path}')
    _require(_git(root, 'diff', '--cached', head) == b'', 'fixture index differs from snapshot')


def _clone(repo, root, head):
    _git(repo, 'clone', '--shared', '--no-checkout', '--quiet', str(repo), str(root))
    _git(root, '-c', 'core.hooksPath=' + os.devnull, 'checkout', '--detach', '--quiet', head)
    _assert_checkout(root, head)


def _verify_objects(repo, commits):
    objects = set()
    for commit in commits:
        _require(_git_text(repo, 'cat-file', '-t', commit) == 'commit', f'missing local commit {commit}')
        for entry in _git(repo, 'ls-tree', '-rz', commit, '--', 'src', 'tests', 'tools').split(b'\0'):
            if entry:
                metadata, _ = entry.split(b'\t')
                objects.add(metadata.split()[2])
    result = _git(repo, 'cat-file', '--batch-check', input_bytes=b'\n'.join(sorted(objects)) + b'\n')
    lines = result.splitlines()
    _require(len(lines) == len(objects) and all(len(line.split()) == 3 and line.split()[1] == b'blob'
                                               for line in lines), 'missing local fixture blob objects')


def _source_files(root):
    return {name: {'path': str(Path(root) / relative), 'sha256': _digest(Path(root) / relative)}
            for name, relative in _SOURCE.items()}


def _nodes(value, label):
    _require(type(value) in (list, tuple) and bool(value), f'{label}: empty/invalid node inventory')
    _require(all(type(node) is str and re.match(r'^tests/[^:]+\.py::.+', node) for node in value),
             f'{label}: expected normalized file-style node IDs')
    _require(len(value) == len(set(value)), f'{label}: duplicate node IDs')
    return set(value)


def _valid_hash(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def _validate_inventory(inventory):
    _require(_valid_hash(inventory['index_sha256']) and type(inventory['index_entries']) is str
             and bool(inventory['index_entries']) and type(inventory['files']) is dict
             and bool(inventory['files']), 'missing raw/index inventory')
    for name, record in inventory['files'].items():
        path = Path(name)
        _require(not path.is_absolute() and '..' not in path.parts, 'unsafe inventory path')
        _require(record['kind'] in ('file', 'directory', 'symlink') and _valid_hash(record['sha256']),
                 'invalid raw inventory record')
        _require(all(type(record[key]) is int and record[key] >= 0 for key in ('mode', 'size', 'mtime_ns')),
                 'invalid raw inventory metadata')


def _xml_results(content, collection):
    mapping = {}
    for node in collection:
        module, address = node.split('::', 1)
        address, separator, parameters = address.partition('[')
        parts = address.split('::')
        name = parts[-1] + separator + parameters
        key = (module[:-3].replace('/', '.') + ('.' + '.'.join(parts[:-1]) if len(parts) > 1 else ''), name)
        _require(key not in mapping, 'ambiguous XML node mapping')
        mapping[key] = node
    root = ET.fromstring(content)
    _require(root.tag in ('testsuites', 'testsuite'), 'invalid JUnit root')
    # Accept the flat pytest JUnit shape explicitly. Never silently ignore a nested
    # testcase/outcome (including one hidden inside otherwise harmless metadata).
    children = {'testsuites': {'testsuite'},
                'testsuite': {'testcase', 'properties', 'system-out', 'system-err'},
                'testcase': {'properties', 'failure', 'error', 'skipped', 'system-out', 'system-err'},
                'properties': {'property'}, 'property': set(), 'failure': set(),
                'error': set(), 'skipped': set(), 'system-out': set(), 'system-err': set()}
    for element in root.iter():
        _require(element.tag in children and all(child.tag in children[element.tag] for child in element),
                 'unsupported JUnit nesting or element')
    suites = [root] if root.tag == 'testsuite' else list(root)
    _require(bool(suites) and all(suite.tag == 'testsuite' for suite in suites), 'invalid JUnit suites')
    records = []
    totals = dict.fromkeys(('tests', 'failures', 'errors', 'skipped'), 0)
    for suite in suites:
        cases = suite.findall('testcase')
        _require(len(cases) > 0, 'empty JUnit suite')
        counts = {'tests': len(cases), 'failures': 0, 'errors': 0, 'skipped': 0}
        for case in cases:
            key = (case.get('classname'), case.get('name'))
            _require(key in mapping, f'JUnit classname/name outside collection: {key!r}')
            if case.get('file') is not None:
                _require(case.get('file') == mapping[key].split('::', 1)[0], 'JUnit file/classname mismatch')
            failures, errors, skipped = (case.findall(name) for name in ('failure', 'error', 'skipped'))
            _require(sum(map(len, (failures, errors, skipped))) <= 1, 'contradictory JUnit outcomes')
            outcome = 'error' if errors else 'failed' if failures else 'skipped' if skipped else 'passed'
            if outcome != 'passed':
                counts[{'failed': 'failures', 'error': 'errors', 'skipped': 'skipped'}[outcome]] += 1
            records.append({'nodeid': mapping[key], 'outcome': outcome})
        for name, count in counts.items():
            _require(suite.get(name) == str(count), f'JUnit counter mismatch: {name}')
            totals[name] += count
    if root.tag == 'testsuites':
        for name, count in totals.items():
            # Pytest omits aggregate attributes; if supplied, they must be truthful.
            _require(root.get(name) in (None, str(count)), f'JUnit aggregate counter mismatch: {name}')
    _nodes([record['nodeid'] for record in records], 'JUnit results')
    return records


def _artifact(path):
    content = Path(path).read_text(encoding='utf-8')
    return {'path': str(path), 'sha256': _hash(content.encode()), 'content': content}


def _conftest_files(root):
    return {'path': str(Path(root) / 'tests/conftest.py'),
            'sha256': _digest(Path(root) / 'tests/conftest.py'),
            'network_module': str(Path(root) / 'tests/support/network.py'),
            'environment_module': str(Path(root) / 'tests/support/environment.py')}


def validate_report(report, *, expected_producer_nodes, expected_runtime_nodes, expected_identity):
    """Validate actual inventories, audits and JUnit records against caller-owned expectations."""
    try:
        return _validate_report(report, expected_producer_nodes, expected_runtime_nodes, expected_identity)
    except ContextError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, ET.ParseError, OSError) as exc:
        raise ContextError(f'malformed context report: {exc}') from exc


def _validate_report(report, producer_nodes, runtime_nodes, identity):
    _require(type(report) is dict and type(report['schemaVersion']) is int and report['schemaVersion'] == 1,
             'invalid report schema')
    _require(report['identity'] == identity and _canonical(report['identity']) == _canonical(identity),
             'invocation identity mismatch')
    _require(type(identity) is dict and re.fullmatch('[0-9a-f]{32}', identity['run_id']), 'invalid invocation nonce')
    start, finish = (dt.datetime.fromisoformat(identity[name]) for name in ('started_at', 'finished_at'))
    _require(start.tzinfo is not None and finish.tzinfo is not None and finish >= start, 'invalid invocation time')
    _require(identity['contract_sha256'] == _CONTRACT, 'wrong approved contract')
    _require(type(identity['pins']) is dict and all(
        type(identity['pins'][key]) is str and re.fullmatch('[0-9a-f]{40}', identity['pins'][key])
        for key in ('producer', 'processing', 'legacy', 'processing_src_tree')), 'invalid declared pins')
    _require(type(identity['reverse']) is bool, 'invalid context order')
    directory = Path(identity['report_dir'])
    _require(directory.is_absolute(), 'report directory must be absolute')
    _require(type(identity['code']['files']) is dict and bool(identity['code']['files']), 'missing test code identity')
    _require(all(_valid_hash(value) for value in identity['code']['files'].values()), 'invalid code hashes')
    counts, artifact_paths = {}, set()
    for label, expected_nodes in (('producer', producer_nodes), ('runtime', runtime_nodes)):
        expected = _nodes(expected_nodes, label + ' expected')
        if label == 'producer':
            _require(len(expected) == 140, 'producer completeness requires 140 independent nodes')
        ctx, trusted = report[label], identity['contexts'][label]
        for name in ('head', 'src_tree', 'root', 'source_files', 'payload', 'relation'):
            _require(ctx[name] == trusted[name], f'{label}: wrong {name}')
        _require(Path(ctx['root']).is_absolute(), 'checkout root must be absolute')
        _require(ctx['relation'] in ('pinned', 'foreign'), 'invalid source relation')
        if label == 'producer':
            pins = identity['pins']
            _require(ctx['head'] == pins['producer'] and ctx['relation'] == 'pinned', 'wrong producer snapshot')
            _require(ctx['src_tree'] == pins['processing_src_tree'], 'wrong processing source tree')
        _require(type(ctx['exit_code']) is int and ctx['exit_code'] == 0, f'{label}: child failed')
        _require(_nodes(ctx['collection'], label + ' collection') == expected, f'{label}: incomplete collection')
        _require(type(ctx['results']) is list and bool(ctx['results']), f'{label}: missing outcomes')
        _require(_nodes([item['nodeid'] for item in ctx['results']], label + ' results') == expected,
                 f'{label}: incomplete execution')
        _require(all(item['outcome'] == 'passed' for item in ctx['results']), f'{label}: nonpassing outcome')
        _require(ctx['before'] == ctx['after'], f'{label}: fixture mutation')
        _require(_hash(_canonical(ctx['before'])) == trusted['inventory_sha256'], f'{label}: wrong inventory')
        inv = ctx['before']
        _require(inv['head'] == ctx['head'] and inv['src_tree'] == ctx['src_tree'], 'inventory source mismatch')
        _validate_inventory(inv)
        _require(set(ctx['source_files']) == set(_SOURCE), 'missing source module audit')
        for name, relative in _SOURCE.items():
            entry = ctx['source_files'][name]
            _require(entry['path'] == str(Path(ctx['root']) / relative), f'{label}: foreign {name} path')
            _require(inv['files'][relative]['sha256'] == entry['sha256'], 'source raw/hash mismatch')
        for relative, digest in ctx['payload'].items():
            _require(inv['files'][relative]['sha256'] == digest, 'test payload hash mismatch')
        _require(bool(ctx['payload']), 'missing test payload')
        if label == 'runtime':
            _require('tests/source_contexts/current_cases.py' in ctx['payload'], 'missing runtime test driver')
            _require(set(ctx['payload']) <= {'tests/source_contexts/' + name for name in _PAYLOAD},
                     'unexpected runtime test payload')
            _require(all(identity['code']['files'][name] == digest for name, digest in ctx['payload'].items()),
                     'runtime test payload differs from the declared runner code')
        artifacts = ctx['artifacts']
        for name in ('collection_log', 'execution_log', 'xml', 'collection_audit', 'execution_audit'):
            artifact = artifacts[name]
            path = Path(artifact['path'])
            _require(path.is_absolute() and path.is_relative_to(directory) and '..' not in path.parts,
                     'artifact escapes invocation report directory')
            _require(str(path) not in artifact_paths, 'reused artifact path')
            artifact_paths.add(str(path))
            _require(_hash(artifact['content'].encode()) == artifact['sha256'], 'artifact hash mismatch')
        for phase in ('collection', 'execution'):
            audit = ctx['audit'][phase]
            _require(json.loads(artifacts[phase + '_audit']['content']) == audit, 'child audit artifact mismatch')
            for name, value in (('run_id', identity['run_id']), ('phase', phase), ('root', ctx['root']),
                                ('head', ctx['head']), ('src_tree', ctx['src_tree']),
                                ('source_files', ctx['source_files']), ('guard', _GUARD_POLICY),
                                ('source_before', ctx['source_files']),
                                ('python_version', identity['python_version']), ('exit_code', 0),
                                ('code_sha256', identity['code']['files']['tests/source_contexts/context.py'])):
                _require(audit[name] == value, f'{label}/{phase}: wrong audit {name}')
            loaded = audit['pytest_source_files']
            _require(type(loaded) is dict and set(loaded) == set(_SOURCE), 'missing pytest import state')
            missing = [name for name in _SOURCE if loaded[name] is None]
            _require(not missing or (phase == 'collection' and missing == ['prepare']),
                     'missing required pytest import')
            _require(all(loaded[name] == ctx['source_files'][name] for name in _SOURCE if name not in missing),
                     'foreign module retained by pytest')
            _require(audit['audit_imports'] == missing, 'incorrect collection-only audit imports')
            attempts = audit['pytest_import_attempts']
            _require(type(attempts) is list and all(name in _SOURCE for name in attempts),
                     'invalid pytest import attempts')
            _require(not set(missing).intersection(attempts), 'failed/removed pytest import cannot be repaired')
            _require(audit['root_conftest'] == {
                'path': str(Path(ctx['root']) / 'tests/conftest.py'),
                'sha256': inv['files']['tests/conftest.py']['sha256'],
                'network_module': str(Path(ctx['root']) / 'tests/support/network.py'),
                'environment_module': str(Path(ctx['root']) / 'tests/support/environment.py')},
                'accepted root bootstrap was not retained')
            _require(audit['pythonpath'] == [str(directory / 'bootstrap'), ctx['root'],
                                           str(Path(ctx['root']) / 'src'), str(Path(ctx['root']) / 'tests')],
                     'unaudited child Python roots')
        parsed = _xml_results(artifacts['xml']['content'], ctx['collection'])
        _require(parsed == ctx['results'], 'JUnit differs from reported outcomes')
        _require(not re.search(r'\b\d+ (?:skipped|xfailed|xpassed|deselected)\b',
                               artifacts['execution_log']['content']), 'execution omitted/nonstandard outcomes')
        # Collection is independent of execution and cannot be reconstructed from PASS records.
        collected = _parse_collection(artifacts['collection_log']['content'])
        _require(collected == ctx['collection'], 'collection log inventory mismatch')
        _require(len(ctx['commands']) == 2 and all(type(cmd) is list and cmd[0] == identity['executable']
                                                and '-B' in cmd for cmd in ctx['commands']),
                 'missing child commands')
        counts[label] = len(expected)
    p, r = report['producer'], report['runtime']
    _require(p['root'] != r['root'], 'contexts share checkout')
    _require((p['src_tree'] == r['src_tree']) == (r['relation'] == 'pinned'), 'incorrect source relation')
    _require(report['summary'] == counts and all(type(value) is int for value in report['summary'].values()),
             'summary counters disagree with executed nodes')
    return counts


def _parse_collection(content):
    nodes = [line for line in content.splitlines() if re.match(r'^tests/[^:]+\.py::', line)]
    _nodes(nodes, 'collected stdout')
    _require(not re.search(r'\b\d+ (?:deselected|skipped|xfailed|xpassed)\b', content), 'collection omitted nodes')
    return nodes


def _loaded_source_files():
    files = {}
    for name, module_name in _MODULES.items():
        module = sys.modules.get(module_name)
        if module is None:
            files[name] = None
        else:
            path = Path(module.__file__).resolve()
            files[name] = {'path': str(path), 'sha256': _digest(path)}
    return files


class _ImportAttempts:
    """Observe real import resolution without supplying a module or a loader."""

    def __init__(self):
        self.names = []

    def find_spec(self, fullname, path=None, target=None):
        for name, module_name in _MODULES.items():
            if fullname == module_name:
                self.names.append(name)
        return None


def _child(spec_path):
    spec = _load(spec_path)
    root = Path(spec['root'])
    _require(Path.cwd() == root, 'child cwd is not actual checkout')
    _require(not any(name == 'live_trading_indicators' or name.startswith('live_trading_indicators.')
                     for name in sys.modules), 'LTI imported before bootstrap')
    exec(compile(_GUARD, '<source-context-guard>', 'exec'), {})
    for name in ('PYTEST_ADDOPTS', 'PYTEST_PLUGINS'):
        _require(name not in os.environ, f'inherited {name}')
    _require(os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] == '1' and sys.dont_write_bytecode,
             'unsafe child environment')
    roots = spec['pythonpath']
    # -I excludes inherited PYTHONPATH and the script's directory; only verified roots are added.
    sys.path[:0] = roots
    source_before = _source_files(root)
    _require(os.environ.get('PYTHONPATH', '').split(os.pathsep) == roots, 'wrong child environment roots')
    import pytest
    attempts = _ImportAttempts()
    sys.meta_path.insert(0, attempts)
    stdout = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stdout):
            exit_code = int(pytest.main(spec['pytest_argv']))
    finally:
        sys.meta_path.remove(attempts)
    print(stdout.getvalue(), end='')
    _require(exit_code == 0, f'pytest {spec["phase"]} failed with exit {exit_code}; no audit import attempted')
    loaded = _loaded_source_files()
    missing = [name for name in _SOURCE if loaded[name] is None]
    _require(not missing or (spec['phase'] == 'collection' and missing == ['prepare']),
             'required module missing after pytest; execution imports are not repaired')
    _require(not set(missing).intersection(attempts.names), 'failed/removed pytest import is not repaired')
    _require(all(loaded[name] == source_before[name] for name in _SOURCE if name not in missing),
             'foreign source module retained by pytest')
    conftests = [module for module in tuple(sys.modules.values())
                 if getattr(module, '__file__', None) == str(root / 'tests/conftest.py')]
    _require(len(conftests) == 1, 'missing actual root conftest')
    conftest = conftests[0]
    _require(type(conftest._network).__module__ == 'support.network'
             and type(conftest._environment).__module__ == 'support.environment', 'foreign root bootstrap')
    bootstrap = _conftest_files(root)
    bootstrap['network_module'] = str(Path(sys.modules['support.network'].__file__).resolve())
    bootstrap['environment_module'] = str(Path(sys.modules['support.environment'].__file__).resolve())
    # Collection need not execute lazy test imports. Probe only an unattempted prepare import,
    # after successful collection and the real early root bootstrap, under the portable guard.
    for name in missing:
        importlib.import_module(_MODULES[name])
    files = _loaded_source_files()
    _require(files == source_before == _source_files(root), 'source identity changed during child phase')
    _require(os.environ.get('HOME') == spec['home'], 'HOME changed')
    audit = {'run_id': spec['run_id'], 'phase': spec['phase'], 'root': str(root),
             'head': _git_text(root, 'rev-parse', 'HEAD'), 'src_tree': _git_text(root, 'rev-parse', 'HEAD:src'),
             'source_files': files, 'source_before': source_before, 'code_sha256': _digest(__file__),
             'pytest_source_files': loaded, 'pytest_import_attempts': attempts.names, 'audit_imports': missing,
             'exit_code': exit_code,
             'python_version': sys.version, 'pythonpath': roots, 'guard': _GUARD_POLICY,
             'root_conftest': bootstrap}
    _write(spec['audit_path'], audit)
    return exit_code


def _environment(root, bootstrap, sandbox):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('PYTHON', 'PYTEST', 'GIT_', 'LTI_', 'NUMBA_', 'MPL', 'XDG_'))}
    roots = [str(bootstrap), str(root), str(root / 'src'), str(root / 'tests')]
    for name, relative in (('TMPDIR', 'tmp'), ('NUMBA_CACHE_DIR', 'numba'), ('MPLCONFIGDIR', 'mpl'),
                           ('XDG_CACHE_HOME', 'cache'), ('XDG_CONFIG_HOME', 'config'), ('XDG_DATA_HOME', 'data')):
        path = sandbox / relative
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path)
    env.update(PYTHONPATH=os.pathsep.join(roots), PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',
               MPLBACKEND='Agg', GIT_OPTIONAL_LOCKS='0', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    return env, roots


def _execute(root, label, directory, sandbox, bootstrap, run_id, target):
    env, roots = _environment(root, bootstrap, sandbox)
    artifacts, audits, commands = {}, {}, []
    for phase in ('collection', 'execution'):
        audit_path, log_path = directory / f'{label}-{phase}-audit.json', directory / f'{label}-{phase}.log'
        xml_path = directory / f'{label}.xml'
        argv = [target, '-q', '-p', 'no:cacheprovider', '-o', 'addopts=', '-o', 'console_output_style=classic']
        argv += ['--collect-only'] if phase == 'collection' else ['--junitxml=' + str(xml_path)]
        spec_path = directory / f'{label}-{phase}-spec.json'
        _write(spec_path, {'root': str(root), 'run_id': run_id, 'phase': phase, 'pythonpath': roots,
                           'home': os.environ.get('HOME'), 'pytest_argv': argv, 'audit_path': str(audit_path)})
        command = [sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--child', str(spec_path)]
        commands.append(command)
        with log_path.open('wb') as log:
            child = subprocess.run(command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   check=False, timeout=180)
        _require(child.returncode == 0, f'{label}/{phase}: child exit {child.returncode}; see {log_path}')
        _require(audit_path.is_file(), f'{label}/{phase}: missing child audit')
        audits[phase] = _load(audit_path)
        artifacts[phase + '_audit'] = _artifact(audit_path)
        artifacts[phase + '_log'] = _artifact(log_path)
    artifacts['xml'] = _artifact(xml_path)
    collection = _parse_collection(artifacts['collection_log']['content'])
    return {'collection': collection, 'results': _xml_results(artifacts['xml']['content'], collection),
            'audit': audits, 'artifacts': artifacts, 'commands': commands, 'exit_code': child.returncode}


def _runtime_payload(repo, root):
    payload = {}
    destination = root / 'tests/source_contexts'
    for name in _PAYLOAD:
        source = repo / 'tests/source_contexts' / name
        if not source.exists():
            _require(name != 'current_cases.py', 'runner runtime payload current_cases.py is missing')
            continue
        raw = source.read_bytes()
        _require(name != '__init__.py' or not raw, 'runtime __init__.py must be empty')
        target = destination / name
        if target.exists():
            _require(not target.is_symlink() and target.read_bytes() == raw, f'conflicting runtime payload: {target}')
        else:
            relative = target.relative_to(root).as_posix()
            _require(not _git_text(root, 'ls-files', '--', relative), f'missing committed payload: {relative}')
            destination.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        payload[target.relative_to(root).as_posix()] = _hash(raw)
    return payload


def run_contexts(repo, runtime_ref, *, report_dir=None, reverse=False, pins=None):
    """Run the frozen historical and actual runtime source tests in independent local repositories.

    ``pins`` may explicitly replace the declared historical commit SHAs with
    ``{'producer': SHA, 'processing': SHA, 'legacy': SHA}`` entries (for example
    disposable fixture repositories). Nothing is ever fetched; a missing local
    object fails with the offending SHA named.
    """
    try:
        return _run_contexts(repo, runtime_ref, report_dir=report_dir, reverse=reverse, pins=pins)
    except ContextError:
        raise
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise ContextError(f'context execution failed: {exc}') from exc


def _resolve_pins(pins):
    resolved = dict(DEFAULT_PINS)
    if pins is not None:
        _require(type(pins) is dict and set(pins) <= set(DEFAULT_PINS), 'pins must name producer/processing/legacy')
        for name, value in pins.items():
            ok = type(value) is str and re.fullmatch('[0-9a-f]{40}', value)
            _require(ok, f'pin {name}: expected full 40-hex SHA')
        resolved.update(pins)
    return resolved


def _run_contexts(repo, runtime_ref, *, report_dir, reverse, pins):
    repo = Path(repo).resolve()
    _require(type(reverse) is bool, 'reverse must be bool')
    _require(type(runtime_ref) is str and (runtime_ref == 'HEAD' or re.fullmatch('[0-9a-f]{40}', runtime_ref)),
             'runtime-ref must be a full local SHA or HEAD')
    _require(Path(_git_text(repo, 'rev-parse', '--show-toplevel')).resolve() == repo, 'repo is not Git root')
    _require(Path(__file__).resolve() == repo / 'tests/source_contexts/context.py', 'runner repo differs from code')
    declared = _resolve_pins(pins)
    runtime = _git_text(repo, 'rev-parse', '--verify', runtime_ref + '^{commit}')
    _verify_objects(repo, (declared['producer'], declared['processing'], declared['legacy'], runtime))
    pinned_tree = _git_text(repo, 'rev-parse', declared['processing'] + ':src')
    _require(_git_text(repo, 'rev-parse', declared['producer'] + ':src') == pinned_tree,
             'producer source does not match the processing pin')
    declared['processing_src_tree'] = pinned_tree
    baseline_path = repo / 'tests/source_contexts/producer_nodes.json'
    _require(baseline_path.is_file(), 'producer baseline inventory producer_nodes.json is missing')
    producer_nodes = _load(baseline_path)
    _require(len(_nodes(producer_nodes, 'producer baseline')) == 140, 'invalid producer baseline size')
    _require((repo / 'tests/source_contexts/current_cases.py').is_file(),
             'runner runtime payload current_cases.py is missing')
    parent_before = _inventory(repo)
    base = Path(report_dir).resolve() if report_dir is not None else Path(tempfile.gettempdir()).resolve()
    _require(not base.is_relative_to(repo), 'reports must be outside the working repository')
    code_files = ['tests/source_contexts/context.py', 'tests/source_contexts/run_contexts.py',
                  'tests/source_contexts/producer_nodes.json']
    code_files += ['tests/source_contexts/' + name for name in _PAYLOAD
                   if (repo / 'tests/source_contexts' / name).is_file()]
    for name in code_files:
        _require((repo / name).read_bytes() == _git(repo, 'show', 'HEAD:' + name),
                 f'test code must match the current HEAD commit: {name}')
    base.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix='source-context-report-', dir=base))
    bootstrap = directory / 'bootstrap'
    bootstrap.mkdir()
    (bootstrap / 'sitecustomize.py').write_text(_GUARD, encoding='utf-8')
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    run_id = uuid.uuid4().hex
    identity = {'run_id': run_id, 'started_at': started, 'report_dir': str(directory), 'reverse': reverse,
                'executable': sys.executable, 'python_version': sys.version, 'contract_sha256': _CONTRACT,
                'pins': {key: declared[key] for key in ('producer', 'processing', 'legacy', 'processing_src_tree')},
                'code': {'head': _git_text(repo, 'rev-parse', 'HEAD'),
                         'files': {name: _digest(repo / name) for name in code_files}}, 'contexts': {}}
    report = {'schemaVersion': 1, 'identity': identity}
    _write(directory / 'invocation.json', identity)
    try:
        with tempfile.TemporaryDirectory(prefix='source-context-fixtures-', dir=base) as temporary:
            fixtures = Path(temporary)
            contexts = {}
            for label, head in (('producer', declared['producer']), ('runtime', runtime)):
                root = fixtures / label
                _clone(repo, root, head)
                payload = (_runtime_payload(repo, root) if label == 'runtime' else
                           {path.relative_to(root).as_posix(): _digest(path)
                            for path in sorted((root / 'tests/testdata').rglob('*')) if path.is_file()})
                before = _inventory(root)
                relation = 'pinned' if before['src_tree'] == pinned_tree else 'foreign'
                trusted = {'head': head, 'src_tree': before['src_tree'], 'root': str(root),
                           'source_files': _source_files(root), 'payload': payload,
                           'inventory_sha256': _hash(_canonical(before)), 'relation': relation}
                identity['contexts'][label] = trusted
                contexts[label] = dict(trusted, before=before)
                contexts[label].pop('inventory_sha256')
            # Both snapshots exist and are audited before either child starts.
            _write(directory / 'invocation.json', identity)
            for label in (('runtime', 'producer') if reverse else ('producer', 'runtime')):
                ctx = contexts[label]
                target = 'tests/testdata' if label == 'producer' else 'tests/source_contexts/current_cases.py'
                ctx.update(_execute(Path(ctx['root']), label, directory, fixtures / (label + '-cache'),
                                    bootstrap, run_id, target))
                ctx['after'] = _inventory(ctx['root'])
                report[label] = ctx
                _write(directory / 'partial-report.json', report)
            identity['finished_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
            report['summary'] = {'producer': len(report['producer']['results']),
                                 'runtime': len(report['runtime']['results'])}
            runtime_nodes = report['runtime']['collection'][:]
            validate_report(report, expected_producer_nodes=producer_nodes,
                            expected_runtime_nodes=runtime_nodes, expected_identity=identity)
            _require(_inventory(repo) == parent_before, 'parent raw/index/files mutated')
            _write(directory / 'invocation.json', identity)
            _write(directory / 'report.json', report)
            return report
    except BaseException as exc:
        _write(directory / 'failure.json', {'run_id': run_id, 'error': f'{type(exc).__name__}: {exc}',
                                          'parent_unchanged': _inventory(repo) == parent_before})
        raise


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--child':
        raise SystemExit(_child(sys.argv[2]))
    raise SystemExit('Use run_contexts.py --runtime-ref FULL_SHA_OR_HEAD')
