# Автономные проверки индикаторов (TASK-003)

Нормативная основа: [спецификация](/home/t3agent/worktrees/live-trading-indicators/architecture/docs/architecture/spec.md),
[архитектура](/home/t3agent/worktrees/live-trading-indicators/architecture/docs/architecture/architecture.md), `TASK-003.json` (редакция 19 ноября).
Это описание реализации helper и процедуры, а не подтверждение READY или приёмки.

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

`test_archive.py` исполняет все362 пары через публичный `Indicators(dataframe)`.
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
Текущая база — `a7aab18dcd34443f9a0fc2040785ca7c9c4f1119`.

## Запуск

```bash
export PATH=/home/t3agent/.t3/projects/live_trading_indicators/.venv/bin:$PATH
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
python -m pytest tests/indicators/test_rsi_smoke.py -q -s --junitxml=.pytest_cache/task-003-rsi.xml
python -m pytest tests/indicators -q --junitxml=.pytest_cache/task-003.xml
python -m pytest tests/test_ZigZag.py tests/testdata -q --junitxml=.pytest_cache/task-003-extra.xml
git diff --check a7aab18dcd34443f9a0fc2040785ca7c9c4f1119 HEAD
```

Малый профиль RSI сначала проверяет настоящую архивную пару через тот же loader/API,
затем меняет последнее конечное expected на копии в памяти. Тот же assert_case должен
сообщить поле, время, actual/expected и отклонение. Пара и файлы корпуса неизменны.
Малый прогон повторяется после изменений рабочего пути перед расширенным запуском.

На базовой LTI обязательные падения остаются видимыми: ZigZag exact categories
расходятся с частью архива на реконструированных входах (историческая идентичность
не доказана); строковые даты offline indicator вызывают TypeError до расчёта;
all-up ручной OHLCV выявляет ошибку plotting пустой down-candle группы в текущем
Matplotlib. Inventory всех падений, точные nodes/params/значения и minimal public API
repro — в evidence. Эти результаты блокируют приёмку, не исправляются изменением
src, oracle, прогрева или допусков. Нет skip/xfail. Runtime одной версии не доказывает
матрицу Python3.9–3.14; она принадлежит последующему этапу TASK-008.
# Повторение на принятом runtime 20 ноября 2026

Тестовый материал перенесён из точного `1c717ca7f124f492d5c4b5791cd59e03c3e5162d`
на `8440c97459280e6a3aef24ee8608419372125025` patch от исторической базы
`a7aab18dcd34443f9a0fc2040785ca7c9c4f1119`. Утверждения, негативные controls,
загрузчик, expected и допуски сохранены без изменений. Две endpoint-регрессии
`tests/test_ZigZag.py` остаются отдельным дополнением к `tests/indicators`.
Перед полной матрицей выполняется `tests/indicators/test_rsi_smoke.py`.

Числа и дефекты прежнего прогона ниже — исторические, не результат текущего
runtime. Новый replay и его raw evidence находятся вне Git в
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-003-005-additional-iteration-20261120/`.
Replay не является формальным gate: operational base канонического контракта
требует отдельной актуализации root перед официальной приёмкой.
