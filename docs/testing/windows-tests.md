# Ordinary tests on Windows

Use native Windows CPython and Git in a clean checkout of the exact commit
under test. SSH can carry PowerShell commands and retrieve reports. Run the
interpreter, pytest and the report checker on Windows. WSL runs Linux tests.

## Set up the environment

In PowerShell, set `$expectedSha` to the full Git SHA under test. From the
checkout root, compare it with `git rev-parse --verify HEAD` and check that
`git status --porcelain=v1 --untracked-files=all` is empty. Check the exit
status of each command. Use a fresh checkout for a different SHA.

Create a new virtual environment with the intended interpreter. This example
uses Python 3.14. See the [development guide](../development.md) for the matrix.

```powershell
py -3.14 -m venv .venv
$python = (Resolve-Path .venv\Scripts\python.exe).Path
& $python -B -c "import platform,sys; print(platform.platform(), platform.machine(), sys.version, sys.executable, sep='\n'); assert sys.platform == 'win32' and sys.implementation.name == 'cpython'"
& $python -m pip install '.[test]'
& $python -m pip check
& $python -m pip freeze --all
```

An absolute path to the selected Windows `python.exe` also works in place of
`py -3.14`. Check each exit code and retain setup output and dependency versions.
Network access may be needed for installation. The ordinary suite blocks
network access after setup.

## Run and verify

Use the same checkout, interpreter and supervision for both profiles. Set
`$profile` to `windows-small` first. The small profile runs the two local
scenario tests and checks one notebook skip and one network skip in the real
JUnit. Repeat it after changing the setup or execution path. Retrieve its
reports and verify the exit and cleanup records before running `windows`.

The following PowerShell builds the argument arrays for both stages. Use a
fresh directory outside the checkout for each invocation.

```powershell
$output = Join-Path $env:TEMP ('lti-tests-' + [guid]::NewGuid())
New-Item $output -ItemType Directory | Out-Null
Remove-Item Env:PYTEST_ADDOPTS, Env:PYTEST_PLUGINS -ErrorAction SilentlyContinue
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONUTF8 = '1'
$report = Join-Path $output 'offline.xml'
$pytestArgs = @('-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
                '--windows-offline', '-m=', "--junitxml=$report")
if ($profile -eq 'windows-small') {
    $pytestArgs += @(
        'tests/scenarios/test_small_path.py'
        'tests/showcase/test_notebook.py::test_saved_notebook_outputs_are_executed_and_nonempty'
        'tests/network/test_smoke.py::test_exchange_smoke[binance_spot]'
    )
} elseif ($profile -eq 'windows') {
    $pytestArgs += 'tests'
} else {
    throw 'Set the profile to windows-small or windows'
}
$checkerArgs = @('-B', 'tools/testing/check_offline_run.py', $report,
                 '--profile', $profile, '--expected-sha', $expectedSha)
```

Run `& $python @pytestArgs` and then `& $python @checkerArgs` from the checkout
root. Preserve each process's stdout and stderr separately. Capture its own
exit code before running another command. Run the checker after a failed pytest
exit too, once pytest and its descendants have exited. A missing JUnit is a
checker failure.

For automation, supervise each command in its own Windows Job Object with
kill-on-close enabled. Assign the process before it can create descendants.
Set a stage deadline for pytest and for the checker, including its collection
child. Record PIDs, arguments, working directory, timestamps, timeout and process
exit. At normal exit, require an empty job. On timeout or a remaining process,
terminate the job, wait for the tree to exit, and record the reason. Preserve
any partial output. Keep runtime temp files separate from the retained reports
and clean them after the job is empty. The outer PowerShell or SSH command
must finish with a recorded exit code. An interrupted or timed-out stage fails
even if a report was written.

Record the actual full SHA and clean status before and after the run, Windows
version and architecture, Python executable and version, dependencies, exact
argv, JUnit, both log streams and both exit codes. Verify the retained files
after retrieval. Success requires both stage exits to be zero and cleanup to
finish. The small profile verifies the workflow. The full profile is required
to establish Windows coverage.

## Test scope

`--windows-offline` records each explicit `notebook_only(reason=...)` case as a
skip with its reason. `-m=` clears the default benchmark filter and
collects the separately selected network inventory without enabling network
access. All offline application and calculation tests, including any numeric
test marked `benchmark`, must pass in the full profile. Market snapshot
validation, rejection of synthetic input before launch, and Git fixture
isolation also remain required.

The report checker independently collects the full suite from the same
checkout and interpreter for both profiles. It matches the actual notebook
marks and reasons against an exact node list, verifies the existing network
marks, and requires a JUnit row for each in-scope node, including each authorized
skip. It rejects missing tests, extra skips or xfails, and incomplete reports.
The [benchmark notebook](demo-benchmark.md) has its own procedure and currently
has no pytest item. Follow the [prerelease checks](release-checks.md) for release
validation, including the separate [performance regression check](release-checks.md#performance-regression-check).
The Linux suite keeps its existing procedure. Run [network checks](network-tests.md) separately.

When diagnosing a Windows failure, retain the original report and group
failures by cause. Fix the platform-specific behavior or use an equivalent
Windows assertion. Run affected tests on both operating systems before
repeating the full suite on the final candidate.
