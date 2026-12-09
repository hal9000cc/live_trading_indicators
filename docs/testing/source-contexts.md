# Checking the generator in its original Git context

Reference data has its own preparation history. This suite checks the historical
generator in its original environment separately from public scenarios on the
current `src`. A successful historical generator run does not by itself establish
correctness of the current indicators.

## Requirements

A Git checkout, test dependencies and the local historical Git objects pinned
in `tests/source_contexts/` are required. A shallow clone or source archive may
not contain them. The runner does not fetch objects: a missing object produces
an explicit error. The library installed from a wheel does not need these objects.

Keep the working checkout clean. Do not edit files or create commits while the
check is running: the runner verifies the parent repository's state.

## Commands

```sh
python -B tests/source_contexts/run_contexts.py --runtime-ref HEAD
python -B tests/source_contexts/run_contexts.py --runtime-ref HEAD --reverse
```

`--runtime-ref` is required and resolved once. `--reverse` changes the order of
contexts to check their independence. Optional `--report-dir` sets an external
parent directory for reports; each invocation creates a new unique subdirectory.
Without it, the system temporary directory is used. The final `report.json`
path is printed to the console.

## Coverage

The historical context runs the original generator tests with their original
`src`. Completeness is checked against an independent list of producer IDs.
The current context uses the selected runtime revision and independent public
API checks. The report retains separate outcomes, source files, interpreter,
imports, logs and exit codes for both contexts.

Temporary Git repositories, caches and configuration are isolated from the
working checkout. Network access is blocked. After execution, the parent
repository is checked for changes and temporary fixtures for removal;
results remain in the report directory. An old XML is not reused as a new result.

In the [full pytest run](final-validation.md), original producer tests are
routed through the same check. JUnit is linked to a sidecar and raw child
reports; keep them together.
