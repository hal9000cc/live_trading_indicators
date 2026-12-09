# Documentation

## Using the library

- [Package overview and API examples](../README.md).
- [Published Jupyter notebooks](examples/notebooks.md): installation requirements and standalone execution.
- [Indicator showcase](examples/showcase.md): chart inputs and examples.

## Development and testing

- [Development environment and test commands](development.md).
- [Test isolation and network policy](testing/test-environment.md).
- [Core checks](testing/core-tests.md), [indicator checks](testing/indicator-tests.md)
  and [scenario checks](testing/scenario-tests.md).
- [pandas input ownership regressions](testing/pandas-source-regression.md).
- [History bounds](testing/history-bounds.md) and [VolumeClusters regressions](testing/volume-clusters-regression.md).
- [Network adapter tests](testing/network-tests.md).
- [Full offline validation](testing/final-validation.md).
- [Standalone notebook verification](testing/standalone-notebooks.md).
- [Optional persistent Jupyter environment](examples/jupyter.md) for developers.

## Reference preparation and historical reports

The [reference inventory](testing/reference-inventory.md),
[migration map](testing/test-migration-map.md),
[test-size report](testing/test-size-report.md) and
[source-context checks](testing/source-contexts.md) retain provenance and measurements
for their recorded revisions. Their dated results do not describe the status of a new run.
External VM evidence paths in those reports are archive references, not installation prerequisites.

Internal task briefs and approval records are not user guides. Earlier copies remain
in Git history; removing a brief does not remove its implementation or regression tests.
