"""Compatibility oracle captured on b4d1b38 via module and public result reads."""
from importlib import import_module
import json
from os.path import splitext

import live_trading_indicators as lti
import pytest

from .fixtures_data import CALLS, FIXTURES, indicator_name, result_for

BASELINE = json.loads((FIXTURES / "legacy-declarations.json").read_text())

# Approved additions to the strict catalog since the b4d1b38 capture. Every historical
# name stays required; nothing else may appear. TASK-036 adds Momentum, TASK-038 adds exactly
# Bollinger BandWidth (BBW) and nothing more.
APPROVED_ADDITIONS = ("MOM", "BBW")


def expected_modules():
    # indicators_list() sorts module file names, so reproduce that rule here: the frozen
    # names keep their captured order and only the approved additions are new.
    names = [f"{name}.py" for name in (*BASELINE["modules"], *APPROVED_ADDITIONS)]
    return [splitext(name)[0] for name in sorted(names)]


def typed(value):
    # A plain JSON dump would conflate list and tuple and lose exact dict order.
    if type(value) in (tuple, list):
        return [type(value).__name__, [typed(item) for item in value]]
    if type(value) is dict:
        return ["dict", [[key, typed(item)] for key, item in value.items()]]
    return [type(value).__name__, value]


def test_all_builtins_accounted_for():
    assert lti.indicators_list() == expected_modules()


def test_only_approved_indicators_were_added_to_the_strict_catalog():
    # Keep the frozen comparison strict: no silent removal, rename or extra module.
    names = lti.indicators_list()
    assert set(BASELINE["modules"]) <= set(names), sorted(set(BASELINE["modules"]) - set(names))
    assert set(names) - set(BASELINE["modules"]) == set(APPROVED_ADDITIONS), \
        sorted(set(names) - set(BASELINE["modules"]))
    assert len(names) == len(set(names)) == len(BASELINE["modules"]) + len(APPROVED_ADDITIONS)


@pytest.mark.parametrize("case", BASELINE["cases"])
def test_legacy_output_series_module_runtime_and_slices(case, regular_pool, request, record_property):
    name = indicator_name(case)
    module = import_module(f"live_trading_indicators.indicators_set.{name}")
    online = request.getfixturevalue("minute_pool")[0] if name in ("VolumeClusters", "OHLCVM") else None
    out = result_for(case, regular_pool, online)
    expected = BASELINE["cases"][case]
    record_property("requested_parameters", json.dumps(CALLS.get(case, {})))
    for kind, data, key in [
        ("module", vars(module), "OUTPUT_SERIES"),
        ("runtime", out.data, "output_series"),
        ("runtime", out[:5].data, "output_series"),
        ("runtime", out.copy().data, "output_series"),
    ]:
        assert (key in data) == (kind in expected)
        if key in data:
            assert typed(data[key]) == expected[kind], f"{case} {kind} shape/order/values changed"
    if case == "ADL":
        assert [item["name"] for item in out.output_series] == ["adl", "adl_smooth"]
        assert "adl_smooth" not in out.data


@pytest.mark.parametrize("case", BASELINE["cases"])
def test_charts_removed_from_result_slice_copy_and_copy_keys(case, regular_pool, request):
    name = indicator_name(case)
    online = request.getfixturevalue("minute_pool")[0] if name in ("VolumeClusters", "OHLCVM") else None
    out = result_for(case, regular_pool, online)
    for result in (out, out[:5], out.copy()):
        assert {"charts", "drawing_metadata", "time_field"}.isdisjoint(result.data)
        assert "charts" not in result.get_copied_keys()
