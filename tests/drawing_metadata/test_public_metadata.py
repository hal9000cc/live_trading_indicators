"""Public numeric, structural and purity contracts from drawing-metadata v1."""
import builtins
from contextlib import contextmanager
from copy import deepcopy
from importlib import import_module
import io
import json
import os
import socket
import sqlite3
import tracemalloc

import live_trading_indicators as lti
import numpy as np
import pytest

from .fixtures_data import (
    FIELDS, FIXTURES, HOUR, SYMBOL, histogram_oracle, hour_frame, hourly_rows, task025_minutes, utc,
)

EXAMPLES = json.loads((FIXTURES / "approved-examples.json").read_text())
ROLE_FIELDS = {
    "line": ("field",),
    "bars": ("field",),
    "cloud": ("a", "b"),
    "candles": ("open", "high", "low", "close"),
    "volume_clusters": ("edges", "weights", "peak"),
}


def metadata(out):
    assert callable(getattr(type(out), "drawing_metadata", None)), "missing public drawing_metadata method"
    spec = out.drawing_metadata()
    assert type(spec) is dict
    assert set(spec) == {"schema_version", "series", "layers"}
    assert type(spec["schema_version"]) is int and spec["schema_version"] == 1
    assert json.loads(json.dumps(spec, allow_nan=False)) == spec
    assert {"drawing_metadata", "charts", "time_field", "time_end", "timeEnd"}.isdisjoint(out.data)
    assert out.time is out.data["time"]

    numeric = {
        name: values for name, values in out.data.items()
        if isinstance(values, np.ndarray) and np.issubdtype(values.dtype, np.number)
    }
    assert set(spec["series"]) == set(numeric)
    for name, array in numeric.items():
        declaration = spec["series"][name]
        assert type(declaration["rank"]) is int and declaration["rank"] == array.ndim
        assert array.shape[0] == len(out.time)
        assert set(declaration) >= {"rank", "unit", "scale", "range"}

    identities = {}
    ids = set()
    for layer in spec["layers"]:
        kind = layer["kind"]
        roles = tuple(layer[field] for field in ROLE_FIELDS.get(kind, ()))
        if kind in ROLE_FIELDS:
            assert all(name in numeric for name in roles)
        if "smooth_of" in layer:
            assert layer["smooth_of"] in numeric
        if kind == "volume_clusters":
            edges, weights, peak = (numeric[name] for name in roles)
            assert edges.ndim == weights.ndim == 2 and peak.ndim == 1
            assert edges.shape[1] == weights.shape[1] + 1
            assert np.all(np.diff(edges, axis=1) >= 0)
            assert np.all((edges[:, 0] <= peak) & (peak <= edges[:, -1]))
        if "id" in layer:
            assert isinstance(layer["id"], str) and layer["id"] and layer["id"] not in ids
            ids.add(layer["id"])
        if kind in ROLE_FIELDS:
            identities.setdefault((kind, roles), []).append(layer)
    assert all(len(group) == 1 or all("id" in layer for layer in group) for group in identities.values())
    return spec


def exact_metadata(out, case, record_property):
    record_property("case", case)
    record_property("row_count", len(out))
    spec = metadata(out)
    assert spec == EXAMPLES[case]
    record_property("metadata", json.dumps(spec, allow_nan=False, sort_keys=True))


@pytest.mark.parametrize("period,case", [(None, "adl_none"), (14, "adl_14")], ids=["none", "14"])
def test_adl_presence_and_slices(regular_pool, period, case, record_property):
    frame = hour_frame()
    fraction = (2 * frame.close - frame.high - frame.low) / (frame.high - frame.low)
    expected = np.cumsum(fraction * frame.volume).to_numpy()
    out = regular_pool.ADL(ma_period=period)
    np.testing.assert_array_equal(out.time, frame.time.to_numpy(dtype="datetime64[ms]"))
    np.testing.assert_allclose(out.adl, expected, rtol=1e-12, atol=1e-12)
    raw_slice = out[:5]
    if period is None:
        assert "adl_smooth" not in out.data and "adl_smooth" not in raw_slice.data
    else:
        moving = np.r_[np.full(13, np.nan), np.mean(np.lib.stride_tricks.sliding_window_view(expected, 14), axis=1)]
        np.testing.assert_allclose(out.adl_smooth, moving, rtol=1e-12, atol=1e-12)
        assert raw_slice.adl_smooth.shape == (5,) and np.isnan(raw_slice.adl_smooth).all()
    np.testing.assert_array_equal(raw_slice.time, out.time[:5])
    np.testing.assert_array_equal(raw_slice.adl, out.adl[:5])
    exact_metadata(out, case, record_property)
    exact_metadata(raw_slice, case, record_property)


def rolling_midpoint(frame, window):
    high = frame.high.rolling(window).max()
    low = frame.low.rolling(window).min()
    return (high + low) / 2


@pytest.mark.parametrize("gap", [False, True], ids=["crossing", "crossing-and-gap"])
def test_ichimoku_native_shifts_and_roles(gap, record_property):
    frame = hour_frame(gap=gap)
    pool = lti.Indicators(frame, restore_empty_bars=False, endpoints_required=False,
                          max_empty_bars_fraction=-1, max_empty_bars_consecutive=-1, print_log=False)
    out = pool.Ichimoku()
    tenkan, kijun = (rolling_midpoint(frame, window) for window in (9, 26))
    expected = dict(tenkan=tenkan, kijun=kijun, chikou=frame.close.shift(-26),
                    senkou_a=((tenkan + kijun) / 2).shift(26), senkou_b=rolling_midpoint(frame, 52).shift(26))
    np.testing.assert_array_equal(out.time, frame.time.to_numpy(dtype="datetime64[ms]"))
    for field, series in expected.items():
        np.testing.assert_array_equal(out.data[field], series.to_numpy(), err_msg=field)
    assert np.flatnonzero(np.isfinite(out.senkou_a))[0] == 51
    assert np.flatnonzero(np.isfinite(out.senkou_b))[0] == 77
    delta = out.senkou_a - out.senkou_b
    assert (delta > 0).any() and (delta < 0).any()
    if gap:
        assert np.isfinite(out.senkou_a[160]) and np.isnan(out.senkou_b[160])
        assert np.isfinite(out.senkou_b[186])
    selection = slice(50, 191)
    part = out[selection]
    np.testing.assert_array_equal(part.time, out.time[selection])
    for field in expected:
        np.testing.assert_array_equal(part.data[field], out.data[field][selection])
    exact_metadata(out, "ichimoku", record_property)
    exact_metadata(part, "ichimoku", record_property)


def assert_cluster_numbers(out, starts, inputs, ends, bins):
    np.testing.assert_array_equal(out.time, np.array(starts, dtype="datetime64[ms]"))
    assert [out.timeframe.next_bar_time(t) for t in out.time] == list(ends)
    assert out.clusters_price.shape == (len(starts), bins + 1)
    assert out.clusters_volume.shape == (len(starts), bins)
    assert out.mv_price.shape == (len(starts),)
    raw_time = np.array([row[0] for row in inputs])
    assert len(starts) == len(ends)
    for i, (start, end) in enumerate(zip(starts, ends)):
        left, right = raw_time.searchsorted([start, end])
        rows = inputs[left:right]
        expected_ohlcv = (
            rows[0][1], max(row[2] for row in rows), min(row[3] for row in rows),
            rows[-1][4], sum(row[5] for row in rows),
        )
        np.testing.assert_allclose(
            [out.data[field][i] for field in FIELDS[1:]], expected_ohlcv, rtol=1e-12, atol=1e-12,
        )
        edges, weights, peak = histogram_oracle(rows, bins)
        np.testing.assert_allclose(out.clusters_price[i], edges, rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(out.clusters_volume[i], weights, rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(out.mv_price[i], peak, rtol=1e-12, atol=1e-12)


def assert_last_cluster_slice(out, expected_end, record_property):
    last = out[-1:]
    assert len(last) == 1
    assert last.timeframe.next_bar_time(last.time[0]) == expected_end
    for field in (*FIELDS, "mv_price", "clusters_price", "clusters_volume"):
        np.testing.assert_array_equal(last.data[field], out.data[field][-1:])
    exact_metadata(out, "volume_clusters", record_property)
    exact_metadata(last, "volume_clusters", record_property)


def test_hourly_clusters_240_by_13_and_12(minute_pool, record_property):
    pool, _, inputs = minute_pool
    out = pool.VolumeClusters(SYMBOL, "1h", timeframe_low="1m", bars_on_bins=5)
    starts = utc("2024-01-01") + np.arange(240) * HOUR
    assert_cluster_numbers(out, starts, inputs, starts + HOUR, 12)
    with pytest.raises(lti.LTIExceptionEmptyBarData):
        out[:0]
    assert_last_cluster_slice(out, utc("2024-01-11"), record_property)


@pytest.mark.parametrize("gap", [False, True], ids=["leap-year", "before-missing-month"])
def test_monthly_clusters_calendar_ends(online_pool, gap, record_property):
    days = np.arange(utc("2024-01-01").astype("datetime64[D]"),
                     utc("2024-04-01").astype("datetime64[D]"))
    rows = []
    for day in days:
        month = str(day)[:7]
        if gap and month == "2024-02":
            continue
        next_month = day.astype("datetime64[M]") + np.timedelta64(1, "M")
        last = day + np.timedelta64(1, "D") == next_month.astype("datetime64[D]")
        base = 110 + 10 * int(month[-1])
        point = base + 10. if last else float(base)
        rows.append((day.astype("datetime64[ms]"), point, point, point, point, 6. if last else 3.))
    live_options = dict(now="2024-04-01T00:00:01", restore_empty_bars=False,
                        endpoints_required=False, max_empty_bars_fraction=-1,
                        max_empty_bars_consecutive=-1)
    options = live_options if gap else {"end": "2024-03-31"}
    pool, _ = online_pool({"1d": rows}, "2024-01-01", **options)
    args = (SYMBOL, "1M")
    if gap:
        # Live calendar results omit an entirely missing constituent month.
        quotes = pool.OHLCV(*args)
        np.testing.assert_array_equal(quotes.time, [utc("2024-01-01"), utc("2024-03-01")])
        assert quotes.timeframe.next_bar_time(quotes.time[0]) == utc("2024-02-01")
        assert quotes.timeframe.next_bar_time(quotes.time[-1]) == utc("2024-04-01")
    out = pool.VolumeClusters(*args, timeframe_low="1d", bars_on_bins=5)
    periods = [("2024-01-01", "2024-02-01"), ("2024-03-01", "2024-04-01")]
    if not gap:
        periods.insert(1, ("2024-02-01", "2024-03-01"))
    assert periods and all(len(period) == 2 for period in periods)
    starts, ends = zip(*[(utc(start), utc(end)) for start, end in periods])
    assert_cluster_numbers(out, starts, rows, ends, 6 if gap else 5)
    assert_last_cluster_slice(out, ends[-1], record_property)


@pytest.mark.parametrize(
    "clock,minutes,total,flat",
    [
        pytest.param("12:30:20", 31, 751.75, False, id="task025-31-minutes"),
        pytest.param("12:59:59", 60, 1469.5, False, id="task025-60-minutes"),
        pytest.param("12:30:20", 31, 751.75, True, id="constant-17.5"),
    ],
)
def test_partial_hour_and_constant_price(online_pool, clock, minutes, total, flat, record_property):
    rows = task025_minutes(flat=flat)
    visible = rows[:3600 + minutes]
    starts = utc("2024-01-10T08") + np.arange(29) * HOUR
    # The source contains future minute data so clock leakage would be observable.
    pool, _ = online_pool(
        {"1m": rows, "1h": hourly_rows(visible)}, "2024-01-09", now=f"2024-01-11T{clock}",
        with_incomplete_bar=True,
    )
    out = pool.VolumeClusters(SYMBOL, "1h", utc("2024-01-10T08:30"), timeframe_low="1m", bars_on_bins=5)
    assert out.volume[-1] == total
    assert_cluster_numbers(out, starts, visible, starts + HOUR, 12)
    if flat:
        np.testing.assert_array_equal(out.clusters_price[-1], np.full(13, 17.5))
        np.testing.assert_array_equal(out.clusters_volume[-1, :-1], np.zeros(11))
        assert out.clusters_volume[-1, -1] == pytest.approx(total, rel=1e-12, abs=1e-12)
        assert out.mv_price[-1] == 17.5
    assert_last_cluster_slice(out, utc("2024-01-11T13"), record_property)


def test_legal_empty_live_ohlcv(online_pool, record_property):
    pool, source = online_pool(
        {"1h": []}, "2024-01-01", now="2024-01-01T02:10", endpoints_required=False,
        max_empty_bars_fraction=-1, max_empty_bars_consecutive=-1, with_incomplete_bar=True,
    )
    out = pool.OHLCV(SYMBOL, "1h")
    assert source.requests
    assert isinstance(out, lti.OHLCV_data) and out.is_live and len(out) == 0
    for field in FIELDS:
        assert out.data[field].shape == (0,)
    spec = metadata(out)
    assert set(spec["series"]) == set(FIELDS[1:])
    assert metadata(out[:0]) == spec
    record_property("metadata", json.dumps(spec, allow_nan=False))


def test_unknown_vector_and_matrix_have_no_guessed_layers(regular_pool):
    time = regular_pool.OHLCV().time[:3]
    out = lti.IndicatorData({
        "indicators": regular_pool, "name": "ExternalUnknown", "symbol": "FIX",
        "timeframe": lti.Timeframe.cast("1h"), "time": time,
        "arbitrary": np.array([1., 2., 3.]), "matrix": np.ones((3, 2)),
    })
    assert metadata(out) == {
        "schema_version": 1,
        "series": {
            "arbitrary": {"rank": 1, "unit": None, "scale": None, "range": None},
            "matrix": {"rank": 2, "unit": None, "scale": None, "range": None},
        },
        "layers": [],
    }


@contextmanager
def forbid_external_work(monkeypatch, pool, out):
    calls = []

    def forbid(operation):
        def blocked(*args, **kwargs):
            calls.append(operation)
            raise AssertionError(f"metadata attempted {operation}")
        return blocked

    with monkeypatch.context() as patch:
        for owner, attrs in [
            (builtins, ("open",)), (io, ("open",)), (os, ("open", "listdir", "scandir", "stat")),
            (sqlite3, ("connect",)), (sqlite3.dbapi2, ("connect",)),
            (socket, ("socket", "create_connection", "getaddrinfo")),
            (pool, ("get_indicator_out", "get_indicator_out_raw", "get_bar_data")),
        ]:
            for attr in attrs:
                patch.setattr(owner, attr, forbid(attr))
        source = pool.source_data
        if hasattr(type(source), "get_bar_data"):
            patch.setattr(source, "get_bar_data", forbid("cache/source read"))
            patch.setattr(source.sql_bars_cache, "load_day", forbid("SQLite read"))
            patch.setattr(source.online_source, "bars_online_request", forbid("source request"))
        module = import_module("live_trading_indicators.indicators_set." + out.data.get("name", "OHLCV"))
        patch.setattr(module, "get_indicator_out", forbid("recomputation"))

        def reject_sql(*args):
            calls.append("SQLite statement")
            return sqlite3.SQLITE_DENY

        connection = source.sql_bars_cache.sl3base if hasattr(type(source), "get_bar_data") else None
        if connection is not None:
            connection.set_authorizer(reject_sql)
        try:
            yield
        finally:
            if connection is not None:
                connection.set_authorizer(None)
    assert calls == []


def mutate_tree(spec):
    """Overwrite a leaf in every container, including optional nested style data."""
    if isinstance(spec, dict):
        for value in tuple(spec.values()):
            mutate_tree(value)
        spec["injected"] = "mutation"
    elif isinstance(spec, list):
        for item in tuple(spec):
            mutate_tree(item)
        spec.append("mutation")


@pytest.mark.parametrize("kind", ["ADL", "Awesome", "Ichimoku", "MA", "OHLCV", "RSI", "VolumeClusters"])
def test_metadata_reads_are_pure_and_deeply_independent(kind, regular_pool, request, monkeypatch):
    if kind == "VolumeClusters":
        pool, source, _ = request.getfixturevalue("minute_pool")
        out = pool.VolumeClusters(SYMBOL, "1h", timeframe_low="1m", bars_on_bins=5)
        call_count = len(source.requests)
    else:
        pool = regular_pool
        params = {"ADL": {"ma_period": 14}, "MA": {"period": 5}, "RSI": {"period": 14}}.get(kind, {})
        out = getattr(pool, kind)(**params)
        source = None
    outputs = (out, out[:5], out.copy())
    for output in outputs:
        assert callable(getattr(type(output), "drawing_metadata", None)), "missing public drawing_metadata method"
        arrays = {name: (values, values.copy(), values.flags.writeable)
                  for name, values in output.data.items() if isinstance(values, np.ndarray)}
        before = deepcopy(output.data.get("output_series"))
        with forbid_external_work(monkeypatch, pool, output):
            first = output.drawing_metadata()
            second = output.drawing_metadata()
            baseline = deepcopy(second)
            assert first is not second
            mutate_tree(first)
            assert second == baseline
            assert output.drawing_metadata() == baseline
        assert metadata(output) == baseline
        assert output.data.get("output_series") == before
        for name, (array, values, writable) in arrays.items():
            assert output.data[name] is array
            assert array.flags.writeable == writable
            np.testing.assert_array_equal(array, values, strict=True, err_msg=name)
    if source is not None:
        assert len(source.requests) == call_count


def test_metadata_allocation_is_bounded_independently_of_row_count(regular_pool):
    # 1 MiB payload. A full temporary copy of either matrix or time exceeds the
    # bound even if the copy is freed before the method returns.
    count = 65_536
    matrix = np.ones((count, 2))
    time = utc("2024-01-01") + np.arange(count) * HOUR
    matrix.setflags(write=False)
    out = lti.IndicatorData({
        "indicators": regular_pool, "name": "ExternalUnknown", "symbol": "FIX",
        "timeframe": lti.Timeframe.cast("1h"), "time": time, "matrix": matrix,
    })
    expected = metadata(out)
    tracemalloc.start()
    try:
        actual = out.drawing_metadata()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert actual == expected
    assert peak < time.nbytes // 2, f"metadata allocated {peak} bytes"
    assert out.matrix is matrix and not matrix.flags.writeable


@pytest.mark.parametrize("with_smoothing_parent", [False, True], ids=["one-layer", "two-layers"])
def test_layer_ids_survive_optional_field_projection(regular_pool, with_smoothing_parent):
    from live_trading_indicators.drawing_metadata import DrawingDeclaration, Output

    outputs = {
        "reading": Output(unit="index", scale="reading"),
        "parent": Output(unit="index", scale="reading"),
    }
    layers = [
        {"kind": "line", "field": "reading", "id": "reading-raw"},
        {"kind": "line", "field": "reading", "smooth_of": "parent", "id": "reading-derived"},
    ]
    drawing = DrawingDeclaration(outputs, layers)
    time = regular_pool.OHLCV().time[:5]
    fields = {"reading": np.arange(5, dtype=float)}
    if with_smoothing_parent:
        fields["parent"] = np.full(5, np.nan)
    out = lti.IndicatorData(
        {"time": time, "timeframe": lti.Timeframe.cast("1h"), "name": "ExternalDeclared",
         "indicators": regular_pool, "allowed_nan": True, **fields},
        drawing=drawing,
    )
    expected = layers if with_smoothing_parent else layers[:1]
    for result in (out, out[:2], out.copy()):
        assert metadata(result)["layers"] == expected


def test_ambiguous_duplicate_layers_require_stable_ids():
    from live_trading_indicators.drawing_metadata import DrawingDeclaration, Output

    layers = [{"kind": "line", "field": "reading"}, {"kind": "line", "field": "reading"}]
    with pytest.raises(ValueError):
        DrawingDeclaration({"reading": Output()}, layers)


# ---------------------------------------------------------------- the catalog against aggregations
#
# OHLCVM and VolumeClusters read a second, lower timeframe, so their context relations are checked
# here against a real two-series source, together with the matrix fields of the clusters result.

LOWER_TIMEFRAME = ('OHLCVM', 'VolumeClusters')


def test_the_lower_timeframe_relations_describe_the_call_context():
    for name in LOWER_TIMEFRAME:
        specs = lti.metadata()[name]['parameter_specs']

        assert specs['timeframe_low']['relations'] == [
            {'parameters': ['timeframe_low', 'timeframe'], 'op': 'divides'}]
        assert specs['bars_on_bins']['relations'] == [
            {'parameters': ['bars_on_bins', 'timeframe_low', 'timeframe'], 'op': 'two_bins_min'}]
        assert '1M' not in specs['timeframe_low']['enum'], 'calendar lows are refused'


@pytest.mark.parametrize('name', LOWER_TIMEFRAME)
def test_the_lower_timeframe_must_divide_the_call_timeframe(name, minute_pool):
    pool, _, _ = minute_pool
    call = getattr(pool, name)

    call(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=5)
    for rejected in ('4h', '1M', '1Y'):
        with pytest.raises(lti.LTIExceptionBadParameterValue):
            call(SYMBOL, '1h', timeframe_low=rejected, bars_on_bins=5)


@pytest.mark.parametrize('name', LOWER_TIMEFRAME)
def test_two_bins_of_the_lower_timeframe_must_fit_the_call_bar(name, minute_pool):
    pool, _, _ = minute_pool
    call = getattr(pool, name)

    # A 1h bar holds 60 one-minute bars, so 30 bins of 2 minutes still fill the row and 31 cannot.
    call(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=30)
    with pytest.raises(lti.LTIExceptionBadParameterValue):
        call(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=31)


@pytest.mark.parametrize('name', LOWER_TIMEFRAME)
def test_series_names_and_catalog_ranks_match_the_aggregated_fields(name, minute_pool):
    pool, _, _ = minute_pool
    out = getattr(pool, name)(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=5)

    promised = lti.metadata()[name]['output_series']
    ranks = {entry['name']: entry['rank'] for entry in promised}
    series = out.drawing_metadata()['series']

    assert out.series_names() == list(series)
    assert {name for name, rank in ranks.items() if rank == 2} == {
        field for field, values in out.data.items() if isinstance(values, np.ndarray) and values.ndim == 2
    } - {'time'}
    for field, declaration in series.items():
        assert declaration['rank'] == out.data[field].ndim == ranks[field], (name, field)
        assert declaration['rank'] == 2 or out.data[field].shape == (len(out.time),)

    for part in (out[:5], out.copy()):
        assert part.series_names() == out.series_names()


# ---------------------------------------------------------------------- the name a result carries
#
# A result, its catalog record and the module that calculated it must agree on one exact name: that is
# how a client finds what produced a result, and how the purity harness above silences the recomputation
# of the very indicator it guards.

NAME_CASES = (
    ('MA', {'period': 5}),
    ('MA', {'period': 5, 'ma_type': 'ema'}),
    ('MA', {'period': 5, 'ma_type': 'mmaw'}),
    ('SMA', {'period': 5}),
    ('Awesome', {}),
    ('Awesome', {'normalized': True}),
)


@pytest.mark.parametrize(('kind', 'arguments'), NAME_CASES)
def test_a_result_name_resolves_to_its_module_and_catalog_record(kind, arguments, regular_pool):
    out = getattr(regular_pool, kind)(**arguments)

    module = import_module(f'live_trading_indicators.indicators_set.{out.name}')
    record = lti.metadata(out.name)
    declared = [entry['name'] for entry in module.OUTPUT_SERIES]

    assert out.name == kind
    assert module.__name__.rsplit('.', 1)[1] == kind
    assert record['name'] == kind
    assert [entry['name'] for entry in record['output_series']] == declared
    assert out.series_names() == declared

    for part in (out[:20], out.copy()):
        assert part.name == kind
        assert part.series_names() == declared


@pytest.mark.parametrize('name', LOWER_TIMEFRAME)
def test_an_aggregated_result_name_resolves_to_its_module_and_record(name, minute_pool):
    pool, _, _ = minute_pool
    out = getattr(pool, name)(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=5)

    module = import_module(f'live_trading_indicators.indicators_set.{out.name}')

    assert out.name == name
    assert module.__name__.rsplit('.', 1)[1] == name
    assert lti.metadata(out.name)['name'] == name
