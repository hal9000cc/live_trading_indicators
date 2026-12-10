# Test environment isolation

`tests/conftest.py` installs the network guard before importing pandas, NumPy,
LTI or collected test modules. `tests/support/environment.py` then creates
an isolated environment and redirects library configuration.

## Files and configuration

Test configuration, logs, sources, caches and SQLite databases live in temporary
directories. Redirection is active during collection: importing the library
must not create files in the user's personal directory. Each test receives
its own paths through the `lti_environment` fixture.

Settings are restored and resources closed after each test. When pytest exits,
the temporary environment is removed and the guard is restored. The `clear_data`
fixture resets configuration and returns the isolated environment settings;
`TestEnvironment` removes temporary directories. The personal quotation database
is not a fixture.

## Network access

Python network operations, including loopback, are blocked by default.
Collection stays offline even with `--run-network`. During execution, the flag
allows access only for tests marked `network`; other tests remain blocked.

Without the flag, network tests are skipped before fixture setup with an
explicit reason. This is appropriate for the ordinary offline suite but does
not establish exchange availability. [Real network tests](network-tests.md)
run separately.

The guard operates inside the Python interpreter. It is not an OS sandbox
and does not by itself prove that arbitrary child processes have no network
access. If that guarantee is required, the runner must also restrict transport
for the whole process tree and test the restriction with a separate probe.

## Markers and commands

The ordinary run in `pyproject.toml` excludes only `benchmark`.
`slow` and `live` describe a test and do not grant network access.

```sh
python -m pytest tests/scenarios/test_small_path.py -q
python -m pytest tests/infrastructure -q
python -m pytest tests/network --collect-only -q
```

Infrastructure tests check blocking at different pytest stages, path isolation,
state restoration and report handling. Ordinary pytest never enters a historical
Git context and never requires unavailable historical objects; the explicit
generator replay is a separate maintenance command
([source-contexts.md](source-contexts.md)). For repeatable runs, disable
automatic loading of third-party pytest plugins with
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`; on Windows, set the variable using your
shell's syntax.

See [development.md](../development.md) for environment setup and
[final-validation.md](final-validation.md) for the full procedure.
