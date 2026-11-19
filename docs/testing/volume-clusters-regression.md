# Регрессия VolumeClusters: midpoint каждой строки

TASK-013 исправляет только regular `get_indicator_out`: две границы выбираются
в строке гистограммы по её собственному `argmax`. Результат `mv_price` имеет
форму `(n,)` и dtype `float64`; при равном максимуме остаётся первый bin
(меньшая цена). Histogram, edges, counts, OHLCV/time, параметры и calendar
branch не меняются. Индексация векторизована NumPy; существующие численные
Numba kernels сохранены.

## Воспроизведение

Используется установленный интерпретатор
`/home/t3agent/.t3/projects/live_trading_indicators/.venv/bin/python`, с импортом
`src` проверяемого checkout, без установки зависимостей. До больших проверок
выполняется малый настоящий путь: подготовка изолированного окружения → public
string `Indicators` → native source → реальный `SourceData`/SQLite → restart/read →
NPZ/JUnit/import identity → закрытие соединений → process exit → cleanup.
Принятый `tests/conftest.py` изолирует config до импорта LTI и блокирует сеть;
внешний evidence runner дополнительно запрещает user cache, sleep и .NET.
`HOME` не меняется. Только `get_source` подменяет native OHLCV; расчёты,
гистограммы, `SourceData` и cache остаются настоящими. Frozen-live проверка
управляет только существующими UTC clock aliases.

После интеграции независимых тестов из
`213cffed5899560ea05c228d302dbe06310f069f` выполняются обязательные команды
канонического TASK-013:

```bash
python -m pytest tests/volume_clusters_regression -q
python -m pytest tests/infrastructure tests/core tests/adapters tests/pandas_source_regression -q
python tests/source_contexts/run_contexts.py --runtime-ref HEAD
```

`python` здесь обозначает указанный выше интерпретатор. Команды запускаются
с ранними guards и внешними временными/cache/report каталогами, как в сохранённых
`*-command.json`. TASK-012 проверяется именно на фактическом committed HEAD;
producer/source pins и profile checks не меняются.

## Фактические результаты реализации, 2026-11-19

База `a7aab18dcd34443f9a0fc2040785ca7c9c4f1119`, SHA256 утверждённого контракта
`9ed232618535fb3c91845cedec86bdb419b6ac6c207c154e231208b7c1e3e403`.
Результаты относятся к реализации с одинаковыми bytes `src`; независимые
тесты остаются отдельным коммитом для интеграции root.

| Проверка | Фактический результат |
| --- | --- |
| Собственный public baseline, точный архив исходного `src` | 6 failed / 2 passed: пять ошибок формы, один regular `IndexError` |
| Те же assertions на исправленном `src` | 8 passed |
| Независимый regression directory, disposable candidate fixture | 58 passed, bytes тестов совпадают с `213cffed…` |
| Accepted-runtime | 553 passed; 1 benchmark deselected штатным default profile |
| TASK-012 `--runtime-ref HEAD` | producer 140 / runtime 8, exit 0 |
| Точный TASK-005 slice из `423440efec5c1f76edfc134cf280feae079bc675` | 21 passed |
| Точный TASK-014 slice из `9facb4213ddc4a612757af4e772013d077faaba0` | 6 passed |

Собственный manual oracle задан до actual: 30m/5m, три bins, различные
строки с edges `[10,14,18,22]`, `[50,54,58,62]`, `[100,104,108,112]`,
`[200,204,208,212]`, histogram `[3,0,15]`, `[15,0,3]`, `[3,12,3]`, `[6,6,6]`;
midpoint соответственно `20`, `52`, `106`, `202`. Независимый NumPy histogram
доказывает эти literal ожидания из native H/L/C/volume до вызова LTI.
Проверены выборки 1/2/3/4 bars, разные price ranges/bin indices, first bin,
last bin и точный tie. Для настоящего одного вычисляемого target bar используется
отдельный frozen-live profile; fixed historical path может восстанавливать сутки
и поэтому сам по себе не доказывает `nrows < argmaxbin` внутри расчёта.

Проверки сохраняют точные OHLCV/time, histogram/edges, `float64`/`datetime64[ms]`,
readonly native arrays и equality с настоящим OHLCVM. SQLite restart доказывает
нулевой повторный datasource fetch и два cache loads. Calendar control проверяет
январь/февраль 2024 с `[31,0,0,0,62]` / `[29,0,0,0,58]` и midpoint `11.7`.

Исторические файлы тестов извлечены без изменений и запускаются только как
адресные срезы: 20 обычных случаев с `11.875` и один двухкорзинный с `3.25` из
TASK-005; по три короткие проверки с `21.5` и `30.0` из TASK-014.
SHA происхождения, hashes, argv, exits и actual import paths сохранены.
Это не приёмка целых TASK-003/005/014; ZigZag mismatches и остальные исходные
failures не перепроверялись и не объявляются закрытыми.

## Evidence и граница передачи

Полные логи, JUnit, команды, versions, source/import hashes, artifacts,
проверка protected paths и cleanup находятся вне Git, в ресурсе VM:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-013-implementation-20261119/REPORT.md`.
Там же сохранены ранние неуспешные попытки подготовки harness (pytest collection
boundary, неподдерживаемый `6m`, live profile без incomplete bar), а также все
baseline failures. Ожидания и допуски не ослаблялись; skip/xfail не добавлялись.

В worktree реализации изменены только production файл и этот документ.
Regression directory проверен в disposable fixture с точным candidate source
и неизменёнными независимыми тестами, без записи тестов в worktree реализации.
Root должен интегрировать тестовый коммит, повторить обязательные gates на
composed HEAD и провести независимое exact-HEAD review. Автоматическая приёмка,
push и merge этим результатом не выполняются.
