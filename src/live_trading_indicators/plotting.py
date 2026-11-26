from typing import TYPE_CHECKING

import numpy as np
from packaging import version
import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib import patheffects, ticker
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.colors import ListedColormap, Normalize
from .constants import TIME_TYPE_UNIT
from .drawing_metadata import LAYER_ROLES, OHLCV_LAYERS, layer_roles
from .exceptions import LTIException
from .indicator_data import OHLCV_data

if TYPE_CHECKING:
    from .range_bars import RangeBarsData

MATPLOTLIB_VERSION_REQUIRED = '3.5.1'

COLOR_UP = 'green'
COLOR_DOWN = 'red'
COLOR_MV = 'blue'
COLOR_HIST_UP = 'green'
COLOR_HIST_DOWN = 'red'

if version.parse(mpl.__version__) < version.parse(MATPLOTLIB_VERSION_REQUIRED):
    raise LTIException(f'Requires a version of matplotlib at least {MATPLOTLIB_VERSION_REQUIRED}')


@ticker.FuncFormatter
def volume_major_formatter(x, pos):

    if x == 0:
        return '0'
    elif x % 1000000000 == 0:
        return f'{int(x // 1000000000):d}G'
    elif x % 1000000 == 0:
        return f'{int(x // 1000000):d}M'
    elif x % 1000 == 0:
        return f'{int(x // 1000):d}K'
    elif x % 1 == 0:
        return f'{int(x):d}'

    return f'{x}'


def _parameter_repr(value):

    try:
        return repr(value)
    except ValueError:
        if not isinstance(value, int):
            raise
        return f'<integer with {value.bit_length()} bits>'


def indicator_data_plot(indicator_data):

    metadata = indicator_data.drawing_metadata()
    candles, volume, panels = _plot_layout(metadata)
    clusters = next((layer for layer in panels['price'] if layer['kind'] == 'volume_clusters'), None)

    plt.rcParams['axes.axisbelow'] = True

    gridspec_kw = {'height_ratios': [3] + [1] * (len(panels) - 1)}
    fig, axis = plt.subplots(len(panels), 1, sharex=True, dpi=200, gridspec_kw=gridspec_kw)
    fig.set_size_inches(8, 4.8)

    ax_price, ax_volume = axis[:2]
    plt.subplots_adjust(hspace=0)

    if clusters is not None:
        ax_price.xaxis_date(tz='UTC')
    cdf = mpl.dates.ConciseDateFormatter(ax_price.xaxis.get_major_locator(),
                                        tz='UTC' if clusters is not None else None)
    ax_price.xaxis.set_major_formatter(cdf)

    timeframe = indicator_data.timeframe
    time = indicator_data.time
    symbol = indicator_data.symbol
    source = indicator_data.source

    background = indicator_data
    if candles is None or volume is None:
        if not isinstance(indicator_data, OHLCV_data):
            background = indicator_data.source_ohlcv()

    candle_data = indicator_data.data if candles is not None else background.data
    candles = candles or OHLCV_LAYERS[0]
    opening, high, low, closing = (candle_data[candles[role]] for role in LAYER_ROLES['candles'])

    volume_data = indicator_data.data if volume is not None else background.data
    volume = volume or OHLCV_LAYERS[1]
    volumes = volume_data[volume['field']]
    if clusters is None:
        plot_ohlcv(ax_price, timeframe, time, opening, high, low, closing)
        plot_volumes(ax_volume, timeframe, time, opening, closing, volumes)
    else:
        fig.subplots_adjust(left=0.13, bottom=0.16, top=0.79, hspace=0.16)
        end_time = np.array([timeframe.next_bar_time(start) for start in time], dtype=time.dtype)
        start, end = mpl.dates.date2num(time), mpl.dates.date2num(end_time)
        centers = time + (end_time - time) // 2
        _plot_cluster_columns(ax_price, start, end, indicator_data.data, clusters)
        _plot_cluster_candles(ax_price, centers, end - start, opening, high, low, closing)
        peak = clusters['peak']
        ax_price.plot(centers, indicator_data.data[peak], linestyle='none', marker='o', markersize=3.5,
                      color='#efab2e', markeredgecolor='#25222b', markeredgewidth=0.65, zorder=5, label=peak)
        plot_volumes(ax_volume, timeframe, centers, opening, closing, volumes, width_bar=(end - start) * 0.8)
        ax_volume.set_ylim(bottom=0)
        if volumes.size and np.all(volumes == 0):
            ax_volume.set_yticks([0])
        ax_volume.set_xlabel('Time (UTC)')

    for ax, layers in zip(axis, panels.values()):
        for layer in layers:
            if layer is not clusters:
                _plot_layer(ax, timeframe, time, indicator_data.data, layer)

    need_legend = False
    for i_ax, ax in enumerate(axis):

        ax.grid(visible=True, linestyle=':')

        if i_ax == 0:
            ax_label = 'Price'
        elif i_ax == 1:
            ax_label = 'Volume'
            if clusters is None:
                ax.yaxis.set_major_formatter(volume_major_formatter)
        elif i_ax > 1:
            ax_label = indicator_data.name
        else:
            ax_label = None

        if clusters is not None and i_ax < 2:
            ax.set_ylabel(ax_label)
        elif ax_label:
            ax.text(0.99, 0.97, ax_label, transform=ax.transAxes, verticalalignment='top', horizontalalignment='right')

        handles, labels = ax.get_legend_handles_labels()
        if len(handles) > 0:
            if need_legend or len(handles) >= (2 if i_ax > 0 and len(axis) < 4 else 1):
                if clusters is not None and i_ax == 0:
                    labels = ['Price of highest-volume bin (mv_price)' if label == clusters['peak'] else label
                              for label in labels]
                    ax.legend(handles, labels, loc='lower left', bbox_to_anchor=(0, 1),
                              borderaxespad=0, frameon=False, fontsize='small')
                else:
                    ax.legend(loc='upper left', framealpha=0.5)
                need_legend = True

    parameters = indicator_data.data.get('parameters')
    if parameters is not None:
        subtitle = ', '.join(f'{key}={_parameter_repr(value)}' for key, value in parameters.items())
        if clusters is None:
            ax_price.set_title(subtitle, fontsize='small')
        else:
            fig.text(0.5, 0.91, subtitle, ha='center', va='top', fontsize='small')

    if isinstance(indicator_data, OHLCV_data):
        title = f'{symbol} {timeframe!s} [{source}]'
    else:
        title = f'{indicator_data.name} ({symbol} {timeframe!s} [{source}])'

    fig.suptitle(title)
    fig.canvas.manager.set_window_title(f'live_trading_indicators - {title}')
    return fig


def _plot_layout(metadata):
    series = metadata['series']
    layers = metadata['layers']
    candles = next((layer for layer in layers if layer['kind'] == 'candles'), None)
    if candles is None and any(layer['kind'] == 'volume_clusters' for layer in layers):
        # The v1 cluster layer describes the matrix; the accompanying OHLCV uses standard fields.
        ohlcv = OHLCV_LAYERS[0]
        if all(series.get(ohlcv[role], {}).get('scale') == 'price' for role in LAYER_ROLES['candles']):
            candles = ohlcv

    volume = None
    if candles is not None:
        volume = next((layer for layer in layers
                       if layer['kind'] == 'bars' and series[layer['field']]['scale'] == 'volume'), None)
        if candles is OHLCV_LAYERS[0] and series.get('volume', {}).get('scale') == 'volume':
            volume = volume or OHLCV_LAYERS[1]

    panels = {'price': [], 'volume': []}
    if not layers:
        panels['price'].extend({'kind': 'line', 'field': field} for field, props in series.items()
                               if props['rank'] == 1)

    for layer in layers:
        if layer is candles or layer is volume:
            continue

        kind = layer['kind']
        if kind not in LAYER_ROLES:
            continue

        role = 'peak' if kind == 'volume_clusters' else next(iter(layer_roles(layer)), None)
        scale = series[layer[role]]['scale'] if role is not None else layer['scale']
        panel = layer.get('panel') or scale or layer.get('group') or 'price'
        panels.setdefault(panel, []).append(layer)

    return candles, volume, panels


def _plot_layer(axis, timeframe, time, data, layer):
    kind = layer['kind']
    if kind == 'line' and 'field' not in layer:
        # Double bars contribute high then low at the same time coordinate.
        vertices = np.column_stack((data[layer['high']], data[layer['low']])).reshape(-1)
        present = np.isfinite(vertices)
        axis.plot(np.repeat(time, 2)[present], vertices[present], label=layer.get('id', kind),
                  linestyle=layer.get('stroke'))

    elif kind == 'line':
        field = layer['field']
        values = data[field]
        if layer.get('connect_gaps'):
            present = np.isfinite(values)
            time, values = time[present], values[present]
        axis.plot(time, values, label=field, linestyle=layer.get('stroke'))

    elif kind == 'bars':
        field = layer['field']
        values = data[field]
        if layer.get('color_by') == 'increment':
            bar_width = np.timedelta64(int(timeframe.approx_value * 0.6), TIME_TYPE_UNIT)
            diff = np.hstack([0.0, np.diff(values)]) if len(values) else values
            for mask, color in ((diff == 0, 'gray'), (diff > 0, COLOR_HIST_UP), (diff < 0, COLOR_HIST_DOWN)):
                axis.bar(time[mask], values[mask], width=bar_width, color=color)
        else:
            bar_width = np.timedelta64(timeframe.approx_value // 3, TIME_TYPE_UNIT)
            axis.bar(time, values, width=bar_width, label=field)

    elif kind == 'bar_level':
        field = layer['field']
        width = np.timedelta64(timeframe.approx_value, TIME_TYPE_UNIT)
        axis.bar(time, 0, bottom=data[field], width=width, linewidth=1, edgecolor=COLOR_MV, label=field)

    elif kind == 'level':
        axis.plot(time, np.full(len(time), layer['value'], dtype=float), linestyle='dotted', color='black', linewidth=1)

    elif kind == 'axis_limits':
        axis.set_ylim(bottom=layer.get('min'), top=layer.get('max'))

    elif kind == 'cloud':
        a, b = data[layer['a']], data[layer['b']]
        present = np.isfinite(a) & np.isfinite(b)
        axis.fill_between(time, a, b, alpha=0.3, where=present & (a > b), facecolor='gray')
        axis.fill_between(time, a, b, alpha=0.3, where=present & (a <= b), facecolor='blue')

    elif kind == 'candles':
        plot_ohlcv(axis, timeframe, time, *(data[layer[role]] for role in LAYER_ROLES['candles']))

    elif kind == 'volume_clusters':
        peak = layer['peak']
        axis.plot(time, data[peak], label=peak)


def _plot_cluster_columns(axis, start, end, data, layer):
    edges, weights = data[layer['edges']], data[layer['weights']]
    low, high = edges[:, :-1], edges[:, 1:]
    present = np.isfinite(weights) & np.isfinite(low) & np.isfinite(high)

    rows, bins = np.nonzero(present & (low != high))
    left, right = start[rows], end[rows]
    bottom, top = low[rows, bins], high[rows, bins]
    vertices = np.stack((np.column_stack((left, bottom)), np.column_stack((right, bottom)),
                         np.column_stack((right, top)), np.column_stack((left, top))), axis=1)
    cell_weights = weights[rows, bins]

    rows, bins = np.nonzero(present & (low == high) & (weights != 0))
    # Coincident strokes in one column represent their combined volume.
    positions, groups = np.unique(np.column_stack((rows, low[rows, bins])), axis=0, return_inverse=True)
    stroke_weights = np.bincount(groups, weights=weights[rows, bins])
    rows, prices = positions[:, 0].astype(int), positions[:, 1]
    segments = np.stack((np.column_stack((start[rows], prices)), np.column_stack((end[rows], prices))), axis=1)

    maximum = max(cell_weights.max(initial=0), stroke_weights.max(initial=0))
    norm = Normalize(vmin=0, vmax=maximum)
    cmap = plt.get_cmap('viridis')
    cells = PolyCollection(vertices, array=cell_weights, norm=norm, cmap=cmap, edgecolors='none', zorder=0.5)
    axis.add_collection(cells)
    if len(segments):
        axis.add_collection(LineCollection(segments, array=stroke_weights, norm=norm, cmap=cmap,
                                           linewidths=2.8, zorder=1.5))
    axis.autoscale_view()

    fig = axis.figure
    colorbar_options = {'ax': fig.axes, 'pad': 0.025, 'fraction': 0.07, 'label': 'Volume per price bin'}
    if maximum == 0:
        # A Matplotlib colorbar expands a singular norm. Keep the data norm at zero
        # and show its one color with a single tick instead.
        colorbar_cmap = ListedColormap([cmap(0.0)])
        cells_for_scale = mpl.cm.ScalarMappable(norm=Normalize(-0.5, 0.5), cmap=colorbar_cmap)
        colorbar = fig.colorbar(cells_for_scale, ticks=[0], **colorbar_options)
        colorbar.ax.set_title('Zero volume' if present.any() else 'No finite bins', fontsize='small')
    else:
        fig.colorbar(cells, **colorbar_options)


def _plot_cluster_candles(axis, centers, widths, opening, high, low, closing):
    bottom = np.minimum(opening, closing)
    top = np.maximum(opening, closing)
    present = np.isfinite(bottom) & np.isfinite(top) & np.isfinite(low) & np.isfinite(high)
    up = closing > opening
    outline = [patheffects.withStroke(linewidth=2.1, foreground='white')]
    for mask, color in ((present & up, '#163f2d'), (present & ~up, '#7b231f')):
        if not mask.any():
            continue
        x = centers[mask]
        axis.vlines(x, low[mask], bottom[mask], colors=color, linewidths=0.8, path_effects=outline, zorder=3)
        axis.vlines(x, top[mask], high[mask], colors=color, linewidths=0.8, path_effects=outline, zorder=3)
        axis.bar(x, top[mask] - bottom[mask], bottom=bottom[mask], width=widths[mask] * 0.48,
                 facecolor='none', edgecolor=color, linewidth=0.8, path_effects=outline, zorder=3)


def range_bars_plot(bars: 'RangeBarsData'):
    fig, axis = plt.subplots(figsize=(8, 4.8), dpi=200, constrained_layout=True)
    title = (f'Range Bars · {bars.symbol}\n'
             f'Range size: {bars.range_size} (price units) · Source timeframe: {bars.timeframe}')
    axis.set_title(title)
    fig.canvas.manager.set_window_title(f'live_trading_indicators - Range Bars · {bars.symbol}')
    axis.set_xlabel('Range bar order')
    axis.set_ylabel('Price')
    axis.xaxis.set_major_locator(ticker.MaxNLocator(integer=True))
    axis.set_axisbelow(True)
    axis.grid(visible=True, linestyle=':')

    if len(bars):
        order = np.arange(len(bars))
        axis.use_sticky_edges = False
        _plot_candles(axis, order, bars.open, bars.high, bars.low, bars.close, 0.8, 0.2, show_doji=True)
        axis.margins(y=0.05)
        if len(bars) == 1:
            axis.set_xticks([0])
            axis.set_xlim(-1.5, 1.5)
        else:
            axis.set_xlim(-0.6, len(bars) - 0.4)
    else:
        axis.set_xticks([])
        axis.set_yticks([])
        axis.text(0.5, 0.5, 'No Range Bars', transform=axis.transAxes, ha='center', va='center')

    return fig


def plot_ohlcv(axis, timeframe, time, open, high, low, close):
    width_bar = np.timedelta64(int(timeframe.approx_value * 0.8), TIME_TYPE_UNIT)
    width_tail = np.timedelta64(int(timeframe.approx_value * 0.2), TIME_TYPE_UNIT)
    _plot_candles(axis, time, open, high, low, close, width_bar, width_tail)


def _plot_candles(axis, x, open, high, low, close, width_bar, width_tail, *, show_doji=False):
    ix_up_candles = close > open
    ix_down_candles = ~ix_up_candles

    ranges_body = abs(close - open)
    bottoms = np.vstack((close, open)).min(0)

    if np.any(ix_up_candles):
        axis.bar(x[ix_up_candles], ranges_body[ix_up_candles], bottom=bottoms[ix_up_candles],
                 color=COLOR_UP, width=width_bar)
    if np.any(ix_down_candles):
        bodies = axis.bar(x[ix_down_candles], ranges_body[ix_down_candles], bottom=bottoms[ix_down_candles],
                          color=COLOR_DOWN, width=width_bar)
        if show_doji:
            for body in bodies:
                if body.get_height() == 0:
                    body.set_edgecolor(COLOR_DOWN)
                    body.set_linewidth(1)

    ranges_all = abs(high - low)
    if np.any(ix_up_candles):
        axis.bar(x[ix_up_candles], ranges_all[ix_up_candles], bottom=low[ix_up_candles],
                 color=COLOR_UP, width=width_tail)
    if np.any(ix_down_candles):
        axis.bar(x[ix_down_candles], ranges_all[ix_down_candles], bottom=low[ix_down_candles],
                 color=COLOR_DOWN, width=width_tail)


def plot_volumes(axis, timeframe, time, open, close, volume, *, width_bar=None):

    if width_bar is None:
        width_bar = np.timedelta64(int(timeframe.approx_value * 0.8), TIME_TYPE_UNIT)
    widths = np.broadcast_to(width_bar, time.shape)

    ix_up_candles = close > open
    ix_down_candles = ~ix_up_candles

    if np.any(ix_up_candles):
        axis.bar(time[ix_up_candles], volume[ix_up_candles], color=COLOR_UP, width=widths[ix_up_candles])
    if np.any(ix_down_candles):
        axis.bar(time[ix_down_candles], volume[ix_down_candles], color=COLOR_DOWN, width=widths[ix_down_candles])
