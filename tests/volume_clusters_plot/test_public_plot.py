"""Independent artist and public-result checks for TASK-054."""

from contextlib import ExitStack
import json

from matplotlib import pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.dates import date2num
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
    bodies, wicks = rectangles(price), []
    for line in price.collections:
        if isinstance(line, LineCollection) and line.get_array() is None:
            for points in line.get_segments():
                (left, low), (right, high) = points
                if abs(left - right) <= DATE_ATOL:
                    wicks.append((left, min(low, high), max(low, high)))
    for x, opening, high, low, close in zip(centers, *(expected[key] for key in ("open", "high", "low", "close"))):
        body = (x, min(opening, close), max(opening, close))
        wick = (x, low, high)
        assert any(np.allclose(actual, body, rtol=0, atol=DATE_ATOL) for actual in bodies), body
        # A wick may be drawn in one piece or as two shadows adjoining the body.
        # Require the exact full interval, with no gaps or prices outside low..high.
        pieces = sorted((bottom, top) for center, bottom, top in bodies + wicks
                        if abs(center - x) <= DATE_ATOL)
        assert pieces, wick
        covered = low
        assert abs(pieces[0][0] - low) <= DATE_ATOL, (wick, pieces)
        for bottom, top in pieces:
            assert low - DATE_ATOL <= bottom <= top <= high + DATE_ATOL, (wick, pieces)
            assert bottom <= covered + DATE_ATOL, (wick, pieces)
            covered = max(covered, top)
        assert abs(covered - high) <= DATE_ATOL, (wick, pieces)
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
