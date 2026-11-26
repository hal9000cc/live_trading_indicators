"""Historical Git metadata must remain true while replay binds identical sources."""
from copy import deepcopy
import subprocess

import pytest

from tape import digest
from verify_full import ROOT, assert_replay_metadata


def metadata(head):
    def git(suffix):
        return subprocess.check_output(["git", "rev-parse", head + suffix], cwd=ROOT,
                                       text=True).strip()
    return {"profile": "full", "snapshotSha256": "a" * 64, "sourceIdentity": {
        "headAtExecution": head, "baseTreeAtExecution": git("^{tree}"),
        "libraryTreeAtExecution": git(":src/live_trading_indicators"),
        "libraryDiffSha256": digest(b""),
        "files": {str(p.relative_to(ROOT)): digest(p.read_bytes())
                  for p in sorted((ROOT / "tools/examples").glob("*.py"))}}}


def test_replay_accepts_true_distinct_git_history_with_identical_executed_sources():
    current = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    assert_replay_metadata(metadata("b58385145a50e40c1a7ee97e9abab4612db1447b"), metadata(current))


@pytest.mark.parametrize("field", ["baseTreeAtExecution", "files", "libraryDiffSha256"])
def test_replay_rejects_falsified_execution_source_identity(field):
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    original = metadata(head)
    forged = deepcopy(original)
    forged["sourceIdentity"][field] = {} if field == "files" else "0" * 64
    with pytest.raises(AssertionError):
        assert_replay_metadata(original, forged)
