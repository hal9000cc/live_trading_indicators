"""Negative controls corrupt returned copies after the real source/cache calculation."""

import numpy as np
import pytest

import test_indicator_ranges as ranges


@pytest.mark.parametrize("mutation,state", [
    ("none", 1), ("lost_confirmed_row", 1), ("shift_time", 1), ("shift_time", 2), ("short_field", 1)])
def test_rsi_update_range_controls(clock, local_source, pools, mutation, state):
    case = next(case for case in ranges.CASES
                if case["legacy"] == "tests/test_RSI.py::test_rsi1@34" and case["variant"] == 5)
    observations = []

    class OutputProxy:
        def __init__(self, pool):
            self.pool = pool

        def __getattr__(self, name):
            target = getattr(self.pool, name)
            if name != "RSI":
                return target

            def read(*args, **kwargs):
                actual = target(*args, **kwargs)
                if self.pool.source_data.online_source.state != state:
                    return actual
                changed = actual.copy()
                if mutation == "lost_confirmed_row":
                    changed = changed[1:]
                    assert len(actual) == 720 and len(changed) == 719
                    assert actual.time[0] == np.datetime64("2025-01-08T00:00", "ms")
                elif mutation == "shift_time":
                    changed.data["time"] = changed.time + np.timedelta64(1, "m")
                elif mutation == "short_field":
                    changed.data["rsi"] = changed.rsi[:-1]
                observations.append((len(actual), len(changed)))
                return changed

            return read

    def run():
        ranges.test_legacy_indicator_range(clock, local_source,
                                          lambda *a, **kw: OutputProxy(pools(*a, **kw)),
                                          case, "um/btcusdt", "5m")

    if mutation == "none":
        run()
    else:
        with pytest.raises(AssertionError, match="field=rsi" if mutation == "short_field" else "field=time"):
            run()
    assert len(observations) == 1
