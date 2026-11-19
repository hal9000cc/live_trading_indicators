import pytest

from .helpers import PERIODS, assert_candle, closed_candle, record_candle


def compare(assertion, *args):
    try:
        assertion(*args)
    except AssertionError as error:
        return str(error)
    return None


@pytest.mark.parametrize("with_incomplete_bar", [False, True], ids=["incomplete-False", "incomplete-True"])
@pytest.mark.parametrize("period", PERIODS, ids=lambda period: period.timeframe)
def test_closed_bar_stays_stable(run_history, publish_diagnostics, period, with_incomplete_bar):
    daily = period.daily_rows()
    histories = (
        ("before", daily),
        ("after", [*daily, period.next_day()]),
    )
    diagnostics = {
        "period": [period.expected.time, period.next_day().time],
        "with_incomplete_bar": with_incomplete_bar,
        "public_query": {"timeframe": period.timeframe, "time_begin": period.begin, "time_end": period.last_day},
        "expected": record_candle(period.expected),
        "histories": {},
    }
    failures = []
    bars = {}
    for name, inputs in histories:
        actual, history = run_history(name, period, with_incomplete_bar, inputs)
        diagnostics["histories"][name] = history
        try:
            bars[name] = closed_candle(actual, period.expected.time)
        except AssertionError as error:
            difference = str(error)
        else:
            difference = compare(assert_candle, bars[name], period.expected)
        history["vs_expected"] = difference or "PASS"
        print(f"{name} vs manual: {history['vs_expected']}")
        failures.extend(history["errors"])
        if difference:
            failures.append(f"{name} vs manual: {difference}")

    if len(bars) == 2:
        difference = compare(assert_candle, bars["after"], bars["before"])
        diagnostics["after_vs_before"] = difference or "PASS"
        if difference:
            failures.append(f"after vs before: {difference}")
    else:
        diagnostics["after_vs_before"] = "unavailable: missing unique closed bar"
    print(f"after vs before: {diagnostics['after_vs_before']}")
    publish_diagnostics(diagnostics)

    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("field", ["close", "volume"])
def test_comparator_rejects_mutated_closed_bar(run_history, publish_diagnostics, field):
    period = PERIODS[1]
    actual, history = run_history("before", period, False, period.daily_rows())
    diagnostics = {"expected": record_candle(period.expected), "history": history, "mutated_field": field}
    try:
        assert not history["errors"], "\n".join(history["errors"])
        closed = closed_candle(actual, period.expected.time)
        assert_candle(closed, period.expected)

        changed = closed._replace(**{field: getattr(closed, field) + 1})
        diagnostics["mutated"] = record_candle(changed)
        with pytest.raises(AssertionError, match=rf"{field}: actual=") as rejection:
            assert_candle(changed, period.expected)
        diagnostics["rejected"] = str(rejection.value)
    finally:
        publish_diagnostics(diagnostics)
