import numpy as np
import pytest

from live_trading_indicators.exceptions import (
    LTIExceptionBadTimeParameter, LTIExceptionQuotationDataNotFound, LTIExceptionTimeBeginLaterTimeEnd,
    LTIExceptionTooManyEmptyBars,
)
from assertions import assert_rows


@pytest.mark.parametrize("restore", [False, True])
def test_gap_repair_and_cache_restart(clock, local_source, pools, restore):
    rows = [("2025-01-01T00", 10, 12, 9, 11, 3), ("2025-01-01T02", 12, 15, 10, 14, 6)]
    source = local_source([{("test", "1h"): rows}])
    gap = ("2025-01-01T01", *( [11] * 4 if restore else [np.nan] * 4 ), 0)
    expected = [rows[0], gap, rows[1]]
    for _ in range(2):
        pool = pools("2025-01-01T00:00:00", "2025-01-01T02:59:59", restore_empty_bars=restore)
        assert_rows(pool.OHLCV("test", "1h"), expected)
    assert len(source.requests) == 1


@pytest.mark.parametrize("policy", ["restore", "endpoints", "fraction", "consecutive"])
def test_empty_range_is_not_silently_accepted(clock, local_source, pools, policy):
    source = local_source([{("test", "1d"): []}])
    options, error = {
        "restore": ({}, LTIExceptionQuotationDataNotFound),
        "endpoints": ({"endpoints_required": True}, LTIExceptionQuotationDataNotFound),
        "fraction": ({"max_empty_bars_fraction": 0}, LTIExceptionTooManyEmptyBars),
        "consecutive": ({"max_empty_bars_consecutive": 0}, LTIExceptionTooManyEmptyBars),
    }[policy]
    with pytest.raises(error):
        pools("2025-01-01", "2025-01-02", **options).OHLCV("test", "1d")
    assert len(source.requests) == 1


def test_invalid_range_boundaries(clock, local_source, pools):
    source = local_source([{("test", "1d"): []}])
    with pytest.raises(LTIExceptionTimeBeginLaterTimeEnd):
        pools("2025-01-02", "2025-01-01")
    pool = pools()
    with pytest.raises(LTIExceptionBadTimeParameter):
        pool.OHLCV("test", "1d")
    with pytest.raises(LTIExceptionTimeBeginLaterTimeEnd):
        pool.OHLCV("test", "1d", "2025-01-02", "2025-01-01")
    live = pools("2025-01-11")
    with pytest.raises(LTIExceptionBadTimeParameter):
        live.OHLCV("test", "1d")
    assert source.requests == []
