"""Headless public plots compared with a structural capture of accepted LTI.

TASK-035 keeps the captured JSON byte-verbatim. The only approved deviations are the
user-ratified renames of the Supertrend mid series (sumpertrend_mid -> supertrend_mid)
and the OBV output series key (OBV -> obv), applied below as exact label mappings for
those two cases alone; every other label, panel, limit and numeric comparator stays
frozen.
"""
import json
from types import SimpleNamespace

import live_trading_indicators as lti
import matplotlib
from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import to_rgba
from matplotlib.container import BarContainer
from matplotlib.dates import date2num
from matplotlib.figure import Figure
import matplotlib.pyplot as plt
import numpy as np
import pytest

from .fixtures_data import FIXTURES, SYMBOL, hour_frame, result_for
from .test_public_metadata import metadata

STYLE_EXAMPLES = json.loads((FIXTURES / "structured-styles.json").read_text())["examples"]
LEGACY_PLOTS = json.loads((FIXTURES / "legacy-plot-artists.json").read_text())["plots"]
LIMITED = {"MFI", "RSI", "Stochastic", "WilliamsR"}
DATE_ATOL = 1e-10

# The approved renames, applied as expectations only for the Supertrend and OBV cases:
# the user ratified (2026-11-22) the mid series rename and (2026-12-13) the OBV output
# series key OBV -> obv, both without aliases.
APPROVED_PANEL_RENAMES = {'Supertrend': {'sumpertrend_mid': 'supertrend_mid'},
                          'OBV': {'OBV': 'obv'}}


def expected_panels(case):
    panels = LEGACY_PLOTS[case]
    renames = APPROVED_PANEL_RENAMES.get(case)
    if renames is None:
        return panels
    # Captured label lists are sorted, and the panel comparator asserts sorted(actual)
    # == expected, so the renamed copy must restore that exact sort order.
    return [{**panel, 'labels': sorted(renames.get(label, label) for label in panel['labels'])}
            for panel in panels]


def expected_structured_styles(example):
    published = STYLE_EXAMPLES[example]
    renames = APPROVED_PANEL_RENAMES.get(example.split('(')[0])
    if renames is None:
        return published
    # The published JSON stays byte-verbatim; only the approved series name token is
    # mapped in this copy, on the scales keys and the line layer fields.
    return {'series_scales': {renames.get(field, field): scale
                              for field, scale in published['series_scales'].items()},
            'layers': [{**layer, 'field': renames[layer['field']]} if layer.get('field') in renames
                       else layer for layer in published['layers']]}


@pytest.fixture(autouse=True)
def close_figures():
    assert matplotlib.get_backend().lower() == "agg"
    try:
        yield
    finally:
        plt.close("all")
        assert not plt.get_fignums()


def public_result(case, regular_pool, request):
    online = request.getfixturevalue("minute_pool")[0] if case in ("OHLCVM", "VolumeClusters") else None
    return result_for(case, regular_pool, online)


@pytest.mark.parametrize("example", sorted(STYLE_EXAMPLES))
def test_published_structured_styles(example, regular_pool, request, record_property):
    out = public_result(example.split("(")[0], regular_pool, request)
    actual = metadata(out)
    expected = expected_structured_styles(example)
    scales = {field: item["scale"] for field, item in actual["series"].items()}
    assert scales == expected["series_scales"]
    assert actual["layers"] == expected["layers"]
    record_property("metadata", json.dumps(actual, allow_nan=False, sort_keys=True))


def centers(patches):
    return np.array([p.get_x() + p.get_width() / 2 for p in patches])


def assert_source_background(fig, quotes, result, *, times=None):
    price, volume = fig.axes[:2]
    assert price.get_shared_x_axes().joined(price, volume)
    assert isinstance(fig.canvas, FigureCanvasAgg)
    if times is None:
        times = date2num(result.time)
    for axis, widths in ((price, (0.8, 0.2)), (volume, (0.8,))):
        for width in widths:
            patches = [patch for patch in axis.patches
                       if abs(patch.get_width() - width / 24) <= DATE_ATOL]
            order = np.argsort(centers(patches))
            patches = [patches[i] for i in order]
            np.testing.assert_allclose(centers(patches), times, rtol=0, atol=DATE_ATOL)
            if axis is volume:
                bottom, height = np.zeros(len(times)), quotes.volume
            elif width == 0.2:
                bottom, height = quotes.low, quotes.high - quotes.low
            else:
                bottom, height = np.minimum(quotes.open, quotes.close), abs(quotes.close - quotes.open)
            np.testing.assert_array_equal([p.get_y() for p in patches], bottom)
            np.testing.assert_array_equal([p.get_height() for p in patches], height)
            colors = [to_rgba("green" if up else "red") for up in quotes.close > quotes.open]
            assert [p.get_facecolor() for p in patches] == colors


def assert_panel(axis, out, expected):
    labels = {line.get_label(): line for line in axis.lines if not line.get_label().startswith("_")}
    assert sorted(labels) == expected["labels"]
    levels = []
    for line in axis.lines:
        if line.get_linestyle() == ":":
            level = line.get_ydata()[0]
            np.testing.assert_array_equal(line.get_ydata(), np.full(len(out.time), level))
            np.testing.assert_array_equal(date2num(line.get_xdata()), date2num(out.time))
            levels.append(level)
    assert sorted(levels) == expected["levels"]
    assert len(axis.patches) == expected["patches"]
    assert len(axis.collections) == expected["collections"]

    for field, line in labels.items():
        values = out.data[field]
        keep = ~np.isnan(values) if field == "pivots" else slice(None)
        assert line.get_linestyle() == ("--" if field in {"senkou_a", "senkou_b", "value_d"} else "-")
        np.testing.assert_array_equal(date2num(line.get_xdata()), date2num(out.time[keep]))
        np.testing.assert_array_equal(line.get_ydata(), values[keep], err_msg=field)


@pytest.mark.parametrize("case", sorted(LEGACY_PLOTS))
def test_legacy_artist_panels_and_values(case, regular_pool, request, monkeypatch):
    out = public_result(case, regular_pool, request)
    own_ohlcv = case in {"OHLCV", "OHLCVM"}
    quotes = out if own_ohlcv else out.source_ohlcv()
    if case == "OHLCVM":
        def reject_source(*args):
            pytest.fail("OHLCVM must plot its own OHLCV")
        monkeypatch.setattr(type(out), "source_ohlcv", reject_source)
    fig = out.plot()
    assert isinstance(fig, Figure)
    fig.canvas.draw()
    expected = expected_panels(case)
    assert len(fig.axes) == len(expected)
    assert_source_background(fig, quotes, out)
    for axis, panel in zip(fig.axes, expected):
        assert_panel(axis, out, panel)
    if case in LIMITED:
        np.testing.assert_array_equal(fig.axes[-1].get_ylim(), expected[-1]["limits"])
    if case == "ZigZag":
        assert 2 <= np.isfinite(out.pivots).sum() < len(out.pivots)


@pytest.mark.parametrize("case", ["MACD", "Awesome", "OHLCVM"])
def test_histogram_and_bar_level_geometry(case, regular_pool, request):
    out = public_result(case, regular_pool, request)
    fig = out.plot()
    if case == "OHLCVM":
        # These marks overlay the candles, and are identified by their nominal width.
        marked = [p for p in fig.axes[0].patches if abs(p.get_width() - 1 / 24) <= DATE_ATOL]
        np.testing.assert_allclose(centers(marked), date2num(out.time), rtol=0, atol=DATE_ATOL)
        np.testing.assert_array_equal([p.get_height() for p in marked], np.zeros(len(out.time)))
        np.testing.assert_array_equal([p.get_y() for p in marked], out.mv_price)
        assert all(p.get_edgecolor() == to_rgba("blue") for p in marked)
        return

    axis = fig.axes[-1]
    assert all(isinstance(item, BarContainer) for item in axis.containers)
    patches = sorted(axis.patches, key=lambda patch: patch.get_x())
    if case == "MACD":
        keep = slice(None)
        width, values = (1 / 3) / 24, out.hist
    else:
        changes = np.r_[0., np.diff(out.awesome)]
        keep = np.isfinite(changes)
        assert (changes > 0).any() and (changes < 0).any() and (changes == 0).any()
        expected_colors = {0: "gray", 1: "green", -1: "red"}
        colors = [to_rgba(expected_colors[np.sign(change)]) for change in changes[keep]]
        assert [patch.get_facecolor() for patch in patches] == colors
        width, values = 0.6 / 24, out.awesome
    np.testing.assert_allclose([p.get_width() for p in patches], width, rtol=0, atol=DATE_ATOL)
    np.testing.assert_allclose(centers(patches), date2num(out.time[keep]), rtol=0, atol=DATE_ATOL)
    np.testing.assert_array_equal([p.get_height() for p in patches], values[keep])


def test_cloud_renderer_receives_ordered_roles_and_real_gaps(monkeypatch):
    pool = lti.Indicators(hour_frame(gap=True), restore_empty_bars=False,
                          max_empty_bars_fraction=-1, max_empty_bars_consecutive=-1, print_log=False)
    out = pool.Ichimoku()[50:191]
    original = Axes.fill_between
    calls = []

    def observe(axis, time, a, b, *args, **kwargs):
        calls.append((axis, time, a, b, kwargs.get("where")))
        return original(axis, time, a, b, *args, **kwargs)

    monkeypatch.setattr(Axes, "fill_between", observe)
    fig = out.plot()
    fig.canvas.draw()
    price = fig.axes[0]
    assert len(calls) == 2 and len(price.collections) == 2
    for axis, time, a, b, _ in calls:
        assert axis is price
        np.testing.assert_array_equal(time, out.time)
        np.testing.assert_array_equal(a, out.senkou_a)
        np.testing.assert_array_equal(b, out.senkou_b)
    both = np.isfinite(out.senkou_a) & np.isfinite(out.senkou_b)
    assert both.any() and not both.all()
    assert (out.senkou_a[both] > out.senkou_b[both]).any()
    assert (out.senkou_a[both] < out.senkou_b[both]).any()
    # Compare masks only where both values can be rendered.
    expected = out.senkou_a[both] > out.senkou_b[both]
    actual = [np.asarray(call[-1])[both] for call in calls]
    assert any(np.array_equal(mask, expected) for mask in actual)
    assert any(np.array_equal(mask, ~expected) for mask in actual)
    for collection in price.collections:
        for path in collection.get_paths():
            assert np.isin(path.vertices[:, 0], date2num(out.time[both])).all()


def assert_plot_uses_override(out, monkeypatch):
    calls = []
    spec = {
        "schema_version": 1, "series": {"rsi": {"rank": 1, "unit": "index", "scale": "rsi", "range": [0, 100]}},
        "layers": [{"kind": "line", "field": "rsi", "panel": "price", "stroke": "dashed"}],
    }

    def override(result):
        calls.append(result)
        return spec

    monkeypatch.setattr(type(out), "drawing_metadata", override, raising=False)
    fig = out.plot()
    assert calls and all(result is out for result in calls), "plot ignored the public metadata method"
    assert len(fig.axes) == 2, "metadata override must remove the old indicator panel"
    lines = fig.axes[0].lines
    assert len(lines) == 1 and lines[0].get_label() == "rsi"
    assert lines[0].get_linestyle() == "--"
    np.testing.assert_array_equal(lines[0].get_ydata(), out.rsi)


def test_public_metadata_override_changes_artist_and_panel(regular_pool, monkeypatch):
    assert_plot_uses_override(regular_pool.RSI(period=14), monkeypatch)


def test_public_ohlcv_resolves_named_roles(regular_pool, monkeypatch):
    out = regular_pool.OHLCV()[:5]
    spec = metadata(out)
    candles = next(layer for layer in spec["layers"] if layer["kind"] == "candles")
    candles["open"], candles["close"] = candles["close"], candles["open"]
    invocations = []

    def override(result):
        invocations.append(result)
        return spec

    monkeypatch.setattr(type(out), "drawing_metadata", override)
    fig = out.plot()
    assert invocations and all(result is out for result in invocations)
    expected = SimpleNamespace(open=out.close, close=out.open, high=out.high, low=out.low, volume=out.volume)
    assert_source_background(fig, expected, out)


def test_unknown_result_fallback_only_plots_vectors_and_show(regular_pool, monkeypatch):
    quotes = regular_pool.OHLCV()[:5]
    values = np.array([17., np.nan, 23., 11., 10.])
    out = lti.IndicatorData({
        "indicators": regular_pool, "name": "ExternalUnknown", "symbol": quotes.symbol,
        "timeframe": quotes.timeframe, "time": quotes.time, "allowed_nan": True,
        "reading": values, "matrix": np.ones((5, 2)),
    })
    assert metadata(out)["layers"] == []
    fig = out.plot()
    assert len(fig.axes) == 2
    assert_source_background(fig, quotes, out)
    lines = fig.axes[0].lines
    assert len(lines) == 1 and lines[0].get_label() == "reading"
    np.testing.assert_array_equal(date2num(lines[0].get_xdata()), date2num(out.time))
    np.testing.assert_array_equal(lines[0].get_ydata(), values)
    shown = []
    monkeypatch.setattr(Figure, "show", lambda f: shown.append(f))
    assert callable(out.show) and callable(quotes.show)
    out.show()
    quotes.show()
    assert len(shown) == 2
    assert [line.get_label() for line in shown[0].axes[0].lines] == ["reading"]
    assert_source_background(shown[1], quotes, quotes)


def test_vc_and_adl_plot_declared_additions(regular_pool, minute_pool, monkeypatch):
    vc = minute_pool[0].VolumeClusters(SYMBOL, "1h", timeframe_low="1m", bars_on_bins=5)
    adl = regular_pool.ADL(ma_period=14)
    adl_fig = adl.plot()
    assert len(adl_fig.axes) == 3
    assert {line.get_label() for line in adl_fig.axes[-1].lines} == {"adl", "adl_smooth"}

    def reject_source(*args):
        pytest.fail("VolumeClusters must plot its own OHLCV")

    monkeypatch.setattr(type(vc), "source_ohlcv", reject_source)
    displayed = vc[-5:]
    fig = displayed.plot()
    assert len(fig.axes) == 3
    centered = date2num(displayed.time + np.timedelta64(30, "m"))
    # TASK-054 adds transparent heatmap overlays; the regular OHLCV artist
    # widths and filled colors remain pinned by assert_source_background above.
    # Compare every price and interval center without requiring a wick rectangle.
    from volume_clusters_plot.test_public_plot import check_overlays
    ends = np.array([displayed.timeframe.next_bar_time(t) for t in displayed.time],
                    dtype=displayed.time.dtype)
    check_overlays(fig, displayed.data, ends)
    (peak,) = fig.axes[0].lines
    assert peak.get_label() == "mv_price"
    np.testing.assert_array_equal(peak.get_ydata(), vc.mv_price[-5:])


# ----------------------------------------------------------------- TASK-035 Supertrend contract
#
# The approved rename must land on the drawing surface too: the projected metadata of the
# result, its slice and its copy reference the mid line as `supertrend_mid`, and the Agg
# canvas carries exactly one renamed pair of lines with the real numeric values. These
# expectations come from the approved contract text, not from any implementation.

def test_supertrend_drawing_metadata_names_the_new_mid_series_everywhere(regular_pool):
    out = regular_pool.Supertrend()
    for label, result in (('result', out), ('slice', out[:5]), ('copy', out.copy())):
        spec = metadata(result)
        lines = [layer for layer in spec['layers'] if layer['kind'] == 'line']
        assert [layer['field'] for layer in lines] == ['supertrend', 'supertrend_mid'], label
        assert {layer['group'] for layer in lines} == {'supertrend'}, label
        assert {'supertrend', 'supertrend_mid'} <= set(spec['series']), label
        assert 'sumpertrend_mid' not in json.dumps(spec), label


def test_supertrend_agg_plot_draws_both_renamed_lines_without_duplicates(regular_pool):
    out = regular_pool.Supertrend()
    fig = out.plot()
    fig.canvas.draw()
    price = fig.axes[0]
    lines = [line for line in price.lines if not line.get_label().startswith('_')]
    labels = [line.get_label() for line in lines]
    assert sorted(labels) == ['supertrend', 'supertrend_mid']
    assert len(labels) == len(set(labels)), 'a renamed series must not leave a duplicate line'
    for line in lines:
        np.testing.assert_array_equal(line.get_ydata(), out.data[line.get_label()])
        np.testing.assert_array_equal(date2num(line.get_xdata()), date2num(out.time))


# -------------------------------------------------------------------- OBV renamed output series
#
# The owner-approved OBV rename must land on the drawing surface too: the projected
# metadata of the result, its slice and its copy reference the line as `obv` with no
# remaining `OBV` token, and the Agg canvas carries exactly one line named `obv` with
# the real numeric values. These expectations come from the approved contract text.

def test_obv_drawing_metadata_names_the_renamed_series_everywhere(regular_pool):
    out = regular_pool.OBV()
    for label, result in (('result', out), ('slice', out[:5]), ('copy', out.copy())):
        spec = metadata(result)
        assert list(spec['series']) == ['obv'], label
        assert [layer['field'] for layer in spec['layers'] if layer['kind'] == 'line'] == ['obv'], label
        assert 'OBV' not in json.dumps(spec), label


def test_obv_agg_plot_draws_the_renamed_line_without_duplicates(regular_pool):
    out = regular_pool.OBV()
    fig = out.plot()
    fig.canvas.draw()
    lines = [line for line in fig.axes[-1].lines if not line.get_label().startswith('_')]
    labels = [line.get_label() for line in lines]
    assert labels == ['obv'], 'the renamed series must appear exactly once on its own panel'
    (line,) = lines
    np.testing.assert_array_equal(line.get_ydata(), out.data['obv'])
    np.testing.assert_array_equal(date2num(line.get_xdata()), date2num(out.time))
