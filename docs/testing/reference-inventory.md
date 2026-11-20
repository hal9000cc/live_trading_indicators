# Инвентаризация архивных эталонов TASK-001

Дата актуализации: 2026-11-16. Исторические тесты (Git AST):
`8b0287ec427898abead5a15e6c5042e019ab3b75` (50 файлов / 124 определения).
Обработка входов принятой LTI: `87560a164a3e1e9fbd1afdab4728e000cab70878`.
Это разные назначения SHA; интеграционный HEAD инструментов не является processing SHA.
Это отчёт реализации инструментов,
не приёмка задачи и не подтверждение численного совпадения текущей LTI с архивом.
Нормативная основа: [спецификация](../architecture/spec.md),
[интерфейсы schema v1](../architecture/architecture.md),
[постановка M1](../tasks/stages/M1.md). Эти документы опубликованы отдельно
в архитектурной ветке `428ecbc`; их отсутствие в этой изолированной ветке ожидаемо.

## Источники и полнота

Read-only источник VM: `/home/t3agent/.t3/projects/live_trading_indicators.copy/tests/data`.
В нём **362 `.test_dat` и дополнительно 10 ZIP**, всего 372 файла. Все перечислены ниже.
25 семейств, 50 исходных `test_*.py`, 124 определения тестовых функций.
Инвентаризация читает тесты через `git show` именно исходного SHA, без pytest collection,
импорта тестов, зависимости от .NET и выполнения динамических дат.
`common_test.py` и `conftest.py` прочитаны как описание исторического ключа,
фикстур и абсолютных допусков. Версия генератора каждого эталона **неизвестна (`null`)**.

Текущий версионированный [manifest](../../tests/data/reference/current-processing/manifest.json)
содержит **174 входа / 362 пары / 0 unresolved**: **25/25 семейств представлены и
полностью обеспечены данными**. [Отчёт](../../tests/data/reference/current-processing/preparation-report.json)
имеет `complete=true`, `blocking_incomplete_pairs=false`: это полнота данных,
а не готовность TASK-001. [Provenance](../../tests/data/reference/current-processing/provenance.json)
сохраняет исходные source refs, отдельные literal requests и границы реконструкции.
AC-04 не объявляется закрытым до независимого review и финального evidence root;
25 семейств с данными не означают выполненных индикаторных тестов TASK-003.

Прежний [legacy manifest](../../tests/data/reference/manifest.json) сохраняет
**107 inputs / 180 cases** обработки `8b0287e` без изменений; текущая обработка `87560a1`
находится только в `current-processing/`. Оба manifest проверяются автономными
`tests/testdata` (140 cases, без skip/xfail). Все 362 current expected сохранены
побайтово; первичные 362 `.test_dat` и 10 ZIP не изменялись. Совпадение исторических
котировок, executed generator и исходный effective config остаются неизвестными.

В историческом базовом legacy inventory 343 файла имеют единственное точное соответствие статически воспроизводимому ключу
теста: символ, timeframe, обе даты, порядок и строковое представление аргументов,
набор полей и длина полной временной сетки. Это сопоставление, а не доказательство
идентичности исторических котировок. Для 19 файлов точного ключа нет;
они остаются `unresolved` именно в этом историческом inventory. Отсутствие ключа не разрешает удалять архив.

Для 17 файлов со `um_stmxusdt` текущий `test_symbols()` уже не задаёт этот символ;
динамический Ichimoku датирован 2024-10-24…2025-01-31; `get_zig_zag-BTCUSDT-…`
не совпадает с точным текущим символом `BTC/USDT:USDT`. Эти historical unmatched записи не разрешались эвристикой; текущие explicit mappings
и новые запросы описаны ниже. Raw suffix сохранён ниже и в JSON evidence.

## Полный current-processing артефакт и воспроизведение аудита

Source evidence VM:
[/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-ccxt-small-page-resume-20261116/report.md](/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-ccxt-small-page-resume-20261116/report.md).
Независимые scripts, hashes и команды текущего versioning:
[/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-versioned-full-corpus-20261116/report.md](/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-versioned-full-corpus-20261116/report.md).
Архитектурное основание существующего контракта и root boundary:
[design report](/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-remaining-reconstruction-design-20261116/report.md),
[reconstruction boundary](/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-current-processing-integration-20261116/reconstruction-boundary.json).

Ichimoku использует новый явный full-day request `2024-10-24..2025-01-31`,
100 последовательных UTC daily opens. Это independently audited реконструкция,
уже сохранённая в предыдущем корпусе 173/360; original request timestamps не восстановлены,
original generator/config остаются unknown. Исторические STMX source refs и mapping
сохранены в provenance без замены legacy inventory pin.

Два literal CCXT запроса `BTCUSDT` и `BTC/USDT:USDT` через `ccxt.binanceusdm`,
`1d`, `2019-09-08..2023-05-08` независимо получили по 1339 строк. Реальные времена
`acquired_at_utc` из index: `2026-11-16T14:20:51.332191+00:00` и
`2026-11-16T14:21:48.812816+00:00`. Source producer сохранил 268 complete HTTP200
price bodies за 128,4 s с process-local cap 10 (по 134 страницы, последняя по 9 строк).
Это decoded `requests.response.content`, не compressed/wire bytes.
Независимый offline audit проверяет каждый hash/URL, полную сетку и все OHLCV bytes;
HTTP-body replay проходит настоящий CCXT parser, LTI и restoration с новым пустым cache.
Другие 360 bindings повторно проверены через копии normalized source-day SQLite;
эти SQLite не называются raw HTTP или готовыми input NPZ.

Metadata — один authentic HTTP206 prefix `exchangeInfo`, 8192 bytes,
SHA-256 `5dd588a5ab73d140820c1289725ecdb185cae638f53cef3208d6e24ed9d00903`,
полученный ранее, `2026-11-16T13:03:37.275891+00:00`. Это не полный JSON response.
Полный BTCUSDT object извлечён из `[1166,2405)` без изменения значений; root fields
того же prefix и этот object сериализованы в явно **DERIVED filtered view**.
Настоящие `fetch_markets → parse_market → set_markets` CCXT 4.5.92 работают с этим view;
готовые markets не присваиваются. Parser defaults (`contractSize`, unified fee fields)
не приписываются бирже; другие рынки/full exchangeInfo не получены. Время metadata
не выдаётся за acquisition цен. Точные hashes prefix/object/view и proofs связаны в provenance.

Acquisition index сохраняет **175 request records / 362 bindings**. После проверки
полного равенства time/dtype/shape/array bytes import дедуплицирует два новых CCXT inputs
в один content dataset: итог **174 datasets / 362 cases**. Manifest представляет
metadata первого literal; `ccxt_literal_request_provenance` сохраняет оба исходных
request records, реальные acquisition times и общую content-связь. Manifest и новый NPZ
скопированы точно из проверенного `final-corpus/`, прежние 173 inputs/360 case metadata
и все 362 expected не пересобирались.

Для read-only проверки достаточно `python -m tools.testdata validate` для обоих
tracked manifest и `python -m pytest tests/testdata -q`. Evidence scripts используют
назначенный venv, свой checkout `src/` и `tools/`, `LTI_EXPLICIT_PREPARATION_NETWORK=0`,
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, `PYTHONDONTWRITEBYTECODE=1` и producer guard
против сети/`~/.lti`; HOME не меняется. Повторный replay требует новых output/cache
во внешнем evidence, исходные acquisition metadata и cited source evidence не перезаписываются.
Численные индикаторы и expected generator здесь не исполняются.

## Воспроизводимые команды для тестировщика

Из корня своего checkout с интегрированными инструментами и неизменённым `src/`
относительно processing SHA `87560a164a3e1e9fbd1afdab4728e000cab70878`. Используйте свой venv с установленной LTI и NumPy;
для единственного длинного CCXT сценария также нужен extra `ccxt`.
Подготовка окружения выполняется отдельно, вне pytest.

```bash
python3 -m venv /tmp/lti-task001-tester-venv
/tmp/lti-task001-tester-venv/bin/python -m pip install -e '.[ccxt,pandas]' pytest
```

Следующие команды предполагают, что `python` — интерпретатор этого venv.
Для промежуточных файлов выбирается новый каталог, не архив и не `~/.lti`.

```bash
work=$(mktemp -d /tmp/lti-task001-tester-XXXXXX)
archive=/home/t3agent/.t3/projects/live_trading_indicators.copy/tests/data
python -m tools.testdata inventory --archive "$archive" --output "$work/inventory.json"
python -m tools.testdata acquire --inventory "$work/inventory.json" \
  --cache "$work/cache" --output "$work/acquired"
```

`acquire` — **явная команда с сетью**, единственный сетевой entry point.
Она использует только `Indicators(...).OHLCV(...)`, не вызывает расчёты индикаторов.
Перед созданием Indicators перенаправляется существующая точка `config.get_home_folder`;
HOME не меняется, пользовательские настройки не читаются. Кэш, источники, логи и БД
пишутся в явно заданный каталог. Политика восстановления передаётся явно, даже при наличии
конфигурации в рабочем кэше; в dataset записываются эффективные настройки объекта Indicators.
Проверяются pinned Git tree `src/`, отсутствие изменений `src/` и путь импортированной LTI.
`inventory.source_commit` всегда остаётся legacy test SHA; `assert_source`, acquisition
`index.lti_commit` и каждый `dataset.lti_commit` используют отдельный processing pin.
Для текущей обработки `resume` и `import` отвергают старый либо смешанный index,
включая неиспользуемые dataset records, до записи результатов и пропуска готовых bindings.
Старые SHA не переписываются: выбирайте новый output и выполняйте реальную обработку.
Общая `validate_corpus` проверяет schema v1 и целостность старого valid corpus без
принудительной миграции на processing pin; её успех не подтверждает актуальность обработки.

Повторить незавершённые запросы, сохранив успешные входы текущей обработки, можно явно:

```bash
python -m tools.testdata acquire --inventory "$work/inventory.json" \
  --cache "$work/cache" --output "$work/acquired" --resume
```

Можно передать повторяемый `--only '<точное имя .test_dat>'` для одного сценария;
остальные при импорте будут явно неполными. Отказ HTTP 403/451 регистрируется для
всех запросов того же источника/рынка в этом запуске; таймауты не считаются
доказательством постоянного отказа. Новый явный запуск `--resume` пробует их снова.
Дальнейшие команды автономны:

```bash
python -m tools.testdata import --inventory "$work/inventory.json" --archive "$archive" \
  --inputs-index "$work/acquired/index.json" --output "$work/corpus" --report "$work/import-report.json"
python -m tools.testdata validate "$work/corpus/manifest.json"
```

Коды CLI: 0 — операция выполнена, 1 — нарушение схемы/данных/файлов,
2 — подготовка завершена с `unresolved`. Код 2 нельзя засчитывать как полный перенос.
`import` сохраняет все 362 результата и проверяет их, но в manifest включает
только полные пары; несопоставленные expected NPZ остаются в отчёте с путём.
`validate` проверяет целостность перечисленных пар, **не полноту архивного покрытия**:
для неё обязательно читать `import-report.json`. Пустой корпус не проходит validate.
`import` требует новый output, чтобы не смешать старые и новые файлы.

Тестировщик независимо сверяет архив/NPZ, проверяет отрицательные случаи и лишь
затем переносит пригодные файлы из `$work/corpus` в свой назначенный
`tests/data/reference/`. Не переносите кэш, intermediate index и корпус с неразрешёнными
парами как будто всё покрытие выполнено. Архив не нужен обычному pytest.

## Python API и wire format

Все функции инертны при import, без скрытого acquisition:

- `tools.testdata.inventory.inventory(archive, source_root)` → JSON-совместимый inventory;
  `scan_tests(source_root)` → `(tests, candidates)` исходного SHA.
- `tools.testdata.prepare.fetch_inputs(inventory, output, cache, source_root, only=None, resume=False)`
  → acquisition index; **сам вызов явно разрешает сеть**. `only` — набор точных имён.
- `tools.testdata.prepare.import_corpus(inventory, archive, inputs_index, output, report_path)`
  → отчёт; `inputs_index` — путь к acquisition JSON.
- `tools.testdata.schema.load_manifest(path)` проверяет JSON и верхний уровень;
  `validate_corpus(path)` проверяет весь корпус и возвращает `datasets`, `cases`.
- `read_legacy(path, case_id)`, `encode_outputs(values, case_id)`,
  `verify_import(original, imported, case_id)` в `tools.testdata.legacy` — явные
  операции одноразового локального импорта. Используется ограниченный NumPy unpickler,
  без загрузки модулей генератора. Не применять к недоверенным pickle.
- `CorpusError(ValueError)` содержит ID сценария; ошибка общего JSON имеет контекст
  `manifest`, ошибка разделяемого dataset перечисляет связанные ID сценариев.

Acquisition JSON: `lti_commit`, `datasets` (поля schema v1, относительный NPZ path),
`bindings` (`legacy_filename` → dataset id), `unresolved` (имя, request, причина).
Inventory JSON содержит `source_commit`, `fixture_domains`, `tests`, `files`,
`unarchived_static_keys`; у архивного expected — hash, длина, outputs, legacy_key,
все candidates и точная причина unresolved. Новый inventory всегда строится
с legacy test SHA, включая после интеграции новых тестов.

Manifest имеет только `schema_version: 1`, `datasets`, `cases`.
Обязательные поля соответствуют architecture.md; неизвестные поля отклоняются.
`requested_range` — две включительные ISO даты; `actual_range` — первый и последний
UTC timestamp с `Z`/`+00:00`, точно соответствующие целочисленной оси.
Поддерживаются единицы `s/ms/us/ns` и фиксированные `m/h/d/w` timeframes этого архива.
`preprocessing` явно содержит `restore_empty_bars`, `max_empty_bars_fraction`,
`max_empty_bars_consecutive`, `endpoints_required`, `with_incomplete_bar`, `aggregation`.
Полученные входы имеют `provenance: "reconstructed"`, полный SHA LTI и фактическое UTC-время.

Input: ровно `time: int64`, `open/high/low/close/volume: float64`, все 1D одной длины.
Сетка строго возрастает с шагом timeframe. Acquisition дополнительно требует полных
включительных суток исходного статического сценария. При чтении сверяются actual_range,
requested_range, длина и все hash; object NPZ запрещены (`allow_pickle=False`).
Общий NPZ acquisition адресуется по полному содержимому: единица времени, порядок полей, dtype,
shape, bytes, включая время. Совпадение имени и диапазона не является дедупликацией.
Разные исходные запросы получают отдельные metadata records с безопасными ID, включающими
fingerprint данных и хеш точного request_key; records могут ссылаться на один NPZ.
Bindings сохраняют происхождение каждого сценария. Resume валидирует и сохраняет обе связи.
Import сначала сверяет каждый request_key и metadata, затем объединяет полностью одинаковые
входы в schema v1. Итоговый dataset представляет одно происхождение; полную промежуточную
трассу разных запросов следует сохранять вместе с acquisition index в evidence подготовки.

Expected: все числа `float64` без приведения dtype; `is_reversal` — исходный
`float64` с NaN, 0 и 1. `point_type` — `int8`: `0=None`, `1=H`, `-1=L`.
`outputs` — список `{name, dtype, kind}`, где kind — `number`, `nullable_bool`,
`category`; только category имеет `categories: {"0": null, "1": "H", "-1": "L"}`.
Неподдерживаемый dtype/категория вызывает ошибку; отсутствие не превращается в false.
Все исходные массивы хранятся целиком, включая прогрев и неиспользовавшиеся выходы.

`parameters` — именованные аргументы публичного индикатора из исходного теста,
с исходными JSON-типами; например `MA: {period: 2, ma_type: "ema"}`.
`indicator` — имя публичного индикатора, family генератора остаётся в legacy_filename.
`purpose` ссылается на все исходные node/строки, в том числе повторяющиеся вызовы.
Case id детерминирован по hash архива и имени; идентификатор входа включает содержимое
и запись происхождения первого представителя, а объединение определяется полным содержимым.

Исправления ревью не переопределяют историю уже сохранённых 107 inputs: их фактическая старая
конфигурация не восстановлена повторно. Новая явная политика и регрессии не являются
ретроспективным доказательством настроек прежнего acquisition; это ограничение остаётся
в evidence и при обсуждении готовности частичного корпуса.

`comparison` — список по каждому expected полю с ключами `actual`, `expected`,
`atol`, `rtol: 0`, `start`, `stop` (null = конец), `nan: "exact"`, `time_shift: 0`,
`actual_scale`, `reason`. Пустой срез запрещён. `actual: null` означает
**сохранённый, но исходно не проверявшийся выход**, а не разрешение пропустить
новую обязательную проверку. `actual_scale: 100` сохраняет исходное сравнение ROC.
Сами expected не масштабируются. SAR требует отдельного правила TASK-003:
исходный тест сравнивал `abs(signal)` с флагом после временного заполнения отсутствия нулём;
в корпусе этот NaN сохраняется. Не применять к SAR обычное числовое сравнение без
обсуждения этой исторической семантики. Для ZigZag нет выдуманного численного допуска:
исходное выражение `< 0.02` не было assertion, остальные выходы не сравнивались.
TASK-003 должен явно устранить недостаток проверки без удаления данных/ослабления контракта.

Абсолютные допуски исходного helper: обычно `1e-8`; CCI/VWMA `1e-9`, ADL/VWAP `1e-6`,
ADX pdi/mdi `1e-5` после 200 баров. ATR tr — после 1, atr/atrp — после 300;
Keltner upper/lower/width — после 400; Chandelier и Supertrend — после 500.
Остальные срезы — от 0. Stochastic oscillator исходно проверялся только при smooth=1.
Никакой relative tolerance автоматически не добавляется; история входа не обрезается.

## Исторический срез подготовки 172/359 на принятой LTI

Следующий раздел описывает предыдущий partial срез 172/359/3 unresolved,
не текущее состояние корпуса 174/362/0.

Ресурс VM с воспроизводимыми scripts, точными argv/env, кодами выхода, логами,
хешами исходников и outputs:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-current-processing-coder-20261116/`.
Он хранится отдельно от Git corpus. Старые 107 inputs / 180 bindings и metadata ниже
остаются историческими; изменение pin не делает их результатом новой обработки.

Новая подготовка сначала строит legacy inventory, копирует только исходную SQLite БД
в новый рабочий cache и проходит реальную принятую LTI через
`Sqlite3Cache.load_day → SourceData.get_bar_data → Indicators.get_bar_data_online`.
SQLite содержит дневные source bars, сохранённые до `check_bar_data` и
`restore_bar_data` в Indicators; это не конечные expected/input NPZ. Копирование
конфигурации или готового результата OHLCV вместо этого пути запрещено.
`raw-cache-provenance.json` фиксирует оригинал, SHA-256 копии до обработки и группы
source/symbol/timeframe. `offline-observations.json` фиксирует фактические вызовы
source/restore и effective config. Оригинальная БД открывается read-only и не меняется.
Котировки из cache не объявляются свежей сетевой загрузкой; `acquired_at_utc` — время
новой обработки. Версия генератора архива остаётся `null`, provenance — `reconstructed`.

Явная policy перед первым Indicators: `restore_empty_bars=true`,
`max_empty_bars_fraction=1`, `max_empty_bars_consecutive=-1`,
`endpoints_required=false`, `with_incomplete_bar=false`; aggregation — штатная LTI
для requested timeframe. Параметры не восстанавливают неизвестный historical config.

Для ограниченной сетевой подготовки проверены официальные Spot/USD-M/COIN-M URL:
обычные caps 1000/1500/500 дали HTTP 200 с timeout незавершённого тела;
cap 100 вернул полные JSON. Production файлы не меняются. Только отдельный explicit
preparation process может установить transport page cap перед штатным acquire.
Сохраните следующий script вне production и передайте ему те же аргументы
`acquire --inventory ... --cache ... --output ...`, при необходимости с точными `--only`:

```python
import sys

from tools.testdata.__main__ import main
from live_trading_indicators.datasources import binance

binance.REQUEST_BAR_LIMITS = {market: 100 for market in binance.REQUEST_BAR_LIMITS}
raise SystemExit(main(sys.argv[1:]))
```

Это ограничивает число баров одной страницы на тех же официальных endpoints;
декодирование, пагинация, проверка, восстановление и агрегация остаются настоящими.
`transport-probe.json`, `network-audit.log` и `network-*-observations.json` сохраняют
URL, ответы/ошибки, исходное и process-local значение константы и реальный module path
`src/live_trading_indicators/datasources/binance.py`. Не использовать этот snippet при pytest.
Начальный бюджет — 15 минут / 10 разных отсутствующих request keys, остановка при
трёх последовательных систематических сбоях. Расширение допустимо только после
устойчивого успеха и реального продвижения, максимум 25 минут суммарно.
При отказе доступа источник не заменяется и proxy не используется.

Обычный pytest остаётся offline с `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`.
Проверки подготовки дополнительно используют отдельный audit guard для сети и
пользовательского `~/.lti`, не меняют HOME. `provenance-checks.json` проверяет отказ
старого/mixed processing index до записи и сохранение общей валидности legacy corpus.
Базовый inventory сохраняет исторические 19 unresolved. После независимого аудита root
разрешил использовать 18 static associations / 14 request keys для реконструкции
(ресурс VM `remaining-base-refresh-applied-20261116/static-mapping-decision.json`).
В отдельном `historical-inventory.json` применяется прежний формат candidates;
legacy `source_commit`, все 124 test definitions и archive hashes сохраняются.
AST прочитан из `ed7787ae4bc363f540a062a71ec397b42bb95ee1`, с доказанной historical fixture
`um/stmxusdt`; `source_nodes` содержат commit/file/function/line. Источники решения,
хеши независимого аудита и каждой association записаны в
`historical-inventory-provenance.json`. Это request keys, а не доказательство executed
commit/generator/config или исходной оси. Точные динамические timestamps Ichimoku
оставались неизвестными; в этом срезе ключ ещё не добавлялся.
В текущем корпусе используется новый explicit full-day request, как описано выше.

Исторический итог current-processing подготовки: **172 datasets / 359 cases**, **3 unresolved**,
представлены **25/25 семейств**, полностью — **23/25**. Новый корпус:
`final-partial-corpus/manifest.json` в указанном evidence-каталоге; tracked corpus не заменён.

Первый проход 10 missing request keys завершился без ошибок за 61,6 с (+101 binding);
это послужило основанием разрешённого расширения. Далее проверены ещё 42 ключа
прямого Binance. Три timeout (один TLS handshake и два чтения тела) сохранены в логах;
все три ключа позже успешно восстановлены с cap 50. По разрешённому historical
mapping восстановлены 17 STMX bindings / 13 request keys. Старый CCXT/BTCUSDT
завершился `RequestTimeout` на официальном `fapi/v1/exchangeInfo`; cap прямого Binance
на CCXT не действует и CCXT transport не менялся. Общая сетевая фаза закрыта через
827,6 с от первого диагностического запроса, в пределах 25 минут; новых попыток нет.

В этом историческом срезе оставались динамический Ichimoku и два длинных CCXT ZigZag: historical BTCUSDT
(timeout exchangeInfo) и BTC/USDT:USDT (в этой подготовке отдельно не запрашивался,
нет binding). Нельзя считать их успешно перенесёнными по аналогии с другими входами.
Все 362 expected импортированы с точной сверкой finite bits / NaN / категорий и
побайтово совпали с прежними expected NPZ; сохранён учёт 10 ZIP. Историческая
политика генерации неизвестна. Первые 107 inputs / 180 bindings заново прошли
принятую LTI с той же явной policy и сохранили все биты массивов.

`final-import-command.json`: exit 2, 359 pairs / 3 unresolved;
`final-validate-command.json`: exit 0, 172 datasets / 359 cases;
`final-verify-command.json`: exit 0, все 362 expected проверены.
Это новый **partial** corpus: READY и полнота TASK-001 не заявляются.
Промежуточные корпуса 339/356 pairs сохранены только как evidence отдельных фаз.

Неизменённые локальные `tests/testdata` дали 93 passed / 14 failed: fixtures и один
assertion ещё используют legacy SHA как processing pin. Независимые обновлённые
тесты из commit `da97405a66202912de0c904c438971f86c1096e0` запущены read-only из
integration checkout с tools этого coder worktree и настоящим accepted LTI/src
integration checkout: **139 passed**, без skip/xfail. Точные пути импортов записаны
в `read-only-import-paths-stdout.log`. Тесты своего worktree не изменялись;
канонический task-check до интеграции тестов не считается пройденным.
Дополнительные **15 provenance checks** прошли offline: old/mixed/missing processing
pins отвергаются до записи; import/resume с текущими pins успешны; general schema v1
сохраняет валидность старого corpus. Dirty source и неверный импорт проверяются
перед созданием output/cache.

## Исторический пробный запуск кодера (legacy processing)

Временный корпус: `/tmp/lti-task001-coder-corpus`; acquisition index:
`/tmp/lti-task001-coder-acquired/index.json`; изолированный кэш:
`/tmp/lti-task001-coder-cache`. Они находятся вне Git; копирование корпуса в
назначенные тестировщику пути здесь не выполнялось.

Получены **107 общих входов для 180 полных пар**. `validate` этих пар проходит.
Всего **182 unresolved**: 19 без точного статического ключа, 162 таймаута чтения
Binance, 1 `ccxt.binanceusdm RequestTimeout` при `exchangeInfo` для длинного ZigZag.
После первого получения выполнялась явная повторная попытка для отсутствовавших
входов. Ошибки текущего источника не доказывают отсутствие исторических котировок;
нужен успешный повторный acquisition либо отдельное решение по оставшимся записям.

Временный корпус содержит expected NPZ **всех 362** архивов, включая неполные пары.
Отдельная сверка подтвердила 853411 конечных значений float64 (побитово),
10017 NaN (точные маски), 9278 категорий ZigZag и сохранение 35 отсутствующих флагов.
SHA-256 всех 372 первичных файлов сохранился. Ничего не рассчитывалось через
проверяемые индикаторы или .NET. Это аудит импорта кодером, независимый тестировщик
должен провести собственную сверку.

18 проверок кодера включают инертный import при запрещённых socket constructors,
NaN/signed zero/nullable bool/H-L-None, неоднозначный ключ, объединение одинаковых
входов и ошибки файлов/хешей/схемы/dtype/времени/длины. `compileall` и `diff --check`
проходят. `python -m pytest tests/testdata -q` выполнена: exit 4, каталог отсутствует
в исходной ветке и принадлежит независимому тестировщику. Этот запуск не считается
успешной проверкой task-tests. Численная регрессия текущих индикаторов не запускалась.

## Исторические evidence и проверки legacy подготовки

Ресурс VM (в Git не переносится):
[/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-coder-preparation-20261116/](/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-001-coder-preparation-20261116/).

В нём inventory с SHA-256 каждого исходного файла, полный import-report,
независимый от процедуры encode аудит чисел/масок/категорий, отчёты отрицательных
проверок, исходные команды и фактические результаты acquisition. Это проверки кодера;
независимое тестирование и ревью выполняются другими исполнителями.
Наличие неполных пар блокирует соответствующее покрытие TASK-003, а не скрывается skip/xfail.

## Семейства: исторический baseline inventory 8b

| Семейство | Архивов | matched | unresolved |
| --- | ---: | ---: | ---: |
| `get_adl` | 24 | 22 | 2 |
| `get_adx` | 22 | 20 | 2 |
| `get_aroon` | 33 | 30 | 3 |
| `get_atr` | 2 | 2 | 0 |
| `get_awesome` | 4 | 4 | 0 |
| `get_bollinger_bands` | 5 | 5 | 0 |
| `get_cci` | 2 | 2 | 0 |
| `get_chandelier` | 4 | 4 | 0 |
| `get_ema` | 5 | 5 | 0 |
| `get_ichimoku` | 3 | 2 | 1 |
| `get_keltner` | 3 | 3 | 0 |
| `get_macd` | 4 | 4 | 0 |
| `get_mfi` | 3 | 3 | 0 |
| `get_obv` | 1 | 1 | 0 |
| `get_parabolic_sar` | 6 | 6 | 0 |
| `get_roc` | 2 | 2 | 0 |
| `get_rsi` | 5 | 5 | 0 |
| `get_stoch` | 105 | 105 | 0 |
| `get_super_trend` | 2 | 2 | 0 |
| `get_tema` | 4 | 4 | 0 |
| `get_trix` | 4 | 4 | 0 |
| `get_vwap` | 22 | 20 | 2 |
| `get_vwma` | 2 | 2 | 0 |
| `get_williams_r` | 5 | 5 | 0 |
| `get_zig_zag` | 90 | 81 | 9 |

## Каждый первичный файл: исторический baseline inventory 8b

Для matched показаны именованные параметры LTI; для unresolved — исходный suffix без догадок.

| Файл | Строк | Статус | Параметры / пояснение |
| --- | ---: | --- | --- |
| `BTCUSDT-1h-2022-09-07.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `BTCUSDT-1h-2022-09-08.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `BTCUSDT-1m-2022-09-05.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `BTCUSDT-1m-2022-09-06.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `BTCUSD_PERP-1m-2022-10-24.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `BTCUSD_PERP-1m-2022-10-25.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `ETHUSDT-1h-2022-08-24.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `ETHUSDT-1h-2022-08-25.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `ETHUSDT-1m-2022-08-14.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `ETHUSDT-1m-2022-08-15.zip` | — | retained-original | Исходный ZIP OHLCV; не эталон индикатора |
| `get_adl-btcusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-btcusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-cm_btcusd_perp-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-cm_btcusd_perp-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-cm_etcusd_perp-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-cm_etcusd_perp-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-cm_ethusd_perp-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-cm_ethusd_perp-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-etcusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-etcusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-ethusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-ethusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-um_btcusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-um_btcusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-um_etcusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-um_etcusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-um_ethusdt-1m-2022-07-10-2022-07-1514.test_dat` | 8640 | matched | {"ma_period": 14} |
| `get_adl-um_ethusdt-1m-2022-07-10-2022-07-152.test_dat` | 8640 | matched | {"ma_period": 2} |
| `get_adl-um_ethusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-um_ethusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adl-um_stmxusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | unresolved | No exact static test key; suffix=14 |
| `get_adl-um_stmxusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | unresolved | No exact static test key; suffix=2 |
| `get_adl-um_xrpusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"ma_period": 14} |
| `get_adl-um_xrpusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"ma_period": 2} |
| `get_adx-btcusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-btcusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-cm_btcusd_perp-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-cm_btcusd_perp-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-cm_etcusd_perp-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-cm_etcusd_perp-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-cm_ethusd_perp-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-cm_ethusd_perp-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-etcusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-etcusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-ethusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-ethusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-um_btcusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-um_btcusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-um_etcusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-um_etcusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-um_ethusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-um_ethusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_adx-um_stmxusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | unresolved | No exact static test key; suffix=14 |
| `get_adx-um_stmxusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | unresolved | No exact static test key; suffix=2 |
| `get_adx-um_xrpusdt-5m-2022-07-01-2022-07-0514.test_dat` | 1440 | matched | {"period": 14, "smooth": 14} |
| `get_adx-um_xrpusdt-5m-2022-07-01-2022-07-052.test_dat` | 1440 | matched | {"period": 2, "smooth": 2} |
| `get_aroon-btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-btcusdt-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-btcusdt-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-cm_btcusd_perp-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-cm_btcusd_perp-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-cm_btcusd_perp-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-cm_etcusd_perp-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-cm_etcusd_perp-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-cm_etcusd_perp-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-cm_ethusd_perp-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-cm_ethusd_perp-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-cm_ethusd_perp-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-etcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-etcusdt-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-etcusdt-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-ethusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-ethusdt-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-ethusdt-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-um_btcusdt-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-um_btcusdt-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-um_etcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-um_etcusdt-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-um_etcusdt-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-um_ethusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-um_ethusdt-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-um_ethusdt-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_aroon-um_stmxusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | unresolved | No exact static test key; suffix=2 |
| `get_aroon-um_stmxusdt-5m-2022-07-02-2022-07-107.test_dat` | 2592 | unresolved | No exact static test key; suffix=7 |
| `get_aroon-um_stmxusdt-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | unresolved | No exact static test key; suffix=14 |
| `get_aroon-um_xrpusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_aroon-um_xrpusdt-5m-2022-07-02-2022-07-107.test_dat` | 2592 | matched | {"period": 7} |
| `get_aroon-um_xrpusdt-5m-2022-07-03-2022-07-1014.test_dat` | 2304 | matched | {"period": 14} |
| `get_atr-um_btcusdt-5m-2022-07-01-2022-07-1014.test_dat` | 2880 | matched | {"smooth": 14} |
| `get_atr-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"smooth": 2} |
| `get_awesome-um_btcusdt-5m-2022-07-01-2022-07-1012,20.test_dat` | 2880 | matched | {"period_fast": 12, "period_slow": 20} |
| `get_awesome-um_btcusdt-5m-2022-07-01-2022-07-1015,20.test_dat` | 2880 | matched | {"period_fast": 15, "period_slow": 20} |
| `get_awesome-um_btcusdt-5m-2022-07-01-2022-07-102,5.test_dat` | 2880 | matched | {"period_fast": 2, "period_slow": 5} |
| `get_awesome-um_btcusdt-5m-2022-07-01-2022-07-103,7.test_dat` | 2880 | matched | {"period_fast": 3, "period_slow": 7} |
| `get_bollinger_bands-um_btcusdt-1h-2022-07-01-2022-07-054,2.test_dat` | 120 | matched | {"period": 4, "deviation": 2} |
| `get_bollinger_bands-um_btcusdt-5m-2022-07-01-2022-07-102,1.test_dat` | 2880 | matched | {"period": 2, "deviation": 1} |
| `get_bollinger_bands-um_btcusdt-5m-2022-07-01-2022-07-102,2.test_dat` | 2880 | matched | {"period": 2, "deviation": 2} |
| `get_bollinger_bands-um_btcusdt-5m-2022-07-01-2022-07-1020,1.test_dat` | 2880 | matched | {"period": 20, "deviation": 1} |
| `get_bollinger_bands-um_btcusdt-5m-2022-07-01-2022-07-1020,3.test_dat` | 2880 | matched | {"period": 20, "deviation": 3} |
| `get_cci-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_cci-um_btcusdt-5m-2022-07-01-2022-07-1020.test_dat` | 2880 | matched | {"period": 20} |
| `get_chandelier-um_btcusdt-5m-2022-07-01-2022-07-102,3,LONG.test_dat` | 2880 | matched | {"period": 2, "multiplier": 3} |
| `get_chandelier-um_btcusdt-5m-2022-07-01-2022-07-102,3,SHORT.test_dat` | 2880 | matched | {"period": 2, "multiplier": 3} |
| `get_chandelier-um_btcusdt-5m-2022-07-01-2022-07-1020,2.5,LONG.test_dat` | 2880 | matched | {"period": 20, "multiplier": 2.5} |
| `get_chandelier-um_btcusdt-5m-2022-07-01-2022-07-1020,2.5,SHORT.test_dat` | 2880 | matched | {"period": 20, "multiplier": 2.5} |
| `get_ema-um_btcusdt-5m-2022-07-01-2022-07-101.test_dat` | 2880 | matched | {"period": 1, "ma_type": "ema"} |
| `get_ema-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2, "ma_type": "ema"} |
| `get_ema-um_btcusdt-5m-2022-07-01-2022-07-105.test_dat` | 2880 | matched | {"period": 5, "ma_type": "ema"} |
| `get_ema-um_btcusdt-5m-2022-07-01-2022-07-2210.test_dat` | 6336 | matched | {"period": 10, "ma_type": "ema"} |
| `get_ema-um_btcusdt-5m-2022-07-01-2022-07-318.test_dat` | 8928 | matched | {"period": 8, "ma_type": "ema"} |
| `get_ichimoku-um_btcusdt-1d-2022-07-01-2023-01-139,26,52,25,27.test_dat` | 197 | matched | {"period_short": 9, "period_mid": 26, "period_long": 52, "offset_senkou": 25, "offset_chikou": 27} |
| `get_ichimoku-um_btcusdt-1d-2022-07-01-2023-01-139,26,52,26,26.test_dat` | 197 | matched | {"period_short": 9, "period_mid": 26, "period_long": 52, "offset_senkou": 26, "offset_chikou": 26} |
| `get_ichimoku-um_btcusdt-1d-2024-10-24-2025-01-319,26,52,25,27.test_dat` | 100 | unresolved | No exact static test key; suffix=9,26,52,25,27 |
| `get_keltner-um_btcusdt-5m-2022-07-01-2022-07-1010,3,7.test_dat` | 2880 | matched | {"period": 10, "multiplier": 3, "period_atr": 7} |
| `get_keltner-um_btcusdt-5m-2022-07-01-2022-07-102,1,2.test_dat` | 2880 | matched | {"period": 2, "multiplier": 1, "period_atr": 2} |
| `get_keltner-um_btcusdt-5m-2022-07-01-2022-07-105,2,5.test_dat` | 2880 | matched | {"period": 5, "multiplier": 2, "period_atr": 5} |
| `get_macd-um_btcusdt-5m-2022-07-01-2022-07-1014,21,3.test_dat` | 2880 | matched | {"period_short": 14, "period_long": 21, "period_signal": 3, "ma_type_signal": "ema"} |
| `get_macd-um_btcusdt-5m-2022-07-01-2022-07-102,3,1.test_dat` | 2880 | matched | {"period_short": 2, "period_long": 3, "period_signal": 1, "ma_type_signal": "ema"} |
| `get_macd-um_btcusdt-5m-2022-07-01-2022-07-102,3,2.test_dat` | 2880 | matched | {"period_short": 2, "period_long": 3, "period_signal": 2, "ma_type_signal": "ema"} |
| `get_macd-um_btcusdt-5m-2022-07-01-2022-07-108,14,1.test_dat` | 2880 | matched | {"period_short": 8, "period_long": 14, "period_signal": 1, "ma_type_signal": "ema"} |
| `get_mfi-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_mfi-um_btcusdt-5m-2022-07-01-2022-07-1020.test_dat` | 2880 | matched | {"period": 20} |
| `get_mfi-um_btcusdt-5m-2022-07-01-2022-07-103.test_dat` | 2880 | matched | {"period": 3} |
| `get_obv-um_btcusdt-5m-2022-07-01-2022-07-10.test_dat` | 2880 | matched | {} |
| `get_parabolic_sar-um_btcusdt-5m-2022-07-01-2022-07-100.02,0.2,0.02.test_dat` | 2880 | matched | {"start": 0.02, "maximum": 0.2, "increment": 0.02} |
| `get_parabolic_sar-um_btcusdt-5m-2022-07-02-2022-07-100.02,0.2,0.01.test_dat` | 2592 | matched | {"start": 0.01, "maximum": 0.2, "increment": 0.02} |
| `get_parabolic_sar-um_btcusdt-5m-2022-07-03-2022-07-100.01,0.3,0.02.test_dat` | 2304 | matched | {"start": 0.02, "maximum": 0.3, "increment": 0.01} |
| `get_parabolic_sar-um_btcusdt-5m-2022-07-04-2022-07-100.02,0.2,0.02.test_dat` | 2016 | matched | {"start": 0.02, "maximum": 0.2, "increment": 0.02} |
| `get_parabolic_sar-um_btcusdt-5m-2022-07-05-2022-07-100.02,0.2,0.01.test_dat` | 1728 | matched | {"start": 0.01, "maximum": 0.2, "increment": 0.02} |
| `get_parabolic_sar-um_btcusdt-5m-2022-07-06-2022-07-100.01,0.3,0.02.test_dat` | 1440 | matched | {"start": 0.02, "maximum": 0.3, "increment": 0.01} |
| `get_roc-um_btcusdt-5m-2022-07-01-2022-07-1014,14.test_dat` | 2880 | matched | {"period": 14} |
| `get_roc-um_btcusdt-5m-2022-07-01-2022-07-102,14.test_dat` | 2880 | matched | {"period": 2} |
| `get_rsi-um_btcusdt-5m-2022-07-01-2022-07-101.test_dat` | 2880 | matched | {"period": 1} |
| `get_rsi-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_rsi-um_btcusdt-5m-2022-07-01-2022-07-105.test_dat` | 2880 | matched | {"period": 5} |
| `get_rsi-um_btcusdt-5m-2022-07-01-2022-07-2222.test_dat` | 6336 | matched | {"period": 22} |
| `get_rsi-um_btcusdt-5m-2022-07-01-2022-07-3122.test_dat` | 8928 | matched | {"period": 22} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-101,5,3.test_dat` | 20 | matched | {"period": 1, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-102,5,3.test_dat` | 20 | matched | {"period": 2, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-221,1,1.test_dat` | 44 | matched | {"period": 1, "period_d": 1, "smooth": 1} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-221,5,1.test_dat` | 44 | matched | {"period": 1, "period_d": 5, "smooth": 1} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2212,5,3.test_dat` | 44 | matched | {"period": 12, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2213,5,3.test_dat` | 44 | matched | {"period": 13, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2214,5,3.test_dat` | 44 | matched | {"period": 14, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2215,5,3.test_dat` | 44 | matched | {"period": 15, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2216,5,3.test_dat` | 44 | matched | {"period": 16, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2217,5,3.test_dat` | 44 | matched | {"period": 17, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2218,5,3.test_dat` | 44 | matched | {"period": 18, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2219,5,3.test_dat` | 44 | matched | {"period": 19, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2220,5,3.test_dat` | 44 | matched | {"period": 20, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-2221,5,3.test_dat` | 44 | matched | {"period": 21, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-12h-2022-07-01-2022-07-3122,5,3.test_dat` | 62 | matched | {"period": 22, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-101,5,3.test_dat` | 10 | matched | {"period": 1, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-102,5,3.test_dat` | 10 | matched | {"period": 2, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-221,1,1.test_dat` | 22 | matched | {"period": 1, "period_d": 1, "smooth": 1} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-221,5,1.test_dat` | 22 | matched | {"period": 1, "period_d": 5, "smooth": 1} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2212,5,3.test_dat` | 22 | matched | {"period": 12, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2213,5,3.test_dat` | 22 | matched | {"period": 13, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2214,5,3.test_dat` | 22 | matched | {"period": 14, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2215,5,3.test_dat` | 22 | matched | {"period": 15, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2216,5,3.test_dat` | 22 | matched | {"period": 16, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2217,5,3.test_dat` | 22 | matched | {"period": 17, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2218,5,3.test_dat` | 22 | matched | {"period": 18, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2219,5,3.test_dat` | 22 | matched | {"period": 19, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2220,5,3.test_dat` | 22 | matched | {"period": 20, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-2221,5,3.test_dat` | 22 | matched | {"period": 21, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1d-2022-07-01-2022-07-3122,5,3.test_dat` | 31 | matched | {"period": 22, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-101,5,3.test_dat` | 240 | matched | {"period": 1, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-102,5,3.test_dat` | 240 | matched | {"period": 2, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-221,1,1.test_dat` | 528 | matched | {"period": 1, "period_d": 1, "smooth": 1} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-221,5,1.test_dat` | 528 | matched | {"period": 1, "period_d": 5, "smooth": 1} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2212,5,3.test_dat` | 528 | matched | {"period": 12, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2213,5,3.test_dat` | 528 | matched | {"period": 13, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2214,5,3.test_dat` | 528 | matched | {"period": 14, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2215,5,3.test_dat` | 528 | matched | {"period": 15, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2216,5,3.test_dat` | 528 | matched | {"period": 16, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2217,5,3.test_dat` | 528 | matched | {"period": 17, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2218,5,3.test_dat` | 528 | matched | {"period": 18, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2219,5,3.test_dat` | 528 | matched | {"period": 19, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2220,5,3.test_dat` | 528 | matched | {"period": 20, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-2221,5,3.test_dat` | 528 | matched | {"period": 21, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-1h-2022-07-01-2022-07-3122,5,3.test_dat` | 744 | matched | {"period": 22, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-101,5,3.test_dat` | 120 | matched | {"period": 1, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-102,5,3.test_dat` | 120 | matched | {"period": 2, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-221,1,1.test_dat` | 264 | matched | {"period": 1, "period_d": 1, "smooth": 1} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-221,5,1.test_dat` | 264 | matched | {"period": 1, "period_d": 5, "smooth": 1} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2212,5,3.test_dat` | 264 | matched | {"period": 12, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2213,5,3.test_dat` | 264 | matched | {"period": 13, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2214,5,3.test_dat` | 264 | matched | {"period": 14, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2215,5,3.test_dat` | 264 | matched | {"period": 15, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2216,5,3.test_dat` | 264 | matched | {"period": 16, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2217,5,3.test_dat` | 264 | matched | {"period": 17, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2218,5,3.test_dat` | 264 | matched | {"period": 18, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2219,5,3.test_dat` | 264 | matched | {"period": 19, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2220,5,3.test_dat` | 264 | matched | {"period": 20, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-2221,5,3.test_dat` | 264 | matched | {"period": 21, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-2h-2022-07-01-2022-07-3122,5,3.test_dat` | 372 | matched | {"period": 22, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-101,5,3.test_dat` | 60 | matched | {"period": 1, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-102,5,3.test_dat` | 60 | matched | {"period": 2, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-221,1,1.test_dat` | 132 | matched | {"period": 1, "period_d": 1, "smooth": 1} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-221,5,1.test_dat` | 132 | matched | {"period": 1, "period_d": 5, "smooth": 1} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2212,5,3.test_dat` | 132 | matched | {"period": 12, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2213,5,3.test_dat` | 132 | matched | {"period": 13, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2214,5,3.test_dat` | 132 | matched | {"period": 14, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2215,5,3.test_dat` | 132 | matched | {"period": 15, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2216,5,3.test_dat` | 132 | matched | {"period": 16, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2217,5,3.test_dat` | 132 | matched | {"period": 17, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2218,5,3.test_dat` | 132 | matched | {"period": 18, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2219,5,3.test_dat` | 132 | matched | {"period": 19, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2220,5,3.test_dat` | 132 | matched | {"period": 20, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-2221,5,3.test_dat` | 132 | matched | {"period": 21, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-4h-2022-07-01-2022-07-3122,5,3.test_dat` | 186 | matched | {"period": 22, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-101,5,3.test_dat` | 40 | matched | {"period": 1, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-102,5,3.test_dat` | 40 | matched | {"period": 2, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-221,1,1.test_dat` | 88 | matched | {"period": 1, "period_d": 1, "smooth": 1} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-221,5,1.test_dat` | 88 | matched | {"period": 1, "period_d": 5, "smooth": 1} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2212,5,3.test_dat` | 88 | matched | {"period": 12, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2213,5,3.test_dat` | 88 | matched | {"period": 13, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2214,5,3.test_dat` | 88 | matched | {"period": 14, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2215,5,3.test_dat` | 88 | matched | {"period": 15, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2216,5,3.test_dat` | 88 | matched | {"period": 16, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2217,5,3.test_dat` | 88 | matched | {"period": 17, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2218,5,3.test_dat` | 88 | matched | {"period": 18, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2219,5,3.test_dat` | 88 | matched | {"period": 19, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2220,5,3.test_dat` | 88 | matched | {"period": 20, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-2221,5,3.test_dat` | 88 | matched | {"period": 21, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-6h-2022-07-01-2022-07-3122,5,3.test_dat` | 124 | matched | {"period": 22, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-101,5,3.test_dat` | 30 | matched | {"period": 1, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-102,5,3.test_dat` | 30 | matched | {"period": 2, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-221,1,1.test_dat` | 66 | matched | {"period": 1, "period_d": 1, "smooth": 1} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-221,5,1.test_dat` | 66 | matched | {"period": 1, "period_d": 5, "smooth": 1} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2212,5,3.test_dat` | 66 | matched | {"period": 12, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2213,5,3.test_dat` | 66 | matched | {"period": 13, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2214,5,3.test_dat` | 66 | matched | {"period": 14, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2215,5,3.test_dat` | 66 | matched | {"period": 15, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2216,5,3.test_dat` | 66 | matched | {"period": 16, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2217,5,3.test_dat` | 66 | matched | {"period": 17, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2218,5,3.test_dat` | 66 | matched | {"period": 18, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2219,5,3.test_dat` | 66 | matched | {"period": 19, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2220,5,3.test_dat` | 66 | matched | {"period": 20, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-2221,5,3.test_dat` | 66 | matched | {"period": 21, "period_d": 5, "smooth": 3} |
| `get_stoch-um_btcusdt-8h-2022-07-01-2022-07-3122,5,3.test_dat` | 93 | matched | {"period": 22, "period_d": 5, "smooth": 3} |
| `get_super_trend-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_super_trend-um_btcusdt-5m-2022-07-01-2022-07-1020.test_dat` | 2880 | matched | {"period": 20} |
| `get_tema-um_btcusdt-5m-2022-07-01-2022-07-101.test_dat` | 2880 | matched | {"period": 1} |
| `get_tema-um_btcusdt-5m-2022-07-01-2022-07-1014.test_dat` | 2880 | matched | {"period": 14} |
| `get_tema-um_btcusdt-5m-2022-07-01-2022-07-1022.test_dat` | 2880 | matched | {"period": 22} |
| `get_tema-um_btcusdt-5m-2022-07-01-2022-07-105.test_dat` | 2880 | matched | {"period": 5} |
| `get_trix-um_btcusdt-5m-2022-07-01-2022-07-101.test_dat` | 2880 | matched | {"period": 1} |
| `get_trix-um_btcusdt-5m-2022-07-01-2022-07-1014.test_dat` | 2880 | matched | {"period": 14} |
| `get_trix-um_btcusdt-5m-2022-07-01-2022-07-1022.test_dat` | 2880 | matched | {"period": 22} |
| `get_trix-um_btcusdt-5m-2022-07-01-2022-07-105.test_dat` | 2880 | matched | {"period": 5} |
| `get_vwap-btcusdt-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-btcusdt-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-cm_btcusd_perp-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-cm_btcusd_perp-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-cm_etcusd_perp-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-cm_etcusd_perp-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-cm_ethusd_perp-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-cm_ethusd_perp-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-etcusdt-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-etcusdt-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-ethusdt-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-ethusdt-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-um_btcusdt-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-um_btcusdt-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-um_etcusdt-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-um_etcusdt-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-um_ethusdt-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-um_ethusdt-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwap-um_stmxusdt-1h-2022-07-10-2022-07-15.test_dat` | 144 | unresolved | No exact static test key; suffix= |
| `get_vwap-um_stmxusdt-5m-2022-07-01-2022-07-05.test_dat` | 1440 | unresolved | No exact static test key; suffix= |
| `get_vwap-um_xrpusdt-1h-2022-07-10-2022-07-15.test_dat` | 144 | matched | {} |
| `get_vwap-um_xrpusdt-5m-2022-07-01-2022-07-05.test_dat` | 1440 | matched | {} |
| `get_vwma-um_btcusdt-5m-2022-07-01-2022-07-1014.test_dat` | 2880 | matched | {"period": 14} |
| `get_vwma-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_williams_r-um_btcusdt-5m-2022-07-01-2022-07-101.test_dat` | 2880 | matched | {"period": 1} |
| `get_williams_r-um_btcusdt-5m-2022-07-01-2022-07-102.test_dat` | 2880 | matched | {"period": 2} |
| `get_williams_r-um_btcusdt-5m-2022-07-01-2022-07-105.test_dat` | 2880 | matched | {"period": 5} |
| `get_williams_r-um_btcusdt-5m-2022-07-01-2022-07-2222.test_dat` | 6336 | matched | {"period": 22} |
| `get_williams_r-um_btcusdt-5m-2022-07-01-2022-07-3122.test_dat` | 8928 | matched | {"period": 22} |
| `get_zig_zag-BTCUSDT-1d-2019-09-08-2023-05-08HIGH_LOW,50.0.test_dat` | 1339 | unresolved | No exact static test key; suffix=HIGH_LOW,50.0 |
| `get_zig_zag-BTC_USDT:USDT-1d-2019-09-08-2023-05-08HIGH_LOW,50.0.test_dat` | 1339 | matched | {"delta": 0.5} |
| `get_zig_zag-btcusdt-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-btcusdt-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-btcusdt-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-btcusdt-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-btcusdt-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-btcusdt-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-btcusdt-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-btcusdt-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_btcusd_perp-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_btcusd_perp-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-cm_btcusd_perp-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_btcusd_perp-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_btcusd_perp-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_btcusd_perp-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_btcusd_perp-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_btcusd_perp-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_etcusd_perp-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_etcusd_perp-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-cm_etcusd_perp-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_etcusd_perp-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_etcusd_perp-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_etcusd_perp-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_etcusd_perp-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_etcusd_perp-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_ethusd_perp-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_ethusd_perp-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-cm_ethusd_perp-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_ethusd_perp-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_ethusd_perp-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_ethusd_perp-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_ethusd_perp-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-cm_ethusd_perp-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-etcusdt-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-etcusdt-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-etcusdt-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-etcusdt-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-etcusdt-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-etcusdt-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-etcusdt-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-etcusdt-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-ethusdt-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-ethusdt-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-ethusdt-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-ethusdt-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-ethusdt-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-ethusdt-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-ethusdt-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-ethusdt-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-um_btcusdt-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-um_btcusdt-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-um_btcusdt-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-um_btcusdt-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-um_btcusdt-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-um_btcusdt-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-um_btcusdt-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-um_btcusdt-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-um_etcusdt-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-um_etcusdt-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-um_etcusdt-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-um_etcusdt-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-um_etcusdt-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-um_etcusdt-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-um_etcusdt-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-um_etcusdt-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-um_ethusdt-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-um_ethusdt-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-um_ethusdt-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-um_ethusdt-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-um_ethusdt-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-um_ethusdt-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-um_ethusdt-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-um_ethusdt-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-um_stmxusdt-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | unresolved | No exact static test key; suffix=HIGH_LOW,1.0 |
| `get_zig_zag-um_stmxusdt-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | unresolved | No exact static test key; suffix=HIGH_LOW,2.0 |
| `get_zig_zag-um_stmxusdt-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | unresolved | No exact static test key; suffix=HIGH_LOW,1.0 |
| `get_zig_zag-um_stmxusdt-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | unresolved | No exact static test key; suffix=HIGH_LOW,1.0 |
| `get_zig_zag-um_stmxusdt-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | unresolved | No exact static test key; suffix=HIGH_LOW,1.0 |
| `get_zig_zag-um_stmxusdt-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | unresolved | No exact static test key; suffix=HIGH_LOW,1.0 |
| `get_zig_zag-um_stmxusdt-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | unresolved | No exact static test key; suffix=HIGH_LOW,1.0 |
| `get_zig_zag-um_stmxusdt-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | unresolved | No exact static test key; suffix=HIGH_LOW,1.0 |
| `get_zig_zag-um_xrpusdt-1h-2022-07-01-2022-07-01HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |
| `get_zig_zag-um_xrpusdt-1h-2022-07-02-2022-07-03HIGH_LOW,2.0.test_dat` | 48 | matched | {"delta": 0.02} |
| `get_zig_zag-um_xrpusdt-1h-2022-07-02-2022-07-07HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-um_xrpusdt-1h-2022-07-03-2022-07-08HIGH_LOW,1.0.test_dat` | 144 | matched | {"delta": 0.01} |
| `get_zig_zag-um_xrpusdt-1h-2022-07-04-2022-07-07HIGH_LOW,1.0.test_dat` | 96 | matched | {"delta": 0.01} |
| `get_zig_zag-um_xrpusdt-1h-2022-07-05-2022-07-07HIGH_LOW,1.0.test_dat` | 72 | matched | {"delta": 0.01} |
| `get_zig_zag-um_xrpusdt-1h-2022-07-06-2022-07-07HIGH_LOW,1.0.test_dat` | 48 | matched | {"delta": 0.01} |
| `get_zig_zag-um_xrpusdt-1h-2022-07-07-2022-07-07HIGH_LOW,1.0.test_dat` | 24 | matched | {"delta": 0.01} |

## TASK-007: границы сокращения корпуса

На базе `b321328c2ca310e4e87c42b4367e792b5fb2a8ce` корпус не сокращался:
все архивные bytes, пути, metadata, pins и 174 current inputs/362 expected bindings
сохранены. Повторные символы и близкие периоды сами по себе не доказывают равенства
численного oracle; сокращение pinned manifest противоречило бы независимому
TASK-003/024 контролю членства и принятому TASK-012 provenance. Два исторических
processing набора не считаются дублем только из-за похожего имени. Дополнительные
корпусные данные для коротких примеров не создавались.

Все 25 семейств по-прежнему имеют обязательную архивную численную проверку;
каждый mandatory case сохраняет непустой asserted slice. Инвентаризация учитывает
строгое accepted соответствие ZigZag point_type→pivot_types в runner, а не принимает
manifest actual=null за отсутствие проверки. Один принятый Stochastic case
`legacy-eaa0c1bb54e596ad-d1496f2b1c76` (period21/period_d5/smooth3) сравнивает только
NaN-маски на коротком исходном ряду; он сохранён, остальные Stochastic cases содержат
конечные значения. Наличие этого случая не выдаётся за независимый численный oracle.

`archive-coverage.json` во внешнем evidence перечисляет все 362 ID, назначение,
параметры, полную длину, исходную comparison policy, эффективное поле runner и
число конечных значений; summary — по всем 25 семействам. Инвентаризатор читает Deferred58 только
как metadata/архив. Явный численный профиль deferred58 не запускается. В ordinary-run
сохранён прежний negative wrapper control одного deferred ID
`legacy-41a6fd8e04244722-b6fea441a801`, ожидающий строгое диагностируемое расхождение;
он входит в 20 controls, а не в 663 или в результаты отложенной TASK-024. Покрытие длинных рядов,
прогрев и repainting подтверждаются неизменёнными обязательными тестами, а не
обрезанными копиями входов. Полная ID-map и размеры описаны в
[test-size-report.md](test-size-report.md) и [карте миграции](test-migration-map.md#task-007-сокращение-на-принятой-базе-20-ноября-2026).

| Семейство | Обязательные архивные ID | Полная длина min…max, бары |
| --- | ---: | ---: |
| ADL | 24 | 1440…8640 |
| ADX | 22 | 1440…1440 |
| ATR | 2 | 2880…2880 |
| Aroon | 33 | 2304…2880 |
| Awesome | 4 | 2880…2880 |
| BollingerBands | 5 | 120…2880 |
| CCI | 2 | 2880…2880 |
| Chandelier | 4 | 2880…2880 |
| Ichimoku | 3 | 100…197 |
| Keltner | 3 | 2880…2880 |
| MA | 5 | 2880…8928 |
| MACD | 4 | 2880…2880 |
| MFI | 3 | 2880…2880 |
| OBV | 1 | 2880…2880 |
| ParabolicSAR | 6 | 1440…2880 |
| ROC | 2 | 2880…2880 |
| RSI | 5 | 2880…8928 |
| Stochastic | 105 | 10…744 |
| Supertrend | 2 | 2880…2880 |
| TEMA | 4 | 2880…2880 |
| TRIX | 4 | 2880…2880 |
| VWAP | 22 | 144…1440 |
| VWMA | 2 | 2880…2880 |
| WilliamsR | 5 | 2880…8928 |
| ZigZag | 32 | 24…96 |
