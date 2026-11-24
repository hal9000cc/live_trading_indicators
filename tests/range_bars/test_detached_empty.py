"""A historical Range indicator result can outlive the series that produced it."""

from copy import deepcopy
import gc
from operator import methodcaller
import weakref

import numpy as np
import pytest

from live_trading_indicators.exceptions import LTIExceptionEmptyBarData

from test_historical_horizon import MINUTE, PREFIX, START, SYMBOL, WIDTH, flat_tape


@pytest.mark.parametrize('operation', [methodcaller('copy'), lambda out: out[0:0]],
                         ids=['copy', 'slice'])
def test_empty_sma_keeps_metadata_after_owner_is_collected(operation, offline_pools):
    pool = offline_pools(flat_tape(70))
    owner = pool.range_bars(SYMBOL, range_size=WIDTH)
    end = START + PREFIX * MINUTE
    full = owner.SMA(period=20)
    warmed = owner.SMA(end, end, period=20)
    assert len(warmed) == 1
    assert np.isfinite(warmed.sma[0])

    empty = owner.SMA(end + np.timedelta64(1, 'ms'), end + np.timedelta64(2, 'ms'), period=20)
    assert len(empty) == 0 and not empty.is_live
    assert empty.indicators() is owner
    expected_drawing = deepcopy(full.drawing_metadata())
    assert expected_drawing
    expected_output = ({'name': 'sma', 'type': 'as_source', 'range': 'as_source'},)
    expected_metadata = {
        'parameters': {'period': 20, 'value': 'close'},
        'output_series': expected_output,
        'name': 'SMA',
        'symbol': SYMBOL,
        'timeframe': full.timeframe,
        'source': full.source,
        'allowed_nan': True,
    }

    owner_ref, pool_ref = weakref.ref(owner), weakref.ref(pool)
    del owner, pool, full, warmed
    gc.collect()
    assert owner_ref() is None and pool_ref() is None
    assert empty.indicators() is None

    detached = operation(empty)
    assert detached is not empty
    for result in (empty, detached):
        assert len(result) == 0
        assert result.first_bar_time is None and result.end_bar_time is None
        assert result.indicators() is None and not result.is_live
        assert set(result.data_keys()) == {'time', 'sma'}
        assert result.time.shape == result.sma.shape == (0,)
        assert result.time.dtype == np.dtype('datetime64[ms]')
        assert result.sma.dtype == np.dtype('float64')
        assert {key: result.data[key] for key in expected_metadata} == expected_metadata
        assert result.drawing_metadata() == expected_drawing


def test_non_live_timeframe_sma_still_rejects_empty_slice(offline_pools):
    pool = offline_pools(flat_tape(70))
    sma = pool.SMA(period=20)
    assert not sma.is_live and np.isfinite(sma.sma[25])
    with pytest.raises(LTIExceptionEmptyBarData):
        sma[25:25]
