# Persistent Jupyter environment for developers

This optional developer guide describes a persistent environment. Published notebooks
also run in ordinary Jupyter; start with the [notebook guide](notebooks.md).

The environment keeps JupyterLab, an installed
`live_trading_indicators`, project kernelspecs and the quotation database between tasks. The database is
created once and stays in the stand directory; the next launch opens the same file and reuses the
confirmations it already holds. The tool has no backup,
restore, archive or recovery commands: SQLite transactions are the only durability mechanism, and the
files that earlier revisions left on disk stay where they are. Installation is a separate preparation
stage, the readiness command never installs anything, and no pytest fixtures or CI jobs are involved.

Machine used for the recorded runs of 2026-11-28: a KVM virtual machine with 16 allocated vCPU
(AMD Ryzen Threadripper 3970X) and about 33.6 GB of virtual RAM on Ubuntu 26.04.1 LTS with
Python 3.14.4. The host's physical disk model is not exposed to the guest and is not claimed. Re-read
the real configuration with `environment hardware` before every measurement run.

## Layout

Root `/home/t3agent/.local/share/live-trading-indicators/jupyter/`:

| Path | Contents |
| --- | --- |
| `venv/bin/python` | Persistent interpreter for JupyterLab and both kernels |
| `wheels/` | Non-editable LTI wheel of a recorded commit, with `provenance.json` |
| `jupyter-data/kernels/lti-notebooks` | Project kernelspec for `benchmarks.ipynb` and `examples.ipynb` |
| `jupyter-data/kernels/lti-showcase` | Project kernelspec for `examples_show.ipynb`; same venv |
| `jupyter-config/jupyter_server_config.py` | Loopback binding, token authentication, no browser |
| `home/.lti/config.json` | Stand LTI configuration: database, sources, cache and logs |
| `environment.json` | Registry: readiness, paths, interpreter, kernelspecs, versions, database identity |
| `requirements-lock.txt` | `pip freeze` of the stand; `tools/notebooks/requirements.in` is the input |
| `data/quotation.db` | Main quotation database; created once, then reused as it is |
| `data/raw`, `data/sources`, `data/timeframe_data` | Retained raw inputs and LTI folders |
| `results`, `logs`, `inventory` | User results, LTI logs, read-only inventory receipts |
| `runs/<name>` | One log/receipt set per run; only `runs/<name>/.runtime` is transient |

Directories that older revisions used (for example `data/backups`, `data/control`, `data/snapshots`)
may still hold historical files. They belong to the user, are never read as a readiness condition and
are never removed, replaced or migrated by this tool. Neither kernelspec is written into the global
Jupyter directory, so an existing `python3` kernelspec stays as it was.

## Preparation (installation stage)

Run from the repository root. Pick the interpreter explicitly; `python` is not on `PATH` here.

```sh
stand=/home/t3agent/.local/share/live-trading-indicators/jupyter
root_python=/home/t3agent/.t3/projects/live_trading_indicators/.venv/bin/python

"$root_python" -B -m tools.notebooks.environment setup \
    --root "$stand" --checkout "$PWD" --source-ref cc730ad701bed868e84402e4bb684a0ba366ad1f
```

`setup` creates the venv, installs `tools/notebooks/requirements.in`, builds a wheel from the recorded
commit into `wheels/` and installs it non-editable, writes the kernelspecs, the server configuration
and `home/.lti/config.json`, and creates the main database only if the file is truly absent. An existing
healthy environment is reused without reinstalling; `setup` reports missing packages instead of changing
a busy environment quietly, and only `--install-missing` changes it deliberately. No sudo, system package
or personal `~/.lti` setting is modified, and an occupied stand root without a venv is never overwritten.

## Readiness

```sh
stand_python=$stand/venv/bin/python
"$stand_python" -B -m tools.notebooks.environment verify --root "$stand"
"$stand_python" -m pip check
```

`verify` runs with the stand interpreter, imports the installed library from outside the checkout,
checks the kernelspecs, the wheel digest, the directories, the database integrity and the writer lock,
collects the hardware snapshot and writes the simplified registry into `environment.json`. It never
installs or updates a package, never downloads quotations and never changes any database: the database
identity is recorded from a read-only connection. Exit code `0` means ready.

## Open the notebooks

```sh
"$stand_python" -B -m tools.notebooks.environment lab --root "$stand" --checkout "$PWD"
```

The server binds `127.0.0.1` and prints a one-time token URL; the token is not written to any stand
file, the browser does not open by itself and no service is registered for autostart. In the file
browser open:

* `examples_show.ipynb` with the kernel **LTI showcase (isolated)** (`lti-showcase`);
* `benchmarks.ipynb` and `examples.ipynb` with the kernel **LTI notebooks (stand)** (`lti-notebooks`).

Both kernels start the same `$stand/venv/bin/python`. By default they import the installed library, so
the stand also works after the checkout that built it is gone. To verify another revision, pass its
source explicitly per run, for example `smoke --library src --checkout /absolute/checkout`; the kernel
refuses an import from anywhere else and records `lti.__file__` together with the checkout HEAD and
`src` tree. `lab-trial --output DIR` automates the server check without keeping secrets: it requires
the listener to be `127.0.0.1`, an unauthenticated `/api/status` to answer `403`, `/login` to answer
`200`, and the process and the port to be released after `SIGTERM`.

## Quotation database

`data/quotation.db` is the single main database, resolved from the explicit stand configuration. Its
presence means reuse: reading roles open the existing file, and creating or continuing a load into a
database that already exists requires the deliberate `--allow-existing`. Deleting, zeroing, replacing
or recreating an existing database is not part of any command. Ordinary exits, errors and cleanup all
leave the database, its sidecars and the stand directories in place.

One simple exclusive lock (`stand.lock`) serialises managed writers. The manager passes the lock
descriptor to the writer process, so the lock covers the lifetime of the actual writer, including the
case where the manager exits first, and it is released automatically when the last holder dies. A
second managed writer is refused while the first one runs.

Synthetic control data never mixes with real quotations: a synthetic tape targeting the main database
is refused before any writer or database I/O, and controlled abnormal exits may only target a separate
control database under `data/`.

## Small end-to-end control checks

These checks use the real launcher, a real Jupyter kernel, the public LTI API and SQLite; they run
outside pytest and offline after the tape is written. They are repeated whenever a covered path
changes. Keep the run outputs under `runs/`.

```sh
# Kernel smoke: NumPy, Numba, Matplotlib and Indicators(dataframe).OHLCV().plot().
"$stand_python" -B -m tools.notebooks.environment smoke   --root "$stand" --output "$stand/runs/smoke"
"$stand_python" -B -m tools.notebooks.environment inspect --root "$stand" --output "$stand/runs/smoke"

# Deterministic synthetic tape: the literal oracle for the six fields below.
"$stand_python" -B -m tools.notebooks.environment make-tape \
    --output "$stand/runs/tapes/small.json" --table 1m:1 --table 1d:1

# Managed writer into a separate control database, then independent reads after the processes exited.
"$stand_python" -B -m tools.notebooks.environment load \
    --root "$stand" --tape "$stand/runs/tapes/small.json" \
    --database "$stand/data/control/small.db" --output "$stand/runs/small"
"$stand_python" -B -m tools.notebooks.environment read-db \
    --root "$stand" --tape "$stand/runs/tapes/small.json" \
    --database "$stand/data/control/small.db" --output "$stand/runs/small"
"$stand_python" -B -m tools.notebooks.environment observe \
    --root "$stand" --tape "$stand/runs/tapes/small.json" \
    --database "$stand/data/control/small.db" --output "$stand/runs/small"

# Only the transient runtime goes away; the stand, the database and the results remain.
"$stand_python" -B -m tools.notebooks.environment cleanup --root "$stand" --output "$stand/runs/small"
```

`read-db` is adapterless: it blocks the network, opens SQLite read-only, decodes
`time/open/high/low/close/volume` from the stored blobs and compares every value with the tape.
`observe` starts a brand-new kernel whose LTI source refuses any fetch; reading the retained rows
with zero fetches is the reuse proof. Add `--crash-after-days N` to `load` for one controlled abnormal
exit after a confirmed day (on a separate control database only); afterwards `observe --coverage
confirmed` and `read-db` re-read exactly the confirmed days through the ordinary SQLite path.
`--pause-after-days N --pause-seconds S` holds the writer at a confirmed day so the lock lifetime,
including the manager's exit, can be checked with a second `load` attempt.

`cleanup` accepts only an identified run below this stand's `runs/` directory after its recorded
processes have exited. A busy writer lock, a different stand, an unidentified run or runtime symlinks
cause refusal without removing files. Keep tapes separate from the new output directory passed to `load`.

## Boundaries

The stand covers the notebooks shipped with the repository and the reuse of the retained database.
Long market downloads, yearly collections and any backup/restore/recovery workflow are outside this
scope by the user decision of 2026-11-28; historical files on disk remain untouched either way.
