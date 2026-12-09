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

## Additional checks

Manual examples test formulas on small, understandable inputs. Plot tests use
Matplotlib without a graphical interface and inspect series, labels and Figure
artists. Individual indicator suites supply explicit expectations and boundary
cases. Archive membership is defined in `tests/indicators/archive_partition.py`;
the original endpoint regressions remain in `tests/test_ZigZag.py`.

Range, flex and live tests belong to the [scenario suite](scenario-tests.md).
Overall completeness is checked against
[JUnit and the current collection](final-validation.md), rather than a historical
test count.
