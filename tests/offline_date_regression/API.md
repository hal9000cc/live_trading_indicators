# TASK-010: интерфейс независимых регрессий

База: a7aab18dcd34443f9a0fc2040785ca7c9c4f1119. Набор запускается отдельно:
`python -m pytest tests/offline_date_regression/ -q`.

Используются только публичные `Indicators(dataframe)` и `SMA`, принятые
root conftest / tests/support из TASK-002 и ручные ожидания AC10-01..07.
Никаких fixtures/helper/corpus из TASK-003. Формы вызова positional и keyword;
вход time — pandas datetime или int64 epoch ms. Integer boundaries сохраняют
YYYYMMDD. NaN mask, timestamps, dtype, shape и конечные значения проверяются
отдельно с нулевыми допусками. После каждого случая проверяются DataFrame,
его экспортированные буферы и writeable flags, включая ошибочные вызовы.

Для reversed normalized bounds 04h..01h typed control сохраняет существующий
`ValueError` с пустыми args; строковый вызов обязан давать то же исключение.
Offline proxy не должен добавлять online exception policy.

Negative controls меняют копии результата настоящего публичного SMA:
NaN mask, конечное значение на один ULP и последний timestamp на 1ms.
Каждая мутация должна быть отвергнута тем же assertion helper.

Production-код tester не меняет. Green на exact fix и source-context gate
`--runtime-ref HEAD` выполняет root на композиции. Результаты, точный SHA
тестов, red-baseline и ограничения лежат вне Git в VM evidence:
`/home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-010-resume-independent-tests-20261119/`.
Исходные 70 TASK-003 относятся к поздней отдельной packaging-проверке.
