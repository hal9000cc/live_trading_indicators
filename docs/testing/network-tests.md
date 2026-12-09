# Проверки адаптеров и публичных API

## Без сети

Адаптерные тесты подменяют HTTP-ответы и клиент CCXT на внешней границе.
Параметры запросов, пагинация, повторы, декодирование, агрегация и SQLite-кэш
обрабатываются настоящими компонентами LTI. Ожидаемые OHLCV заданы независимо.

```sh
python -m pytest tests/adapters -q
python -m pytest tests/network --collect-only -q
python -m pytest tests/network -q -rs
```

Последняя команда пропускает реальные сетевые тесты с явной причиной.
Collection не создаёт сетевых клиентов и не отправляет запросов.
[Общий guard](test-environment.md) действует с начала pytest; флаг
`--run-network` открывает сеть только помеченным тестам во время исполнения.

## Реальные источники

| Source ID | Источник LTI | Инструмент |
| --- | --- | --- |
| binance_spot | binance | ethusdt |
| binance_usdm | binance | um/ethusdt |
| binance_coinm | binance | cm/ethusd_perp |
| ccxt_binance | ccxt.binance | ETH/USDT |
| ccxt_binanceusdm | ccxt.binanceusdm | ETH/USDT:USDT |
| ccxt_binancecoinm | ccxt.binancecoinm | ETH/USD:ETH |
| ccxt_bybit | ccxt.bybit | ETH/USDT:USDT |
| ccxt_bitget | ccxt.bitget | ETH/USDT |

На каждый источник приходится небольшой smoke-кейс с шестью закрытыми
часовыми барами за вчера по UTC. Проверяются времена, границы, float64,
конечность значений, положительные цены, неотрицательный объём и OHLC-инварианты.
Пустые бары не восстанавливаются. Недоступность источника считается ошибкой
реального запуска, а не успешным пропуском.

В чистом checkout кандидата выпуска выполните отдельно:

```sh
candidate_sha=$(git rev-parse HEAD)
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/network/test_smoke.py --run-network -m network -o junit_family=xunit2 --junitxml=.pytest_cache/network-report.xml
python tools/testing/check_network_report.py .pytest_cache/network-report.xml --expected-commit "$candidate_sha"
```

Явный выбор файла ограничивает запуск восемью smoke-кейсами. Выбор всего
каталога с `-m network` дополнительно включает проверки границ истории.
Обе команды должны завершиться успешно. Проверяющий инструмент требует все
источники, корректные свойства каждого testcase и совпадение исходной ревизии.
Он отклоняет skip, failure/error, повреждённый или неполный XML. Коды завершения:
0 — успешный отчёт, 1 — отклонение, 2 — неверные аргументы.

Сохраните JUnit, логи, версии зависимостей и exit codes. После изменения
кандидата нужен новый запуск. Offline-тесты адаптеров и искусственные XML
проверяют инфраструктуру, но не подтверждают доступность бирж.

## Границы истории

Отдельный набор `tests/network/test_history_bounds.py` проверяет
[доказательства доступного диапазона](history-bounds.md). Для его запуска
нужно явно выбрать файл, `-k history_bounds` или сетевую marker-селекцию.
Обычная collection каталога `tests/network` сохраняет только smoke-набор.
Команды трёх ограниченных и пяти расширенных кейсов приведены отдельно в
руководстве по границам истории. Перед широкими запросами сначала проверьте
ограниченный диапазон. Расширенный запуск требует самостоятельного разрешения;
фиксируйте число запросов, время UTC и фактические ответы.
