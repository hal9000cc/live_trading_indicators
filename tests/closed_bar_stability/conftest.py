import json
import os
import sqlite3
import sys
import traceback
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators import datasources
from live_trading_indicators.constants import PRICE_TYPE, TIME_TYPE, VOLUME_TYPE

from .helpers import FIELDS, candles_from_columns, record_candle


SOURCE_ID = "closed_bar_stability_fixture"
SYMBOL = "closed-bars"
CLOCK = datetime(2026, 2, 1, 12, tzinfo=timezone.utc)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return CLOCK.replace(tzinfo=None) if tz is None else CLOCK.astimezone(tz)

    @classmethod
    def utcnow(cls):
        return CLOCK.replace(tzinfo=None)


class LocalDailySource:
    def __init__(self, rows):
        times, *prices, volumes = zip(*rows)
        self.columns = (
            np.array([time.removesuffix("Z") for time in times], dtype=TIME_TYPE),
            *(np.array(values, dtype=PRICE_TYPE) for values in prices),
            np.array(volumes, dtype=VOLUME_TYPE),
        )
        self.history_start = self.columns[0][0]
        self.requests = []
        self.delivered = []

    @staticmethod
    def datasource_name():
        return SOURCE_ID

    @staticmethod
    def get_store_names(symbol):
        return "", symbol

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        assert symbol == SYMBOL
        assert timeframe == lti.Timeframe.t1d
        times = self.columns[0]
        requested = (time_start <= times) & (times <= time_end)
        columns = tuple(column[requested] for column in self.columns)
        self.requests.append({"timeframe": str(timeframe), "start": str(time_start), "end": str(time_end)})
        self.delivered.extend(candles_from_columns(columns))
        return columns if requested.any() else None


@pytest.fixture
def run_history(lti_environment, monkeypatch):
    module = ModuleType(f"{datasources.__name__}.{SOURCE_ID}")
    clock_module = SimpleNamespace(**vars(datasources.dt))
    clock_module.datetime = FrozenDateTime
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(datasources, "dt", clock_module)

    def run(name, period, flag, rows):
        work = lti_environment.work / name
        database = work / "quotes.sqlite3"
        assert not work.exists()
        source = LocalDailySource(rows)
        monkeypatch.setattr(module, "get_source", lambda config, datasource_id, exchange_params: source, raising=False)

        pool = None
        actual = []
        api_error = None
        source_end = rows[-1].time[:10]
        try:
            pool = lti.Indicators(
                SOURCE_ID,
                time_begin=period.begin,
                time_end=source_end,
                with_incomplete_bar=flag,
                cache_folder=str(work / "cache"),
                log_folder=str(work / "logs"),
                quotation_database=str(database),
                print_log=False,
            )
            result = pool.OHLCV(SYMBOL, period.timeframe, time_begin=period.begin, time_end=period.last_day)
            actual = candles_from_columns(tuple(getattr(result, field) for field in FIELDS))
        except Exception:
            api_error = traceback.format_exc()
        finally:
            if pool is not None:
                pool.source_data.sql_bars_cache.sl3base.close()

        errors = []
        if api_error:
            errors.append(api_error)
        if source.delivered != rows:
            errors.append(f"{name}: raw delivery differs from requested daily rows ({len(source.delivered)}/{len(rows)})")

        cached_dates = []
        try:
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
                stored = connection.execute(
                    "SELECT day FROM quotes JOIN series USING (series_id) "
                    "WHERE source = ? AND symbol = ? AND timeframe = ? AND length(time) > 0 ORDER BY day",
                    (SOURCE_ID, SYMBOL, int(lti.Timeframe.t1d)),
                )
                cached_dates = [str(np.datetime64(day, "D")) for (day,) in stored]
        except sqlite3.Error as error:
            errors.append(f"{name}: cannot read temporary SQLite: {error}")
        if cached_dates != [row.time[:10] for row in rows]:
            errors.append(f"{name}: SQLite did not store the expected daily inputs ({len(cached_dates)}/{len(rows)})")

        return actual, {
            "source_end": source_end,
            "requests": source.requests,
            "fixture_rows": list(map(record_candle, rows)),
            "delivered_rows": list(map(record_candle, source.delivered)),
            "actual_rows": list(map(record_candle, actual)),
            "database": str(database),
            "cached_dates": cached_dates,
            "errors": errors,
        }

    return run


@pytest.fixture
def publish_diagnostics(request):
    def publish(diagnostics):
        evidence = os.environ.get("TASK_016_EVIDENCE_DIR")
        if evidence:
            destination = Path(evidence) / f"{request.node.name}.json"
            destination.write_text(
                json.dumps(
                    {
                        "nodeid": request.node.nodeid,
                        "module_file": lti.__file__,
                        "clock": CLOCK.isoformat(),
                        **diagnostics,
                    },
                    indent=2,
                    allow_nan=False,
                ) + "\n",
                encoding="utf-8",
            )

    return publish
