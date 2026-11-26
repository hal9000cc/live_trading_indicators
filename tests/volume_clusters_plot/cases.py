"""Raw offline source tapes and handwritten expectations for the public API."""

from dataclasses import dataclass

import numpy as np

from support.source import FIELDS

SYMBOL = "task054"
DAY = "2024-01-08"
DAY_MS = np.datetime64(DAY, "ms")
MINUTE = np.timedelta64(1, "m")
HOUR = np.timedelta64(1, "h")

# Per 15-minute OHLCV: a traded point contributes all its volume to one bin.
# A's first range contributes 3 units below 102 and 6 at or above 102.
# B's first range contributes 3 below 207 and 6 at or above 207.
RANGE_A = ((100, 104, 100, 102, 9), (101, 101, 101, 101, 3),
           (103, 103, 103, 103, 6), (104, 104, 104, 104, 0))
RANGE_B = ((210, 210, 204, 207, 9), (205, 205, 205, 205, 3),
           (206, 206, 206, 206, 0), (204, 204, 204, 204, 0))
ZERO_BIN = ((100, 104, 100, 104, 0), (104, 104, 104, 104, 300),
            (103, 103, 103, 103, 0), (104, 104, 104, 104, 0))
ALL_ZERO = tuple((*bar[:4], 0) for bar in RANGE_A)
FLAT = ((151, 151, 151, 151, 3), (151, 151, 151, 151, 6),
        (151, 151, 151, 151, 9), (151, 151, 151, 151, 12))
HOUR_A = (100, 104, 100, 104, 18)
HOUR_B = (210, 210, 204, 204, 12)
HOUR_ZERO_BIN = (100, 104, 100, 104, 300)
HOUR_ALL_ZERO = (100, 104, 100, 104, 0)
HOUR_FLAT = (151, 151, 151, 151, 30)


@dataclass(frozen=True)
class Case:
    tape: dict
    expected: dict
    ends: tuple
    timeframe: str = "1h"
    low: str = "15m"
    bars_on_bins: int = 2
    start: str = DAY
    end: str | None = DAY
    now: str | None = None

    def read(self, pool, symbol=SYMBOL):
        return pool.VolumeClusters(symbol, self.timeframe, timeframe_low=self.low,
                                   bars_on_bins=self.bars_on_bins)


def expected_rows(hours, edges, weights, peak):
    return {
        **dict(zip(FIELDS, zip(*hours))),
        "clusters_price": edges, "clusters_volume": weights, "mv_price": peak,
    }


def hourly():
    # One completed day for real SQLite persistence. The visible selection
    # is independently specified below. Its final bar supplies a larger max
    # which must disappear from the color scale after slicing it out.
    raw = [RANGE_A, RANGE_B, ZERO_BIN] + [RANGE_A] * 21
    candles = [HOUR_A, HOUR_B, HOUR_ZERO_BIN] + [HOUR_A] * 21
    hours = tuple((DAY_MS + i * HOUR, *bar) for i, bar in enumerate(candles))
    quarter_hours = tuple((DAY_MS + i * HOUR + j * 15 * MINUTE, *bar)
                          for i, group in enumerate(raw) for j, bar in enumerate(group))
    expected = expected_rows(
        hours[:3], [(100, 102, 104), (204, 207, 210), (100, 102, 104)],
        [(6, 12), (6, 6), (0, 300)], [103, 205.5, 103],
    )
    return Case({"1h": hours, "15m": quarter_hours}, expected,
                tuple(DAY_MS + i * HOUR for i in (1, 2, 3)))


def monthly():
    # Jan and leap-year Feb have 31 and 29 days. All daily bars contribute
    # one unit below the midpoint, two at the upper endpoint.
    start = np.datetime64("2024-01-01", "ms")
    february = np.datetime64("2024-02-01", "ms")
    march = np.datetime64("2024-03-01", "ms")
    days = np.arange(start, march, np.timedelta64(1, "D"))
    tape = {"1d": tuple((time, 11, 14, 10, 14, 3) for time in days)}
    expected = expected_rows(
        [(start, 11, 14, 10, 14, 93), (february, 11, 14, 10, 14, 87)],
        [(10, 12, 14), (10, 12, 14)], [(31, 62), (29, 58)], [13, 13],
    )
    return Case(tape, expected, (february, march), "1M", "1d", 14,
                start="2024-01-01", end="2024-02-29")


def live():
    # At 01:21 only the first two 15-minute openings in the second hour
    # are observable. The missing remainder is not replaced with future
    # sentinel prices or volume. The visible hour still ends at 02:00.
    raw = RANGE_A + RANGE_B[:2] + ((999, 999, 999, 999, 999),)
    quarters = tuple((DAY_MS + i * 15 * MINUTE, *bar) for i, bar in enumerate(raw))
    hours = ((DAY_MS, *HOUR_A), (DAY_MS + HOUR, 210, 210, 204, 205, 12))
    expected = expected_rows(
        hours, [(100, 102, 104), (204, 207, 210)], [(6, 12), (6, 6)], [103, 205.5],
    )
    return Case({"15m": quarters, "1h": hours}, expected, (DAY_MS + HOUR, DAY_MS + 2 * HOUR),
                end=None, now="2024-01-08T01:21:00")


def single(kind):
    raw, candle, edges, weights, peak = {
        "constant": (FLAT, HOUR_FLAT, (151, 151, 151), (0, 30), 151),
        "all-zero": (ALL_ZERO, HOUR_ALL_ZERO, (100, 102, 104), (0, 0), 101),
    }[kind]
    quarters = tuple((DAY_MS + i * 15 * MINUTE, *bar) for i, bar in enumerate(raw))
    hours = ((DAY_MS, *candle),)
    return Case({"15m": quarters, "1h": hours},
                expected_rows(hours, [edges], [weights], [peak]), (DAY_MS + HOUR,),
                end=f"{DAY}T00:59:59.999")


def assert_values(out, expectation):
    for field, expected in expectation.items():
        np.testing.assert_array_equal(out.data[field], expected, err_msg=field)


def open_pool(case, database, *, symbol=SYMBOL):
    from types import ModuleType

    import live_trading_indicators as lti

    from support.source import LocalSource, SOURCE_ID

    source = LocalSource([{(symbol, tf): rows for tf, rows in case.tape.items()}],
                         history_start=case.start)
    for column_set in source.states[0].values():
        for column in column_set:
            column.setflags(write=False)
    adapter = ModuleType(f"live_trading_indicators.datasources.{SOURCE_ID}")
    adapter.get_source = lambda config, datasource_id, exchange_params: source
    pool = lti.Indicators(adapter, case.start, case.end, with_incomplete_bar=case.now is not None,
                          quotation_database=str(database), compression_type="no", print_log=False)
    return pool, source


def missing_input(pool, case):
    """An explicitly synthetic renderer input, independent of computed outputs."""
    import live_trading_indicators as lti
    from live_trading_indicators.drawing_metadata import DrawingDeclaration, OHLCV_OUTPUTS, Output, PRICE_OUTPUT

    # Native VolumeClusters cannot emit an allowed_nan result. Exercise the
    # renderer's declared NaN path without editing the true public result.
    declaration = DrawingDeclaration({
        **OHLCV_OUTPUTS, "clusters_price": PRICE_OUTPUT, "mv_price": PRICE_OUTPUT,
        "clusters_volume": Output(unit="volume", scale="volume"),
    }, ({"kind": "volume_clusters", "edges": "clusters_price",
         "weights": "clusters_volume", "peak": "mv_price"},))
    expected = {
        **case.expected, "clusters_volume": [(0, 12), (np.nan, np.nan), (6, 0)],
        "mv_price": [103, np.nan, 101],
    }
    out = lti.IndicatorData({
        **{key: np.array(value) for key, value in expected.items()},
        "indicators": pool, "name": "VolumeClusters", "symbol": SYMBOL,
        "timeframe": lti.Timeframe.cast("1h"), "allowed_nan": True,
    }, drawing=declaration)
    return out, expected
