"""Independent artist and public-result checks for TASK-054."""

from contextlib import ExitStack
import json

from matplotlib import pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.colors import to_rgba
from matplotlib.dates import date2num
from matplotlib.patches import Rectangle
from matplotlib.figure import Figure
import numpy as np
import pytest

from support.clock import Clock
from .cases import assert_values, hourly, live, missing_input, monthly, open_pool, single

DATE_ATOL = 1e-9  # Matplotlib date units (days)
SCALE_LABEL = "Volume per price bin"


@pytest.fixture
def read_case(monkeypatch, lti_environment):
    with ExitStack() as stack:
        def read(case):
            if case.now:
                Clock(case.now).install(monkeypatch)
            pool, source = open_pool(case, lti_environment.work / "quotes.sqlite")
            stack.callback(pool.source_data.sql_bars_cache.sl3base.close)
            return case.read(pool), pool, source

        try:
            yield read
        finally:
            plt.close("all")
            assert not plt.get_fignums()


def array_bytes(array):
    return array.dtype.str, array.shape, array.flags.writeable, array.tobytes()


def result_state(out):
    return ({key: array_bytes(array) for key, array in out.data.items() if isinstance(array, np.ndarray)},
            json.dumps(out.drawing_metadata(), allow_nan=False).encode())


def read_only(out):
    for value in out.data.values():
        if isinstance(value, np.ndarray):
            value.setflags(write=False)


def render(out, pool, source, monkeypatch, *, show=False):
    def unexpected(*args, **kwargs):
        pytest.fail("VolumeClusters drawing must use only its already computed data")

    read_only(out)
    before = result_state(out)
    source_before = {key: [array_bytes(column) for column in columns]
                     for key, columns in source.states[0].items()}
    requests = list(source.requests)
    sd = pool.source_data
    counts = (sd.count_datasource_get, sd.count_file_load)
    assert requests and counts[0] > 0
    with monkeypatch.context() as guard:
        guard.setattr(type(out), "source_ohlcv", unexpected)
        guard.setattr(pool, "get_indicator_out", unexpected)
        guard.setattr(source, "bars_online_request", unexpected)
        figure = out.plot()
        assert isinstance(figure, Figure)
        figure.canvas.draw()
        rendered = [figure]
        if show:
            def observe_show(fig):
                # The actual show() and plot() run; the Agg canvas has no GUI window.
                fig.canvas.draw()
                rendered.append(fig)

            guard.setattr(Figure, "show", observe_show)
            out.show()
            assert len(rendered) == 2 and rendered[0] is not rendered[1]
    assert result_state(out) == before
    assert source.requests == requests
    assert (sd.count_datasource_get, sd.count_file_load) == counts
    assert {key: [array_bytes(column) for column in columns]
            for key, columns in source.states[0].items()} == source_before
    return rendered


def scale_axis(figure):
    axes = [ax for ax in figure.axes if SCALE_LABEL in (ax.get_xlabel(), ax.get_ylabel())]
    assert len(axes) == 1, "expected one shared, labelled VolumeClusters scale"
    return axes[0]


def cluster_collections(price):
    collections = [artist for artist in price.collections
                   if artist.get_array() is not None and artist.get_visible()]
    assert collections, "no visible, scalar-mapped price-bin artists on the price axis"
    return collections


def data_vertices(price, artist, vertices):
    return price.transData.inverted().transform(artist.get_transform().transform(vertices))


def bounds(price, artist, vertices, *, stroke):
    vertices = data_vertices(price, artist, vertices)
    x, y = vertices.T
    xmin, xmax, ymin, ymax = x.min(), x.max(), y.min(), y.max()
    assert xmax - xmin > DATE_ATOL
    if stroke:
        np.testing.assert_allclose(y, ymin, rtol=0, atol=1e-10)
    else:
        assert ymax > ymin
        assert len(vertices) in (4, 5), "one rectangular path per price bin"
        for corner in [(xmin, ymin), (xmin, ymax), (xmax, ymin), (xmax, ymax)]:
            assert np.all(np.isclose(vertices, corner, rtol=0, atol=DATE_ATOL), axis=1).any(), corner
    return (xmin, xmax, ymin, ymax)


def painted_bins(price, collections, vmax):
    cells = []
    for artist in collections:
        stroke = isinstance(artist, LineCollection)
        shapes = artist.get_segments() if stroke else [p.vertices for p in artist.get_paths()]
        weights = np.ma.masked_invalid(np.ma.asarray(artist.get_array(), dtype=float)).ravel()
        colors = artist.get_colors() if stroke else artist.get_facecolors()
        assert len(shapes) == len(weights) == len(colors)
        assert artist.norm.vmin == pytest.approx(0)
        if vmax:
            assert artist.norm.vmax == pytest.approx(vmax)
            np.testing.assert_allclose(artist.norm(np.array([0, vmax / 4, vmax / 2, vmax])),
                                       [0, 0.25, 0.5, 1], rtol=0, atol=1e-12)
        else:
            assert np.isfinite(artist.norm.vmax) and artist.norm.vmax >= 0
            assert artist.norm(0.) == 0
        for shape, weight, rgba in zip(shapes, weights, colors):
            if np.ma.is_masked(weight):
                assert rgba[3] == 0, "missing bin is painted as if it has volume"
                continue
            assert rgba[3] > 0, "a finite volume bin must be visible, including zero"
            np.testing.assert_allclose(rgba, artist.to_rgba(float(weight)), rtol=0, atol=1e-12)
            cells.append((bounds(price, artist, shape, stroke=stroke), float(weight), rgba, stroke))
    return cells


def check_bins(figure, expected, ends):
    price, volume = figure.axes[:2]
    scale = scale_axis(figure)
    assert scale not in (price, volume)
    assert not scale.get_position().overlaps(price.get_position())
    starts = date2num(expected["time"])
    finishes = date2num(ends)
    target = []
    for i, (edges, weights) in enumerate(zip(expected["clusters_price"], expected["clusters_volume"])):
        for low, high, weight in zip(edges, edges[1:], weights):
            if not np.all(np.isfinite([low, high, weight])) or (low == high and weight == 0):
                continue
            target.append(((starts[i], finishes[i], low, high), weight, low == high))
    assert target
    vmax = max(weight for _, weight, _ in target)
    limits = scale.get_ylim() if scale.get_ylabel() == SCALE_LABEL else scale.get_xlim()
    if vmax:
        np.testing.assert_allclose(sorted(limits), [0, vmax], rtol=0, atol=1e-12)
    cells = painted_bins(price, cluster_collections(price), vmax)
    colors = {}
    assert len(cells) == len(target)
    for geometry, weight, stroke in target:
        matches = [i for i, cell in enumerate(cells)
                   if cell[3] == stroke and np.allclose(cell[0], geometry, rtol=0, atol=DATE_ATOL)]
        assert len(matches) == 1, (geometry, weight, stroke, cells)
        _, actual_weight, color, _ = cells.pop(matches[0])
        assert actual_weight == pytest.approx(weight)
        if weight in colors:
            np.testing.assert_allclose(color, colors[weight], rtol=0, atol=1e-12)
        colors[weight] = color
    for label in price.texts:
        # Text labels on the chart are permitted, but its data bins are artists.
        try:
            displayed_number = float(label.get_text())
        except ValueError:
            continue
        assert displayed_number not in colors, "bin weights must not be overprinted as text"
    if len(colors) > 1:
        assert not np.array_equal(colors[min(colors)], colors[max(colors)])


def rectangles(axis):
    return [(p.get_x() + p.get_width() / 2, p.get_y(), p.get_y() + p.get_height())
            for p in axis.patches if p.get_visible() and hasattr(p, "get_width")]


def check_overlays(figure, expected, ends):
    price, volume = figure.axes[:2]
    starts, finishes = date2num(expected["time"]), date2num(ends)
    centers = (starts + finishes) / 2
    assert price.get_shared_x_axes().joined(price, volume)
    (peak,) = [line for line in price.lines if line.get_label() == "mv_price"]
    np.testing.assert_allclose(peak.get_xdata(orig=False), centers, rtol=0, atol=DATE_ATOL)
    np.testing.assert_array_equal(peak.get_ydata(), expected["mv_price"])
    def direction(rgba, rising):
        red, green, blue, alpha = to_rgba(rgba)
        assert alpha > 0, "invisible candle color"
        # The retained OHLC convention is green for rising, red otherwise.
        # Do not prescribe the particular shade used against the heatmap.
        if rising:
            assert green > max(red, blue), "wrong rising-candle direction"
        else:
            assert red > max(green, blue), "wrong falling-candle direction"

    bodies = [p for p in price.patches if p.get_visible()]
    finite = np.isfinite(np.column_stack([expected[k] for k in ("open", "high", "low", "close")])).all(axis=1)
    assert len(bodies) == int(finite.sum()), "unexpected or missing candle body"
    wicks = []
    for artist in price.collections:
        if artist.get_array() is not None or not artist.get_visible():
            continue
        assert isinstance(artist, LineCollection), "unexpected candle artist"
        colors, widths = artist.get_colors(), artist.get_linewidths()
        for i, points in enumerate(artist.get_segments()):
            assert points.shape == (2, 2), "unexpected candle shadow"
            color, width = colors[i % len(colors)], widths[i % len(widths)]
            if width <= 0 or color[3] <= 0:
                continue  # Invisible segments cannot cover an OHLC interval.
            (left, bottom), (right, top) = points
            assert abs(left - right) <= DATE_ATOL, "nonvertical candle shadow"
            matches = np.flatnonzero(finite & np.isclose(centers, left, rtol=0, atol=DATE_ATOL))
            assert len(matches) == 1, "shadow outside a candle center"
            j = matches[0]
            direction(color, expected["close"][j] > expected["open"][j])
            wicks.append((left, min(bottom, top), max(bottom, top)))
    for j in np.flatnonzero(finite):
        x, opening, high, low, close = (centers[j], *(expected[key][j] for key in ("open", "high", "low", "close")))
        matches = [p for p in bodies if isinstance(p, Rectangle) and
                   abs(p.get_x() + p.get_width()/2 - x) <= DATE_ATOL]
        assert len(matches) == 1, "unexpected or missing candle center"
        patch = matches[0]
        bodies.remove(patch)
        assert np.isfinite(patch.get_width()) and patch.get_width() > 0
        np.testing.assert_allclose([patch.get_y(), patch.get_y() + patch.get_height()],
                                   [min(opening, close), max(opening, close)], rtol=0, atol=DATE_ATOL)
        stroke = patch.get_linewidth() > 0 and patch.get_edgecolor()[3] > 0
        fill = patch.get_fill() and patch.get_facecolor()[3] > 0 and patch.get_height() > 0
        assert stroke or fill, "invisible candle body"
        if stroke:
            direction(patch.get_edgecolor(), close > opening)
        if fill:
            direction(patch.get_facecolor(), close > opening)
        pieces = sorted([(min(opening, close), max(opening, close)),
                         *((bottom, top) for center, bottom, top in wicks if abs(center-x) <= DATE_ATOL)])
        covered = low
        assert abs(pieces[0][0] - low) <= DATE_ATOL, (low, pieces)
        for bottom, top in pieces:
            assert low - DATE_ATOL <= bottom <= top <= high + DATE_ATOL, (low, high, pieces)
            assert bottom <= covered + DATE_ATOL, (low, high, pieces)
            covered = max(covered, top)
        assert abs(covered - high) <= DATE_ATOL, (high, pieces)
    assert not bodies, "unmatched candle body"
    bars = sorted(rectangles(volume))
    np.testing.assert_allclose([x for x, _, _ in bars], centers, rtol=0, atol=DATE_ATOL)
    np.testing.assert_array_equal([low for _, low, _ in bars], np.zeros(len(centers)))
    np.testing.assert_array_equal([high for _, _, high in bars], expected["volume"])


@pytest.mark.parametrize("selection", ["full", "slice", "copy"])
def test_hourly_manual_cells_and_visible_scale(read_case, monkeypatch, selection):
    case = hourly()
    out, pool, source = read_case(case)
    original = out[:3]
    assert_values(original, case.expected)
    read_only(original)
    baseline = result_state(original)
    if selection == "full":
        result, n = original, 3
    elif selection == "slice":
        result, n = original[:2], 2
    else:
        result, n = original[:2].copy(), 2
    expected = {key: values[:n] for key, values in case.expected.items()}
    assert_values(result, expected)
    assert result.drawing_metadata() == original.drawing_metadata()
    for figure in render(result, pool, source, monkeypatch, show=selection == "copy"):
        check_bins(figure, expected, case.ends[:n])
    assert result_state(original) == baseline


@pytest.mark.parametrize("make_case", [hourly, monthly, live], ids=["hour", "leap-month", "partial-live-hour"])
def test_public_candles_peak_and_raw_volume_at_interval_centers(read_case, monkeypatch, make_case):
    case = make_case()
    out, pool, source = read_case(case)
    if make_case is hourly:
        out = out[:3]
    assert_values(out, case.expected)
    if make_case is monthly:
        assert tuple((np.asarray(case.ends) - case.expected["time"]).astype("timedelta64[D]").astype(int)) == (31, 29)
    (figure,) = render(out, pool, source, monkeypatch)
    check_overlays(figure, case.expected, case.ends)
    check_bins(figure, case.expected, case.ends)


@pytest.mark.parametrize("kind", ["constant", "all-zero"])
def test_single_bar_constant_price_or_all_zero(read_case, monkeypatch, kind):
    case = single(kind)
    out, pool, source = read_case(case)
    assert_values(out, case.expected)
    (figure,) = render(out, pool, source, monkeypatch)
    check_bins(figure, case.expected, case.ends)
    if kind == "all-zero":
        visible_text = [text.get_text().casefold() for ax in figure.axes for text in ax.texts + [ax.title]]
        assert any(any(phrase in text for phrase in ("zero", "no volume", "all 0"))
                   for text in visible_text), visible_text


def test_explicit_missing_cells_and_peak_gap(read_case, monkeypatch):
    case = hourly()
    _, pool, source = read_case(case)
    out, expected = missing_input(pool, case)
    (figure,) = render(out, pool, source, monkeypatch)
    check_bins(figure, expected, case.ends)
    check_overlays(figure, expected, case.ends)


@pytest.mark.parametrize("mutation", ["valid", "whole-wick", "hidden-shadows", "extra-body",
                                       "reverse-direction", "gap", "overshoot", "invisible-body"])
def test_overlay_comparator_rejects_corrupted_public_candles(read_case, monkeypatch, mutation):
    case = monthly()
    out, pool, source = read_case(case)
    (figure,) = render(out, pool, source, monkeypatch)
    price = figure.axes[0]
    shadows = [p for p in price.collections if isinstance(p, LineCollection) and p.get_array() is None]
    assert shadows, "nonvacuous shadow mutation"
    if mutation == "hidden-shadows":
        for artist in shadows:
            artist.set_visible(False)
    elif mutation == "extra-body":
        price.bar(date2num(out.time[1]), 1, bottom=11, width=3, edgecolor="red", facecolor="none")
    elif mutation == "reverse-direction":
        assert np.all(out.close > out.open), "nonvacuous direction mutation"
        for body in price.patches:
            body.set_edgecolor("red")
    elif mutation == "invisible-body":
        price.patches[0].set_alpha(0)
    elif mutation == "whole-wick":
        centers = (date2num(case.expected["time"]) + date2num(case.ends))/2
        shadows[0].set_segments([[(x, lo), (x, hi)] for x, lo, hi in
                                 zip(centers, case.expected["low"], case.expected["high"])])
        for artist in shadows[1:]:
            artist.set_segments([])
    elif mutation in ("gap", "overshoot"):
        changed = False
        for artist in shadows:
            segments = artist.get_segments()
            for segment in segments:
                if np.isclose(segment[0, 1], 10):
                    segment[0 if mutation == "overshoot" else 1, 1] -= 0.25
                    changed = True
            artist.set_segments(segments)
        assert changed, "nonvacuous shadow mutation"
    figure.canvas.draw()
    if mutation in ("valid", "whole-wick"):
        check_overlays(figure, case.expected, case.ends)
    else:
        with pytest.raises(AssertionError):
            check_overlays(figure, case.expected, case.ends)
