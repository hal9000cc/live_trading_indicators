"""TASK-034 independent regressions: the SQLite write decision follows the UTC calendar date.

Requirements derived from the approved TASK-034 contract text (not from an implementation):

1. A closed historical day with missing bars may be written once
   ``current UTC calendar date - day date >= 7``; for 2024-01-01 quotes the writing is
   allowed exactly at 2024-01-08T00:00:00.000Z, independently of the process timezone.
2. A fully filled closed day can be saved immediately.
3. The current unfinished live day stays in the live cache (never becomes a SQLite row).
4. A live request time passed explicitly into the saving path has priority over a
   different system clock reading.
5. The managed clock seam stays usable and the LTI time representation remains
   ``numpy.datetime64[ms]`` UTC.

The oracle is scalar: expected verdicts come from the calendar formula and a static
local-reading table computed by hand, never from a production time function. Every
subject case runs the public API in an isolated child process with a real ``TZ``
(``UTC`` on POSIX or ``UTC0`` on Windows, ``XXX-3`` for UTC+3, ``XXX+5`` for UTC-5).
The pytest process never mutates its own timezone environment.

This module must not import ``live_trading_indicators`` at module level: the child
entry point bootstraps ``support.network``/``support.environment`` before the first
LTI import, exactly like ``tests/conftest.py`` does for pytest.
"""

import bz2
import datetime as dt
import gzip
import hashlib
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

# --------------------------------------------------------------------- fixed physical moments

GAP_DAY = "2024-01-01"          # closed day with gaps at 07:00 and 14:00 UTC
FULL_DAY = "2024-01-02"         # fully filled closed day, read before the threshold
BEFORE_INSTANT = "2024-01-07T23:59:59.999"   # UTC date is 2024-01-07: 6 days after GAP_DAY
AT_INSTANT = "2024-01-08T00:00:00.000"       # UTC date is 2024-01-08: exactly the 7-day threshold

LIVE_BEGIN = "2024-01-06"
LIVE_FULL_DAYS = ("2024-01-06", "2024-01-07")
LIVE_CURRENT_DAY = "2024-01-08"
LIVE_INSTANT = "2024-01-08T09:30:00"
LIVE_CURRENT_HOURS = tuple(range(10))        # hours 00:00..09:00 exist on the live day

HOUR_MS = 3_600_000
MISSING_HOURS = (7, 14)
SYMBOL = "t034/coin"
SOURCE_ID = "t034_cache_utc_local"
HISTORY_START = "2023-12-01"

# (id, POSIX TZ, expected offset in seconds, expected naive local dates at
#  the BEFORE/AT instants). The local dates are computed by hand once: UTC+3 adds three hours,
#  UTC-5 subtracts five hours; no production time helper takes part in the oracle.
TIMEZONES = [
    ("utc", "UTC", 0, "2024-01-07", "2024-01-08"),
    ("utc+3", "XXX-3", 3 * 3600, "2024-01-08", "2024-01-08"),
    ("utc-5", "XXX+5", -5 * 3600, "2024-01-07", "2024-01-07"),
]
TZ_BY_ID = {row[0]: row for row in TIMEZONES}


def contract_gap_day_saved(instant_iso, day_iso=GAP_DAY):
    """Pure calendar rule from the contract text: UTC date difference >= 7."""
    instant_date = dt.date.fromisoformat(instant_iso[:10])
    return (instant_date - dt.date.fromisoformat(day_iso)).days >= 7


# ---------------------------------------------------------------------- the raw tape oracle

def day_rows(day_iso, hours):
    """Tape rows (time_ms, open, high, low, close, volume) for the given hours of one day."""
    day_ms = int(np.datetime64(day_iso, "ms").astype(np.int64))
    rows = []
    for hour in hours:
        close = 100.0 + hour
        rows.append((day_ms + hour * HOUR_MS, close - 1.0, close + 2.0, close - 2.0,
                     close, 1.0 + hour))
    return rows


def tape():
    """The complete managed source tape: {(symbol, '1h'): rows}."""
    all_hours = tuple(range(24))
    gap_hours = tuple(hour for hour in all_hours if hour not in MISSING_HOURS)
    return {(SYMBOL, "1h"): [
        *day_rows(GAP_DAY, gap_hours),
        *day_rows(FULL_DAY, all_hours),
        *day_rows(LIVE_FULL_DAYS[0], all_hours),
        *day_rows(LIVE_FULL_DAYS[1], all_hours),
        *day_rows(LIVE_CURRENT_DAY, LIVE_CURRENT_HOURS),
    ]}


def saved_day_grid(day_iso, *, gaps=()):
    """Expected six stored columns for one closed day (the given gap hours are stored as
    NaN prices with zero volume; ``gaps`` may be empty for a fully filled day)."""
    day_ms = int(np.datetime64(day_iso, "ms").astype(np.int64))
    hours = tuple(hour for hour in range(24) if hour not in set(gaps))
    open_ = np.full(24, np.nan)
    high = np.full(24, np.nan)
    low = np.full(24, np.nan)
    close = np.full(24, np.nan)
    volume = np.zeros(24)
    for offset, (time_ms, o, h, low_, c, v) in zip(hours, day_rows(day_iso, hours)):
        open_[offset], high[offset], low[offset], close[offset], volume[offset] = o, h, low_, c, v
    times = np.array([day_ms + hour * HOUR_MS for hour in range(24)], dtype="datetime64[ms]")
    return {"time": times, "open": open_, "high": high, "low": low, "close": close,
            "volume": volume}


def field_digests(columns_by_field):
    return {name: hashlib.sha256(np.ascontiguousarray(field).tobytes()).hexdigest()
            for name, field in columns_by_field.items()}


# ------------------------------------------------------------------- managed frozen clock

def _process_tz(tz):
    return "UTC0" if sys.platform == "win32" and tz == "UTC" else tz


def _apply_process_tz():
    if sys.platform == "win32":
        import ctypes

        # CPython's localtime_s uses the UCRT timezone state in this process.
        load_library_search_system32 = 0x00000800
        tzset = ctypes.CDLL("ucrtbase.dll", winmode=load_library_search_system32)._tzset
        tzset.argtypes = []
        tzset.restype = None
        tzset()
    else:
        time.tzset()


class ScenarioClock:
    """One frozen physical instant (integer milliseconds since the UTC epoch) behind the
    module-level ``dt`` alias of both production modules touched by TASK-034.

    * ``datetime.now(tz)``  -> aware moment in that zone (explicit UTC reads of fixed code);
    * ``datetime.now()``    -> naive OS-local wall reading of the same instant through the
      real system conversion, exactly what an un-frozen ``datetime.now()`` would return;
    * ``datetime.utcnow()`` -> naive UTC reading (the legacy seam semantics).
    """

    def __init__(self, instant_iso):
        self.set(instant_iso)

    def set(self, instant_iso):
        self.epoch_ms = int(np.datetime64(instant_iso, "ms").astype(np.int64))

    @property
    def instant(self):
        return np.datetime64(self.epoch_ms, "ms")

    def scenario_datetime(self):
        clock = self

        class ScenarioDatetime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                moment = clock._aware_utc()
                if tz is None:
                    # The real OS-local reading of the frozen physical instant in this
                    # process TZ: exactly what datetime.now() returns at that moment.
                    return moment.astimezone().replace(tzinfo=None)
                return moment.astimezone(tz)

            @classmethod
            def utcnow(cls):
                return clock._aware_utc().replace(tzinfo=None)

        return ScenarioDatetime

    def _aware_utc(self):
        return (dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
                + dt.timedelta(milliseconds=self.epoch_ms))

    def install(self, monkeypatch=None):
        patched = SimpleNamespace(datetime=self.scenario_datetime())
        for name in ("live_trading_indicators.datasources",
                     "live_trading_indicators.indicators_set"):
            module = importlib.import_module(name)
            if monkeypatch is not None:
                monkeypatch.setattr(module, "dt", patched)
            else:
                setattr(module, "dt", patched)

    def readings(self):
        """Raw facts about the frozen instant under the current OS timezone."""
        scenario = self.scenario_datetime()
        epoch = self.epoch_ms / 1000
        local_seconds = dt.datetime(*time.localtime(epoch)[:6])
        utc_seconds = dt.datetime(*time.gmtime(epoch)[:6])
        local = dt.datetime.fromtimestamp(epoch)
        utc = dt.datetime.fromtimestamp(epoch, dt.timezone.utc)
        assert local.replace(microsecond=0) == local_seconds
        assert utc.replace(tzinfo=None, microsecond=0) == utc_seconds
        assert scenario.now() == local
        assert scenario.utcnow() == utc.replace(tzinfo=None)
        assert scenario.now(dt.timezone.utc) == utc
        return {
            "epoch_ms": self.epoch_ms,
            "instant_utc": self._aware_utc().replace(tzinfo=None).isoformat(),
            "utcnow_naive": scenario.utcnow().isoformat(),
            "now_naive_local": scenario.now().isoformat(),
            "now_utc_aware": scenario.now(dt.timezone.utc).isoformat(),
            "localtime": local_seconds.isoformat(),
            "gmtime": utc_seconds.isoformat(),
            "fromtimestamp_local": local.isoformat(),
            "fromtimestamp_utc": utc.isoformat(),
            "gmtoff_seconds": (local_seconds - utc_seconds).total_seconds(),
        }


class SourceRequestsRefused(AssertionError):
    pass


def install_local_source(refuse=False):
    """Register the managed adapter in this process only and return it."""
    import live_trading_indicators as lti  # noqa: F401 -- ensures the package is imported

    from live_trading_indicators.datasources.online_source import OnlineSource

    class ManagedSource(OnlineSource):
        def __init__(self):
            self.bars = {(symbol, timeframe): tuple(
                np.array([row[index] for row in rows],
                         dtype="datetime64[ms]" if index == 0 else "float64")
                for index in range(6))
                for (symbol, timeframe), rows in tape().items()}
            self.history_start = np.datetime64(HISTORY_START, "ms")
            self.requests = []

        @staticmethod
        def datasource_name():
            return SOURCE_ID

        @staticmethod
        def get_store_names(symbol):
            return "", symbol

        def bars_online_request(self, symbol, timeframe, time_start, time_end):
            self.requests.append((symbol, str(timeframe), str(time_start), str(time_end)))
            if refuse:
                raise SourceRequestsRefused(
                    f"refusing source must not be consulted: {symbol} {time_start}..{time_end}")
            data = self.bars[symbol, str(timeframe)]
            mask = (data[0] >= time_start) & (data[0] <= time_end)
            return tuple(field[mask].copy() for field in data) if mask.any() else None

    source = ManagedSource()
    module = ModuleType(f"live_trading_indicators.datasources.{SOURCE_ID}")
    module.get_source = lambda config, datasource_id, exchange_params: source
    sys.modules[module.__name__] = module
    return source


# ------------------------------------------------------------------- independent raw probe

def raw_probe(database):
    """Read every stored quotes row through stdlib sqlite3 (read-only URI + query_only)
    and decode all six fields independently of the production loader."""

    def decompress(blob, kind):
        if kind == 0:
            return blob
        if kind == 1:
            return gzip.decompress(blob)
        if kind == 2:
            return bz2.decompress(blob)
        if kind == 3:
            import lz4.frame
            return lz4.frame.decompress(blob)
        raise AssertionError(f"unknown compression type {kind}")

    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only = ON")
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        quick = connection.execute("PRAGMA quick_check").fetchone()[0]
        stored = []
        for source, symbol, timeframe, day, kind, *blobs in connection.execute(
                "SELECT source, symbol, timeframe, day, compression_type,"
                " time, open, high, low, close, volume FROM quotes JOIN series USING (series_id)"):
            columns = {}
            for name, blob, dtype in zip(("time", "open", "high", "low", "close", "volume"),
                                         blobs, ("datetime64[ms]",) + ("float64",) * 5):
                columns[name] = np.frombuffer(decompress(blob, kind), dtype=dtype)
            stored.append({"source": source, "symbol": symbol, "timeframe": int(timeframe),
                           "day": int(day), "compression_type": int(kind),
                           "digests": field_digests(columns),
                           "lengths": {name: int(len(field)) for name, field in columns.items()},
                           "columns": columns})
        return {"integrity": integrity, "quick_check": quick, "rows": stored}
    finally:
        connection.close()


def probe_row(probe, day_iso):
    day_int = int(np.datetime64(day_iso, "D").astype(np.int64))
    return next((row for row in probe["rows"] if row["day"] == day_int
                 and row["symbol"] == SYMBOL.lower()), None)


def probe_matches_oracle(row, day_iso, gaps):
    if row is None:
        return "row absent"
    problems = []
    if row["timeframe"] != HOUR_MS:
        problems.append(f"timeframe {row['timeframe']} != {HOUR_MS}")
    problems.extend(tape_mismatches(row["columns"], saved_day_grid(day_iso, gaps=gaps)))
    return "; ".join(problems)


def tape_mismatches(actual, expected):
    return [
        f"{field} differs from the tape oracle"
        for field, values in expected.items()
        if not np.array_equal(actual[field], values, equal_nan=field != "time")
    ]


# ------------------------------------------------------------------------------ the cases
# Each case runs inside a child process with the real OS TZ; it reports raw facts only.
# The parent owns every expectation.

def run_case(case):
    """Executed inside the child (after the tests bootstrap); returns fact dicts."""
    scenario = case["scenario"]
    if scenario == "live-current-day":
        clock = ScenarioClock(LIVE_INSTANT)
    elif scenario == "explicit-live-priority":
        clock = ScenarioClock(case["system_instant"])
    else:
        clock = ScenarioClock(case["instant"])
    facts = {"scenario": scenario, "clock": clock.readings()}

    import live_trading_indicators as lti
    from live_trading_indicators import OHLCV_day, Timeframe

    clock.install()
    work = Path(os.environ["LTI_CASE_WORK"]).resolve()
    source = install_local_source()

    def pool(time_begin, time_end=None, db=None, **extra):
        config = {"quotation_database": str(db or work / "quotes.sqlite"),
                  "print_log": False, "log_level": "INFO", **extra}
        return lti.Indicators(SOURCE_ID, time_begin, time_end, **config)

    if scenario == "gap-day-boundary":
        fixed_pool = pool(GAP_DAY, "2024-01-01T23:00:00")
        try:
            out = fixed_pool.OHLCV(SYMBOL, "1h")
            facts["public_rows"] = int(len(out))
            probe = raw_probe(work / "quotes.sqlite")
            row = probe_row(probe, GAP_DAY)
            facts["row_present"] = row is not None
            facts["probe"] = {"integrity": probe["integrity"], "quick_check": probe["quick_check"]}
            if row is not None:
                facts["mismatch"] = probe_matches_oracle(row, GAP_DAY, gaps=MISSING_HOURS)
                cached = fixed_pool.source_data.bars_of_day_from_cache(
                    SYMBOL, Timeframe.t1h, np.datetime64(GAP_DAY, "D"))
                expected = saved_day_grid(GAP_DAY, gaps=MISSING_HOURS)
                facts["readback_time_dtype"] = str(cached.time.dtype)
                actual = {field: getattr(cached, field) for field in expected}
                facts["readback_mismatch"] = "; ".join(tape_mismatches(actual, expected))
        finally:
            fixed_pool.source_data.sql_bars_cache.sl3base.close()
        facts["source_requests"] = len(source.requests)

    elif scenario == "full-day-immediate":
        fixed_pool = pool(FULL_DAY, "2024-01-02T23:00:00")
        try:
            out = fixed_pool.OHLCV(SYMBOL, "1h")
            facts["public_rows"] = int(len(out))
            row = probe_row(raw_probe(work / "quotes.sqlite"), FULL_DAY)
            facts["row_present"] = row is not None
            facts["mismatch"] = (probe_matches_oracle(row, FULL_DAY, gaps=())
                                 if row is not None else "absent")
        finally:
            fixed_pool.source_data.sql_bars_cache.sl3base.close()
        facts["source_requests"] = len(source.requests)

    elif scenario == "live-current-day":
        live_pool = pool(LIVE_BEGIN, with_incomplete_bar=False)
        try:
            assert live_pool.indicators_mode.name == "live"
            first = live_pool.OHLCV(SYMBOL, "1h")
            second = live_pool.OHLCV(SYMBOL, "1h")
            facts["reads_stable"] = bool(np.array_equal(first.time, second.time)
                                         and np.array_equal(first.close, second.close,
                                                            equal_nan=True))
            facts["includes_current_day"] = bool(
                (first.time.astype("datetime64[D]")
                 == np.datetime64(LIVE_CURRENT_DAY, "D")).any())
            probe = raw_probe(work / "quotes.sqlite")
            presence = {day: probe_row(probe, day) is not None
                        for day in (*LIVE_FULL_DAYS, LIVE_CURRENT_DAY)}
            facts["presence"] = presence
            facts["mismatch"] = "; ".join(
                problem for day in LIVE_FULL_DAYS if presence[day]
                for problem in [probe_matches_oracle(probe_row(probe, day), day, gaps=())]
                if problem)
        finally:
            live_pool.source_data.sql_bars_cache.sl3base.close()
        facts["source_requests"] = len(source.requests)

    elif scenario == "explicit-live-priority":
        day_date = np.datetime64(GAP_DAY, "D")
        columns = saved_day_grid(GAP_DAY, gaps=MISSING_HOURS)
        timeframe = Timeframe.t1h

        def gap_day():
            return OHLCV_day({"symbol": SYMBOL, "timeframe": timeframe, "source": SOURCE_ID,
                              "is_incomplete_day": False,
                              **{name: np.array(values, copy=True)
                                 for name, values in columns.items()}})

        verdicts = {}
        first = pool(GAP_DAY, "2024-01-01T23:00:00", db=work / "first.sqlite")
        second = pool(GAP_DAY, "2024-01-01T23:00:00", db=work / "second.sqlite")
        try:
            # D1: the system clock stands before the threshold; the explicit live moment
            # passed into the saving path is exactly at it.
            verdicts["explicit_at_over_earlier_system"] = {
                "returned": bool(first.source_data.save_to_cache_verified(
                    SYMBOL, timeframe, gap_day(), day_date, np.datetime64(AT_INSTANT, "ms")))}
            row = probe_row(raw_probe(work / "first.sqlite"), GAP_DAY)
            verdicts["explicit_at_over_earlier_system"]["row_present"] = row is not None
            verdicts["explicit_at_over_earlier_system"]["mismatch"] = (
                probe_matches_oracle(row, GAP_DAY, gaps=MISSING_HOURS) if row is not None
                else "row absent although the explicit moment allowed the write")
            if row is not None:
                cached = first.source_data.bars_of_day_from_cache(SYMBOL, timeframe, day_date)
                verdicts["explicit_at_over_earlier_system"]["readback_time_dtype"] = str(
                    cached.time.dtype)
                actual = {field: getattr(cached, field) for field in columns}
                verdicts["explicit_at_over_earlier_system"]["readback_mismatch"] = "; ".join(
                    tape_mismatches(actual, columns))

            # D2: the system clock is set at/after the threshold; the explicit moment
            # passed in is before it and must win.
            clock.set(AT_INSTANT)
            facts["clock_at_threshold"] = clock.readings()
            verdicts["explicit_before_over_later_system"] = {
                "returned": bool(second.source_data.save_to_cache_verified(
                    SYMBOL, timeframe, gap_day(), day_date,
                    np.datetime64(BEFORE_INSTANT, "ms")))}
            verdicts["explicit_before_over_later_system"]["system_at_threshold"] = \
                clock.instant.item()
            verdicts["explicit_before_over_later_system"]["row_present"] = (
                probe_row(raw_probe(work / "second.sqlite"), GAP_DAY) is not None)

            # D3: write-capability control on the very same second database, so D2's
            # absence can never be a vacuous pass of a probe that could not see writes.
            verdicts["write_capability_control"] = {
                "returned": bool(second.source_data.save_to_cache_verified(
                    SYMBOL, timeframe, gap_day(), day_date, np.datetime64(AT_INSTANT, "ms")))}
            row = probe_row(raw_probe(work / "second.sqlite"), GAP_DAY)
            verdicts["write_capability_control"]["row_present"] = row is not None
            verdicts["write_capability_control"]["mismatch"] = (
                probe_matches_oracle(row, GAP_DAY, gaps=MISSING_HOURS) if row is not None
                else "control write is absent: the probe could never observe a write")
        finally:
            first.source_data.sql_bars_cache.sl3base.close()
            second.source_data.sql_bars_cache.sl3base.close()
        facts["verdicts"] = verdicts
        facts["source_requests"] = len(source.requests)

    else:  # pragma: no cover - guards parameter drift
        raise AssertionError(f"unknown scenario {case['scenario']!r}")

    return facts


# ------------------------------------------------------------------------ child entry point

def _child_main(receipt_path, case_path):
    case = json.loads(Path(case_path).read_text())
    from support.network import NetworkGuard
    from support.environment import TestEnvironment

    guard = NetworkGuard()
    guard.install()
    environment = TestEnvironment()          # must exist before the first LTI import
    code = 1
    started = dt.datetime.now(dt.timezone.utc)
    try:
        _apply_process_tz()
        with guard.test_scope(False), environment.test_scope():
            work = Path(os.environ["LTI_CASE_WORK"])
            work.mkdir(parents=True, exist_ok=True)
            facts = run_case(case)
        facts.update({
            "case": case,
            "tz_env": os.environ.get("TZ"),
            "tz_name": list(time.tzname),
            "pid": os.getpid(),
            "argv": list(sys.argv),
            "cwd": os.getcwd(),
            "python": sys.version,
            "head": subprocess.check_output(["git", "rev-parse", "HEAD"]).decode().strip(),
            "started_at": started.isoformat(),
            "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        })
        Path(receipt_path).write_text(json.dumps(facts, indent=1, default=str) + "\n")
        print("child-ok", flush=True)
        code = 0
    except BaseException:
        raise  # a crash must leave a real nonzero child exit for the parent to see
    finally:
        environment.close()
        guard.restore()
    return code


# -------------------------------------------------------------------------- parent harness

CHECKOUT = Path(__file__).resolve().parents[2]


def _run_child(case, receipt_name):
    """Run one case in an isolated child process with the given TZ; return the facts."""
    override = os.environ.get("LTI_T034_CHILD_DIR")
    directory = Path(override) if override else Path(tempfile.mkdtemp(prefix="lti-t034-"))
    directory.mkdir(parents=True, exist_ok=True)
    case_path = directory / f"{receipt_name}.case.json"
    receipt_path = directory / f"{receipt_name}.json"
    case_path.write_text(json.dumps(case))
    work = Path(tempfile.mkdtemp(prefix="lti-t034-work-", dir=str(directory)))
    env = os.environ.copy()
    env["TZ"] = _process_tz(case["tz"])
    env["LTI_CASE_WORK"] = str(work)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    tests_dir = str(CHECKOUT / "tests")
    src_dir = str(CHECKOUT / "src")
    existing = [entry for entry in env.get("PYTHONPATH", "").split(os.pathsep) if entry]
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys([tests_dir, src_dir, *existing]))
    argv = [sys.executable, "-m", "core.test_cache_utc", str(receipt_path), str(case_path)]
    completed = subprocess.run(argv, cwd=str(CHECKOUT), env=env, capture_output=True,
                               text=True, timeout=300)
    (directory / f"{receipt_name}.stdout.txt").write_text(completed.stdout)
    (directory / f"{receipt_name}.stderr.txt").write_text(completed.stderr)
    (directory / f"{receipt_name}.exit.txt").write_text(f"{completed.returncode}\n")
    assert completed.returncode == 0, (
        f"child {receipt_name} exited {completed.returncode}\n"
        f"stdout: {completed.stdout[-2000:]}\nstderr: {completed.stderr[-2000:]}")
    facts = json.loads(receipt_path.read_text())
    head = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                   cwd=str(CHECKOUT)).decode().strip()
    assert facts["head"] == head
    return facts


def _assert_clock_facts(facts, tz_id, instant, clock_key="clock"):
    _, tz, gmtoff, local_before, local_at = TZ_BY_ID[tz_id]
    clock = facts[clock_key]
    expected_utc = dt.datetime.fromisoformat(instant)
    expected_local = expected_utc + dt.timedelta(seconds=gmtoff)
    assert facts["tz_env"] == _process_tz(tz)
    assert clock["gmtoff_seconds"] == gmtoff, (
        f"{tz_id}: OS offset {clock['gmtoff_seconds']} != {gmtoff} (TZ was not applied)")
    assert clock["instant_utc"] == clock["utcnow_naive"] == expected_utc.isoformat()
    assert (clock["now_utc_aware"] == clock["fromtimestamp_utc"]
            == expected_utc.replace(tzinfo=dt.timezone.utc).isoformat())
    assert clock["now_naive_local"] == clock["fromtimestamp_local"] == expected_local.isoformat()
    assert clock["localtime"] == expected_local.isoformat(timespec="seconds")
    assert clock["gmtime"] == expected_utc.isoformat(timespec="seconds")
    if instant in (BEFORE_INSTANT, AT_INSTANT):
        assert clock["now_naive_local"][:10] == (local_before if instant == BEFORE_INSTANT else local_at)


# --------------------------------------------------------------------------------- tests

@pytest.mark.parametrize("phase", ["before", "at"])
@pytest.mark.parametrize("tz_id", [row[0] for row in TIMEZONES])
def test_closed_gap_day_saved_only_from_seventh_utc_midnight(tz_id, phase):
    """Contract 1/acceptance 1: one physical moment, three timezones, one verdict.

    Before 2024-01-08T00:00:00.000Z the SQLite row for the gap day must be absent; exactly
    from that UTC midnight it must exist with all six fields equal to the tape, in UTC,
    UTC+3 and UTC-5 alike.
    """
    _, tz, _, _, _ = TZ_BY_ID[tz_id]
    instant = BEFORE_INSTANT if phase == "before" else AT_INSTANT
    facts = _run_child({"scenario": "gap-day-boundary", "tz": tz, "instant": instant},
                       f"gap-boundary-{tz_id}-{phase}")
    _assert_clock_facts(facts, tz_id, instant)
    assert facts["source_requests"] >= 1, "the managed source must have served the day"
    assert facts["probe"]["integrity"] == "ok" and facts["probe"]["quick_check"] == "ok"
    expected = contract_gap_day_saved(instant)
    assert facts["row_present"] is expected, (
        f"gap day {GAP_DAY} row present={facts['row_present']} at the frozen {phase} instant "
        f"{instant} under TZ={tz_id}; the contract calendar rule says present={expected}")
    if expected:
        assert facts["mismatch"] == "", facts["mismatch"]
        assert facts["readback_mismatch"] == "", facts["readback_mismatch"]
        assert facts["readback_time_dtype"] == "datetime64[ms]"


@pytest.mark.parametrize("tz_id", [row[0] for row in TIMEZONES])
def test_full_closed_day_is_saved_immediately(tz_id):
    """Contract: a fully filled closed day can be saved right away (6 days here, < 7)."""
    _, tz, _, _, _ = TZ_BY_ID[tz_id]
    facts = _run_child({"scenario": "full-day-immediate", "tz": tz, "instant": BEFORE_INSTANT},
                       f"full-day-{tz_id}")
    _assert_clock_facts(facts, tz_id, BEFORE_INSTANT)
    assert facts["source_requests"] >= 1
    assert facts["row_present"] is True
    assert facts["mismatch"] == "", facts["mismatch"]


@pytest.mark.parametrize("tz_id", [row[0] for row in TIMEZONES])
def test_current_live_day_stays_out_of_sqlite(tz_id):
    """Contract: the current unfinished live day remains in the live cache."""
    _, tz, _, _, _ = TZ_BY_ID[tz_id]
    facts = _run_child({"scenario": "live-current-day", "tz": tz}, f"live-current-{tz_id}")
    _assert_clock_facts(facts, tz_id, LIVE_INSTANT)
    assert facts["source_requests"] >= 1
    assert facts["includes_current_day"] is True, "the live read must expose the current day"
    assert facts["reads_stable"] is True
    assert facts["presence"][LIVE_CURRENT_DAY] is False, (
        "the current live day leaked into SQLite instead of staying in the live cache")
    assert facts["presence"][LIVE_FULL_DAYS[0]] is True
    assert facts["presence"][LIVE_FULL_DAYS[1]] is True
    assert facts["mismatch"] == "", facts["mismatch"]


@pytest.mark.parametrize("tz_id", [row[0] for row in TIMEZONES])
def test_explicit_live_request_time_has_priority(tz_id):
    """Contract 2/acceptance 2: the passed live moment wins over a different system clock."""
    _, tz, _, _, _ = TZ_BY_ID[tz_id]
    facts = _run_child({"scenario": "explicit-live-priority", "tz": tz,
                        "system_instant": BEFORE_INSTANT}, f"explicit-priority-{tz_id}")
    _assert_clock_facts(facts, tz_id, BEFORE_INSTANT)
    _assert_clock_facts(facts, tz_id, AT_INSTANT, "clock_at_threshold")
    verdicts = facts["verdicts"]
    first = verdicts["explicit_at_over_earlier_system"]
    assert first["returned"] is True, (
        "the explicit live moment at the threshold was ignored while the system clock "
        "still showed the previous UTC date")
    assert first["row_present"] is True
    assert first["mismatch"] == "", first["mismatch"]
    assert first["readback_mismatch"] == "", first["readback_mismatch"]
    assert first["readback_time_dtype"] == "datetime64[ms]"
    second = verdicts["explicit_before_over_later_system"]
    assert second["returned"] is False and second["row_present"] is False, (
        "the system clock overrode the explicit earlier live moment: the passed request "
        "time must have priority")
    control = verdicts["write_capability_control"]
    assert control["returned"] is True and control["row_present"] is True
    assert control["mismatch"] == "", control["mismatch"]


def test_calendar_oracle_distinguishes_the_contract_rule_at_both_edges():
    """Scalar oracle sanity: the chosen instants discriminate 'exactly seven' (the contract
    allows the write at the threshold, a strict '> 7' rule would not) and expose every
    local-date reading that differs from the UTC date at the same physical moment."""
    assert contract_gap_day_saved(AT_INSTANT) is True       # exactly seven days: allowed
    assert contract_gap_day_saved(BEFORE_INSTANT) is False  # one millisecond earlier
    assert ((dt.date.fromisoformat(AT_INSTANT[:10]) - dt.date.fromisoformat(GAP_DAY)).days
            == 7)
    readings = {(tz_id, local_before, local_at)
                for tz_id, _, _, local_before, local_at in TIMEZONES}
    assert ("utc", "2024-01-07", "2024-01-08") in readings
    assert ("utc+3", "2024-01-08", "2024-01-08") in readings
    assert ("utc-5", "2024-01-07", "2024-01-07") in readings
    # UTC+3 shows the next calendar date before the UTC midnight (an early-write mutation),
    # UTC-5 still shows the previous calendar date at the UTC midnight (a late-write mutation).


if __name__ == "__main__":  # child entry point
    raise SystemExit(_child_main(sys.argv[1], sys.argv[2]))
