"""The full market gate cannot be satisfied by the controlled tape."""
import pytest

from tape import digest, write_snapshot
from verify_full import check_market


@pytest.mark.parametrize("altered", [False, True], ids=["synthetic", "digest-mismatch"])
def test_market_gate_rejects_unqualified_snapshot(tmp_path, altered):
    snapshot = tmp_path / "snapshot.json"
    write_snapshot(snapshot)
    acquisition_sha = digest(snapshot.read_bytes())
    if altered:
        snapshot.write_bytes(snapshot.read_bytes() + b"\n")
    failure = "acquisition digest differs" if altered else "requires real market provenance"
    with pytest.raises(AssertionError, match=failure):
        check_market(snapshot, acquisition_sha)
