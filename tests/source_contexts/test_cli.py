"""Real CLI/preflight failures. No fabricated successful child return values."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

PRODUCER = '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'
RUNTIME = '2caa056e8ef3f6f29504c6ee40a6bd66f18d908e'


def test_cli_requires_runtime_ref(cli):
    result = cli()
    assert result.returncode != 0
    assert '--runtime-ref' in result.stdout + result.stderr


@pytest.mark.parametrize('reference', ['missing-task012-reference', '0' * 40, PRODUCER[:12], 'origin/develop'])
def test_cli_rejects_invalid_unresolved_or_nonfull_ref(cli, tmp_path, reference):
    result = cli('--runtime-ref', reference, '--report-dir', tmp_path / 'reports')
    assert result.returncode != 0, result.stdout + result.stderr


def test_api_rejects_blob_instead_of_commit(cli, parent_repo, fixture_repo, tmp_path):
    blob = subprocess.run(['git', '-C', str(fixture_repo), 'hash-object', '-w', '--stdin'],
                          input=b'not a commit\n', check=True, capture_output=True).stdout.decode().strip()
    _copy_driver(parent_repo, fixture_repo)
    result = cli('--runtime-ref', blob, '--report-dir', tmp_path / 'reports', root=fixture_repo)
    assert result.returncode != 0
    assert blob + '^{commit}' in result.stdout + result.stderr
    assert 'runner repo differs from code' not in result.stdout + result.stderr


def test_api_rejects_missing_local_producer_objects(cli, parent_repo, tmp_path):
    root = tmp_path / 'missing-objects-fixture'
    subprocess.run(['git', 'init', '--quiet', str(root)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(root), '-c', 'user.name=Test Fixture', '-c', 'user.email=fixture@example.invalid',
                    'commit', '--quiet', '--allow-empty', '-m', 'deliberately incomplete local test fixture'],
                   check=True, capture_output=True)
    _copy_driver(parent_repo, root)
    result = cli('--runtime-ref', 'HEAD', '--report-dir', tmp_path / 'reports', root=root)
    assert result.returncode != 0
    assert PRODUCER in result.stdout + result.stderr
    assert 'cat-file' in result.stdout + result.stderr
    assert 'runner repo differs from code' not in result.stdout + result.stderr


@pytest.mark.parametrize('damage', ['tracked', 'untracked'])
def test_real_source_guard_rejects_dirty_disposable_source(fixture_repo, damage):
    # Deliberate test input damage only inside a labelled disposable repository.
    if damage == 'tracked':
        path = fixture_repo / 'src/live_trading_indicators/__init__.py'
        path.write_bytes(path.read_bytes() + b'\n# deliberate negative-fixture damage\n')
    else:
        (fixture_repo / 'src/foreign_fixture.py').write_text('# deliberate negative-fixture input\n')
    # Calling the runner from a different repository would fail its code-root
    # check before inspecting this damage. Exercise the actual source guard.
    from tools.testdata.prepare import assert_source
    from tools.testdata.schema import CorpusError
    assert subprocess.check_output(['git', '-C', str(fixture_repo), 'rev-parse', 'HEAD:src'], text=True).strip() == (
        subprocess.check_output(['git', '-C', str(fixture_repo), 'rev-parse', PRODUCER + ':src'], text=True).strip())
    assert subprocess.check_output(['git', '-C', str(fixture_repo), 'status', '--porcelain',
                                    '--untracked-files=all', '--', 'src'])
    with pytest.raises(CorpusError, match='acquire: LTI source tree is dirty'):
        assert_source(fixture_repo)


def _copy_driver(parent_repo, root):
    source = parent_repo / 'tests/source_contexts'
    assert (source / 'context.py').is_file(), 'PENDING: coder context.py has not been integrated'
    destination = root / 'tests/source_contexts'
    shutil.copytree(source, destination)
    return destination


def _report_text(directory):
    # No filename/extension convention is imposed by the public CLI.
    return '\n'.join(p.read_text(errors='replace') for p in directory.rglob('*')
                     if p.is_file() and p.stat().st_size < 8_000_000)


def _commit_disposable_driver(root):
    """Audit deliberate test payload as this fixture's HEAD, never production.

    The runner correctly rejects copied/uncommitted drivers before running any
    child. A negative execution fixture must therefore commit its own driver,
    including the deliberate fault, to reach the phase it purports to test.
    """
    subprocess.run(['git', '-C', str(root), 'add', '--', 'tests/source_contexts'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(root), '-c', 'core.hooksPath=' + os.devnull,
                    '-c', 'user.name=Disposable TASK012 Test Fixture',
                    '-c', 'user.email=fixture@example.invalid', '-c', 'commit.gpgsign=false',
                    'commit', '--quiet', '-m', 'Disposable negative CLI fixture: audited deliberate driver fault'],
                   check=True, capture_output=True)
    assert not subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain=v1'])
    assert subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD:src'], text=True).strip() == (
        subprocess.check_output(['git', '-C', str(root), 'rev-parse', PRODUCER + ':src'], text=True).strip())


def test_uncommitted_negative_fixture_is_rejected_before_child(cli, parent_repo, fixture_repo, tmp_path):
    driver = _copy_driver(parent_repo, fixture_repo)
    path = driver / 'current_cases.py'
    path.write_text(path.read_text() + '\n\ndef test_unreachable_canary():\n    assert False, "UNREACHED CANARY"\n')
    result = cli('--runtime-ref', RUNTIME, '--reverse', '--report-dir', tmp_path / 'reports', root=fixture_repo)
    assert result.returncode != 0
    # The failure is the committed-code preflight, not an executed test fault.
    assert 'HEAD:tests/source_contexts/' in result.stdout + result.stderr
    assert not list((tmp_path / 'reports').rglob('*-execution.log'))


def test_real_failing_runtime_child_propagates_nonzero(cli, parent_repo, fixture_repo, tmp_path):
    driver = _copy_driver(parent_repo, fixture_repo)
    path = driver / 'current_cases.py'
    path.write_text(path.read_text() + '\n\ndef test_deliberate_child_failure_canary():\n    assert False, "TASK012 deliberate failing test fixture"\n')
    _commit_disposable_driver(fixture_repo)
    result = cli('--runtime-ref', RUNTIME, '--reverse', '--report-dir', tmp_path / 'reports', root=fixture_repo)
    assert result.returncode != 0, 'real child assertion failure was suppressed: ' + result.stdout + result.stderr
    logs = _report_text(tmp_path / 'reports')
    assert 'TASK012 deliberate failing test fixture' in logs, 'failure must reach the intended child assertion'
    assert '1 failed, 8 passed' in logs, 'the original eight runtime cases must execute too'


def test_missing_child_xml_is_hard_failure_even_with_exit_zero(cli, parent_repo, fixture_repo, tmp_path):
    driver = _copy_driver(parent_repo, fixture_repo)
    path = driver / 'current_cases.py'
    path.write_text(path.read_text() + '''

class _RemoveReportFixture:
    def pytest_unconfigure(self, config):
        from pathlib import Path
        report = config.getoption('xmlpath')
        assert report, 'negative fixture requires the actual JUnit report path'
        Path(report).unlink()
        print('TASK012 child XML removed after successful session')

def test_register_deliberate_missing_report_fixture(request):
    request.config.pluginmanager.register(_RemoveReportFixture(), 'task012-missing-report-fixture')
''')
    _commit_disposable_driver(fixture_repo)
    result = cli('--runtime-ref', RUNTIME, '--reverse', '--report-dir', tmp_path / 'reports', root=fixture_repo)
    assert result.returncode != 0, 'missing actual child XML accepted: ' + result.stdout + result.stderr
    logs = _report_text(tmp_path / 'reports')
    assert 'TASK012 child XML removed after successful session' in logs, 'negative fixture did not remove actual child XML'
    assert '9 passed' in logs, 'missing XML must follow an otherwise successful runtime session'
    assert 'runtime/execution: child exit' not in result.stdout + result.stderr, 'require child exit zero'
    assert 'runtime.xml' in result.stdout + result.stderr, 'failure must identify the missing JUnit artifact'


def test_context_module_import_is_inert(parent_repo, child_env):
    import sys
    code = '''
import sys
from tests.source_contexts.context import ContextError, validate_report, run_contexts
assert issubclass(ContextError, ValueError)
assert not any(n == 'live_trading_indicators' or n.startswith('live_trading_indicators.') for n in sys.modules)
assert not any(n.startswith(('clr', 'pythonnet', 'stock_indicators')) for n in sys.modules)
print('inert context import verified')
'''
    result = subprocess.run([sys.executable, '-B', '-c', code], cwd=parent_repo, env=child_env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'inert context import verified' in result.stdout
    assert 'Error in sitecustomize' not in result.stderr


def test_supervisor_guard_denies_app_sleep_and_preserves_actual_process_exit(parent_repo, child_env):
    import sys
    code = '''
import subprocess, sys, time
def _wait():
    time.sleep(0)
for call in (lambda: time.sleep(0), _wait):
    try:
        call()
    except AssertionError as exc:
        assert 'real sleep forbidden' in str(exc)
    else:
        raise AssertionError('application sleep was allowed')
child = subprocess.Popen([sys.executable, '-B', '-c',
    'import sys; sys.stdin.buffer.read(1); sys.exit(7)'], stdin=subprocess.PIPE)
try:
    try:
        child.wait(timeout=0.01)
    except subprocess.TimeoutExpired:
        pass
    else:
        raise AssertionError('blocked child must time out')
    child.communicate(input=b'x', timeout=30)
    assert child.returncode == 7, child.returncode
finally:
    if child.poll() is None:
        child.kill()
        child.wait()
print('app sleep denied; real timeout and exit7 verified')
'''
    result = subprocess.run([sys.executable, '-B', '-c', code], cwd=parent_repo, env=child_env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'app sleep denied; real timeout and exit7 verified' in result.stdout
    assert 'Error in sitecustomize' not in result.stderr
