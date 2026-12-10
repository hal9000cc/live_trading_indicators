# Core library tests

The `tests/core/` suite checks mechanisms shared by the indicators.
Prepare the environment using the [development guide](../development.md).

```sh
python -m pytest tests/core -q
```

## Coverage

| Area | Checks |
| --- | --- |
| Arguments and time | `Indicators` call forms, symbols, timeframes, dates, ranges and exception messages |
| OHLCV | Gap validation and restoration, data boundaries, types and output series |
| Calculations | Shared numeric functions and small examples with independent expectations |
| pandas | Ownership of input memory and protection of the original DataFrame |
| Cache | UTC keys, SQLite reads, error handling and preservation of existing data |
| Presentation | Plot metadata, volume labels, indicator lookup and help |

Small examples use explicit expected values or independent arithmetic. A test
must not use the function under test to produce its own reference. Time,
shape, NaN and finite values are checked separately.

For a DataFrame datasource the table itself defines the working period. The
constructor accepts no `time_begin`/`time_end` other than `None` and no
`with_incomplete_bar=True`; passing either is an expected error named by the
parameter. Positive tests request sub-ranges through the public `OHLCV` and
indicator calls instead, and online datasource constructors keep their legal
date arguments.

The shared infrastructure redirects configuration, logs and quotation storage
to temporary directories and blocks network access. Cache tests use real
SQLite; legacy file caches are not used as a source of quotes.

A separate performance test is marked `benchmark` and excluded from the
ordinary command. Its result does not replace correctness checks.
[Scenarios](scenario-tests.md), [reference indicator calculations](indicator-tests.md)
and [pandas memory ownership](pandas-source-regression.md) have separate suites.
