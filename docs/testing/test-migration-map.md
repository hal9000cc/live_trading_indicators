# Где находятся тесты

Тесты сгруппированы по проверяемому поведению:

| Каталог | Назначение |
| --- | --- |
| `tests/core/` | Аргументы, общие вычисления, OHLCV, кэш и представление |
| `tests/indicators/` | Эталонные и ручные проверки индикаторов |
| `tests/scenarios/` | Диапазоны, календарь, пропуски, flex и live |
| `tests/adapters/` | Обработка ответов источников без сети |
| `tests/network/` | Явно включаемые запросы к публичным API |
| `tests/infrastructure/` | Изоляция, сетевой guard и проверка отчётов |
| `tests/testdata/`, `tests/source_contexts/` | Подготовка эталонов и воспроизведение генератора |
| `tests/*_regression/`, `tests/history_bounds/` | Предметные регрессии публичного API |

Точный состав архивных сравнений задают manifest и
`tests/indicators/archive_partition.py`. Исходные параметры временных сценариев
сохранены в `tests/scenarios/legacy_indicator_cases.json`.

## Исходные файлы-указатели

Перечисленные ниже файлы в корне `tests/` больше не содержат исполняемых тестов.
Таблица показывает, где искать соответствующие расчёты и сценарии; её также
читает проверка полноты автономного набора. Файлы с оставшимися исполняемыми
тестами собираются pytest непосредственно.

| Исходный файл | Текущие проверки |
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

Инструкции по [индикаторам](indicator-tests.md), [сценариям](scenario-tests.md)
и [полному запуску](final-validation.md) описывают команды и границы проверок.
