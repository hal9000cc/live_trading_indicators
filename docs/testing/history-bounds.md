# Available history bounds

`Indicators.history_bounds(symbol, timeframe)` uses the pool's original dates
and a single UTC timestamp for the call. `known` contains two opening times as
`numpy.datetime64[ms]`. `empty` means proven absence, and `unknown` means
insufficient evidence. Both time fields are `None` for the latter two states.
Source exceptions and argument errors remain exceptions.

## Establishing bounds

| Path | Sufficient observations |
| --- | --- |
| General | Both endpoint timestamps of a bounded interval occur in real responses; one response suffices for a single timestamp. Each witness must belong to the requested market, source timeframe and candle type. An optional adapter hook can supply its own evidence. |
| Binance Spot | `startTime` selects the first suitable bar independently, and `endTime` selects the last. A response away from a requested boundary is checked with a request from the opposite direction. A global start requires the first bar found from the beginning of Unix timestamp space, a matching right-cutoff result at that bar and no predecessor at an independent right cutoff. An empty interval before listing requires a proven global boundary and a consistent empty right-cutoff result. A gap between candles can be empty when two opposing observations lie beyond its edges. |
| Bybit Spot | Exact endpoint timestamps are checked first. When necessary, backward pages use a cursor just before the page's oldest timestamp. Proving the left boundary requires reaching the request's lower limit or an already proven start. Each call retains the minimum and maximum confirmed timestamps per source timeframe. A monthly-search observation does not confirm an hourly candle. If the right boundary is away from the cutoff, only the remaining interval is checked within the existing 16-request budget. An empty or unusable tail response leaves `unknown`; repeating a truncated response does not prove that no later candles exist. Exact endpoint candles from different pages establish `known` even if an intermediate page is empty. For a global start, the oldest monthly timestamp defines a verification window on the source timeframe. Earlier months are requested separately. A candidate without confirmed coverage back to the beginning of Unix timestamp space remains `unknown`. The Bybit Spot documentation does not guarantee absence of earlier history after an empty or shortened response. |

Generic CCXT probes request one candle at each examined opening. For a fixed
step `tf` and opening `T`, Bitget recent uses an inclusive right bound
`T <= end < T + tf`; Bitget history uses an exclusive bound
`T < end <= T + tf`. These bounds keep the examined candle inside the page
without allowing its neighbour to displace it.

Start-only routes, calendar probes and compatible fallbacks with opaque native
parameters keep CCXT's own request construction, which may supply a right bound
itself. The response is still checked for the exact opening and verified series;
an unsuitable row or unconfirmed series identity leaves `unknown`. When valid
custom bounds exclude the examined opening, no candle HTTP request is sent.
CCXT's local parameter validation still runs, and its errors remain visible.
Verified generic routes also check the API namespace and effective selectors.
A change to the prepared method or URL during one candle request leaves that
edge unconfirmed, including changes made by HTTP redirects.
Generic Bybit witnesses require matching response symbol and category fields.
Explicit Bitstamp pair and Binance Options interval fields must agree with
the canonical market or source timeframe.

Timestamps are checked for interval membership, ordering, uniqueness and
alignment. Zero volume is valid. Rows with NaN, missing fields, nonpositive
prices, negative volume or broken OHLC invariants do not confirm a candle.
A shortened Bybit page alone does not end the search; an empty or stalled page
breaks the proof. Sources with custom CCXT parameters use the general strategy,
since parameters can change the series or time grid.

Monthly, quarterly, yearly and weekly results are based on daily observations.
For a closed period with fixed dates, real first and last daily candles are
checked. Live mode includes periods with observed daily candles, subject to
`with_incomplete_bar`. Global flex, like ordinary OHLCV in that mode, requires
complete endpoint periods.

Native detection uses up to 16 candle requests. With a cold pool and a unified
symbol, CCXT Spot makes one additional market lookup by symbol. The general
CCXT path limits market loading, CCXT retries and HTTP redirects to a combined
budget of 16 HTTP sends. Its isolated standard Requests transport disables
automatic retries below CCXT so that each attempt consumes the budget.
A bounded synthetic result examines at most four pairs
of endpoint periods, with up to three strategies per step. The total upper
bound is therefore 204 requests. Binance uses the configured `request_timeout`;
ordinary public CCXT Spot methods use the CCXT client's timeout. Bybit requests
up to 1000 candles per page, subject to the source limit.

The cache of a proven global left boundary lasts one UTC hour and is bound to
the source instance, market, instrument, source timeframe and requested
timeframe. The right boundary requires a fresh response on every call that
uses a proven left boundary.

Bybit's backward traversal stops searching left once the exact lower timestamp
has been confirmed in the current call. The remaining budget checks the tail.
A regression with 49 hourly candles and a page limit of 2 confirms both ends
in four requests, even when the first broad page is truncated to candles 47
and 46. If the tail response does not confirm candle 48, the result stays
`unknown`.

Official protocols: [Binance Spot](https://developers.binance.com/en/docs/products/spot/rest-api),
[Bybit Kline](https://bybit-exchange.github.io/docs/v5/market/kline) and
[Bybit Instruments](https://bybit-exchange.github.io/docs/v5/market/instrument).

## Commands

```bash
python -m pytest -q tests/history_bounds/ tests/adapters
python -m pytest --collect-only -q tests/network/test_history_bounds.py
```

For an explicit network check, start with the bounded February 2024 range:

```sh
python -m pytest -q tests/network/test_history_bounds.py::test_february_2024_hourly -m network --run-network
```

These are three Spot cases. After they pass, run the five broader checks
separately: two global Binance cases, two Binance cases before listing and
one Bybit case with an unproven start.

```sh
python -m pytest -q tests/network/test_history_bounds.py -k 'not test_february_2024_hourly' -m network --run-network
```

Explicit file selection also works through `pytest.main([...])`. Without
selecting this file, `-k history_bounds` or an explicit marker expression,
collection of `tests/network` retains the eight source smoke cases.

Collection and ordinary execution use the shared network guard.
The [network flag](network-tests.md) enables access only for marked cases.
Time and request-count limits apply to the bounded range too. Retain the
revision, versions, UTC observations, exact arguments, request counts,
status evidence, raw output and JUnit. A transport error during an explicit
run is a test failure. Before using real APIs, local replay checks the path
from source through `history_bounds` and OHLCV to SQLite and offline rereading.

When selecting all of `tests/network`, `-m network` and `-m '(network)'`
select the same 16 node IDs: eight smoke and eight history checks. Use the
explicit files and selectors above for separate stages. Without explicit
history selection, the eight smoke cases remain. A real smoke run of every
source is required before releasing a version.
