# Сценарные библиотечные тесты TASK-005

> Разделы ниже сохраняют историю переноса. Текущий состав и порядок проверки
> описаны в разделе «Операционная интеграция после TASK-022/023» в конце документа.

Контракт: `/home/t3agent/task-contracts/live-trading-indicators/TASK-005.json`,
редакция 19 ноября 2026. Основа переноса — Git
`a7aab18dcd34443f9a0fc2040785ca7c9c4f1119`. Этот документ описывает методику,
а не приёмку. Незакрытые обязательные падения блокируют приёмку.

## Запуск

Из корня checkout, в окружении проекта:

```bash
python -m pytest tests/scenarios/test_small_path.py -q --junitxml=.pytest_cache/task-005-small.xml
python -m pytest tests/scenarios -q --junitxml=.pytest_cache/task-005.xml
```

На текущей VM интерпретатор находится в
`/home/t3agent/.t3/projects/live_trading_indicators/.venv/bin/python`.
Флаг `--run-network` не нужен. Bootstrap `tests/conftest.py` остаётся прежним:
сеть запрещена до collection, настройки/БД/кэши/логи направляются в временные
каталоги, HOME не подменяется. SQLite-соединения сценарных объектов закрывает
fixture `pools`, каталоги удаляет общий bootstrap. Никаких новых архивов,
.NET, внешнего генератора, реального sleep или launcher нет.

## Источник и часы

`support.source.LocalSource` реализует существующий `OnlineSource`.
Ему передаётся последовательность словарей `(symbol, native_timeframe) -> rows`.
Строка — время и пять полей OHLCV. `select(index)` переключает состояние явно,
`requests` хранит state/symbol/timeframe/start/end. Запрос фильтрует заданные
сырые строки по включительным границам и возвращает копии массивов. Пустой
ответ — None; незаданный ключ — ошибка. Источник не агрегирует и не рассчитывает
индикаторы. Его test-only модуль регистрируется только в sys.modules; публичный
путь — `Indicators('scenario_local', ...)`. Фабрика источника является внешней
границей подмены. SourceData, SQLite, восстановление пропусков и формулы LTI настоящие.

`support.clock.Clock` предоставляет now/set/advance. Подменяются только локальные
алиасы `dt` в `indicators_set` и `datasources`: чтения utcnow/now получают один UTC.
Глобальные datetime, NumPy и алгоритмы не подменяются. Часы устанавливаются до
создания Indicators. Архивные/исторические сценарии выполняются после их окончания;
для live используется фиксированное время, которое продвигает сам тест.

## Первый малый путь

`test_small_path.py` использует 24 завершённых часовых бара 1 января и текущий
день 2 января. В 02:10 текущий бар 02:00 имеет `(36,38,35,37,10)`, затем в 02:15
получает `(36,40,34,39,20)`. Подтверждённые предыдущие бары совпадают полностью.
При закрытии в 03:00 источник открывает новую свечу `(39,39,39,39,0)`; через секунду
она становится `(39,42,38,41,7)`. Для SMA2 вручную проверены, среди прочего,
36.5 → 37.5 у обновляемого бара и 40 у следующего. Проверяются точные временные
оси, OHLCV, неизменная подтверждённая история и журнал всех восьми запросов.
Затем новый Indicators читает 22:00–23:00 1 января из той же временной SQLite:
результат точный, source.requests не меняется, счётчик чтений БД равен одному.
В SQLite находится один сохранённый завершённый день; текущий день не сохраняется.

Соседний отрицательный тест меняет только ожидаемый volume в памяти 200 → 201.
Тот же `assert_rows` обязан назвать время, поле, expected и actual. Тестовые
массивы/ожидания на диске не меняются.

Дополнительный ручной пример агрегации находится в `test_calendar.py`:
8 дневных строк 6–13 января; для завершённой недели 6–12 января ожидаются
O=10, H=18, L=9, C=17, V=1+2+3+4+5+6+7=28. 13 января принадлежит следующей
незавершённой неделе. Источник получает только запросы 1d, weekly рассчитывает LTI.
Этот тест сохраняет открытое расхождение текущего src (C=18).

## Виды сравнений

- Архивные входы: все 15 вариантов существующего `ohlcv_set` (10 ZIP-входов и
  их дневные пары) возвращаются локальным источником без изменения; fixed/flex,
  cold/warm/restart, внутренние срезы и расширение проверяют все поля и время.
  Это не новые архивные индикаторные expected.
- Ручные OHLCV/недельные/календарные/cluster ожидания независимы от LTI.
  Календарь явно учитывает 29 февраля 2024, 91/92 дня кварталов, 366/365 дней годов.
  В cluster-примере минутные H=12/L=9/C=12/V=3 дают за час веса 60 при 9 и
  120 при 12, границы 12 корзин [9,12], maximum-volume price 11.875.
- Incremental/batch проверяет согласованность на одной полной истории:
  локальный OnlineSource + реальная БД против `Indicators(dataframe)` на тех же
  сырых строках. Сравнение не заменяет архивные численные тесты TASK-003.
  История не обрезается ради прогрева: сначала batch на полном исходном ряду,
  затем выходной срез, независимо заданный raw snapshot, begin/end, clock и incomplete.
  До batch проверяются полная ось и формы исходного, changed и grown результатов;
  actual.time не задаёт expected-окно. Подтверждённый префикс changed/grown
  совпадает с копией исходного результата у индикаторов без перерисовки.
  ADL/VWAP имеют явную точку начала накопления:
  в обоих публичных вызовах передаётся один диапазон. Ручной пример проверяет
  ADL=[9,21], ADL-SMA2=[NaN,15], VWAP=[16,120/7] в выбранном поддиапазоне.
- Допустимая перерисовка отделена от стабильной истории: у ZigZag с
  `end_points=True` последний неподтверждённый high меняется 11 → 14,
  подтверждённые low/high/low 9/16/8 остаются прежними. На каждом состоянии
  incremental и batch совпадают целиком. Общая неизменность всего префикса
  не приписывается индикаторам с перерисовкой/смещением, например Ichimoku.

`assert_values` проверяет время, непустоту, формы, маски NaN и значения.
OHLCV и batch сравниваются точно; ручная SMA15 использует прежний абсолютный
допуск SMA `1e-12`, rtol=0. Архивные допуски/прогрев принадлежат TASK-003
и этим набором не изменяются. Нет skip/xfail для обязательных дефектов.

## Карта исходных сценариев 005

Исходные файлы удалены после переноса; их код доступен в базовом SHA выше.
Параметры symbol/timeframe сохраняются, источник заменяется локальной границей.
Два старых config-профиля bounds остаются отдельными параметрами; оба изолированы
общим bootstrap (DEBUG/INFO). Бессмысленные дубли без проверок не выдаются за
отдельное численное покрытие.

| Исходный файл / функции | Новое место в tests/scenarios | Сохранённый смысл |
| --- | --- | --- |
| fixed: test_fix_wo_time | test_intervals::test_archived_input_cold_warm_restart[fixed] | Все архивные OHLCV, cold count_file_load=0, warm без fetch/SQL-load, restart с SQL-load без fetch; 50h/end_bar_time — test_manual_50h_bounds_and_intraday_grow[fixed] |
| fixed: test_fix_with_time | test_intervals::test_archived_slices_and_expansion[fixed] | Pool шире запроса, внутренние границы, неизменные requests и count_file_load на обоих срезах |
| fixed: test_fix_wo_time_many_symbols | test_intervals::test_fixed_many_symbols | Все 10 исходных symbol, 1m |
| fixed: fortest_fix_with_time_chec_boounds + cl/cf | test_intervals::test_fixed_bounds | 3 symbol × 11 TF × 2 конфигурации, SMA2 и выход из периода; requests/count_file_load неизменны после обоих вызовов |
| flex: test_flex_1 | test_intervals::test_archived_input_cold_warm_restart[flex], test_archived_slices_and_expansion[flex], test_manual_50h_bounds_and_intraday_grow[flex] | Архивные поля; begin+TF+1ms, end begin+50h−1ms → begin+50h+TF, точные first/last/end_bar_time, без новых fetch/SQL-load (3 symbol × 1m/1h) |
| flex: test_flex_2 | test_intervals::test_archived_slices_and_expansion[flex] | Одноточечный запрос и расширение на архивную историю |
| flex: test_flex_3 / test_flex_4 | test_intervals::test_flex_extension_restart | 3 symbol × 4 TF: offset=0 передаёт datetime64[D] begin=end (полные сутки), end=begin+1D/+2D даёт 2/3 суток; offset=3600050ms сохраняет ms-границы; точные длины/оси/префиксы, warm без fetch/SQL-load, restart без fetch |
| flex: test_flex_5 | test_intervals::test_flex_sma_range | 3 symbol, SMA15, 1h; неиспользовавшийся a_timeframe_short заменён явным 1h |
| live: test_live_1 / test_live_2 / test_live_3 | test_live::test_live_confirmed_history | 10 symbol, 1m/1h, 1/2 бара и сутки; repeat без SQL-load, +1 fetch/≥2 fetched bars; next-bar без SQL-load, ровно +1 fetch/+3 fetched bars, прежняя история неизменна; 1h расширяет исходную матрицу |
| incomplete: test_fix_live_with_incomplete_1 / _2 | test_live::test_incomplete_update_and_midnight | 6 активных symbol, 1m/1h, изменение свечи и переход суток, count_file_load не меняется |
| incomplete: test_fix_live_with_incomplete_3 | test_live::test_incomplete_volume_all_timeframes | 2 UM symbol × все 11 TF, явное изменение объёма без retry/sleep/SQL-load |
| 1w: test_timeframe | test_calendar::test_week_start | Все 7 исходных дат |
| 1w: test_1w | test_calendar::test_weekly_ranges, test_manual_week_ohlcv_with_trailing_partial | Все 10 исходных вариантов, неполные недели, Monday UTC и ручные поля |
| calendar: test_calendar_begin_of_tf | test_calendar::test_calendar_start | Все 6 исходных границ |
| calendar: test_calendar_ohlcv_aggregation_from_days | test_calendar::test_calendar_aggregation | 1M/3M/1Y: first O=11, last C=19, внутренние H=40/L=2 на разных днях, сдвиг цен +100 на каждый следующий период; ручные объёмы и leap day |
| calendar: test_calendar_slice_inside_month/quarter/year | test_calendar::test_calendar_slices | Все 3 исходных диапазона |
| calendar: test_calendar_too_little_data | test_calendar::test_calendar_partial_rejected | Исходный диапазон + границы неполных месяца/квартала/года |
| calendar: test_calendar_volume_indicators | test_clusters::test_calendar_clusters | Все исходные диапазоны/TF, bins, mv_price, ручные веса |
| clusters: test_clusters | test_clusters::test_clusters_multitimeframe | Все 10 symbol, fixed/live, native 1h+1m; ручные OHLCVM/hist/mv_price |
| clusters: test_ohlcvm_show | test_clusters::test_ohlcvm_plot_seconds | ethusdt, 1h/1s, исходные 2 суток, Agg/PNG и cleanup вместо GUI show |

Запрос за пределы архивной пары не получает фиктивные рыночные бары. Там, где
старые тесты делали запрос на 50 часов, проверяемое полное OHLCV-содержимое
фиксируется доступной парой; граница широкого pool остаётся в fixed-slice.
Исходные 50h/end_bar_time и внутридневной grow восстановлены отдельно на
ручном native OHLCV в test_manual_50h_bounds_and_intraday_grow: это не рыночный
хвост архивной пары. Полные суточные расширения и восстановление пропусков
проверены на ручных входах. Новые группы `test_gaps` сохраняют NaN/zero-volume
и проверяют
restore/endpoints/fraction/consecutive, ошибочные интервалы и отсутствие запросов.

## Передача из TASK-003

`legacy_indicator_cases.json` сохраняет 42 узла handoff, 192 варианта публичных
вызовов, исходные параметры/диапазоны и домены symbol/TF. После разворачивания
получаются 651 обычный pytest case в `test_indicator_ranges.py`. Имена pytest
содержат прежний function@line, variant, call, symbol, timeframe. `utcnow`
развёрнут относительно `2025-01-10T12:00:00`; исходные None-end остаются live
при управляемых часах. Исключение исходного source CCXT у ZigZag означает только
замену внешней границы: symbol `BTC/USDT:USDT`, 1d, даты и delta=0.5 сохранены.

Происхождение таблицы — точный handoff 003, его SHA-256 записан в provenance.
Статическая процедура извлечения сохранена в evidence; исходные tests/test_*.py
из scope003 здесь не изменяются. Численные expected и графические проверки
индикаторных plot-узлов остаются за 003, наша часть — их режим/диапазон.
Специальный SMA-after-OHLCV узел сохраняет OHLCV-first, period=10, вызов без
явного диапазона, равенство времён/длин и finite last SMA.
`test_range_contract.py` прогоняет реальный RSI period=12 live с 720 подтверждёнными
5m строками. После расчёта копия возвращаемого результата намеренно теряет первую
строку (720→719) либо получает сдвиг времени на update/grow; тот же runner обязан
отклонить её по field=time. Отдельно отклоняется укороченное поле RSI при полной
оси; неизменённая копия проходит. Источник, SQL, часы и расчёт не заглушаются.

Собственный полный список и фактические результаты передаются root в
`HANDOFF-MIGRATION.md` evidence-каталога. Общую test-migration-map.md пишет 003.

## Открытые дефекты и ограничения

На исходном src воспроизводятся неверный weekly close при хвосте неполной
следующей недели, двумерный VolumeClusters.mv_price и ошибка графика OHLCVM
при пустой группе падающих свечей (float64 x против timedelta64 width).
Тесты сохраняют обычные падения. Подробные expected/actual, XML и команды
конкретного запуска находятся во внешнем evidence TASK-005-library-resume-implementation-20261119.
Исправления ревью R005-01/03/05 описаны выше; evidence их реализации —
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-005-library-review-fix1-implementation-20261119/`.
Продуктивные исправления и окончательное независимое ревью этой композиции
не входят в коммит исправления тестов. Обязательные failures остаются видимыми;
успешные controls не означают приёмку.

## Replay на принятом runtime 20 ноября 2026

Материал exact `423440efec5c1f76edfc134cf280feae079bc675` перенесён отдельной
дельтой после TASK-003 на `8440c97459280e6a3aef24ee8608419372125025`.
Все 651 handoff-вариант, R005-01…05, source/clock, assertions и негативные
controls сохранены побайтно; семантические несовместимости не исправляются
под новый runtime. Результаты в предыдущих разделах относятся к истории.

Перед полной матрицей запускается малый `test_small_path`. На текущем runtime
его точное транспортное ожидание конца первого live-запроса `02:25:00.000`
расходится с фактическим `02:10:00.001` при часах `02:10:00`; OHLCV совпадает.
Утверждение остаётся обязательным failure. Это требует решения root о
совместимости утверждённого тестового контракта с принятыми live-границами;
изменение запроса или expected не входит в перенос.

Дополнительный внешний малый профиль независимо выполняет публичные
history/update/repeat/close/next/OHLCV/SMA/SQLite/restart стадии, закрывает
соединения и завершает producer. Только после его завершения другой процесс
читает ту же временную SQLite, сравнивает OHLCV/hash/import identity и проверяет
отсутствие новых source requests; затем удаляется общий временный каталог.
Этот диагностический профиль не заменяет красный `test_small_path` и не
подтверждает старые транспортные assertions.

Raw XML/log/nodeIDs/exits, identity, cleanup и текущие результаты находятся
в `/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-003-005-additional-iteration-20261120/`.
Это библиотечный replay, не формальный gate. Operational base канонического
контракта root должен актуализировать отдельно до официальной приёмки;
зависимость TASK-003 остаётся открытой при его обязательных failures.

### Утверждённое разделение weekly fixed/live

По редакции canonical TASK-005 с SHA-256
`e87ad3e100d7c78e61ccccd67ddcea11174fa76d2c9cddb22c3d85f5b8946b8d`
и постановке `57f704b` изменено только ожидание live-строки недельной матрицы.
Девять fixed-вариантов `test_weekly_ranges` сохранены без изменения. Новый
`test_weekly_live_closes_on_same_pool` создаёт один pool с началом 2025-02-08,
без конца, incomplete=False/endpoints_required=False: в воскресенье 9 февраля
12:00 UTC все шесть колонок пусты; в понедельник 10 февраля 00:00 UTC тот же
pool возвращает одну неделю с меткой 3 февраля и OHLCV=(10,15,8,12,21).
Дневной источник сохраняет историю с 1 января; отдельно проверяются семь
дат 3…9 февраля, семь объёмов по 3 и их сумма 21. Никакой observation-файл
не читается тестом. Fixed без полной недели по-прежнему требует
LTIExceptionTooLittleData. Перед новым полным replay проходит недельный срез
из всех девяти fixed-вариантов, нового live-перехода, week-start и ручного
weekly-tail примера. Прочие assertions, corpus и допуски не меняются.

## Операционная интеграция после TASK-022/023

База формального кандидата TASK-005 — принятый develop
`b53e43503f00dfc3d06a3112587ecd2f01c12c32`. TASK-003 принята; 58 строго
перечисленных архивных ZigZag остаются в отложенной TASK-024 и не относятся
к сценарной матрице. Принятые source/clock/assertions, live-проверки и
инкрементальные регрессии TASK-022, а также три файла TASK-023 сохраняются.
Восемь оставшихся файлов сценариев взяты побайтно из `43519fc1386ad7c9aea71b360b699dc5f25ca576`;
семь заменённых legacy-модулей удалены, таблицы соответствия выше сохранены.

Старые блокеры weekly close, VolumeClusters и directional plotting относятся
к исходной базе. Последующие исправления приняты отдельными задачами.
Транспортные ожидания пяти кейсов уточнены принятой TASK-023; прежние 60
падений повторного live-чтения закрываются принятой TASK-022. До формальной
интеграции полный runtime-export показал 1104 passed: исходные 1040 ID
(60 + 5 + 975) и 64 добавленных budget ID. Это не заменяет официальный gate
и независимое ревью нового коммита TASK-005.

Порядок проверки: малый сквозной public API → локальный источник → SQLite →
завершение producer → отдельный reader без адаптера → сверка шести колонок,
импортов и SHA, integrity_check, завершение и cleanup. Затем недельный
срез, включая fixed/live, и полный обязательный `tests/scenarios`.
Ожидаемая коллекция — 1104 ID без skips/xfail; weekly — 18 и handoff — 651,
оба являются подмножествами общей матрицы. Приёмка подтверждается только
защищённым Git и журналом, а не историческими результатами этого документа.

Ограничение принятой TASK-022: конфликт двух заранее прогретых экземпляров
с общей SQLite остаётся вне сценария одного экземпляра. Реальная сеть здесь
не используется; отдельный прогон всех согласованных бирж обязателен перед
выпуском версии. Материалы подготовки и свежего ревью находятся во внешних
каталогах evidence `TASK-005-operational-preparation-20261120` и
`TASK-005-operational-review-20261120`.
