# Карта миграции тестов

Срез 2026-11-16. Исходная инвентаризация — код `8b0287ec427898abead5a15e6c5042e019ab3b75`.
Актуальные замены TASK-004/006 ниже заменяют исторические обязательства соответствующих
строк, но не объявляют выполненными TASK-003/005/007/008. Статусы READY и приёмки
сверяются с журналом t3-track и опубликованными SHA, а не выводятся из этой карты.

Карты сведены оркестратором последовательно из core-tests.md и network-tests.md
соответствующих рабочих веток. Эти ветки проверяются отдельно: наличие карты в ветке
не означает присутствия реализации другой задачи в её checkout. Абсолютные ссылки
исторического раздела обозначают ресурсы этой VM, а не переносимые ссылки GitHub.

Текущий [корпус TASK-001](../../tests/data/reference/current-processing/manifest.json)
версионирован полностью по данным: **362 пары / 174 входа / 0 unresolved**,
25 семейств представлены и полностью обеспечены данными. Это не выполнение
индикаторных тестов TASK-003 и не закрытие AC-04: независимый review и финальное
evidence root ещё необходимы. Полнота preparation-report не является приёмкой задачи.
Прежние 180 пар / 107 входов сохранены отдельно как историческая обработка `8b0287e`;
новая обработка принятой LTI `87560a1` имеет собственные metadata и provenance.

[Описание реконструкции](reference-inventory.md#полный-current-processing-артефакт-и-воспроизведение-аудита)
сохраняет explicit Ichimoku full-day request (100 UTC opens, unknown original timestamps)
и два независимых literal CCXT запроса через один authentic206prefix → explicit DERIVED
filtered metadata → real parser/set_markets. 175 acquisition request records / 362 bindings
дают 174 content datasets; оба literal request records и их реальные acquisition times
сохранены в provenance. Expected и legacy corpus не пересобирались.
Original executed generator/config и историческая идентичность котировок неизвестны.
TASK-003 и зависимые этапы не считаются покрытыми или разрешёнными к запуску этой картой.
Предрелизная реальная сеть — отдельная обязательная проверка, синтетические отчёты её не заменяют.

## Актуальные замены TASK-004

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
| test_blocks_cach.py::test_blocks_cache_1 | test_blocks_cache.py::test_blocks_cache[one-file] | replaced: все 50 payload (1000 MD5 каждый), один файл, полное равенство после открытия; фиксированный порядок; **снят TASK-031** — формат `.ltc` выведен из runtime |
| test_blocks_cach.py::test_blocks_cache_2 | test_blocks_cache.py::test_blocks_cache[five-files] | replaced: те же 50 блоков в пяти файлах, два чтения и отсутствие tmp-хвостов; **снят TASK-031** — вместе с `[one-file]` удалён весь `test_blocks_cache.py` |
| test_benchmark.py::test_benchmark, отключённое return тело | test_benchmark.py::test_benchmark; test_calculations.py::test_indicator_functional и test_short_manual_ma | replaced: OHLCV, все имена кроме VolumeClusters/OHLCVM и исходные параметры; локальный timing после JIT warmup с benchmark marker; функциональные assertions отдельно в default-run |

Дополнительные негативные случаи: отсутствующие колонки pandas, неверные TF,
даты date/datetime/datetime64, повторное/несортированное время, невалидные
OHLC/volume, ведущий NaN, границы доли/длины пропусков и обязательные endpoints.
Исходный закомментированный backfill ведущего NaN не был рабочим assertion;
новый тест явно сохраняет текущее отсутствие backfill, без его включения.
Legacy-тела удаляются после составления этой карты; импорты common_test,
сетевые/GUI-дубли и прежний отключённый benchmark не собираются.

### Снятие формата `.ltc` (TASK-031)

Контракт TASK-031 выводит старый файловый формат кэша котировок из runtime:
полностью удаляется reader (поиск/открытие/разбор/перенос в БД,
`load_from_blocks_cache`, `BarsCache`, `BlockCache`, их создание/освобождение,
legacy-only константы и импорты, мёртвый путь записи), а `construct` уходит из
прямых зависимостей. Единственный постоянный кэш котировок — SQLite; при промахе
обычный запрос следует существующим правилам обращения к источнику.

Точка карты: два узла `test_blocks_cache.py::test_blocks_cache[one-file]` и
`[five-files]` из снимка 1c67b93 **сняты** вместе с файлом
`tests/core/test_blocks_cache.py` — их объект (класс формата) больше не
устанавливается. Обычная коллекция pytest от снятия не страдает (проверено
collection-only). Независимая замена методикой —
`tests/core/test_cache_error_paths.py` (SQLite-only путь, повторная запись дня с
`ON CONFLICT(source, symbol, timeframe, day) DO NOTHING`, сохранение первой
строки целиком, передача других ошибок целостности, отсутствие даже поиска
старых файлов, перезапуск на RefusingSource). Историческая инвентаризация
`8b0287e` ниже и архивные входы корпуса сохранены без переписывания: строки
`tests/test_blocks_cach.py::test_blocks_cache_1@12/_2@32` остаются свидетельством
исходного покрытия и не перевыпускаются.

## Актуальные замены TASK-006 и явная передача TASK-005

Карта относится к исходному SHA `1c67b9369ff65572c2ab06055db303e1bc8dee29`.
Четыре legacy-файла оставлены как указатели без коллекционных дублей и skip.
51 исходный параметризованный case перенесён в adapters; один volume/calendar
case передан TASK-005 и не считается выполненным этой задачей. Итого исходных
исполняемых кейсов 52. Общий `test-migration-map.md` содержит эту карту
и явно сохраняет передачу невыполненного calendar/volume-case TASK-005.

Обозначения: A = `tests/adapters/`, D = `A/test_download_history.py`,
TF11 = `1m,5m,15m,30m,1h,2h,4h,6h,8h,12h,1d`.
У всех строк ниже статус **replaced**: сохраняются исходные assertions,
но реальные внешние ответы заменены воспроизводимыми локальными входами.
Исключения/передача перечислены явно.

| Исходный файл / test | Полные исходные параметры | Новый test / сохранённый смысл |
| --- | --- | --- |
| test_ccxt.py / test_ccxt_binance (4) | ethusdt ↔ ETH/USDT, btcusdt ↔ BTC/USDT: ccxt.binance; um/ethusdt ↔ ETH/USDT:USDT, um/btcusdt ↔ BTC/USDT:USDT: ccxt.binanceusdm; 5m, 2022-07-01…02 | A/test_ccxt_public.py::test_ccxt_binance; равенство OHLCV прямого/CCXT Binance; дополнены 576 баров, начало, явная цена |
| test_ccxt_others.py / test_ccxt_sources (5) | bybit/ETHUSDT, binancecoinm/ETH/USD:ETH, binanceusdm/ETH/USDT:USDT, binance/ETH/USDT, bitget/ETH/USDT; 1h, 2022-07-01…02 | A/test_ccxt_sources.py::test_ccxt_sources; первый бар равен началу, дополнены 48 баров и явные close |
| test_ccxt_others.py / test_ccxt_extra_params (4) | binancecoinm/ETH/USD:ETH, binanceusdm/ETH/USDT:USDT, binance/ETH/USDT, bitget/ETH/USDT; 1h, 2022-07-01…02, limit=100 | A/test_ccxt_sources.py::test_ccxt_extra_params; начало, реальные параметры клиента и значения; более строгая пагинация limit=2 отдельно в test_adapters.py |
| test_ccxt_others.py / test_two_ccxt (1) | binance и bybit, BTC/USDT, 1h, 2022-07-01…02 | A/test_ccxt_sources.py::test_two_ccxt; исходный max abs(close delta) < 100 сохранён; независимые клиенты, явно 102/103. Близость реальных цен разных бирж не является критерием новой сети согласно architecture.md |
| test_calendar_ccxt.py / test_calendar_1m_matches_ccxt_exchange (2) | binance и bybit, BTC/USDT, 1M, 2024-01-01…06-30 | A/test_calendar_adapter.py::test_calendar_1m_matches_ccxt_exchange; непустота, длины, равенство time/O/H/L/C и allclose volume сохранены; дневной вход и независимый месячный wire, явные объёмы 217/203/217/210/217/210 |
| test_calendar_ccxt.py / test_calendar_volume_indicators_match_manual_4h (1) | ccxt.binance, BTC/USDT, 1M + 4h, 2024-01-01…06-30 | **Передан TASK-005**, детали ниже; это агрегация/кластеры/календарь, не transport. Требует replay-source из TASK-005; здесь исполненным не объявлен |
| test_downloads.py / test_1d_load (1) | um/btcusdt, 1d, 2022-01-01…01-10 | D::test_1d_load; включительная длина 10 дней |
| test_downloads.py / test_hole_load (11) | um/btcusdt × TF11; сначала 2022-07-01…02 и 07-06, затем 07-01…06 | D::test_hole_load; обе исходные проверки срезов, настоящее заполнение дырки в кэше |
| test_downloads.py / test_download_over_end (1) | um/ethusdt, 15m; now−2…now+10 и now−3…now−1 | D::test_download_over_end; OutOfThePeriod и успешный прошлый интервал, часы фиксированы 2024-07-15T12:00 на существующей границе datetime; дополнены 288 баров/крайние времена |
| test_downloads.py / test_store (11) | um/btcusdt × TF11, 2022-07-01…02 | D::test_store; равенство после рестарта сохранено, дополнительно ноль новых HTTP-запросов и счётчики загрузки из кэша |
| test_downloads.py / test_2020_year (1) | ethusdt, 1d, 2020-01-01…12-31 | D::test_2020_year; две исходные длины 366, холодный/повторный объект |
| test_downloads.py / test_2020_year_h (1) | btcusdt, 1h, фактически 2022-01-01…12-31 | D::test_2020_year_h; длинная загрузка без пользовательского кэша, дополнены 8760 баров и крайние времена; имя сохранено, исходно assertions отсутствовали |
| test_downloads.py / test_empty_day (2) | um/btcusdt/2017-01-01; um/etcusdt/2020-01-01; 1h | D::test_empty_day; пустой wire, исходные счётчики cold=0/1/0, warm=1/0/0, равенство, 24 пустых бара, fraction=1 |
| test_downloads.py / test_empty_identical_empty (5) | um/btcusdt/2017-01-01; um/etcusdt/{2020-01-01,2020-01-16,2017-01-16,2022-01-16}; 1h | D::test_empty_identical_empty; равенство OHLCV/count/fraction при рестарте; фиксированы три пустых и два непустых входа, без зависимости от исторической доступности биржи |
| test_downloads.py / test_data_skips (1) | btcusdt, 5m, 2018-07-04; restore=False/True/False/True | D::test_data_skips; явный пропуск 12:00; все четыре NaN-проверки и обе проверки равенства сохранены |
| test_downloads.py / test_data_skips1 (1) | um/ethusdt, 1d, 2019-01-01…2022-12-31 | D::test_data_skips1; исходное равенство после рестарта, длинный интервал сохранён |

Закомментированные кейсы не считаются исходным покрытием: `ascendex`/`okx`
в test_ccxt_others.py; дополнительная строка empty_day (um/etcusdt,
2020-01-16) уже исполняется в empty_identical_empty; `test_save_intermediate`
(Timeframe.t5m, um/ethusdt, 2022-07-01…08-20) был целиком закомментирован
и зависел от mtime и реального >1s ожидания. Он не заявляется сохранённым
исполняемым тестом; промежуточная запись отдельно не проверена этой задачей.
Действующие 52 кейса молча не удалялись и не маскировались skip/xfail.

### Передача calendar/volume в TASK-005

Единственный переданный исполняемый case из назначенных четырёх файлов:
`tests/test_calendar_ccxt.py::test_calendar_volume_indicators_match_manual_4h`.
Исходный код сохраняется в Git указанного исходного SHA. Нужен локальный
4h replay-вход на январь–июнь 2024 (включая високосный февраль), настоящий
публичный API OHLCVM/VolumeClusters/OHLCV и следующие исходные assertions:

1. OHLCVM непуст, его длина равна VolumeClusters; равны time/open/high/low/close,
   allclose volume и mv_price.
2. `expected_bins = min(число 4h баров в месяце) // 5`; формы clusters_volume
   `(len, expected_bins)` и clusters_price `(len, expected_bins + 1)`.
3. Для каждого месяца 4h-срез непуст, начинается ровно с месяца,
   последний 4h бар закрывается ровно на следующей границе месяца.
4. Open первого, close последнего, max(high), min(low), sum(volume)
   4h-среза соответствуют месячному OHLCVM.
5. Независимая `numpy.histogram` по объединённым high/low/close с весами
   volume/3 даёт clusters_volume/prices; середина максимального bin даёт mv_price.

В назначенных четырёх legacy-файлах нет отдельных update/calendar-update
тестов: эта передача не подтверждает их реализацию. TASK-005 отдельно
владеет calendar/multitimeframe/volume-clusters и состояниями обновления
(история → изменение незавершённого бара → повторное чтение → закрытие →
новый бар). Сценарии `tests/test_calendar_tf.py` и live-файлы не менялись
TASK-006; их полнота, включая calendar update, проверяется в TASK-005.
Общий реестр переноса и подтверждение выполнения передачи — у оркестратора.

## Историческая инвентаризация TASK-001 (сохранённый срез)

Исходный SHA: `8b0287ec427898abead5a15e6c5042e019ab3b75`. Карта сохраняет все
исходные определения; миграция тестов в этой задаче не выполняется.
Нормативная основа: [стратегия независимой проверки](/home/t3agent/worktrees/live-trading-indicators/architecture/docs/testing/offline-tests.md),
[спецификация](/home/t3agent/worktrees/live-trading-indicators/architecture/docs/architecture/spec.md). [Корпус и API подготовки](/home/t3agent/.t3/worktrees/live_trading_indicators/t3-614f6584-61d10665a23e12dd/docs/testing/reference-inventory.md).
Точные декораторы, assertions, fixtures и hash каждого файла также сохранены в inventory JSON evidence.

### Правила переноса

- `indicators` → TASK-003: публичный API на фиксированных входах, все 25 семейств,
  независимые ручные проверки и параметры; архивные expected не пересчитываются.
- `core` → TASK-004 (bootstrap отдельно TASK-002): параметры, восстановление,
  время/агрегация, output metadata, pandas, графики без GUI, локальные источники и файлы.
- `scenarios` → TASK-005: fixed/flex/live, холодный/повторный кэш, incomplete bar,
  явные тестовые часы, без sleep и зависимости от даты запуска.
- `adapters` → TASK-006: реальные парсинг/пагинация/ошибки с подменой внешней границы.
- `network` → TASK-006: отдельные реальные smoke проверки с обязательными marker и flag,
  вся утверждённая матрица источников; это не замена автономным adapter проверкам.

`preserved` ниже означает обязательство сохранить проверяемый смысл, а не уже
перенесённый/прошедший тест. Сокращений и `removed-duplicate` на этом этапе нет.
Смешанные `adapters/network` требуют обоих уровней. Performance benchmark сохраняется
как отдельный измерительный запуск; исключение benchmark из default-run не разрешает
удалять функциональные проверки.

В `test_bad_parameters.py` два определения `test_bad_data1`; первое затёрто Python
при импорте. Они перечислены отдельно по строке: это историческая потеря collection,
не основание объявить оба выполненными. В ZigZag два выражения сравнения не содержат
`assert`; графические и end_points вызовы также сохраняются. Stochastic имеет условное
сравнение oscillator при smooth=1; SAR менял копию nullable-флага на 0 перед сравнением.
Эти особенности явно передаются TASK-003, данные не исправляются под результат.

Динамические `pytest.param(... utcnow ...)` приводятся как исходное выражение,
не вычисляются инвентаризатором и не исчезают из карты. Они требуют replay/clock либо
фиксированного исторического входа, а не skip. Матрицы из `pytest_generate_tests`
(`a_symbol`, timeframe, ohlcv_set) сохраняются; соответствующие fixtures перечислены.
Полная исходная OHLCV история и прогрев не обрезаются механически.

### Все исходные определения

50 файлов; 124 определения (123 уникальных имени с учётом файла).
В колонке параметров перечислены исходные decorators; для матриц из fixtures
см. `tests/conftest.py` исходного SHA и JSON inventory. `@строка` различает дубли.

| Исходный node | Категории назначения | Состояние | Параметры и fixtures |
| --- | --- | --- | --- |
| `tests/test_1w_tf.py::test_timeframe@18` | core | preserved | pytest.mark.parametrize('date, week_start', [('2025-02-08', '2025-02-03'), ('2025-02-07', '2025-02-03'), ('2025-02-06', '2025-02-03'), ('2025-02-05', '2025-02-03'), ('2025-02-04', '2025-02-03'), ('2025-02-03', '2025-02-03'), ('2025-02-02', '2025-01-27')]); fixtures: date, week_start |
| `tests/test_1w_tf.py::test_1w@36` | core | preserved | pytest.mark.parametrize('time_begin, time_end', [('2025-02-02', '2025-02-08'), ('2025-01-26', '2025-02-02'), ('2025-01-26', '2025-02-03'), ('2025-01-27', '2025-02-02'), ('2025-01-27', '2025-02-03'), ('2025-01-01', '2025-02-08'), ('2025-01-06', '2025-02-08'), ('2025-02-02', '2025-02-02'), ('2025-01-26', '2025-02-02'), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end |
| `tests/test_ADL.py::test_adl1@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, sma_period', [('2022-07-01', '2022-07-05', 2), ('2022-07-01', '2022-07-05', 14), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 14, marks=pytest.mark.live)]); fixtures: config_default, test_source, a_symbol, time_begin, time_end, sma_period |
| `tests/test_ADL.py::test_adl2@30` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, sma_period', [('2022-07-10', '2022-07-15', 2), ('2022-07-10', '2022-07-15', 14)]); fixtures: config_default, test_source, time_begin, time_end, sma_period |
| `tests/test_ADL.py::test_adl_plot@49` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, sma_period', [('2022-07-01', '2022-07-07', 2), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 10, marks=pytest.mark.live)]); fixtures: config_default, test_source, time_begin, time_end, sma_period |
| `tests/test_ADX.py::test_adx@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-05', 14), ('2022-07-01', '2022-07-05', 2), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 14, marks=pytest.mark.live)]); fixtures: config_default, test_source, a_symbol, time_begin, time_end, period |
| `tests/test_ATR.py::test_atr@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, smooth', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 14), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 14, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, smooth |
| `tests/test_Aroon.py::test_aroon@12` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-02', '2022-07-10', 7), ('2022-07-03', '2022-07-10', 14), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 14, marks=pytest.mark.live)]); fixtures: config_default, test_source, a_symbol, time_begin, time_end, period |
| `tests/test_Awesome.py::test_awesome@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period_fast, period_slow', [('2022-07-01', '2022-07-10', 2, 5), ('2022-07-01', '2022-07-10', 3, 7), ('2022-07-01', '2022-07-10', 15, 20), ('2022-07-01', '2022-07-10', 12, 20), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 14, 20, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period_fast, period_slow |
| `tests/test_BollingerBands.py::test_bollinger_bands@15` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period, deviation, timeframe', [('2022-07-01', '2022-07-10', 2, 1, Timeframe.t5m), ('2022-07-01', '2022-07-10', 2, 2, Timeframe.t5m), ('2022-07-01', '2022-07-10', 20, 1, Timeframe.t5m), ('2022-07-01', '2022-07-10', 20, 3, Timeframe.t5m), ('2022-07-01', '2022-07-05', 4, 2, Timeframe.t1h), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 4, 2, Timeframe.t1h, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period, deviation, timeframe |
| `tests/test_BollingerBands.py::test_bollinger_bands_plot@36` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, sma_period', [('2022-07-01', '2022-07-07', 2), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 5, marks=pytest.mark.live)]); fixtures: config_default, test_source, time_begin, time_end, sma_period |
| `tests/test_CCI.py::test_cci@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 20), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 20, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_Chandelier.py::test_chandelier@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period, multiplier', [('2022-07-01', '2022-07-10', 2, 3), ('2022-07-01', '2022-07-10', 20, 2.5), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 20, 2.5, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period, multiplier |
| `tests/test_EMA0.py::test_ema0@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 3), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-31', 22), ('2022-07-01', '2022-07-22', 22), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 5, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_Ichimoku.py::test_ichimoku@15` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, timeframe, period_short, period_mid, period_long, offset_senkou, offset_chikou', [('2022-07-01', '2023-01-13', Timeframe.t1d, 9, 26, 52, 26, 26), ('2022-07-01', '2023-01-13', Timeframe.t1d, 9, 26, 52, 25, 27), pytest.param(now - dt.timedelta(days=100), now - dt.timedelta(days=1), Timeframe.t1d, 9, 26, 52, 25, 27, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, timeframe, time_begin, time_end, period_short, period_mid, period_long, offset_senkou, offset_chikou |
| `tests/test_Ichimoku.py::test_ichimoku_plot@36` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end', [('2022-07-01', '2023-01-13')]); fixtures: config_default, test_source, time_begin, time_end |
| `tests/test_Keltner.py::test_keltner@12` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period, multiplier, period_atr', [('2022-07-01', '2022-07-10', 2, 1, 2), ('2022-07-01', '2022-07-10', 5, 2, 5), ('2022-07-01', '2022-07-10', 10, 3, 7), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 5, 2, 5, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period, multiplier, period_atr |
| `tests/test_MA.py::test_mma@14` | indicators | preserved | pytest.mark.parametrize('timeframe, time_begin, time_end, period', [('5m', '2022-07-01', '2022-07-10', 3), ('5m', '2022-07-01', '2022-07-10', 5), ('5m', '2022-07-01', '2022-07-31', 22), ('5m', '2022-07-01', '2022-07-22', 22), pytest.param('5m', (dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 22, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, timeframe, time_begin, time_end, period |
| `tests/test_MA.py::test_ema@42` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 1), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-31', 8), ('2022-07-01', '2022-07-22', 10), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 10, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_MACD.py::test_macd@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period_short, period_long, period_signal', [('2022-07-01', '2022-07-10', 2, 3, 1), ('2022-07-01', '2022-07-10', 2, 3, 2), ('2022-07-01', '2022-07-10', 14, 21, 3), ('2022-07-01', '2022-07-10', 8, 14, 1), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 8, 14, 2, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period_short, period_long, period_signal |
| `tests/test_MFI.py::test_mfi@12` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 3), ('2022-07-01', '2022-07-10', 20), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 5, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_OBV.py::test_obv@10` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end', [('2022-07-01', '2022-07-10'), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end |
| `tests/test_OHLCV_fix_errors.py::test_bar_data_fix_ok@10` | core | preserved | pytest.mark.parametrize('symbol, timeframe, date', [('um/ethusdt', lti.Timeframe.t1h, 20220901)]); fixtures: config_default, test_source, symbol, timeframe, date |
| `tests/test_OHLCV_fix_errors.py::test_bar_data_fix_bad@23` | core | preserved | pytest.mark.parametrize('symbol, timeframe, date', [('um/ethusdt', lti.Timeframe.t1h, 20220901)]); fixtures: config_default, test_source, symbol, timeframe, date |
| `tests/test_OHLCV_fix_errors.py::test_bar_data_fix_skips@71` | core | preserved | pytest.mark.parametrize('symbol, timeframe, date, skips', [('um/ethusdt', lti.Timeframe.t1h, 20220901, [0, 2, 3]), ('um/ethusdt', lti.Timeframe.t1h, 20220901, [1, 2]), ('um/ethusdt', lti.Timeframe.t1h, 20220901, [3]), ('um/ethusdt', lti.Timeframe.t1h, 20220901, [0, 5, 6]), ('um/ethusdt', lti.Timeframe.t1h, 20220901, [5, 6]), ('um/ethusdt', lti.Timeframe.t1h, 20220901, [-1]), ('um/ethusdt', lti.Timeframe.t1h, 20220901, [0, -1])]); fixtures: config_default, test_source, symbol, timeframe, date, skips |
| `tests/test_ROC.py::test_roc@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 14), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 7, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_RSI.py::test_rsi@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 1), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-31', 22), ('2022-07-01', '2022-07-22', 22)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_RSI.py::test_rsi1@34` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 1), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-31', 22), ('2022-07-01', '2022-07-22', 22), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 12, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_SMA.py::test_sma@16` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-22', 1), ('2022-07-01', '2022-07-10', 3), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-31', 22), ('2022-07-01', '2022-07-22', 22)]); fixtures: config_default, test_source, time_begin, time_end, period, a_big_timeframe |
| `tests/test_SMA.py::test_sma1@43` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-22', 1), ('2022-07-01', '2022-07-10', 3), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-31', 22), ('2022-07-01', '2022-07-22', 22), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=5)).date(), None, 5, marks=pytest.mark.live)]); fixtures: config_default, test_source, time_begin, time_end, period, a_big_timeframe |
| `tests/test_SMA.py::test_sma_value_error@68` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period, timeframe', [('2022-07-01', '2022-07-10', 22, lti.Timeframe.t1d), ('2022-07-01', '2022-07-21', 22, lti.Timeframe.t1d), ('2022-07-01', '2022-07-10', 241, lti.Timeframe.t1d)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period, timeframe |
| `tests/test_SMA.py::test_sma_after_ohlcv_live_with_incomplete_bar@77` | scenarios | preserved | pytest.mark.slow; fixtures: config_default, test_source |
| `tests/test_TEMA.py::test_tema@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 1), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-10', 22), ('2022-07-01', '2022-07-10', 14), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 14, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_TRIX.py::test_trix@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 1), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-10', 22), ('2022-07-01', '2022-07-10', 14), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=4)).date(), None, 14, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_VolumeOsc.py::test_vosc@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period_short', [('2022-07-01', '2022-07-22', 1), ('2022-07-01', '2022-07-10', 3), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-31', 22), ('2022-07-01', '2022-07-22', 22)]); fixtures: config_default, test_source, time_begin, time_end, period_short, test_symbol |
| `tests/test_ZigZag.py::test_zig_zag@18` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, timeframe, delta', [('2022-07-02', '2022-07-03', '1h', 0.02), ('2022-07-02', '2022-07-07', '1h', 0.01), ('2022-07-01', '2022-07-01', '1h', 0.01), ('2022-07-03', '2022-07-08', '1h', 0.01), ('2022-07-04', '2022-07-07', '1h', 0.01), ('2022-07-05', '2022-07-07', '1h', 0.01), ('2022-07-06', '2022-07-07', '1h', 0.01), ('2022-07-07', '2022-07-07', '1h', 0.01), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=10)).date(), None, '1h', 0.01, marks=pytest.mark.live)]); fixtures: config_default, test_source, a_symbol, time_begin, time_end, timeframe, delta |
| `tests/test_ZigZag.py::test_zig_zag1@40` | indicators | preserved | pytest.mark.parametrize('source, symbol, time_begin, time_end, timeframe, delta', [('ccxt.binanceusdm', 'BTC/USDT:USDT', '2019-09-08', '2023-05-08', '1d', 0.5)]); fixtures: config_default, source, symbol, time_begin, time_end, timeframe, delta |
| `tests/test_ZigZag.py::test_zig_zag_paint@67` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, timeframe, delta, depth, symbol', [('2022-07-07', '2022-07-08', '1h', 0.02, 1, 'um/ethusdt'), ('2022-07-07', '2022-07-08', '1h', 0.02, 2, 'um/ethusdt'), ('2022-07-07', '2022-07-08', '1h', 0.02, 3, 'um/ethusdt'), ('2022-07-07', '2022-07-08', '1h', 0.02, 4, 'um/ethusdt'), ('2022-07-07', '2022-07-08', '1h', 0.02, 5, 'um/ethusdt'), ('2022-07-07', '2022-07-08', '1h', 0.02, 5, 'um/ethusdt')]); fixtures: config_default, test_source, symbol, time_begin, time_end, timeframe, delta, depth |
| `tests/test_ZigZag.py::test_add_last_point_after_high_uses_max_and_depth_offset@78` | indicators | preserved | Без decorator параметров; fixtures:  |
| `tests/test_ZigZag.py::test_add_last_point_after_low_uses_depth_offset_for_min@97` | indicators | preserved | Без decorator параметров; fixtures:  |
| `tests/test_bad_parameters.py::test_bad_source@6` | core | preserved | Без decorator параметров; fixtures: config_default |
| `tests/test_bad_parameters.py::test_symbol_not_found@11` | core | preserved | Без decorator параметров; fixtures: config_default, test_source |
| `tests/test_bad_parameters.py::test_symbol_not_found_part@17` | core | preserved | Без decorator параметров; fixtures: config_default, test_source |
| `tests/test_bad_parameters.py::test_date_begin_later_date_end@23` | core | preserved | Без decorator параметров; fixtures: config_default, test_source |
| `tests/test_bad_parameters.py::test_early_date@29` | core | preserved | Без decorator параметров; fixtures: config_default |
| `tests/test_bad_parameters.py::test_bad_data@35` | core | preserved | Без decorator параметров; fixtures: config_default |
| `tests/test_bad_parameters.py::test_bad_data1@46` | core | preserved | Без decorator параметров; fixtures: config_default |
| `tests/test_bad_parameters.py::test_bad_data1@62` | core | preserved | Без decorator параметров; fixtures: config_default |
| `tests/test_benchmark.py::test_benchmark@8` | core | preserved | Без decorator параметров; fixtures:  |
| `tests/test_blocks_cach.py::test_blocks_cache_1@12` | core | preserved | Без decorator параметров; fixtures: empty_test_folder |
| `tests/test_blocks_cach.py::test_blocks_cache_2@32` | core | preserved | Без decorator параметров; fixtures: empty_test_folder |
| `tests/test_calendar_ccxt.py::test_calendar_1m_matches_ccxt_exchange@35` | adapters, network | preserved | pytest.mark.parametrize('ccxt_source, symbol', [('binance', 'BTC/USDT'), ('bybit', 'BTC/USDT')]); fixtures: clear_data, ccxt_source, symbol |
| `tests/test_calendar_ccxt.py::test_calendar_volume_indicators_match_manual_4h@67` | core | preserved | Без decorator параметров; fixtures: clear_data |
| `tests/test_calendar_tf.py::test_calendar_begin_of_tf@18` | core | preserved | pytest.mark.parametrize('timeframe,date,expected', [(Timeframe.t1M, '2025-02-15', '2025-02-01'), (Timeframe.t1M, '2025-02-01', '2025-02-01'), (Timeframe.t3M, '2025-02-15', '2025-01-01'), (Timeframe.t3M, '2025-04-01', '2025-04-01'), (Timeframe.t1Y, '2025-08-15', '2025-01-01'), (Timeframe.t1Y, '2024-01-01', '2024-01-01')]); fixtures: timeframe, date, expected |
| `tests/test_calendar_tf.py::test_calendar_ohlcv_aggregation_from_days@27` | core | preserved | pytest.mark.parametrize('tf_str,time_begin,time_end,expected_times', [('1M', '2024-01-01', '2024-03-31', ['2024-01-01', '2024-02-01', '2024-03-01']), ('3M', '2024-01-01', '2024-06-30', ['2024-01-01', '2024-04-01']), ('1Y', '2024-01-01', '2025-12-31', ['2024-01-01', '2025-01-01'])]); fixtures: clear_data, tf_str, time_begin, time_end, expected_times |
| `tests/test_calendar_tf.py::test_calendar_slice_inside_month@45` | core | preserved | Без decorator параметров; fixtures: clear_data |
| `tests/test_calendar_tf.py::test_calendar_slice_inside_quarter@52` | core | preserved | Без decorator параметров; fixtures: clear_data |
| `tests/test_calendar_tf.py::test_calendar_slice_inside_year@59` | core | preserved | Без decorator параметров; fixtures: clear_data |
| `tests/test_calendar_tf.py::test_calendar_too_little_data@66` | core | preserved | Без decorator параметров; fixtures: clear_data |
| `tests/test_calendar_tf.py::test_calendar_volume_indicators@77` | core | preserved | pytest.mark.parametrize('tf_str,time_begin,time_end', [('1M', '2024-01-01', '2024-06-30'), ('3M', '2024-01-01', '2024-12-31'), ('1Y', '2024-01-01', '2025-12-31')]); fixtures: clear_data, tf_str, time_begin, time_end |
| `tests/test_ccxt.py::test_ccxt_binance@11` | adapters, network | preserved | pytest.mark.parametrize('symbol_binance, symbol_ccxt_binance, source_ccxt', [('ethusdt', 'ETH/USDT', 'binance'), ('btcusdt', 'BTC/USDT', 'binance'), ('um/ethusdt', 'ETH/USDT:USDT', 'binanceusdm'), ('um/btcusdt', 'BTC/USDT:USDT', 'binanceusdm')]); fixtures: clear_data, symbol_binance, symbol_ccxt_binance, source_ccxt |
| `tests/test_ccxt_others.py::test_ccxt_sources@16` | adapters, network | preserved | pytest.mark.parametrize('ccxt_source, symbol, timeframe', [('bybit', 'ETHUSDT', '1h'), ('binancecoinm', 'ETH/USD:ETH', '1h'), ('binanceusdm', 'ETH/USDT:USDT', '1h'), ('binance', 'ETH/USDT', '1h'), ('bitget', 'ETH/USDT', '1h')]); fixtures: clear_data, ccxt_source, symbol, timeframe |
| `tests/test_ccxt_others.py::test_ccxt_extra_params@35` | adapters, network | preserved | pytest.mark.parametrize('ccxt_source, symbol, timeframe', [('binancecoinm', 'ETH/USD:ETH', '1h'), ('binanceusdm', 'ETH/USDT:USDT', '1h'), ('binance', 'ETH/USDT', '1h'), ('bitget', 'ETH/USDT', '1h')]); fixtures: clear_data, ccxt_source, symbol, timeframe |
| `tests/test_ccxt_others.py::test_two_ccxt@49` | adapters, network | preserved | Без decorator параметров; fixtures: clear_data |
| `tests/test_check_bar_data.py::test_check_bar_data@7` | core | preserved | Без decorator параметров; fixtures: config_default, test_source, test_symbol, a_big_timeframe |
| `tests/test_clusters.py::test_clusters@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end', [('2022-07-01', '2022-07-02'), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, marks=pytest.mark.live)]); fixtures: config_default, test_source, a_symbol, time_begin, time_end |
| `tests/test_clusters.py::test_ohlcvm_show@45` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, timeframe', [('2022-07-01', '2022-07-02', '1h')]); fixtures: config_default, test_source, timeframe, time_begin, time_end |
| `tests/test_common.py::test_timeframe_cast@11` | core | preserved | Без decorator параметров; fixtures:  |
| `tests/test_common.py::test_help@19` | core | preserved | Без decorator параметров; fixtures:  |
| `tests/test_common.py::test_list@23` | core | preserved | Без decorator параметров; fixtures:  |
| `tests/test_common.py::test_timeframe_timedelta@30` | core | preserved | Без decorator параметров; fixtures:  |
| `tests/test_common.py::test_custom_indicator@35` | core | preserved | Без decorator параметров; fixtures: config_default |
| `tests/test_downloads.py::test_1d_load@15` | core, adapters | preserved | pytest.mark.parametrize('time_begin, time_end', [('2022-01-01', '2022-01-10')]); fixtures: clear_data, test_source, test_symbol, time_begin, time_end |
| `tests/test_downloads.py::test_hole_load@25` | core, adapters | preserved | Без decorator параметров; fixtures: clear_data, test_source, test_symbol, a_timeframe |
| `tests/test_downloads.py::test_download_over_end@58` | core, adapters | preserved | pytest.mark.parametrize('timeframe, symbol', [(Timeframe.t15m, 'um/ethusdt')]); fixtures: clear_data, test_source, symbol, timeframe |
| `tests/test_downloads.py::test_store@70` | core, adapters | preserved | Без decorator параметров; fixtures: clear_data, test_source, test_symbol, a_timeframe |
| `tests/test_downloads.py::test_2020_year@84` | core, adapters | preserved | pytest.mark.parametrize('symbol, timeframe', [('ethusdt', '1d')]); fixtures: clear_data, test_source, symbol, timeframe |
| `tests/test_downloads.py::test_2020_year_h@98` | core, adapters | preserved | pytest.mark.parametrize('symbol, timeframe', [('btcusdt', '1h')]); fixtures: test_source, symbol, timeframe |
| `tests/test_downloads.py::test_empty_day@109` | core, adapters | preserved | pytest.mark.parametrize('symbol, date', [('um/btcusdt', '2017-01-01'), ('um/etcusdt', '2020-01-01')]); fixtures: clear_data, symbol, date |
| `tests/test_downloads.py::test_empty_identical_empty@135` | core, adapters | preserved | pytest.mark.parametrize('symbol, date', [('um/btcusdt', '2017-01-01'), ('um/etcusdt', '2020-01-01'), ('um/etcusdt', '2020-01-16'), ('um/etcusdt', '2017-01-16'), ('um/etcusdt', '2022-01-16')]); fixtures: clear_data, symbol, date |
| `tests/test_downloads.py::test_data_skips@148` | core, adapters | preserved | Без decorator параметров; fixtures: clear_data |
| `tests/test_downloads.py::test_data_skips1@180` | core, adapters | preserved | Без decorator параметров; fixtures: clear_data |
| `tests/test_input_parameters.py::test_date_indicators_int@8` | core | preserved | pytest.mark.parametrize('symbol', ['etcusdt', 'um/etcusdt', 'cm/ethusd_perp']); fixtures: config_default, symbol, a_timeframe |
| `tests/test_input_parameters.py::test_date_indicator_int@16` | core | preserved | pytest.mark.parametrize('symbol', ['etcusdt', 'um/etcusdt', 'cm/ethusd_perp']); fixtures: config_default, symbol, a_timeframe |
| `tests/test_input_parameters.py::test_date_indicators_str@23` | core | preserved | pytest.mark.parametrize('symbol', ['etcusdt', 'um/etcusdt', 'cm/ethusd_perp']); fixtures: config_default, symbol, a_timeframe |
| `tests/test_input_parameters.py::test_date_indicator_str@31` | core | preserved | pytest.mark.parametrize('symbol', ['etcusdt', 'um/etcusdt', 'cm/ethusd_perp']); fixtures: config_default, symbol, a_timeframe |
| `tests/test_input_parameters.py::test_timeframe_str@50` | core | preserved | pytest.mark.parametrize('timeframe_str, minutes', [('1m', 1), ('5m', 5), ('15m', 15), ('30m', 30), ('1h', 60), ('2h', 60 * 2), ('4h', 60 * 4), ('6h', 60 * 6), ('8h', 60 * 8), ('12h', 60 * 12), ('1d', 60 * 24)]); fixtures: config_default, timeframe_str, minutes |
| `tests/test_output_series.py::test_output_series_constants_format@18` | core | preserved | Без decorator параметров; fixtures:  |
| `tests/test_output_series.py::test_selected_output_series_metadata@38` | core | preserved | Без decorator параметров; fixtures:  |
| `tests/test_output_series.py::test_indicator_data_output_series_and_slice@53` | core | preserved | Без decorator параметров; fixtures:  |
| `tests/test_output_series.py::test_indicator_result_contains_output_series@72` | core | preserved | Без decorator параметров; fixtures: config_default, test_source, test_symbol |
| `tests/test_pandas_source.py::test_offline_source@7` | core | preserved | Без decorator параметров; fixtures: config_default, test_source, ohlcv_set |
| `tests/test_parabolic_SAR.py::test_parabolic_SAR@15` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, start, maximum, increment', [('2022-07-01', '2022-07-10', 0.02, 0.2, 0.02), ('2022-07-02', '2022-07-10', 0.01, 0.2, 0.02), ('2022-07-03', '2022-07-10', 0.02, 0.3, 0.01), ('2022-07-04', '2022-07-10', 0.02, 0.2, 0.02), ('2022-07-05', '2022-07-10', 0.01, 0.2, 0.02), ('2022-07-06', '2022-07-10', 0.02, 0.3, 0.01), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 0.02, 0.3, 0.02, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, start, maximum, increment |
| `tests/test_plot.py::test_plot@8` | core | preserved | pytest.mark.parametrize('time_begin, time_end', [('2022-07-01', '2022-07-06')]); fixtures: config_default, test_source, test_symbol, time_begin, time_end |
| `tests/test_plot.py::test_plot_all@21` | core | preserved | pytest.mark.parametrize('time_begin, time_begin_plot, time_end', [('2022-07-01', '2022-07-03', '2022-07-09')]); fixtures: config_default, test_source, test_symbol, time_begin, time_begin_plot, time_end |
| `tests/test_restore_bar_data.py::test_bar_data_fix_1@11` | core | preserved | pytest.mark.parametrize('symbol, timeframe, date', [('um/ethusdt', lti.Timeframe.t1h, 20220901)]); fixtures: config_default, test_source, symbol, timeframe, date |
| `tests/test_restore_bar_data.py::test_bar_data_fix_2@30` | core | preserved | pytest.mark.parametrize('symbol, timeframe, date', [('um/ethusdt', lti.Timeframe.t1h, 20220901)]); fixtures: config_default, test_source, symbol, timeframe, date |
| `tests/test_restore_bar_data.py::test_bar_data_fix_3@51` | core | preserved | pytest.mark.parametrize('symbol, timeframe, date', [('um/ethusdt', lti.Timeframe.t1h, 20220901)]); fixtures: config_default, test_source, symbol, timeframe, date |
| `tests/test_restore_bar_data.py::test_bar_data_fix_4@66` | core | preserved | pytest.mark.parametrize('symbol, timeframe, date', [('um/ethusdt', lti.Timeframe.t1h, 20220901)]); fixtures: config_default, test_source, symbol, timeframe, date |
| `tests/test_restore_bar_data.py::test_restore_zero@81` | core | preserved | Без decorator параметров; fixtures: config_default |
| `tests/test_scenario_fixed_interval.py::test_fix_wo_time@9` | scenarios | preserved | Без decorator параметров; fixtures: clear_data, test_source, ohlcv_set |
| `tests/test_scenario_fixed_interval.py::test_fix_with_time@54` | scenarios | preserved | Без decorator параметров; fixtures: clear_data, test_source, ohlcv_set |
| `tests/test_scenario_fixed_interval.py::test_fix_wo_time_many_symbols@81` | scenarios | preserved | Без decorator параметров; fixtures: config_default, test_source, a_symbol |
| `tests/test_scenario_fixed_interval.py::test_fix_with_time_chec_boounds_cl@108` | scenarios | preserved | pytest.mark.parametrize('symbol', ['ethusdt', 'um/ethusdt', 'cm/ethusd_perp']); fixtures: clear_data, test_source, symbol, a_timeframe |
| `tests/test_scenario_fixed_interval.py::test_fix_with_time_chec_boounds_cf@114` | scenarios | preserved | pytest.mark.parametrize('symbol', ['ethusdt', 'um/ethusdt', 'cm/ethusd_perp']); fixtures: config_default, test_source, symbol, a_timeframe |
| `tests/test_scenario_flex_interval.py::test_flex_1@8` | scenarios | preserved | Без decorator параметров; fixtures: clear_data, test_source, ohlcv_set |
| `tests/test_scenario_flex_interval.py::test_flex_2@49` | scenarios | preserved | Без decorator параметров; fixtures: clear_data, test_source, ohlcv_set |
| `tests/test_scenario_flex_interval.py::test_flex_3@75` | scenarios | preserved | pytest.mark.parametrize('symbol', ['ethusdt', 'um/ethusdt', 'cm/ethusd_perp']); fixtures: clear_data, test_source, symbol, a_timeframe_short |
| `tests/test_scenario_flex_interval.py::test_flex_4@108` | scenarios | preserved | pytest.mark.parametrize('symbol', ['ethusdt', 'um/ethusdt', 'cm/ethusd_perp']); fixtures: clear_data, test_source, symbol, a_timeframe_short |
| `tests/test_scenario_flex_interval.py::test_flex_5@142` | scenarios | preserved | pytest.mark.parametrize('symbol', ['ethusdt', 'um/ethusdt', 'cm/ethusd_perp']); fixtures: config_default, test_source, symbol, a_timeframe_short |
| `tests/test_scenario_live_interval.py::test_live_1@11` | scenarios | preserved | pytest.mark.slow; pytest.mark.parametrize('timeframe', [lti.Timeframe.t1m, lti.Timeframe.t1h]); fixtures: config_default, test_source, a_symbol, timeframe |
| `tests/test_scenario_live_interval.py::test_live_2@45` | scenarios | preserved | pytest.mark.slow; pytest.mark.parametrize('timeframe', [lti.Timeframe.t1m]); fixtures: config_default, test_source, a_symbol, timeframe |
| `tests/test_scenario_live_interval.py::test_live_3@75` | scenarios | preserved | pytest.mark.slow; pytest.mark.parametrize('timeframe', [lti.Timeframe.t1m]); fixtures: config_default, test_source, a_symbol, timeframe |
| `tests/test_scenario_live_interval_with_incomplete_bar.py::test_fix_live_with_incomplete_1@18` | scenarios | preserved | pytest.mark.slow; pytest.mark.parametrize('live_symbol', LIVE_ACTIVE_SYMBOLS); pytest.mark.parametrize('timeframe', [lti.Timeframe.t1m, lti.Timeframe.t1h]); fixtures: config_default, test_source, live_symbol, timeframe |
| `tests/test_scenario_live_interval_with_incomplete_bar.py::test_fix_live_with_incomplete_2@43` | scenarios | preserved | pytest.mark.slow; pytest.mark.parametrize('live_symbol', LIVE_ACTIVE_SYMBOLS); fixtures: config_default, test_source, live_symbol |
| `tests/test_scenario_live_interval_with_incomplete_bar.py::test_fix_live_with_incomplete_3@76` | scenarios | preserved | pytest.mark.slow; pytest.mark.parametrize('live_um_symbol', LIVE_ACTIVE_UM_SYMBOLS); fixtures: config_default, test_source, live_um_symbol, a_timeframe |
| `tests/test_stochastic.py::test_stohastic@24` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period, period_d, smooth', [('2022-07-01', '2022-07-22', 1, 5, 1), ('2022-07-01', '2022-07-10', 1, 5, 3), ('2022-07-01', '2022-07-22', 1, 1, 1), ('2022-07-01', '2022-07-10', 2, 5, 3), ('2022-07-01', '2022-07-31', 22, 5, 3), ('2022-07-01', '2022-07-22', 21, 5, 3), ('2022-07-01', '2022-07-22', 20, 5, 3), ('2022-07-01', '2022-07-22', 19, 5, 3), ('2022-07-01', '2022-07-22', 18, 5, 3), ('2022-07-01', '2022-07-22', 17, 5, 3), ('2022-07-01', '2022-07-22', 16, 5, 3), ('2022-07-01', '2022-07-22', 15, 5, 3), ('2022-07-01', '2022-07-22', 14, 5, 3), ('2022-07-01', '2022-07-22', 13, 5, 3), ('2022-07-01', '2022-07-22', 12, 5, 3), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=5)).date(), None, 2, 5, 3, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period, period_d, smooth, a_big_timeframe |
| `tests/test_stochastic.py::test_stockhastic_plot@43` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end', [('2022-07-01', '2022-07-05'), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=4)).date(), None, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end |
| `tests/test_supertrend.py::test_supertrend@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 20), ('2022-07-01', '2022-07-10', 20), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=2)).date(), None, 20, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_vwap.py::test_vwap1@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, sma_period', [('2022-07-01', '2022-07-05', 2), ('2022-07-01', '2022-07-05', 14), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 14, marks=pytest.mark.live)]); fixtures: config_default, test_source, a_symbol, time_begin, time_end, sma_period |
| `tests/test_vwap.py::test_vwap2@28` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, sma_period', [('2022-07-10', '2022-07-15', 2), ('2022-07-10', '2022-07-15', 14)]); fixtures: config_default, test_source, a_symbol, time_begin, time_end, sma_period |
| `tests/test_vwma.py::test_vwma@11` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 14), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 15, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_williams_r.py::test_WilliamsR@13` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-10', 2), ('2022-07-01', '2022-07-10', 1), ('2022-07-01', '2022-07-10', 5), ('2022-07-01', '2022-07-31', 22), ('2022-07-01', '2022-07-22', 22)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |
| `tests/test_williams_r.py::test_WilliamsR1@30` | indicators | preserved | pytest.mark.parametrize('time_begin, time_end, period', [('2022-07-01', '2022-07-22', 22), pytest.param((dt.datetime.utcnow() - dt.timedelta(days=1)).date(), None, 22, marks=pytest.mark.live)]); fixtures: config_default, test_source, test_symbol, time_begin, time_end, period |

## TASK-003: библиотечная реализация после возобновления 19 ноября

База `a7aab18dcd34443f9a0fc2040785ca7c9c4f1119`. Эта секция уточняет назначения индикаторных строк исторической инвентаризации выше. Статус replaced означает наличие исполняемой замены, а не успешную приёмку. Все 362 архивные пары / 174 входа / 25 семейств проверяются через `tests/indicators/test_archive.py::test_archive_case[case_id]`. Точные bindings и параметры каждой пары — `purpose`, `parameters`, `comparison` в `tests/data/reference/current-processing/manifest.json`; эталоны не пересчитываются.

| Исходный узел на базе | Исполняемая замена / сохранённая проверка | Передача TASK-005 |
| --- | --- | --- |
| `tests/test_ADL.py::test_adl1@11` | test_archive.py::test_archive_case; 22 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ADL.py::test_adl2@30` | test_archive.py::test_archive_case; 2 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ADL.py::test_adl_plot@49` | test_plots.py::test_indicator_plot; те же параметры/depth/end_points, Agg/PNG вместо GUI | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ADX.py::test_adx@11` | test_archive.py::test_archive_case; 22 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_Aroon.py::test_aroon@12` | test_archive.py::test_archive_case; 33 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ATR.py::test_atr@11` | test_archive.py::test_archive_case; 2 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_Awesome.py::test_awesome@13` | test_archive.py::test_archive_case; 4 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_BollingerBands.py::test_bollinger_bands@15` | test_archive.py::test_archive_case; 5 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_BollingerBands.py::test_bollinger_bands_plot@36` | test_plots.py::test_indicator_plot; те же параметры/depth/end_points, Agg/PNG вместо GUI | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_CCI.py::test_cci@11` | test_archive.py::test_archive_case; 2 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_Chandelier.py::test_chandelier@11` | test_archive.py::test_archive_case; 4 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_EMA0.py::test_ema0@13` | test_manual.py::test_original_long_ma[ema0-*]; независимые ручные окна/рекуррентные ожидания, прежний прогрев/точность | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_Ichimoku.py::test_ichimoku@15` | test_archive.py::test_archive_case; 3 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_Ichimoku.py::test_ichimoku_plot@36` | test_plots.py::test_indicator_plot; те же параметры/depth/end_points, Agg/PNG вместо GUI | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_Keltner.py::test_keltner@12` | test_archive.py::test_archive_case; 3 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_MA.py::test_mma@14` | test_manual.py::test_original_long_ma[mma0-*]; независимые ручные окна/рекуррентные ожидания, прежний прогрев/точность | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_MA.py::test_ema@42` | test_archive.py::test_archive_case; 5 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_MACD.py::test_macd@13` | test_archive.py::test_archive_case; 4 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_MFI.py::test_mfi@12` | test_archive.py::test_archive_case; 3 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_OBV.py::test_obv@10` | test_archive.py::test_archive_case; 1 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_parabolic_SAR.py::test_parabolic_SAR@15` | test_archive.py::test_archive_case; 6 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ROC.py::test_roc@11` | test_archive.py::test_archive_case; 2 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_RSI.py::test_rsi@13` | test_archive.py::test_archive_case; 5 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_RSI.py::test_rsi1@34` | test_archive.py::test_archive_case; 5 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_SMA.py::test_sma@16` | test_manual.py::test_sma; независимые ручные окна/рекуррентные ожидания, прежний прогрев/точность | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_SMA.py::test_sma1@43` | test_manual.py::test_sma; независимые ручные окна/рекуррентные ожидания, прежний прогрев/точность | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_SMA.py::test_sma_value_error@68` | test_manual.py::test_sma_value_error; независимые ручные окна/рекуррентные ожидания, прежний прогрев/точность | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_SMA.py::test_sma_after_ohlcv_live_with_incomplete_bar@77` | transferred TASK-005 (не исполнен003) | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_stochastic.py::test_stohastic@24` | test_archive.py::test_archive_case; 105 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_stochastic.py::test_stockhastic_plot@43` | test_plots.py::test_indicator_plot; те же параметры/depth/end_points, Agg/PNG вместо GUI | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_supertrend.py::test_supertrend@13` | test_archive.py::test_archive_case; 2 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_TEMA.py::test_tema@13` | test_archive.py::test_archive_case; 4 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_TRIX.py::test_trix@13` | test_archive.py::test_archive_case; 4 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_VolumeOsc.py::test_vosc@13` | test_manual.py::test_volume_osc; независимые ручные окна/рекуррентные ожидания, прежний прогрев/точность | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_vwap.py::test_vwap1@11` | test_archive.py::test_archive_case; 11 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_vwap.py::test_vwap2@28` | test_archive.py::test_archive_case; 11 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_vwma.py::test_vwma@11` | test_archive.py::test_archive_case; 2 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_williams_r.py::test_WilliamsR@13` | test_archive.py::test_archive_case; 5 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_williams_r.py::test_WilliamsR1@30` | test_archive.py::test_archive_case; 1 архивных bindings | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ZigZag.py::test_zig_zag@18` | 88 архивных bindings: test_archive.py::test_archive_case — 32 обязательных; deferred_zigzag.py::test_archive_case — 56 фиксированных TASK-024 | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ZigZag.py::test_zig_zag1@40` | deferred_zigzag.py::test_archive_case; 2 фиксированных архивных bindings TASK-024 | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ZigZag.py::test_zig_zag_paint@67` | test_plots.py::test_indicator_plot; те же параметры/depth/end_points, Agg/PNG вместо GUI | range/online даты в pool/indicator; utcnow/None → фиксированные часы, те же параметры |
| `tests/test_ZigZag.py::test_add_last_point_after_high_uses_max_and_depth_offset@78` | tests/test_ZigZag.py::test_add_last_point_after_high_uses_max_and_depth_offset; исходный автономный regression сохранён без изменений | нет |
| `tests/test_ZigZag.py::test_add_last_point_after_low_uses_depth_offset_for_min@97` | tests/test_ZigZag.py::test_add_last_point_after_low_uses_depth_offset_for_min; исходный автономный regression сохранён без изменений | нет |

Полный код исходных decorators/fixtures/assertions с точными case IDs сохранён во внешнем evidence `TASK-003-library-resume-implementation-20261119/legacy-accounting.json`; передача всех range/live узлов — `HANDOFF-005.md` в том же каталоге. Это не launcher inventory. Исходные online диапазоны не объявлены проверенными наличием архивной пары.

Особые передачи: ADL `test_adl2` — pool 2022-07-01…31 / запрос 10…15, 1m, ma_period2/14; VWAP `test_vwap2` — тот же pool и запрос, 1h, все a_symbol, sma_period2/14 (не использовался в вызове). SMA live incomplete — btcusdt,1h,period10, >=10 OHLCV, равные время/длина SMA и конечный последний результат. Исторические архивные пары для этих sliced запросов не доказывают эквивалентность месячной истории. Все `utcnow` варианты переданы с исходными параметрами, в том числе отличающимися от архивных (MACD 8/14/2, Awesome14/20 и другие); новые эталоны не создаются.

Сравнение: ATR TR[1:], ATR/ATRP[300:], ADX DI[200:] atol1e-5, ADX полностью atol1e-8; Chandelier/Supertrend[500:], Keltner bands/width[400:], centre полностью. Остальные frozen policies без изменения, rtol=0. Полные входы без обрезки, пустые срезы запрещены. Дополнительный ручной ATR/ADX trend фиксирует первые конечные индексы.

BB z_score NaN→0 с обеих сторон, CCI expected NaN→0; SAR abs(signal) vs expected reversal NaN→0 — только на копиях для точного сохранения исходного assertion; raw nullable archive неизменен. Stochastic oscillator сравнивается только при smooth=1 (actual!=null); K/D обязательны. ZigZag исходно пропускал assert: новое точное full-axis сравнение point_type→pivot_types усиливает проверку; расхождения остаются failures. retrace_high/low/interpolated zig_zag не имеют сопоставленного выхода LTI и сохраняются без выдуманного соответствия.

Независимый тестировщик владеет `test_reference_contract.py` и `test_reference_mutation.py`; их наличие/результаты приёмки фиксируются отдельно. Ни skip, ни xfail для обязательных падений не вводятся. Проверки TASK-012 происхождения сохраняют отдельное назначение; numeric pytest их не заменяет.
# Исторический перенос TASK-003/005 на runtime 20 ноября 2026

База того переноса — `8440c97459280e6a3aef24ee8608419372125025`.
Исторический материал TASK-003 — exact `1c717ca7f124f492d5c4b5791cd59e03c3e5162d`;
TASK-005 — `423440efec5c1f76edfc134cf280feae079bc675`, с prerequisite TASK-003.
Таблицы соответствия и параметры ниже сохраняют утверждённые assertions;
старые результаты не считаются результатами нового runtime. Accepted изменения
develop сохраняются. Тот replay — tests-only, не формальный gate на старой
operational base. Raw evidence и актуальные результаты передаются root отдельно:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-003-005-additional-iteration-20261120/`.


## TASK-003: точное разделение 721 ID (20 ноября)

Уточнение пользователя передаёт ровно 58 ID в
[отложенную TASK-024](/home/t3agent/worktrees/live-trading-indicators/architecture/docs/tasks/zigzag-archive.md).
Основание — каноническое поле `TASK-024.caseIds`, отдельно сверенное с архитектурным
`docs/tasks/zigzag-archive-cases.txt`; это фиксированное членство, не выбор по результату.
В Git список хранится как `DEFERRED_CASE_IDS` в `tests/indicators/archive_partition.py`,
без чтения внешнего контракта во время pytest. Все 32 остальных архивных ZigZag,
обе исходные регрессии `tests/test_ZigZag.py`, manual/plot/loader/mutation/smoke-проверки
остаются обязательными. Scope live/range передачи TASK-005 не меняется.

| Набор исходной матрицы | Количество ID | Команда | Результат реализации |
| --- | ---: | --- | --- |
| Обязательная TASK-003 | 663 (включая 304 архивных пары, из них 32 ZigZag) | `python -m pytest tests/indicators tests/test_ZigZag.py -q --junitxml=.pytest_cache/task-003.xml` | 663 passed, exit 0 |
| Явная передача TASK-024 | 58 архивных ZigZag | `python -m pytest tests/indicators/deferred_zigzag.py -q --junitxml=.pytest_cache/task-003-deferred.xml` | 58 failed, exit 1, raw diagnostics сохранены |
| Новые controls разделения | Отдельно от 721 | Независимый tester владеет `test_deferred_partition.py` | Не входят в этот implementation-прогон |

Окружение, малый профиль и точные правила — в [методике](indicator-tests.md#запуск).
Тело строгого runner перенесено в `run_archive_case(reference, case_id)` без изменения.
Файлы наборов вызывают один runner с теми же полной историей, публичным API, временем,
NaN-масками, категориями, expected и допусками. Deferred исключён из default pytest
только именем файла; skip/xfail и общий фильтр по ZigZag не используются.

Исходная коллекция подготовленного HEAD `37353ef3153a631f23e1b5f451eeb9688396e8ac`
содержит 721 уникальный ID и точно совпала с историческим raw `indicators.xml`.
После нормализации только deferred-имени файла к `tests/indicators/test_archive.py`
получены непересекающиеся 663 и 58 ID; объединение равно исходным 721 без потерь.
Helper проверяет уникальность/форму ID, наличие списка передачи, размеры и семейства;
load_case сохраняет полную проверку frozen schema и корпуса для каждого случая.
Новые controls не могут незаметно увеличить число исходных сценариев.

Raw JUnit, pytest log, exit codes, fixed-ID SHA-256, биекция original/current nodes,
import identity, малый прогон с мутацией и cleanup сохранены вне Git:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-003-partition-implementation-20261120/`.
Operational base TASK-003 — `46179ea8b9cb43b08c936c43d93ac2d6318a1313`.
Это результат реализации, без заявления формальной приёмки. TASK-024 остаётся отложенной;
исследование причин, production-исправления, новые expected и изменения processing pin
не входят в разделение. TASK-012 продолжает собственные проверки происхождения.


## TASK-005: исторический срез 19 ноября 2026

Эта запись уточняет передачу range/live-аспектов из TASK-003 выше. Реализация
TASK-005 `0be95d978a90e2eba4de36e200fa8ee1c25565f3` перенесла семь исходных
scenario/weekly/calendar/cluster модулей в `tests/scenarios/`; подробная таблица
замен и изменённых границ находится в [scenario-tests.md](scenario-tests.md).
Локальный OnlineSource и управляемые часы сохраняют реальные агрегацию, SQLite
и кэш LTI. Независимые ожидания OHLCV заданы вручную; исходные архивы не изменены.

Все 42 переданных узла TASK-003 представлены 192 вариантами вызовов и 651
прошедшим temporal/range-кейсом. Точные параметры/домены находятся в
[legacy_indicator_cases.json](../../tests/scenarios/legacy_indicator_cases.json).
Это проверка диапазонов и времени, а не замена архивных численных сравнений
TASK-003 или подтверждение происхождения неизвестных исторических входов.

Авторский обязательный pytest TASK-005: 956 passed / 22 failed без пропусков.
Открыты weekly close, форма cluster mv_price и OHLCVM plot; их классификация
требует независимой проверки. Evidence: внешний каталог VM
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-005-library-resume-implementation-20261119/`,
включая HANDOFF-MIGRATION.md, failures.json и DEFECTS.md. Интеграционные проверки,
независимые тесты и ревью фиксируются отдельно. Ни TASK-003, ни TASK-005 не READY;
обязательные падения и зависимость TASK-003 блокируют последующую приёмку.

Уточнение TASK-005 от 20 ноября (canonical SHA-256
`e87ad3e100d7c78e61ccccd67ddcea11174fa76d2c9cddb22c3d85f5b8946b8d`):
из десяти вариантов `test_calendar::test_weekly_ranges` девять fixed сохранены;
live begin=2025-02-08/end=None выделен в `test_weekly_live_closes_on_same_pool`.
Он проверяет шесть пустых колонок в воскресенье и одну закрытую неделю с меткой
понедельника 2025-02-03 и объёмом 7×3=21 на том же pool после перехода часов
на 2025-02-10T00:00 UTC. Остальные соответствия и 651 handoff-вариант неизменны.

### Текущая интеграция TASK-005 после TASK-022/023

Операционная база — `b53e43503f00dfc3d06a3112587ecd2f01c12c32`. Принятые
изменения TASK-003/024 выше сохранены. Восемь отсутствовавших сценарных
файлов перенесены из `43519fc`; действующие fixtures и live-проверки
TASK-022/023 не заменяются историческими копиями. Семь исходных legacy-модулей
заменены перечисленными сценарными модулями. Исходные 1040 ID и дополнительные
64 budget ID сверяются отдельно; weekly 18 и handoff 651 входят в эти 1104.
Runtime replay TASK-023 дал 1104 passed, но формальный gate TASK-005 и ревью
нового SHA фиксируются отдельно. Это не приёмка TASK-024 и не whole-library green.

## TASK-007: сокращение на принятой базе 20 ноября 2026

Исходная база `b321328c2ca310e4e87c42b4367e792b5fb2a8ce`; полный обычный
набор до правок содержит 2323 исполняемых ID (`indicators/core/scenarios/adapters`,
`-m 'not benchmark'`). Исторические секции выше сохраняются как источник соответствий.
Эта секция уточняет только перечисленные ниже строки. Формальная приёмка и
интеграция выполняются отдельно root/reviewer.

| Исходная проверка на базе | Статус / исполняемая замена | Обоснование |
| --- | --- | --- |
| `core/test_input_parameters.py::test_dates`, 132 ID | 84 preserved; 48 removed-duplicate | Все market×TF остаются на int/pool; весь date×API×TF на etcusdt; весь date×API×market на 1h. Полный cross 1m/5m сохранён из-за разных page limits 1000/1500/500. Удалённый вариант указывает три конкретных retained ID. |
| `scenarios/test_intervals.py::test_fixed_bounds`, 66 ID | 36 preserved; 30 removed-duplicate | Обе ветви уже используют один clear_data и одинаковые quote/config/range assertions. Отличается только log_level. Каждый symbol×TF сохранён в INFO, каждый symbol — также в DEBUG на 1h. |
| `scenarios/test_indicator_ranges.py`, Supertrend v1/c0 и v3/c0 | 2 removed-duplicate → v0/c0 и v2/c0 соответственно | Все поля полного runtime record, кроме исторической метки variant, равны. Те же period2/20, даты, полный вход и прогрев, restart и runner. |
| Там же VWAP1 v1/c0 и VWAP2 v1/c0, по 10 symbols | 20 removed-duplicate → соответствующий v0/c0 с тем же symbol/TF | Исходный sma_period не передавался VWAP. Оба runtime kwargs пусты. Равны все поля, кроме variant, включая месячный pool для VWAP2. |
| Остальные ID ordinary baseline | preserved | Исходные ID, assertions, полные входы и допуски сохранены. |
| `core/test_reduction_examples.py`, 8 ID | added | Literal MA1/2, ROC1, WilliamsR2 с равными экстремумами, VWMA2 с одним нулевым объёмом; растущая/падающая/постоянная цена; два first-seed MA примера; длины period−1/period/period+1. |

Это не сокращение временной оси и не замена численного oracle сравнением batch/live.
В `legacy_indicator_cases.json` сохранены все 192 исходных записи/42 узла и их ID;
`execution_cases` удаляет из коллекции только четыре явно перечисленные variant-записи
после строгого сравнения остальных полей. Расширение по symbols превращает их в 22
сценария. Из 651 handoff ID исполняются 629, все исходные 651 имеют явное назначение.
Исторические 1040 сценариев: 988 preserved + 52 removed-duplicate с заменами;
64 TASK-022 budget ID сохранены отдельно, итого новый scenarios-run 1052 ID.
TASK-023 range/cutoff, все live, weekly (включая реальный переход TASK-017),
repainting и необходимые длинные истории не сокращены.

Особое решение TASK-003/024 сохраняется буквально: 304 обязательных архивных ID,
включая 32 ZigZag; исходные manual/plot/loader/mutation/smoke и обе автономные
`tests/test_ZigZag.py` regression. Биекция **721 = 663 + 58** и её 20 независимых
controls неизменны. Deferred58 собирается только явным runner; здесь не запускался.
Не изменены ни архивные inputs/expected, ни manifest/provenance/pins, ни policies.

Полная machine-readable карта строится командой
`python -m tools.testdata.reduction_audit --baseline BASE_COLLECTION.json
--candidate CANDIDATE_COLLECTION.json --output MAP.json`.
Она перечисляет каждый исходный ordinary ID, retained targets и основание, все новые ID;
отвергает необъяснённые потери и проверяет равенство четырёх runtime-record пар.
`preserved` не смешивается с `removed-duplicate`, controls — с исходными 663,
budget64 — с историческими 1040. Mapping не переименовывает архивные caseIds.
Команды, измерения и ограничения — в [test-size-report.md](test-size-report.md).
