# Test locations

Tests are grouped by behavior:

| Directory | Purpose |
| --- | --- |
| `tests/core/` | Arguments, shared calculations, OHLCV, caches and presentation |
| `tests/indicators/` | Reference and manual indicator checks |
| `tests/scenarios/` | Ranges, calendar, gaps, flex and live modes |
| `tests/adapters/` | Offline source response handling |
| `tests/network/` | Explicitly enabled public API requests |
| `tests/infrastructure/` | Isolation, network guard and report validation |
| `tests/testdata/` | Offline checks of the reference preparation tools |
| `tests/source_contexts/` | Runner tests for the maintenance-only generator replay |
| `tests/*_regression/`, `tests/history_bounds/` | Focused public API regressions |

The manifest and `tests/indicators/archive_partition.py` define archive membership.
Original temporal scenario parameters are retained in
`tests/scenarios/legacy_indicator_cases.json`.

## Original pointer files

The following files at the root of `tests/` no longer contain executable tests.
The table shows where to find their calculations and scenarios; the offline
completeness checker also reads it. Files that still contain executable tests
are collected directly by pytest.

| Original file | Current checks |
| --- | --- |
| `tests/test_ADL.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_ADX.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_ATR.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_Aroon.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_Awesome.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_BollingerBands.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_CCI.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_Chandelier.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_EMA0.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_Ichimoku.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_Keltner.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_MA.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_MACD.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_MFI.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_OBV.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_ROC.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_RSI.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_SMA.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_TEMA.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_TRIX.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_VolumeOsc.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_calendar_ccxt.py` | `tests/adapters/test_calendar_adapter.py`, `tests/scenarios/test_clusters.py` |
| `tests/test_ccxt.py` | `tests/adapters/test_ccxt_public.py` |
| `tests/test_ccxt_others.py` | `tests/adapters/test_ccxt_sources.py` |
| `tests/test_downloads.py` | `tests/adapters/test_download_history.py` |
| `tests/test_parabolic_SAR.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_stochastic.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_supertrend.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_vwap.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_vwma.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |
| `tests/test_williams_r.py` | `tests/indicators/`, `tests/scenarios/test_indicator_ranges.py` |

See the [indicator](indicator-tests.md), [scenario](scenario-tests.md) and
[full validation](final-validation.md) guides for commands and coverage.
