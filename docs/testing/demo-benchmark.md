# Checking the demonstration benchmark

The root [benchmark notebook](../../benchmarks.ipynb) is prepared for Binance
spot ETHUSDT one-second candles over 2021: an expected grid of **31,536,000**.
It has no committed annual outputs. Run that profile on your own host when its
network, storage and memory requirements are acceptable. A small run establishes
correctness of the exercised path, not annual performance or memory fit.

For a bounded check, use a separate copy with only `profile = "small"` changed.
Execute it with **Restart & Run All** in a standard kernel using the package
installation described in the notebook. Repeat with wheel and editable installs.
Keep the executed notebooks separately; do not publish their timings as annual
results. The small profile loads two days, measures the second day, and exercises
the entire indicator catalogue, including the separate hourly group.

Each indicator uses its API defaults or the explicitly printed required
parameters. Input preparation precedes calculation; the OHLCV baseline measures
its cold load. After each calculation the notebook releases the result, calls
`Indicators.reset()` and collects garbage. SQLite data remains available for the
next preload. This permits memory reuse; it does not guarantee a lower RSS.
Hardware reports CPU, storage type and RAM type when available, without requiring
new dependencies or guessing physical details of a virtual machine.

The stdlib-only checker reads saved outputs and never executes the notebook,
imports LTI, opens SQLite, or changes the evidence. Run from the repository root:

```sh
python3 -B tools/notebooks/benchmark_check.py verify \
  --evidence "$benchmark_evidence" --require-current-source
```

Set `benchmark_evidence` to a directory containing `manifest.json` with two run
entries: `mode` (`wheel` or `editable`), `profile` (`small`), `case` (the run's
subdirectory), and `output.path` (the executed notebook relative to that case).
The checker reads `LTI_BENCH`, `LTI_INPUT`, `LTI_ROW` and `LTI_SUMMARY` lines from
notebook stream outputs. It requires the complete built-in catalogue, successful
rows, the small profile, consistent counts/timeframes, finite nonnegative timings
and no error outputs. Warmup inputs may exceed the measured results: for this
small, the hourly group loads 48 hours and returns 24 measured outputs.
`--require-current-source` compares code cells with the root notebook, allowing
only the explicit profile selector change; it does not require outputs to match
an unexecuted annual notebook.

For basic negative controls, copy just the manifest and executed notebooks to a
scratch directory. Remove one catalogue row, add an error output, and change the
profile, separately. Each modified copy must fail; the original must pass.
This is a smoke check, not an attestation system for processes, receipts or files.
Preserve databases, inputs and previous outputs independently of runtime cleanup.
