# Автономные core-проверки (TASK-004)

Нормативная основа: TASK-004, согласованные spec.md (AC-05, AC-09),
architecture.md и offline-tests.md из ветки подготовки architecture.
Этот документ описывает методику и перенос, а не независимую приёмку.
Общий test-migration-map.md принадлежит TASK-001; таблица ниже предназначена
для последовательного переноса оркестратором в общий реестр.

## Данные и границы

`tests/core/inputs.py` строит входные котировки арифметически, без LTI:
open = 100 + i % 16, close = open ± 0.5, high/low выходят на 2 за тело,
volume = 10 + i % 7. Начало — 2022-07-01. По умолчанию 24 часовых бара;
для полного расчёта/графиков 96 (достаточно для Ichimoku и прогрева TEMA).
Для MA/BollingerBands есть короткие вручную заданные численные ожидания.
Ожидания OHLCV выводятся непосредственно из известных входов; ни одно
ожидание индикатора не генерируется проверяемой библиотекой.

Параметры сетевого режима проверяются реальным публичным API Binance:
единственная подмена — `urllib.request.urlopen`. Ответы содержат локальные
JSON klines или HTTP 400 и exchangeInfo. Декодирование symbol/market,
исключения, даты, разбиение по дням, SQLite, восстановление и MA настоящие.
Транспорт ограничен шестью фиксированными днями и известными хостами/путями.
Тесты не открывают сеть. Для сохранения исходных параметров минутный ряд
может содержать до 2880 входных баров (два дня); большие рыночные истории
не нужны. OHLCVM-график использует оба таймфрейма через ту же границу.

Pandas проверяется относительно входа, без онлайн-оракула, для datetime и
целых миллисекунд. LTI time — datetime64[ms], цены/объёмы — float64;
pandas может выбрать свою единицу datetime, проверяются тип и сами даты.
Категориальные signal ParabolicSAR и pivot_types ZigZag — int8 (-1/0/1),
численные выходы — float64; это проверяется раздельно.
Диапазоны передаются как np.datetime64 с явной единицей; проверки прочих
форматов дат проходят через онлайн-прокси с настоящим cast_time.
`output_series` сохраняет декларации as_source, а не вычисляет их замену.

Восстановление использует предыдущий close для всех четырёх цен пропуска,
нулевой объём сохраняется; ведущие пропуски остаются NaN. Отсутствующий
единственный бар и полностью пустой ряд дают QuotationDataNotFound.
Повтор идентичного времени нормализуется в исходный ряд, несортированное
или смещённое время очищает день. Нулевые/невалидные цены становятся
пропусками при fix_errors; проверяется весь последующий путь восстановления.

Графики вызывают настоящий plot() с Agg, проверяют свечи/объёмы и PNG,
пишут в tmp_path и закрывают figures в finally. GUI show()/паузы исключены.
Файлы BlockCache тоже только в tmp_path; 50 блоков и пять файлов сохранены,
порядок фиксирован seed, запись и два чтения используют разные экземпляры.
Отметка TASK-031: узлы формата `.ltc` позже сняты вместе с reader'ом формата
(см. карту и `test_cache_error_paths.py`); историческое описание выше не переписано.
Изоляция конфигурации, БД, логов, cwd, matplotlib/numba-кэшей и ранняя
блокировка сети наследуются от TASK-002 и здесь не модифицируются.

## Карта всех исходных узлов и assertions

Исходник таблицы — снимок 1c67b9369ff65572c2ab06055db303e1bc8dee29.
Имена слева относительны `tests/`, справа — `tests/core/`.
`preserved` сохраняет исходные assertions; `replaced` сохраняет их смысл
с локальными входами и указанными усилениями. Переданных (`transferred`)
сценариев нет: весь назначенный набор реализуется здесь.

| Старый файл / узел / варианты | Новый узел | Статус и сохранённый смысл |
| --- | --- | --- |
| test_bad_parameters.py::test_bad_source | test_bad_parameters.py::test_bad_source | preserved: BadDatasource для неизвестного модуля |
| test_bad_parameters.py::test_symbol_not_found | test_bad_parameters.py::test_symbol_not_found | replaced: HTTP 400 → настоящая metadata-валидация → SymbolNotFound; добавлен положительный контроль |
| test_bad_parameters.py::test_symbol_not_found_part | test_bad_parameters.py::test_symbol_not_found_part | preserved: неверная часть ut/ даёт SymbolNotFound до HTTP |
| test_bad_parameters.py::test_date_begin_later_date_end | test_bad_parameters.py::test_date_begin_later_date_end[True/False] | preserved: начало позже конца; добавлен вызов indicator |
| test_bad_parameters.py::test_early_date | test_bad_parameters.py::test_early_date | preserved: реальная проверка history_start, без HTTP |
| test_bad_parameters.py::test_bad_data (2018, um/ethusdt, endpoints=True) | test_bad_parameters.py::test_bad_data[20180701-um/ethusdt-True-True] | replaced: пустые котировки → QuotationDataNotFound |
| test_bad_parameters.py::test_bad_data1, первое тело (перекрыто вторым!), 2020 um/etcusdt, endpoints=False, даты в pool / indicator | test_bad_parameters.py::test_bad_data[20200115-um/etcusdt-True/False-False] | replaced: возвращены оба потерянных Python-overwrite случая, настоящий restore отвергает все NaN |
| test_bad_parameters.py::test_bad_data1, второе тело, endpoints=True, даты в pool / indicator | test_bad_parameters.py::test_bad_data[20200115-um/etcusdt-True/False-True] | replaced: оба исходных raises сохранены; матрица расширена для 2018 |
| test_input_parameters.py::test_date_indicators_int, 3 symbols × 11 TF | test_input_parameters.py::test_dates[int-pool-*] | replaced: сохранён аргумент Timeframe enum; включительный однодневный диапазон, исходная длина; добавлены время/dtype/значения period=1 |
| test_input_parameters.py::test_date_indicator_int, 3 × 11 | test_input_parameters.py::test_dates[int-indicator-*] | replaced: Timeframe enum через даты в MA |
| test_input_parameters.py::test_date_indicators_str, 3 × 11 | test_input_parameters.py::test_dates[str-pool-*] | replaced: Timeframe enum, включительный двухдневный диапазон и значения |
| test_input_parameters.py::test_date_indicator_str, 3 × 11 | test_input_parameters.py::test_dates[str-indicator-*] | replaced: Timeframe enum через даты в MA |
| test_input_parameters.py::test_timeframe_str, 1m/5m/15m/30m/1h/2h/4h/6h/8h/12h/1d | test_input_parameters.py::test_timeframe_str | replaced: сохранены все 11 строковых TF, длины; добавлен точный шаг |
| test_common.py::test_timeframe_cast | test_common.py::test_timeframe_cast | preserved: str/int час и исключение для None |
| test_common.py::test_help | test_common.py::test_help | replaced: вместо print проверяется содержимое help(2), все имена |
| test_common.py::test_list | test_common.py::test_list | preserved: ADL/RSI/VWMA; дополнительно сортировка/уникальность |
| test_common.py::test_timeframe_timedelta | test_common.py::test_timeframe_timedelta | preserved: час и пять минут |
| test_common.py::test_custom_indicator и get_indicator_out | test_common.py::test_custom_indicator, custom_double.py | replaced: реальная загрузка custom_indicators, выход double close; вход локальный, добавлены время/dtype |
| test_output_series.py::test_output_series_constants_format | test_output_series.py::test_output_series_constants_format | preserved: все 30 модулей, непустой tuple, ключи, name/type/range, min/max и порядок границ |
| test_output_series.py::test_selected_output_series_metadata | test_output_series.py::test_selected_output_series_metadata | preserved: точные декларации BollingerBands/RSI/SMA |
| test_output_series.py::test_indicator_data_output_series_and_slice | test_output_series.py::test_indicator_data_output_series_and_slice | preserved: ручной IndicatorData, metadata исходника и среза |
| test_output_series.py::test_indicator_result_contains_output_series | test_output_series.py::test_indicator_result_contains_output_series | replaced: настоящий BollingerBands, metadata/срезы; добавлены четыре ручных массива, NaN, time/dtype/fields |
| test_pandas_source.py::test_offline_source[cm/btcusd_perp,1m,first/second/concat] | test_pandas_source.py::test_offline_source, те же 3 группы × 2 формата времени | replaced: OHLCV и срез ±1h против входов, символ/TF, MACD[50:].pandas, повторное чтение |
| test_pandas_source.py::test_offline_source[um/btcusdt,1m,first/second/concat] | test_pandas_source.py::test_offline_source, те же 3 группы × 2 формата | replaced: те же assertions |
| test_pandas_source.py::test_offline_source[ethusdt,1m,first/second/concat] | test_pandas_source.py::test_offline_source, те же 3 группы × 2 формата | replaced: те же assertions |
| test_pandas_source.py::test_offline_source[um/ethusdt,1h,first/second/concat] | test_pandas_source.py::test_offline_source, те же 3 группы × 2 формата | replaced: локальная метка um/btcusdt вместо исходной um/ethusdt; OHLCV, срез ±1h и повтор; минутные данные сокращены до 192/384 баров, часовые до 24/48 |
| test_pandas_source.py::test_offline_source[btcusdt,1h,first/second/concat] | test_pandas_source.py::test_offline_source, те же 3 группы × 2 формата | replaced: то же; сравнение с сетью заменено более независимым входом |
| test_OHLCV_fix_errors.py::test_bar_data_fix_ok | test_ohlcv_errors.py::test_bar_data_fix_ok | replaced: fix_errors не меняет корректные 24 бара, все поля и время |
| test_OHLCV_fix_errors.py::test_bar_data_fix_bad, index=0/-1/3 × shift=-1/+1s | test_ohlcv_errors.py::test_bar_data_fix_bad | replaced: все шесть смещений очищают день, проверены ось/NaN/нулевой объём |
| test_OHLCV_fix_errors.py::test_bar_data_fix_skips, [0,2,3]/[1,2]/[3]/[0,5,6]/[5,6]/[-1]/[0,-1] | test_ohlcv_errors.py::test_bar_data_fix_skips | replaced: все семь случаев fix+restore, не пусто/entire или leading NaN; полные массивы до/после |
| test_check_bar_data.py::test_check_bar_data, 7 TF (1h…1d) | test_check_bar_data.py::test_check_bar_data | replaced: все исходные последовательности масок: чисто; [:6]; +[-6:]; свежий [-6:]; +[20:32]; +[:6]; свежий [30:33]; +[-6:-3]; +[-6:]. Сохранены longest 0/6/6/6/12/12/3/3/6 и fractions; теперь также count. 40 баров вместо 40 дней |
| test_restore_bar_data.py::test_bar_data_fix_1 | test_restore_bar_data.py::test_bar_data_fix_1 | replaced: 1 бар с volume=0 остаётся entire, единственный NaN → QuotationDataNotFound |
| test_restore_bar_data.py::test_bar_data_fix_2 | test_restore_bar_data.py::test_bar_data_fix_2_3_4[two] | replaced: последний из двух восстанавливается предыдущим close, весь OHLCV |
| test_restore_bar_data.py::test_bar_data_fix_3 | test_restore_bar_data.py::test_bar_data_fix_2_3_4[three] | replaced: средний из трёх восстанавливается предыдущим close |
| test_restore_bar_data.py::test_bar_data_fix_4 | test_restore_bar_data.py::test_bar_data_fix_2_3_4[four] | replaced: два средних из четырёх восстанавливаются предыдущим close |
| test_restore_bar_data.py::test_restore_zero | test_restore_bar_data.py::test_restore_zero | replaced: raw zero через настоящий online fix/check/restore, отсутствие нулевого close, точные OHLCV, повтор SQLite. Часовые бары вместо 86400 секунд |
| test_plot.py::test_plot | test_plot.py::test_plot | replaced: настоящий OHLCV plot, проверены свечи/объёмы, PNG в tmp, закрытие figure вместо GUI show |
| test_plot.py::test_plot_all, все имена кроме VolumeClusters, параметры CCI/EMA/MA/SMA/MACD/RSI/TEMA/TRIX/VWMA | test_plot.py::test_plot_all | replaced: тот же набор имён и параметров, включая OHLCVM с lower TF; временной срез, настоящий plot и PNG |
| test_blocks_cach.py::test_blocks_cache_1 | test_blocks_cache.py::test_blocks_cache[one-file] | replaced: все 50 payload (1000 MD5 каждый), один файл, полное равенство после открытия; фиксированный порядок; **снят TASK-031** — формат `.ltc` выведен из runtime, замена методик — `test_cache_error_paths.py` (SQLite-only и повторная запись дня) |
| test_blocks_cach.py::test_blocks_cache_2 | test_blocks_cache.py::test_blocks_cache[five-files] | replaced: те же 50 блоков в пяти файлах, два чтения и отсутствие tmp-хвостов; **снят TASK-031** — вместе с узлом `[one-file]`, весь файл `test_blocks_cache.py` удалён |
| test_benchmark.py::test_benchmark, отключённое return тело | test_benchmark.py::test_benchmark; test_calculations.py::test_indicator_functional и test_short_manual_ma | replaced: OHLCV, все имена кроме VolumeClusters/OHLCVM и исходные параметры; локальный timing после JIT warmup с benchmark marker; функциональные assertions отдельно в default-run |

Дополнительные негативные случаи: отсутствующие колонки pandas, неверные TF,
даты date/datetime/datetime64, повторное/несортированное время, невалидные
OHLC/volume, ведущий NaN, границы доли/длины пропусков и обязательные endpoints.
Исходный закомментированный backfill ведущего NaN не был рабочим assertion;
новый тест явно сохраняет текущее отсутствие backfill, без его включения.
Legacy-тела удаляются после составления этой карты; импорты common_test,
сетевые/GUI-дубли и прежний отключённый benchmark не собираются.

## Воспроизведение

В подготовленном Python-окружении с зависимостями pandas/matplotlib:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/core -m 'not benchmark' -q
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/infrastructure -q
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/core/test_benchmark.py -o addopts= -m benchmark -q
```

TASK-002 предоставляет настоящий guard во всех этих запусках. Повторный
основной прогон и обратный порядок узлов проверяют независимость результатов.
Сеть, sleep, пользовательский кэш, skip и xfail для этих проверок не нужны.
`test_public_pandas_restore_missing_bars` намеренно требует успешного
восстановления NaN через `Indicators(DataFrame)` без подмены алгоритма.
На исходной базе pandas 3 возвращает read-only views, и восстановление падало.
Пользователь отдельно разрешил исправление TASK-009: собственные копии всех
шести массивов до check/restore. Здесь включён неизменяемый production-снимок
`1cb1b18c8680c0e3bab8b189ba8c1256a9d8343a`, проверенный отдельно в TASK-009;
согласованная редакция контракта проверяет его точное совпадение. Файл принадлежит
TASK-009 и в TASK-004 не редактируется. Регрессия по-прежнему требует настоящий
public success path; xfail, подмена результата и отключение восстановления
не используются. Проверка равной границы лимитов также остаётся отдельно
с restore_empty_bars=False.

Отдельная независимая проверка покрытия и ревью остаются у оркестратора.

Контракт с base.commit 8b0287e включает унаследованный diff TASK-002:
финальная упаковка должна быть разрешена оркестратором. Проверка собственного
scope выполняется отдельно относительно 1c67b93; это не обход task-check
и не основание объявлять READY.

## TASK-031: SQLite-only кэш котировок, повторная запись дня и снятие формата `.ltc`

Нормативная основа: утверждённый контракт TASK-031 (APPROVED; SHA-256 на момент
тестового handoff: `acc03ac8767cfd88ad5021936d09f8decf37e72165f7fa0a7667ed10c13c789e`) и раздел
«TASK-031» из `docs/tasks/external-review-nov21.md`. Реализация — за coder'ом;
этот раздел описывает независимые проверки и снимаемый формат.

Снятые узлы формата `.ltc` (две строки карты выше) удалены вместе с
`tests/core/test_blocks_cache.py`: после вывода reader'а старого формата из
runtime эти проверки теряют объект. Обычная коллекция pytest остаётся рабочей
(контроль collection-only). Архивные входы корпуса и историческая инвентаризация
`8b0287e` не затронуты.

Новый файл `tests/core/test_cache_error_paths.py` кодирует контракт
независимыми ожиданиями; оракулы не импортируют production-хелперы:

- Повторная запись ключа `(source, symbol, timeframe, day)`: оба вызова
  `save_day` успешны, после повторного открытия БД ровно одна строка, все шесть
  полей первого payload сохранены побайтово (независимое декодирование raw
  sqlite3 + zlib/bz2/lz4 + документированные dtype). Целевое средство — точный
  `ON CONFLICT(source, symbol, timeframe, day) DO NOTHING`; `INSERT OR IGNORE`
  и общее подавление `IntegrityError` отделяются негативными контролями:
  тестовый триггер `RAISE(ABORT)` на новом ключе и отдельный UNIQUE-индекс
  обязаны передавать `sqlite3.IntegrityError` вызывающему коду.
- Поведение при промахе SQLite: единственный постоянный кэш — SQLite; при
  отсутствии записи обычный запрос идёт по существующим правилам обращения к
  источнику. Валидный `.ltc` с отличимыми котировками и повреждённый `.ltc` в
  ожидаемом старом пути не влияют на запрос; файл не ищется, не читается и не
  изменяется. «Не ищется» доказывает обёртка границ Python (`os.stat`, т.к. у
  него нет audit event; `open`, remove/rename/mkdir...), плюс SHA байтов файла
  до/после; одного mtime недостаточно. Пользовательские файлы остаются на диске.
- Перезапуск: новый публичный `Indicators` читает сохранённый день из той же
  БД при источнике, отказывающем в любом запросе (RefusingSource, 0 обращений),
  `count_file_load` инкрементируется штатно.
- Fixture «валидный `.ltc`» пишет baseline-формат файла самостоятельно
  (`struct`/`zlib`, историческая раскладка header/allocation/zlib-blocks), без
  production-кода и без `construct`: после удаления reader'а тесты не деградируют
  в `ImportError`.
- Сканы относятся только к текущему устанавливаемому пакету (`src/**.py` этого
  checkout) и `pyproject.toml`: нет `BarsCache`/`BlockCache`/`load_from_blocks_cache`/
  `blocks_cache`/`bars_cache`/`BLOCK_FILE_EXT`/`CACHE_BLOCK_VERSION`/мёртвого
  writer'а, нет прямой зависимости `construct`. Исторические тексты в `tests/`
  и `docs/` под запрет не входят.
- Сохраняемые механизмы зафиксированы зелёными замками на любой базе: явные
  типы сжатия (no/gzip/bz2/lz4 с побайтовым round-trip), конвертация версий БД
  v1/v2 → текущая с lower(symbol), память-кэш пула и тёплый повтор без новых
  запросов, `count_file_load`, разные ключи пишутся независимо.

Канонический сфокусированный прогон — ровно argv контракта
(`python -m pytest -q tests/core/test_cache_error_paths.py
tests/scenarios/test_independent_cache.py tests/adapters/test_download_history.py`).
На неизменённой базе часть узлов ожидаемо честна-RED (продукт TASK-031 ещё не
реализован); это не объявляется GREEN. Приёмка — после интеграции coder'ом и
отдельного поручения root.
