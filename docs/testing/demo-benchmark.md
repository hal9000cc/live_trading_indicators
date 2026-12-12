# Demonstration benchmark

The [benchmark notebook](../../benchmarks.ipynb) runs the full
`lti.indicators_list()` catalogue on a year of Binance spot ETHUSDT quotes
(`2021-01-01` through `2021-12-31` UTC, an expected grid of 31,536,000 one-second
candles). It uses the standard LTI quotation database from your configuration.
LTI reuses candles already in the database and downloads missing quotes as needed.

Install the base package in your Jupyter environment, open the notebook and
choose **Restart & Run All** in the standard Python kernel. The annual run needs
substantial storage and memory, plus network access if quotes are missing.
Keep executed copies outside the repository and label timings with the actual
date range and bar counts.

The notebook prints the hardware first (CPU model, RAM type and storage type on a
best-effort basis; whatever the operating system cannot confirm stays `unknown`
and is never guessed). Each row reports the indicator name, timeframe, actual
output bar count, seconds and the explicitly passed parameters. Nine indicators
receive the parameters their API requires; all others use library defaults.
`OHLCVM` and `VolumeClusters` run on `1h` bars with their default `1m` inputs
and report the actual input counts. The `OHLCV` row measures the cold load.
Indicator timers start after their inputs are loaded. Failures are reported as
errors. After each calculation, the notebook releases the result, resets the LTI
cache and runs garbage collection. SQLite quotes stay available for the next load.
