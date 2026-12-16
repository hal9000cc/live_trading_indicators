# Available history bounds

`Indicators.history_bounds(symbol, timeframe)` uses the pool's original dates
and a single UTC timestamp for the call. `known` contains two opening times as
`numpy.datetime64[ms]`. `empty` means proven absence, and `unknown` means
insufficient evidence. Both time fields are `None` for the latter two states.
Source exceptions and argument errors remain exceptions.

## Trust model

The library proves bounds only from what a public API answered for the exact
series being asked about. It never infers availability from route names,
documented retention pages or internal knowledge of an endpoint.

For generic CCXT sources an unambiguous request trusts the normalized
`fetch_ohlcv` result of the concrete exchange. The probe hands CCXT the symbol,
timeframe, left edge, page size and the caller's own untouched parameters; the
exchange builds its wire window itself. Generic probes work across exchanges
with `fetch_ohlcv` and judge the normalized candles. Each returned row must pass the candle rules below,
and only openings inside the examined window witness an edge.

This trust has one visible consequence: on a right-aligned route whose page
anchor is derived from `since + limit`, a single-candle probe of a dense series
can be answered by the neighbouring opening outside the window. Such a row is
rejected, so a bounded point probe on a dense right-aligned endpoint stays
`unknown` even though the candle exists. A window whose edges are separated by
a gap, or a route whose page includes the examined opening, proves normally.
Ordinary `OHLCV` loading is unaffected.

## Establishing bounds

| Path | Sufficient observations |
| --- | --- |
| General | Both endpoint timestamps of a bounded interval occur in real responses; one response suffices for a single timestamp. Each witness must belong to the requested market, source timeframe and candle type. An optional adapter hook can supply its own evidence. |
| Binance Spot | `startTime` selects the first suitable bar independently, and `endTime` selects the last. A response away from a requested boundary is checked with a request from the opposite direction. A global start requires the first bar found from the beginning of Unix timestamp space, a matching right-cutoff result at that bar and no predecessor at an independent right cutoff. An empty interval before listing requires a proven global boundary and a consistent empty right-cutoff result. A gap between candles can be empty when two opposing observations lie beyond its edges. |
| Bybit Spot | Exact endpoint timestamps are checked first. When necessary, backward pages use a cursor just before the page's oldest timestamp. Proving the left boundary requires reaching the request's lower limit or an already proven start. Each call retains the minimum and maximum confirmed timestamps per source timeframe. If the right boundary is away from the cutoff, only the remaining interval is checked. An empty or unusable tail response leaves `unknown`; repeating a truncated response does not prove that no later candles exist. Exact endpoint candles from different pages establish `known` even if an intermediate page is empty. |

### The Bybit Spot global start

A candle opening `T` on the requested source timeframe starts the API-visible
history when one correct successful survey of the whole scale from the
beginning of timestamps strictly up to `T` returns an empty list, and `T`
itself is confirmed by a survey of its own slot. The search runs on the source
timeframe: an existence probe over `[epoch, cutoff]` first, then halvings of
`[left, middle]`, the candidate pin `[T, T]` and the single full-prefix proof
`[epoch, T - 1]`. An empty single point inside a trading gap excludes nothing,
because every survey answers for a full interval. The right edge is always
confirmed by independent backward observations.

The boundary describes the candles the API makes available at check time.
Normal retention may hide older quotes. For the direct Bybit Spot strategy, a
successful empty list proves the prefix only when the final response belongs
to the same GET operation and to the exact `[0, T - 1 ms]` request, including
market, instrument, interval and limit. A redirect that preserves these
parameters can still provide proof. Observable clipping, an unusable
response or a missing candidate yields `unknown`. Bybit stores a newly proven
start after independently confirming the right edge.

### Request budgets

Each CCXT strategy counts calls to `exchange.fetch`. Market
loading, market lookups by symbol, every page and every CCXT retry that
re-enters the fetch seam pay into one counter. Redirect hops and transport
repeats below a single fetch are not counted. A refused call never starts.

* The base budget is 16 fetches. The direct Spot strategies can resolve a
  cold unified symbol with one lookup. The generic strategy uses a cloned
  client and counts market discovery, pagination and retries against the
  same budget as its candle probes.
* Native Binance counts up to 16 candle pages through its own `Probe`.
* A global binary search raises the limit once to
  `max(16, ceil(1.2 * ceil(log2(N))))`, where `N` is the number of one-second
  positions of the full original range from the beginning of timestamps to the
  UTC cutoff. A 50-year span needs 38; a range of 2^31 seconds allows 38 and
  2^31 + 1 allows 39. Already-spent calls count against the raised limit; the
  binary limit applies from the first existence page. The 16-call base is included.
* A strategy that runs out of budget returns `unknown` and logs the cutoff.
  It leaves any unproven start out of the cache.

A bounded synthetic result examines at most four pairs of endpoint periods,
with up to three strategy calls per step and up to 16 fetches for each bounded
CCXT strategy call. A synthetic call that starts from global bounds uses the
applicable global strategy budget first. Binance uses the configured
`request_timeout`; ordinary public CCXT Spot methods use the CCXT client's
timeout. Bybit requests up to 1000 candles per page, subject to the source
limit.

### Capabilities table

`src/live_trading_indicators/datasources/ccxt_capabilities.py` declares, per
`(exchange_id, market_type)`, whether one `limit=1` request surveys the whole
requested period (`full_range`) and which edge a limited page answers before
CCXT normalizes the row order (`SelectionOrder.FORWARD` or `BACKWARD`). The
global search dispatches on this table: `FORWARD` uses the Binance-style
direct lookup, `BACKWARD` the binary search above. Ordinary bounds calls never
probe the network to discover these values, and the SQLite schema stores none
of them. A missing entry keeps the global start unproven while bounded windows
stay provable.

Use `tools/testing/check_ccxt_capabilities.py` during CCXT upgrades or release
preparation. Local transcript replay also works offline.

```bash
python tools/testing/check_ccxt_capabilities.py --help
python tools/testing/check_ccxt_capabilities.py --tape observations.json
python tools/testing/check_ccxt_capabilities.py --network --pair kucoin:spot
```

`--tape` accepts a JSON object with a `pairs` array. Each pair supplies
`exchange`, `market` and `responses`. Each response supplies integer
`start` and `end` in UTC milliseconds, a positive integer `limit` (default 1), and
`rows` or an `error` status. The checker uses short windows at both ends
with two distinct candle openings each to measure which edge wins with
`limit=1`. Shifting each end of the wide query removes competing candles.
A positive observation at the far end of an equally wide or wider window
demonstrates reach across the tested span. Stable interior selection that
excludes independently observed candles on both sides can show clipping.
Empty, malformed and ambiguous observations can leave coverage unverified even
when the short controls establish order. The result applies to the tested
instrument, timeframe, windows and CCXT version. The wide controls use an
approximately two-year span around January 2022 and January 2024. Review
evidence for longer windows or an epoch-wide claim separately before updating
the maintained declarations.

`--network` enables live observations explicitly. Both modes print a table
and accept `--json PATH` for a strict report with `ccxt_version` and
`results`. In the report, `null` means unmeasured. Use the diagnostics to
review partial or failed comparisons. Conflicting tape records or windows
and selected pairs absent from the tape each produce an `UNVERIFIED` row.
The report path must be separate from the imported table and its file aliases.
Review the deterministic Python fragment and transfer each confirmed `NEW`
or `CHANGED` value to the `history` field of that pair's `MarketProperties`
in `datasources/ccxt_capabilities.py`. Add a market description if the
pair is absent. Keep the existing selector rules for each pair.
`HISTORY_CAPABILITIES` exposes the measured fields to the checker, so a
market with selector rules and no prior measurement still appears as `NEW`.

### Conflicting exchange parameters

Custom `exchange_params` may select a different series or grid. The probe
resolves the market within its budget, prioritizing an exact unified symbol
over an ambiguous native ID. It raises `LTIExceptionBadParameterValue` before
requesting candles when an active selector conflicts with the resolved
instrument, timeframe, market family or requested price series. The error
names the parameter and both values. Native market IDs and CCXT timeframe
codes can identify the same series. For Bitget Classic Mix, CCXT selects
`productType` before `category` and LTI checks the resulting product. KuCoin
Spot uses `type` as a period in Classic mode. In UTA mode, KuCoin's active
market selector is checked for Spot, perpetual swaps and delivery futures.
For UTA `price='mark'`, `'index'` or `'premiumIndex'`, supplying the
ordinary market ID as `symbol` conflicts with the requested price series.
Coinbase checks `product_id` against the resolved market ID and `granularity`
against the client's timeframe map. CCXT Binance Spot rejects `mark`, `index`, and
`premiumIndex` as `price` values for the Spot series. An ambiguous market
or selector yields `unknown` when no conflict can be established. These
checks apply to `history_bounds()` and cover known active selectors. The
probe relies on CCXT for other low-level parameter combinations.

## Candle rules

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

## Caching

The in-memory cache of a proven global left boundary lasts one UTC hour
and is bound to the source instance, market, instrument, source timeframe
and requested timeframe. The right boundary requires a fresh response.
On direct Bybit Spot, a valid earlier trade candle from the same source
series revokes the cached boundary, including through ordinary OHLCV loading.
An accepted source row revokes the boundary before any request to fill a
missing prefix, including when that request times out. The next bounds
call must prove the start and right edge independently.

Bybit's backward traversal stops searching left once the exact lower timestamp
has been confirmed in the current call. The remaining budget checks the tail.
A regression with 49 hourly candles and a page limit of 2 confirms both ends
in four candle pages (five CCXT fetches with a cold market lookup) when the
first broad page returns candles 47 and 46. If the tail response does not confirm candle 48, the result stays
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
one Bybit global case, which is `known` only with a proven empty full-scale
survey and otherwise `unknown` with a logged reason.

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
