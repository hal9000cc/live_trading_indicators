# Published Jupyter notebooks

Download one file from the links below. In an existing Jupyter environment
with Python 3.11 or newer, run its install command in the environment used by
the standard Python kernel. Open the downloaded file and choose
**Restart & Run All**. Each notebook requests bounded public market data over
HTTPS without credentials. Internet access to the named sources is required.

| Notebook | Install command | Public data |
| --- | --- | --- |
| [Examples](../../examples.ipynb) | `python -m pip install "live_trading_indicators[pandas,ccxt,plotting]"` | Binance spot API and daily ZIP, Bybit spot via CCXT |
| [Indicator showcase](../../examples_show.ipynb) | `python -m pip install "live_trading_indicators[plotting]"` | Binance USD-M Futures BTCUSDT klines |
| [Benchmark](../../benchmarks.ipynb) | `python -m pip install live_trading_indicators` | Binance spot ETHUSDT klines |

Each file creates its own data directory under the working directory.
Historical requests can reuse its SQLite database on a rerun. The examples
download the same dated ZIP and query the latest minutes again. Timestamps
and the gallery display windows are in UTC.

The benchmark is a demonstration: by default it loads a full year of Binance spot
ETHUSDT one-second candles (2021, an expected grid of 31 536 000 bars) and
calculates the whole dynamic indicator catalogue with library defaults (only the
arguments the API requires are passed). It prints the real published candles
separately from the bars restored for source gaps, adds a signed 1h group for
`OHLCVM` and `VolumeClusters` (their `1m` lower timeframe is not defined on a `1s`
output), and frees each indicator between calculations on a single reused pool
(`del`, `Indicators.reset()`, `gc.collect()`), proving release with weak references:
each row probes its live cache owners after cleanup, the kernel namespace is audited
for retained arrays, and preparation is timed apart from calculation (the OHLCV
baseline row measures the real cold SQLite load, and each row prints its effective
parameter values). During the real execution the notebook also emits compact
machine-readable `LTI_BENCH`/`LTI_INPUT`/`LTI_ROW`/`LTI_SUMMARY` event lines used by
the independent verifier ([verify the demo benchmark](../testing/demo-benchmark.md)).
Restart the kernel and use a fresh directory for a cold run; the SQLite database is
reused on a rerun. A `small` profile (two one-second days) runs the identical
lifecycle across the catalogue for verification only and does not replace the
annual outputs. The annual profile needs substantially more network, storage and
memory; the peak is set by the heaviest single indicator, not the whole catalogue.

The [showcase guide](showcase.md) describes the chart inputs and the separate
developer workflow for snapshot replay.
