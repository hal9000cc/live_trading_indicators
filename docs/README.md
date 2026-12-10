# Documentation

## Using the library

- [Package overview and API examples](../README.md).
- [Published Jupyter notebooks](examples/notebooks.md): installation and standalone execution.
- [Indicator showcase](examples/showcase.md): chart inputs and display windows.

## Development and testing

These guides apply to a Git checkout. Installing the library or running a
published notebook does not require the test infrastructure.

- [Development environment and test commands](development.md).
- [Test isolation and network policy](testing/test-environment.md).
- [Core checks](testing/core-tests.md), [indicator checks](testing/indicator-tests.md)
  and [scenario checks](testing/scenario-tests.md).
- [pandas input ownership](testing/pandas-source-regression.md).
- [History bounds](testing/history-bounds.md) and [VolumeClusters](testing/volume-clusters-regression.md).
- [Network adapter tests](testing/network-tests.md).
- [Full offline validation](testing/final-validation.md).
- [Standalone notebook verification](testing/standalone-notebooks.md).
- [Reference data](testing/reference-inventory.md), [test locations](testing/test-migration-map.md)
  and the [historical generator replay](testing/source-contexts.md) (maintenance).
