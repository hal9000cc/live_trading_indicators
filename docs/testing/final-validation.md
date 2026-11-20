# Итоговая автономная проверка

TASK-008 проверяет композицию принятых библиотечных задач; успешная частичная
проверка исполнителя не является каноническим финальным gate. Его выполняют
root/reviewer на точном SHA композиции, с независимым ревью. TASK-006 сохраняет
принятую процедуру сети; настоящий релизный запуск здесь не разрешён.

## Подготовка и малый профиль

Зафиксировать полный Git SHA, ветку, исходную чистоту, версии Python/пакетов,
команды, cwd, существенные environment overrides, stdout/stderr и exit codes.
Окружение должно быть отдельным, без .NET/stock-indicators/pythonnet и без
личного quotation cache. Установка обычных package/build dependencies может
использовать сеть; тестовые процессы — нет.

Перед каждым широким/длительным запуском и после изменения затронутого пути
сначала выполнить малый сквозной профиль. Он использует текущий `src`, реальный
публичный API и LocalSource на внешней границе: producer создаёт настоящий
SQLite и завершается; отдельный reader без зарегистрированного источника и
без сети читает БД. Проверяются все шесть OHLCV колонок по независимым явным
значениям, import paths и Git blobs, SHA-256 БД, integrity, завершение обоих
процессов и parent, readback и cleanup. Если receipt/seal предусмотрен рабочим
протоколом, проверяется и он; принятый библиотечный профиль собственного такого
протокола не имеет. Одних unit-тестов или запуска браузера недостаточно.
Тестовый профиль не заменяет полный baseline и не разрешает новый сбор.

Воспроизводимый малый runner `process_profile.py` сохранён во внешнем evidence
TASK-008 (ресурс VM, каталог указан ниже). Запускать копию в новом evidence
каталоге из корня нужного checkout, выбранным Python, с его `src:tests:root`
в `PYTHONPATH` и `PYTHONDONTWRITEBYTECODE=1`; сохранить argv/env/logs/exit и
проверить parent-summary/cleanup после его выхода. Это evidence-инструмент,
не дополнительная production-команда или новая реализация источника.

Внутрипроцессный Python network guard действует уже при collection, но не
является внешней блокировкой дерева процессов. Для итогового автономного
доказательства нужен также запрет транспорта средствами runner/ОС. Если
namespace недоступен, явно зафиксировать это и используемый внешний механизм
с отдельным subprocess-probe. Без внешней блокировки AC-02 полностью не доказан.

## Полный прогон и полнота отчёта

```sh
pytest_status=0
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q --junitxml=.pytest_cache/offline-report.xml || pytest_status=$?
report_status=0
python tools/testing/check_offline_run.py .pytest_cache/offline-report.xml || report_status=$?
test "$pytest_status" -eq 0 && test "$report_status" -eq 0
python -m tox
```

Перед/после сравнить SHA-256 всех manifest/NPZ и остальных файлов
`tests/data/reference/`, а также исходных 192 temporal-records в
`tests/scenarios/legacy_indicator_cases.json`. Сохранить версии runtime,
полный список пакетов, JUnit, фактические imports из данного `src`, ошибки,
ограничения и cleanup. Повторить целевые сценарии в независимом порядке,
сохраняя тот же набор ID, без `--run-network` и без deferred numeric profile.
Матрица tox обязательна для всех пяти CPython 3.11–3.15; unavailable/incompatible —
`NOTRUN`/ошибка с причиной, никогда не успешный skip.

Checker импортируется безопасно (только stdlib), поддерживает CPython 3.11–3.15,
CLI принимает один `REPORT.xml`: 0 — полное обычное успешное покрытие,
1 — отказ, 2 — ошибка аргументов. Он делает свежую **collection без исполнения**
в отдельном процессе того же Python, из своего checkout, без CLI-фильтров
предыдущего запуска и без автозагрузки сторонних plugins.

Сверяются все JUnit identities (classname + параметризованное name), наличие
каждой обязательной группы и каждого ID, уникальность и XML counters/структура.
Проверяются остаточные `test_*.py`: исполняемые файлы должны быть собраны,
пустые legacy-указатели — присутствовать в принятой migration map. Имена со
словами network/benchmark не дают исключения; нужны настоящие маркеры текущей
collection. Подмена file/classname, неизвестные и дублирующие ID отклоняются.
Benchmark разрешено исключить либо представить явным `pytest.skip` с причиной
`explicit benchmark exclusion` для действительно маркированного benchmark.
Network разрешено исключить либо представить
штатным `pytest.skip` с точной причиной отсутствия `--run-network`; успешное
исполнение настоящего network-теста не является обычным offline-run.
Failure/error, неожиданный skip/xfail (включая xpass через xfail-маркер),
пустой/повреждённый/частичный XML и отсутствующая группа дают отказ.

JUnit сам по себе не криптографическое подтверждение исполнения: полностью
сфабрикованный документ с правильными ID нельзя отличить от настоящего только
по XML. Поэтому обязательны исходные логи, exit codes, tree SHA и внешняя
изоляция. Checker проверяет полноту и согласованность, не удостоверяет выпуск.
Число тестов используется для диагностики, а не вместо проверки каждого ID.

## Принятая граница TASK-003/007/024

Нормативная карта — [test-migration-map.md](test-migration-map.md), принятые
сокращения — [test-size-report.md](test-size-report.md). TASK-007 убрала
100 явно сопоставленных дублей и добавила 8 ручных примеров; формулы, oracle,
допуски и байты корпуса не менялись. Принятый целевой набор имеет 2270 ID,
включая 39 controls; это не фиксированный total для всего root pytest.

Исходная биекция остаётся **721 = 663 обязательных + 58 deferred**.
В обязательной части — 304 архивных сравнения, включая **32 ZigZag**, прочие
manual/plot/loader/mutation/smoke и **обе исходные endpoint-регрессии**
`tests/test_ZigZag.py`. Новые controls разделения учитываются отдельно от 721.
Все исходные 192 temporal-records сохранены, допустимые дубли имеют замену.

TASK-024 остаётся **WAITING_USER**. Её ровно 58 зафиксированных архивных ZigZag
собираются отдельным не-default wrapper, не маскируются skip/xfail и не являются
неожиданным пропуском ordinary-run. Не запускать их численно, не исследовать
и не выдавать обычный green за приёмку TASK-024. Штатные проверки строгого
partition остаются обязательными; они не разрешают весь deferred-run.

Известная проблема shared SQLite у двух заранее прогретых `Indicators` вне
scope TASK-008. При воспроизведении сохранить точную команду и ошибку; не
исправлять production-код и не скрывать падение теста.

## F3: producer в исходном контексте и runtime текущего HEAD

Утверждённый F3 сохраняет все 140 исходных producer ID в root collection,
включая collection checker с очищенным `addopts`. Корневой `conftest.py`
подключает `tests/infrastructure/producer_routing.py`; индивидуальные items
исполняются через неизменённый `tests/source_contexts/context.py::run_contexts`.
Один запуск на pytest session выполняет H140 на producer snapshot
`435d6d8b70fa8a880b53b290b30969fbe3a0e1a3` с processing src
`87560a164a3e1e9fbd1afdab4728e000cab70878` и R8 на фактическом HEAD.
Каждый root producer ID получает только свой фактический H outcome;
проверка R8 обязательна для успеха каждого item. Это не доказательство работы
исторического producer на текущем `src`. Прежние TASK-012 проверки обоих
порядков сохраняются отдельно, их child outcomes не прибавляются к root ID.

`--collect-only` не вызывает runner и не создаёт sidecar/child artifacts.
Первое исполняемое producer item создаёт внешний каталог
`lti-root-producer-*` с root invocation и сырыми source-context артефактами.
При JUnit создаётся соседний `REPORT.xml.producer.json`; root JUnit содержит
nonce, HEAD и путь sidecar. Сохранять XML, sidecar и весь внешний каталог
вместе: перенос одного XML или переписывание путей нарушает binding.
Checker сверяет SHA, interpreter, импорты, root/child exit, сырые XML/log/audit,
точную индивидуальную биекцию и удаление временных source fixtures и root
TestEnvironment. Он отвергает XML без реального linked выполнения, включая
структурно полный синтетический PASS. Чистая `validate_report(xml, inventory)`
остаётся структурным API для синтетических unit controls; CLI требует provenance.

Перед широким прогоном выполнить реальный малый маршрут:

```sh
python -m pytest tests/testdata -q -p no:cacheprovider --junitxml=/external/smoke.xml
python tools/testing/check_offline_run.py /external/smoke.xml --profile producer-smoke
```

Каталог `/external` заменить своим внешним evidence. Это полный H140/R8
с малым внешним набором root items, без остальных групп; сообщение checker
явно обозначает **не полный gate**. Убедиться в инертности collection и
отказах на повреждения отчётов перед широким запуском. Этот профиль не
заменяет отдельный SQLite producer → exit → reader, описанный выше.
После завершения pytest выполнить checker и отдельный readback в новых
процессах; не создавать коммиты и не менять checkout во время run_contexts:
его parent inventory намеренно отвергает конкурирующие изменения.

F1 (HTTPError на 3.9) и F2 (SQLite recovery на 3.10) относятся к исключённым
версиям. Содержательные проверки не меняются и обязательны в CPython 3.11–3.15.
Полный gate и пятиверсионную матрицу запускать на итоговой композиции после
малого профиля и независимого ревью, сохраняя exact final SHA.

## Evidence и предел результата

Материалы implementation (ресурс VM):
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-008-implementation-20261120/`.
Они содержат отдельные результаты малого пути, полного default и доступной
матрицы, а не объявление канонической приёмки. Не смешивать установку пакетов,
collection, синтетические negative controls, offline execution и отдельный
реальный exchange gate. После композиции root/reviewer повторяют обязательные
проверки exact SHA и фиксируют невыполненные стадии явно.

## Обновление матрицы 20 ноября 2026

Текущий контракт утверждает только CPython 3.11–3.15 и `Requires-Python: >=3.11`
без верхней границы. Результаты прежних попыток 3.9–3.14 — исторические,
не свидетельство выполнения новой матрицы. Tox выполняет pytest в `commands`,
а проверку XML в `commands_post` даже после failure/error pytest; оба результата
сохраняются, ошибка pytest не превращается в успех. Пропущенный interpreter — FAIL.
Метаданные реально собранного wheel сверяются с пятью tox environments;
команды сборки, Linux prerequisites и проверка PATH — в
[development.md](../development.md).

Evidence обновления (ресурс VM):
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-008-version-update-implementation-20261120/`.
Ранний `API.md` описывает wheel, launcher и replay; `REPORT.md` содержит exact
commits, версии, exits, неизменность corpus/source/tests и отдельный F3.
