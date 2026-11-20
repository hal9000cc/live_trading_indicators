# Окружение разработки

Поддерживаемая матрица — CPython 3.11–3.15. Создайте отдельный venv выбранным
интерпретатором; установка зависимостей может требовать доступ к package index:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install '.[test]'
```

Extra `test` объявляет pytest, tox, setuptools/wheel для автономной проверки
собранного wheel и используемые тестами CCXT, pandas, matplotlib. Основные зависимости (включая Numba и его NumPy/llvmlite) ставятся
обычным resolver с учётом версии Python. .NET, stock-indicators и pythonnet
не нужны и не должны присутствовать в среде итоговой автономной проверки.
Личные кэши котировок и конфигурация не нужны.

Из корня checkout:

```sh
pytest_status=0
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q --junitxml=.pytest_cache/offline-report.xml || pytest_status=$?
report_status=0
python tools/testing/check_offline_run.py .pytest_cache/offline-report.xml || report_status=$?
test "$pytest_status" -eq 0 && test "$report_status" -eq 0
python -m tox
```

На Windows задайте `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` средствами используемой
оболочки. `python -m pytest` гарантирует тот же интерпретатор, что и venv.
Pytest добавляет `src` и `tests` текущего checkout в import path; проверяется
локальный исходный код. Не добавляйте другой checkout в `PYTHONPATH`.

Tox находит `py311, py312, py313, py314, py315` стандартным discovery.
Персональных `basepython`/`DOTNET_ROOT` нет; `skip_missing_interpreters=false`:
отсутствующая версия означает ошибку, а не успешный пропуск. Установите нужные
версии отдельно и при необходимости передайте tox `--discover PATH`.
Нельзя называть невыполненные версии проверенными. Tox собирает wheel,
устанавливает extra `test`, выполняет полный default pytest и checker в каждой
среде. Checker задан в `commands_post`: он выполняется и после красного pytest;
ошибка pytest сохраняется, успешный checker её не отменяет. Его XML находится в `envtmpdir` соответствующей среды.

F3 связывает root JUnit с соседним `REPORT.xml.producer.json` и внешним каталогом
сырых H140/R8 artifacts. Сохраняйте их вместе; один XML не доказывает выполнение.
H140 маршрутизируются по исходным ID через pinned source context, R8 проверяют
фактический HEAD; одна collection не запускает эти payload. Малый профиль и
правила readback/cleanup — в [final-validation.md](testing/final-validation.md#f3-producer-в-исходном-контексте-и-runtime-текущего-head).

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

## Linux: установка без готовых wheel

Если resolver не находит wheel для выбранной версии Python/платформы,
нужны compiler toolchain (C/C++, make), заголовки Python выбранной версии и
`pkg-config`. Для cffi обязательны заголовки и библиотека libffi (`libffi-dev`
на Debian/Ubuntu, `libffi-devel` на Fedora). Например, администратор Linux
может подготовить `build-essential pkg-config libffi-dev python3-dev`;
системный `python3-dev` подходит только при совпадении версии Python.
Другие native-зависимости могут требовать собственный toolchain: llvmlite —
совместимый LLVM, matplotlib — зависимости, указанные его build backend.
Сохраните версии compiler, Python, pip, полный install log и список пакетов;
не объявляйте неудавшуюся сборку успешной проверкой runtime.

Воспроизводимая последовательность для каждого установленного Python
(заменить `python3.15` и путь venv выбранной версией):

```sh
python3.15 -m venv /tmp/lti-py315
export PATH="/tmp/lti-py315/bin:$PATH"
python -m pip install --upgrade pip
python -m pip wheel --wheel-dir /tmp/lti-wheels '.[test]'
python -m pip install --find-links /tmp/lti-wheels '.[test]'
python -m pip check
python -c 'import sys, pytest, tox, numba; print(sys.executable, sys.prefix, pytest.__file__, tox.__file__, numba.__version__)'
command -v python
```

В PATH должен находиться **настоящий каталог venv/bin**. Ссылка на python
из другого каталога может потерять venv/site-packages. Перед полной матрицей
проверьте `sys.prefix`, импорты и малый процессный профиль через тот же launcher,
PATH и внешнюю блокировку сети; повторите профиль после изменения пути запуска.
Загрузки разрешены только на стадии установки. Для повторяемости сохраните
wheelhouse и `python -m pip freeze --all`, используйте их в новой среде.
Для локально извлечённой libffi задайте `PKG_CONFIG_PATH`, `CFLAGS` и `LDFLAGS`
на стадии сборки согласно её префиксу; персональные пути не вносятся в tox.

Проверяйте **собранный** wheel, а не только исходный TOML:

```sh
python -m pip wheel --no-deps --wheel-dir /tmp/lti-dist .
python - <<'PYMETADATA'
from configparser import ConfigParser
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile
config = ConfigParser()
config.read('tox.ini')
envs = [value.strip() for value in config['tox']['envlist'].split(',')]
assert envs == ['py311', 'py312', 'py313', 'py314', 'py315']
wheel, = Path('/tmp/lti-dist').glob('live_trading_indicators-*.whl')
with ZipFile(wheel) as archive:
    name, = [name for name in archive.namelist() if name.endswith('.dist-info/METADATA')]
    metadata = BytesParser().parsebytes(archive.read(name))
assert metadata['Requires-Python'] == '>=3.11'
prefix = 'Programming Language :: Python :: 3.'
versions = {value for value in metadata.get_all('Classifier', []) if value.startswith(prefix)}
assert versions == {prefix + version for version in ['11', '12', '13', '14', '15']}
print(wheel, metadata['Requires-Python'], sorted(versions))
PYMETADATA
```

Используйте новый пустой wheel-dir для каждого кандидата, чтобы старый wheel
не подменил проверяемый артефакт. Это проверяет декларации; полноценная
поддержка требует исполнения обязательного набора в каждой среде.
