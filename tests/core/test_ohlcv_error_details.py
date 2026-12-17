"""Public OHLCV contracts with deterministic exchange transport and UTC clocks."""

from contextlib import ExitStack
from datetime import datetime
from types import SimpleNamespace
import traceback

import ccxt
import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.datasources import binance, ccxt as ccxt_adapter
from live_trading_indicators.datasources.online_source import OnlineSource
from live_trading_indicators.exceptions import (
    LTIException,
    LTIExceptionBadTimeParameter,
    LTIExceptionOutOfThePeriod,
    LTIExceptionQuotationDataNotFound,
    LTIExceptionTooManyEmptyBars,
)
from adapters.transport import Response
from live_bar_boundaries.helpers import Clock, HOUR, price_row, result_rows, utc

SYMBOL = "BTC/USDT"
DAY = "2022-07-01"
MIDNIGHT = utc(DAY)
DAY_END = utc("2022-07-01T23:59:59.999")
PERIOD_MESSAGE = "Time out of the work period"


def assert_details(error, reason, start, end, *, side=None, kind=None,
                   known=(None, None), observed=(None, None)):
    details = getattr(error, "details", None)
    assert details is not None, "public OHLCV failure must carry details"
    for field, expected in {
        "reason": reason,
        "side": side,
        "boundary_kind": kind,
    }.items():
        assert getattr(details, field) == expected, field
    for field, expected in {
        "requested_start": start,
        "requested_end": end,
        "known_start": known[0],
        "known_end": known[1],
        "observed_first": observed[0],
        "observed_last": observed[1],
    }.items():
        actual = getattr(details, field)
        if expected is None:
            assert actual is None, field
        else:
            assert isinstance(actual, np.datetime64), field
            assert actual.dtype == np.dtype("datetime64[ms]"), field
            assert actual == utc(expected), field


def assert_legacy(error, exact_type, message, **attributes):
    assert type(error) is exact_type
    assert isinstance(error, LTIException)
    assert error.args == (message,)
    assert str(error) == message
    assert error.__cause__ is None
    assert error.__context__ is None
    for field, expected in attributes.items():
        assert getattr(error, field) == expected, field


def hours(*labels):
    return [price_row(MIDNIGHT + hour * HOUR, 100 + hour, 9) for hour in labels]


def epoch(label):
    return int(utc(label).astype("int64"))


@pytest.fixture
def clock(monkeypatch):
    fixed = Clock("2024-01-10T12:30:20")
    fixed.install(monkeypatch)
    return fixed


@pytest.fixture(autouse=True)
def forbid_history_bounds(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("OHLCV queried history_bounds automatically")

    for cls in (lti.Indicators, OnlineSource, ccxt_adapter.CCXTSource, binance.BinanceSource):
        monkeypatch.setattr(cls, "history_bounds", fail, raising=False)


@pytest.fixture
def pool(clear_data):
    with ExitStack() as stack:
        def create(source="ccxt.binance", *dates, **options):
            config = {**clear_data, "print_log": False, "endpoints_required": True,
                      "request_trys": 2, "request_retry_delay": 0, **options}
            indicators = lti.Indicators(source, *dates, **config)
            stack.callback(indicators.source_data.sql_bars_cache.sl3base.close)
            return indicators

        yield create


@pytest.fixture
def wire(monkeypatch, clock):
    state = SimpleNamespace(calls=[], rows=[], failure=None, failure_since=None,
                            final_error=None, origin=None, sleeps=[])

    class Exchange:
        timeframes = {"1h": "1h", "6h": "6h", "1d": "1d"}

        def fetch_ohlcv(self, symbol, timeframe, since, limit, params=None):
            state.calls.append((symbol, timeframe, since, limit, params))
            if state.failure is not None and since >= state.failure_since:
                try:
                    raise OSError("socket closed by fixture")
                except OSError as cause:
                    error = state.failure("deterministic read failure")
                    state.final_error = error
                    try:
                        raise error from cause
                    except state.failure:
                        # Keep a reference to the original transport traceback tail.
                        state.origin = error.__traceback__
                        raise
            return [[epoch(row[0]), *row[1:]] for row in state.rows if epoch(row[0]) >= since][:limit]

    monkeypatch.setattr(ccxt, "binance", Exchange)
    monkeypatch.setattr(ccxt_adapter, "time", SimpleNamespace(sleep=state.sleeps.append))
    return state


def call(timeframe, since, limit):
    return SYMBOL, timeframe, epoch(since), limit, {}


def test_source_limit_2001_keeps_bad_time_handler_and_avoids_calls(pool, wire):
    indicators = pool()
    with pytest.raises(LTIExceptionBadTimeParameter) as raised:
        indicators.OHLCV(SYMBOL, "1h", 20010101, 20011231)

    value = "A very early date for ccxt.binance: 2001-01-01"
    assert_legacy(raised.value, LTIExceptionBadTimeParameter, f"Bad date or time value: {value}",
                  value=value)
    assert wire.calls == []
    assert_details(raised.value, "before_source_limit", "2001-01-01", "2001-12-31T23:59:59.999",
                   side="left", kind="source_limit", known=("2010-01-01", None))


def test_empty_ccxt_page_cannot_confirm_empty_window(pool, wire):
    indicators = pool()
    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        indicators.OHLCV(SYMBOL, "1h", 20110102, 20110102)

    value = raised.value
    assert_legacy(value, LTIExceptionQuotationDataNotFound,
                  "Quotation data not found! Symbol BTC/USDT, date 2011-01-02T00:00:00.000.",
                  symbol=SYMBOL, date=utc("2011-01-02"))
    assert wire.calls == [call("1h", "2011-01-02", 24)]
    assert_details(value, "unknown", "2011-01-02", "2011-01-02T23:59:59.999")


def test_bounded_binance_empty_window_keeps_quotation_handler(pool, monkeypatch, clock):
    # Fixture replays a bounded Binance-protocol response on the historical date.
    # Its configured technical limit is independent of the queried empty window.
    monkeypatch.setattr(binance, "HISTORY_START", "2010-01-01")
    urls = []

    def empty_klines(url, timeout=None):
        urls.append(url)
        return Response([])

    monkeypatch.setattr("urllib.request.urlopen", empty_klines)
    indicators = pool("binance")
    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        indicators.OHLCV("btcusdt", "1h", 20110102, 20110102)

    value = raised.value
    assert_legacy(value, LTIExceptionQuotationDataNotFound,
                  "Quotation data not found! Symbol btcusdt, date 2011-01-02T00:00:00.000.",
                  symbol="btcusdt", date=utc("2011-01-02"))
    assert urls == [
        "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1h&"
        f"startTime={epoch('2011-01-02')}&endTime={epoch('2011-01-03T00:59:59.999')}&limit=25"
    ]
    assert_details(value, "no_data", "2011-01-02", "2011-01-02T23:59:59.999")


def test_four_real_bars_fixed_rejects_and_flex_succeeds(pool, wire):
    previous = "2022-06-30"
    expected = [price_row(utc(previous) + hour * HOUR, 51 + hour, 0 if hour == 18 else 8)
                for hour in (0, 6, 12, 18)]
    wire.rows = expected + hours(0, 6, 12, 18)
    fixed = pool("ccxt.binance", DAY, DAY)
    flex = pool()
    with pytest.raises(LTIExceptionOutOfThePeriod) as raised:
        fixed.OHLCV(SYMBOL, "6h", previous, previous)
    assert_legacy(raised.value, LTIExceptionOutOfThePeriod, PERIOD_MESSAGE)
    assert wire.calls == [call("6h", DAY, 4)]
    result = flex.OHLCV(SYMBOL, "6h", previous, previous)
    assert result_rows(result) == expected
    assert result.time.dtype == np.dtype("datetime64[ms]")
    assert wire.calls == [call("6h", DAY, 4), call("6h", previous, 4)]
    assert_details(raised.value, "outside_work_period", previous, "2022-06-30T23:59:59.999",
                   side="left", kind="work_period", known=(MIDNIGHT, DAY_END))


@pytest.mark.parametrize("side,start,end", [
    ("right", "2022-07-01", "2022-07-02"),
    ("both", "2022-06-30", "2022-07-02"),
])
def test_fixed_reports_constructor_limits_and_intersecting_bars(pool, wire, side, start, end):
    wire.rows = hours(*range(24))
    fixed = pool("ccxt.binance", DAY, DAY)
    with pytest.raises(LTIExceptionOutOfThePeriod) as raised:
        fixed.OHLCV(SYMBOL, "1h", start, end)

    assert_legacy(raised.value, LTIExceptionOutOfThePeriod, PERIOD_MESSAGE)
    assert wire.calls == [call("1h", DAY, 24)]
    assert_details(raised.value, "outside_work_period", start, "2022-07-02T23:59:59.999",
                   side=side, kind="work_period", known=(MIDNIGHT, DAY_END),
                   observed=(wire.rows[0][0], wire.rows[-1][0]))


def test_flex_future_end_keeps_input_window_and_current_time(pool, wire, clock):
    clock.set("2022-07-01T12:30:20")
    wire.rows = hours(*range(13))
    flex = pool(with_incomplete_bar=True)
    with pytest.raises(LTIExceptionOutOfThePeriod) as raised:
        flex.OHLCV(SYMBOL, "1h", "2022-07-01T01:00", 20220702)

    assert_legacy(raised.value, LTIExceptionOutOfThePeriod, PERIOD_MESSAGE)
    assert wire.calls == [call("1h", DAY, 13)]
    assert_details(raised.value, "after_current_time", wire.rows[1][0], "2022-07-02T23:59:59.999",
                   side="right", kind="current_time", known=(None, clock.instant),
                   observed=(wire.rows[1][0], wire.rows[-1][0]))


def test_flex_end_today_and_sequential_windows_keep_successes(pool, wire, clock):
    clock.set("2022-07-02T23:45:00")
    today = "2022-07-02"
    wire.rows = hours(*range(24)) + [
        price_row(utc(today) + hour * HOUR, 200 + hour, 4) for hour in range(24)]
    flex = pool(with_incomplete_bar=True)
    assert result_rows(flex.OHLCV(SYMBOL, "1h", DAY, DAY)) == wire.rows[:24]
    assert result_rows(flex.OHLCV(SYMBOL, "1h", today, today)) == wire.rows[24:]
    assert result_rows(flex.OHLCV(SYMBOL, "1h", "2022-07-02T09:00", "2022-07-02T10:00")) == wire.rows[33:35]
    assert wire.calls == [call("1h", DAY, 24), call("1h", today, 24)]


def test_failed_second_flex_window_keeps_its_own_request(pool, wire):
    wire.rows = hours(*range(24))
    flex = pool()
    assert result_rows(flex.OHLCV(SYMBOL, "1h", DAY, DAY)) == wire.rows
    wire.failure = TimeoutError
    wire.failure_since = epoch("2022-07-02")
    with pytest.raises(TimeoutError) as raised:
        flex.OHLCV(SYMBOL, "1h", "2022-07-02T04:30", "2022-07-02T07:00")

    assert raised.value is wire.final_error
    assert wire.calls == [call("1h", DAY, 24), *([call("1h", "2022-07-02", 24)] * 2)]
    assert_details(raised.value, "read_failed", "2022-07-02T04:30", "2022-07-02T07:00:59.999")


@pytest.mark.parametrize("error_type", [TimeoutError, ccxt.NetworkError])
@pytest.mark.parametrize("accepted", [False, True], ids=["before-page", "after-page"])
def test_transport_failure_preserves_type_object_traceback_and_chain(pool, wire, error_type, accepted):
    # The page contains two quotes outside the caller's window and a real
    # zero-volume candle inside it. 02:00 and 04:00 are absent.
    zero_volume = price_row(MIDNIGHT + 3 * HOUR, 103, 0)
    wire.rows = [*hours(0, 1), zero_volume, *hours(5)]
    wire.failure = error_type
    wire.failure_since = epoch("2022-07-01T06:00" if accepted else DAY)
    fixed = pool("ccxt.binance", DAY, DAY, exchange_params={"limit": 4})
    with pytest.raises(error_type) as raised:
        fixed.OHLCV(SYMBOL, "1h", datetime(2022, 7, 1, 1), datetime(2022, 7, 1, 4))

    value = raised.value
    assert type(value) is error_type
    assert value is wire.final_error
    assert value.args == ("deterministic read failure",)
    assert str(value) == "deterministic read failure"
    assert type(value.__cause__) is OSError
    assert value.__cause__.args == ("socket closed by fixture",)
    assert value.__context__ is value.__cause__
    assert value.__suppress_context__ is True
    frames = list(traceback.walk_tb(value.__traceback__))
    assert [frame.f_code.co_name for frame, _ in frames].count("fetch_ohlcv") == 1
    tail = value.__traceback__
    while tail.tb_next is not None:
        tail = tail.tb_next
    assert tail is wire.origin
    expected_calls = [call("1h", DAY, 4)]
    if accepted:
        expected_calls += [call("1h", "2022-07-01T06:00", 4)]
    assert wire.calls == [*expected_calls, expected_calls[-1]]
    assert wire.sleeps == [0]
    assert_details(value, "read_failed", "2022-07-01T01:00", "2022-07-01T04:00",
                   observed=(wire.rows[1][0], zero_volume[0]) if accepted else (None, None))


def test_monthly_read_failure_has_no_daily_observed_edges(pool, wire):
    wire.rows = [price_row(utc(day), 111, 3) for day in ("2022-07-02", "2022-07-03")]
    wire.failure = TimeoutError
    wire.failure_since = epoch("2022-07-04")
    flex = pool(exchange_params={"limit": 2})
    with pytest.raises(TimeoutError) as raised:
        flex.OHLCV(SYMBOL, "1M", DAY, "2022-07-10")

    assert raised.value is wire.final_error
    assert wire.calls == [call("1d", DAY, 2), *([call("1d", "2022-07-04", 2)] * 2)]
    assert_details(raised.value, "read_failed", DAY, "2022-07-10T23:59:59.999")


def test_incomplete_internal_gap_excludes_out_of_window_and_empty_edges(pool, wire):
    # The request spans 02:00–05:00, with real quotes only at 03:00 and
    # 05:00. The latter has zero volume. Day-wide loading also sees 00,01…23.
    wire.rows = [price_row(MIDNIGHT + hour * HOUR, 100 + hour, 0 if hour == 5 else 9)
                 for hour in range(24) if hour not in (2, 4, 6)]
    fixed = pool("ccxt.binance", DAY, DAY, max_empty_bars_fraction=0)
    with pytest.raises(LTIExceptionTooManyEmptyBars) as raised:
        fixed.OHLCV(SYMBOL, "1h", datetime(2022, 7, 1, 2), datetime(2022, 7, 1, 5))

    last = utc("2022-07-01T23:00")
    assert_legacy(raised.value, LTIExceptionTooManyEmptyBars,
                  f"Too many empty bars: fraction 0.125, consecutive 1. Source ccxt.binance, symbol {SYMBOL}, timeframe 1h, date {MIDNIGHT} - {last}.",
                  source_name="ccxt.binance", symbol=SYMBOL, timeframe=lti.Timeframe.t1h,
                  first_bar_time=MIDNIGHT, end_bar_time=last, fraction=0.125, consecutive=1)
    assert wire.calls == [call("1h", DAY, 24)]
    assert_details(raised.value, "incomplete_coverage", "2022-07-01T02:00", "2022-07-01T05:00",
                   observed=("2022-07-01T03:00", "2022-07-01T05:00"))


def test_legacy_positional_constructors_still_work():
    assert_legacy(LTIExceptionBadTimeParameter("fixture"), LTIExceptionBadTimeParameter,
                  "Bad date or time value: fixture", value="fixture")
    assert_legacy(LTIExceptionOutOfThePeriod(), LTIExceptionOutOfThePeriod, PERIOD_MESSAGE)
    assert_legacy(LTIExceptionQuotationDataNotFound(SYMBOL, None), LTIExceptionQuotationDataNotFound,
                  "Quotation data not found! Symbol BTC/USDT, date None.", symbol=SYMBOL, date=None)


@pytest.mark.parametrize("restore", [False, True], ids=["nan-fill", "forward-close"])
def test_missing_tail_never_expands_observed_edges(pool, wire, restore):
    genuine = price_row(MIDNIGHT + 21 * HOUR, 121, 0)
    wire.rows = [*hours(*range(21)), genuine]
    fixed = pool("ccxt.binance", DAY, DAY, endpoints_required=False, restore_empty_bars=restore)
    with pytest.raises(LTIExceptionOutOfThePeriod) as raised:
        fixed.OHLCV(SYMBOL, "1h", "2022-07-01T21:00", "2022-07-02")

    assert_legacy(raised.value, LTIExceptionOutOfThePeriod, PERIOD_MESSAGE)
    expected_calls = [call("1h", DAY, 24), call("1h", "2022-07-01T22:00", 2)]
    assert wire.calls == expected_calls
    # Positive control on the same pool shows those two hours do exist in
    # the regular output grid, including forward-close when enabled.
    tail = fixed.OHLCV(SYMBOL, "1h", "2022-07-01T21:00")
    assert tail.time.tolist() == [utc(f"2022-07-01T{hour}:00").item() for hour in (21, 22, 23)]
    np.testing.assert_array_equal(tail.volume, [0, 0, 0])
    np.testing.assert_array_equal(tail.close, [genuine[4], *([genuine[4] if restore else np.nan] * 2)])
    assert wire.calls == expected_calls
    assert_details(raised.value, "outside_work_period", genuine[0], "2022-07-02T23:59:59.999",
                   side="right", kind="work_period", known=(MIDNIGHT, DAY_END),
                   observed=(genuine[0], genuine[0]))


@pytest.mark.parametrize("missing,side,error_hour,edges", [
    ((0,), "left", 0, (1, 23)),
    ((23,), "right", 23, (0, 22)),
    ((0, 23), "both", 0, (1, 22)),
])
def test_strict_endpoint_coverage_preserves_legacy_date(pool, wire, missing, side, error_hour, edges):
    wire.rows = hours(*(hour for hour in range(24) if hour not in missing))
    fixed = pool("ccxt.binance", DAY, DAY)
    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        fixed.OHLCV(SYMBOL, "1h")

    date = MIDNIGHT + error_hour * HOUR
    assert_legacy(raised.value, LTIExceptionQuotationDataNotFound,
                  f"Quotation data not found! Symbol {SYMBOL}, date {date}.",
                  symbol=SYMBOL, date=date)
    expected_calls = [call("1h", DAY, 24)]
    if 23 in missing:
        expected_calls.append(call("1h", "2022-07-01T23:00", 1))
    assert wire.calls == expected_calls
    observed = tuple(MIDNIGHT + hour * HOUR for hour in edges)
    assert_details(raised.value, "incomplete_coverage", MIDNIGHT, DAY_END, side=side,
                   observed=observed)


def test_cache_without_provenance_does_not_supply_observed_edges(pool, wire):
    # A prior process/version could have persisted repaired candles. Emulate
    # a cache with only the legacy OHLCV columns and no observation origin.
    fixed = pool("ccxt.binance", DAY, DAY, compression_type="no")
    db = fixed.source_data.sql_bars_cache.sl3base
    rows = hours(*range(24))
    # The two prices at the right are carried forward from the earlier close.
    prior_close = rows[21][4]
    for hour in (22, 23):
        rows[hour] = (rows[hour][0], prior_close, prior_close, prior_close, prior_close, 0)
    data = [np.array(column, dtype=dtype).tobytes()
            for column, dtype in zip(zip(*rows), ("datetime64[ms]",) + ("float64",) * 5)]
    db.execute("INSERT INTO quotes_legacy (source, symbol, timeframe, day, compression_type, "
               "time, open, high, low, close, volume) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               ("ccxt.binance", "btc/usdt", 3_600_000, int(MIDNIGHT.astype("datetime64[D]").astype("int64")),
                0, *data))

    with pytest.raises(LTIExceptionOutOfThePeriod) as raised:
        fixed.OHLCV(SYMBOL, "1h", "2022-07-01T22:00", "2022-07-02")

    assert_legacy(raised.value, LTIExceptionOutOfThePeriod, PERIOD_MESSAGE)
    assert result_rows(fixed.OHLCV(SYMBOL, "1h", "2022-07-01T22:00")) == rows[22:]
    assert wire.calls == []
    assert_details(raised.value, "outside_work_period", rows[22][0], "2022-07-02T23:59:59.999",
                   side="right", kind="work_period", known=(MIDNIGHT, DAY_END))


def test_surveyed_binance_subwindow_is_empty_despite_later_rows(pool, monkeypatch, clock):
    urls = []
    rows = [[epoch(row[0]), *row[1:]] for row in hours(*range(9, 24))]

    def klines(url, timeout=None):
        urls.append(url)
        return Response(rows)

    monkeypatch.setattr("urllib.request.urlopen", klines)
    fixed = pool("binance", DAY, DAY)
    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        fixed.OHLCV("btcusdt", "1h", DAY, "2022-07-01T08:00")

    assert_legacy(raised.value, LTIExceptionQuotationDataNotFound,
                  f"Quotation data not found! Symbol btcusdt, date {MIDNIGHT}.",
                  symbol="btcusdt", date=MIDNIGHT)
    assert len(urls) == 1
    assert f"startTime={epoch(DAY)}&endTime={epoch('2022-07-02T00:59:59.999')}&limit=25" in urls[0]
    assert_details(raised.value, "no_data", DAY, "2022-07-01T08:00:59.999")


@pytest.mark.parametrize("end,reason,limit", [("2022-07-31", "no_data", 32),
                                             ("2022-07-10", "unknown", 11)])
def test_synthetic_month_requires_complete_constituent_empty_proof(pool, monkeypatch, clock, end, reason, limit):
    urls = []

    def klines(url, timeout=None):
        urls.append(url)
        return Response([])

    monkeypatch.setattr("urllib.request.urlopen", klines)
    flex = pool("binance")
    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        flex.OHLCV("btcusdt", "1M", DAY, end)

    assert type(raised.value) is LTIExceptionQuotationDataNotFound
    assert raised.value.symbol == "btcusdt"
    assert raised.value.date == MIDNIGHT
    assert len(urls) == 1
    assert "interval=1d&" in urls[0] and urls[0].endswith(f"limit={limit}")
    assert_details(raised.value, reason, DAY, f"{end}T23:59:59.999")


def test_synthetic_month_with_real_daily_quotes_keeps_values(pool, monkeypatch, clock):
    urls = []
    days = [price_row(MIDNIGHT + np.timedelta64(day, "D"), 100 + day, 9) for day in range(31)]

    def klines(url, timeout=None):
        urls.append(url)
        return Response([[epoch(row[0]), *row[1:]] for row in days])

    monkeypatch.setattr("urllib.request.urlopen", klines)
    flex = pool("binance")
    bars = flex.OHLCV("btcusdt", "1M", DAY, "2022-07-31")

    assert result_rows(bars) == [(MIDNIGHT, 100, 134, 98, 133, 279)]
    assert len(urls) == 1
    assert "interval=1d&" in urls[0] and urls[0].endswith("limit=32")


@pytest.mark.parametrize("end,side", [("2022-07-01T10:00", "left"),
                                      ("2022-07-01T23:59:59.999", "both")])
def test_missing_side_is_relative_to_public_window(pool, wire, end, side):
    wire.rows = hours(*range(1, 23))
    fixed = pool("ccxt.binance", DAY, DAY)
    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        fixed.OHLCV(SYMBOL, "1h", DAY, end)

    assert_legacy(raised.value, LTIExceptionQuotationDataNotFound,
                  f"Quotation data not found! Symbol {SYMBOL}, date {MIDNIGHT}.",
                  symbol=SYMBOL, date=MIDNIGHT)
    assert wire.calls == [call("1h", DAY, 24), call("1h", "2022-07-01T23:00", 1)]
    last = min(utc(end), utc("2022-07-01T22:00"))
    parsed_end = "2022-07-01T10:00:59.999" if side == "left" else end
    assert_details(raised.value, "incomplete_coverage", DAY, parsed_end, side=side,
                   observed=("2022-07-01T01:00", last))


def test_legacy_cache_forward_close_does_not_prove_partial_coverage(pool, wire):
    fixed = pool("ccxt.binance", DAY, DAY, compression_type="no")
    db = fixed.source_data.sql_bars_cache.sl3base
    first = hours(0)[0]
    rows = [first, *((MIDNIGHT + hour * HOUR, *([first[4]] * 4), 0) for hour in range(1, 23)),
            (MIDNIGHT + 23 * HOUR, *([np.nan] * 4), 0)]
    data = [np.array(column, dtype=dtype).tobytes()
            for column, dtype in zip(zip(*rows), ("datetime64[ms]",) + ("float64",) * 5)]
    db.execute("INSERT INTO quotes_legacy (source, symbol, timeframe, day, compression_type, "
               "time, open, high, low, close, volume) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               ("ccxt.binance", "btc/usdt", 3_600_000, int(MIDNIGHT.astype("datetime64[D]").astype("int64")),
                0, *data))

    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        fixed.OHLCV(SYMBOL, "1h", "2022-07-01T22:00", "2022-07-01T23:00")

    last = utc("2022-07-01T23:00")
    assert_legacy(raised.value, LTIExceptionQuotationDataNotFound,
                  f"Quotation data not found! Symbol {SYMBOL}, date {last}.",
                  symbol=SYMBOL, date=last)
    assert wire.calls == []
    assert_details(raised.value, "unknown", "2022-07-01T22:00", "2022-07-01T23:00:59.999")


def test_adjacent_month_days_do_not_override_proven_empty_requested_month(pool, monkeypatch, clock):
    from urllib.parse import parse_qs, urlsplit

    urls = []
    days = [price_row(MIDNIGHT + np.timedelta64(day, "D"), 100 + day, 9) for day in range(14, 31)]

    def klines(url, timeout=None):
        urls.append(url)
        params = parse_qs(urlsplit(url).query)
        start, end = int(params["startTime"][0]), int(params["endTime"][0])
        return Response([[epoch(row[0]), *row[1:]] for row in days if start <= epoch(row[0]) <= end])

    monkeypatch.setattr("urllib.request.urlopen", klines)
    flex = pool("binance")
    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        flex.OHLCV("btcusdt", "1M", "2022-07-15", "2022-08-31")

    last = utc("2022-08-31")
    assert_legacy(raised.value, LTIExceptionQuotationDataNotFound,
                  f"Quotation data not found! Symbol btcusdt, date {last}.", symbol="btcusdt", date=last)
    assert len(urls) == 2
    assert urls[0].endswith("limit=49") and urls[1].endswith("limit=32")
    assert f"startTime={epoch('2022-08-01')}&" in urls[1]
    assert_details(raised.value, "no_data", "2022-07-15", "2022-08-31T23:59:59.999")


@pytest.mark.parametrize("payload,reason", [({}, "unknown"), ("", "unknown"), ([], "no_data")])
def test_empty_binance_non_array_cannot_confirm_absence(pool, monkeypatch, clock, payload, reason):
    urls = []

    def klines(url, timeout=None):
        urls.append(url)
        return Response(payload)

    monkeypatch.setattr("urllib.request.urlopen", klines)
    flex = pool("binance")
    with pytest.raises(LTIExceptionQuotationDataNotFound) as raised:
        flex.OHLCV("btcusdt", "1h", DAY, DAY)

    assert_legacy(raised.value, LTIExceptionQuotationDataNotFound,
                  f"Quotation data not found! Symbol btcusdt, date {MIDNIGHT}.", symbol="btcusdt", date=MIDNIGHT)
    assert len(urls) == 1 and urls[0].endswith("limit=25")
    assert_details(raised.value, reason, DAY, DAY_END)


@pytest.mark.parametrize("layout,observed", [
    ("mixed", ("2022-07-01T00:00", "2022-07-01T02:00")),
    ("all-bad", (None, None)),
    ("misaligned", ("2022-07-01T02:00", "2022-07-01T02:00")),
])
def test_timeout_after_mixed_page_retains_only_valid_rows(pool, wire, monkeypatch, layout, observed):
    rows = [[epoch(row[0]), *row[1:]] for row in hours(0, 1, 2)]
    rows[0][-1] = 0
    rows[1][4] = "bad-close"
    if layout == "all-bad":
        for row in rows:
            row[4] = "bad-close"
    elif layout == "misaligned":
        rows[0][0] += 1_800_000
    calls = []
    failure = TimeoutError("mixed page timeout")

    def fetch(symbol, timeframe, since, limit, params=None):
        calls.append((symbol, timeframe, since, limit, params))
        if len(calls) == 1:
            return rows
        raise failure

    fixed = pool("ccxt.binance", DAY, DAY, request_trys=1, exchange_params={"limit": 3})
    monkeypatch.setattr(fixed.source_data.online_source.exchange, "fetch_ohlcv", fetch)
    with pytest.raises(TimeoutError) as raised:
        fixed.OHLCV(SYMBOL, "1h")

    assert raised.value is failure
    assert raised.value.args == ("mixed page timeout",)
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert calls == [call("1h", DAY, 3), call("1h", "2022-07-01T03:00", 3)]
    assert wire.calls == []
    assert_details(raised.value, "read_failed", DAY, DAY_END, observed=observed)


@pytest.mark.parametrize("field", range(1, 6), ids=["open", "high", "low", "close", "volume"])
@pytest.mark.parametrize("layout", ["all-nested", "one-scalar", "one-nested"])
def test_timeout_after_nested_page_preserves_exception_and_scalar_observations(
        pool, wire, monkeypatch, field, layout):
    rows = [[epoch(row[0]), *row[1:]] for row in hours(0, 1, 2)]
    rows[1][-1] = 0  # A genuine zero-volume candle remains admissible.
    for index, row in enumerate(rows):
        if layout == "all-nested" or (layout == "one-scalar" and index != 1) or (
                layout == "one-nested" and index == 1):
            row[field] = [row[field]]
    calls = []
    failure = TimeoutError("interrupted page")
    cause = OSError("transport cause")
    transport_traceback = None

    def fetch(symbol, timeframe, since, limit, params=None):
        nonlocal transport_traceback
        calls.append((symbol, timeframe, since, limit, params))
        if len(calls) == 1:
            return rows
        try:
            raise cause
        except OSError:
            try:
                raise failure from cause
            except TimeoutError:
                transport_traceback = failure.__traceback__
                raise

    fixed = pool("ccxt.binance", DAY, DAY, request_trys=1, exchange_params={"limit": 3})
    monkeypatch.setattr(fixed.source_data.online_source.exchange, "fetch_ohlcv", fetch)
    with pytest.raises(TimeoutError) as raised:
        fixed.OHLCV(SYMBOL, "1h", "2022-07-01T01:00", "2022-07-01T04:00")

    assert raised.value is failure and raised.value.args == ("interrupted page",)
    assert str(raised.value) == "interrupted page"
    assert raised.value.__cause__ is cause and raised.value.__context__ is cause
    tail = raised.value.__traceback__
    while tail.tb_next is not None:
        tail = tail.tb_next
    assert tail is transport_traceback
    assert calls == [call("1h", DAY, 3), call("1h", "2022-07-01T03:00", 3)]
    assert wire.calls == []
    observed = {"all-nested": (None, None),
                "one-scalar": ("2022-07-01T01:00", "2022-07-01T01:00"),
                "one-nested": ("2022-07-01T02:00", "2022-07-01T02:00")}[layout]
    assert_details(raised.value, "read_failed", "2022-07-01T01:00", "2022-07-01T04:00:59.999",
                   observed=observed)


@pytest.mark.parametrize("width", [1, 2])
def test_nested_binance_page_preserves_paginator_error(pool, monkeypatch, clock, width):
    from live_trading_indicators.timeframe import Timeframe

    Clock("2024-03-10T14:30:00").install(monkeypatch)
    start = "2024-02-01"
    payload = [[[value] * width for value in (epoch(start) + hour * 3_600_000, 100, 105, 95, 102, 7)]
               for hour in range(3)]
    calls = []
    origin = {}
    begin_of_tf = Timeframe.begin_of_tf

    def capture_paginator_error(timeframe, value):
        try:
            return begin_of_tf(timeframe, value)
        except ValueError as error:
            tail = error.__traceback__
            while tail.tb_next is not None:
                tail = tail.tb_next
            origin.update(error=error, tail=tail)
            raise

    def klines(url, timeout=None):
        calls.append(url)
        return Response(payload)

    monkeypatch.setattr(Timeframe, "begin_of_tf", capture_paginator_error)
    monkeypatch.setattr("urllib.request.urlopen", klines)
    fixed = pool("binance", start, start, request_trys=1)
    with pytest.raises(ValueError) as raised:
        fixed.OHLCV("btcusdt", "1h", start + "T01:00", start + "T04:00")

    assert raised.value.args == ("Could not convert object to NumPy datetime",)
    assert str(raised.value) == "Could not convert object to NumPy datetime"
    assert raised.value is origin["error"]
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    tail = raised.value.__traceback__
    while tail.tb_next is not None:
        tail = tail.tb_next
    assert tail is origin["tail"]
    assert tail.tb_frame.f_code is begin_of_tf.__code__
    assert len(calls) == 1 and calls[0].endswith("limit=25")
    assert_details(raised.value, "read_failed", start + "T01:00", start + "T04:00:59.999")
