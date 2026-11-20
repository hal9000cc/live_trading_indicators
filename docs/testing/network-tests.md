# Адаптеры и предрелизная сеть (TASK-006)

Нормативная основа: AC-07, R-04/R-06 согласованных
`docs/architecture/spec.md`, интерфейсы `docs/architecture/architecture.md`,
`docs/testing/offline-tests.md`, постановка M3, канонический контракт TASK-006.
В базе этой ветки архитектурные документы отсутствуют; согласованный экземпляр
доступен на VM в `/home/t3agent/worktrees/live-trading-indicators/architecture/`.
Эта инструкция не изменяет требования и не подтверждает приёмку или выпуск.

## Автономная проверка

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/adapters -q
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/infrastructure -q
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/network --collect-only -q
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/network --collect-only --run-network -q
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/network -q -rs
```

Используется подготовленное окружение CPython 3.11–3.15 (см.
[development.md](../development.md): Linux prerequisites, test extra и проверка PATH).
HTTPError retry-проверки и SQLite fault/recovery остаются содержательными
и обязательными на каждой из пяти версий; обновление матрицы их не изменяет.
Для независимой проверки
до интеграции gate его корень можно временно добавить в `PYTHONPATH`; тесты
импортируют `tools.testing.check_network_report` обычным способом. Чужой файл
инструмента не копируется. После интеграции внешний путь не требуется.

`tests/adapters/test_adapters.py` проверяет реальную обработку LTI на границе
`urllib.request.urlopen` и клиента CCXT `fetch_ohlcv`. Покрыты все восемь
источников: endpoints, регистр символа, временные параметры/лимиты, типы и
значения всех шести полей, дополнительные параметры без передачи служебного
`limit` в `params`, несколько страниц и пустой ответ. Отдельно проверяются
таймауты/сеть, Binance HTTP 408/429/500/502/503/504, CCXT rate limit,
восстановление после ошибки, ровно три попытки и две управляемые задержки,
терминальные ошибки без повторов, неизвестный символ, некорректный JSON,
кэш exchangeInfo и перекрывающиеся CCXT-страницы. Все реальные ожидания
в adapter-наборе запрещены fixture; retry-тесты записывают задержки в список.

`transport.py` создаёт только внешний wire-input: цены O/H/L/C =
100/104/98/102 и объём 7 на бар. Исключение для независимости клиентов:
в `test_two_ccxt` close Bybit = 103. Месячные wire-ответы согласованы с
дневным входом (7 × число суток месяца), без использования функций LTI.
Границы, пагинация, декодирование, агрегация, восстановление и SQLite-кэш
выполняются настоящей LTI. Ожидаемые значения не вычисляются LTI.

`test_network_report.py` использует минимальные искусственные XML: оба корня,
строки/bytes, все восемь источников, удаление каждого источника, пустой отчёт,
ложные counters, пустые/отсутствующие/неизвестные/конфликтующие properties,
чужой SHA, skip/failure/error даже при другом успешном кейсе того же источника,
посторонние cases, конфликт classname/file и повреждённый XML.
Тесты CLI проверяют коды 0/1/2; отдельный процесс проверяет импорт без I/O.
Тесты не подстраивают ожидания под код инструмента и не используют skip/xfail.

`test_smoke_report.py` выполняет реальный pytest с `junit_family=xunit2`
для настоящих восьми smoke-кейсов, подменяя только внешний transport/client
временным plugin. Независимый audit sentinel запрещает любой реальный socket.
Проверяются SHA из Git, properties каждого кейса, полнота и принятие gate;
при синтетическом отказе все восемь кейсов должны упасть, gate — отклонить
отчёт. Ещё два subprocess-запуска collection запрещают даже конструирование
клиента/вызов urlopen с флагом и без него. Это проверка проводки, не бирж.

Ранний guard/изоляция и запрет сети unmarked-тестам принадлежат TASK-002;
`--run-network` их не отменяет. Их проверки находятся в
`tests/infrastructure/`. В default-run восемь настоящих network-кейсов явно
skipped до fixtures с причиной необходимости флага; такой отчёт gate отвергает.

## Обязательная матрица и настоящий запуск

| Source ID | Источник LTI | Явный инструмент |
| --- | --- | --- |
| binance_spot | binance | ethusdt |
| binance_usdm | binance | um/ethusdt |
| binance_coinm | binance | cm/ethusd_perp |
| ccxt_binance | ccxt.binance | ETH/USDT |
| ccxt_binanceusdm | ccxt.binanceusdm | ETH/USDT:USDT |
| ccxt_binancecoinm | ccxt.binancecoinm | ETH/USD:ETH |
| ccxt_bybit | ccxt.bybit | ETH/USDT:USDT |
| ccxt_bitget | ccxt.bitget | ETH/USDT |

На источник приходится один небольшой smoke-кейс: шесть закрытых часовых
баров за вчера по UTC (LTI загружает максимум сутки). Проверяются точные
времена/порядок/границы, float64, конечность OHLCV, положительные цены,
неотрицательный объём и соотношения high/low/open/close. Пустые бары не
восстанавливаются и не разрешены. Исключения сети не перехватываются:
недоступная биржа означает failure. Маркер только `network`, все реальные
кейсы только в `tests/network/`. Импорт и параметризация содержат статическую
матрицу; создание клиента и запрос происходят при исполнении.

В чистом интегрированном checkout кандидата отдельно выполнить:

```bash
candidate_sha=$(git rev-parse HEAD)
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/network --run-network -m network -o junit_family=xunit2 --junitxml=.pytest_cache/network-report.xml
python tools/testing/check_network_report.py .pytest_cache/network-report.xml --expected-commit "$candidate_sha"
```

Обе команды должны успешно завершиться. Gate: 0 — полный успешный отчёт,
1 — rejected, 2 — usage. Отчёт пустой, с пропущенным источником, skip,
failure/error или другим SHA не разрешает выпуск. Ложные XML counters
не заменяют testcase. Для каждого testcase записаны свойства `lti_source`,
`lti_commit`, `python_version`, `lti_version`, `ccxt_version`, `run_utc` через
pytest `request.node.user_properties`, проверенный с xunit2. `lti_commit`
получается командой Git относительно самого checkout, без значения извне.
`classname` должен указывать `tests.network...` либо `file` —
`tests/network/...`; если указаны оба, оба должны быть корректны.
Происхождение нельзя вывести из имени теста или suite properties.

Сохранить XML, stdout/stderr, exit codes, версии и полный SHA в evidence.
После изменения кандидата нужен новый настоящий запуск. Синтетический
успех не доказывает совместимость с биржей и не разрешает выпуск.
Недоступность региона/IP или смена инструмента не исключают источник:
требуется повторный успех либо отдельное решение пользователя.
Настоящие биржи в поручении независимого тестировщика не запускались.

## Полная карта legacy-сценариев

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

## TASK-008: отдельный допуск кандидата

Принятая TASK-006 и успешный offline-run сохраняют своё назначение. Tox и
`check_offline_run.py` проверяют ordinary-run; они не выполняют и не заменяют
реальные запросы предрелизного gate. Полная процедура автономной композиции —
[final-validation.md](final-validation.md), установка —
[development.md](../development.md).

После отдельного разрешения выпуска нужен полный настоящий запуск команд gate
выше на неизменном SHA кандидата со всеми восемью источниками; также сохраняется
сетевое покрытие history-bounds из принятой TASK-020. Подготовку окружения,
collection и синтетические проверки gate нельзя выдавать за такой запуск.
Неуспех, недоступность хотя бы одного обязательного источника, skip или другой
SHA оставляют выпуск заблокированным до нового успеха либо отдельного решения
пользователя. Автоматическое расписание не создаётся.

В TASK-008 этот реальный exchange-run — **NOTRUN, не авторизован**. Возможность
скачать обычные package/build dependencies для изолированного venv не разрешает
доступ к биржам и не подтверждает выпуск. Deferred58 TASK-024 также остаётся
WAITING_USER и к сетевому gate не относится.
