import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pytest
import live_trading_indicators as lti
from .inputs import INDICATOR_PARAMS

PLOT_INDICATORS = [name for name in lti.indicators_list() if name != 'VolumeClusters']


def save_and_check(fig, filename):
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) >= 2
        assert fig.axes[0].patches  # Actual OHLC candles, not a blank image.
        assert fig.axes[1].patches  # Actual volume bars.
        fig.savefig(filename)
        assert filename.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
        assert filename.stat().st_size > 1000
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_plot(local_frame, tmp_path):
    indicators = lti.Indicators(local_frame)
    out = indicators.OHLCV()
    fig = out.plot()
    # Compare candle-body bottoms/heights and volume heights to known inputs.
    for axis, expected in [(fig.axes[0], np.minimum(local_frame.open, local_frame.close)),
                           (fig.axes[1], local_frame.volume)]:
        # Plotting groups rising and falling candles, in that order.
        up = local_frame.close > local_frame.open
        patches = axis.patches[:len(out)]
        ordered = np.r_[expected[up], expected[~up]]
        observed = [p.get_y() if axis is fig.axes[0] else p.get_height() for p in patches]
        np.testing.assert_array_equal(observed, ordered)
    save_and_check(fig, tmp_path / 'ohlcv.png')


@pytest.mark.parametrize('name', PLOT_INDICATORS)
def test_plot_all(local_frame, binance_http, tmp_path, name):
    # OHLCVM needs two real timeframes; HTTP is local, LTI builds both outputs.
    if name == 'OHLCVM':
        indicators = lti.Indicators('binance', '2022-07-01', '2022-07-06')
        out = indicators.get_indicator(name)('ethusdt', '1h', '2022-07-03', '2022-07-06')
    else:
        indicators = lti.Indicators(local_frame)
        begin = local_frame.time.iloc[48].to_datetime64().astype('datetime64[ms]')
        out = indicators.get_indicator(name)(begin, **INDICATOR_PARAMS.get(name, {}))
        np.testing.assert_array_equal(out.time, local_frame.time.iloc[48:].to_numpy(dtype='datetime64[ms]'))
    assert len(out) > 0
    save_and_check(out.plot(), tmp_path / f'{name}.png')
