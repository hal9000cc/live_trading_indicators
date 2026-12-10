"""Historical Git metadata must remain true while replay binds identical sources.

The identities below are disposable commits assembled from explicit bytes in a test
temporary path, so no machine Git history, private object or later checkout state can
decide this contract. The verifier still performs real Git lookups and strict checks;
only its repository root is redirected to the fixture.
"""
from copy import deepcopy
import subprocess

import pytest

import verify_full
from support import git_fixtures
from tape import digest
from verify_full import ROOT, assert_replay_metadata


LIBRARY_FILES = {"src/live_trading_indicators/__init__.py": "__version__ = '2.0.0'\n",
                 "src/live_trading_indicators/library.py": "ADJUST = 0\n"}
LAUNCHER_FILES = {"tools/examples/__init__.py": "",
                  "tools/examples/showcase.py": "LAUNCH_VARIANT = 'shared'\n"}


@pytest.fixture
def showcase_repo(tmp_path, monkeypatch):
    """Two real commits: identical library and launcher trees, distinct root trees."""
    repo = tmp_path / "replay-repo"
    first = git_fixtures.create_repo(repo, LIBRARY_FILES | LAUNCHER_FILES | {"README.md": "replay fixture\n"},
                                     message="shared library snapshot")
    second = git_fixtures.add_commit(repo, {"notes/attempt.txt": "second execution root\n"},
                                     message="identical sources, distinct root tree")
    monkeypatch.setattr(verify_full, "ROOT", repo)
    return repo, first, second


def metadata(repo, head):
    def git(suffix):
        return git_fixtures.git(repo, "rev-parse", head + suffix)
    return {"profile": "full", "snapshotSha256": "a" * 64, "sourceIdentity": {
        "headAtExecution": head, "baseTreeAtExecution": git("^{tree}"),
        "libraryTreeAtExecution": git(":src/live_trading_indicators"),
        "libraryDiffSha256": digest(b""),
        "files": {str(p.relative_to(repo)): digest(p.read_bytes())
                  for p in sorted((repo / "tools/examples").glob("*.py"))}}}


def test_replay_accepts_true_distinct_git_history_with_identical_executed_sources(showcase_repo):
    repo, first, second = showcase_repo
    assert first != second
    saved, replay = metadata(repo, first), metadata(repo, second)
    identity_saved, identity_replay = saved["sourceIdentity"], replay["sourceIdentity"]
    assert identity_saved["baseTreeAtExecution"] != identity_replay["baseTreeAtExecution"]
    assert identity_saved["libraryTreeAtExecution"] == identity_replay["libraryTreeAtExecution"]
    assert_replay_metadata(saved, replay)


def test_fixture_history_is_independent_of_the_machine_repository(showcase_repo):
    repo, first, second = showcase_repo
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip() == second
    for head in (first, second):
        probe = subprocess.run(["git", "cat-file", "-t", head], cwd=ROOT,
                               capture_output=True, check=False)
        assert probe.returncode != 0, f"fixture commit {head} resolves in the checkout repository"


@pytest.mark.parametrize("field", ["baseTreeAtExecution", "files", "libraryDiffSha256"])
def test_replay_rejects_falsified_execution_source_identity(showcase_repo, field):
    repo, _first, second = showcase_repo
    original = metadata(repo, second)
    forged = deepcopy(original)
    forged["sourceIdentity"][field] = {} if field == "files" else "0" * 64
    with pytest.raises(AssertionError):
        assert_replay_metadata(original, forged)


@pytest.mark.parametrize("forged_execution", ["saved", "replay"])
def test_replay_rejects_git_tree_in_place_of_execution_commit(showcase_repo, forged_execution):
    repo, _first, second = showcase_repo
    original = metadata(repo, second)
    forged = deepcopy(original)
    tree = forged["sourceIdentity"]["baseTreeAtExecution"]
    assert git_fixtures.git(repo, "cat-file", "-t", tree) == "tree"
    forged["sourceIdentity"]["headAtExecution"] = tree
    saved, replay = (forged, original) if forged_execution == "saved" else (original, forged)
    with pytest.raises(AssertionError, match="execution HEAD must be a commit"):
        assert_replay_metadata(saved, replay)


@pytest.mark.parametrize("execution", ["saved", "replay"])
def test_replay_rejects_a_commit_whose_library_tree_changed(showcase_repo, execution):
    repo, first, _second = showcase_repo
    changed = git_fixtures.add_commit(repo, {"src/live_trading_indicators/library.py": "ADJUST = 1\n"},
                                      message="library bytes changed after both executions")
    moved, stable = metadata(repo, changed), metadata(repo, first)
    saved, replay = (moved, stable) if execution == "saved" else (stable, moved)
    with pytest.raises(AssertionError, match="recorded execution Git identity differs"):
        assert_replay_metadata(saved, replay)
