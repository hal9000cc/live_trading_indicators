# live_trading_indicators
[![PyPI version](https://badge.fury.io/py/live-trading-indicators.svg)](https://badge.fury.io/py/live-trading-indicators)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![CodeQL](https://github.com/hal9000cc/live_trading_indicators/actions/workflows/codeql.yml/badge.svg)](https://github.com/hal9000cc/live_trading_indicators/actions/workflows/codeql.yml)
[![PyPI pyversions](https://img.shields.io/pypi/pyversions/live_trading_indicators.svg)](https://pypi.python.org/pypi/live_trading_indicators/)

A package for obtaining quotation data from various sources and saving them to a database. Quotes can be quickly extracted and used for calculations and forecasts. It is possible to receive and process data in real time. There are a significant number of ready-to-use indicators.
The integrity of the data stored in the database is carefully monitored.

Browse the [chart gallery notebook](https://github.com/hal9000cc/live_trading_indicators/blob/main/examples_show.ipynb)
to see each built-in indicator plotted on BTCUSDT data, plus a Range Bars example.

Performance is one of the library's strengths. A historical benchmark with LTI 0.7.5
loaded **31,536,000 one-second bars** from prepared local data in about **1.91 seconds**.
This is a recorded result, not a timing guarantee for the current version or a fresh download.
The [benchmark notebook](https://github.com/hal9000cc/live_trading_indicators/blob/main/benchmarks.ipynb) reports the actual input size and
environment for each new run.

The [demonstration benchmark](https://github.com/hal9000cc/live_trading_indicators/blob/main/benchmarks.ipynb)
includes a saved full-year run on Binance spot ETHUSDT (2021 UTC, an expected
grid of 31,536,000 one-second bars). It measures the entire dynamic indicator
catalogue and releases each result before the next calculation. Eight indicators
require calculation arguments beyond the symbol and timeframe. The benchmark
passes explicit arguments to those eight (EMA, MA, MACD, RSI, SMA, TEMA, TRIX and
VWMA) and to CCI, whose period is fixed at 14 for comparison across releases.
All other entries use API defaults. A rerun uses the standard LTI configuration
and your regular quotation database.

To calculate indicators, you can also use the Pandas Data Frame as a data source.

The current version allows you to receive exchange data from:
- **Binance** (**spot**, **futures USD-M**, **futures COIN-M**).
- Many different exchanges via **CCXT** ([CryptoCurrency eXchange Trading Library](https://github.com/ccxt/ccxt#readme))

The data can be obtained as NumPy arrays and pandas DataFrames.

Quotes obtained from online sources are stored in the SQLite database set by the
[quotation_database](#quotation_database) setting; that database is the only persistent quotation cache.
Other library data (logs, custom sources) is kept by default in the *.lti* folder of the user's home
directory. When a requested day is not in the database, the library follows its normal source rules:
it requests the missing days from the online source and saves complete closed days back to the database.
Old per-day block files (`*.ltc`) are neither searched for, read, nor written any more; files already
present on disk are left untouched and may be removed by the user.

## What’s new in 2.1.0

- **[Indicator catalog](#reading-the-indicator-catalog).** Use `lti.metadata()` to explore all
  built-in indicators or `lti.metadata(name)` to see one indicator’s signature and possible outputs.
  After a calculation, `out.series_names()` lists the numeric series in the result.
- **Settings forms.** The catalog provides defaults, limits, and constraints across parameters.
  Apply defaults before evaluating `when`. Request `include_descriptions=True` for tooltips
  and `include_suggestions=True` for suggested RSI and MACD periods. These periods remain required.
- **[Asymmetric Bollinger Bands](#plotting-indicators-charts).** Set `deviation_up` and
  `deviation_down` independently. An omitted multiplier inherits `deviation`.
- **[Moving average initialization](#types-of-move-average).** Choose `ma_type='emaw'` or
  `'mmaw'` to compute the initial average one observation at a time.
- **CCI default.** You can now omit `period` to use 20 bars. In 2.0.0, `period` was required.
- **Simplified CCXT history bounds.** Generic [`history_bounds()`](#finding-the-available-history)
  uses normalized CCXT candles. Each CCXT strategy counts market discovery, pages and retries
  that enter `exchange.fetch`. The base limit is 16 calls, with a larger limit for full-range
  binary searches. Redirects inside one fetch can increase the number of HTTP sends. Direct
  Bybit Spot ties the empty full-prefix proof to the effective request and verifies the right
  edge separately. Ordinary loading revokes a disproved in-memory start as soon as it accepts
  an earlier valid candle from the same series, before filling any missing prefix.
  Bitget Classic Mix follows CCXT's
  product selection. KuCoin UTA checks delivery futures and detects when the ordinary market ID
  overrides a requested mark, index or premium-index series.
- **Package metadata.** The package declares `MIT` using SPDX and includes the license file.
  PyPI links to notebooks and guides now point directly to GitHub.
- **Breaking changes since 2.0.0**
  - **LTI expects CCXT candles in UTC.** Remove `timeZone` and `defaultTimeZone` from `exchange_params`,
    including explicit zero values. Use the LTI arguments for the instrument, timeframe, and
    date range. Reserved exchange fields raise `LTIExceptionBadParameterValue` even on cached reads.
  - [OBV](#obv-renamed-output-series) renames the series and drawing field from `OBV` to `obv` without an alias.
  - [MA and Awesome](#ma-and-awesome-result-names) change `out.name` and chart titles from `SMA` to `MA`
    and from `awesome` to `Awesome`. The oscillator panel also reads `Awesome`.
  - `BollingerBands` adds `deviation_up` and `deviation_down` to `out.parameters` and chart subtitles.
  - Awesome requires `period_fast < period_slow`.
  - MACD and VolumeOsc require `period_short < period_long`.
  - ParabolicSAR requires `start <= maximum`.
  - `SMA.period` and `bars_on_bins` for OHLCVM and VolumeClusters must be at least 1.

## What’s new in 2.0.0

- **New indicators.** Added `AC`, `BBTrend`, `BBW`, `CHOP`, `CMF`,
  `DonchianChannels`, `HV`, `MOM`, `PPO`, `StdDev`, `StochRSI`, `UO`, and `WMA`.
  [`FibonacciRetracement`](#fibonacci-retracement) draws levels from the last two
  confirmed ZigZag pivots. `PivotPoints` calculates traditional support and
  resistance levels from the previous closed pivot candle.
- **[Range Bars](#range-bars).** Build price-range bars from closed candles
  with `Indicators.range_bars()`, calculate indicators over those bars, and plot
  them in formation order. Use `available_at` to select bars by when their values
  became available.
- **Charting.** Results expose [drawing metadata](#reading-drawing-metadata)
  through `drawing_metadata()` for use in custom renderers. `VolumeClusters`
  charts align columns to candle intervals and share a linear scale for volume
  per price bin.
- **Indicator API changes.** In `Supertrend`, replace `multipler` with
  `multiplier` and `sumpertrend_mid` with `supertrend_mid`. `ADX` now uses `smooth`
  for its final smoothing window and defaults it to `period`.
- **pandas input.** `Indicators(DataFrame)` copies the input before gap restoration.
  The table sets the working period. Apply date filters in individual OHLCV or
  indicator calls. The constructor rejects explicit date bounds and
  `with_incomplete_bar=True` for a DataFrame source.
- **Market data.** Use [`history_bounds()`](#finding-the-available-history) to
  query the confirmed first and last candle opening times and
  [`exc.details`](#ohlcv-error-details) to diagnose OHLCV request failures.
- **Python requirement.** Python 3.11 or newer is required.

## Earlier releases
### 1.0.1
- New timeframes: 1w, 1M, 3M, 1Y
- New indicator: VolumeOsc (Volume Oscillator)
- Dropped Python 3.7, 3.8 support; added Python 3.11, 3.12, 3.13, 3.14
- Migration to pyproject.toml
- Fixed ZigZag indicator last points generation
- Fixed bugs in some indicators in live mode
- Improved network retries for exchanges, added request_retry_delay parameter
- Various other bug fixes

### 0.7.5
- New indicator - Chandelier
- Fix some bugs
### 0.7.4
- New indicator - MFI
- Fix some bugs
- Change some default [settings](#live_trading_indicators-library-settings) during a new installation
### 0.7.3
- The quotation database has been optimized (the conversion may take some time at the first launch)
- Fix some bugs (when ccxt is used for multiple exchanges at the same time)
- New indicator - Williams %R

[previous releases...](https://github.com/hal9000cc/live_trading_indicators/releases)
## Installing
Requires Python 3.11 or newer.

```sh
python -m pip install live_trading_indicators
```
See the [documentation index](https://github.com/hal9000cc/live_trading_indicators/blob/main/docs/README.md) for user guides and development instructions.

## Feedback
- [Discussions](https://github.com/hal9000cc/live_trading_indicators/discussions)
- [Issues](https://github.com/hal9000cc/live_trading_indicators/issues)
## Quick start
### Published Jupyter notebooks

Download an individual notebook, install its listed extras into your Python
3.11+ Jupyter environment, and choose **Restart & Run All** in a standard
Python kernel. The notebooks use public market data. Cached input can be
reused, and missing quotes are requested over HTTPS.

- [Examples](https://github.com/hal9000cc/live_trading_indicators/blob/main/examples.ipynb) uses the `pandas`, `ccxt`, and `plotting` extras.
- [Indicator showcase](https://github.com/hal9000cc/live_trading_indicators/blob/main/examples_show.ipynb) uses the `plotting` extra.
- [Benchmark](https://github.com/hal9000cc/live_trading_indicators/blob/main/benchmarks.ipynb) uses the base package and the standard LTI quotation database and is prepared for a full year of one-second ETHUSDT candles over the whole catalogue.

See [Published Jupyter notebooks](https://github.com/hal9000cc/live_trading_indicators/blob/main/docs/examples/notebooks.md) for exact
installation commands, sources and benchmark methodology.

### Getting quotes (online / cache)
```python
import live_trading_indicators as lti

indicators = lti.Indicators('binance')
ohlcv = indicators.OHLCV('ethusdt', '4h', '2022-07-01', '2022-07-01')
print(ohlcv)
```
###### Result:
```
<OHLCV data> symbol: ethusdt, timeframe: 4h
date: 2022-07-01T00:00 - 2022-07-01T20:00 (length: 6) 
empty bars: count 0 (0.00 %), max consecutive 0
Values: time, open, high, low, close, volume
```

Now *ohlcv* contains quotes in *numpy array* (*ohlcv.time*, *ohlcv.open*, *ohlcv.high*, *ohlcv.low*, *ohlcv.close*, *ohlcv.volume*).

### Finding the available history

```python
pool = lti.Indicators('ccxt.binance', '2024-02-01', '2024-02-29')
bounds = pool.history_bounds('BTC/USDT', '1h')
cached = pool.history_bounds('BTC/USDT', '1h', cache_only=True)
fresh = pool.history_bounds('BTC/USDT', '1h', refresh=True)

local = lti.Indicators('ccxt.binance', '2024-02-01', '2024-02-29', cache_only=True)
# Requires quotes for the requested days in this pool's quotation_database.
bars = local.OHLCV('BTC/USDT', '1h')
```

`history_bounds` uses the constructor's original interval, including the end,
and reports candle opening times as UTC `numpy.datetime64[ms]` values.
With no dates, the interval is the entire history available at the time of
the call. Set `with_incomplete_bar=True` to include an observed current candle.

| Status | Opening times |
| --- | --- |
| `known` | Both proven. They coincide for a single candle. |
| `partial` (cache only) | One proven opening. The other is `None`. |
| `empty` | Both `None`. The entire interval is proven empty. |
| `unknown` | Both `None`. The available evidence is insufficient. |

A verified global start is shared by pools using the same quotation database
and source series. It has no expiration. Use `refresh=True` to check against
the source again. A transport failure still raises, and reliable contradictory
evidence invalidates a saved start. The right edge is checked independently.
The method leaves the OHLCV window and quote rows untouched.

Generic CCXT bounds use normalized `fetch_ohlcv` results and count
`exchange.fetch` calls against the strategy budget. Source errors remain
visible. The same reserved CCXT keys apply to `history_bounds()`, OHLCV,
and indicators, including cache-only reads. Market and price selectors
also follow the rules for the exchange and route.
The capabilities checker reports measurements for its tested control windows,
instrument, timeframe and CCXT version. Review evidence for wider ranges before
updating the table.
See the [proof rules and smoke checks](https://github.com/hal9000cc/live_trading_indicators/blob/main/docs/testing/history-bounds.md).

Use `cache_only=True` at construction to disable exchange access for the entire
pool, including OHLCV, indicators and market metadata. A method-level
`cache_only=True` applies only to that bounds call. Either local setting
conflicts with `refresh=True`. A missing local quotation day raises
`LTIExceptionCacheMiss`. For OHLCV, `exc.details.reason` is `cache_miss`.

Before using `exchange_params`, check the [CCXT quotation cache limits](#ccxt-quotation-cache-limits).
An unsupported override can affect subsequent reads even if you remove it.

Third-party adapters with
`exchange_params` bypass shared quotes because the adapter defines the meaning
of those parameters.

CCXT quotes and history bounds use both the selected canonical symbol and the
exchange's market ID. A local pool can reuse confirmed spellings saved by
earlier calls. If the spelling is unknown locally, load the market in an
online pool before using it offline.

**Migration warning.** Legacy Binance days under `BTC/USDT` are treated as Spot
and days under `BTC/USDT:USDT` as linear perpetual. Version 2.1.0 could store
perpetual candles under `BTC/USDT`. An upgraded database will read those
old candles as Spot because the original route cannot be recovered.
Unresolved old rows keyed by the raw ID `BTCUSDT` remain isolated.
The SQLite upgrade to version 4, revision 2 moves old quote days on access.
Old days without series settings are assigned to the default series. They may
already contain mixed prices because earlier releases did not distinguish those
settings in the cache. Saved rows with a known candle offset remain separate
from the UTC series.

### Export in pandas dataframe

Install the `pandas` extra for DataFrame export and examples that read quotes into pandas:

```sh
python -m pip install "live_trading_indicators[pandas]"
```

```python
dataframe = ohlcv.pandas()
print(dataframe.head())
```
###### Result:
```
                 time     open     high      low    close       volume
0 2022-07-01 00:00:00  1071.02  1117.00  1050.46  1054.52  430646.8720
1 2022-07-01 04:00:00  1054.52  1076.43  1045.41  1066.81  275557.9328
2 2022-07-01 08:00:00  1066.81  1086.44  1033.44  1050.22  252105.5665
3 2022-07-01 12:00:00  1050.21  1074.23  1043.00  1056.86  298465.0695
4 2022-07-01 16:00:00  1056.86  1083.10  1054.82  1067.91  158796.2248
```
### Example of getting indicator data from Bybit quotes via ccxt (online / cache)

Install both extras to use the CCXT source and export the result to pandas:

```sh
python -m pip install "live_trading_indicators[ccxt,pandas]"
```

```python
import live_trading_indicators as lti

indicators = lti.Indicators('ccxt.bybit', '2022-07-01', '2022-07-03')
macd = indicators.MACD('ETH/USDT', '1h', period_short=15, period_long=26, period_signal=9)
print(macd[40:].pandas().head())
```
###### Result:
```
                 time      macd    signal      hist
0 2022-07-02 16:00:00 -1.675175 -3.528668  1.853494
1 2022-07-02 17:00:00 -0.996305 -3.138538  2.142233
2 2022-07-02 18:00:00 -0.081098 -2.628004  2.546906
3 2022-07-02 19:00:00  0.449288 -2.075404  2.524692
4 2022-07-02 20:00:00  0.795904 -1.491009  2.286914
```
### Example of getting indicator data from Pandas quotes
```python
from io import BytesIO
from urllib.request import urlopen

import pandas as pd
import live_trading_indicators as lti

url = (
    "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/"
    "data/spot/daily/klines/ETHUSDT/1m/"
    "ETHUSDT-1m-2022-08-15.zip"
)
with urlopen(url, timeout=30) as response:
    payload = response.read(2_000_001)
if len(payload) > 2_000_000:
    raise ValueError("The daily Binance archive exceeds 2 MB")

columns = ["time", "open", "high", "low", "close", "volume"]
frame = pd.read_csv(BytesIO(payload), compression="zip", header=None, usecols=range(6), names=columns)
frame["time"] = pd.to_datetime(frame["time"], unit="ms", utc=True).dt.tz_localize(None)
indicators = lti.Indicators(frame, symbol="ETH/USDT")
macd = indicators.MACD(period_short=15, period_long=26, period_signal=9)
print(macd[40:].pandas().head())
```
###### Result:
```
                 time      macd    signal      hist
0 2022-08-15 00:40:00  3.403958  2.320975  1.082984
1 2022-08-15 00:41:00  3.540428  2.643593  0.896835
2 2022-08-15 00:42:00  3.594786  2.930063  0.664722
3 2022-08-15 00:43:00  3.684476  3.170449  0.514027
4 2022-08-15 00:44:00  3.763257  3.354183  0.409074
```
### Plotting indicators charts
Install the `plotting` extra to use the Matplotlib charts:

```sh
python -m pip install "live_trading_indicators[plotting]"
```

There are two methods for plotting: plot() and show(). plot() returns the drawn figure, show() returns None. For a Jupyter notebook, use show(), since plot() can display a figure twice.
```python
indicators = lti.Indicators('binance', '2022-07-01', '2022-07-15')
bb = indicators.BollingerBands('btcusdt', '4h', '2022-07-05', '2022-07-15', period=14)
bb.show()
```
###### Result:
![live_trading_indicators library example chart: Bollinger bands for BTCUSDT timeframe 4h](https://raw.githubusercontent.com/hal9000cc/live_trading_indicators/main/images/bb_show_example.png "live_trading_indicators library example chart: Bollinger bands for BTCUSDT timeframe 4h")
The band deviations are independent: `deviation_up` multiplies the standard deviation above the middle
line and `deviation_down` below it. Each omitted side inherits the general `deviation`, so a call with
`deviation=2` alone still draws the classic symmetric bands, and each explicit side multiplier must be
a finite positive number.

```python
bb = indicators.BollingerBands('btcusdt', '4h', '2022-07-05', '2022-07-15', period=14,
                               deviation=2, deviation_up=2.5, deviation_down=1.5)
```

You can find other examples of charts in the [indicator showcase](https://github.com/hal9000cc/live_trading_indicators/blob/main/examples_show.ipynb).

`VolumeClusters` plots the volume distribution estimated from lower-timeframe OHLCV.
Each column spans the actual bar interval, including calendar bars. Candles and
the highest-volume bin price (`mv_price`) are centered in each column, with the
original candle volumes on the lower panel. The **Volume per price bin** scale
is linear and shared by all visible columns. Zero-volume bins use the bottom
color, with a single zero tick when all shown weights are zero. Missing bins
are transparent. A nonzero bin whose edges coincide
appears as a stroke at that price. Coincident strokes in the same column use
their combined volume on the same color scale. The distribution estimates volume
from OHLCV and does not supply trade-level prices or bid/ask volume.

### Reading drawing metadata

`IndicatorData` and `OHLCV_data` expose `drawing_metadata()` on both full results and slices.
The method returns a fresh JSON-compatible dictionary with `schema_version`, `series`, and `layers`.
Read times from `out.time` and values from `out.data[field]`. Series describe the numeric arrays
present in that result, including arrays whose values are all NaN. Use the named layer roles to
resolve fields, and preserve the order of roles such as the two cloud boundaries.

```python
out = indicators.ADL(symbol, "1h", ma_period=14)
spec = out.drawing_metadata()
for layer in spec["layers"]:
    if layer["kind"] == "line":
        values = out.data[layer["field"]]
        # Render values against out.time.
```

For a VolumeClusters layer, `edges` names an array of N+1 price edges per row, `weights`
names the N volumes, and `peak` names the price of the most active bin. Equal edges are
valid. Each row covers the nominal interval from `start = out.time[i]` to
`out.timeframe.next_bar_time(start)`, including rows before a gap and the last row.

Consumers that used the former `charts` key should read the public method. To support
older releases, check `callable(getattr(type(out), "drawing_metadata", None))` before
calling it, since the instance resolves unknown attributes as result fields. Check the
schema version and use only the layers and hints your renderer understands. A missing
layer or null hint leaves that rendering decision to the consumer. `output_series`
continues to describe potential outputs for compatibility. To read those potentials before any
calculation, see [reading the indicator catalog](#reading-the-indicator-catalog).

#### Declaring outputs in a custom indicator

Replace a custom indicator's `charts` entry with a module-level declaration and pass it
when constructing the result. List each potential output once. Layers are included when
the corresponding numeric fields are present.

```python
from live_trading_indicators.drawing_metadata import DrawingDeclaration, Output
from live_trading_indicators.indicator_data import IndicatorData

DRAWING = DrawingDeclaration({
    "signal": Output(unit="index", scale="signal", bounds=(0, 100)),
}, (
    {"kind": "line", "field": "signal", "stroke": "dashed"},
    {"kind": "level", "scale": "signal", "value": 50},
    {"kind": "axis_limits", "scale": "signal", "min": 0, "max": 100},
))
OUTPUT_SERIES = DRAWING.output_series()

def result(data):
    return IndicatorData({**data, "output_series": OUTPUT_SERIES}, drawing=DRAWING)
```

The built-in plot places price-scale layers on the candle panel and orders auxiliary
panels by the first layer on each scale. Use `group` to associate related layers,
`panel` to specify a panel explicitly, `bars` for a histogram, and
`color_by="increment"` on a bars layer for directional colors. For sparse pivots,
set `connect_gaps=True` on a line. Use a `bar_level` layer for horizontal marks at
per-bar values. To supply candles and volume from the result itself, declare a
`candles` layer with `open`, `high`, `low`, and `close` roles and a `bars` layer
whose field uses the volume scale. Unannotated one-dimensional numeric fields on a
result with no layers use the default line plot.

### Reading the indicator catalog

`lti.metadata()` describes every built-in indicator as data, so a client can build a settings form and
list the possible result fields before it creates an indicator pool. `lti.metadata(name)` returns the
same record for one exact name. Neither call reads quotes, calculates anything, loads the
configuration, opens a network connection or writes files: the catalog is generated from the indicator
modules on the first request, cached in memory, and every answer is an independent copy. An unknown
name raises `KeyError(name)`, a name that is not a string raises `TypeError`, and every record passes
`json.dumps(record, allow_nan=False)`.

Every built-in result carries the key of its own record in `out.name`, so `lti.metadata(out.name)`
describes a result the client received, and slices and copies carry the same name. `OHLCV` quotes are
their own result type and carry no name.

```python
import json
import live_trading_indicators as lti

print(json.dumps(lti.metadata('ADL'), indent=2))
```

```json
{
  "schema_version": 1,
  "name": "ADL",
  "signature": "ADL(ma_period=None, ma_type='sma')",
  "description": "Accumulation/distribution line.",
  "parameters": ["ma_period", "ma_type"],
  "parameter_specs": {
    "ma_period": {"type": "integer", "nullable": true, "default": null, "minimum": 1},
    "ma_type": {
      "type": "string",
      "default": "sma",
      "enum": ["ema", "sma", "mma", "ema0", "mma0", "wma", "emaw", "mmaw"],
      "when": {"parameter": "ma_period", "op": "not_null"}
    }
  },
  "output_series": [
    {"name": "adl", "type": "none", "range": null, "rank": 1, "unit": "volume"},
    {"name": "adl_smooth", "type": "none", "range": null, "rank": 1, "unit": "volume",
     "when": {"parameter": "ma_period", "op": "not_null"}}
  ]
}
```

The catalog lists indicator settings only. The data source and the call window stay out of it, and the
same holds for the `**kwargs` of `OHLCV`. A parameter with no `default` key is required, as in
`MA(period, value='close', ma_type='sma')`.

| Field | Meaning |
| --- | --- |
| `type` | `boolean`, `integer`, `number`, `string` or `timeframe`: the latter lists canonical names for the form |
| `default` | the literal of the real call signature; absent for a required argument |
| `nullable` | `None` is accepted, and `null_means` says what it resolves to |
| `enum` | the literals this parameter accepts |
| `minimum`, `exclusive_minimum` | the inclusive and the strict lower bound the entry checks; no bound means no published limit |
| `when` | for a parameter, when it applies; for an output, when the series is present |
| `null_means` | `{"parameter": "period"}`: a `None` value takes the window of that setting |
| `relations` | rules between settings, with the operands and the operator |

Resolve `when` after the defaults: `{"parameter": "smooth_d", "op": "gt", "value": 0}` says that
`StochRSI` publishes `value_d` only while the smoothing is positive, and that a row of only NaN still
counts as present. `null_means` is a substitution rather than a condition: an omitted `ADX.smooth`
inherits the `period` window, and an omitted `BollingerBands.deviation_up` inherits `deviation`, while
both bands keep their own multiplier when you set them.

`PPO.ma_type_signal` affects the calculation only when `period_signal > 0`, although its value is
validated in both modes. `ZigZag.type` lists all five price choices and carries no `when`: every one
of them calculates both with and without `pivot_legs`, and the mode determines how pivots are
identified and which series the result carries. See [ZigZag price sources](#zigzag-price-sources-type).

A `relations` entry holds its operands and one operator: `lt`, `lte`, `gt`, `divides` (a whole
multiple), `nests` (whole bars inside one period on the UTC grid) and `two_bins_min` (the window leaves
room for at least two bins). The reserved operand `timeframe` names the timeframe of the call, never a
setting: that is how `PivotPoints.pivot_timeframe` and the `timeframe_low` of `OHLCVM` and
`VolumeClusters` are described.

`bars_on_bins` of `OHLCVM` and `VolumeClusters` carries two limits that do not replace each other:
`minimum` is the divisor itself, while `two_bins_min` counts the price intervals that divisor leaves
inside the candle. A `1h` call over `1m` quotes divides sixty bars, so `1` and `5` are accepted and `60`
is refused, because one interval is not enough. `SMA.period`, the required window of the simple moving
average, publishes `minimum: 1`, as do other windows that require at least one bar.
Other existing bounds stay in place, including the minimum of 2 for `CHOP.period`. Signed offsets
carry no bound, and a window documented to switch itself off publishes `0` instead, as
`PPO.period_signal`, `StochRSI.smooth_d` and the rolling lengths of `BBW` do.

For `HV.bars_per_year`, `null_means` refers to an automatic annualization derived from that context,
not a literal copy of its duration: keep `None` to request it (`1h` gives 8760 bars per year).
Timeframe enums list canonical names, not every Python representation accepted by an entry.
`PivotPoints.pivot_timeframe` accepts a name or `Timeframe` member; `OHLCVM` and `VolumeClusters`
also accept millisecond durations for `timeframe_low`, such as `60000` for `1m`.

In `output_series`, `name`, `type` and `range` keep the format of `out.output_series`. `rank` is the
number of axes a field carries: `1` for a series and `2` for the price edges and volumes of
`VolumeClusters`. A field whose unit follows a setting publishes `source_parameter` instead of `unit`,
so the moving average measures volume with `value='volume'` and price with the default `close`.

A client can predict the result fields and then compare them with a real calculation. This example
uses an offline pool `indicators` created with `lti.Indicators(dataframe)`; an online pool instead
requires a symbol and timeframe in the indicator call:

```python
record = lti.metadata('PPO')
values = {name: spec['default'] for name, spec in record['parameter_specs'].items()}
values['period_signal'] = 9


def holds(condition):
    actual = values[condition['parameter']]
    if condition['op'] == 'is_null':
        return actual is None
    if condition['op'] == 'not_null':
        return actual is not None
    return actual > condition['value']


promised = [entry['name'] for entry in record['output_series']
            if 'when' not in entry or holds(entry['when'])]

out = indicators.PPO(period_signal=9)
assert sorted(out.series_names()) == sorted(promised)
```

`series_names()` returns the numeric fields a result actually carries, in the order of `out.data` and
without the time axis. It is available on full results, slices and copies, and it matches the `series`
keys of [reading drawing metadata](#reading-drawing-metadata). A custom indicator adds its own numeric
fields to the same list. If an existing custom field is itself named `series_names`, attribute access
still returns that field; use `type(out).series_names(out)` to call the method in that case. Slices
and copies preserve the same behavior.

`lti.indicators_list()` and `lti.help(mode)` remain available, and the headline of every help entry is
exactly the signature of its catalog record.

In ordinary calls, `parameter_specs` publishes machine fields without parameter hints; the record
already has its indicator-level `description`. Pass `include_descriptions=True` when a form
wants a short English hint beside each setting: every entry of `parameter_specs` then carries a
non-empty `description` with the meaning, the unit and the special values of that setting, while the
rest of the record stays exactly as above.

```python
import json
import live_trading_indicators as lti

record = lti.metadata('ZigZag', include_descriptions=True)
print(json.dumps(record['parameter_specs']['delta'], indent=2))
```

```json
{
  "type": "number",
  "default": 0.02,
  "description": "Reversal threshold as a fraction of the reference pivot price: 0.02 means 2%. In confirmed mode a local extremum must also pass the side-window checks; the threshold alone does not confirm a corner."
}
```

`ZigZag.pivot_legs=10` asks for `k = max(2, pivot_legs // 2)`, five bars on each side of a confirmed
corner, and `bars_on_bins=5` of `OHLCVM` or `VolumeClusters` divides the lower bars of a candle, so a
fixed-duration `1h` call over `1m` quotes keeps `60 // 5 = 12` price intervals. Calendar call periods
share a bin count based on the shortest complete included period: February and March 2024 over `1d`
with divisor 5 both have `29 // 5 = 5` intervals. Daily lower quotes are supported too; a lower calendar
timeframe is not. The hints appear next to the same
`minimum` and `relations` you already see without the keyword. Drop the new keys and the extended
answer is the ordinary catalog again, in the same order and with the same values and types.

A hint is reference text for people, never a rule. Clients can use the machine fields to build forms;
the library's validators and calculations do not read these descriptions or the catalog. A reader treats the
hint as optional, because a catalog from an older release or from a peer library may carry none:

```python
for name, spec in record['parameter_specs'].items():
    hint = spec.get('description', '')  # absent when the catalog publishes no hints
    print(f'{name}: {hint or "no hint; the machine fields already decide"}')
```

Both `lti.metadata()` and `lti.metadata(name)` accept the keyword, every answer is an independent
copy like any other, a non-bool `include_descriptions` raises `TypeError`, and building the hints reads no
quotes, no configuration and no network.

`include_suggestions=True` is a second, independent opt-in for the same two calls. It appends a
`suggested` key to the four classic windows of `RSI` and `MACD`, so a form has a starting point for a
setting the real signature leaves required: `RSI.period` is `14`, and `MACD.period_short`,
`period_long` and `period_signal` are `12`, `26` and `9`. No other setting carries one, and both
keywords work together. A form picks the value in exactly one of three cases, reading the presence of
a key and never its truthiness:

| The setting has | The form starts with |
| --- | --- |
| a `default` key | that literal, even when it is `None`, `False` or `0` |
| no `default` and a `suggested` key | the recommended start value |
| neither key | nothing: the user fills the field and the argument stays required |

The two keys are mutually exclusive. `ADX.smooth` keeps its `None` default, `Awesome.normalized` its
`False` and `CHOP.offset` its `0`, and none of the three suggests anything, while the required
`MA.period` carries neither key. Drop the `suggested` keys and an extended answer is the answer of the
same mode without recommendations again, in the same order and with the same values and types.

Use suggestions to populate form fields. Validation, calculations, and the resolution of
`when` and `null_means` use the values accepted by the API.
A suggested value never becomes a call default.

```python
import live_trading_indicators as lti


MISSING = object()


def initial_value(spec):
    if 'default' in spec:
        return spec['default']
    if 'suggested' in spec:
        return spec['suggested']
    return MISSING


record = lti.metadata('MACD', include_suggestions=True)
start = {name: initial_value(spec) for name, spec in record['parameter_specs'].items()}
assert start == {'period_short': 12, 'period_long': 26, 'period_signal': 9,
                 'ma_type': 'ema', 'ma_type_signal': 'sma', 'value': 'close'}
ma_window = lti.metadata('MA')['parameter_specs']['period']
adx_smooth = lti.metadata('ADX')['parameter_specs']['smooth']
assert initial_value(ma_window) is MISSING
assert initial_value(adx_smooth) is None

out = indicators.MACD(period_short=12, period_long=26, period_signal=9)
assert out.name == 'MACD'
assert lti.metadata('RSI', include_suggestions=True)['parameter_specs']['period']['suggested'] == 14

rsi = indicators.RSI(period=14)
```

A field initialized to `MISSING` needs a user value. An explicit `None` is a
real setting, such as inheriting the ADX window for smoothing. Build call
arguments from the user's selections and keep `None` when they choose it.
A call that omits a required argument still raises `TypeError`.

### Repeating a calculation from out.parameters

Every built-in `IndicatorData` result reports its settings in `out.parameters`. The dictionary holds
exactly the names listed in the `parameters` of that indicator's catalog record, so calling the same
method with `**out.parameters` over the same history repeats the calculation, also on a second
independent `Indicators` pool:

```python
out = first.ZigZag(type='close')
again = second.ZigZag(**out.parameters)
```

Both results describe the same corners: `out.parameters` carries the selected `type`, and the replay
never falls back to `high_low`.

The data source, the symbol, the call timeframe, the dates and the way Range Bars were built stay
external context of the call: they are not stored in the dictionary, and the caller passes them again.
The original `OHLCV` answer uses its own `OHLCV_data` interface and is outside this rule.

A result may report a normalized value that names what it really used: `ADX(period=14, smooth=None)`
keeps the `smooth=14` window of the calculation, so the replay passes that value instead of `None`.
Slices and copies of a result carry the dictionary of the original calculation; to reproduce a slice,
repeat the full calculation and apply the same slice. Consumers that compare the whole dictionary
should account for the added fields: both `ZigZag` modes now include `type`, and classic results
also include `pivot_legs=None`. Confirmed results already included the selected `pivot_legs` value
in 2.0.0. When replaying a saved 2.0.0 result, keep any existing `pivot_legs` value and supply the
original price source if it differed from `high_low`; an old dictionary does not recover that
missing choice.

### Getting real-time data (the last 3 minutes on the 1m timeframe without an incomplete bar)
To get real-time data, you **don't have to specify an end date**.
```python
import datetime as dt
import live_trading_indicators as lti

utcnow = dt.datetime.utcnow()
print(f'Now is {utcnow} UTC')
indicators = lti.Indicators('binance', utcnow - dt.timedelta(minutes=3))
ohlcv = indicators.OHLCV('btcusdt', '1m')
print(ohlcv.pandas())
```
###### Result:
```
Now is 2022-11-04 09:32:31.528230 UTC
                 time      open      high       low     close     volume
0 2022-11-04 09:29:00  20594.39  20595.60  20591.06  20592.38  177.35380
1 2022-11-04 09:30:00  20592.38  20600.98  20591.75  20600.30  178.40869
2 2022-11-04 09:31:00  20600.98  20623.93  20600.30  20621.45  431.11917
```
### Getting real-time data (the last 3 minutes on the 1m timeframe and an incomplete bar)
To get data containing an incomplete bar, you must specify *with_incomplete_bar=True* when creating *Indicators*.
```python
utcnow = dt.datetime.utcnow()
print(f'Now is {utcnow} UTC')
indicators = lti.Indicators('binance', utcnow - dt.timedelta(minutes=3), with_incomplete_bar=True)
ohlcv = indicators.OHLCV('btcusdt', '1m')
print(ohlcv.pandas())
```
###### Result:
```
Now is 2022-11-04 09:37:07.372986 UTC
                 time      open      high       low     close     volume
0 2022-11-04 09:34:00  20614.55  20618.50  20610.76  20615.97  263.96754
1 2022-11-04 09:35:00  20615.61  20624.00  20610.29  20616.53  258.53777
2 2022-11-04 09:36:00  20615.69  20617.75  20609.74  20611.46  199.43313
3 2022-11-04 09:37:00  20611.11  20611.89  20608.17  20609.02   15.15800
```
## Details
Supported timeframes include 1s, 1m, 3m, 5m, 10m, 15m, 30m, 1h, 2h, 4h, 6h, 8h, 12h, 1d, 1w, 1M, 3M, 1Y.
Availability depends on the data source.
### Checking quotes
**live-trading-indicators** check the integrity of quotes when they are loaded.
The fraction of lost quotes should not exceed max_empty_bars_fraction. The number of lost quotes in a row should not exceed max_empty_bars_consecutive.
Fresh installations allow missing bars by default: max_empty_bars_fraction is 1 and max_empty_bars_consecutive is -1. To reject any missing bar, set both limits to 0:
```python
lti.config(max_empty_bars_fraction=0, max_empty_bars_consecutive=0)
```
With strict limits, missing quotes raise LTIExceptionTooManyEmptyBars, for example:
```
live_trading_indicators.exceptions.LTIExceptionTooManyEmptyBars: Too many empty bars: fraction 0.014076769406392695, consecutive 79200. Source binance, symbol ethusdt, timeframe 1s, date 2021-01-01T00:00:00.000 - 2021-12-31T23:59:59.000.
```
The values of max_empty_bars_fraction and max_empty_bars_consecutive can be set as follows:
```
import live_trading_indicators as lti
lti.config(max_empty_bars_fraction=0.1, max_empty_bars_consecutive=10)
```
If you don't need integrity control at all, do:
```
import live_trading_indicators as lti
lti.config(max_empty_bars_fraction=-1, max_empty_bars_consecutive=-1)
```
Set `endpoints_required=True` to require the first and last bars in the date range. For more details, see [Settings](#live_trading_indicators-library-settings).
### Informational messages
By default, log messages are output to the console, and you will see similar messages:
```
2022-11-04 12:32:31,528 Download using api symbol btcusdt timeframe 1m from 2022-11-04T00:00:00.000...
```
To disable these messages, run the following code and restart python.
```python
import live_trading_indicators as lti
lti.config(print_log=False)
```
### Indicators
When getting indicator values from **online** source, the first two parameters should be *symbol* and *timeframe*. Further, the period can optionally be specified. Then the parameters of the indicator are specified by name.
When getting indicator values **offline** from Pandas DataFrame parameters *symbol* and *timeframe* are **not specified**. 
#### Example (online)
```python
indicators = lti.Indicators('binance', '2022-07-01', '2022-08-30')
sma = indicators.SMA('ethusdt', '1h', period=9)
macd = indicators.MACD('ethusdt', '1h', '2022-07-01', '2022-07-30', period_short=15, period_long=26, period_signal=9)
```
#### Example (offline)

Read the first six columns of a local Binance kline archive and convert its
millisecond timestamps to UTC before creating the indicator pool.

```python
import pandas as pd
import live_trading_indicators as lti

columns = ['time', 'open', 'high', 'low', 'close', 'volume']
dataframe = pd.read_csv('ETHUSDT-1m-2022-08-15.zip', compression='zip',
                        header=None, usecols=range(6), names=columns)
dataframe['time'] = pd.to_datetime(dataframe['time'], unit='ms', utc=True).dt.tz_localize(None)
indicators = lti.Indicators(dataframe)
macd = indicators.MACD(period_short=15, period_long=26, period_signal=9)
sma = indicators.SMA('2022-08-15T03:00', '2022-08-15T06:00', period=9)
```
Use `lti.help()` to list indicators and their parameters. The list omits the online call arguments
`symbols`, `timeframe`, `time_begin`, and `time_end`.
The same catalogue is also available as data: [lti.metadata()](#reading-the-indicator-catalog) returns one machine-readable record per indicator.
```python
import live_trading_indicators as lti
print(lti.help())
```
- AC(period_fast=5, period_slow=34, period_signal=5) - Accelerator oscillator: the Awesome oscillator minus a simple moving average of itself.
- ADL(ma_period=None, ma_type='sma') - Accumulation/distribution line.
- ADX(period=14, smooth=None, ma_type='mma') - Average directional movement index. Smoothing defaults to `period`.
- ATR(smooth=14, ma_type='mma') - Average true range.
- Aroon(period=14) - Aroon oscillator.
- Awesome(period_fast=5, period_slow=34, ma_type_fast='sma', ma_type_slow='sma', normalized=False) - Awesome oscillator. Requires `period_fast < period_slow`.
- BBTrend(period_short=20, period_long=50, deviation=2.0, value='close') - Bollinger Band Trend: 100 * (abs(short_low - long_low) - abs(short_up - long_up)) / short_middle, in percent.
- BBW(period=20, deviation=2, ma_type='sma', value='close', highest_expansion_length=125, lowest_contraction_length=125) - Bollinger BandWidth: band width as a percent of the middle line and optional rolling extremes.
- BollingerBands(period=20, deviation=2, ma_type='sma', value='close', deviation_up=None, deviation_down=None) - Bollinger bands. `deviation_up` and `deviation_down` set the upper and the lower band multipliers independently; an omitted side inherits `deviation`.
- CCI(period=20) - Commodity channel index.
- CHOP(period=14, offset=0) - Choppiness Index: the windowed sum of true ranges against the high-low range of the window.
- CMF(period=20) - Chaikin Money Flow: volume weighted position of the close within the bar range.
- Chandelier(period=22, multiplier=3, use_close=False) - Chandelier Exit.
- DonchianChannels(period=20, offset=1) - Donchian channel: rolling maximum of high and minimum of low with their half-sum and a signed bar shift.
- EMA(period, value='close') - Exponential moving average.
- FibonacciRetracement(deviation=3.0, pivot_legs=10, reverse=False) - Auto Fib Retracement: eleven TradingView default price levels drawn from the last two ZigZag pivots confirmed on each bar's close, with a per-bar ATR threshold.
- HV(period=10, bars_per_year=None) - Historical volatility: annualized percent standard deviation of log close returns.
- Ichimoku(period_short=9, period_mid=26, period_long=52, offset_senkou=26, offset_chikou=26) - Ichimoku indicator.
- Keltner(period=10, multiplier=1, period_atr=10, ma_type='ema', ma_type_atr='mma') - Keltner channel.
- MA(period, value='close', ma_type='sma') - Moving average of different types: 'sma', 'ema', 'mma', 'ema0', 'mma0', 'wma', 'emaw', 'mmaw'
- MACD(period_short, period_long, period_signal, ma_type='ema', ma_type_signal='sma', value='close') - Moving Average Convergence/Divergence. Requires `period_short < period_long`.
- MFI(period=14) - Money flow index.
- MOM(period=10, value='close') - Momentum: the change of the selected field over the given number of bars.
- OBV() - On Balance Volume.
- OHLCV() - Quotes: open, high, low, close, volume.
- OHLCVM(timeframe_low='1m', bars_on_bins=5) - Quotes and the price of the maximum volume: open, high, low, close, volume, mv_price.
- PPO(period_short=12, period_long=26, period_signal=9, ma_type='ema', ma_type_signal='ema', value='close') - Percentage Price Oscillator: the fast-slow difference of the selected field as a percent of the slow average, its signal average and histogram.
- ParabolicSAR(start=0.02, maximum=0.2, increment=0.02) - Parabolic SAR. Requires `start <= maximum`.
- PivotPoints(pivot_timeframe='1d') - Traditional pivot points: the pivot and five resistance and five support levels from the previous closed pivot candle, repeated on every bar of the price panel.
- ROC(period=14, ma_period=14, ma_type='sma', value='close') - Rate of Change.
- RSI(period, ma_type='mma', value='close') - Relative strength index.
- SMA(period, value='close') - Simple moving average.
- StdDev(period=20, value='close', ddof=0) - Standard deviation of the selected field over the last observations, NaN values skipped: ddof 0 is the population value, 1 the sample value.
- StochRSI(period_rsi=14, period_stoch=14, smooth_k=3, smooth_d=3, value='close') - Stochastic RSI: the position of Wilder RSI inside the range of its own consecutive window.
- Stochastic(period=5, period_d=3, smooth=3, ma_type='sma') - Stochastic oscillator.
- Supertrend(period=10, multiplier=3, ma_type='mma') - Supertrend indicator.
- TEMA(period, value='close') - Triple exponential moving average.
- TRIX(period, value='close') - TRIX oscillator.
- UO(period_fast=7, period_mid=14, period_slow=28) - Ultimate Oscillator: the fixed weights 4, 2 and 1 of the argument names combine the buyer pressure over true range ratios of three independent windows into one row on a separate 0-100 scale.
- VWAP() - Volume-weighted average price.
- VWMA(period, value='close') - Volume Weighted Moving Average.
- VolumeClusters(timeframe_low='1m', bars_on_bins=5) - OHLCVM and volume clusters is determined by the lower timeframe.
- VolumeOsc(period_short=5, period_long=10, ma_type='ema') - Volume oscillator. Requires `period_short < period_long`.
- WilliamsR(period=14) - Williams %R oscillator.
- WMA(period=9, value='close') - Weighted moving average (Linear Weighted Moving Average, LWMA): last N observations weighted 1..N, oldest to newest.
- ZigZag(delta=0.02, depth=1, type='high_low', end_points=False, pivot_legs=None) - Zig-zag pivots: all five type choices work both with pivot_legs=None and with pivot_legs set.
#### Supertrend renamed parameter and output series
The Supertrend keyword argument `multipler` is spelled `multiplier` now, and the second output series
`sumpertrend_mid` is named `supertrend_mid`. The numeric content of both series is unchanged. The old
keyword and the old key are gone without aliases: passing `multipler` is rejected as an unknown
parameter, and the result carries exactly the series keys `supertrend` and `supertrend_mid`.
##### Example (calling code)
```python
# before
supertrend = indicators.Supertrend('ethusdt', '1h', period=10, multipler=2)
# after
supertrend = indicators.Supertrend('ethusdt', '1h', period=10, multiplier=2)
```
##### Example (metadata consumer)
Metadata consumers resolve series by the names reported in the result
(see [Reading drawing metadata](#reading-drawing-metadata)), so only the literal series name changes:
```python
# before
mid = supertrend.data['sumpertrend_mid']  # also spec['series']['sumpertrend_mid']
# after
mid = supertrend.data['supertrend_mid']  # also spec['series']['supertrend_mid']
```
Line layers of the `supertrend` group now reference the `supertrend_mid` field. Hardcoded lookups of
the old name must be updated; code that iterates `spec['layers']` and reads `out.data[layer['field']]`
keeps working unchanged.
#### OBV renamed output series
The `OBV` result series is named `obv` now, one lowercase key everywhere in the result. The indicator
stays `OBV` in the catalog, and the numeric content of the series is unchanged. The old key is gone
without an alias: the result, its slices and its copies carry exactly the series key `obv`, and the
attribute `out.OBV` no longer resolves.
##### Example (calling code)
```python
out = indicators.OBV('ethusdt', '1h')
# before
values = out.OBV  # also out.data['OBV']
# after
values = out.obv  # also out.data['obv']
```
##### Example (metadata consumer)
Metadata consumers resolve series by the names reported in the result
(see [Reading drawing metadata](#reading-drawing-metadata)), so only the literal series name changes:
```python
# before
line = out.data['OBV']  # also spec['series']['OBV'] and the layer field 'OBV'
# after
line = out.data['obv']  # also spec['series']['obv'] and the layer field 'obv'
```
The line layer of the `obv` scale now references the `obv` field. Hardcoded lookups of the old key
must be updated; code that iterates `spec['layers']` and reads `out.data[layer['field']]` keeps
working unchanged.

#### MA and Awesome result names

Use `out.name` to look up a result in the [indicator catalog](#reading-the-indicator-catalog).
For every `ma_type` and `value`, `MA` now sets `out.name` to `'MA'` instead of `'SMA'`.
The standalone `SMA` keeps the name `'SMA'`. With either value of `normalized`, `Awesome`
now sets `out.name` to `'Awesome'` instead of `'awesome'`. Slices and copies retain the result name.

Chart titles use these names, as does the Awesome panel label. For the numeric series
and [drawing metadata](#reading-drawing-metadata), use `move_average` for `MA`, `sma` for
`SMA`, and `awesome` for `Awesome`.

##### Example (calling code)
```python
out = indicators.MA('ethusdt', '1h', period=20, ma_type='ema')
assert out.name == 'MA'
assert lti.metadata(out.name) == lti.metadata('MA')
```
##### Example (the oscillator keeps its catalog case)
```python
oscillator = indicators.Awesome('ethusdt', '1h')
assert oscillator.name == 'Awesome'
assert lti.metadata(oscillator.name) == lti.metadata('Awesome')
```
##### Example (consumer of names)
Compare the result name with the exact catalog key.
```python
is_average = out.name == 'MA'          # the moving average of the selected type
is_simple = out.name == 'SMA'          # the standalone simple moving average
is_oscillator = oscillator.name == 'Awesome'  # the Awesome oscillator
```
`OHLCV` quotes are their own result type and carry no indicator name, and a custom indicator keeps
the name it sets for itself.

#### ZigZag confirmed pivots (pivot_legs)
`ZigZag` accepts an optional `pivot_legs` (an integer >= 2, NumPy integer scalars included). When set,
only confirmed pivots are returned, in the event order of TradingView/ZigZag: a corner at bar j needs
`k = max(2, pivot_legs // 2)` bars on each side and is accepted after the bar `j + k` has closed. The first
confirmed pivot is kept; an opposite corner is accepted on a move of at least `delta` (a fraction of
the last pivot price) in its direction; a stronger corner of the same kind moves the last pivot. The
result carries the price rows `pivot_highs` and `pivot_lows` aligned with the OHLCV axis: NaN where a
point of that kind is absent, on one bar the high is handled before the low and both rows can be
filled. The compatible `pivots`/`pivot_types` follow the rows: a bar with both points keeps the low
and type -1. Classic mode (`pivot_legs=None`) uses `depth` and `end_points`.
Confirmed mode ignores both settings.
##### Example
```python
out = indicators.ZigZag('um/btcusdt', '1h', delta=0.05, pivot_legs=10)
highs, lows = out.pivot_highs, out.pivot_lows
```
#### ZigZag price sources (`type`)
`type` chooses the prices that form a corner, and all five values work in both modes:

| `type` | Corner prices |
| --- | --- |
| `high_low` | the candle high for an upper corner, the candle low for a lower one |
| `open`, `high`, `low`, `close` | the selected row, used for both upper and lower corners |

With one price row its values are both sides of a corner: a corner sits where that row turns, and
its price is the value of the row on the corner bar. No other price is substituted, so
`type='low', pivot_legs=10` confirms corners of the low row, never the corners of the candle range.
The selected row decides which corners exist, so corners move from bar to bar together with the turns
of that row.

Set `pivot_legs` to request confirmed corners and the additional `pivot_highs` and `pivot_lows`
series. All five price sources remain available.
##### Example
```python
classic = indicators.ZigZag('um/btcusdt', '1h', delta=0.05, type='close')
confirmed = indicators.ZigZag('um/btcusdt', '1h', delta=0.05, type='close', pivot_legs=10)

print(classic.series_names())    # ['pivots', 'pivot_types']
print(confirmed.series_names())  # ['pivots', 'pivot_types', 'pivot_highs', 'pivot_lows']
```

`out.parameters` returns the selected `type` in both modes, and the classic result reports
`pivot_legs=None`, so a calculation repeated from the result dictionary keeps the price source. See
[Repeating a calculation from out.parameters](#repeating-a-calculation-from-outparameters).

### Fibonacci Retracement
`FibonacciRetracement(symbol, timeframe, deviation=3.0, pivot_legs=10, reverse=False)` draws the Auto
Fib levels from the last two pivots accepted by the same confirmed-pivot core as `ZigZag`. The
confirmation window is `k = max(2, pivot_legs // 2)`. Pivots `A` (earlier) and `B` (more recent) are
the last two accepted points known on the **close of each bar**, so a corner is used only once its
bar `j + k` has closed; the calculation runs once over the available history and prior history before
the requested sub-range is trimmed. On a single wide candle the high is accepted before the low, and a
stronger corner of the same kind moves `B`.

Where `ZigZag` keeps a constant `delta`, Fibonacci uses a variable threshold as a fraction of price:
`deviation * ATR(10)[t] / close[t]` on the confirmation bar `t`. `ATR(10)` follows Pine `ta.atr(10)`
(true range against the previous close, `high - low` for the first bar, Wilder smoothing seeded by the
mean). While `ATR` is still warming up the threshold is undefined and an opposite pivot does not pass
the minimum move. Until two pivots exist every level is `NaN`; between events the current levels are
kept, and rows already issued are never recomputed from future data.

`deviation` is a finite non-negative ATR multiplier (0 allowed) and `reverse` is a logical parameter.
With `reverse=False` a level `r` is `B + r * (A - B)`; with `reverse=True` it is `A + r * (B - A)`. The
indicator uses the TradingView default levels `0, 0.236, 0.382, 0.5, 0.618, 0.786, 1, 1.618,
2.618, 3.618, 4.236`, exposed as the eleven float64 price rows `level_0`, `level_0_236`, `level_0_382`,
`level_0_5`, `level_0_618`, `level_0_786`, `level_1`, `level_1_618`, `level_2_618`, `level_3_618`,
`level_4_236` on the OHLCV time axis. For example, with `A = 100` and `B = 110` the levels `0, 0.5,
0.618, 1, 1.618` are `110, 105, 103.82, 100, 93.82`, and `reverse=True` gives `100, 105, 106.18, 110,
116.18`.

##### Example
```python
out = indicators.FibonacciRetracement('um/btcusdt', '1h', deviation=3.0, pivot_legs=10)
mid, retr618 = out.level_0_5, out.level_0_618
```
#### Range Bars
`Indicators.range_bars(symbol, range_size, timeframe_low='1m', start=None)` creates a derived
source of Range Bars from the closed candles of the selected timeframe (1m by default) and
provides the usual indicator methods on the produced rows. `range_size` is mandatory: a positive
finite number in the price units of the instrument (2.5 means a 2.50 USDT bar for BTC/USDT).
The construction start is fixed once: the constructor `time_begin` (live included), the first row
of a DataFrame table, or the explicit `start` in flex mode. Requested windows never reinitialize
the series: closed bars are accumulated from that start and selected by `available_at`.
```python
import live_trading_indicators as lti

indicators = lti.Indicators('ccxt.binance', time_begin='2026-11-21')
series = indicators.range_bars('BTC/USDT', range_size=2.5)
bars = series.OHLCV()
sma = series.SMA(period=20)
```
Every row carries two aligned `datetime64[ms]` series: `bars.time` is the opening time of the
source candle where the row started, `bars.available_at` is the moment its OHLCV became known
(the closing boundary of the source candle that completed the row, or of the last counted closed
candle for the trailing live row). Several rows may share one moment; their formation order is
preserved, and datetime slicing of `bars` and of window requests selects rows by `available_at`.

Use `bars.plot()` to get a Matplotlib figure or `bars.show()` to display it. The single price
panel places each bar at an equally spaced row position on the **Range bar order** axis,
including bars that share a timestamp. The title shows the range size in price units and
labels the original candle timeframe as the source timeframe. Slices and copies retain
`bars.range_size`, and plotting preserves both timestamp arrays.

Indicator windows count rows: `SMA(period=20)` averages 20 consecutive Range Bars, not 20
minutes. Historical output contains completed rows only. In live mode,
`with_incomplete_bar=True` appends one current row after the first source candle closes and
updates it at subsequent source closes. PivotPoints uses the previous regular pivot period
formed from the source candles and aligns its levels with the Range Bar rows.
Two indicators need the candles of a lower timeframe and therefore raise
*LTIExceptionIndicatorNotSupported* (a public *LTIException* subclass) on a Range Bars series,
before any candle request: `series.VolumeClusters()` with the message
`VolumeClusters is not supported on Range Bars.` and `series.OHLCVM()` with the message
`OHLCVM is not supported on Range Bars.`. On regular timeframes both indicators keep working.
### Specifying the period
Online sources support three ways to set the period. For a DataFrame, the table sets the period.
#### 1. The time period is specified when creating Indicators (base period)
Indicator values can be obtained for any period within the interval specified for *Indicators*. When exiting the specified interval, an exception will be raised *LTIExceptionOutOfThePeriod*.
##### Example
```python
indicators = lti.Indicators('binance', 20220901, 20220930) # the base period
ohlcv = indicators.OHLCV('um/ethusdt', '1h') # the period is not specified, the base period is used
sma22 = indicators.SMA('um/ethusdt', '1h', 20220905, 20220915, period=22) # the period is specified
sma15 = indicators.SMA('um/ethusdt', '1h', 20220905, 20221015, period=15) # ERROR, going beyond the boundaries of the base period
```
#### 2. The time period is not specified when creating Indicators
In this variant, when getting indicator data, the period should always be specified. When the interval is extended, data may be updated, this may slow down the work.
##### Example
```python
indicators = lti.Indicators('binance') # period not specified
ohlcv = indicators.OHLCV('um/ethusdt', '1h', 20220801, 20220815) # the period must be specified
sma22 = indicators.SMA('um/ethusdt', '1h', 20220905, 20220915, period=22, value='close')
```
#### 3. Real-time mode
In this variant, when creating *Indicators*, only the start date is specified. The data is always received up to the current moment.
When creating Indicators, you can specify *with_incomplete_bar=True*, then the data of the last, incomplete bar will be received. See the example above.
#### 4. A DataFrame datasource defines the period
When *Indicators* receives a Pandas *DataFrame*, the table itself sets the working period.
Passing *time_begin*, *time_end* (any value other than None, including 0 and an empty string) or
*with_incomplete_bar=True* to the constructor raises *LTIExceptionBadParameterValue* naming the
argument. Sub-period filtering in each OHLCV or indicator call remains available.
Before reading the table the constructor validates it: the columns *time*, *open*, *high*, *low*,
*close*, and *volume* are required, and the first two rows must supply a pair of usable time marks
to determine the timeframe. Otherwise *LTIExceptionBadOfflineDataSource* is raised with the reason.

### OHLCV error details

When a public `Indicators.OHLCV(...)` call fails because of its time range,
coverage, or a read error, the original exception carries `exc.details`.
Existing handlers still catch the same exceptions, including transport errors.
For manually constructed LTI exceptions, `details` defaults to `None`.

| Attribute | Meaning |
| --- | --- |
| `reason` | One of `outside_work_period`, `before_source_limit`, `after_current_time`, `no_data`, `incomplete_coverage`, `cache_miss`, `read_failed`, or `unknown`. |
| `side` | `left`, `right`, or `both` when the failure has an identified side. |
| `requested_start`, `requested_end` | The parsed interval of this call, including mode defaults, before load expansion, clipping, or combining flex windows. |
| `boundary_kind` | `work_period`, `source_limit`, `current_time`, or `available_history` when confirmed. |
| `known_start`, `known_end` | Confirmed limits of the indicated kind. |
| `observed_first`, `observed_last` | Opening times of the first and last confirmed bars in the request window for the requested timeframe. |

Dates are UTC `numpy.datetime64[ms]` values. Unknown fields are `None`.
`no_data` means the entire requested window was proven empty. For a window
before a verified start, `known_start` gives that opening and `boundary_kind`
is `available_history`. `cache_miss` signals missing data in a cache-only pool.
An ambiguous empty page can give `unknown`. Observed edges can include
genuine zero-volume bars and can have gaps between them. They exclude
filled rows and cache entries whose origin cannot be verified. Providing
details makes no additional source requests.

```python
try:
    bars = indicators.OHLCV("BTC/USDT", "1h", start, end)
except lti.LTIExceptionQuotationDataNotFound as exc:
    if exc.details is not None and exc.details.reason == "no_data":
        print("No quotes in", exc.details.requested_start, "through", exc.details.requested_end)
    else:
        raise
```

### Period and insufficient-data exceptions

Two exceptions report the period and the data-length checks with explicit
fields and a readable `str(exc)`, while keeping the original constructor
arguments in `exc.args` so existing `except` handlers stay compatible:

| Class | Fields | `exc.args` | `str(exc)` |
| --- | --- | --- | --- |
| `LTIExceptionTimeBeginLaterTimeEnd(time_begin, time_end)` | `time_begin`, `time_end` hold the original arguments unchanged | `(time_begin, time_end)` in the original types and order | `Time begin {time_begin} is later than time end {time_end}` |
| `LTIExceptionTooLittleData(reason)` | `reason` holds the original text unchanged | `(reason,)` | `Too little data: {reason}` |

Public calls pass the parsed interval through, so for a fixed-range
`Indicators` the two bounds are UTC `numpy.datetime64[ms]` values: a request
starting `2025-01-03` and ending `2025-01-02` raises
`LTIExceptionTimeBeginLaterTimeEnd` with `exc.time_begin` and `exc.time_end`
set to the converted boundaries. `Indicator` calculations raise
`LTIExceptionTooLittleData` when the loaded bars are fewer than the period,
for example `Too little data: data length 3 < 5`.

> Note: the `str(exc)` text for these two classes has changed. It no longer
> relies on the default tuple/`args` rendering and now states the relationship
> (begin later than end) or the `Too little data:` prefix explicitly. Read the
> `time_begin`, `time_end`, and `reason` fields rather than parsing `str(exc)`.

### Binance source
#### Binance trading symbol codes
- For the spot market, they completely coincide with the code on binance (*btcusdt*, *ethusdt*, etc.)
- For the futures market **USD-M**, codes are prefixed with **um/** (*um/btcusdt*, *um/ethusdt*, etc.)
- For the futures market **COIN-M**, codes are prefixed with **cm/** (*cm/btcusd_perp*, *cm/ethusd_perp*, etc.)
### CCXT source
Using CCXT, you can download data from a large number of exchanges, currently there are more than 100. The available symbols, their names and timeframes depend on the specific source. More information can be found in [the CCXT documentation.](https://github.com/ccxt/ccxt#readme)
The use of ccxt is optional, so it must be installed separately. It can be done like this:
```
pip install ccxt
```
Then you can use all available ccxt exchanges by specifying them through a dot. To download, for example, from binance via ccxt, you need to specify ccxt.binance. To download from okx, we use ccxt.okx, Bybit - ccxt.bybit, etc.
##### Example
```python
indicators = lti.Indicators('ccxt.okx')
ohlcv = indicators.OHLCV('BTC/USDT', '1h', 20220701, 20220702)
```
**live-trading-indicators** has not been tested with all quotation sources supported by **ccxt**. If you find a problem with some data source, open the problem [here](https://github.com/hal9000cc/live_trading_indicators/issues).

#### CCXT quotation cache limits

**Use `exchange_params` at your own risk.** Select the instrument, timeframe
and date range with the standard LTI arguments.
An exchange-specific override in `exchange_params` can cause LTI to save
candles under the wrong key. LTI rejects reserved keys and some known
conflicts with `LTIExceptionBadParameterValue`. These checks do not cover
every parameter a CCXT exchange accepts.

LTI identifies a series by the data source (including the exchange),
the canonical symbol, the exchange market ID, the native candle timeframe
and the settings supported by the adapter for that market. Those settings
can include the price type (`price` or `priceType`, such as trades, mark or
index), data provider (`loc` or `source`) and trading session (`outsideRth`).
LTI stores the non-default settings in `series_params`. The default is `{}`.
SQLite stores candles by series and UTC day. The requested date range and
unrecognized fields in `exchange_params` do not create a separate series.

Avoid overriding the instrument, timeframe, window or series settings with
native fields, even if CCXT accepts them. Two examples illustrate the risk.

- **Derive.** Requesting `BTC/USD:USDC` with
  `exchange_params={"instrument_name": "ETH-PERP"}` can send a request
  for ETH candles while LTI stores the result under BTC.
- **MyOKX.** Requesting `1h` candles with `exchange_params={"bar": "2H"}`
  can return two-hour candles. LTI may fill the intervening hours with
  the previous close and store the result as hourly data.

**Check the exchange before sharing a database across price types.**
On MyOKX, Bybit Indonesia and FMFW.io, `price="mark"` can reuse the same
cache entry as trades. On Toobit and Derive, `defaultPrice` can change the
returned price type without changing the cache key. Keep the client's
candle timezone at UTC. Setting the CCXT candle timezone to `HK` on MyOKX
or OKX US can leave empty days in the UTC cache.

An override that shortens the request can also leave an incomplete day in
the cache. A cache hit can return the original series without sending your
override to the exchange. Removing the override does not repair cached data.
Later calls, including `cache_only` reads, indicators and `history_bounds()`,
may reuse the affected data. If you suspect a mismatch, use a new
`quotation_database` file and reload the range with the correct LTI arguments.

#### Passing additional CCXT parameters

Pass supported CCXT options in `exchange_params` when creating `Indicators`.

```python
indicators = lti.Indicators('ccxt.okx', exchange_params={'limit': 300})
```

Use the LTI `symbol`, `timeframe`, `time_begin`, and `time_end` arguments to
select the instrument, candle interval, and date range. Remove the corresponding
fields from `exchange_params` when upgrading. LTI reserves these exact names
on every CCXT exchange, even when the value matches or the route ignores the field.

| LTI argument or rule | Reserved `exchange_params` keys |
| --- | --- |
| `symbol` | `symbol`, `symbols`, `pair`, `contract`, `instId`, `currency_pair`, `contract_code` |
| `timeframe` | `timeframe`, `interval`, `granularity`, `period`, `resolution` |
| `time_begin` | `since`, `startTime`, `start`, `from`, `startAt` |
| `time_end` | `until`, `endTime`, `end`, `to`, `endAt` |
| UTC candle boundaries | `timeZone`, `defaultTimeZone` |

Exchange-specific checks also apply, including `req` on Hyperliquid and `type`
when it selects the timeframe on KuCoin Spot. Reserved fields raise
`LTIExceptionBadParameterValue` before serving cached data or requesting candles.
LTI expects UTC, so remove both time zone fields even if you previously
specified UTC explicitly. You can still pass options such as `limit`,
`paginate`, and the applicable price selector in `exchange_params`.

### Datasource module
The *datasource* argument of *Indicators* accepts both a string and a module object.
A module of a built-in adapter is identified by its registered short name, so passing
the binance module is equivalent to the 'binance' string: the same configuration, dates,
datasource id and quote cache are used. A third-party module must provide
*get_source(config, datasource_id, exchange_params)* and is identified by its full import
name, so same-named modules from different packages keep separate persistent cache keys.
Symbols for third-party modules are case-sensitive in the cache. Existing cache rows
with folded symbol names cannot identify the original spelling, so the exact series
may need to be loaded again before cache-only use.
The built-in ccxt adapter is parametrized by the exchange, so it is addressed only by a
string such as *ccxt.bybit*; passing the bare ccxt module raises *LTIExceptionBadDatasource*
with this hint.
### Types of move average
live-trading-indicators supports the following types of moving averages:
- 'sma' - simple move average
- 'ema' - classical exponential moving average with alpha = 2 / (n + 1), initialized by SMA (as in binance EMA)
- 'ema0' - classical exponential moving average with alpha = 2 / (n + 1), initialized by the first value
- 'mma' - Modified moving average with alpha = 1 / n, initialized by SMA (as in some binance indicators)
- 'mma0' - Modified moving average with alpha = 1 / n, initialized by the first value
- 'wma' - weighted moving average: the last n observations weighted 1 (oldest) through n (newest)
- 'emaw' - exponential moving average with `alpha = 2 / (n + 1)` after initialization
- 'mmaw' - modified moving average with `alpha = 1 / n` after initialization

For `emaw` and `mmaw`, `n` is the period. Starting at the first non-NaN value, both methods
compute a running mean over the first `n` bars. Each new observation at step `i` (counting
from 1) gets weight `1 / i`. The first `n - 1` bars of this window show `NaN`. The last bar
shows the running mean. From the next bar onward, the new observation gets weight `alpha`
and the previous average gets weight `1 - alpha`.

## live_trading_indicators library settings
The settings can be obtained as dict using *config()*:
```python
import live_trading_indicators as lti
print(lti.config())
```
The dictionary contains the effective settings, including any saved overrides.
By default, paths are created under `.lti` in the current user's home directory;
their absolute values depend on the machine. The defaults for each setting are
listed below.
*config()* is also used to change the settings:
```python
import live_trading_indicators as lti
lti.config(request_timeout=15)
```
When creating Indicators, you can specify the settings that will be used instead of the saved ones:
```python
indicators = lti.Indicators(
    'binance', '2022-07-01', '2022-07-02',
    request_timeout=15, request_trys=5,
)
```
### Settings
#### cache_only
Read from the local quotation database without contacting the source. Default: False.
#### cache_folder
Directory for additional quotation data. Legacy per-day block files that used to be stored here are no longer read or written; quotes are stored only in the database set by `quotation_database`.
#### log_folder
Directory of log files.
#### endpoints_required
Control of the presence of the first and last bar in the selected date range. In the absence of the first or last bar, LTIExceptionQuotationDataNotFound is raised. Default: False.
#### max_empty_bars_fraction
The maximum fraction of lost bars, if exceeded, an error will occur. Default: 1 (100% empty bars are allowed).
#### max_empty_bars_consecutive
The maximum number of lost bars in a row, if exceeded, LTIExceptionTooManyEmptyBars will be raised. Default: -1 (any number of empty bars in a row is allowed).
#### restore_empty_bars
If True, it restores the lost bars (open=close=close of the previous one, volume=0). The control of the number of lost bars (max_empty_bars_fraction, max_empty_bars_consecutive) is performed BEFORE recovery. Default: True.
#### print_log
If True, outputs log messages to standard output. Default: True.
#### log_level
Log registration level. Default: INFO.
#### request_timeout
Timeout of requests to download quotes, seconds. Default: 30.
#### request_trys
The number of attempts to download quotes. Default: 3.
#### request_retry_delay
Delay between repeated attempts to download quotes, seconds. Default: 1.
#### quotation_database
Path to the sqlite3 database for storing quotes. Each stored day belongs to a
series identified by the source, symbol, market ID, native timeframe and effective series parameters.
Saving a day already
present for that series keeps its existing row and succeeds. Other database
errors propagate to the caller.
#### compression_type
The algorithm for compressing quotes when saving to the database. Supported values are `bz2`, `gzip`, `lz4`, `no`, and `auto`.
- bz2 - good compression, slow
- gzip - medium compression, medium speed
- lz4 - low compression, high speed
- no - store without compression
- auto - automatic selection

Default: auto
