# TASK-007: измерения сокращения матрицы

База — `b321328c2ca310e4e87c42b4367e792b5fb2a8ce`, code candidate —
`7f321025ea4379a4a55920575167cf48ade612d0`, его parent равен базе.
Это результаты реализации на зафиксированной базе, не формальная приёмка.
Root отдельно переносит изменения и независимые тесты на актуальный develop,
после чего проверяет exact composition. Продвижение TASK-025 не меняет эту серию.

## Состав и назначения

Обычная команда:

```sh
python -m pytest tests/indicators tests/core tests/scenarios tests/adapters -m 'not benchmark' -q
```

Во всех финальных полных запусках один
benchmark deselected, нет failure/error/skip/xfail. Два исходных ZigZag regression
вне этой команды отдельно прошли в малом candidate-профиле; baseline-проверка
этих двух на той же неизменённой source базе также есть у независимого tester.

| Область | Baseline ID | Candidate ID |
| --- | ---: | ---: |
| indicators, включая 20 partition controls | 681 | 681 |
| core | 364 | 324 |
| scenarios | 1104 | 1052 |
| adapters | 174 | 174 |
| Всего | 2323 | 2231 |

681 indicators = 661 исходных ID + 20 partition controls. Исторические 663
дополнительно включают две regression вне этого каталога; controls не входят в 663.

Удалены ровно 100 исполнений дубликатов: 48 date/API/market/TF, 30 DEBUG/INFO,
22 полностью равных temporal-record варианта. Добавлены восемь literal примеров.
Все 2323 исходных ID перечислены в `coverage-map.json`: 2223 preserved,
0 replaced, 100 removed-duplicate; у каждого удалённого ID есть retained target(s)
и основание. Все targets проверены против фактической candidate collection.
Карта и обоснования — [test-migration-map.md](test-migration-map.md#task-007-сокращение-на-принятой-базе-20-ноября-2026).
192 исходные handoff records не редактировались: 651 ID → 629 исполнений, 22
точных дубля с соответствием. Исторические 1040 = 988 preserved + 52 mapped
removed-duplicate; 64 budget ID сохранены отдельно. Нет произвольного среза истории.

39 новых независимых тестов принадлежат отдельному коммиту
`4c14a8e9cd5d7712089976e5d8a61355fe6170ef` и **не включены** в обе timing-матрицы
этого coder checkout. Их неизменённая копия из Git blob, SHA-256
`08428386e6e52443f674482b05f9715e37851df6b2093bd4a17f9e160e3f72e6`, прошла
39/39 против candidate через собственные `conftest`/network guard/environment
в отдельном bounded запуске. Reserved-файл здесь не создавался. Финальная
коллекция композиции с этими controls — отдельная проверка root, не результат
данного timing. Единственное изменение original663 probe — исключение этого
нового supplemental-файла из вложенной исторической коллекции. Обычный runtime
по-прежнему включает новые controls, когда файл интегрирован.

## Размеры

Считается сумма `len(read_bytes())` всех файлов в `tests/data/reference`,
`tests/indicators`, `tests/core`, `tests/scenarios`, `tests/adapters`, `tools/testdata`,
без `__pycache__`; это payload bytes, не disk blocks/размер Git pack.
Документы и внешние evidence/JIT-кэши не входят в этот размер.

| Показатель | Baseline | Candidate |
| --- | ---: | ---: |
| Файлы в измеряемой рамке | 1070 | 1072 |
| Все payload bytes | 14364954 | 14377449 |
| Reference payload bytes | 13939723 | 13939723 |

Корпус не уменьшался: обязательные immutable bytes и provenance/pins сохранены.
Сокращение получено в исполняемой матрице; добавленные короткие примеры и
инструмент полной карты увеличили исходные тексты на 12495 bytes. Это не
выдаётся за уменьшение корпуса. Все 25 семейств, полные длины, прогрев и
policy описаны в [reference-inventory.md](reference-inventory.md#task-007-границы-сокращения-корпуса)
и machine-readable `archive-coverage.json`. Архивные файлы совпадают побайтово
в before/after size manifests; входы/expected/допуски/float64 не менялись.

## Время и JIT

Python `/home/t3agent/.t3/projects/live_trading_indicators/.venv/bin/python`,
Numba 0.68.1, `DISABLE_JIT=0`. PATH начинается с venv/bin; PYTHONPATH состоит
из собственных `src:tests:root`. Автозагрузка сторонних pytest plugin отключена,
bytecode не записывается. Использована одна неизменная оснастка для обеих серий.

Каждая из трёх пар — два полных запуска в отдельных Python-процессах.
Cold начинает с пустого выделенного Numba cache; disk-warm получает только
завершённый cache своего cold. SHA-256/размеры/имена файлов до warm в точности
равны cold-after. Это **disk-warm**, а не in-process fully-warmed JIT: два
EMA cache overload файла дополнительно возникают в новом процессе. Фактическое
число файлов и byte hashes сохраняются, нулевая повторная компиляция не заявлена.
Оба процесса и parent-owned cache/TMPDIR завершаются/удаляются после пары.

| Пара | Baseline cold, s | Candidate cold, s | Baseline disk-warm, s | Candidate disk-warm, s |
| --- | ---: | ---: | ---: | ---: |
| 1 | 76.153 | 72.924 | 65.508 | 64.161 |
| 2 | 75.353 | 73.377 | 65.467 | 64.675 |
| 3 | 75.505 | 73.298 | 65.061 | 63.922 |
| Медиана | 75.505 | 73.298 | 65.467 | 64.161 |

Это wall time всего subprocess, включая startup, pytest и audit, не сумма
длительностей call. Фоновые bitcoin2clickhouse/recovery/ClickHouse и другие процессы
присутствовали: в каждом raw timing JSON сохранены load и process snapshots до/после.
Серия не изолирована; статистически подтверждённое ускорение не заявляется.
Процент сокращения заранее не задавался. Надёжный структурный результат — минус
100 дублирующих исполнений при восьми новых проверках, без сокращения архивных байтов.

## Малый путь, проверки и известные ограничения

`process_profile.py` — копия проверенного малого TASK-023 профиля, запущенная из
собственного checkout: public API → LocalSource → настоящий SQLite → producer exit →
отдельный reader без зарегистрированного adapter → ручные шесть колонок,
Git blobs/actual imports, DB SHA-256 и integrity → parent exit → cleanup.
Он прошёл до broad baseline и после изменения матрицы. Receipt/seal протокола
в принятом библиотечном профиле нет; свой launcher не вводился.
Архивный RSI и намеренное диагностируемое расхождение expected на копии, реальный
update/restart, восемь новых примеров и обе ZigZag regression дали 14 passed.
Девять negative controls карты отвергли потерю архива/пагинации/DEBUG-cross/budget/
ZigZag-temporal/target/new-oracle, skip и изменение типа параметра дубликата.

Ошибки оснастки не скрыты: ранний parent ошибочно считал штатные pytest tmp
артефакты утечкой; первоначальная repair-команда использовала недоступный bare
`python`; ранняя глобальная sleep-tripwire перехватывала stdlib
`subprocess.Popen._wait(timeout)`. Red baseline pair2 и первоначальные замеры
сохранены отдельно и полностью исключены из таблицы. Финальная единая оснастка
разрешает только точный code object `_wait`; direct sleep тестов/LTI запрещён.
Также инвентаризатор уточнялся для effective ZigZag policy и одного NaN-only
Stochastic archive case. Тестовые assertions/ожидания ради green не менялись.
Полная история — `harness-errors.md` во внешнем evidence.

Независимый tester отдельно зафиксировал baseline ValueError для EMA на DataFrame,
начинающемся в 03:00 (`baseline-nonmidnight-repro.log` в его evidence). Этот дефект
не исследовался и не исправлялся здесь; accepted full baseline и положительные
короткие примеры не объявляют всю библиотеку бездефектной. Сеть, .NET,
stock-indicators и явный deferred58 numeric profile не запускались. Принятый
negative control одного deferred wrapper остаётся частью 20 partition controls,
а не результатом TASK-024. Официальный task-check, review, приёмка и TASK-008
остаются отдельной работой root/reviewer.

## Артефакты и воспроизведение

Ресурс VM:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-007-implementation-20261120/`.

- `API.md`, `measure.py`, `summarize.py`, `comparison.json`, `baseline-validation.json`;
- `baseline-final-{1,2,3}-{cold,disk-warm}.{log,xml}` и аналогичные candidate-final;
- `*-collection.json`: все ID/marks, импорты и module SHA-256; `*-timing.json`:
  schema/cwd/head/script SHA, argv/env, JUnit/exit, byte hashes cache и load;
- `*-size.json`: все file paths, payload bytes и SHA-256, до/после;
- `coverage-map.json`, `coverage-map-summary.json`, `mapping-negative-controls.json`;
- `archive-coverage.json`, `archive-coverage-summary.json`: все 362 ID/25 семейств,
  длины, назначение, параметры и исходные/effective policies;
- `small-*-process.json`, producer/reader JSON/logs/exit/cleanup, `tester-on-candidate.xml`;
- `harness-errors.md`: ранние красные/ошибочные попытки, не включённые в сравнение.

Для повторения на нужном exact tree используют новый внешний evidence каталог
и неизменённую копию `measure.py` из этого пакета, чтобы не перезаписать raw результаты:

```sh
# cwd — назначенный checkout требуемого exact commit; PATH/PYTHONPATH как выше.
python /NEW_EVIDENCE/measure.py baseline-final 3
# После согласованного candidate — та же оснастка, тот же cwd/venv, новые пустые пары caches.
python /NEW_EVIDENCE/measure.py candidate-final 3
python -m tools.testdata.reduction_audit \
  --baseline /NEW_EVIDENCE/baseline-final-1-cold-collection.json \
  --candidate /NEW_EVIDENCE/candidate-final-1-cold-collection.json \
  --output /NEW_EVIDENCE/coverage-map.json
```

Эти команды не переключают ветку и не разрешают новый сбор или изменение лимитов.
Первоначальный baseline выполняется до сокращения. Изолированная серия и финальный
runtime на композиции с новой operational base относятся к root/reviewer.
