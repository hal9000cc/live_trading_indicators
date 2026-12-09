# Независимая проверка демонстрационного benchmark (TASK-061, FIX1)

Проверка выполняется вне pytest: внешний read-only verifier, одиночные прогоны
стандартного Jupyter и приватные controls. Единственный исходный SHA —
база `f8dff31aa675384888fd260bbf4df9f33f8f39f0`; канонический контракт —
`TASK-061.json` с SHA-256
`2ab0299e12fd0894bfa672713af2c514eb44957c06f63f6f34ef6b361f4510a3`.
Проверяемый артефакт — root `benchmarks.ipynb`; verifier —
`tools/notebooks/benchmark_check.py` (schema v2). Роль TEST не меняет notebook
и `src/`. Событийный контракт notebook (префиксы, поля, алгоритм дайджеста)
принадлежит CODE-роли: `evidence/TASK-061-fix1-qwen-implementation-20261209/API.md`
(события `LTI_BENCH`/`LTI_INPUT`/`LTI_ROW`/`LTI_SUMMARY`, id `TASK-061-FIX1-v1`).
Формат evidence-комплекта и команда верификации — зона TEST, описаны ниже.

## Интерфейс verifier

Команда приёмки выполняется из корня репозитория:

```sh
python3 -B tools/notebooks/benchmark_check.py verify \
  --evidence /home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-061-demo \
  --require-current-source
```

Код 0 — только при полном комплекте: два сквозных small (wheel и editable) с
ровно одним объявленным profile-delta и ровно один годовой main, output которого
побайтово равен опубликованному `benchmarks.ipynb`. Проверка читает файлы,
Git-объекты и сохранённую SQLite строго read-only (`mode=ro`), не запускает
ядра, установку, сеть и ничего не пишет и не удаляет. Отсутствие годовых
доказательств — всегда честный FAIL (`annual main NOTRUN means RED`); малый
профиль не заменяет main, годовые fixtures не подделываются. Python-зависимость
verifier — только stdlib; наличие пакета `lz4` ускоряет декодирование, но не
требуется (встроенный pure-Python LZ4-frame декодер проверен побайтовым
совпадением с эталонным `lz4.frame` на реальных базах).

## Формат evidence v2

Корневой `manifest.json`: `schemaVersion: 2`, `taskId: "TASK-061"`,
`contractSha256`, `executedModel: null`, `runs[]`. Запись прогона: уникальный
`runId` (32-hex uuid4, его печатает сам notebook в `LTI_BENCH.runId`),
`profile` (`small`/`annual`), `mode` (`wheel`/`editable`/`installed`),
`case` — отдельный каталог прогона; `sourceCommit`/`sourceTree` — коммит
вычислительного исходника ДО реального запуска; опциональный
`codeCellsSha256`; `profileDelta` — `null` для годового main либо полные
исходники единственной изменённой code-ячейки (`before`/`after` и хеши);
артефакты `{"path","sha256"}` относительно `case`:
`input`/`output`/`stdout`/`run`/`install`/`hardware`/`kernelMemory`/`readback`/
`postCleanup` и `sqlite` с дополнительными `source`/`symbol`/`timeframeMs`
(реальный ключ LTI: `binance`, `ethusdt`, `1000`).

`run.json`: `runId`/`profile`/`mode`/`executionCommit` и записи процессов
`parent`/`kernel`: `pid`, `parentPid`, `startTicks`, `bootId`, `argv`, `cwd`,
границы UTC, `exitCode`, `waited`, у ядра — `exited`. `install.json`: режим,
`packageFiles` (хеши каждого файла установленного пакета LTI), `indicatorsList`,
`ltiVersion`, `ltiFile`, `kernelspec`, для wheel — `wheelSha256`, для editable —
`editableSourceCommit`. `hardware.json` — сырой снимок источников/статусов полей
Hardware, сверяемый с `LTI_BENCH.hardware`. `kernel-memory.jsonl` — семплы
`VmHWMKiB`/`VmRSSKiB` (или `peakRssKiB` с `resource`-fallback) строго своего
ядра (pid+startTicks+bootId) с указанием источника; источник может быть
`/proc` — необязательный OS-канал, запрет снят как противоречащий контракту.
`readback.json` — новый процесс после выхода ядра и parent: `kernelGone`,
`parentGone`, режим `ro`, `integrity`, `sqliteSha256`, плюс `perDay`
(`<tfms>/<day>` → codec/bars/хеш шести полей) и `groups` (дайджесты §3.5 CODE
API) — verifier сверяет их со СВОИМ независимым декодированием.
`post-cleanup.json` — SHA базы не изменился, `retainedUnchanged`, пустые
`liveSessions`.

Публикация outputs: коммит с результатами обязан менять только outputs/тексты
`benchmarks.ipynb` — дайджест code-ячеек (`NBc`: sha256 канонического JSON
списка `{"id","cell_type","source"}` code-ячеек, `sort_keys`, compact
separators) не должен меняться между `sourceCommit` и HEAD; пакет, каталог
индикаторов и `pyproject.toml` обязанам совходить побайтово. Равенство полного
blob источника опубликованному файлу больше не требуется — именно оно делало
обычную публикацию невозможной (DB-06 попытки 1).

## Правила verifier (DB-01…DB-07)

- Каталог строк `LTI_ROW` обязан равняться `indicators_set/*.py` исходника
  исполнения и снимку `indicators_list()` прогона, без исключений и скрытого
  `RangeBars`; `OHLCVM`/`VolumeClusters` — только группа `1h` с реальными
  defaults (`defaultsNote` про `timeframe_low=1m, bars_on_bins=5`), минутные
  входы и часовые выходы сверяются с хранилищем `1m`/`1h` в базе прогона.
- Девять обязательных параметров (`CCI/EMA/RSI/SMA/VWMA period=14`,
  `MA/TEMA period=21`, `TRIX period=13`, `MACD 12/26/9`) проверяются как
  `argsSource="benchmark-required"` с точными значениями; остальные — пустые
  `args`/`api-defaults`. `preloadSeconds` отделён от таймера для всех строк,
  кроме базовой `OHLCV`, где сам холодный загрузка и есть измерение
  (`preloadSeconds: null` + `preloadNote`) — прогретый cached lookup не
  выдаётся за вычисление (DB-04).
- SQLite проверяется по реальной LTI-схеме (таблица `quotes`, ключ
  `source,symbol,timeframe,day`, `compression_type`, шесть сжатых blob'ов;
  кодек 1 — zlib, 2 — bz2, 3 — lz4.frame; правило auto проверяется по ТФ),
  без выдуманных таблиц и без изменения библиотеки. Для каждого дня окна
  декодируются все шесть полей, проверяется сетка меток времени, и заново
  считается §3.5 дайджест (поле-мажорно `time,open,…,volume` по окну), который
  обязан совпасть с `LTI_INPUT.sha256` каждого из трёх событий. Считанные
  реальные бары, восстановленные, загруженная сетка и ожидаемая сетка
  пересчитываются из хранимых строк и сверяются с `LTI_INPUT`/`LTI_SUMMARY`
  раздельно: восстановление больше не выводится как `сетка − actual` и не
  зануляется на полной сетке.
- Память: квитанции привязаны к ядру прогона (чужая отвергается), пик =
  максимум `VmHWM`; годовые/пиковые строки не обязаны показывать падение RSS
  после GC. `LTI_BENCH.pid` обязан равняться pid ядра; отсутствие `bootId` или
  `peakRssMb` (нет `/proc` и нет `resource`) честно допускается.
- Hardware: CPU обязателен (модель либо явное unknown), Storage — только тип,
  RAM — только DDR-тип/`not reported`; ключи и значения объёма отвергаются;
  declared-поля — только с declared-источником; каждый канал сверяется с
  `hardware.json`.
- Статусы: `COMPLETE` требует всех строк `ok`, `lifetimeReleased`+пустой
  `lifetimeRetained` на каждой строке, `namespaceRetained == []` и успешных
  controls исключений (DB-03). Годовой main: ровно 31 536 000 сетка 2021,
  вход обязан побайтово совпадать с blob `sourceCommit`, а output — с
  опубликованным notebook; малое окно не может объявить годовую сетку.
- Хроника: install ≤ kernel ≤ parent ≤ readback ≤ cleanup, один `bootId` на
  комплект, годовой main — после малых прогонов.

## Подготовка окружения и запуск (сторона runner)

Внешний cwd со штатным ядром `python3`; wheel из экспорта исполняемого коммита
либо editable (PEP 660). Единственное различие малых копий — объявленная строка
`profile = "annual"` → `"small"`. Квитанции процессов/памяти/readback/post-
cleanup собираются драйвером прогона по схеме выше; readback-процесс читает базу
только на чтение после выхода ядра и parent и снова после cleanup, сети не
требует. Единственный годовой main выполняется после успешного small и
достаточного preflight, без параллельных тяжёлых прогонов.

## Ролевые доказательства TEST (этот каталог роли)

Внешний корень: `…/evidence/TASK-061-fix1-qwen-independent-tests-20261209/`.

- `baseline/repro_baseline.py` (+`.out`) — воспроизведение семи дефектов
  checker'а попытки 1 на НАСТОЯЩИХ small-артефактах независимой ревью-проверки
  (`TASK-061-composed-sol-check-6ea248b-20261209`): красный контрактный CLI,
  запрет `/proc`, требуемые отсутствующие события, KeyError `file`, шестико-
  лонная таблица вместо реальной `quotes`, зануление восстановления и
  невозможная цепочка blob-равенств (последняя — на реальном
  outputs-only-публикационном паре `38bf468 → f8dff31`).
- `oracle/db_oracle.py` (+`oracle-report-embedded.json`,
  `oracle-report-lz4lib.json`) — независимое read-only декодирование реальной
  LTI-схемы пяти сохранённых баз (small wheel/editable ревью, formal small CODE
  попытки 1, 5-дневный scale, private small каталог TEST попытки 1): кодек по
  ТФ, сетка меток, per-day хеши шести полей, дайджест §3.5. Встроенный pure-
  Python декодер даёт побайтово те же дайджесты, что и `lz4.frame` из
  сохранённого venv, и воспроизводит `LTI_INPUT` SHA `9f57fd18…` реального
  notebook и per-day хеши независимого readback. 172 800 реальных секундных
  свечей, restored 0 — подтверждено из хранимых байтов.
- `controls/run_controls.py` (+`checker-controls-report.json`) — 24 контроля
  отвергающей способности на scratch-git-репозитории и синтетическом комплекте
  поверх НАСТОЯЩЕЙ рыночной SQLite (дайджесты считаются тем же кодом
  verifier'а): базовый small проходит per-run правила, годовой отсутствует —
  честный RED; чужая память/чужой runId/чужие receipts отвергаются; изменённый
  пакет или изменённый код после execution-коммита отвергаются; честная
  outputs-only публикация проходит binding; small-под-annual, неверные девять
  параметров, overrides на defaults, скрытое исключение строки, ошибка при
  COMPLETE, заниженное восстановление, подделка SQLite-поля, инъекция/пропадание
  событий, расхождение hardware capture, RAM capacity, declared без источника,
  скрытый preload — отвергаются; отсутствие `/proc`-источников (null bootId/
  peak) — принимается. Это проверки checker'а, а не продуктовые доказательства.

Замеры скорости для годового прогона: встроенное декодирование пяти секунд-дней
(432 000 баров, 20.7 MiB) — 1.9 с; линейная оценка полного года ≈ 2–3 минуты
plus обход SQLite — в пределах лимита check 600 с; с `lz4` — доли секунды.

## Границы и остаточные риски

- Реальный сквозной small по финальному составленному notebook и годовой main
  выполняются на этапе root-интеграции (после соединения точных коммитов CODE и
  TEST); локальный прогон команды контракта обязан быть красным до появления
  годовых доказательств. Годовая попытка не использована, fixtures нет.
- GENERAL общая quotation-база (`9929832be…`) в этой сессии read-only не
  открывалась (путь не локализован); перепроверка идентичности — обязательный
  пункт интеграции.
- Официальный гейт `t3-task-check` и новое независимое ревью Sol остаются за
  оркестратором.
