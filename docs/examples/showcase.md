# Indicator showcase

Download [examples_show.ipynb](../../examples_show.ipynb) and open it in a
standard Python 3.11+ Jupyter kernel. Install the existing `plotting` extra in
the kernel's environment.

```sh
python -m pip install "live_trading_indicators[plotting]"
```

Choose **Restart & Run All**. The notebook reads public Binance USD-M Futures
BTCUSDT klines over HTTPS. It needs internet access to `fapi.binance.com` and
uses public requests without credentials. It creates `lti-gallery-data/` in
the working directory.

Every example calls the public LTI calculation and prints its UTC window,
timeframe and effective parameters above the chart. The main hourly window is
July 1 through July 5, 2022 inclusive. The calculation uses June 25 through
July 10 inclusive for warmup and for shifted or confirmed series. Pivot Points
use daily candles, OHLCVM and Volume Clusters use one-minute inputs,
and the separate Range Bars OHLCV chart uses July 4 minute candles in bar
order. Volume Clusters displays July 2 so individual hourly columns and bins
remain readable.

See [Published Jupyter notebooks](notebooks.md) for all three notebooks.

## Internal snapshot replay for developers

The replay command generates `executed.ipynb` inside the run directory. That
artifact imports a checkout module and requires the isolated replay launcher.
Publish the executed standalone `examples_show.ipynb` from its own Jupyter run.

### Environment

Run the commands from the repository root on Linux with the persistent Jupyter stand created by TASK-057. Do not
create temporary virtual environments or reinstall Jupyter for a replay. The launcher uses an isolated fresh kernel
and Linux process identities to verify shutdown, imports LTI from the checkout `src/`, and points all caches at the
output directory, so the personal `~/.lti` and the stand quotation database are never written.

```sh
set -eu
stand=/home/t3agent/.local/share/live-trading-indicators/jupyter
work=$(mktemp -d "$stand/runs/showcase-XXXXXXXX")
showcase_python="$stand/venv/bin/python"   # Python 3.14, kernelspecs and installed LTI, see environment.json
```

Use `python -B` as shown to avoid writing bytecode. The `lti.__file__` import path is asserted against the checkout
on every run; `LTI_STAND_ROOT` may override the stand location used for the hardware description.

### Small replay profile

The synthetic fixture covers OHLCV, MACD, VolumeClusters and Range Bars. Keep small results in a directory of
their own separate from market replay results.

```sh
"$showcase_python" -B -m tools.examples.showcase make-small --output "$work/small.json"
"$showcase_python" -B -m tools.examples.showcase run \
    --profile small --snapshot "$work/small.json" --output "$work/small"
for stage in read-db observe seal cleanup; do
    "$showcase_python" -B -m tools.examples.showcase "$stage" \
        --snapshot "$work/small.json" --output "$work/small"   # cleanup needs no snapshot
done
```

Both profiles use nbclient with a new ipykernel, public LTI calculations and plot calls, SQLite, and the same
notebook/PNG readback. The post-exit reader checks SQLite integrity and decodes the six fields independently with
network blocked and a query-only connection that must refuse writes. The observer makes a new public LTI pool over
that same database and fails if any source fetch is attempted. `cleanup` removes only the known kernel connection file of that stopped attempt and records `cleanup.json`.
Other runtime files and directories, including unknown nested files, are retained because their ownership
and contents cannot be inferred safely. It refuses unrecognized attempts, symlinks and live process identities.
The launcher holds `stand.lock` and passes its descriptor to the producer for the writer lifetime; cleanup
uses the same lock. It never deletes a database,
quote, snapshot, archive or result.

### Market replay

The historical market replay uses Binance public USD-M Futures BTCUSDT minute klines for June 25 through July 10, 2022
inclusive. The snapshot aggregates each complete consecutive hour by first open, maximum high, minimum low, last
close and summed volume. The full profile also derives daily candles for PivotPoints. The main display is July 1
through July 5 inclusive, with July 2 for VolumeClusters and July 4 for Range Bars. The additional earlier data
warms up period-based indicators.

Use the retained snapshot for exact inputs; verify its SHA-256 and the provenance archive digests before reuse so
no download is necessary. To reconstruct it from the archive, acquire the two bounded monthly ZIP files with their
exchange-provided SHA-256 checksums. The snapshot records the URLs, digests and extraction policy.

```sh
"$showcase_python" -B -m tools.examples.showcase acquire-binance \
    --output "$work/market.json" --archives "$work/archives" --archive-host s3
"$showcase_python" -B -m tools.examples.showcase run \
    --profile full --snapshot "$work/market.json" --output "$work/full"
for stage in read-db observe seal cleanup; do
    "$showcase_python" -B -m tools.examples.showcase "$stage" \
        --snapshot "$work/market.json" --output "$work/full"
done
```

Open `full/executed.ipynb` with its saved outputs. `index.json` maps tagged cells to output PNGs, and
`gallery.html` links every PNG from that run’s index and opens without a server.
`contact-*.png` provides an overview; these sheets do not replace opening each chart individually. The index records
checkout HEAD at execution, hashes of the launcher source, and the SHA-256 of the saved notebook. If generated
outputs are committed afterwards, their containing commit can be verified by comparing its notebook and launcher
files with these hashes. Matplotlib and font versions may affect PNG bytes across environments.

Execution HEAD and tree identify the checkout when the kernel ran; committing its generated notebook afterwards
does not rewrite that history. The replay verifier validates each recorded Git identity and requires identical
launcher file hashes and an unchanged library tree. It compares all other showcase metadata and every output PNG.
The Fibonacci chart retains an overview of all eleven levels and adds a price detail panel from the same public
Figure artists. The StochRSI panel leaves space beyond 0 and 100, and Supertrend's middle line has a contrasting
outline. These presentation changes preserve the calculated series.

### Retention

Cleanup refuses a symlink at `cleanup.json` before removing runtime files. It publishes the report by atomic
replacement, so a previous report's inode is never opened for truncation.

Quote databases and inputs are not caches. Nothing in this pipeline may delete, truncate or recreate them: not
cleanup, not an error, timeout or restart, not an environment refresh. After a successful seal retain and register:

- the persistent stand itself (`venv`, kernelspecs, `environment.json`, `data/quotation.db` and raw inputs),
- each run directory with its notebook, PNGs, index, logs, receipts and sealed `cache.sqlite3`,
- the input snapshots and their source archives with checksums.

The registry in `$stand/environment.json` is updated additively under the stand `flock` lock; `$stand/results/`
keeps a self-contained registration file per accepted run. One managed writer may hold any quote database at a
time. Synthetic small runs use their own `cache.sqlite3` and never mix keys with real market data. The main
exchange database is never opened by the showcase pipeline; its path and digest are recorded in the stand registry
so replays can prove it stayed untouched.
