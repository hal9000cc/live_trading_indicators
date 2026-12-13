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

## Release preparation and owner approval

1. Run [examples_show.ipynb](../examples_show.ipynb) in Jupyter and save its
   actual outputs. Then run [benchmarks.ipynb](../benchmarks.ipynb) and save
   its actual outputs. Run the notebooks one after the other, using the same
   candidate, and record the library version used by each kernel.
2. Before a long run, verify the complete execution path with a small real
   scenario. Use the existing quotation data and respect the approved resource
   limits and permissions for execution, data collection and reruns.
3. After both notebooks have finished, update the release's **What's new**
   section in the [README](../README.md) and check the
   [README links for PyPI](#readme-links-on-pypi).
4. Pause before committing the release changes. Give the owner the saved
   notebooks, benchmark results and updated README, with a Russian translation
   for review. Incorporate the owner's feedback and obtain explicit approval
   of the benchmark results and README.
5. After approval, commit the accepted notebook outputs and README, complete
   the applicable checks for the final commit, and prepare the final release
   and publication artifacts.
6. The owner publishes the release and uploads packages manually. Automation
   prepares the checked artifacts and handoff instructions; it does not
   publish the release or upload packages.

### README links on PyPI

PyPI displays the root `README.md` as the package description. A relative
path such as `benchmarks.ipynb` sends readers to a missing page on PyPI.
The same URL rules apply to inline and reference-style Markdown links
and to HTML `href` and `src` attributes.

- Link to files and notebooks on GitHub with an absolute URL such as
  `[Benchmarks](https://github.com/hal9000cc/live_trading_indicators/blob/main/benchmarks.ipynb)`.
- Embed images using the raw file URL, for example
  `![Bollinger Bands](https://raw.githubusercontent.com/hal9000cc/live_trading_indicators/main/images/bb_show_example.png)`.
- Link to a heading in the same README with a fragment such as
  `[Drawing metadata](#reading-drawing-metadata)`.

Before publication, render the package description with `readme_renderer`.
Check that each fragment matches an HTML ID, that file and image URLs use
HTTPS, and that the targets are accessible on the public `main` branch.
