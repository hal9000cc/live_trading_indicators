"""Real exchange smoke tests. Collection creates no clients and makes no I/O."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import platform
import re
import subprocess

import numpy as np
import pytest


# Static source IDs are the wire contract, independent of pytest node names.
MATRIX = [
    ('binance_spot', 'binance', 'ethusdt'),
    ('binance_usdm', 'binance', 'um/ethusdt'),
    ('binance_coinm', 'binance', 'cm/ethusd_perp'),
    ('ccxt_binance', 'ccxt.binance', 'ETH/USDT'),
    ('ccxt_binanceusdm', 'ccxt.binanceusdm', 'ETH/USDT:USDT'),
    ('ccxt_binancecoinm', 'ccxt.binancecoinm', 'ETH/USD:ETH'),
    ('ccxt_bybit', 'ccxt.bybit', 'ETH/USDT:USDT'),
    ('ccxt_bitget', 'ccxt.bitget', 'ETH/USDT'),
]


def record_provenance(request, source_id):
    import ccxt
    import live_trading_indicators as lti

    root = Path(__file__).resolve().parents[2]
    commit = subprocess.check_output(
        ['git', '-C', str(root), 'rev-parse', '--verify', 'HEAD'], text=True).strip()
    assert re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', commit), commit
    # pytest serializes user_properties per testcase under both xunit1/xunit2.
    # Unlike record_property(), this does not issue an xunit2 warning.
    request.node.user_properties.extend([
        ('lti_commit', commit), ('lti_source', source_id),
        ('python_version', platform.python_version()), ('lti_version', lti.__version__),
        ('ccxt_version', ccxt.__version__),
        ('run_utc', datetime.now(timezone.utc).isoformat()),
    ])


@pytest.mark.network
@pytest.mark.parametrize('source_id,datasource,symbol', MATRIX, ids=[item[0] for item in MATRIX])
def test_exchange_smoke(request, clear_data, source_id, datasource, symbol):
    import live_trading_indicators as lti

    record_provenance(request, source_id)
    # Six closed hourly candles from yesterday; at most one day is downloaded.
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    start = np.datetime64(yesterday, 'ms')
    end = start + np.timedelta64(5, 'h')
    indicators = lti.Indicators(
        datasource, start, end, request_timeout=15, request_trys=1,
        restore_empty_bars=False, max_empty_bars_consecutive=0,
        max_empty_bars_fraction=0, **clear_data)
    bars = indicators.OHLCV(symbol, '1h')

    expected_time = start + np.arange(6) * np.timedelta64(1, 'h')
    np.testing.assert_array_equal(bars.time, expected_time)
    assert bars.time.dtype == np.dtype('datetime64[ms]')
    assert np.all(np.diff(bars.time) > np.timedelta64(0, 'ms'))
    for field in (bars.open, bars.high, bars.low, bars.close, bars.volume):
        assert field.dtype == np.dtype('float64')
        assert np.isfinite(field).all()
        assert field.shape == (6,)
    assert (bars.low > 0).all()
    assert (bars.volume >= 0).all()
    assert (bars.low <= np.minimum(bars.open, bars.close)).all()
    assert (bars.high >= np.maximum(bars.open, bars.close)).all()
    assert (bars.high >= bars.low).all()
