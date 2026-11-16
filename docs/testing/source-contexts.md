# Проверка исторического producer и текущего source-контекста

TASK-012 — отдельная test-only проверка контрактов подготовки и provenance.
Она не подтверждает правильность текущих расчётов индикаторов и не означает,
что полный/default запуск проекта проходит. Корректно падающие проверки
VolumeClusters, ZigZag и других компонентов остаются в своих наборах.
Продуктивные изменения TASK-010/011 и открытая TASK-013 этим запуском не принимаются.

## Запуск

Используйте уже установленный интерпретатор проекта, без установки зависимостей:

```bash
python -B tests/source_contexts/run_contexts.py \
  --runtime-ref 2caa056e8ef3f6f29504c6ee40a6bd66f18d908e \
  --report-dir /tmp/lti-source-contexts
python -B tests/source_contexts/run_contexts.py \
  --runtime-ref 2caa056e8ef3f6f29504c6ee40a6bd66f18d908e \
  --report-dir /tmp/lti-source-contexts --reverse
```

`--runtime-ref` обязателен: полный существующий локальный SHA либо `HEAD`.
Runner разрешает его один раз. Сеть/fetch не используются; отсутствие объекта — ошибка.
Пути исходного репозитория определяются через `__file__` и Git. Файлы runner,
независимый baseline и runtime-driver должны совпадать с текущим коммитом TASK-012.
До интеграции `producer_nodes.json` и `current_cases.py` запуск завершится ошибкой
`PENDING integration`, а не пропуском проверки.

`--report-dir` обозначает внешний родительский каталог. Каждый запуск создаёт
уникальный подкаталог с новым nonce. Одноимённые старые XML не переиспользуются.
Временные реальные Git-репозитории и кэши создаются отдельно и удаляются после запуска.
Это disposable test fixtures, а не рабочие копии разработчиков. Временные изменения
source и fixture-коммиты исходных негативных тестов относятся только к этим fixtures.
Общие refs/branches, существующие рабочие копии и исторические evidence не меняются.

## Что исполняется

**H (producer):** настоящий checkout `435d6d8b70fa8a880b53b290b30969fbe3a0e1a3`,
с реальным `src`, равным processing pin `87560a164a3e1e9fbd1afdab4728e000cab70878`.
Все исходные `tests/testdata` запускаются без изменений и фильтров. Полнота проверяется
по независимому `producer_nodes.json`: 140 уникальных file-style ID. Никакого нового
pytest-plugin в исторический набор не вводится. Его root conftest, NetworkGuard и
TestEnvironment остаются настоящими. Успех H относится к историческому producer.

**R (runtime):** отдельный checkout фактического `--runtime-ref`, с его исходниками
и инструментами. Явно запускается `tests/source_contexts/current_cases.py`.
В candidate без такого каталога доставляется только проверенный whitelist test-driver:
`current_cases.py`, необязательные `conftest.py` и пустой `__init__.py`.
Существующие файлы должны совпадать побайтно; конфликт и отсутствие tracked-файла — ошибка.
Ни `src`, ни `tools/testdata`, ни оригинальные тесты/корпус не заменяются.

Для обязательного `2caa056…` реальный foreign-source должен приводить к строгому отказу
неизменённых `assert_source`/`isolated_lti`/`fetch_inputs` до требуемого output/cache/HTTP.
На pinned runtime допустим явно обозначенный positive control; он не доказывает foreign
rejection. Полный список R собирается независимо от результатов исполнения и связывается
с хешами test-driver. Проверки неподходящего loaded import должны использовать настоящий
другой checkout и сохранять различие между проверкой дерева и проверкой пути импорта.

Raw `tests/testdata` на foreign runtime по-прежнему producer-specific. Их известные
11 FAIL + 7 ERROR объясняются source pin/fixture context и не объявляются прошедшими
через этот профиль. Это не разрешение исключать 18 случаев или выбирать 122 PASS.
Все исходные 140 assertions исполняются в H.

## Изоляция и аудит

Оба checkout создаются и проверяются до исполнения любого порядка. Collection и execution
каждого контекста получают отдельные процессы выбранного Python с `-I -B`.
Наследуемые `PYTHONPATH`, `PYTEST_ADDOPTS`, `PYTEST_PLUGINS` удаляются; новые пути
явно указывают только внешний bootstrap, реальный checkout, его `src` и `tests`.
Автозагрузка сторонних pytest plugins отключена, cacheprovider и default addopts отключены.
`HOME` сохраняется. TMPDIR/NUMBA/MPL/XDG указывают на внешние временные каталоги.

Portable guard работает до pytest/LTI imports: запрещает пользовательский `~/.lti`,
сетевые вызовы Python, реальный `time.sleep`, импорты .NET/stock-indicators и команды
установки. Такой же sitecustomize наследуется обычными Python-подпроцессами тестов.
Это защита уровня Python, а не OS sandbox или доказательство блокировки произвольного
нативного/внешнего кода. Ранняя import/collection ошибка завершает gate с HARDFAIL.
Служебный poll в `subprocess.Popen._wait(timeout)` использует ожидание threading Event
вместо `time.sleep`: исключение привязано к точному stdlib code object вызывающего метода.
Это сохраняет настоящий timeout/exit subprocess, не разрешая прикладной sleep и не
изменяя оригинальные offline-тесты, которые запускают вложенный pytest с timeout.

До pytest в каждом child записываются реальные пути/хеши source-файлов. После
`pytest.main()` отдельно сохраняются реально загруженные модули (`pytest_source_files`)
и попытки их разрешения (`pytest_import_attempts`). Наблюдатель `sys.meta_path` только
записывает имена: он не поставляет модули, spec или loader. Execution требует уже
загруженные LTI/config/prepare и никогда не исправляет отсутствующий импорт.

Collection не исполняет тела тестов: lazy-import `prepare` может законно отсутствовать.
Только после успешного pytest collection, проверки реальных LTI/config и принятого
раннего root bootstrap разрешён отдельный настоящий import ещё не запрошенного
`prepare`, в том же child под portable guard. Его имя записывается в `audit_imports`;
это доказательство import/source identity, а не исполнения тестов. Предшествующая
неудачная попытка импорта либо удаление модуля не разрешают повторный import.
Ошибка pytest прекращает child до любого такого probe, ошибка самого import также
даёт HARDFAIL. Валидатор требует полные source identities до/после и проверяет строго
это единственное collection-исключение. ROOT, `__file__`, config/module identity и
production pin не переписываются. Исполнение доказывают отдельные execution XML и
полные inventories H140/R, а не collection import.

Git HEAD/tree, raw bytes/modes, raw index, index entries и все файлы checkout,
включая ignored/untracked, фиксируются до/после. Parent checkout также проверяется.
Изменение файла, индекса или корневого кэша — ошибка; оставшиеся побочные файлы
и каталоги входят в inventory. Временные файлы тестов
должны находиться во внешних каталогах TestEnvironment/tmp_path.

## Отчёт и проверка

`report.json` schemaVersion 1 содержит `identity`, `producer`, `runtime`, `summary`.
Identity связывает свежие run_id/start/finish/report_dir, версию и executable Python,
порядок, canonical SHA-256, коммит/хеши test-code и отдельно source HEAD/tree/root,
хеши payload и начального inventory каждого контекста. Canonical hash фиксирует
утверждённый контракт; runner не читает персональные evidence-пути.

В каждом контексте: `head`, `src_tree`, `root`, `source_files` (lti/config/prepare),
`payload`, `relation`, полный `collection`, фактические `results`, `exit_code`,
`before`/`after`, `audit.collection`/`audit.execution`, `commands` и `artifacts`.
Source descriptor — `{path, sha256}`. Каждый child audit содержит run_id, phase,
root/head/src_tree, source_before/source_files, pytest_source_files,
pytest_import_attempts/audit_imports, code_sha256, exit_code, python_version,
pythonpath, guard policy и пути/хеш root bootstrap. Artifact содержит `{path, sha256,
content}`; сохранены collection/execution logs, оба child audits и настоящий XML.

```python
from tests.source_contexts.context import ContextError, validate_report

counts = validate_report(
    report,
    expected_producer_nodes=independent_producer_nodes,
    expected_runtime_nodes=independent_runtime_nodes,
    expected_identity=trusted_invocation_identity,
)
```

Валидатор возвращает `{producer: int, runtime: int}` только после проверки полных
уникальных inventories и фактических testcase classnames/names/statuses в XML.
Он сверяет counters с узлами, результаты с XML, audit с его artifact, хеши содержимого,
source/code/payload/nonce и неизменность файлов. Независимый caller сохраняет ожидаемую
identity отдельно: отчёт не аутентифицирует злоумышленника, подделавшего и report,
и trusted expectation. Числа summary и текст «all passed» не служат доказательством.

JUnit принимается в плоской форме pytest: `testsuite` либо `testsuites` с прямыми
`testsuite`, а в них прямые `testcase`. Разрешены стандартные metadata properties,
system-out/system-err и прямые outcomes; вложенные suites/testcases/outcomes и
неизвестные элементы отклоняются целиком. Счётчики каждого suite обязательны;
aggregate counters у `testsuites` необязательны (pytest их не пишет), но при наличии
должны совпадать с суммой фактических testcase/outcomes во всех прямых suites.

Nonzero child, missing/partial/stale output, duplicate/missing nodes, errors, skips,
xfail/xpass/deselection, foreign import или несоответствие аудита дают `ContextError`
и ненулевой CLI. При ошибке сохраняются logs/specs и `failure.json` в свежем каталоге;
успешного `report.json` нет. Полный запуск normal/reverse и независимое exact-head review
обязательны после интеграции артефактов двух авторов; наличие этого документа их не заменяет.
