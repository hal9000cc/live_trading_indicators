"""Independent closed-bar oracles for the public daily-to-synthetic OHLCV path."""

import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators import datasources, indicators_set


_INDEPENDENT_FIELDS = ("open", "high", "low", "close", "volume")
_INDEPENDENT_SOURCE = "_task016_independent_daily"
_INDEPENDENT_SYMBOL = "task016-independent"
_INDEPENDENT_DAY = np.timedelta64(1, "D")
_INDEPENDENT_NEXT_DAY = (19, 200, 1, 18, 5000)


@dataclass(frozen=True)
class _IndependentPeriod:
    timeframe: str
    begin: str
    end: str
    price_base: int
    expected: tuple


# UTC midnights. Calendar volumes are 1 + ... + N for 29, 92, and 366 days.
_INDEPENDENT_WEEK = _IndependentPeriod("1w", "2025-01-06", "2025-01-13", 0, (11, 23, 8, 17, 58))
_INDEPENDENT_PERIODS = (
    _INDEPENDENT_WEEK,
    _IndependentPeriod("1M", "2024-02-01", "2024-03-01", 40, (41, 55, 31, 44, 435)),
    _IndependentPeriod("3M", "2023-10-01", "2024-01-01", 80, (81, 95, 71, 84, 4278)),
    _IndependentPeriod("1Y", "2024-01-01", "2025-01-01", 120, (121, 135, 111, 124, 67161)),
)


def _independent_daily_rows(period, begin, end):
    dates = np.arange(begin, end, _INDEPENDENT_DAY, dtype="datetime64[ms]")
    if period.timeframe == "1w":
        values = np.array([
            (11, 14, 9, 12, 2),
            (12, 15, 10, 13, 3),
            (13, 23, 11, 14, 5),
            (14, 17, 8, 15, 7),
            (15, 18, 12, 14, 11),
            (14, 18, 13, 16, 13),
            (16, 20, 14, 17, 17),
        ], dtype=float)
    else:
        base = period.price_base
        values = np.tile([base + 2.0, base + 7.0, base - 3.0, base + 3.0, 0.0], (len(dates), 1))
        values[0, 0] = base + 1
        values[2, 1] = base + 15
        values[4, 2] = base - 9
        values[-1, 3] = base + 4
        values[:, 4] = np.arange(1, len(dates) + 1)

    return (dates, *values.T)


class _IndependentDailySource:
    history_start = np.datetime64("2023-01-01", "ms")

    def __init__(self, rows):
        self.rows = rows
        self.delivered = []

    @staticmethod
    def datasource_name():
        return _INDEPENDENT_SOURCE

    @staticmethod
    def get_store_names(symbol):
        return "", symbol

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        assert symbol == _INDEPENDENT_SYMBOL
        assert str(timeframe) == "1d"
        dates = self.rows[0]
        selected = (time_start <= dates) & (dates <= time_end)
        returned = tuple(column[selected] for column in self.rows)
        self.delivered.append(tuple(column.copy() for column in returned))
        return returned if selected.any() else None


class _IndependentClock(datetime):
    @classmethod
    def utcnow(cls):
        return datetime(2025, 2, 1, 12)

    @classmethod
    def now(cls, tz=None):
        instant = cls.utcnow().replace(tzinfo=timezone.utc)
        return instant.replace(tzinfo=None) if tz is None else instant.astimezone(tz)


@pytest.fixture
def independent_closed_bar_environment(lti_environment, monkeypatch):
    package = Path(__file__).resolve().parents[2] / "src/live_trading_indicators"
    assert Path(lti.__file__).resolve() == package / "__init__.py"
    assert Path(datasources.__file__).resolve() == package / "datasources/__init__.py"
    assert Path(indicators_set.__file__).resolve() == package / "indicators_set/__init__.py"
    for module in (datasources, indicators_set):
        monkeypatch.setattr(module, "dt", SimpleNamespace(datetime=_IndependentClock))

    print(f"LTI import: {lti.__file__}")
    return lti_environment.work, monkeypatch


def _independent_read_snapshot(environment, phase, rows, period, flag, begin, end):
    work, monkeypatch = environment
    source = _IndependentDailySource(rows)
    module = ModuleType(f"live_trading_indicators.datasources.{_INDEPENDENT_SOURCE}")
    module.get_source = lambda config, datasource_id, exchange_params: source
    monkeypatch.setitem(sys.modules, module.__name__, module)

    cache = work / phase
    db = cache / "daily.sqlite3"
    assert not cache.exists()
    pool = lti.Indicators(
        _INDEPENDENT_SOURCE, time_begin=begin, time_end=rows[0][-1],
        with_incomplete_bar=flag, quotation_database=str(db), cache_folder=str(cache / "blocks"),
        print_log=False, restore_empty_bars=False,
    )
    try:
        # The history horizon changes; the query for the closed interval does not.
        output = pool.OHLCV(
            _INDEPENDENT_SYMBOL,
            period.timeframe,
            time_begin=begin,
            time_end=end - np.timedelta64(1, "ms"),
        )
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()

    assert source.delivered, f"{phase}: no raw daily source request"
    fields = ("time", *_INDEPENDENT_FIELDS)
    for field, expected, batches in zip(fields, rows, zip(*source.delivered)):
        np.testing.assert_array_equal(np.concatenate(batches), expected, err_msg=f"{phase}: raw {field}")

    # Open the resulting artifact read-only so a missing database cannot create an empty one.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        stored_days = connection.execute("SELECT day FROM quotes WHERE length(time) > 0 ORDER BY day").fetchall()
    expected_days = rows[0].astype("datetime64[D]").astype(int)
    np.testing.assert_array_equal([day for (day,) in stored_days], expected_days)
    print(
        f"{phase}: source and SQLite {len(expected_days)} days, "
        f"{rows[0][0]} through {rows[0][-1]}, db={db}"
    )

    return output


def _independent_closed_bar(output, begin):
    matches = np.flatnonzero(output.time == begin)
    assert len(matches) == 1, f"expected one bar at {begin}; output timestamps {output.time}"
    index = matches[0]
    return {
        field: getattr(output, field)[index]
        for field in ("time", *_INDEPENDENT_FIELDS)
    }


def _independent_assert_bars(*comparisons):
    differences = {
        label: {
            field: (str(actual[field]), str(expected[field]))
            for field in ("time", *_INDEPENDENT_FIELDS)
            if actual[field] != expected[field]
        }
        for label, actual, expected in comparisons
    }
    assert not any(differences.values()), f"Closed bar actual/expected: {differences}"


@pytest.mark.parametrize("period", _INDEPENDENT_PERIODS, ids=lambda period: period.timeframe)
@pytest.mark.parametrize("flag", [False, True], ids=["incomplete-False", "incomplete-True"])
def test_independent_closed_bar_stays_stable(independent_closed_bar_environment, period, flag):
    begin = np.datetime64(period.begin, "ms")
    end = np.datetime64(period.end, "ms")
    before_rows = _independent_daily_rows(period, begin, end)
    after_rows = (np.append(before_rows[0], end), *(
        np.append(column, value) for column, value in zip(before_rows[1:], _INDEPENDENT_NEXT_DAY)
    ))

    before = _independent_read_snapshot(
        independent_closed_bar_environment, "before", before_rows, period, flag, begin, end,
    )
    after = _independent_read_snapshot(
        independent_closed_bar_environment, "after", after_rows, period, flag, begin, end,
    )
    before_bar = _independent_closed_bar(before, begin)
    after_bar = _independent_closed_bar(after, begin)
    manual = {"time": begin, **dict(zip(_INDEPENDENT_FIELDS, period.expected))}
    print(f"{period.timeframe} {flag=} closed bar: {before_bar=}, {after_bar=}, {manual=}")
    _independent_assert_bars(
        ("before versus manual", before_bar, manual),
        ("after versus manual", after_bar, manual),
        ("after versus before", after_bar, before_bar),
    )


@pytest.mark.parametrize("field", ["close", "volume"])
def test_independent_closed_bar_comparator_rejects_mutation(independent_closed_bar_environment, field):
    period = _INDEPENDENT_WEEK
    begin = np.datetime64(period.begin, "ms")
    end = np.datetime64(period.end, "ms")
    rows = _independent_daily_rows(period, begin, end)
    output = _independent_read_snapshot(
        independent_closed_bar_environment, "before", rows, period, False, begin, end,
    )
    actual = _independent_closed_bar(output, begin)
    manual = {"time": begin, **dict(zip(_INDEPENDENT_FIELDS, period.expected))}
    _independent_assert_bars(("original", actual, manual))

    corrupted = actual.copy()
    corrupted[field] += 1
    with pytest.raises(AssertionError, match=rf"mutation.*'{field}':"):
        _independent_assert_bars(("mutation", corrupted, manual))
