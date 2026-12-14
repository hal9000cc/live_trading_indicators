# Demonstration benchmark

The [benchmark notebook](../../benchmarks.ipynb) runs the full
`lti.indicators_list()` catalogue on a year of Binance spot ETHUSDT quotes
(`2021-01-01` through `2021-12-31` UTC, an expected grid of 31,536,000 one-second
candles). It uses the standard LTI quotation database from your configuration.
LTI reuses candles already in the database and downloads missing quotes as needed.

Install the base package in your Jupyter environment, open the notebook and
choose **Restart & Run All** in the standard Python kernel. The annual run needs
substantial storage and memory, plus network access if quotes are missing.
The saved output shows a full-year run. Keep your reruns in separate files
and label timings with the actual version, date range and bar counts.

The notebook prints the hardware first (CPU model, RAM type and storage type on a
best-effort basis; whatever the operating system cannot confirm stays `unknown`
and is never guessed). Each row reports the indicator name, timeframe, actual
output bar count, seconds and the explicitly passed parameters. Eight indicators
require calculation arguments beyond symbol and timeframe (EMA, MA, MACD, RSI,
SMA, TEMA, TRIX and VWMA). The benchmark passes explicit arguments to those
eight and to CCI, which uses `period=14` for comparison across releases. All
other entries use library defaults.
`OHLCVM` and `VolumeClusters` run on `1h` bars with their default `1m` inputs
and report the actual input counts. The `OHLCV` row measures the cold load.
Indicator timers start after their inputs are loaded. Failures are reported as
errors. After each calculation, the notebook releases the result, resets the LTI
cache and runs garbage collection. SQLite quotes stay available for the next load.

## Comparing releases

Use the same notebook revision, input candles, parameters, dependencies and
machine for both versions. Verify the imported library version and source files
before measuring. First run the complete process on a small input, including
saving outputs, checking them, stopping the kernel and cleaning up temporary files.

Start one fresh kernel for each version, then run all notebook cells four times
consecutively in that kernel. Preserve Numba's compiled specializations and cache
between passes. The first of the four passes is the warmup; do not add another
warmup pass. Check that no Numba compilation occurs in passes 2–4. Continue to
release each result, reset the indicator result cache and run garbage collection
as the notebook does, so each timing performs the calculation again.

Save all eight executed notebooks and every original timing. For each comparable
row, including OHLCV, compare the arithmetic means of passes 2–4. Report the
timeframes, parameters and actual bar counts, and investigate every increase above
5%. Keep first-call compilation measurements separate from the warmed comparison;
do not replace measured values with diagnostic timings or silently omit outliers.
