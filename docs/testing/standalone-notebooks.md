# Независимая проверка самостоятельных ноутбуков

TASK-060 проверяет три опубликованных файла. Для каждого нужны два Restart & Run
All в свежем стандартном ядре `python3`, отдельно для wheel и editable.
Проверка запускается вне pytest.

| Notebook | Extras |
| --- | --- |
| `examples.ipynb` | `pandas,ccxt,plotting` |
| `examples_show.ipynb` | `plotting` |
| `benchmarks.ipynb` | Без extras |

## Подготовка и запуск

1. Зафиксируйте Git commit и tree. Для каждого случая экспортируйте его через
   `git archive` в отдельный каталог. Создайте чистые venv и HOME. Для wheel
   соберите пакет из экспорта через `python -m pip wheel --no-deps`. Для editable
   используйте штатную установку PEP 660 из этого экспорта. Установите
   `jupyter` и только указанное в таблице требование LTI одним вызовом
   `python -m pip install --report pip-report.json`. Автоматические зависимости
   разрешены. Сохраните отчёт pip, wheel, экспорт и установленный пакет.
2. Во внешнем пустом cwd разместите один файл из зафиксированного коммита.
   Снимите состояние до запуска. В том же окружении отдельным процессом
   получите `sys.executable`, `sys.path`, `lti.__file__`, метаданные
   дистрибутива, версии, `lti.indicators_list()` и результат
   `find_spec` для `tools` и `tests`. Не добавляйте checkout в пути
   импорта. Запускайте Jupyter с отдельным HOME и обычным ядром `python3`.
3. До полного запуска выполните малый сквозной прогон. Он должен пройти ту же
   границу окружения, kernel, публичного источника, расчёта, вывода, завершения,
   readback и cleanup. Повторите его при изменении затронутого пути. Затем
   выполните шесть полных default-прогонов с интернетом. Dispatch через
   `nbclient.NotebookClient` допустим как внешняя автоматизация Restart & Run All.
   Запускайте код ячеек без изменений и дополнительных ячеек. Ошибка сети,
   пропуск или ошибка расчёта останавливают прогон. Годовой профиль вне допуска.
4. После остановки ядра и родительского процесса откройте результат новым
   процессом. Сверьте счётчики, хеши, события источников и изображения.
   Удалите только выделенный runtime, затем проверьте сохранность входов,
   БД и результатов. Откройте каждый PNG галереи отдельно и проверьте подписи,
   шкалы, прогрев и младшие таймфреймы. Автоматический контроль PNG и каталога
   дополняет независимый визуальный просмотр.
5. Опубликуйте выводы из одного из двух прогонов для каждого notebook.
   SHA исполнения берётся из фактической подготовки и остаётся прежним при
   коммите выводов. Этот SHA должен быть предком проверяемого HEAD.

Пример команд внешнего драйвера TASK-060. `DRIVER` указывает на `runner.py` из
ролевых доказательств, `BUNDLE` на новый внешний каталог, `SOURCE_SHA` на
зафиксированный составной кандидат. Операции установки и выполнения
происходят в процессе драйвера. Внешнему драйверу на испытательной машине
доступен Linux `/proc` для фиксации процесса ядра.

```sh
python3 -B "$DRIVER" --repo "$PWD" --case "$BUNDLE/small-wheel" \
  --commit "$SOURCE_SHA" --profile small --notebook smoke-bounded.ipynb --mode wheel
python3 -B "$DRIVER" --repo "$PWD" --case "$BUNDLE/small-editable" \
  --commit "$SOURCE_SHA" --profile small --notebook smoke-bounded.ipynb --mode editable

for notebook in examples examples_show benchmarks; do
  for mode in wheel editable; do
    python3 -B "$DRIVER" --repo "$PWD" --case "$BUNDLE/$notebook-$mode" \
      --commit "$SOURCE_SHA" --profile default --notebook "$notebook.ipynb" --mode "$mode" || exit
  done
done
python3 -B "$DRIVER" compose "$BUNDLE" \
  "$BUNDLE/examples-wheel" "$BUNDLE/examples-editable" \
  "$BUNDLE/examples_show-wheel" "$BUNDLE/examples_show-editable" \
  "$BUNDLE/benchmarks-wheel" "$BUNDLE/benchmarks-editable"
```

Команда приёмочного read-only verifier выполняется из корня репозитория.

```sh
python3 -B tools/notebooks/standalone_check.py verify \
  --evidence /home/t3agent/task-contracts/live-trading-indicators/evidence/TASK-060-standalone \
  --require-current-source
```

Код 0 означает, что все шесть записей проходят проверку с текущим HEAD. Она
читает только локальные файлы и Git-объекты, не импортирует проверяемый пакет и
не запускает установку или kernel. Время сети и расчёта фиксируется при сборе.
Доказательства происходят из доверенного независимого запуска. Хеши связывают
его артефакты и позволяют обнаружить их подмену. Файлы evidence сами по себе
не служат подписью источника или аттестацией модели.

## Формат evidence v1

Корневой `manifest.json` содержит `schemaVersion: 1`, `taskId: "TASK-060"`,
`contractSha256` согласованного JSON, `executedModel: null` для исполнения без
независимой аттестации и `runs` с шестью уникальными парами notebook и способа
установки. Поле `case` задаёт отдельный каталог относительно bundle.
В остальных ссылках `{"path":"relative/file","sha256":"…"}` путь относителен
к case. Сохраняйте журналы и файлы venv, необходимые для read-only сверки
метаданных, пакета и интерпретатора.

| Поле записи | Содержимое |
| --- | --- |
| `notebook`, `mode`, `profile`, `extras` | Имя файла, `wheel` или `editable`, `default`, список из таблицы |
| `sourceCommit`, `sourceTree` | Полные Git SHA фактического исполнения |
| `input`, `output` | Точный входной Git blob и результат после выполнения всех ячеек |
| `codeSha256`, `outputsSha256` | Хеши JSON-массивов исходников и выводов code cells. JSON кодируется UTF-8 с отсортированными ключами, без пробелов-разделителей. Текстовые поля notebook из списка строк объединяются |
| `setup`, `driver` | Исходная идентификация случая, каталоги и окружение, точные байты внешнего драйвера |
| `install`, `wheel` | Ссылки на команду, pip report и собранный wheel. Для editable поля `wheel` нет |
| `probe` | Команда и результат внешнего probe, включая путь и SHA интерпретатора, версии, каталог, проверки импорта, `direct_url.json`, хеш метаданных и файлы пакета |
| `execution` | `parent` и `kernel` с буквальными argv/env/cwd, PID, временем UTC и статусами выхода |
| `readback` | `command` и `result`, PID отдельного процесса, хеши notebook/code/outputs, execution counts, errors, события источников и хеши PNG |
| `data` | Пути и SHA-256 всех сохранённых файлов под `cwd/` и `data/`, кроме входного notebook |
| `receipt` | Связь со ссылками на артефакты, Git SHA, data inventory, временем завершения и признаками выхода обоих процессов и runtime cleanup |

Вывод `LTI_INPUT ` содержит JSON с `source`, `symbol`, `timeframe`, `rows`,
`firstUtc`, `lastUtc`, `file` и `sha256`. `file` указывает на сохранённые в
cwd CSV, ZIP или ограниченный NPZ benchmark. У галереи
`metadata.showcase.example` и теги `showcase-example`, `showcase:<name>`
связывают публичный вызов, строку `SHOWCASE ` и PNG одной ячейки. Readback
сохраняет эти PNG в `plots/<name>.png`. Сравнение Counter учитывает точную
кратность каждого имени из установленного каталога плюс `RangeBars`.

Дефекты проверяйте на копиях. Удалите строку матрицы, измените счётчик
ячейки, подставьте вывод или исходник другой редакции, подмените manifest,
digest, интерпретатор или Git commit. В каждом случае ожидается ненулевой
статус. Базовый отрицательный сценарий запускает старую галерею отдельно
от checkout и фиксирует ошибку её импорта `tools.examples.render`.
