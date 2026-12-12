"""Published Python support and resolved tox behavior, without running a matrix.

Wheel builds use disposable copies and the installed build backend; subprocesses
cannot download dependencies. These checks do not certify five full suite runs.
"""

import configparser
from email.parser import BytesParser
from email.policy import default
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENVIRONMENTS = ("py311", "py312", "py313", "py314", "py315")
VERSIONS = {"3.11", "3.12", "3.13", "3.14", "3.15"}
NO_NETWORK = '''
import sys

def guard(event, args):
    # platform.uname() uses a local hostname lookup on Windows.
    if event.startswith('socket.') and event not in {'socket.__new__', 'socket.gethostname'}:
        raise AssertionError('network forbidden in Python matrix contract: ' + event)

sys.addaudithook(guard)
'''


@pytest.fixture(scope="module")
def invoke(tmp_path_factory):
    bootstrap = tmp_path_factory.mktemp("matrix-subprocess-bootstrap")
    (bootstrap / "sitecustomize.py").write_text(NO_NETWORK, encoding="utf-8")
    env = os.environ.copy()
    for key in tuple(env):
        if key.startswith(("PYTHON", "PYTEST", "TOX_")):
            env.pop(key)
    env.update(PYTHONPATH=str(bootstrap), PYTHONDONTWRITEBYTECODE="1",
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PIP_NO_INDEX="1", UV_OFFLINE="1",
               TOX_USER_CONFIG_FILE=os.devnull, VIRTUALENV_NO_PERIODIC_UPDATE="1")

    def run(argv, cwd):
        result = subprocess.run([sys.executable, *map(str, argv)], cwd=cwd, env=env,
                                capture_output=True, text=True, timeout=90)
        # Persist diagnostics under pytest's temporary directory, never the repo.
        with (bootstrap / "invocations.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"argv": result.args, "cwd": str(cwd),
                                  "exit": result.returncode, "stdout": result.stdout,
                                  "stderr": result.stderr}) + "\n")
        return result

    return run


def succeeded(result):
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.fixture(scope="module")
def wheel_metadata(tmp_path_factory, invoke):
    project = tmp_path_factory.mktemp("matrix-wheel-build")
    # The real backend reads actual project metadata and packages. Build/egg-info
    # output stays in this copy; neither source tree nor installed package changes.
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, project / name)
    shutil.copytree(ROOT / "src", project / "src",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"))
    dist = project / "dist"
    dist.mkdir()
    result = invoke(["-c", "from setuptools.build_meta import build_wheel; "
                     "build_wheel('dist')"], project)
    succeeded(result)
    wheels = list(dist.glob("*.whl"))
    assert len(wheels) == 1, wheels
    with zipfile.ZipFile(wheels[0]) as archive:
        entries = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        assert len(entries) == 1, entries
        raw = archive.read(entries[0])
    (project / "METADATA").write_bytes(raw)
    return BytesParser(policy=default).parsebytes(raw)


def test_built_wheel_requires_python_has_exact_lower_bound_and_no_upper_bound(wheel_metadata):
    assert wheel_metadata.get_all("Requires-Python") == [">=3.11"]


def test_built_wheel_publishes_all_five_supported_python_versions(wheel_metadata):
    prefix = "Programming Language :: Python :: "
    versions = {c[len(prefix):] for c in wheel_metadata.get_all("Classifier", [])
                if c.startswith(prefix) and c[len(prefix):].startswith("3.")}
    assert versions == VERSIONS


@pytest.fixture(scope="module")
def tox_configuration(tmp_path_factory, invoke):
    work = tmp_path_factory.mktemp("matrix-tox-config")
    keys = ("env_list", "commands", "commands_post", "change_dir", "skip_missing_interpreters",
            "ignore_errors", "package", "extras")
    # Resolve substitutions and factor inheritance using tox, not an INI mirror.
    output = succeeded(invoke(["-m", "tox", "c", "--no-provision", "-c", ROOT / "tox.ini",
                               "--workdir", work, "--core", "-e", ",".join(ENVIRONMENTS),
                               "-k", *keys], ROOT))
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(output)
    return config, work


def test_tox_default_matrix_is_exactly_the_five_supported_versions(tox_configuration):
    config, _ = tox_configuration
    assert tuple(config["tox"]["env_list"].split()) == ENVIRONMENTS


def split_resolved_command(line):
    if sys.platform != "win32":
        return shlex.split(line)

    # Tox renders Windows paths with literal backslashes and double-quotes paths with spaces.
    lexer = shlex.shlex(line, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = lexer.escape = ""
    lexer.quotes = '"'
    return list(lexer)


def command_contract(section):
    lines = section["commands"].splitlines() + section["commands_post"].splitlines()
    commands = [split_resolved_command(line) for line in lines if line.strip()]
    assert len(commands) == 2, commands
    pytest_command, checker_command = commands
    assert pytest_command[:3] == ["python", "-m", "pytest"], commands
    # With no posargs, pytest must run its complete configured default suite.
    args = pytest_command[3:]
    reports = [arg.split("=", 1)[1] for arg in args if arg.startswith("--junitxml=")]
    assert len(reports) == 1, commands
    assert all(arg == "-q" or arg.startswith("--junitxml=") for arg in args), commands
    assert checker_command[:2] == ["python", "tools/testing/check_offline_run.py"], commands
    assert checker_command[2:] == reports, commands
    assert not section.getboolean("ignore_errors"), "tox must propagate pytest/checker failures"
    assert Path(section["change_dir"]) == ROOT, "default pytest must run from project root"
    assert section["package"] == "wheel"
    assert "test" in section["extras"].split()
    return Path(reports[0])


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_each_tox_environment_runs_default_pytest_then_its_strict_report(
        environment, tox_configuration):
    config, work = tox_configuration
    section = config[f"testenv:{environment}"]
    assert not section.getboolean("skip_missing_interpreters"), environment
    report = command_contract(section)
    assert report.is_relative_to(work / environment), (environment, report)
    # No two matrix environments may overwrite or reuse each other's evidence.
    others = [command_contract(config[f"testenv:{other}"]) for other in ENVIRONMENTS]
    assert len(set(others)) == len(ENVIRONMENTS)


def test_configured_report_checker_rejects_a_missing_report(tox_configuration, tmp_path, invoke):
    config, _ = tox_configuration
    assert (ROOT / "tools/testing/check_offline_run.py").is_file()
    for environment in ENVIRONMENTS:
        command_contract(config[f"testenv:{environment}"])
        missing = tmp_path / environment / "absent-report.xml"
        result = invoke([ROOT / "tools/testing/check_offline_run.py", missing], tmp_path)
        assert result.returncode != 0, (environment, result.stdout, result.stderr)
        assert not missing.exists()


def test_real_tox_fails_when_a_required_interpreter_is_missing(tmp_path, invoke):
    config = tmp_path / "tox.ini"
    shutil.copy2(ROOT / "tox.ini", config)
    # A nonexistent executable path triggers an unrelated discovery exception
    # in some tox versions. Use a valid, unavailable CPython micro-version.
    absent = "python3.11.999999"
    assert shutil.which(absent) is None
    # Keep the real missing-interpreter policy. Avoid package/dependency setup:
    # this bounded control tests interpreter discovery, never the full matrix.
    result = invoke(["-m", "tox", "run", "--no-provision", "-c", config,
                     "--workdir", tmp_path / "tox", "-e", "py311",
                     "-x", f"testenv:py311.base_python={absent}",
                     "-x", "testenv:py311.package=skip",
                     "-x", "testenv:py311.deps=", "-x", "testenv:py311.extras="], tmp_path)
    assert result.returncode != 0, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert absent in output
    assert "internal error" not in output.lower(), output
    assert "skipped because" not in output.lower(), output
    assert "could not find python interpreter" in output.lower(), output
