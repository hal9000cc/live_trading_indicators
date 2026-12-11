import numpy as np
import pandas as pd

import live_trading_indicators as lti


def test_mfi_with_flat_prices_and_zero_volume():
    prices = np.array([10, 10, 10, 12, 8, 7, 9, 10, 11, 12], dtype=float)
    frame = pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=len(prices), freq='min'),
        'open': prices, 'high': prices, 'low': prices, 'close': prices,
        'volume': [1., 1., 1., 1., 1., 1., 1., 0., 0., 1.],
    })
    pool = lti.Indicators(frame)
    with np.errstate(divide='raise', invalid='raise'):
        values = pool.MFI(period=2).mfi

    expected = [np.nan, np.nan, np.nan, 100., 60., 0., 56.25, 100., np.nan, 100.]
    np.testing.assert_array_equal(values, expected)
