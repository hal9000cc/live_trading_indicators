"""Real CLI/preflight failures on disposable fixtures. No fabricated child returns.

The maintenance gate is explicit: every historical input is declared or must
already exist locally. These tests never fetch, never clone the agent checkout
and never require an object that is absent from an ordinary develop clone.
"""
import sys
from pathlib import Path

import pytest

from tests.support.git_fixtures import commit_all, git

FROZEN_PRODUCER = '435d6d8b70fa8a880b53b290b30969fbe3a0e1a3'


def test_cli_requires_runtime_ref(cli, fixture_repo):
    result = cli(fixture_repo['root'])
    assert result.returncode != 0
    assert '--runtime-ref' in result.stdout + result.stderr


@pytest.mark.parametrize('reference', ['missing-fixture-reference', '0' * 40,
                                       FROZEN_PRODUCER[:12], 'origin/develop'])
def test_cli_rejects_invalid_unresolved_or_nonfull_ref(cli, fixture_repo, tmp_path, reference):
    result = cli(fixture_repo['root'], '--runtime-ref', reference, '--report-dir', tmp_path / 'reports',
                 pins=fixture_repo['pins'])
    assert result.returncode != 0, result.stdout + result.stderr


@pytest.mark.parametrize('bad_pin', ['producer=not-a-sha', 'producer=' + '0' * 39, 'origin=missing',
                                     'unknown=' + '0' * 40])
def test_cli_rejects_malformed_pin_override(cli, fixture_repo, bad_pin):
    result = cli(fixture_repo['root'], '--runtime-ref', fixture_repo['runtime'], '--pin', bad_pin)
    assert result.returncode != 0
    assert '--pin' in result.stdout + result.stderr


def test_cli_fails_naming_missing_local_producer_objects(cli, fixture_repo, tmp_path):
    # Without an explicit --pin declaration the frozen historical objects are
    # required; the disposable fixture has none, so the refusal must name them.
    result = cli(fixture_repo['root'], '--runtime-ref', fixture_repo['runtime'],
                 '--report-dir', tmp_path / 'reports')
    assert result.returncode != 0
    assert FROZEN_PRODUCER in result.stdout + result.stderr
    assert 'HARDFAIL' in result.stdout + result.stderr


def test_api_rejects_blob_instead_of_commit(cli, fixture_repo, tmp_path):
    blob = git(fixture_repo['root'], 'hash-object', '-w', '--stdin', input_bytes=b'not a commit\n')
    result = cli(fixture_repo['root'], '--runtime-ref', blob, '--report-dir', tmp_path / 'reports',
                 pins=fixture_repo['pins'])
    assert result.returncode != 0
    assert blob + '^{commit}' in result.stdout + result.stderr
    assert 'runner repo differs from code' not in result.stdout + result.stderr


def test_uncommitted_driver_is_rejected_before_child(cli, fixture_repo, tmp_path):
    driver = fixture_repo['root'] / 'tests/source_contexts/current_cases.py'
    driver.write_text(driver.read_text() + '\n\ndef test_unreachable_canary():\n'
                      '    assert False, "UNREACHED CANARY"\n')
    result = cli(fixture_repo['root'], '--runtime-ref', fixture_repo['runtime'], '--reverse',
                 '--report-dir', tmp_path / 'reports', pins=fixture_repo['pins'])
    assert result.returncode != 0
    # The failure is the committed-code preflight, not an executed test fault.
    assert 'test code must match' in result.stdout + result.stderr
    assert not list((tmp_path / 'reports').rglob('*-execution.log'))


def _commit_driver_damage(fixture_repo, marker):
    root = fixture_repo['root']
    driver = root / 'tests/source_contexts/current_cases.py'
    driver.write_text(driver.read_text() + marker)
    return commit_all(root, 'Disposable negative CLI fixture: audited deliberate driver fault')


def test_real_failing_runtime_child_propagates_nonzero(cli, fixture_repo, tmp_path):
    runtime = _commit_driver_damage(
        fixture_repo, '\n\ndef test_deliberate_child_failure_canary():\n'
        '    assert False, "deliberate failing test fixture"\n')
    result = cli(fixture_repo['root'], '--runtime-ref', runtime, '--reverse',
                 '--report-dir', tmp_path / 'reports', pins=fixture_repo['pins'])
    assert result.returncode != 0, 'real child assertion failure was suppressed: ' + result.stdout + result.stderr
    logs = _report_text(tmp_path / 'reports')
    assert 'deliberate failing test fixture' in logs, 'failure must reach the intended child assertion'
    assert '1 failed' in logs and '3 passed' in logs, 'the original runtime cases must execute too'


def test_missing_child_xml_is_hard_failure_even_with_exit_zero(cli, fixture_repo, tmp_path):
    runtime = _commit_driver_damage(fixture_repo, '''

class _RemoveReportPlugin:
    def pytest_unconfigure(self, config):
        from pathlib import Path
        report = config.getoption('xmlpath')
        assert report, 'negative fixture requires the actual JUnit report path'
        Path(report).unlink()
        print('child XML removed after successful session')

def test_register_deliberate_missing_report_plugin(request):
    request.config.pluginmanager.register(_RemoveReportPlugin(), 'missing-report-fixture')
''')
    result = cli(fixture_repo['root'], '--runtime-ref', runtime, '--reverse',
                 '--report-dir', tmp_path / 'reports', pins=fixture_repo['pins'])
    assert result.returncode != 0, 'missing actual child XML accepted: ' + result.stdout + result.stderr
    logs = _report_text(tmp_path / 'reports')
    assert 'child XML removed after successful session' in logs, 'negative fixture did not remove actual child XML'
    assert '4 passed' in logs, 'missing XML must follow an otherwise successful runtime session'
    assert 'runtime/execution: child exit' not in result.stdout + result.stderr, 'require child exit zero'
    assert 'runtime.xml' in result.stdout + result.stderr, 'failure must identify the missing JUnit artifact'


def _report_text(directory):
    # No filename/extension convention is imposed by the public CLI.
    return '\n'.join(p.read_text(errors='replace') for p in directory.rglob('*')
                     if p.is_file() and p.stat().st_size < 8_000_000)


def test_context_module_import_is_inert(parent_repo, child_env):
    code = '''
import sys
from tests.source_contexts.context import ContextError, validate_report, run_contexts
assert issubclass(ContextError, ValueError)
assert not any(n == 'live_trading_indicators' or n.startswith('live_trading_indicators.') for n in sys.modules)
assert not any(n.startswith(('clr', 'pythonnet', 'stock_indicators')) for n in sys.modules)
print('inert context import verified')
'''
    result = _fresh_interpreter(code, parent_repo, child_env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'inert context import verified' in result.stdout
    assert 'Error in sitecustomize' not in result.stderr


def test_supervisor_guard_denies_app_sleep_and_preserves_actual_process_exit(parent_repo, child_env):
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
    result = _fresh_interpreter(code, parent_repo, child_env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'app sleep denied; real timeout and exit7 verified' in result.stdout
    assert 'Error in sitecustomize' not in result.stderr


def _fresh_interpreter(code, cwd, env):
    import subprocess
    return subprocess.run([sys.executable, '-B', '-c', code], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=60)


def test_real_runtime_bootstrap_does_not_require_ordinary_fixture_helpers(cli, fixture_repo, tmp_path):
    root = fixture_repo['root']
    bootstrap = root / 'tests/source_contexts/conftest.py'
    assert bootstrap.read_bytes() == Path(__file__).with_name('conftest.py').read_bytes()
    assert not (root / 'tests/source_contexts/fixture_repos.py').exists()
    assert not (root / 'tests/support/git_fixtures.py').exists()
    result = cli(root, '--runtime-ref', fixture_repo['runtime'], '--reverse',
                 '--report-dir', tmp_path / 'reports', pins=fixture_repo['pins'])
    assert result.returncode == 0, result.stdout + result.stderr
