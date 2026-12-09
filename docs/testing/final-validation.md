# Full offline validation

Run commands from the root of a clean Git checkout with
[test dependencies](../development.md) installed. After setup, the ordinary
suite uses neither public APIs nor the personal quotation cache.

## Small runs

For a quick scenario check of the current API:

```sh
python -m pytest tests/scenarios/test_small_path.py -q
```

This opens a second pool in the same process with a registered local source.
It is a useful scenario check, but does not establish SQLite readability
after the writer process exits.

### SQLite across processes

Before a long run, and after changing the relevant path, exercise a small
end-to-end profile using the same process boundaries and working paths as
the larger run. For an offline check, use this procedure:

1. Select an interpreter with [test dependencies](../development.md), a checkout
   and a new run directory. Separate retained data and reports from temporary
   runtime files. Set a new SQLite database path, separate configuration/log/cache
   paths, a source ID, symbol, timeframe and a small UTC range of complete closed
   days. Do not use the personal quotation database. Prepare an independent
   table of expected `time/open/high/low/close/volume`: fixed timestamps and
   explicit values, not results calculated by LTI.
2. Start a real writer. Register a local source only in that process, returning
   the specified rows at the external source boundary. Call public
   `Indicators(...)` and `OHLCV(symbol, timeframe)` with the selected database;
   LTI performs processing, aggregation and storage. Check all six fields
   against expectations and confirm the expected daily records in SQLite.
   Block network transport externally for the entire process tree, including
   children, and retain a negative network probe.
3. Wait for the writer and its parent/manager, if present, to exit. Record exit
   codes and confirm no members of their sessions remain. After database closure,
   record its resolved path, file identity (device/inode where available)
   and SHA-256.
4. Start a new offline reader process that neither imports nor registers the
   source adapter and does not reuse the writer's pool. Open the same file with
   `sqlite3` using URI `mode=ro` and `PRAGMA query_only=ON`. Require `ok` from
   `PRAGMA integrity_check` and rejection of writes. Independently of LTI's
   loader, decode all six `quotes` columns according to `compression_type`.
   Compare `source/symbol/timeframe/day` keys, order, types, row counts and exact
   values with the original table. `raw_probe` in `tests/core/test_cache_utc.py`
   illustrates this SQL-reading boundary; that test is not a standalone
   process runner.
5. Wait for the reader and its parent to exit and confirm session termination.
   Compare the same database's identity and SHA-256 before and after reading.
   Retain commands, cwd, relevant environment settings, versions, actual import
   paths, source revision/blobs, process IDs and identities, start/exit order,
   stdout/stderr, expected/read rows, a file inventory and hashes.
6. After all processes have exited, remove only that run's temporary runtime.
   Preserve the original database, inputs, logs and results. In another new
   process, reread all six fields and recheck integrity, identity and SHA-256
   after cleanup. An error, remaining process, network request or data mismatch
   fails the profile.

The repository does not ship a standalone runner for this procedure. An
operator-provided runner must explicitly accept the selected Python, checkout
and run directory and retain the observations above. A successful runner label
alone does not replace these checks. A small profile is not a full baseline
and does not authorize new collection or a long run.

### Historical generator

The historical generator has a separate process profile:

```sh
python -m pytest tests/testdata -q -p no:cacheprovider --junitxml=.pytest_cache/producer-smoke.xml
python tools/testing/check_offline_run.py .pytest_cache/producer-smoke.xml --profile producer-smoke
```

This actually executes the generator in its historical Git context and checks
the current runtime. It requires the local Git objects described in
[source-contexts.md](source-contexts.md). It replaces neither the cross-process
SQLite check above nor the full suite. Collection without execution is not
a substitute either.

## Full suite

In a POSIX shell, retain both exit statuses:

```sh
pytest_status=0
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q --junitxml=.pytest_cache/offline-report.xml || pytest_status=$?
report_status=0
python tools/testing/check_offline_run.py .pytest_cache/offline-report.xml || report_status=$?
test "$pytest_status" -eq 0 && test "$report_status" -eq 0
```

In another shell, run both commands and check both exit codes.
Use `python -m tox` for the supported CPython matrix. A missing interpreter
or pytest error does not count as a successful check.

## Report validation

`tools/testing/check_offline_run.py` performs a fresh collection with the same
Python from its own checkout. It checks every JUnit identity, required group,
uniqueness, XML counter and actual marker. Partial reports, unknown or duplicate
IDs, failures/errors and unexpected skips/xfails are rejected. Standard network
and benchmark exclusions are allowed only under the ordinary suite's actual
markers and rules.

Empty original pointer files are tracked in the
[test location map](test-migration-map.md).

## Historical generator

Original generator checks are routed through
`tests/infrastructure/producer_routing.py`. Each pytest session runs the
historical generator and current runtime checks. Each original test result
is linked to its actual execution in the child context.

A `REPORT.xml.producer.json` sidecar is saved beside JUnit; raw child reports
and logs are in the separate directory it identifies. Retain the XML,
sidecar and directory together. The checker validates their linkage,
source files, interpreter, imports, exit codes and temporary context shutdown.
Do not edit the checkout or create commits during a run: the parent-state
check rejects concurrent changes.

## Reproducibility

Retain the source revision, Python and dependency versions, exact commands,
stdout/stderr, exit codes and reports. Running tests must not modify reference
manifests or arrays. Python isolation and its limits are described in
[test-environment.md](test-environment.md).

A successful offline suite does not establish real exchange availability:
[network checks](network-tests.md) run separately on the release candidate.
