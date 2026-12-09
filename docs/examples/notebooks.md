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

The benchmark is a demonstration: it is prepared for a full year of Binance spot
ETHUSDT one-second candles (2021, an expected grid of 31 536 000 bars) and calculates
the whole dynamic indicator catalogue with library defaults (only the arguments the API
requires are passed). That annual profile is executed **by the user on their own host**;
the committed notebook carries no outputs, so this repository claims no annual
measurement, and the `small` profile (two one-second days plus the 1h group) is a
separate verification run whose real executed artifact is kept outside this file.
It prints the real published candles separately from the bars restored for source gaps:
LTI stores one slot per grid second with NaN prices where no candle was published, so
stored slots, real candles, restored placeholders and any gap that remains after restore
stay four different numbers, and the observed gap is reported apart from the configured
source policy. It adds a signed 1h group for `OHLCVM` and `VolumeClusters` (their `1m`
lower timeframe is not defined on a `1s` output) with its own real input and output
counts, and frees each indicator between calculations on a single reused pool
(`del`, `Indicators.reset()`, `gc.collect()`), proving release with weak references:
each row probes its live cache owners after cleanup, the kernel namespace is audited
for retained arrays, and preparation is timed apart from calculation (the OHLCV
baseline row measures the real cold SQLite load, dependency timeframes are preloaded
before the timer, and each row prints its effective parameter values). A Hardware block
at the top reports the autodetected CPU model, the storage *type only* and the DDR type
of the RAM — never the installed RAM capacity — using only the standard library and
optional OS sources; a virtual or paravirtual disk, a detected hypervisor, or the
absence of any virtualization probe is reported as `virtual`/`unknown` rather than as a
physical SSD. During the real execution the notebook also emits compact
machine-readable `LTI_BENCH`/`LTI_INPUT`/`LTI_ROW`/`LTI_SUMMARY` event lines used by
the independent verifier ([verify the demo benchmark](../testing/demo-benchmark.md)).
Restart the kernel and use a fresh directory for a cold run; the SQLite database is
reused on a rerun. A `small` profile runs the identical lifecycle across the catalogue
for verification only and does not replace the annual outputs. The annual profile needs
substantially more network, storage and memory; the peak is set by the heaviest single
indicator, not the whole catalogue.

The [showcase guide](showcase.md) describes the chart inputs and the separate
developer workflow for snapshot replay.
