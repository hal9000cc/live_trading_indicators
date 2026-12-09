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

## History bounds

The separate `tests/network/test_history_bounds.py` suite checks
[evidence of the available range](history-bounds.md). Select its file,
`-k history_bounds` or an explicit network marker expression to run it.
Ordinary collection of `tests/network` retains only the smoke suite.
The history-bound guide lists commands for three bounded and five broader
cases separately. Start with the bounded range before wider requests, and
record request counts, UTC observation times and actual responses.
