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

The benchmark measures July 1, 2022 minute candles with June 30 for warmup.
It prints actual counts and versions, separates loading from computation,
and compares the first call, recomputation after resetting LTI's result
cache, and a call that can reuse the cached result. Use a fresh directory
and restart the kernel for a cold benchmark. The `annual` profile is an
explicit opt-in for one-second candles over 2021 plus a preceding warmup day.
Expect substantially higher network, storage and memory usage for that
profile.

The [showcase guide](showcase.md) describes the chart inputs and the separate
developer workflow for snapshot replay.
