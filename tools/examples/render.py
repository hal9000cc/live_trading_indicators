"""Public LTI calculations and Figure styling for the showcase notebook."""

import io
from copy import copy
import json
import logging
import os
from pathlib import Path
import sys
from types import ModuleType

from cycler import cycler
from IPython.display import Image, display
import matplotlib as mpl
import matplotlib.pyplot as plt
import matplotlib.patheffects as effects
from matplotlib.ticker import MaxNLocator
import numpy as np

import live_trading_indicators as lti
from live_trading_indicators.datasources.online_source import OnlineSource
from live_trading_indicators.drawing_metadata import layer_roles

from .snapshot import CADENCE, FIELDS, digest, load_snapshot, millis, quote_tables, utc, write_json
from .verify import block_network, process_identity


PARAMETERS = {
    "CCI": {"period": 14},
    "EMA": {"period": 14},
    "FibonacciRetracement": {"deviation": 1.25, "pivot_legs": 6},
    "MA": {"period": 21},
    "MACD": {"period_short": 12, "period_long": 26, "period_signal": 9},
    "OHLCVM": {"timeframe_low": "1m", "bars_on_bins": 5},
    "RSI": {"period": 14},
    "SMA": {"period": 14},
    "TEMA": {"period": 21},
    "TRIX": {"period": 13},
    "VWMA": {"period": 14},
    "VolumeClusters": {"timeframe_low": "1m", "bars_on_bins": 5},
    "ZigZag": {"delta": 0.007, "pivot_legs": 6},
}
THEME = {
    "font.size": 11,
    "figure.facecolor": "white",
    "axes.facecolor": "#fafbfd",
    "axes.edgecolor": "#aab3bf",
    "axes.labelcolor": "#233247",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.prop_cycle": cycler(color=["#3356a5", "#be520a", "#087964", "#9143a0", "#bf3d55",
                                    "#5f6a29", "#6f4c3b", "#276f91", "#6f58be", "#54606f", "#b06e00"]),
    "grid.color": "#b8c2cf",
    "grid.alpha": 0.55,
    "lines.linewidth": 1.4,
    "xtick.color": "#233247",
    "ytick.color": "#233247",
    "timezone": "UTC",
}


def span(rows, timeframe):
    return rows[0][0], rows[-1][0] + CADENCE[timeframe]


def time64(ms):
    return np.datetime64(ms, "ms")


def fields(rows):
    return tuple(np.asarray(column, dtype=dtype)
                 for column, dtype in zip(zip(*rows), ("datetime64[ms]",) + ("float64",) * 5))


class SnapshotSource(OnlineSource):
    """Finite transport over the retained quotes. LTI handles history and SQLite."""

    def __init__(self, snapshot, tables):
        self.history_start = time64(min(rows[0][0] for rows in tables.values()))
        self.symbol = snapshot["symbol"]
        self.tables = {tf: fields(rows) for tf, rows in tables.items()}
        self.requests = []

    @staticmethod
    def datasource_name():
        return "showcase_snapshot"

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        if symbol != self.symbol:
            raise ValueError(f"Unexpected snapshot instrument: {symbol}")
        columns = self.tables[str(timeframe)]
        mask = (columns[0] >= time_start) & (columns[0] <= time_end)
        count = int(mask.sum())
        self.requests.append({"timeframe": str(timeframe), "start": str(time_start),
                              "end": str(time_end), "rows": count})
        if not count:
            self._confirm_empty_window(symbol, timeframe, time_start, time_end)
            return None
        return tuple(field[mask] for field in columns)


class RefusingSource(SnapshotSource):
    def __init__(self, history_start):
        self.history_start = time64(history_start)
        self.fetches = 0

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        self.fetches += 1
        raise AssertionError(f"Observer attempted to fetch {symbol} {timeframe} {time_start}–{time_end}")


def pool(source, runtime, begin, end):
    adapter = ModuleType(source.datasource_name())
    adapter.get_source = lambda config, datasource_id, exchange_params: source
    return lti.Indicators(adapter, time64(begin), time64(end - 1), print_log=False, log_level="DEBUG",
                          log_folder=str(runtime / "logs"), quotation_database=str(runtime / "cache.sqlite3"),
                          compression_type="gzip", restore_empty_bars=False, request_trys=1)


def compare_public(pool_, symbol, timeframe, rows):
    begin, end = span(rows, timeframe)
    result = pool_.OHLCV(symbol, timeframe, time64(begin), time64(end - 1))
    for field, expected in zip(FIELDS, fields(rows)):
        np.testing.assert_array_equal(result.data[field], expected, err_msg=f"{timeframe}.{field}")
    return len(result)


class Showcase:
    def __init__(self):
        block_network()
        logging.getLogger("numba").setLevel(logging.WARNING)
        runtime = Path(os.environ["SHOWCASE_OUTPUT"])
        path = Path(os.environ["SHOWCASE_SNAPSHOT"])
        self.snapshot = load_snapshot(path)
        self.runtime = runtime
        tables = quote_tables(self.snapshot, os.environ["SHOWCASE_PROFILE"])
        self.transport = SnapshotSource(self.snapshot, tables)
        self.history = span(self.snapshot["bars"]["1h"], "1h")
        write_json(runtime / "kernel.json", process_identity())
        self.pool = pool(self.transport, runtime, *self.history)

        for timeframe, rows in tables.items():
            begin, end = span(rows, timeframe)
            compare_public(pool(self.transport, runtime, begin, end), self.snapshot["symbol"], timeframe, rows)
        print(f"live_trading_indicators {lti.__version__} | Python {sys.version.split()[0]} "
              f"| Matplotlib {mpl.__version__}")
        print(f'{self.snapshot["source"]} | {self.snapshot["symbol"]} | {self.snapshot["kind"]} | UTC')
        print("Calculation history (hourly, end exclusive):", *map(utc, self.history))
        print("Snapshot SHA-256:", digest(path))

    def plot(self, example):
        key = {"VolumeClusters": "clusters", "RangeBars": "range"}.get(example, "display")
        window = self.snapshot["windows"][key]
        begin, end = map(millis, window)
        symbol = self.snapshot["symbol"]
        if example == "RangeBars":
            params = {"range_size": self.snapshot["rangeWidth"], "timeframe_low": "1m"}
            range_pool = pool(self.transport, self.runtime, begin, end)
            series = range_pool.range_bars(symbol, **params)
            result = series.OHLCV()
        else:
            result = getattr(self.pool, example)(symbol, "1h", time64(begin), time64(end - 1),
                                                **PARAMETERS.get(example, {}))
            params = {key: str(value) if isinstance(value, lti.Timeframe) else value
                      for key, value in result.data.get("parameters", {}).items()}

        if not len(result):
            raise ValueError(f"{example} produced no rows")
        metadata = result.drawing_metadata()
        plotted_fields = {layer[role] for layer in metadata["layers"] for role in layer_roles(layer)}
        if not metadata["layers"]:
            plotted_fields = set(metadata["series"])
        finite = {field: int(np.isfinite(result.data[field]).sum()) for field in sorted(plotted_fields)}
        if not all(finite.values()):
            raise ValueError(f"{example} has a non-finite plotted series: {finite}")
        details = {"example": example, "version": lti.__version__, "source": self.snapshot["source"],
                   "symbol": symbol, "window": window, "parameters": params, "rows": len(result),
                   "timeframe": str(result.timeframe), "finiteValues": finite, "status": "ok"}
        print(f'{symbol} · {details["timeframe"]} source · {window[0]} to {window[1]} '
              f'(end exclusive) · {len(result)} rows')
        print("Parameters:", ", ".join(f"{key}={value}" for key, value in params.items()) or "None")
        print("SHOWCASE " + json.dumps(details, allow_nan=False, sort_keys=True))

        with mpl.rc_context(THEME):
            try:
                fig = result.plot()
                style(fig, example, symbol)
                buffer = io.BytesIO()
                fig.savefig(buffer, format="png", dpi=160)
                display(Image(data=buffer.getvalue(), width=860))
            finally:
                plt.close("all")
        if plt.get_fignums():
            raise RuntimeError(f"{example} leaked a figure")

    def finish(self):
        if plt.get_fignums():
            raise RuntimeError("Open figures at notebook completion")
        write_json(self.runtime / "transport.json", self.transport.requests)


def style(fig, example, symbol):
    if example == "RangeBars":
        fig.set_size_inches(8.6, 4.4)
        return

    if example == "VolumeClusters":
        fig.set_size_inches(8.6, 5.4)
        fig.suptitle(f"{example} · {symbol}", y=0.975)
        fig.axes[0].yaxis.set_major_locator(MaxNLocator(nbins=5))
        fig.axes[1].yaxis.set_major_locator(MaxNLocator(nbins=3))
        return

    if example == "VolumeOsc":
        style_volume_oscillator(fig)
    if example == "Supertrend":
        mid, = [line for line in fig.axes[0].lines if line.get_label() == "supertrend_mid"]
        mid.set_color("#803e99")
        mid.set_linestyle("--")
        mid.set_linewidth(2)
        mid.set_zorder(10)
        mid.set_path_effects([effects.Stroke(linewidth=3.5, foreground="white"), effects.Normal()])
    if example == "StochRSI":
        panel = fig.axes[-1]
        panel.set_ylim(-8, 108)
        panel.set_yticks([0, 20, 50, 80, 100])
        for value in (0, 100):
            panel.axhline(value, color="#667085", linewidth=0.6, linestyle=":", zorder=0)
    if example == "FibonacciRetracement":
        for line in fig.axes[0].lines:
            if line.get_label().startswith(("level_1_", "level_2_", "level_3_", "level_4_")):
                line.set_linestyle("--")

    axes = fig.axes
    height = 6 if example in {"FibonacciRetracement", "PivotPoints"} else 3.8 + 1.35 * (len(axes) - 2)
    fig.set_size_inches(8.6, height)
    fig.suptitle(f"{example} · {symbol}", y=0.965)
    needs_legend = any(axis.get_legend_handles_labels()[0] for axis in axes)
    right = 0.745 if needs_legend else 0.88
    fig.subplots_adjust(left=0.115, right=right, top=0.865, bottom=0.15, hspace=0.19)
    for i, axis in enumerate(axes):
        axis.set_title("")
        axis.yaxis.set_major_locator(MaxNLocator(nbins=5 if i == 0 else 4, prune="both"))
        for label in axis.texts:
            label.set_position((1.025, 0.985))
            label.set_horizontalalignment("left")
        handles, labels = axis.get_legend_handles_labels()
        if axis.lines:
            for container in axis.containers:
                if container.get_label() in labels:
                    for patch in container:
                        patch.set_alpha(0.45)
        if handles:
            axis.legend(handles, labels, loc="upper left", bbox_to_anchor=(1.02, 0.83),
                        borderaxespad=0, frameon=False, fontsize=10, labelspacing=0.25)
    axes[-1].set_xlabel("Time (UTC)")
    if example == "StochRSI":
        axes[-1].set_yticks([0, 20, 50, 80, 100])
    if example == "FibonacciRetracement":
        fibonacci_detail(fig)


def fibonacci_detail(fig):
    """Keep the full public overview and add a magnified view of its artists."""
    price, volume = fig.axes
    bounds = [collection.get_datalim(price.transData) for collection in price.collections]
    lows = [box.ymin for box in bounds if np.isfinite(box.ymin)]
    highs = [box.ymax for box in bounds if np.isfinite(box.ymax)]
    lows.extend(patch.get_y() for patch in price.patches if hasattr(patch, "get_y"))
    highs.extend(patch.get_y() + patch.get_height() for patch in price.patches
                 if hasattr(patch, "get_height"))
    low, high = min(lows), max(highs)
    grid = fig.add_gridspec(3, 1, height_ratios=[2, 3, 1])
    price.set_subplotspec(grid[0])
    volume.set_subplotspec(grid[2])
    detail = fig.add_subplot(grid[1], sharex=price)
    for artists, add in ((price.lines, detail.add_line), (price.collections, detail.add_collection),
                         (price.patches, detail.add_patch)):
        for artist in artists:
            duplicate = copy(artist)
            duplicate.axes = None
            duplicate.set_transform(detail.transData)
            duplicate.set_clip_path(detail.patch)
            add(duplicate)
    margin = (high - low) * 0.08
    detail.set_ylim(low - margin, high + margin)
    detail.yaxis.set_major_locator(MaxNLocator(nbins=5))
    detail.tick_params(labelbottom=False)
    detail.grid(visible=True, linestyle=":")
    price.set_ylabel("All levels")
    detail.set_ylabel("Price detail")
    fig.set_size_inches(8.6, 8)


def style_volume_oscillator(fig):
    price, volume = fig.axes[:2]
    oscillators = [line for line in price.lines if line.get_label() == "osc"]
    if not oscillators:
        return

    line, = oscillators
    grid = fig.add_gridspec(3, 1, height_ratios=[3, 1, 1])
    price.set_subplotspec(grid[0])
    volume.set_subplotspec(grid[1])
    volume.tick_params(labelbottom=False)
    panel = fig.add_subplot(grid[2], sharex=price)

    # Reposition the public plot's percent artist without recalculating the series.
    line.remove()
    line.set_transform(panel.transData)
    line.set_clip_path(panel.patch)
    panel.add_line(line)
    panel.autoscale_view()
    panel.grid(visible=True, linestyle=":")
    panel.set_ylabel("Oscillator (%)")

    if price.get_legend() is not None:
        price.get_legend().remove()
    price.relim()
    price.autoscale_view(scalex=False)
