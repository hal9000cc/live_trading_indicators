# Регрессии snapshot pandas-source (TASK-009)

Набор `tests/pandas_source_regression/` проверяет публичные `Indicators(DataFrame)`
и `Indicators.OHLCV()` по утверждённому контракту TASK-009. Канонический контракт
на VM: `/home/t3agent/task-contracts/live-trading-indicators/TASK-009.json`.
Исходная база тестировщика: `8b0287ec427898abead5a15e6c5042e019ab3b75`.
Тесты самостоятельны: production, корневой conftest, конфигурация проекта,
TASK002/004 и их helpers не изменяются и не импортируются.

## Ручной oracle

Восемь часовых баров от `2022-07-01T00:00` до `2022-07-01T07:00` включительно;
time имеет dtype `datetime64[ms]`, остальные пять полей — `float64`.
Входной open равен `100 + i`, close отличается от open на `-0.5` для чётного
и `+0.5` для нечётного i; high/low отстоят на 2 от максимума/минимума open/close.
Только close в позициях 2 и 3 заменяется на NaN, остальные входные OHLC остаются
числами. Это позволяет обнаружить восстановление одного close вместо всех OHLC.

Полный ожидаемый результат восстановления задан литералами в `helpers.py`:

| Поле | Значения позиций 0…7 |
| --- | --- |
| open | 100, 101, 101.5, 101.5, 104, 105, 106, 107 |
| high | 102, 103.5, 101.5, 101.5, 106, 107.5, 108, 109.5 |
| low | 97.5, 99, 101.5, 101.5, 101.5, 103, 103.5, 105 |
| close | 99.5, 101.5, 101.5, 101.5, 103.5, 105.5, 105.5, 107.5 |
| volume | 10, 11, 12, 13, 14, 15, 16, 10 |

Предыдущий close перед пропусками — 101.5. Time и volume не восстанавливаются
и должны полностью совпасть с входом. Oracle не вычисляется функциями LTI;
сравнения точные, без допуска. Для no-gaps и restore=False также заданы полные
входные литералы, включая NaN в последнем случае.

## Содержание проверок

| Критерий | Проверки в `test_snapshot.py` |
| --- | --- |
| AC-01 | `test_public_restore_twice_from_same_dataframe`: настоящий DataFrame без адаптера, допустимое равенство лимитам 0.25/2, полный OHLC/time/volume/dtype |
| AC-02 | Два последовательных Indicators от одного DataFrame; глубокое точное сравнение всего входа сразу после каждого конструктора и после OHLCV; сравнение обоих результатов с oracle |
| AC-03 | `test_restore_keeps_backing_and_exported_views_unchanged` и `test_six_fields_have_no_shared_memory`: два состояния backing, флаги реальных views/owners, отсутствие shared memory для всех шести полей |
| AC-04 | `test_dataframe_mutation_cannot_change_snapshot`: отдельная мутация каждого столбца через `.loc`; `test_direct_backing_mutation_cannot_change_snapshot`: отдельная мутация каждого внешнего NumPy-буфера, два режима views |
| AC-05 | Fraction 0.24 и consecutive 1 дают `LTIExceptionTooManyEmptyBars`; оба endpoints дают `LTIExceptionQuotationDataNotFound` раньше проверки заведомо нарушенных лимитов; вход неизменен; restore=False сохраняет NaN |
| AC-06 | Полные значения и dtype без пропусков, с restore=False и после restore; read_only источника и публичного результата, фактический отказ записи для каждого поля |
| AC-07 (часть tester) | Проверки scope/diff, синтаксиса и изоляции; результаты запуска и точные SHA в evidence. Интеграционный запуск и независимое ревью организуются отдельно |

Всего 36 случаев после параметризации. Обязательных skip/xfail нет.
`InputState` сохраняет глубокую копию DataFrame, включая index/columns с именами,
dtype и pandas flags; дополнительно удерживает NumPy views и цепочки их owners,
копии значений и исходные writeable-флаги. Проверки выполняются и в `finally`
после конструктора, чтобы исключение не скрывало частичную мутацию входа.

### Почему тесты не полагаются на Copy-on-Write

Для backing-сценариев создаётся настоящий DataFrame через
`pd.DataFrame(dict_of_numpy_arrays, copy=False)`. До передачи в LTI тесты
проверяют `np.shares_memory` и реальный writeable-флаг каждого внешнего массива.
В read-only сценарии флаги выставляются на собственных входных буферах **до**
создания DataFrame; заимствованная память не разблокируется.

Pandas 3.1.1 экспортирует read-only views даже поверх writable backing.
Запрос `copy=True` остаётся настоящим копированием pandas: fixture не требует
общей памяти после копирования. Она отдельно наблюдает поля и writable-состояние
каждого результата `to_numpy`, а неизменность флагов проверяет только для views,
которые действительно принадлежат входу. Внутреннее восстановление и последующий
read-only переход собственного snapshot не считаются изменением DataFrame.
Локальный fixture `writable_exports` адаптирует только `Series.to_numpy` для
массивов, реально разделяющих память с шестью буферами конкретного теста:
вызывает настоящий pandas, создаёт новый view без копирования и делает только
этот собственный view writable. Он сохраняет все выданные views и их исходные
значения/флаги. В success-сценарии отдельно проверяется, что именно вызов
конструктора LTI извлёк все шесть полей с writable-массивами на границе экспорта,
а не только предварительное наблюдение теста. При явном копировании эти массивы
уже принадлежат snapshot. Fixture автоматически снимается после теста.
LTI restore/check/copy не подменяются. Основной pandas3 success-сценарий вообще
не использует адаптер.

Одно успешное присваивание через DataFrame не доказывает независимость snapshot:
CoW может отделить память. Поэтому дополнительно проверяются все шесть полей
через `np.shares_memory` с каждым наблюдаемым входным буфером, а затем каждый
внешний writable-буфер изменяется напрямую. Тест подтверждает, что DataFrame
увидел новое значение, и требует неизменности source_data, уже полученного
OHLCV и повторного OHLCV. Для этой проверки не меняются флаги после конструктора;
строгое сохранение флагов проверяется отдельными тестами, чтобы его раннее
падение не мешало обнаружить aliasing.

## Изоляция и воспроизведение

Проверенное окружение: Python 3.14.4, pandas 3.1.1, NumPy 2.5.5, pytest 9.2.0;
интерпретатор `/home/t3agent/.t3/projects/live_trading_indicators/.venv/bin/python`.
Подготовка окружения отделена от checks. Выполнять команды из своего worktree;
никаких исходников другого checkout в PYTHONPATH.

До первого импорта LTI или pytest сверить внешний guard:

```bash
sha256sum /tmp/lti-task001-independent-guard/sitecustomize.py \
  /home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-independent-tests-20261116/run-guard.py
```

Ожидаемый SHA-256 обоих файлов:
`663bd0fad5f4616649ab06ec42d345aafde665591c6f628598e3fac78169de5f`.
Если временный guard отсутствует или hash отличается, передать это оркестратору
до запуска. Guard не включается в Git.

```bash
export PATH=/home/t3agent/.t3/projects/live_trading_indicators/.venv/bin:$PATH
export PYTHONPATH=/tmp/lti-task001-independent-guard:$PWD/src:$PWD
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
export PYTHONDONTWRITEBYTECODE=1
TASK009_TMP=$(mktemp -d /tmp/lti-task009-tester-XXXXXX)
export NUMBA_CACHE_DIR="$TASK009_TMP/numba"
export XDG_CACHE_HOME="$TASK009_TMP/xdg"
export PYTEST_ADDOPTS="--basetemp=$TASK009_TMP/pytest -o cache_dir=$TASK009_TMP/pytestcache --junitxml=$TASK009_TMP/result.xml -o junit_family=legacy"
python -m pytest tests/pandas_source_regression -q
git diff --check 8b0287ec427898abead5a15e6c5042e019ab3b75 HEAD
```

HOME не меняется. Autouse fixture до первого Indicators перенаправляет реальный
`config.get_home_folder` в tmp_path, создаёт там настоящий JSON config и проверяет
его чтение через `config_load`. Все четыре пути cache/sources/log/database лежат
в tmp_path; применённые пути дополнительно проверяются в публичном value-тесте.
JUnit properties фиксируют HOME и все пути для каждого случая, teardown требует
неизменности HOME. Пользовательский `~/.lti`, сеть и архивы котировок не нужны.
Корневой conftest загружается pytest, но его fixtures не используются.

## Evidence и ограничения

Результаты конкретных прогонов, exit codes, версии, env, hash guard, проверка
Python 3.9 syntax через `ast.parse(feature_version=(3, 9))` и файлы/коммиты
сохраняются вне Git, в ресурсе VM:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-009-tester-20261116/`.
JUnit позволяет проверить, что все записанные пути относятся к временному запуску.

На исходной реализации ожидаются настоящие падения: запись восстановления в
read-only view, изменение входа в writable-ветке, общая память и изменение
snapshot вслед за входом. Ожидания не ослабляются до интеграции исправления.
Этот набор не подтверждает прохождение будущего интеграционного SHA.
Дополнительная pandas2 необязательна; основной запуск использует pandas3.1.1.
Проверка syntax 3.9 не заменяет запуск под Python 3.9. Внешний Python guard
ограничивает Python-доступ к сети/`~/.lti`, но не является абсолютным OS sandbox.
Независимое ревью, приёмка пользователем и merge не входят в результат tester.
