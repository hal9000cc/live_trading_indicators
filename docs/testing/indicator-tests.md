# Автономные проверки индикаторов (TASK-003)

Документ описывает загрузчик эталонов и процедуру автономной проверки.
Историческое разделение корпуса от 20 ноября: 663 обязательных случая и 58
отложенных. Команды для текущего checkout приведены ниже; полная процедура —
в [итоговой проверке](final-validation.md). Исторические результаты не подтверждают
успех текущего запуска.

`tests/support/reference.py` экспортирует `load_case(case_id, *, manifest_path=None)`
и `assert_case(actual, case)`. Default —
`tests/data/reference/current-processing/manifest.json`: 174 datasets, 362 cases,
25 архивных семейств. Старый root manifest (107 datasets / 180 cases) не является
полным default-корпусом TASK-003. Входы реконструированы; совпадение чисел не доказывает
идентичность исторических котировок.

`ReferenceCase` — frozen dataclass с `metadata` (поля case), `dataset` (поля dataset),
`inputs` и `expected`. Вложенные словари доступны только для чтения, списки становятся
кортежами. Массивы опираются на immutable bytes: даже `setflags(write=True)` запрещён.
`inputs['time']` хранит int64 в единице `dataset['time_unit']`, OHLCV — float64.
Для публичного `Indicators(dataframe)` вызывающий тест создаёт DataFrame из полной
истории входов, переводя время в datetime64 с этой единицей. Helper не импортирует LTI.

Каждый вызов заново читает manifest и проверяет schema version, структуру case metadata,
уникальность IDs, dataset references и отсутствие неиспользуемых datasets. Для выбранной
пары frozen schema validators проверяют metadata dataset, NPZ paths, SHA-256, полный
набор полей, dtype, shape, временную сетку, диапазоны, категории, nullable и comparison
policies. Бинарные данные других пар проверяются при их собственном `load_case`;
проверка всего корпуса остаётся отдельной проверкой TASK-001. Кэша нет: изменение
manifest, schema metadata или выбранного NPZ между вызовами не скрывается.
`manifest_path` предназначен для синтетических негативных fixtures. Ошибки чтения
содержат case ID. Нет pickle, внешних архивов, сетевых вызовов, генерации и write fallback.

Сравнение принимает IndicatorData-like объект с numpy-массивами атрибутов либо mapping
таких массивов. Формы каждого сравниваемого выхода и времени должны совпасть с полной
историей. Разрешены datetime64 и int64 time (в единице dataset); datetime64 сравнивается
без округления субмиллисекундных отличий. `time_shift` означает число баров: положительный
сдвиг требует более поздней actual-оси на `shift * timeframe_step`. Границы `start:stop`
применяются только к сравнению выходов, не сокращают вход или историю расчёта.
Используются только абсолютный `atol`, `rtol=0`, исходный `actual_scale`, точная NaN-маска
в заданном срезе; пустые срезы запрещены. Категории проверяются как integer codes
`0=отсутствие, 1=H, -1=L`, nullable — как отдельные `NaN/0/1`, включая отличие false от
missing. Диагностика содержит case ID, field, первый index, время, actual/expected и max_delta (либо `n/a`, когда
числовое отклонение не определено). Все сравниваемые поля должны присутствовать.

## Особые исторические политики

BollingerBands нормализует NaN→0 только в actual/expected z_score; CCI — только в expected cci. Это явные преобразования исходных тестов на копиях. Raw NPZ и его NaN-маски проверяются загрузчиком и сохраняются неизменными. Общий comparator и прочие поля сохраняют точное сравнение NaN; конечные значения и прежние допуски не меняются.

- ADX: DI с индекса 200, `1e-5`; ADX целиком с `1e-8`.
- ATR: TR с индекса 1; ATR/ATRP с 300; исходный `1e-8`.
- Chandelier и Supertrend с 500, Keltner bands/width с 400; centre целиком.
- ROC сравнивается после умножения actual на 100. Остальные precision и warmup
  берутся непосредственно из frozen comparison. Полная история остаётся на входе.
- ParabolicSAR `is_reversal`: точный исходный assertion —
  `abs(sar.signal) == ref_values.is_reversal` после замены missing flags на ноль
  (`tests/test_parabolic_SAR.py::test_parabolic_SAR@15` на initial435). Helper воспроизводит это преобразование только
  для этой пары полей. Frozen expected остаётся nullable и неизменным. Эта compatibility
  проверка не доказывает, что LTI signal различает missing/false; общие nullable-выходы
  такого преобразования не получают. SAR price/NaN сравниваются отдельно без ослабления.
- Stochastic oscillator с `actual=null` исторически не проверялся при `smooth != 1`.
  Он сохраняется в expected, не засчитывается отдельным сравнением; K/D обязательны.
- ZigZag: в исходниках `test_zig_zag` и `test_zig_zag1` выражение доли отличий
  `< 0.02` было без `assert`; начало зависело от третьего actual pivot. Все frozen
  `actual=null` отражают этот факт. Чтобы case не проходил без сравнения, helper явно
  сопоставляет `point_type → pivot_types` и требует точные категории на полном ряду,
  без actual-зависимой обрезки и без 2% допуска. Это новая более строгая проверка,
  способная выявить реальные расхождения; она не объявляется сохранённым старым assert.
  `retrace_high`, `retrace_low`, `zig_zag` остаются исторически непроверенными архивными
  выходами; helper не выдумывает для них соответствие production-полям.
- В любом другом случае отсутствие всех asserted outputs является failure.

## Миграция и воспроизведение

Все исходные определения 28 назначенных legacy-файлов отражены в
[карте миграции](test-migration-map.md#task-003-библиотечная-реализация-после-возобновления-19-ноября).
Legacy-файлы оставлены указателями без коллекционных дублей; два исходных автономных
ZigZag add_last_point regression tests сохранены в `tests/test_ZigZag.py`.
Онлайн-диапазоны и все now-relative варианты переданы TASK-005 с исходным кодом
узлов/decorators/fixtures в evidence `HANDOFF-005.md`; архив не заменяет эти сценарии.
Особенно ADL/VWAP месячная история pool и более узкий диапазон результата требуют
отдельной проверки TASK-005. Новый архив для live-параметров не создаётся.

`test_archive.py` исполняет 304 обязательные архивные пары через общий
`archive_partition.run_archive_case(reference, case_id)` и публичный `Indicators(dataframe)`.
Явный `deferred_zigzag.py` исполняет оставшиеся 58 тем же runner; вместе сохранены все 362 пары.
`test_manual.py` сохраняет SMA (5 исходных диапазонов ×7 TF ×2 позиции дат),
ошибки недостаточной истории10/21<22,10<241, EMA0 и MMA0 с исходными длинными горизонтами,
VolumeOsc short1/3/5/22/22 и long100. Ожидания вычислены независимыми оконными суммами
и явно заданной EMA-рекуррентностью на ручном OHLCV; функции LTI для oracle не вызываются.
Сохранены исходные односторонние пределы EMA0 и Python round(...,8) MMA0,
добавлено абсолютное сравнение. SMA atol1e-12/1e-11, VolumeOsc1e-8, rtol0,
NaN-маски и время обязательны. Дополнительный монотонный тренд фиксирует первые
конечные ATR/DI/ADX, не заменяя архивный warmup. Длинные входы не сокращены.
`test_plots.py` сохраняет indicator-specific параметры/depth/end_points,
требует непустой график и реальный PNG во временном каталоге, закрывает figures.

Независимый тестировщик владеет `test_reference_contract.py` и
`test_reference_mutation.py`; их проверка/интеграция оформляются отдельно.
Локальный conftest запрещает obsolete runtimes до collection; bootstrap TASK-002
сохраняет network guard, временные settings/log/db/cache и Agg. В `common_test.py`
удалён get_ref_values вместе со всем pickle/generator/write fallback, в tox удалены
stock-indicators и DOTNET_ROOT. Остальная конфигурация tox не менялась.

Начальный helper и функциональные tests переиспользуют библиотечный код из
`b9da0001fbb5dc20aa22ea619864182e08c8b2c2`, без launcher-кода. Исходные hashes,
полный definition accounting и результаты новых прогонов сохраняются в evidence:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-003-library-resume-implementation-20261119/`.
Историческая база этого материала — `a7aab18dcd34443f9a0fc2040785ca7c9c4f1119`.

## Запуск

Подготовьте и активируйте venv по [руководству разработки](../development.md).
Команды выполняются из корня текущего checkout через `python` активного venv.
Pytest добавляет `src` и `tests` через настройки `pyproject.toml`; вручную
задавать `PATH` или `PYTHONPATH` для другого checkout не нужно.

Сначала выполните малую проверку RSI. После её успешного завершения можно
запустить обязательный набор и отдельно отложенные случаи ZigZag:

```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/indicators/test_rsi_smoke.py -q -s --junitxml=.pytest_cache/task-003-rsi.xml
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/indicators tests/test_ZigZag.py -q --junitxml=.pytest_cache/task-003.xml
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/indicators/deferred_zigzag.py -q --junitxml=.pytest_cache/task-003-deferred.xml
```

Малый профиль RSI сначала проверяет настоящую архивную пару через тот же loader/API,
затем меняет последнее конечное expected на копии в памяти. Тот же assert_case должен
сообщить поле, время, actual/expected и отклонение. Пара и файлы корпуса неизменны.
Малый прогон повторяется после изменений рабочего пути перед расширенным запуском.

В историческом прогоне на прежней базовой LTI были зафиксированы падения: ZigZag exact categories
расходятся с частью архива на реконструированных входах (историческая идентичность
не доказана); строковые даты offline indicator вызывают TypeError до расчёта;
all-up ручной OHLCV выявляет ошибку plotting пустой down-candle группы в текущем
Matplotlib. Inventory всех падений, точные nodes/params/значения и minimal public API
repro — в evidence. На тот момент эти результаты блокировали приёмку; они не исправлялись изменением
src, oracle, прогрева или допусков. Актуальное разделение и результаты указаны ниже.
Нет skip/xfail. Этот результат исторический. Runtime одной версии не доказывает текущую матрицу
CPython 3.11–3.15; её проверка принадлежит TASK-008.
# Историческое повторение на принятом runtime 20 ноября 2026

При историческом воспроизведении diff проверяли относительно базы
`46179ea8b9cb43b08c936c43d93ac2d6318a1313` командой
`git diff --check 46179ea8b9cb43b08c936c43d93ac2d6318a1313 HEAD`.
Этот SHA относится к тому этапу, а не к текущему запуску тестов выше.

Тестовый материал перенесён из точного `1c717ca7f124f492d5c4b5791cd59e03c3e5162d`
на `8440c97459280e6a3aef24ee8608419372125025` patch от исторической базы
`a7aab18dcd34443f9a0fc2040785ca7c9c4f1119`. Утверждения, негативные controls,
загрузчик, expected и допуски сохранены без изменений. Две endpoint-регрессии
`tests/test_ZigZag.py` остаются отдельным дополнением к `tests/indicators`.
Перед полной матрицей выполняется `tests/indicators/test_rsi_smoke.py`.

Числа и дефекты прежнего прогона ниже — исторические, не результат текущего
runtime. Новый replay и его raw evidence находятся вне Git в
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-003-005-additional-iteration-20261120/`.
Тот replay не являлся формальным gate: на тот момент operational base требовала
отдельной актуализации root. Актуальная база и новое разделение указаны далее.


## Разделение TASK-003 / отложенной TASK-024 (20 ноября)

Историческое уточнение выделило 58 случаев ZigZag в отдельную отложенную группу.
Её состав хранится в [archive_partition.py](../../tests/indicators/archive_partition.py).
Operational base TASK-003 — `46179ea8b9cb43b08c936c43d93ac2d6318a1313`;
подготовленный HEAD до разделения — `37353ef3153a631f23e1b5f451eeb9688396e8ac`.
Из исходных 721 pytest ID ровно 663 остаются обязательными и 58 переданы в отдельный
явно запускаемый файл. Новые независимые controls разделения считаются отдельно.

`archive_partition.py` хранит literal tuple `DEFERRED_CASE_IDS`: точно поле `caseIds`
канонической TASK-024, независимо сверенное с архитектурным `zigzag-archive-cases.txt`.
Во время pytest внешние контракты не читаются. SHA-256 списка —
`61bf1d489e2fad9c1046cd2d29cb08dc42758f8e97337b9cec7432220bfac5ed`
(UTF-8, сортировка ID, LF после каждого). `partition_cases(cases)` проверяет форму ID,
уникальность, наличие всех отложенных ID, размеры 304/58 и принадлежность этих 58
семейству ZigZag. Отдельно проверяются 90 ZigZag в полном корпусе, 32 в обязательном
наборе и сохранение всех 25 обязательных архивных семейств. Полная frozen schema,
хеши, массивы и политики по-прежнему валидируются `load_case` для каждого случая.
Пропавший или дублирующийся ID приводит к ошибке, не к молчаливому отбрасыванию.

Оба файла определяют собственный `test_archive_case` и вызывают один строгий runner.
Тело runner и `_single_comparison` перенесены без изменения; полные входы, ось времени,
NaN, категории, параметры, expected и допуски сохранены. Выбор не зависит от фактического
pass/fail и не фильтрует всё семейство. Все 32 остальных архивных ZigZag и обе регрессии
`tests/test_ZigZag.py` обязательны. Deferred-файл исключён из обычной коллекции только
именем: нет skip, xfail, ignore, deselect или нового pytest-фильтра для этих 58.

Команды обязательного и deferred-прогона приведены выше; запускать их раздельно.
Для сверки с исходными ID у deferred-узла нормализуется только имя файла
`tests/indicators/deferred_zigzag.py` → `tests/indicators/test_archive.py`, имя функции
и параметр case_id сохраняются. В evidence записана биекция со всеми исходными 721 ID
и историческим raw JUnit `TASK-003-005-additional-iteration-20261120/indicators.xml`.

Результат реализации: обязательный набор — **663 passed, exit 0**; явный deferred —
**58 failed, exit 1**, без skipped. Малый RSI-профиль после изменения — 3 passed:
исходные real RSI + mutation и тот же RSI через общий архивный runner. Родительский
процесс проверил source import identity, прочитал raw JUnit, дождался завершения
pytest/session и проверил удаление временных окружений. Подробности, точные argv,
сырые результаты и ID находятся в ресурсе VM:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-003-partition-implementation-20261120/`.
Это проверка реализации; независимые controls, ревью и официальный gate выполняются отдельно.

58 видимых расхождений исключены из блокеров TASK-003 по решению пользователя;
TASK-024 остаётся отложенной и не запускается как расследование. Формулы, production,
expected, корпус, маски и допуски не менялись. Проверки TASK-012 происхождения имеют
отдельные исторические producer/runtime gates. В root pytest F3 маршрутизирует
140 исходных `tests/testdata` ID через pinned producer и выполняет восемь
source/runtime checks на фактическом HEAD. Это provenance, а не дополнительные
численные сравнения индикаторов; processing pin не меняется. Правила linked
отчёта описаны в [final-validation.md](final-validation.md#f3-producer-в-исходном-контексте-и-runtime-текущего-head).
