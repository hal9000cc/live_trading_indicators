# Demonstration benchmark

The root [benchmark notebook](../../benchmarks.ipynb) is a simple demonstration:
one year of Binance spot ETHUSDT one-second candles (`2021-01-01` .. `2021-12-31`
UTC, an expected grid of 31,536,000 bars) calculated through the whole dynamic
`lti.indicators_list()` catalogue. It uses the standard LTI configuration and the
user's regular quotation database. It sets no database, cache or folder paths,
creates no private store and copies no data: candles already in the database are
reused by LTI itself, and normal downloading of missing keys stays available.

Install the package, open the notebook and choose **Restart & Run All** in a
standard kernel. No repository `tools`/`tests`, launcher, `PYTHONPATH` or extra
dependencies are involved. The annual profile needs substantial network, storage
and memory, so it is executed by the user on their own host. The committed
notebook carries no outputs, so this repository claims no annual measurement;
keep any executed copy outside the repository and never publish small-run
timings as annual results.

The notebook prints the hardware first (CPU model, RAM type and storage type on a
best-effort basis; whatever the operating system cannot confirm stays `unknown`
and is never guessed). Each row reports the indicator name, timeframe, actual
output bar count, seconds and the explicitly passed parameters. Nine indicators
receive the parameters their API requires; all others use library defaults.
`OHLCVM` and `VolumeClusters` aggregate a `1m` lower timeframe, so they run as a
separate honest `1h` group with their real defaults and actual input counts.
Input candles are preloaded outside every calculation timer (for `OHLCV` itself
the cold load is the measured operation). A failing indicator is printed as an
error, not as a measurement. After each calculation, including a failed one, the
result is released with `del`, `Indicators.reset()` and `gc.collect()`; the
SQLite data stays available for the next preload.
