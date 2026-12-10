import gc
import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pytest
import weakref
import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIException
from .inputs import INDICATOR_PARAMS

PLOT_INDICATORS = [name for name in lti.indicators_list() if name != 'VolumeClusters']
CMF_PERIOD = 6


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


def test_plot_survives_gc_while_owner_alive(local_frame, tmp_path):
    """Explicitly forced full collection must not separate a live owner from its result.

    The interval between the indicator call and plot() is the one that used to depend
    on the accidental timing of the cyclic collector: here it is closed by an explicit
    gc.collect(), so a pass proves survival, not luck.
    """
    indicators = lti.Indicators(local_frame, print_log=False)
    out = indicators.CMF(period=CMF_PERIOD)
    assert out.indicators() is indicators, 'the result must hold a live weakref to its owner'
    gc.collect()
    assert out.indicators() is indicators, 'a bound owner must survive an explicit collection'
    try:
        fig = out.plot()
        assert len(fig.axes) >= 3, 'CMF must add its own panel to the figure'
        save_and_check(fig, tmp_path / 'cmf-live-owner.png')
    finally:
        plt.close('all')


def test_plot_reports_destroyed_owner_after_release(local_frame):
    """Pin the weakref ownership model: a released owner must surface the known diagnostic failure.

    After the last strong reference to the pool is gone and collected, plot() has to
    raise the documented LTIException; a blank or silently successful plot would mean
    the result grew a hidden strong reference to its owner.
    """
    indicators = lti.Indicators(local_frame, print_log=False)
    out = indicators.CMF(period=CMF_PERIOD)
    owner_ref = weakref.ref(indicators)
    gc.collect()
    assert out.indicators() is indicators, 'the owner must stay alive while it is bound'
    del indicators
    gc.collect()
    assert owner_ref() is None, 'a released owner must be reclaimed by gc.collect()'
    assert out.indicators() is None, 'the result weakref must die with its owner'
    try:
        with pytest.raises(LTIException, match='has been destroyed'):
            out.plot()
    finally:
        # The plot allocates its figure before it dereferences the owner, so a failed
        # plot leaves that figure registered with pyplot and it must be drained here.
        damaged = plt.get_fignums()
        plt.close('all')
    assert damaged, 'the failed plot was expected to leave its allocated figure behind'
    assert not plt.get_fignums(), 'a failed plot must not leak figures into later tests'


def test_plot_scope_end_releases_owners_and_figures(local_frame):
    """No library or pyplot state may keep pools and results alive beyond their scope.

    A pool created and used entirely inside a nested scope must be dead by weakref
    after one explicit collection: there is no registry to leak into, and its closed
    figure must not be left open for the next test.
    """
    owner_refs = []
    result_refs = []

    def use_cmf():
        indicators = lti.Indicators(local_frame, print_log=False)
        out = indicators.CMF(period=CMF_PERIOD)
        owner_refs.append(weakref.ref(indicators))
        result_refs.append(weakref.ref(out))
        try:
            out.plot()
        finally:
            plt.close('all')

    gc.collect()
    use_cmf()
    gc.collect()
    assert not plt.get_fignums(), 'a closed plot must not leave a figure open'
    assert all(ref() is None for ref in owner_refs), 'an indicator pool outlived its scope'
    assert all(ref() is None for ref in result_refs), 'an indicator result outlived its scope'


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
