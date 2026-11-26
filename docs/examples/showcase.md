# Replay the indicator showcase

[Open the executed notebook](../../examples_show.ipynb) to see the current public indicator catalog and a standalone
Range Bars OHLCV chart. Each example prints its selected UTC window, input timeframe, and effective parameters.
The VolumeClusters chart uses a one-day window so the hourly candles, price bins, peak and total volume remain
visible. The Range Bars chart uses one-minute input and shows the output in bar order.

## Environment

Run the commands from the repository root on Linux with Python 3.11 or later. The launcher uses an isolated Jupyter kernel and Linux process
identities to verify shutdown. Place the working directory outside the checkout.

```sh
set -e
work=$(mktemp -d)
python3 -m venv "$work/venv"
showcase_python="$work/venv/bin/python"
"$showcase_python" -m pip install numba lz4 matplotlib nbclient ipykernel matplotlib-inline Pillow
```

The kernel imports LTI directly from this checkout. Jupyter and the image export dependencies are installed only
in the showcase environment. Use `python -B` as shown to avoid writing bytecode to the checkout.

## Small profile

```sh
"$showcase_python" -B -m tools.examples.showcase make-small --output "$work/small.json"
"$showcase_python" -B -m tools.examples.showcase run \
    --profile small --snapshot "$work/small.json" --output "$work/small"
for stage in read-db observe seal; do
    "$showcase_python" -B -m tools.examples.showcase "$stage" \
        --snapshot "$work/small.json" --output "$work/small"
done
```

The synthetic fixture covers OHLCV, MACD, VolumeClusters and Range Bars. Both profiles use nbclient with a new
ipykernel, public LTI calculations and plot calls, SQLite, and the same notebook/PNG readback. The post-exit reader
checks SQLite integrity and decodes the six fields independently. The observer makes a new public LTI pool over
that same database and fails if any source fetch is attempted.

## Market replay

The displayed notebook uses Binance public USD-M Futures BTCUSDT minute klines for June 25 through July 10, 2022
inclusive. The snapshot aggregates each complete consecutive hour by first open, maximum high, minimum low, last
close and summed volume. The full profile also derives daily candles for PivotPoints. The main display is July 1 through July 5 inclusive, with July 2 for VolumeClusters
and July 4 for Range Bars. The additional earlier data warms up period-based indicators.

Use the retained snapshot for exact inputs. To reconstruct it from the archive, acquire the two bounded monthly ZIP
files with their exchange-provided SHA-256 checksums. The snapshot records the URLs, digests and extraction policy.

```sh
"$showcase_python" -B -m tools.examples.showcase acquire-binance \
    --output "$work/market.json" --archives "$work/archives" --archive-host s3
"$showcase_python" -B -m tools.examples.showcase run \
    --profile full --snapshot "$work/market.json" --output "$work/full"
for stage in read-db observe seal; do
    "$showcase_python" -B -m tools.examples.showcase "$stage" \
        --snapshot "$work/market.json" --output "$work/full"
done
```

Open `full/executed.ipynb` with its saved outputs. `index.json` maps tagged cells to output PNGs, and
`contact-*.png` provides an overview. The index records checkout HEAD at execution, hashes of the launcher source,
and the SHA-256 of the saved notebook. If generated outputs are committed afterwards, their containing commit can
be verified by comparing its notebook and launcher files with these hashes. Matplotlib and font versions may
affect PNG bytes across environments.

Execution HEAD and tree identify the checkout when the kernel ran; committing its generated notebook afterwards
does not rewrite that history. The replay verifier validates each recorded Git identity and requires identical
launcher file hashes and an unchanged library tree. It compares all other showcase metadata and every output PNG.
The Fibonacci chart retains an overview of all eleven levels and adds a price detail panel from the same public
Figure artists. The StochRSI panel leaves space beyond 0 and 100, and Supertrend's middle line has a contrasting
outline. These presentation changes preserve the calculated series.

Retain the outputs, snapshot, logs, index and receipts you need. After a successful seal, remove the working
directory and its private cache, kernel configuration, and environment.
