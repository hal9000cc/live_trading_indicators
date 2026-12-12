"""Disposable Git repositories assembled from explicit bytes in test temporary paths.

These fixtures are throwaway test inputs, never an agent's working checkout. All
content is supplied by the caller as explicit strings/bytes, so no private or
historical Git object has to exist anywhere for the repository to build. Git
configuration and optional hooks are isolated per invocation.
"""

import os
import subprocess
from pathlib import Path

FIXTURE_IDENTITY = ("-c", "user.name=Test Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=" + os.devnull)


def _environment(repo):
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    # Older Git also needs isolated home paths to avoid reading the user's config.
    config_home = str(Path(repo).resolve() / ".git" / "fixture-home")
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0",
                       HOME=config_home, XDG_CONFIG_HOME=config_home)
    return environment


def git(repo, *arguments, input_bytes=None):
    """Run one fixture-local Git command and return trimmed stdout."""
    result = subprocess.run(["git", *FIXTURE_IDENTITY, "-C", str(repo), *map(str, arguments)],
                            input=input_bytes, capture_output=True, env=_environment(repo), check=False)
    if result.returncode != 0:
        raise RuntimeError(f"fixture git {arguments!r} failed: "
                           f"{result.stderr.decode(errors='replace')}")
    return result.stdout.decode(errors="replace").strip()


def _write(repo, files):
    for relative, data in files.items():
        path = Path(repo) / relative
        if path.is_symlink() or not path.resolve().is_relative_to(Path(repo).resolve()):
            raise ValueError(f"fixture path escapes repository: {relative}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)


def create_repo(path, files, message="disposable fixture snapshot"):
    """Initialize a repository at ``path``, commit ``files`` and return the HEAD SHA."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=False)
    git(path, "init", "--quiet", "--template=")
    git(path, "symbolic-ref", "HEAD", "refs/heads/main")
    write_files(path, files)
    git(path, "add", "-A")
    git(path, "commit", "--quiet", "-m", message)
    return git(path, "rev-parse", "HEAD")


def add_commit(repo, files, message="disposable fixture change", remove=()):
    """Apply, remove, stage and commit explicit changes; return the new HEAD SHA."""
    repo = Path(repo)
    for relative in remove:
        (repo / relative).unlink()
    write_files(repo, files)
    return commit_all(repo, message)


def write_files(repo, files):
    """Write explicit bytes into the working tree without staging or committing."""
    _write(repo, files)


def commit_all(repo, message="disposable fixture change"):
    """Stage the current working tree and commit it; return the new HEAD SHA."""
    git(repo, "add", "-A")
    if git(repo, "status", "--porcelain") == "":
        return git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--quiet", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def head(repo):
    return git(repo, "rev-parse", "HEAD")
