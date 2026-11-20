# Окружение разработки

Поддерживаемая матрица — CPython 3.9–3.14. Создайте отдельный venv выбранным
интерпретатором; установка зависимостей может требовать доступ к package index:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install '.[test]'
```

Extra `test` объявляет pytest, tox и используемые тестами CCXT, pandas,
matplotlib. Основные зависимости (включая Numba и его NumPy/llvmlite) ставятся
обычным resolver с учётом версии Python. .NET, stock-indicators и pythonnet
не нужны и не должны присутствовать в среде итоговой автономной проверки.
Личные кэши котировок и конфигурация не нужны.

Из корня checkout:

```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q --junitxml=.pytest_cache/offline-report.xml
python tools/testing/check_offline_run.py .pytest_cache/offline-report.xml
python -m tox
```

На Windows задайте `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` средствами используемой
оболочки. `python -m pytest` гарантирует тот же интерпретатор, что и venv.
Pytest добавляет `src` и `tests` текущего checkout в import path; проверяется
локальный исходный код. Не добавляйте другой checkout в `PYTHONPATH`.

Tox находит `py39, py310, py311, py312, py313, py314` стандартным discovery.
Персональных `basepython`/`DOTNET_ROOT` нет; `skip_missing_interpreters=false`:
отсутствующая версия означает ошибку, а не успешный пропуск. Установите нужные
версии отдельно и при необходимости передайте tox `--discover PATH`.
Нельзя называть невыполненные версии проверенными. Tox собирает wheel,
устанавливает extra `test`, выполняет полный default pytest и checker в каждой
среде. Его XML находится в `envtmpdir` соответствующей среды.

Default исключает только явно маркированный `benchmark`. Настоящие network
тесты без `--run-network` пропускаются до fixture setup; checker распознаёт
это по фактической collection и точной причине. `slow`/`live` не исключаются
и не разрешают сеть. Переданный tox `posargs` может сузить pytest для диагностики,
но checker затем отклонит неполный XML.

Изоляция, её границы и fixtures описаны в
[test-environment.md](testing/test-environment.md). Полный протокол, малый
сквозной профиль перед широким запуском и отложенная TASK-024 — в
[final-validation.md](testing/final-validation.md). Реальные биржи относятся
к отдельному [предрелизному gate](testing/network-tests.md); установка пакетов
не является таким запуском и не подтверждает выпуск.
