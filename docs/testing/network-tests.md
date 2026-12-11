# Adapter and public API tests

## Offline checks

Adapter tests replace HTTP responses and the CCXT client at the external
boundary. Real LTI components handle request parameters, pagination, retries,
decoding, aggregation and SQLite caching. Expected OHLCV values are independent.

```sh
python -m pytest tests/adapters -q
python -m pytest tests/network --collect-only -q
python -m pytest tests/network -q -rs
```

The last command skips real network tests with an explicit reason.
Collection neither creates network clients nor sends requests. The
[shared guard](test-environment.md) is active from pytest startup;
`--run-network` enables access only for marked tests during execution.

## Real sources

| Source ID | LTI source | Instrument |
| --- | --- | --- |
| binance_spot | binance | ethusdt |
| binance_usdm | binance | um/ethusdt |
| binance_coinm | binance | cm/ethusd_perp |
| ccxt_binance | ccxt.binance | ETH/USDT |
| ccxt_binanceusdm | ccxt.binanceusdm | ETH/USDT:USDT |
| ccxt_binancecoinm | ccxt.binancecoinm | ETH/USD:ETH |
| ccxt_bybit | ccxt.bybit | ETH/USDT:USDT |
| ccxt_bitget | ccxt.bitget | ETH/USDT |

Each source has a small smoke case using six closed hourly bars from yesterday
in UTC. Checks cover time, boundaries, float64, finite values, positive prices,
nonnegative volume and OHLC invariants. Empty bars are not restored. An
unavailable source fails the real run rather than becoming a successful skip.

Run the following separately in a clean checkout of the release candidate:

```sh
candidate_sha=$(git rev-parse HEAD)
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/network/test_smoke.py --run-network -m network -o junit_family=xunit2 --junitxml=.pytest_cache/network-report.xml
python tools/testing/check_network_report.py .pytest_cache/network-report.xml --expected-commit "$candidate_sha"
```

Selecting the file explicitly limits the run to eight smoke cases. Selecting
the entire directory with `-m network` also includes history-bound checks.
Both commands must succeed. The checker requires every source, valid properties
on each testcase and the matching source revision. It rejects skips,
failures/errors and damaged or incomplete XML. Exit codes are 0 for a valid
report, 1 for rejection and 2 for invalid arguments.

Retain JUnit, logs, dependency versions and exit codes. A changed candidate
needs a new run. Offline adapter tests and synthetic XML check infrastructure,
not exchange availability.

## Measuring pagination on a closed day

Use a public test marked `network` with `--run-network` and a temporary
`TestEnvironment`. Choose a finished UTC day with a complete hourly series
for the source. Request a short slice through the normal `Indicators.OHLCV`
path. A cold read can load the full UTC day to populate SQLite before
returning the slice. Plan for that day of data and verify both ranges.

Set a small `limit` in CCXT `exchange_params`, or temporarily lower
native Binance `REQUEST_BAR_LIMITS` in the test process. Capture actual
HTTP requests and complete responses, including the endpoint, effective time
bounds, interval, limit and status. Verify that multiple candle requests
advanced across the day. A narrower request at the same left edge can recover an
omitted prefix within one page. Account for it separately from page
advancement. Set per-case and overall request and elapsed-time budgets
before running. Count discovery, prefix reads, retries, redirects and the
control read. Stop the diagnostic when it reaches a budget.

Keep the raw responses, the accepted adapter rows before caching, an
independent public reading of the same closed interval, and the persisted
SQLite rows. Obtain the control without using the paginated path or its
cache. Match instrument, market type, timeframe and candle type before
comparing. Compare the accepted day with the control for exact ordered
opening times and all OHLCV values. Require a raw witness for each accepted
row and match every raw occurrence within the compared window to the control,
including every repeated opening from overlapping responses.
Check the rows on both sides of each page seam and retain their request IDs.
For the Coin-M pair above, compare native Binance volume in contracts
with raw field 5 and CCXT inverse base-asset volume with raw field 7, using
zero-based field indices.

Close the writer and open the temporary SQLite database again with network
access blocked. Verify the stored day key and decoded OHLCV, then request the
slice and full day from fresh indicator instances. Confirm cache reads and
zero datasource calls. Keep the commands, UTC timestamps, candidate SHA,
dependency versions and observations with the run artifacts. Run the release
smoke and its report checker separately with their normal settings.

## History bounds

The separate `tests/network/test_history_bounds.py` suite checks
[evidence of the available range](history-bounds.md). Select its file,
`-k history_bounds` or an explicit network marker expression to run it.
Ordinary collection of `tests/network` retains only the smoke suite.
The history-bound guide lists commands for three bounded and five broader
cases separately. Start with the bounded range before wider requests, and
record request counts, UTC observation times and actual responses.
