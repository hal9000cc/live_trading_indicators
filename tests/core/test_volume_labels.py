"""TASK-032 independent regressions for volume axis labels.

Every expected string below is a literal transcribed from the approved contract
(docs/tasks/external-review-nov21.md, section TASK-032) and never derived from the
production formatter:

  volume_major_formatter prints 0 as '0'. For a non-zero integer it picks the largest
  of the units G (10**9), M (10**6), K (10**3) that divides the value without a
  remainder and prints the integer quotient with that suffix. All other integers are
  shown in full, keeping the sign (no 'K'). Fractional values keep the previous
  numeric representation without a suffix. Only the volume axis label format changes;
  volume values themselves are never rescaled.
"""
import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
from matplotlib.ticker import ScalarFormatter
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.plotting import volume_major_formatter

# (value, expected label) — literals from the contract, one row per rule branch.
CONTRACT_CASES = [
    (0, '0'),
    (1, '1'),
    (1.5, '1.5'),
    (500, '500'),
    (1000, '1K'),
    (1500, '1500'),
    (1_000_000, '1M'),
    (1_000_000_000, '1G'),
]

# The contract asks for the negative mirror of every case, explicitly including -1500.
NEGATIVE_MIRROR_CASES = [
    (-0.0, '0'),
    (-1, '-1'),
    (-1.5, '-1.5'),
    (-500, '-500'),
    (-1000, '-1K'),
    (-1500, '-1500'),
    (-1_000_000, '-1M'),
    (-1_000_000_000, '-1G'),
]

# Matplotlib hands the axis formatter floats, so integer values must also format
# correctly in their float spelling; 0.0 is the positive spelling of case 0.
FLOAT_INTEGER_CASES = [
    (0.0, '0'),
    (1.0, '1'),
    (500.0, '500'),
    (1000.0, '1K'),
    (1500.0, '1500'),
    (-1500.0, '-1500'),
    (1_000_000.0, '1M'),
    (1_000_000_000.0, '1G'),
]

# Largest unit wins: G before M before K, printed as the integer quotient.
LARGEST_UNIT_CASES = [
    (2_000, '2K'),
    (3_000, '3K'),
    (2_000_000, '2M'),          # divisible by M, so M and not 2000K
    (3_000_000, '3M'),
    (2_000_000_000, '2G'),      # divisible by G, so G and not 2000M
    (1_500_000, '1500K'),       # not divisible by M; divisible by K
    (1_500_000_000, '1500M'),   # not divisible by G; divisible by M
    (10_000_000_000, '10G'),
    (1_000_000_000_000, '1000G'),
    (1_000_001_000, '1000001K'),  # only K divides it
    (-2_000_000, '-2M'),
    (-1_500_000_000, '-1500M'),
]

# Integers no unit divides are printed in full with their sign and without 'K'.
FULL_INTEGER_CASES = [
    (999, '999'),
    (-999, '-999'),
    (1501, '1501'),
    (12_345, '12345'),
    (-12_345, '-12345'),
    (1_000_001, '1000001'),
    (1_500_001, '1500001'),
    (1_048_576, '1048576'),
]

# Fractional values keep the previous numeric representation and get no suffix.
FRACTIONAL_CASES = [
    (0.5, '0.5'),
    (2.5, '2.5'),
    (-2.25, '-2.25'),
    (250.5, '250.5'),
    (1000.25, '1000.25'),
    (-1000.5, '-1000.5'),
    (1_000_000.5, '1000000.5'),
]


def label_cases(*groups):
    cases, ids = [], []
    for group in groups:
        for value, expected in group:
            cases.append(pytest.param(value, expected,
                                      id=f'{value!s} -> {expected!r}'))
    return cases


@pytest.mark.parametrize('value, expected', label_cases(CONTRACT_CASES))
def test_contract_literal_strings(value, expected):
    observed = volume_major_formatter(value, 0)
    assert observed == expected, \
        f"volume_major_formatter({value!r}) produced {observed!r}, contract requires {expected!r}"


@pytest.mark.parametrize('value, expected', label_cases(NEGATIVE_MIRROR_CASES))
def test_negative_mirror(value, expected):
    observed = volume_major_formatter(value, 0)
    assert observed == expected, \
        f"volume_major_formatter({value!r}) produced {observed!r}, contract requires {expected!r}"


@pytest.mark.parametrize('value, expected', label_cases(FLOAT_INTEGER_CASES))
def test_integer_values_as_floats(value, expected):
    observed = volume_major_formatter(value, 0)
    assert observed == expected, \
        f"volume_major_formatter({value!r}) produced {observed!r}, contract requires {expected!r}"


@pytest.mark.parametrize('value, expected', label_cases(LARGEST_UNIT_CASES))
def test_largest_dividing_unit_wins(value, expected):
    observed = volume_major_formatter(value, 0)
    assert observed == expected, \
        f"volume_major_formatter({value!r}) produced {observed!r}, contract requires {expected!r}"


@pytest.mark.parametrize('value, expected', label_cases(FULL_INTEGER_CASES))
def test_full_integers_keep_sign_without_k(value, expected):
    observed = volume_major_formatter(value, 0)
    assert observed == expected, \
        f"volume_major_formatter({value!r}) produced {observed!r}, contract requires {expected!r}"


@pytest.mark.parametrize('value, expected', label_cases(FRACTIONAL_CASES))
def test_fractional_values_keep_plain_representation(value, expected):
    observed = volume_major_formatter(value, 0)
    assert observed == expected, \
        f"volume_major_formatter({value!r}) produced {observed!r}, contract requires {expected!r}"


@pytest.mark.parametrize('pos', [0, 5, None], ids=['pos-0', 'pos-5', 'pos-none'])
def test_label_does_not_depend_on_tick_position(pos):
    # The contract defines the label as a function of the value only.
    assert volume_major_formatter(500, pos) == '500'
    assert volume_major_formatter(1500, pos) == '1500'
    assert volume_major_formatter(1000, pos) == '1K'


VOLUMES = np.array([300.0, 700.0, 1600.0, 450.0, 900.0, 1500.0, 1200.0, 800.0, 1600.0,
                    350.0, 999.5, 1250.0, 300.0, 700.0, 1600.0, 450.0, 900.0, 1500.0,
                    1200.0, 800.0, 1600.0, 350.0, 999.5, 1250.0], dtype=np.float64)
TICK_POSITIONS = [500.0, 1000.0, 1500.0]
TICK_LABELS = ['500', '1K', '1500']  # literals of acceptance criterion 2.


def volume_frame():
    """Deterministic offline candles whose volumes span the 500/1000/1500 ticks."""
    i = np.arange(len(VOLUMES))
    opening = 100.0 + i
    closing = opening + 0.5
    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + i * np.timedelta64(60, 'm'),
        'open': opening,
        'high': closing + 2.0,
        'low': opening - 2.0,
        'close': closing,
        'volume': VOLUMES.copy(),
    })


def drawn_volume_labels(axis, fig):
    """Force the control tick positions on the public volume axis and draw for real."""
    axis.set_yticks(TICK_POSITIONS)
    fig.canvas.draw()
    return [tick.get_text() for tick in axis.yaxis.get_ticklabels()]


def test_public_ohlcv_plot_renders_contract_volume_labels():
    frame = volume_frame()
    pool = lti.Indicators(frame, print_log=False)
    out = pool.OHLCV()
    np.testing.assert_array_equal(out.data['volume'], VOLUMES)
    try:
        fig = out.plot()
        try:
            assert len(fig.axes) >= 2, 'the public plot lost its volume panel'
            ax_volume = fig.axes[1]
            # The public path must install its own volume formatter, not the matplotlib default.
            assert not isinstance(ax_volume.yaxis.get_major_formatter(), ScalarFormatter)
            assert 0.0 <= ax_volume.get_ylim()[0] and ax_volume.get_ylim()[1] >= VOLUMES.max(), \
                'the volume axis no longer covers the raw values'
            labels = drawn_volume_labels(ax_volume, fig)
            assert labels == TICK_LABELS, (
                f'drawn volume axis labels at ticks {TICK_POSITIONS} came out {labels}, '
                f'contract requires {TICK_LABELS}')
            # Volume values are not rescaled: every bar keeps its raw height.
            heights = sorted(patch.get_height() for patch in ax_volume.patches[:len(VOLUMES)])
            np.testing.assert_allclose(heights, np.sort(VOLUMES), rtol=0, atol=0)
        finally:
            plt.close(fig)
        assert not plt.get_fignums()
    finally:
        # A partially built figure must never poison later plotting tests.
        plt.close('all')


def test_public_indicator_plot_volume_panel_renders_contract_labels():
    # An indicator plot shows the volume panel of the backing OHLCV through the same
    # public path; the labels must follow the same contract.
    frame = volume_frame()
    pool = lti.Indicators(frame, print_log=False)
    out = pool.RSI(period=14)
    try:
        fig = out.plot()
        try:
            assert len(fig.axes) >= 2
            ax_volume = fig.axes[1]
            heights = sorted(patch.get_height() for patch in ax_volume.patches[:len(VOLUMES)])
            np.testing.assert_allclose(heights, np.sort(VOLUMES), rtol=0, atol=0)
            labels = drawn_volume_labels(ax_volume, fig)
            assert labels == TICK_LABELS, (
                f'drawn volume axis labels on the indicator panel came out {labels}, '
                f'contract requires {TICK_LABELS}')
        finally:
            plt.close(fig)
        assert not plt.get_fignums()
    finally:
        plt.close('all')


def test_plot_title_stays_safe_for_huge_integer_parameters():
    # Accepted TASK-051 behavior (plotting.py _parameter_repr) must survive the label
    # change: a beyond-history ZigZag with an unbounded int parameter still plots.
    import sys
    frame = volume_frame()
    pool = lti.Indicators(frame, print_log=False)
    result = pool.ZigZag(pivot_legs=10**5000)
    limit = sys.get_int_max_str_digits()
    try:
        fig = result.plot()
        try:
            fig.canvas.draw()
            title = fig.axes[0].get_title()
            # A broken repr of the 5 001-digit integer would either raise or blow up the
            # title; the accepted signature keeps the title short and mentions the field.
            assert 'pivot_legs=' in title and len(title) < 1000
        finally:
            plt.close(fig)
        assert not plt.get_fignums()
    finally:
        plt.close('all')
    assert sys.get_int_max_str_digits() == limit
    assert pool is not None and len(result) > 0
