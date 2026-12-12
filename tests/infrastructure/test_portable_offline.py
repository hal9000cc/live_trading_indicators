"""Portability controls on disposable checkouts that contain no private history.

Every checkout below is a temporary fixture built from the current committed
tree with ``git archive`` plus a fresh ``git init``; it never shares objects
with the development repository, copies ``.git``, uses alternates, or fetches.
Nested runs block network sockets and network git transports (audit sentinel
plus a file-only protocol allowlist); local disposable fixture operations stay
possible. These tests prove the ordinary pytest path is self-contained; the
fresh-clone acceptance gate of the published composition remains a separate
root-level procedure.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[2]
# Captured before nested runs replace HOME with a disposable directory.
_ORIGINAL_HOME = str(Path.home())
# The historical foreign runtime commit used by the retired private dependency.
LOCAL_ONLY_2CAA = "2caa056e8ef3f6f29504c6ee40a6bd66f18d908e"
SHA40 = re.compile(r"\b[0-9a-f]{40}\b")
ORDINARY_PATHS = ("conftest.py", "tools/testing", "tools/testdata", "tests/testdata",
                  "tests/source_contexts", "tests/support", "tests/infrastructure")
SELF = Path(__file__).name
# Guards any nested interpreter against entering a real socket or git transport.
TRANSPORT_SENTINEL = '''
import builtins
import os
import pathlib
import shlex
import sys

class TransportReached(RuntimeError):
    pass

builtins.TransportReached = TransportReached

def _block_socket(event, args):
    # platform.uname() uses a local hostname lookup on Windows.
    if event.startswith("socket.") and event not in {"socket.__new__", "socket.gethostname"}:
        raise TransportReached("TRANSPORT_SENTINEL(socket): " + event)

_personal = pathlib.Path(os.environ.get("LTI_ORIGINAL_HOME", str(pathlib.Path.home()))) / ".lti"

def _block_personal_cache(event, args):
    if event == "open" or event in {"os.listdir", "os.scandir", "os.mkdir"}:
        for value in args:
            if isinstance(value, (str, bytes, os.PathLike)):
                try:
                    resolved = pathlib.Path(os.fsdecode(value)).absolute()
                except (TypeError, ValueError):
                    continue
                if resolved == _personal or _personal in resolved.parents:
                    raise TransportReached("TRANSPORT_SENTINEL(personal-cache): " + str(resolved))

def _block_git_subtransport(event, args):
    if event == "subprocess.Popen":
        command = args[1]
        if isinstance(command, (list, tuple)):
            words = [str(word) for word in command]
        else:
            lexer = shlex.shlex(str(command), posix=True)
            lexer.whitespace_split = True
            lexer.commenters = ""
            if os.name == "nt":
                lexer.escape = ""
                lexer.quotes = '"'
            words = list(lexer)
        if words and pathlib.Path(words[0]).name.lower() in {"git", "git.exe"}:
            rest = words[1:]
            # Network transport is always forbidden; local disposable clones of
            # fixture repositories stay allowed, cloned URL remotes are not.
            if any(word in {"fetch", "pull", "push"} for word in rest) or any(
                    word.startswith(("http://", "https://", "git://", "ssh://", "ftps://")) for word in rest):
                raise TransportReached("TRANSPORT_SENTINEL(git): " + " ".join(words))

sys.addaudithook(_block_socket)
sys.addaudithook(_block_personal_cache)
sys.addaudithook(_block_git_subtransport)
'''


def git_output(*arguments):
    return subprocess.run(["git", "-C", str(ROOT), *arguments], capture_output=True, text=True)


def ordinary_source_files():
    files = []
    for relative in ORDINARY_PATHS:
        base = ROOT / relative
        candidates = [base] if base.is_file() else sorted(base.rglob("*"))
        for path in candidates:
            if not path.is_file() or path.name == SELF or "__pycache__" in path.parts:
                continue
            if path.suffix not in {".py", ".json"}:
                continue
            files.append(path)
    assert files, "no ordinary sources found"
    return files


def test_ordinary_paths_do_not_reference_local_only_commits():
    """Every pinned 40-hex commit in the ordinary path must be reachable from HEAD.

    Unknown 40-hex values (pure synthetic placeholders that exist nowhere) are
    tolerated because they cannot resolve to any object; any commit that exists
    in this development repository but is not an ancestor of HEAD is private
    history and must not appear in the ordinary pytest path at all.
    """
    offenders = []
    for path in ordinary_source_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for line, row in enumerate(text.splitlines(), start=1):
            for token in SHA40.findall(row):
                if token == "0" * 40:
                    continue
                exists = git_output("cat-file", "-e", token + "^{commit}")
                if exists.returncode != 0:
                    continue  # resolvable nowhere: a synthetic dummy value
                ancestor = git_output("merge-base", "--is-ancestor", token, "HEAD")
                if ancestor.returncode != 0:
                    offenders.append(f"{path.relative_to(ROOT)}:{line}: {token}")
    assert not offenders, "local-only commit references in the ordinary path:\n" + "\n".join(offenders)
    assert all(LOCAL_ONLY_2CAA not in path.read_text(encoding="utf-8", errors="replace")
               for path in ordinary_source_files() if path.name != SELF)


def export_historyless_checkout(directory):
    """Current committed tree in a fresh disposable repository with no private objects."""
    checkout = directory / "checkout"
    checkout.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", "HEAD"], capture_output=True, check=True)
    tar = subprocess.run(["tar", "-x", "-f", "-", "-C", str(checkout)], input=archive.stdout, check=True)
    assert tar.returncode == 0
    git_env = os.environ.copy()
    git_env.update(GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1",
                   HOME=str(directory / "githome"))
    (directory / "githome").mkdir(exist_ok=True)
    for argv in (["init", "-q"], ["config", "--local", "core.longpaths", "true"], ["add", "-A"],
                 ["-c", "user.name=Portable Fixture", "-c", "user.email=fixture@example.invalid",
                  "commit", "-q", "-m", "synthetic portable fixture history"]):
        result = subprocess.run(["git", *argv], cwd=checkout, env=git_env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    missing = subprocess.run(["git", "-C", str(checkout), "cat-file", "-e", LOCAL_ONLY_2CAA + "^{commit}"],
                             capture_output=True)
    assert missing.returncode != 0, "the disposable fixture must not contain the private commit"
    return checkout


def isolated_env(checkout, directory, *, guard=False):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PYTHON", "PYTEST", "GIT_", "LTI_", "NUMBA_", "MPL", "XDG_"))}
    pythonpath = [str(checkout), str(checkout / "src"), str(checkout / "tests")]
    if guard:
        site = directory / "site-guard"
        site.mkdir(exist_ok=True)
        (site / "sitecustomize.py").write_text(TRANSPORT_SENTINEL, encoding="utf-8")
        pythonpath.insert(0, str(site))
    env.update(PYTHONPATH=os.pathsep.join(pythonpath), PYTHONDONTWRITEBYTECODE="1",
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", MPLBACKEND="Agg",
               # the fixture checkout has no remotes at all; this only guards
               # against accidental network transports while local fixtures work
               GIT_ALLOW_PROTOCOL="file", LTI_ORIGINAL_HOME=_ORIGINAL_HOME,
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    for key in ("TMPDIR", "NUMBA_CACHE_DIR", "MPLCONFIGDIR", "XDG_CACHE_HOME",
                "XDG_CONFIG_HOME", "XDG_DATA_HOME", "HOME"):
        location = directory / key
        location.mkdir(parents=True, exist_ok=True)
        env[key] = str(location)
    return env


def run_nested(checkout, directory, argv, *, label, guard=True, timeout=600):
    result = subprocess.run(argv, cwd=checkout, env=isolated_env(checkout, directory, guard=guard),
                            capture_output=True, text=True, timeout=timeout)
    (directory / f"{label}.stdout").write_text(result.stdout, encoding="utf-8")
    (directory / f"{label}.stderr").write_text(result.stderr, encoding="utf-8")
    (directory / f"{label}.process.json").write_text(json.dumps(
        {"argv": argv, "cwd": str(checkout), "exit": result.returncode}, indent=2), encoding="utf-8")
    return result


def test_bounded_ordinary_groups_pass_without_private_history(tmp_path):
    """Real focused pytest in a checkout that physically lacks private objects."""
    checkout = export_historyless_checkout(tmp_path)
    report = tmp_path / "portable.xml"
    result = run_nested(checkout, tmp_path,
                        [sys.executable, "-B", "-m", "pytest",
                         "tests/testdata/test_schema.py", "tests/testdata/test_inventory.py",
                         "tests/testdata/test_import.py",
                         "-q", "-p", "no:cacheprovider", "--junitxml=" + str(report)],
                        label="bounded-portable")
    assert result.returncode == 0, (
        f"exit={result.returncode}\nstdout:\n{result.stdout[-6000:]}\nstderr:\n{result.stderr[-6000:]}")
    assert "TRANSPORT_SENTINEL" not in result.stdout + result.stderr, \
        "the nested run reached the network or the personal cache"
    assert report.is_file()
    cases = list(ET.parse(report).getroot().iter("testcase"))
    assert len(cases) >= 60, f"expected the three focused files to contribute their cases, got {len(cases)}"
    assert not list(tmp_path.rglob("*.producer.json")), "a sidecar appeared in the portable run"


def test_ordinary_run_does_not_require_producer_nodes_manifest(tmp_path):
    """Deleting the historical manifest cannot break the ordinary pytest path."""
    checkout = export_historyless_checkout(tmp_path)
    manifest = checkout / "tests/source_contexts/producer_nodes.json"
    manifest.unlink()
    result = run_nested(checkout, tmp_path,
                        [sys.executable, "-B", "-m", "pytest", "tests/testdata/test_schema.py",
                         "tests/testdata/test_inventory.py", "-q", "-p", "no:cacheprovider"],
                        label="no-manifest")
    assert result.returncode == 0, (
        f"exit={result.returncode}\nstdout:\n{result.stdout[-6000:]}\nstderr:\n{result.stderr[-6000:]}")


def test_checker_collection_works_without_private_history(tmp_path):
    """collect_inventory stays inert and git-object-free in a historyless checkout."""
    checkout = export_historyless_checkout(tmp_path)
    driver = (
        "import json,sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, " + repr(str(checkout)) + ")\n"
        "from tools.testing.check_offline_run import collect_inventory\n"
        "rows = collect_inventory(Path(" + repr(str(checkout)) + "))\n"
        "Path(sys.argv[1]).write_text(json.dumps(rows))\n")
    result = run_nested(checkout, tmp_path, [sys.executable, "-B", "-c", driver,
                                             str(tmp_path / "inventory.json")],
                        label="checker-collect-historyless")
    assert result.returncode == 0, (
        f"exit={result.returncode}\nstdout:\n{result.stdout[-6000:]}\nstderr:\n{result.stderr[-6000:]}")
    rows = json.loads((tmp_path / "inventory.json").read_text(encoding="utf-8"))
    assert rows and len({row["nodeid"] for row in rows}) == len(rows)


def test_explicit_replay_cli_refuses_without_declared_history(tmp_path):
    """The maintainer replay entry point must fail loudly, never fetch or fake."""
    script = ROOT / "tests/source_contexts/run_contexts.py"
    if not script.is_file():
        pytest.fail("the explicit maintainer replay entry point must stay available "
                    "at tests/source_contexts/run_contexts.py (see the agreed contract)")
    checkout = export_historyless_checkout(tmp_path)
    result = run_nested(checkout, tmp_path,
                        [sys.executable, "-B", "tests/source_contexts/run_contexts.py",
                         "--runtime-ref", "HEAD"],
                        label="explicit-replay", timeout=300)
    assert result.returncode != 0, result.stdout + result.stderr
    combined = result.stdout + result.stderr
    assert "TRANSPORT_SENTINEL" not in combined, "the refused replay attempted real network transport"
    missing = subprocess.run(["git", "-C", str(checkout), "cat-file", "-e", LOCAL_ONLY_2CAA + "^{commit}"],
                             capture_output=True)
    assert missing.returncode != 0, "the refused run must not have materialized private objects"
