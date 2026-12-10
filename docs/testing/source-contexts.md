# Historical generator replay (maintenance command)

Reference data has its own preparation history. This maintenance procedure
re-runs the historical generator inside its original Git context, separately
from the ordinary suite that verifies the current `src`. A successful replay
does not by itself establish correctness of the current indicators, and the
ordinary suite neither runs it nor depends on it.

## When to run

Only as an explicit command after corpus or preparation changes, or when the
preparation history itself must be re-audited. Default `pytest`, `tox` and the
offline report checker never invoke the runner, never register it as a plugin
and never require its historical Git objects.

## Requirements

A Git checkout that contains the pinned historical commits (they are ancestors
of the development history; a shallow clone or source archive may omit them)
and the test dependencies. The runner does not fetch objects: a missing object
is an explicit error naming the commit. Replacement inputs are provided
explicitly per invocation; nothing is resolved implicitly.

Keep the working checkout clean. Do not edit files or create commits while the
check is running: the runner verifies the parent repository's state.

## Commands

```sh
python -B tests/source_contexts/run_contexts.py --runtime-ref HEAD
python -B tests/source_contexts/run_contexts.py --runtime-ref HEAD --reverse
```

`--runtime-ref` is required and resolved once against local objects.
`--reverse` changes the order of contexts to check their independence.
Optional `--pin producer=FULL_SHA` (repeatable for `producer`, `processing`
and `legacy`) explicitly replaces a declared historical input; it is meant for
auditing other snapshots, not for the standard replay. Optional `--report-dir`
sets an external parent directory for reports; each invocation creates a new
unique subdirectory. Without it, the system temporary directory is used. The
final `report.json` path is printed to the console.

## Coverage

The historical context runs the original generator tests with their original
`src`. Completeness is checked against an independent list of producer IDs
retained in `tests/source_contexts/producer_nodes.json`. The current context
uses the selected runtime revision and independent public API checks. The
report retains separate outcomes, declared pins, source files, interpreter,
imports, logs and exit codes for both contexts.

Temporary Git repositories, caches and configuration are isolated from the
working checkout. Network access is blocked. After execution, the parent
repository is checked for changes and temporary fixtures for removal;
results remain in the report directory. An old report is not reused as a new
result.

The runner's public API (`tests/source_contexts/context.py`) is also exercised
offline by ordinary tests in this directory on disposable synthetic
repositories, so the runner logic itself is covered without any historical
objects.

See [development.md](../development.md) for setup and
[final-validation.md](final-validation.md) for the ordinary offline suite.
