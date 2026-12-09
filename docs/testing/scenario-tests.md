# Scenario tests

The `tests/scenarios/` suite exercises the public API with local quotes.
Start with the small end-to-end scenario:

```sh
python -m pytest tests/scenarios/test_small_path.py -q
python -m pytest tests/scenarios -q
```

## Structure

`tests/support/source.py` provides a local source, and
`tests/support/clock.py` provides a controlled clock. Only the external quote
retrieval boundary is replaced. LTI processing, aggregation, restoration,
indicator calculations and SQLite use the real library components.

| Group | Behavior |
| --- | --- |
| Intervals | Fixed dates, flex and live modes, inclusion of an incomplete bar |
| Calendar | Day, week, month, quarter and year boundaries |
| Gaps | Empty-bar limits, restoration and missing data |
| Ranges | Input expansion for warmup and the exact output interval |
| Updates | Repeated live calls, request budgets and closed-bar stability |
| Cache | Read/write compatibility and independence of instances and keys |
| Clusters | Consistent OHLCVM and VolumeClusters aggregation |

Tests compare values with manual expectations and check time boundaries,
shape, dtype and NaN. `tests/scenarios/legacy_indicator_cases.json` retains
the input parameters of the original temporal scenarios; expectations are
not derived from LTI's actual output.

`tests/scenarios/test_small_path.py` is a quick check of the working path
before a wider run. It does not replace the full suite or measure performance
at scale. See [test-environment.md](test-environment.md) for isolation and
[final-validation.md](final-validation.md) for full validation.
