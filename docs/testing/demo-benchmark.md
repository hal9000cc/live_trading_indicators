# Независимая проверка демонстрационного benchmark (TASK-061)

Проверка выполняется вне pytest: внешний read-only verifier, одиночные прогоны
стандартного Jupyter и приватные controls. Единственный исходный SHA —
база `f8dff31aa675384888fd260bbf4df9f33f8f39f0`; канонический контракт —
`TASK-061.json` с SHA-256
`2ab0299e12fd0894bfa672713af2c514eb44957c06f63f6f34ef6b361f4510a3`.
Проверяемый артефакт — root `benchmarks.ipynb`; verifier —
`tools/notebooks/benchmark_check.py`. Роль TEST не меняет notebook и `src/`.

## Интерфейс verifier

Команда приёмки выполняется из корня репозитория:

```sh
python3 -B tools/notebooks/benchmark_check.py verify \
  --evidence /home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-061-demo \
  --require-current-source
```

Код 0 — только при полном комплекте: два сквозных small (wheel и editable) с
ровно одним объявленным profile-delta и один годовой main, чей output побайтово
равен опубликованному `benchmarks.ipynb`, а execution commit — предок HEAD с
неизменными `pyproject.toml` и пакетом. Проверка читает файлы, Git-объекты и
сохранённые SQLite строго read-only (`mode=ro`), не запускает ядра, установку,
сеть и ничего не удаляет. Отсутствие годовых доказательств — всегда честный
FAIL (`NOTRUN` means RED); малый профиль не заменяет main.

## Формат evidence v1

Корневой `manifest.json`: `schemaVersion: 1`, `taskId: "TASK-061"`,
`contractSha256`, `executedModel: null`, `runs[]`. Каждая запись: уникальный
`runId`, `profile` (`small`/`annual`), `mode` (`wheel`/`editable`/`installed`),
фактические `sourceCommit`/`sourceTree`, ссылки `input`/`output`
(`{"path","sha256"}` относительно `case`), `codeSha256`/`outputsSha256`
(canonical JSON TASK-060), `profileDelta` — `null` для годового main либо
полные исходники единственной изменённой code-ячейки (`before`/`after` и их
хеши) при единственном изменённом тексте строки; отдельные каталоги `case` со
снимками процесса, памяти, hardware и сохранёнными файлами `cwd/` и `data/`.

Процессные записи (parent, kernel, readback, post-cleanup, install): буквальные
`argv/env/cwd`, `pid`, `startTicks`, `bootId`, `session/pgid`, `exe`, UTC-границы,
`waited`, `exitCode`, журнал. Ядро — отдельный PID, `exited`, штатный kernelspec
`python3`, снимок запуска между стартами parent и ядра; хроника
install ≤ probe ≤ kernel ≤ parent ≤ readback ≤ cleanup ≤ post-cleanup и один
`bootId` для всего комплекта. Годовой main обязан стартовать после малых прогонов.

Машинные события в stdout выполненного notebook (любая человеческая вёрстка
допустима, строки обязательны):

| Префикс | Назначение |
| --- | --- |
| `LTI_BENCH ` | один на запуск: runId, профиль, символ, окна UTC, версии, `ltiFile`, `sourceCommit`, блок Hardware |
| `LTI_SUMMARY ` | один перед таблицей: ожидаемая сетка (31 536 000 для года 2021), фактические бары, реально полученные/пропущенные/восстановленные, политика источника (`max_empty_bars_consecutive=-1`) |
| `LTI_INPUT ` | происхождение каждого входа: https-источник, символ, ТФ, строки, границы UTC, SHA сохранённого файла и блок `sqlite` (путь, таблица, ровно шесть полей `time,open,high,low,close,volume`, число строк) |
| `LTI_ROW ` | по строке на индикатор: группа `1s`/`1h`, явно переданные аргументы, `argsSource`, ТФ, число входов/выходов, конечные значения полей, раздельные preload/first/repeat/cached/cleanup, `reset`+`gc`, статус, границы UTC |

Правила verifier: каталог строк равен `indicators_set/*.py` источника исполнения
и снимку `indicators_list()` прогона, без исключений и без скрытого `RangeBars`;
индикаторы с API-defaults передают пустые аргументы; ровно девять обязаны
иметь таблицу контракта (CCI/EMA/RSI/SMA/VWMA `period=14`, MA/TEMA `period=21`,
TRIX `period=13`, MACD `12/26/9`); группа `1h` — только OHLCVM и VolumeClusters
с настоящими defaults `timeframe_low='1m'`, `bars_on_bins=5`, минутными входами
и часовыми выходами, никогда не «31.5M результатов». Годовые строки `1s`
обязаны равняться фактическим барам summary, а малое окно не может объявить
годовой профиль. SQLite перечитывается read-only: совпадение числа строк и
ровно шесть полей OHLCV. `memory-receipts.json` связывает каждый пик/интервал
с PID, start ticks и boot ID именно ядра прогона (чужая квитанция отвергается)
и содержит наблюдение лимита cgroup; пик одного индикатора важнее суммы
каталога, а падения RSS после gc не требуется и не проверяется.

Hardware: CPU обязателен (модель либо явное `unknown`), Storage — только тип
`SSD|HDD|virtual|unknown`, RAM — только DDR-тип или `unknown`; любые ключи и
значения объёма (capacity/GB/MT/s и т.п.) отвергаются. Каждый поля сверяется
с `hardware-source.json` (первоисточник и статус каждой попытки: cpuinfo,
platform.processor, sysfs-rotational, virtio, smbios/edac), declared-значение
допустимо только с пометкой `declared` и объявленным источником. Виртуальный
диск QEMU не выдаётся за физический HDD/SSD.

## Подготовка окружения и запуск (роль CODE)

Отдельно от checks: внешний cwd со штатным ядром `python3`; wheel из экспорта
исполняемого коммита либо editable (PEP 660, `.pth` только на `source/src`);
установка LTI и `jupyter` одним вызовом `pip install --report`; probe версий,
`lti.__file__`, хешей файлов пакета и `indicators_list()`; затем Restart & Run
All без изменения ячеек. Годовой main — единственный последовательный прогон
опубликованного файла, после малых и достаточного preflight; внешнее наблюдение
`/proc/<kernel>/status` даёт квитанции памяти; readback и post-cleanup — новые
процессы после выхода ядра и parent; cleanup удаляет только runtime своего
запуска, БД/котировки/журналы сохраняются. Никаких подмен источников,
инжектированного setup, fake-calculate или пропуска стадий; единственное
различие малых копий — объявленный profile-delta.

## Ролевые доказательства TEST (этот каталог роли)

Внешний корень: `…/evidence/TASK-061-qwen-independent-tests-20261209/`.

- `oracle/derive_catalog.py`, `catalogue-oracle.json` — независимый снимок
  публичного API установленного пакета: 46 индикаторов, ровно девять без
  defaults, defaults `1m/5` у OHLCVM/VolumeClusters.
- `controls/make_bundle.py`, `run_controls.py`, `checker-controls-report.json` —
  fixture-controls read-only verifier'а (структурно согласованный small-комплект
  и 23 мутации). Все мутации отвергаются с конкретным основанием; базовый
  small-комплект падает ровно на требовании годового main. Это проверки
  отвергающей способности checker'а, не продуктовые доказательства.
- `controls/hardware_controls.py`, `hardware-controls-receipt.json` — controls
  DB-07 на реальной VM: пустой `platform.processor()` с fallback на `/proc/cpuinfo`,
  PermissionError cpuinfo → явное unknown без выдуманной модели, отсутствующая
  и отказавшая по правам OS-команда, виртуальный virtio-диск как `virtual`
  (не HDD), declared-override с пометкой; отсутствие RAM capacity; вычисления
  продолжаются при любом отказе автоопределения.
- `runs/baseline-f8dff31/` — сквозной прогон опубликованного принятые версии
  notebook во внешнем cwd на штатном ядре с квитанциями процесса/памяти/readback.
  Это базовое доказательство окружения, не кандидат TASK-061.
- `runs/small-catalog/receipt.json` — независимый market small TEST-роли на
  реальных публичных котировках (два измерительных дня секундных баров плюс
  прогрев, та же SQLite): полный динамический каталог, последовательный
  lifecycle preload→расчёт→сводка→`del`+`Indicators.reset()`+`gc.collect()` в
  finally, weakref-controls (удержание cache до reset и освобождение после,
  включая Keltner/ATR и ADX), controlled exception с последующей чистой
  строкой, два полных цикла без накопления живых массивов, отдельная 1h-группа
  с минутными входами и часовыми выходами, повторное чтение подтверждённых
  котировок из сохранённой БД после полной очистки RAM-cache, целостность БД
  и собственный пик VmHWM своего процесса. Синтетических подистанций нет;
  ограничения: две секундных дня — не год и не ресурсное доказательство fit.

Инвентарь перед стартом: сохранённой годовой базы 2021 ETHUSDT 1s не найдено
(крупнейшая БД окружения 64 MiB — control-фикстуры TASK-057/059), поэтому
`historicaldataavailability = FAILED(absent)`; годовой main требует одной
свежей последовательной годовой выборки (зона ответственности CODE-роли на
этапе main), повторяющиеся годовые сборы недопустимы. Полный годовой
положительный результат на этом этапе недоступен — верификация годового main
честно `NOTRUN/RED`. Официальный гейт `t3-task-check` остаётся за независимым
reviewer; локальный прогон команды контракта на этом этапе обязан быть красным.
