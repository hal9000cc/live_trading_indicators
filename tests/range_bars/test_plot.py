"""TASK-055: public Range Bars and hand-derived candle geometry."""

from copy import deepcopy
import re

import matplotlib
from matplotlib.collections import LineCollection
from matplotlib.colors import to_rgba
from matplotlib.dates import date2num
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
import matplotlib.pyplot as plt
import numpy as np
import pytest

from live_trading_indicators.indicator_data import OHLCV_data

SYMBOL = 'plot-test'
WIDTH = 2.5
START = np.datetime64('2024-08-19T00:00', 'ms')
MINUTE = np.timedelta64(1, 'm')
FIELDS = ('time', 'open', 'high', 'low', 'close', 'volume', 'available_at')

# First source candle follows 100 -> 99 -> 104 -> 100. The two exits
# publish [99, 101.5] and [101.5, 104] with identical open and availability
# times. The second source candle adds 101 before exiting down through 98.5.
# The third candle leaves the current bar at its opening price of 97.
TAPE = [
    (START, 100, 104, 99, 100, 12),
    (START + MINUTE, 100, 101, 97, 97, 20),
    (START + 2 * MINUTE, 97, 98, 96, 97, 24),
]
CLOSED = [
    (START, 100, 101.5, 99, 101.5, 6, START + MINUTE),
    (START, 104, 104, 101.5, 101.5, 3, START + MINUTE),
    (START, 100, 101, 98.5, 98.5, 13, START + 2 * MINUTE),
]
DOJI = (START + MINUTE, 97, 98, 96, 97, 34, START + 3 * MINUTE)


@pytest.fixture(autouse=True)
def figure_scope():
    assert matplotlib.get_backend().lower() == 'agg'
    before = set(plt.get_fignums())
    with matplotlib.rc_context():
        try:
            yield
        finally:
            for number in set(plt.get_fignums()) - before:
                plt.close(number)
            assert set(plt.get_fignums()) == before


@pytest.fixture
def historical(offline_pools):
    pool = offline_pools(TAPE)
    series = pool.range_bars(SYMBOL, range_size=WIDTH, timeframe_low='1m')
    return pool, series, series.OHLCV()


def assert_rows(result, rows):
    assert len(result) == len(rows)
    for i, field in enumerate(FIELDS):
        dtype = 'datetime64[ms]' if field in ('time', 'available_at') else 'float64'
        expected = np.array([row[i] for row in rows], dtype=dtype)
        actual = getattr(result, field)
        assert type(actual) is np.ndarray and actual.dtype == expected.dtype, field
        np.testing.assert_array_equal(actual, expected, err_msg=field)
    assert result.drawing_metadata() == {
        'schema_version': 1,
        'series': {
            **{field: {'rank': 1, 'unit': 'price', 'scale': 'price', 'range': None}
               for field in ('open', 'high', 'low', 'close')},
            'volume': {'rank': 1, 'unit': 'volume', 'scale': 'volume', 'range': None},
        },
        'layers': [
            {'kind': 'candles', 'open': 'open', 'high': 'high', 'low': 'low', 'close': 'close'},
            {'kind': 'bars', 'field': 'volume'},
        ],
    }


def snapshot(result):
    return (deepcopy(result.data), deepcopy(result.drawing_metadata()),
            result.first_bar_time, result.end_bar_time)


def assert_unchanged(result, before):
    data, drawing, first, end = before
    assert result.data.keys() == data.keys()
    for key, old in data.items():
        new = result.data[key]
        assert type(new) is type(old), key
        if isinstance(old, np.ndarray):
            assert new.dtype == old.dtype, key
            np.testing.assert_array_equal(new, old, err_msg=key)
        else:
            assert new == old, key
    assert result.drawing_metadata() == drawing
    assert (result.first_bar_time, result.end_bar_time) == (first, end)


def forbid_calculation(monkeypatch, pool, series):
    def reject(*args, **kwargs):
        pytest.fail('Plot requested an indicator calculation or OHLCV refetch')
    monkeypatch.setattr(pool, 'get_indicator_out', reject)
    monkeypatch.setattr(series, 'get_indicator_out', reject)


def price_axis(fig):
    assert isinstance(fig, Figure)
    fig.canvas.draw()
    assert len(fig.axes) == 1, 'Range Bars require one price axis'
    return fig.axes[0]


def assert_labels(fig, axis):
    xlabel = axis.get_xlabel().strip()
    assert re.match(r'^Range bar order\b', xlabel)
    axis_text = ' '.join([xlabel, *(text.get_text() for text in [*axis.texts, *fig.texts])])
    tick_labels = ' '.join(label.get_text() for label in axis.get_xticklabels())
    if re.search(r'\b\d{1,2}:\d{2}\b|\b\d{4}-\d{2}-\d{2}\b', tick_labels):
        assert re.search(r'available(?:_|\s+|-)at|availability', axis_text, re.I)
        assert 'UTC' in axis_text.upper()

    title = ' '.join(text.get_text() for text in fig.texts)
    title += ' ' + ' '.join(axis.get_title(loc=side) for side in ('left', 'center', 'right'))
    assert 'range bars' in title.lower()
    assert SYMBOL.lower() in title.lower()
    assert re.search(r'(?<![\d.])2\.50*(?![\d.])', title), title
    assert re.search(r'(?:\bsource[\s_-]*(?:time\s*frame|tf)?\s*[:=]?\s*1m\b'
                     r'|\b1m\b\s*\(?source\b)', title, re.I), title


def interval_artists(axis):
    """Read rectangles and line segments in data coordinates, with every artist counted."""
    assert not axis.images and not axis.artists and not axis.tables
    intervals = []

    for patch in axis.patches:
        assert isinstance(patch, Rectangle) and patch.get_visible()
        x, y = patch.get_xy()
        width, height = patch.get_width(), patch.get_height()
        assert width > 0 and height >= 0
        fill = height > 0 and patch.get_fill() and patch.get_facecolor()[-1] > 0
        stroke = patch.get_linewidth() > 0 and patch.get_edgecolor()[-1] > 0
        if height == 0 and not stroke:
            # A zero-height fill can accompany a separately drawn doji stroke.
            continue
        assert fill or stroke, 'Invisible candle rectangle'
        intervals.append((x + width / 2, width, y, y + height))

    def segment(points):
        points = np.asarray(points, dtype=float)
        assert points.shape == (2, 2), 'Unexpected non-candle line'
        x1, x2 = sorted(points[:, 0])
        lo, hi = sorted(points[:, 1])
        assert np.isclose(x1, x2) or lo == hi, 'Unexpected diagonal line'
        intervals.append(((x1 + x2) / 2, x2 - x1, lo, hi))

    for line in axis.lines:
        assert line.get_visible() and line.get_linewidth() > 0
        assert to_rgba(line.get_color(), line.get_alpha())[-1] > 0
        assert line.get_linestyle() not in ('None', '', ' ')
        segment(line.get_xydata())
    for collection in axis.collections:
        assert isinstance(collection, LineCollection) and collection.get_visible()
        assert np.all(collection.get_linewidths() > 0)
        assert np.all(collection.get_colors()[:, -1] > 0)
        for points in collection.get_segments():
            segment(points)

    return intervals


def assert_candles(axis, rows):
    intervals = interval_artists(axis)
    assert intervals, 'Missing candle artists'
    # Normalize roundoff from width/2 without assuming zero- vs one-based indexing.
    positions = sorted({round(interval[0], 10) for interval in intervals})
    assert len(positions) == len(rows), 'Each Range Bar needs its own X position'
    if len(positions) > 1:
        np.testing.assert_allclose(np.diff(positions), 1, rtol=0, atol=1e-10)
    assert axis.get_xlim()[0] < positions[0] <= positions[-1] < axis.get_xlim()[1]
    assert axis.get_ylim()[0] <= min(row[3] for row in rows)
    assert axis.get_ylim()[1] >= max(row[2] for row in rows)

    for x, (_, opening, high, low, closing, _, _) in zip(positions, rows):
        candles = [(width, lo, hi) for center, width, lo, hi in intervals
                   if round(center, 10) == x]
        body, *wicks = sorted(candles, reverse=True)
        width, bottom, top = body
        assert 0 < width <= 1, 'Candle body must fit its ordinal slot'
        np.testing.assert_allclose((bottom, top), sorted((opening, closing)), rtol=0, atol=1e-10,
                                   err_msg=f'Candle body at {x}')
        # Accept either a full high-low wick or two shadows ending at the body.
        assert len(wicks) <= 2
        assert all(wick_width < width for wick_width, _, _ in wicks)
        prices = sorted([(bottom, top), *((lo, hi) for _, lo, hi in wicks)])
        np.testing.assert_allclose([prices[0][0], max(hi for _, hi in prices)], [low, high],
                                   rtol=0, atol=1e-10, err_msg=f'Candle shadows at {x}')
        covered = prices[0][1]
        for lo, hi in prices[1:]:
            assert lo <= covered + 1e-10, f'Discontinuous candle shadow at {x}'
            covered = max(covered, hi)


def test_plot_preserves_order_and_ohlc_for_duplicate_stamps(historical, monkeypatch):
    pool, series, bars = historical
    assert_rows(bars, CLOSED)
    assert len(set(zip(bars.time, bars.available_at))) < len(bars)
    before = snapshot(bars)
    forbid_calculation(monkeypatch, pool, series)

    fig = bars.plot()
    assert_unchanged(bars, before)
    axis = price_axis(fig)
    assert_candles(axis, CLOSED)
    assert_labels(fig, axis)
    assert_unchanged(bars, before)


@pytest.mark.parametrize('select', ['copy', 'slice', 'available-at-slice'])
def test_derived_result_keeps_plot_context(historical, select, monkeypatch):
    pool, series, bars = historical
    if select == 'copy':
        result, expected = bars.copy(), CLOSED
    elif select == 'slice':
        result, expected = bars[1:3], CLOSED[1:3]
    else:
        result, expected = bars[START + MINUTE:START + MINUTE], CLOSED[:2]
    assert result is not bars
    assert_rows(result, expected)
    assert (result.symbol, result.timeframe, result.source) == (bars.symbol, bars.timeframe, bars.source)
    assert result.drawing_metadata() == bars.drawing_metadata()
    before = snapshot(result)
    original = snapshot(bars)
    forbid_calculation(monkeypatch, pool, series)

    fig = result.plot()
    axis = price_axis(fig)
    assert_labels(fig, axis)  # Includes the original range_size.
    assert_candles(axis, expected)
    assert_unchanged(result, before)
    assert_unchanged(bars, original)


@pytest.mark.parametrize('entrypoint', ['plot', 'show'])
@pytest.mark.parametrize('split', [0, 1, 3])
def test_rejoined_slices_keep_plot_context(historical, monkeypatch, entrypoint, split):
    pool, series, bars = historical
    before = snapshot(bars)
    left, right = bars[:split], bars[split:]
    joined = left + right
    assert type(joined) is type(bars)
    assert joined.range_size == bars.range_size == WIDTH
    assert_rows(joined, CLOSED)
    for field in FIELDS:
        assert joined.data[field].tobytes() == bars.data[field].tobytes(), field
    assert (joined.symbol, joined.timeframe, joined.source) == (bars.symbol, bars.timeframe, bars.source)
    forbid_calculation(monkeypatch, pool, series)
    shown = []
    monkeypatch.setattr(Figure, 'show', lambda fig: shown.append(fig))
    if entrypoint == 'show':
        joined.show()
        assert len(shown) == 1
        fig = shown[0]
    else:
        fig = joined.plot()
    axis = price_axis(fig)
    assert_labels(fig, axis)
    assert_candles(axis, CLOSED)
    assert_unchanged(bars, before)


def test_rejoined_different_widths_do_not_claim_one_width(historical):
    pool, _, bars = historical
    different = pool.range_bars(SYMBOL, range_size=1.0, timeframe_low='1m').OHLCV()
    with pytest.raises(ValueError, match='range_size'):
        bars + different


def test_empty_public_result_is_explained_and_has_no_candles(historical, monkeypatch):
    pool, series, _ = historical
    empty = series.OHLCV(START, START)
    assert_rows(empty, [])
    before = snapshot(empty)
    forbid_calculation(monkeypatch, pool, series)

    fig = empty.plot()
    axis = price_axis(fig)
    assert not interval_artists(axis)
    text = ' '.join(item.get_text() for item in [*axis.texts, *fig.texts])
    assert re.search(r'\b(?:no|empty|zero|0|without)\b', text, re.I), text
    assert_labels(fig, axis)
    assert_unchanged(empty, before)


def test_single_completed_bar_has_visible_body_and_shadows(historical, monkeypatch):
    pool, series, bars = historical
    single = bars[:1]
    assert_rows(single, CLOSED[:1])
    before = snapshot(single)
    forbid_calculation(monkeypatch, pool, series)

    fig = single.plot()
    axis = price_axis(fig)
    assert_candles(axis, CLOSED[:1])
    assert_labels(fig, axis)
    assert_unchanged(single, before)


def test_show_draws_same_figure_path_and_keeps_live_doji(clock, local_source, pools, monkeypatch):
    source = local_source([{(SYMBOL, '1m'): TAPE}])
    clock.set(START + 3 * MINUTE)
    pool = pools(START, with_incomplete_bar=True)
    series = pool.range_bars(SYMBOL, range_size=WIDTH, timeframe_low='1m')
    bars = series.OHLCV()
    expected = [*CLOSED, DOJI]
    assert_rows(bars, expected)
    requests = source.requests.copy()
    assert requests, 'Setup must exercise the real source boundary'
    before = snapshot(bars)
    forbid_calculation(monkeypatch, pool, series)

    built, shown = [], []
    real_plot = type(bars).plot

    def record_plot(result):
        fig = real_plot(result)
        built.append(fig)
        return fig

    def record_show(fig):
        fig.canvas.draw()
        shown.append(fig)

    monkeypatch.setattr(type(bars), 'plot', record_plot)
    monkeypatch.setattr(Figure, 'show', record_show)
    bars.show()
    assert len(built) == 1 and shown == built
    assert source.requests == requests
    axis = price_axis(shown[0])
    assert_candles(axis, expected)
    assert_labels(shown[0], axis)
    assert_unchanged(bars, before)


def test_regular_ohlcv_with_duplicate_times_keeps_calendar_and_volume(historical):
    pool, _, _ = historical
    quotes = pool.OHLCV()
    # Use regular OHLCV slicing and concatenation to create a duplicate time.
    duplicate = quotes[:1] + quotes
    assert isinstance(duplicate, OHLCV_data) and len(duplicate) == 4
    assert duplicate.time[0] == duplicate.time[1]
    before = snapshot(duplicate)
    fig = duplicate.plot()
    fig.canvas.draw()
    price, volume = fig.axes
    assert price.get_xlabel() != 'Range bar order'
    assert volume.get_shared_x_axes().joined(price, volume)
    expected = date2num(duplicate.time)
    for axis, count in [(price, 2), (volume, 1)]:
        centers = [patch.get_x() + patch.get_width() / 2 for patch in axis.patches]
        np.testing.assert_allclose(sorted(centers), np.repeat(expected, count), rtol=0, atol=1e-9)
    assert sorted(patch.get_height() for patch in volume.patches) == sorted(duplicate.volume)
    assert_unchanged(duplicate, before)


@pytest.mark.parametrize('fault', ['valid', 'collapsed', 'wrong-body', 'short-wick',
                                   'extra-artist', 'invisible-doji'])
def test_candle_comparator_controls(fault):
    # Control for the comparator only. Product figures always come from plot/show.
    fig, axis = plt.subplots()
    expected = [*CLOSED, DOJI]
    for position, (_, opening, high, low, closing, _, _) in enumerate(expected):
        x = 0 if fault == 'collapsed' else position
        body = abs(closing - opening)
        if position == 0 and fault == 'wrong-body':
            body -= 0.5
        if position == 0 and fault == 'short-wick':
            low += 0.5
        axis.bar(x, body, bottom=min(opening, closing), width=0.8, linewidth=0)
        axis.vlines(x, low, high)
        if opening == closing and fault != 'invisible-doji':
            axis.hlines(opening, x - 0.4, x + 0.4)
    if fault == 'extra-artist':
        axis.plot([0, 1], [99, 100])
    messages = {'collapsed': 'own X position', 'wrong-body': 'Candle body',
                'short-wick': 'Candle shadows', 'extra-artist': 'diagonal line',
                'invisible-doji': 'body must fit'}
    if fault == 'valid':
        assert_candles(axis, expected)
    else:
        with pytest.raises(AssertionError, match=messages[fault]):
            assert_candles(axis, expected)
