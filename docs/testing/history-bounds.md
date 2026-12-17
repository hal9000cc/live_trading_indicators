# Available history bounds

`Indicators.history_bounds(symbol, timeframe, *, cache_only=False, refresh=False)`
uses the pool's original dates and a single UTC timestamp. The end is inclusive.
Opening times are `numpy.datetime64[ms]`.

| Status | Evidence | Returned openings |
| --- | --- | --- |
| `known` | Both edges | First and last, equal for a single candle |
| `partial` | One edge in cache-only mode | The proven opening and `None` for the other edge |
| `empty` | Proven absence across the interval | Two `None` values |
| `unknown` | Insufficient evidence | Two `None` values |

Source exceptions and argument errors remain exceptions.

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

In network mode, each result's `domains` lists the request hostnames in
first-attempt order, including subdomains and removing repeats. It covers
market discovery and candle requests, including DNS, connection and timeout
failures before an HTTP response. `failed_domain` identifies the failed
request host when the transport can determine it. It is otherwise `null`.
Pairs with no attempts and all tape results have an empty `domains` list.
The console also prints a single deduplicated list across the selected pairs.

```text
binance:spot [connection_error] request hosts: catalog.example.test; failed request host: catalog.example.test
bybit:spot [timeout] request hosts: markets.example.test, candles.example.test; failed request host: candles.example.test
Request hosts (all pairs): catalog.example.test, markets.example.test, candles.example.test
```

Share the hostname and status when investigating access. A pair can contact
several hosts successfully before one request fails. Network errors report the
exception type alongside the status, with request URLs, headers and response
bodies omitted.

Review the deterministic Python fragment and transfer each confirmed `NEW`
or `CHANGED` value to the `history` property of that exchange and market
in `datasources/ccxt_capabilities.py`. Add a market entry if the pair is
absent and preserve its manually maintained properties. `HISTORY_CAPABILITIES`
exposes the measured fields to the checker, so a market with manual properties
and no prior measurement still appears as `NEW`.

### Conflicting exchange parameters

LTI reserves instrument, timeframe, and window selectors for the public
`symbol`, `timeframe`, `time_begin`, and `time_end` arguments. Remove native
overrides for these choices from `exchange_params` when upgrading, even if
their values match. Public quote and history bounds reads raise
`LTIExceptionBadParameterValue` with the reserved key and its LTI argument
before serving cached data or requesting candles.

The common list applies to all CCXT exchanges, including routes that ignore
a reserved field and exchanges without market-specific rules. For example,
Binance Spot rejects `instId` and Bitget Classic Spot rejects `interval`.
The adapter properties also reserve fields with route-specific roles. KuCoin
Spot reserves `type` as a period in Classic mode and checks it as a market
family selector in UTA mode. Coinbase reserves `product_id`. Hyperliquid
reserves the entire `req` object. Unreserved fields still go to CCXT on a
cache miss. LTI supplies its own page boundaries to the exchange.

**Cache limitation.** An unrecognized CCXT field may change the instrument,
timeframe or window sent to the exchange without changing LTI's series key.
For example, a native end timestamp can truncate a day. Missing candles
may then be filled and cached as if LTI had requested the full day.
This can also affect the evidence used by `history_bounds()`. See the
[cache key and unsafe Derive and MyOKX overrides](../../README.md#ccxt-quotation-cache-limits).

Bitget checks the effective product against the resolved market on routes
that use it. Classic Spot ignores the product selector and can reuse its
cached data. KuCoin and kucoinfutures UTA resolve `defaultPrice` and
`price` through the same client rules before choosing a cached series.
An ambiguous market or route can produce `unknown` bounds.

## Candle rules

Timestamps are checked for interval membership, ordering, uniqueness and
alignment. Zero volume is valid. Rows with NaN, missing fields, nonpositive
prices, negative volume or broken OHLC invariants do not confirm a candle.
A shortened Bybit page alone does not end the search; an empty or stalled page
breaks the proof. Sources with custom CCXT parameters use the general strategy,
since parameters can change the effective candle series.

Monthly, quarterly, yearly and weekly results are based on daily observations.
For a closed period with fixed dates, real first and last daily candles are
checked. Live mode includes periods with observed daily candles, subject to
`with_incomplete_bar`. Global flex, like ordinary OHLCV in that mode, requires
complete endpoint periods.

## Caching

A proven global start is stored in the quotation database and has no TTL.
The key includes the source, market, instrument and native candle timeframe.
Weekly and calendar results share the daily proof. The first daily opening is
a candidate for an aggregate opening. Fixed and global flex bounds still
require the period's first and final daily candles. Custom or ambiguous CCXT
series do not share the stored Spot proof. A refresh bypasses the saved start.
Reliable contrary evidence invalidates the record and a failed refresh
propagates the source error. The right edge requires independent evidence on
every call.

In cache-only mode, a verified start can prove the left edge or that the
selected interval predates all quotes. Local raw candles can prove edges by
matching the requested openings. Filled OHLCV rows and candles outside the
interval give no evidence of an edge in that interval. An earlier valid source
candle can invalidate a stored global start without proving a replacement.
Older cached days with unknown provenance remain readable as OHLCV and
cannot establish edges or contradict a global start. A cache-only pool skips
adapter initialization and uses local quotes for OHLCV and nested indicator
reads. A cache miss raises
`LTIExceptionCacheMiss` and leaves the quotation table unchanged. A method-level
local flag applies only to that history call. An effective local flag and
`refresh=True` are incompatible.

Third-party modules with parameters bypass the shared quotation cache. For a
third-party module without parameters, the cache uses the qualified module name
and exact symbol spelling. Legacy folded symbol keys remain in SQLite and cannot
supply data for an exact external symbol.

An OHLCV window ending strictly before a verified start completes without
source requests. An earlier valid opening received during an in-flight read
revokes a contradictory start, including one saved by another pool. This
happens before any follow-up request for the missing page prefix.

CCXT quote keys combine the canonical symbol and the exact market ID returned
by the same market lookup. Different IDs can share a canonical symbol, and
different canonical symbols can share an ID. The original accepted CCXT
argument remains available for candle requests. A loaded catalogue takes
precedence over saved name mappings. When a cache miss requires market
discovery, the read resolves the original argument again and checks the chosen
series' cache before requesting candles. Market discovery and the first candle
page share the read's retry budget. LTI expects CCXT candle boundaries in UTC.
Remove `timeZone` and `defaultTimeZone` from `exchange_params`, including
`timeZone='0'` on Binance Spot. Both names raise an error in ordinary and
cache-only reads. LTI supplies UTC through the applicable adapter settings,
such as the BingX Spot request and the OKX candle interval. The current
series key excludes the time zone.

Older canonical quote days remain available to the matching canonical
request, including `BTC/USDT` for Binance Spot and `BTC/USDT:USDT` for the
linear perpetual. Release 2.1.0 could store contract candles under
`BTC/USDT`. The upgrade reads those days as Spot because their historical
route is unavailable. Raw keys without established identity, such as a
legacy Binance `BTCUSDT` key, remain isolated. These old days cannot
supply candle provenance or prove a history edge by themselves.
During upgrade, old quote blobs stay in `quotes_legacy` until accessed.
Previously recorded provenance and confirmed starts remain available for the
same series. Missing parameters are treated as defaults. Saved rows with a
known candle offset remain isolated from current UTC reads. Old candles may
already contain a mixture of prices, which the previous cache key cannot
identify.

Bybit's backward traversal stops searching left once the exact lower timestamp
has been confirmed in the current call. The remaining budget checks the tail.
A regression with 49 hourly candles and a page limit of 2 confirms both ends
in four candle pages (five CCXT fetches with a cold market lookup) when the
first broad page returns candles 47 and 46. If the tail response does not confirm candle 48, the result stays
`unknown`.

Official protocols: [Binance Spot](https://developers.binance.com/en/docs/products/spot/rest-api),
[Bybit Kline](https://bybit-exchange.github.io/docs/v5/market/kline) and
[Bybit Instruments](https://bybit-exchange.github.io/docs/v5/market/instrument).

## SQLite version 4, revision 2

The quotation database stores `version=4` and `revision=2` in `config`.
The `series` table identifies a source, canonical symbol, exact market ID,
native timeframe and normalized series parameters. Parameters are stored as
compact JSON with sorted keys and only non-default settings. For example,
the default uses `{}` and a supported mark-price series uses `{"price":"mark"}`.
`history_start` references the local series ID, and `quotes` and
`quote_origins` use that ID with the day.
`timeframe` is the duration in milliseconds, and `first_time` and
`checked_at` are UTC integer milliseconds. An absent row means the start has
yet to be proven. `quotes` and `quote_origins` add the day to that key. The
origin marker is committed with the winning quotation insert.

Market IDs and canonical names retain their exact spelling. Adapters without
a market ID use the empty string for that component of the key.

`symbol_aliases` is keyed by source, market context and input spelling.
`candidates` stores a JSON array of confirmed pairs, multiple pairs for an
ambiguity, or an empty array if the catalogue rejected the input. A verified
canonical mapping in the default context also reserves the first confirmed
ID in `legacy_market_id` for reading an old day. This keeps one old day from
joining multiple IDs when the canonical selection changes. The canonical
mapping for new requests can still change with the catalogue. Until a binding
is confirmed, an old canonical day uses a neutral market ID. A fresh quote
takes priority over an old day, even when the latter has already moved.

The v3 and 4/r1 upgrades leave the quote bytes in place. Upgrades from v1 and
v2 also perform the existing quote transformations. All required steps and the
final format pair commit together under one writer lock. After the upgrade,
moving one day and its recorded provenance uses a separate write transaction.

Run the local API and migration checks with temporary databases and the default
network guard.

```bash
python -m pytest -q tests/history_bounds tests/core/test_series_cache.py tests/core/test_cache_only.py
python -m pytest -q tests/core/test_sqlite_migrations.py
```

The migration suite checks fresh creation, v1/v2/v3/4-r1 upgrades, codec and key
preservation, current-format reopening, rollback, process interruption and
retry, simultaneous opens, and rejection of future formats.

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
