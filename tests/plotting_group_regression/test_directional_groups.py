"""TASK-011: five manual bars, real public/direct plots, no market fixtures."""

from datetime import datetime, timedelta
import importlib
import inspect
import os
from pathlib import Path

import matplotlib
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import to_rgba
from matplotlib.container import BarContainer
from matplotlib.dates import date2num
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators import plotting
from live_trading_indicators.timeframe import Timeframe


# Independent literal inputs and price oracles; none are obtained from LTI.
CASES = {
    "all-up": {
        "open": (9, 10, 11, 12, 13),
        "high": (12, 13, 14, 15, 16),
        "low": (7, 8, 9, 10, 11),
        "body_bottom": (9, 10, 11, 12, 13),
        "body_height": (1, 1, 1, 1, 1),
        "wick_height": (5, 5, 5, 5, 5),
        "colors": ("green", "green", "green", "green", "green"),
    },
    "all-down": {
        "open": (11, 12, 13, 14, 15),
        "high": (13, 14, 15, 16, 17),
        "low": (8, 9, 10, 11, 12),
        "body_bottom": (10, 11, 12, 13, 14),
        "body_height": (1, 1, 1, 1, 1),
        "wick_height": (5, 5, 5, 5, 5),
        "colors": ("red", "red", "red", "red", "red"),
    },
    "all-doji": {
        "open": (10, 11, 12, 13, 14),
        "high": (12, 13, 14, 15, 16),
        "low": (8, 9, 10, 11, 12),
        "body_bottom": (10, 11, 12, 13, 14),
        "body_height": (0, 0, 0, 0, 0),
        "wick_height": (4, 4, 4, 4, 4),
        "colors": ("red", "red", "red", "red", "red"),
    },
    "mixed": {
        "open": (9, 12, 12, 12, 15),
        "high": (12, 14, 14, 15, 17),
        "low": (7, 9, 10, 10, 12),
        "body_bottom": (9, 11, 12, 12, 14),
        "body_height": (1, 1, 0, 1, 1),
        "wick_height": (5, 5, 4, 5, 5),
        "colors": ("green", "red", "red", "green", "red"),
    },
}
CLOSE = (10, 11, 12, 13, 14)
VOLUME = (2, 3, 5, 7, 11)
TIMESTAMPS = tuple(datetime(2022, 7, 1) + timedelta(hours=i) for i in range(5))
DATE_CENTERS = date2num(TIMESTAMPS)
WIDTHS = {"body": 0.8 / 24, "wick": 0.2 / 24, "volume": 0.8 / 24}
# Only date-number arithmetic gets a tolerance (~8.6 microseconds), never prices.
DATE_ATOL = 1e-10


@pytest.fixture(autouse=True)
def close_figures(record_property):
    assert not plt.get_fignums(), "A preceding test leaked a figure"
    try:
        yield
    finally:
        # Public plot may raise before returning its newly allocated figure.
        plt.close("all")
        remaining = plt.get_fignums()
        record_property("figures_remaining_after_cleanup", remaining)
        assert remaining == []


@pytest.fixture(params=tuple(CASES))
def manual_case(request, record_property):
    expected = CASES[request.param]
    frame = manual_frame(expected)
    before = frame.copy(deep=True)
    try:
        yield frame, expected
    finally:
        pd.testing.assert_frame_equal(frame, before, check_exact=True)
        record_property("frame_unchanged", True)


def manual_frame(expected):
    return pd.DataFrame({
        "time": pd.to_datetime(TIMESTAMPS),
        "open": np.array(expected["open"], dtype=float),
        "high": np.array(expected["high"], dtype=float),
        "low": np.array(expected["low"], dtype=float),
        "close": np.array(CLOSE, dtype=float),
        "volume": np.array(VOLUME, dtype=float),
    })


@pytest.fixture
def direct_inputs(manual_case, record_property):
    frame, _ = manual_case
    inputs = {
        name: frame[name].to_numpy(
            dtype="datetime64[ms]" if name == "time" else float, copy=True
        )
        for name in ("time", "open", "high", "low", "close", "volume")
    }
    before = {name: (value.copy(), value.flags.writeable) for name, value in inputs.items()}
    try:
        yield inputs
    finally:
        for name, value in inputs.items():
            original, writable = before[name]
            np.testing.assert_array_equal(value, original, strict=True)
            assert value.flags.writeable == writable
        record_property("direct_arrays_unchanged", True)


def assert_containers(axis):
    """Account for every data-bearing container, including potential fake bars."""
    container_patches = []
    for container in axis.containers:
        assert isinstance(container, BarContainer)
        assert len(container.patches) > 0, "Empty directional bar call"
        assert container.orientation == "vertical"
        assert len(container.datavalues) == len(container.patches)
        np.testing.assert_array_equal(
            container.datavalues, [patch.get_height() for patch in container.patches]
        )
        container_patches.extend(container.patches)
    assert len(container_patches) == len(axis.patches)
    assert len({id(patch) for patch in container_patches}) == len(axis.patches)
    assert {id(patch) for patch in container_patches} == {id(patch) for patch in axis.patches}
    assert not axis.lines
    assert not axis.collections


def assert_artists(axis, expected, kinds):
    """Classify by width independently from datetime, never directional order."""
    assert len(axis.patches) == 5 * len(kinds), "Incorrect artist count"
    observed = {}
    for patch in axis.patches:
        matching_widths = [
            kind for kind in kinds
            if abs(patch.get_width() - WIDTHS[kind]) <= DATE_ATOL
        ]
        assert len(matching_widths) == 1, f"Unexpected width: {patch.get_width()}"
        kind = matching_widths[0]
        center = patch.get_x() + patch.get_width() / 2
        matching_times = np.flatnonzero(np.abs(DATE_CENTERS - center) <= DATE_ATOL)
        assert len(matching_times) == 1, f"Unexpected datetime center: {center}"
        index = int(matching_times[0])
        key = kind, index
        assert key not in observed, f"Duplicate artist: {key}"
        observed[key] = patch

        if kind == "volume":
            height, bottom = VOLUME[index], 0
        elif kind == "body":
            height, bottom = expected["body_height"][index], expected["body_bottom"][index]
        else:
            height, bottom = expected["wick_height"][index], expected["low"][index]
        assert patch.get_height() == height, f"Incorrect {kind} height at {index}"
        assert patch.get_y() == bottom, f"Incorrect {kind} bottom at {index}"
        assert patch.get_facecolor() == to_rgba(expected["colors"][index]), f"Incorrect {kind} color at {index}"
        assert patch.axes is axis
        assert patch.get_visible()
    assert set(observed) == {(kind, index) for kind in kinds for index in range(5)}
    assert_containers(axis)
    return observed


def save_png(fig, filename):
    assert matplotlib.get_backend().lower() == "agg"
    assert isinstance(fig.canvas, FigureCanvasAgg)
    assert plt.get_fignums() == [fig.number]
    fig.canvas.draw()
    fig.savefig(filename, format="png")
    assert filename.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert filename.stat().st_size > 1000


def test_direct_candles(manual_case, direct_inputs, tmp_path):
    _, expected = manual_case
    fig, axis = plt.subplots()
    plotting.plot_ohlcv(
        axis, Timeframe.t1h, direct_inputs["time"], direct_inputs["open"],
        direct_inputs["high"], direct_inputs["low"], direct_inputs["close"],
    )
    assert fig.axes == [axis]
    assert_artists(axis, expected, ("body", "wick"))
    save_png(fig, tmp_path / "direct-candles.png")


def test_direct_volumes(manual_case, direct_inputs, tmp_path):
    _, expected = manual_case
    fig, axis = plt.subplots()
    plotting.plot_volumes(
        axis, Timeframe.t1h, direct_inputs["time"], direct_inputs["open"],
        direct_inputs["close"], direct_inputs["volume"],
    )
    assert fig.axes == [axis]
    assert_artists(axis, expected, ("volume",))
    save_png(fig, tmp_path / "direct-volumes.png")


def test_public_ohlcv(manual_case, tmp_path):
    frame, expected = manual_case
    fig = lti.Indicators(frame).OHLCV().plot()
    assert len(fig.axes) == 2
    price, volume = fig.axes
    assert price.get_shared_x_axes().joined(price, volume)
    assert "Price" in [text.get_text() for text in price.texts]
    assert "Volume" in [text.get_text() for text in volume.texts]
    assert_artists(price, expected, ("body", "wick"))
    assert_artists(volume, expected, ("volume",))
    save_png(fig, tmp_path / "public-ohlcv.png")


def test_actual_local_source_and_isolation(lti_environment, record_property, pytestconfig):
    """Check the explicit pytest source selection, including read-only fix runs."""
    # Normally the accepted pyproject selects this checkout's src. An external
    # read-only run may explicitly select the coder's src with -o pythonpath=...;
    # record that choice rather than pretending the base contains the fix.
    configured_paths = pytestconfig.getini("pythonpath")
    assert configured_paths
    source = Path(configured_paths[0]).resolve() / "live_trading_indicators"
    assert Path(lti.__file__).resolve() == source / "__init__.py"
    assert Path(plotting.__file__).resolve() == source / "plotting.py"
    for function in (plotting.plot_ohlcv, plotting.plot_volumes):
        assert Path(inspect.getfile(function)).resolve() == source / "plotting.py"
    assert Path(inspect.getfile(lti.Indicators)).resolve() == source / "indicators_set" / "__init__.py"
    config = importlib.import_module("live_trading_indicators.config")
    assert Path(config.get_home_folder()).resolve() == lti_environment.lti_home.resolve()
    for variable in ("MPLCONFIGDIR", "NUMBA_CACHE_DIR"):
        assert Path(os.environ[variable]).is_relative_to(lti_environment.root.parent)
    assert matplotlib.get_backend().lower() == "agg"
    record_property("expected_source_directory", str(source))
    record_property("actual_lti_file", str(Path(lti.__file__).resolve()))
    record_property("actual_plotting_file", str(Path(plotting.__file__).resolve()))
    record_property("isolated_lti_home", config.get_home_folder())


@pytest.fixture
def mixed_artists():
    """A real public plot, validated before any deliberate artist corruption."""
    expected = CASES["mixed"]
    fig = lti.Indicators(manual_frame(expected)).OHLCV().plot()
    price, volume = fig.axes
    candles = assert_artists(price, expected, ("body", "wick"))
    volumes = assert_artists(volume, expected, ("volume",))
    return price, volume, {**candles, **volumes}


@pytest.mark.parametrize("kind", ("body", "wick", "volume"))
@pytest.mark.parametrize("corruption", ("height", "bottom", "center", "width", "color", "missing"))
def test_oracle_rejects_corrupted_real_artists(mixed_artists, kind, corruption):
    """Kill realistic regressions without replacing LTI or synthesizing its bars.

    Index 2 is doji: its body must exist with exact zero height and red color.
    One-ULP price changes must fail, unlike the bounded datetime tolerance.
    """
    price, volume, artists = mixed_artists
    patch = artists[kind, 2]
    if corruption == "height":
        patch.set_height(np.nextafter(patch.get_height(), np.inf))
        message = "height"
    elif corruption == "bottom":
        patch.set_y(np.nextafter(patch.get_y(), np.inf))
        message = "bottom"
    elif corruption == "center":
        patch.set_x(patch.get_x() + 0.5 / 24)
        message = "datetime center"
    elif corruption == "width":
        patch.set_width(patch.get_width() * 1.1)
        message = "width"
    elif corruption == "color":
        patch.set_facecolor("green")
        message = "color"
    else:
        patch.remove()
        message = "artist count"
    with pytest.raises(AssertionError, match=message):
        assert_artists(
            volume if kind == "volume" else price, CASES["mixed"],
            ("volume",) if kind == "volume" else ("body", "wick"),
        )
