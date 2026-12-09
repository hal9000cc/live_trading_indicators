# Test reference data

The main corpus is stored in `tests/data/reference/current-processing/`.
Its `manifest.json` links input quotes, expected results, calculation parameters
and comparison policies. Arrays are stored in NPZ, so ordinary tests need
neither a market-data download nor an external generator.

## Contents

| Data | Purpose |
| --- | --- |
| `datasets` in the manifest | Input OHLCV files, ranges, timeframes and provenance |
| `cases` in the manifest | Indicator, parameters, output fields, expected-value file and tolerances |
| Checksums | Validation that inputs and expected arrays have not changed |
| Provenance metadata | Links to source data and the corpus preparation version |

Exact identifiers and checksums are stored in the manifest and validated by
the tools. They do not need to be copied into commands in this guide.

## Validation and use

From the checkout root with test dependencies installed:

```sh
python -m tools.testdata validate tests/data/reference/current-processing/manifest.json
python -m pytest tests/indicators/test_reference_contract.py tests/indicators/test_reference_mutation.py -q
```

`tests/support/reference.py` validates references, schema, checksums, array
shapes and types. The loader returns immutable inputs and expectations;
comparisons check time, NaN and finite values separately, following each field's
policy.

Tests must not recalculate expectations with the current library or rewrite
the corpus after a mismatch. Mutation checks modify only copies and confirm
that comparisons detect corruption.

## Preparing new data

`python -m tools.testdata --help` describes the separate preparation stages.
External data acquisition is explicit and separate from offline tests.
When adding a corpus, retain its inputs, provenance, parameters, independent
expectations and comparison policy. Reproducing the historical generator is
described in [source-contexts.md](source-contexts.md).

See [test-migration-map.md](test-migration-map.md) for test locations and
[indicator-tests.md](indicator-tests.md) for archive comparisons.
