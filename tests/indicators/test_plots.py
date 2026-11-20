"""Original indicator-specific plot calls, with PNG assertions and no GUI."""
import matplotlib.pyplot as plt
import numpy as np
import pytest

import live_trading_indicators as lti
from .test_manual import known_frame


@pytest.mark.parametrize('name,parameters,rows,step', [
    ('ADL', {'ma_period': 2}, 7*24, '1h'),
    ('ADL', {'ma_period': 10}, 2*24, '1h'),
    # Original BollingerBands plot accepted sma_period but always called period14.
    ('BollingerBands', {'period': 14, 'deviation': 2}, 7*24, '1h'),
    ('BollingerBands', {'period': 14, 'deviation': 2}, 3*24, '1h'),
    ('Ichimoku', {}, 197, '1d'),
    ('Stochastic', {}, 5*24, '1h'),
    ('Stochastic', {}, 5*24, '1h'),
    *[('ZigZag', {'delta': .02, 'depth': depth, 'end_points': end}, 48, '1h')
      for depth in [1, 2, 3, 4, 5, 5] for end in [False, True]],
])
def test_indicator_plot(name, parameters, rows, step, tmp_path):
    frame = known_frame(rows, step)
    pool = lti.Indicators(frame)
    result = getattr(pool, name)(**parameters)
    np.testing.assert_array_equal(result.time, frame.time.to_numpy())
    try:
        result.plot()
        figures = [plt.figure(number) for number in plt.get_fignums()]
        assert figures
        assert any(axis.lines or axis.patches or axis.collections
                   for figure in figures for axis in figure.axes)
        for i, figure in enumerate(figures):
            target = tmp_path/f'{name}-{i}.png'
            figure.savefig(target)
            assert target.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    finally:
        plt.close('all')
