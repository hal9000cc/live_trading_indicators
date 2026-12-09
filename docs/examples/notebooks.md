# Published Jupyter notebooks

Download one file from the links below. In an existing Jupyter environment
with Python 3.11 or newer, run its install command in the environment used by
the standard Python kernel. Open the downloaded file and choose
**Restart & Run All**. The examples and gallery request bounded public market
data over HTTPS without credentials; the benchmark defaults to a full year.
Internet access to the named sources is required.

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
It reports actual published candles and restored gaps separately. `OHLCVM` and
`VolumeClusters` run in a separate `1h` group with their default `1m` inputs and
honest input/output counts. Nine indicators require explicit parameters, printed
in the table; all others use API defaults. Each result is released before the
next calculation using `del`, `Indicators.reset()` and `gc.collect()`. SQLite is
retained and preloaded outside the next calculation timer. Cached lookup timings
are labelled separately. The Hardware block reports the CPU model, storage type
and RAM type when available, without reporting installed RAM capacity or guessing
physical details in a virtual machine.

For a bounded verification run, select `profile = "small"` in a separate copy.
The [small-output checker](../testing/demo-benchmark.md) accepts saved wheel and
editable executions of the whole catalogue. The annual profile requires much
more network, storage and memory; memory reuse between rows does not guarantee
that the heaviest individual indicator will fit. Restored source gaps can still
leave missing volume values that some indicators reject. Such failures are
reported rather than counted as successful measurements.

The [showcase guide](showcase.md) describes the chart inputs and display windows.
