# Published Jupyter notebooks

Download one file from the links below. In an existing Jupyter environment
with Python 3.11 or newer, run its install command in the environment used by
the standard Python kernel. Open the downloaded file and choose
**Restart & Run All**. The examples and gallery request bounded public market
data over HTTPS without credentials; the benchmark defaults to a full year.
Internet access is required when the inputs are absent from the local database.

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
bars) and measures the whole dynamic indicator catalogue. The saved output
shows a full-year run with its actual versions, bar counts and timeframes.
Eight indicators require calculation arguments beyond the symbol and timeframe.
The notebook prints explicit parameters for those eight (EMA, MA, MACD, RSI,
SMA, TEMA, TRIX and VWMA) and for CCI, which uses `period=14` for comparison
across releases. All other entries use API defaults. `OHLCVM` and `VolumeClusters`
aggregate a `1m` lower timeframe, so they run in a separate `1h` group
with their real defaults and actual input counts. Each result is released before
the next calculation using `del`, `Indicators.reset()` and `gc.collect()`, and
inputs are preloaded outside the calculation timers. A hardware line reports the
CPU model, RAM type and storage type on a best-effort basis without guessing
physical details of a virtual machine.

The [benchmark guide](../testing/demo-benchmark.md) describes how to run it with
your existing LTI database. The annual profile needs substantial storage and memory, plus network access
when quotes are missing. Allow enough memory for the heaviest individual indicator. Restored source gaps can still leave
missing volume values that some indicators reject. Such failures are reported
rather than counted as successful measurements.

The [showcase guide](showcase.md) describes the chart inputs and display windows.
