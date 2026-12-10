# Indicator tests

The suite compares public API results with stored references and independent
manual examples. Use an active environment with the `test` extra, as described
in the [development guide](../development.md).

```sh
python -m pytest tests/indicators -q
```

## Reference comparisons

The corpus is described by `tests/data/reference/current-processing/manifest.json`.
The loader in `tests/support/reference.py` validates files and metadata, then
provides immutable input data and expected results. Comparisons cover:

- the time axis, shape and dtype;
- NaN positions, including warmup;
- finite values with each field's tolerances from the manifest;
- all declared output series of the indicator.

Tests do not regenerate expectations with the current LTI. Mutation checks
alter copies of a result deliberately and verify that comparisons detect the
error. See [reference data](reference-inventory.md) for the corpus structure.

## Date ranges for DataFrame sources

`Indicators(dataframe)` takes no dates: the table defines the working period, and
setting `time_begin`, `time_end` or `with_incomplete_bar=True` for a DataFrame
source is a parameter error. Manual examples therefore build the pool from the
whole table and request the desired range from the public indicator call, for
example `pool.SMA(time_begin, time_end, period=period)`. The prohibition is a
separate negative scenario on an otherwise valid frame: it checks the exception
class, the named parameter and every accepted date spelling, and it verifies
that `None` and omitted bounds remain allowed. Online and native sources keep
their legal constructor dates; these tests do not describe them.

## Additional checks

Manual examples test formulas on small, understandable inputs. Plot tests use
Matplotlib without a graphical interface and inspect series, labels and Figure
artists. Individual indicator suites supply explicit expectations and boundary
cases. Archive membership is defined in `tests/indicators/archive_partition.py`.
The frozen split of the original 721 indicator node IDs into active mandatory and
deferred ZigZag sets, together with the single accepted SMA node-ID migration, is
recorded in `tests/indicators/deferred_partition_inventory.json` and re-checked
against the actual collection. Later ordinary nodes are covered by full-run report
completeness rather than by that frozen set.

Range, flex and live tests belong to the [scenario suite](scenario-tests.md).
Overall completeness is checked against
[JUnit and the current collection](final-validation.md), rather than a historical
test count.
