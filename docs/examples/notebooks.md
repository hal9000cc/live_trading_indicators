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

The examples and the showcase create their own data directory under the working
directory, and historical requests can reuse its SQLite database on a rerun. The
examples download the same dated ZIP and query the latest minutes again.
Timestamps and the gallery display windows are in UTC. The benchmark uses the
standard LTI configuration and the user's regular quotation database instead of
its own folder.

The benchmark is a simple demonstration: it is prepared for a full year of
Binance spot ETHUSDT one-second candles (2021, an expected grid of 31,536,000
bars) and calculates the whole dynamic indicator catalogue with library defaults
(only the parameters the API requires are passed, and they are printed). That
annual run is performed **by the user on their own host**; the committed notebook
carries no outputs, so this repository claims no annual measurement. It reports
actual output bar counts and timeframes per row; `OHLCVM` and `VolumeClusters`
aggregate a `1m` lower timeframe, so they run in a separate honest `1h` group
with their real defaults and actual input counts. Each result is released before
the next calculation using `del`, `Indicators.reset()` and `gc.collect()`, and
inputs are preloaded outside the calculation timers. A hardware line reports the
CPU model, RAM type and storage type on a best-effort basis without guessing
physical details of a virtual machine.

The [benchmark guide](../testing/demo-benchmark.md) describes how to run it with
your existing LTI database. The annual profile requires much more network,
storage and memory; memory release between rows does not guarantee that the
heaviest individual indicator will fit. Restored source gaps can still leave
missing volume values that some indicators reject. Such failures are reported
rather than counted as successful measurements.

The [showcase guide](showcase.md) describes the chart inputs and display windows.
