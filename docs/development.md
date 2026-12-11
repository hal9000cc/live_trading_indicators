# Development environment

Run these commands from the root of a Git checkout. This guide is not required
to use the installed library or the published notebooks.

## Installation

The project matrix covers CPython 3.11–3.15. Create a separate environment
with the chosen interpreter and install the library with its test dependencies:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[test]"
python -m pip check
```

On Windows, activate with `.venv\Scripts\activate` in cmd or
`.venv\Scripts\Activate.ps1` in PowerShell instead. Subsequent `python -m ...`
commands use the active environment's interpreter.

The `test` extra includes pytest, tox, build tools, pandas, CCXT and Matplotlib.
It also includes the local notebook stack — `nbformat`, `nbclient`, `jupyter-client`
and `ipykernel` — so the small showcase tests can launch a controlled kernel from the
test environment itself; no Jupyter server or lab interface is installed or required.
A full Jupyter installation is only needed for interactive notebook use. Installing
dependencies may use the network; the ordinary tests run offline after installation.

## Checks

Start with a small scenario, then select the group you need:

```sh
python -m pytest tests/scenarios/test_small_path.py -q
python -m pytest tests/core -q
python -m pytest tests/indicators -q
python -m pytest tests/scenarios -q
```

[Full offline validation](testing/final-validation.md) checks JUnit against the
actual test inventory of the current checkout. See the
[Windows test procedure](testing/windows-tests.md) for a native PowerShell run.
Ordinary validation runs neither the historical
reference-data generator nor any other maintenance command; the explicit
replay is described in [source-context checks](testing/source-contexts.md).

Use `python -m tox` for the interpreter matrix. A missing interpreter is an
error. Tox builds a wheel, runs pytest and checks report completeness.
Arguments that narrow the run are useful for diagnosis, but an incomplete
report does not pass full validation.

Network access is enabled separately for [public API tests](testing/network-tests.md).
The default ordinary run excludes tests marked `benchmark`; the explicit
Windows profile includes numeric benchmark tests. The `slow` and `live`
markers neither exclude a test nor enable network access. See
[test isolation](testing/test-environment.md) for details.

## Preparing a release

Follow the [prerelease checks](testing/release-checks.md) for the exact release-candidate commit.

## Building

Build a wheel in the active environment without rebuilding dependencies:

```sh
python -m pip wheel --no-deps --wheel-dir dist .
```

Use an empty output directory for each new candidate. Check the resulting
archive's metadata and contents, not only `pyproject.toml`. Support for a Python
version is established by running the tests on it, not by metadata alone.

When a dependency has no compatible wheel, building it may require a compiler,
headers for the selected Python version and system libraries. For example,
cffi needs libffi headers, and llvmlite needs a compatible LLVM. Prepare the
requirements of that dependency before running tests and retain the build
error log if environment setup fails.
