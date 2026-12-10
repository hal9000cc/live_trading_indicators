"""Run the controlled small notebook through public calculations and plotting."""
import base64
from io import BytesIO
import json
from pathlib import Path
import subprocess
from types import ModuleType

from tape import FIELDS, digest, epoch_ms, utc


def fields_digest(columns):
    return {name: digest(column.tobytes()) for name, column in zip(FIELDS, columns, strict=True)}


def new_pool(snapshot, database, refusing=False):
    import live_trading_indicators as lti
    import numpy as np
    from support.source import LocalSource, SOURCE_ID

    class RefusingSource:
        history_start = np.datetime64("2024-02-03", "ms")
        fetches = 0
        datasource_name = staticmethod(LocalSource.datasource_name)
        get_store_names = staticmethod(LocalSource.get_store_names)

        def bars_online_request(self, *args):
            self.fetches += 1
            raise AssertionError("post-parent observer attempted to fetch transport data")

    def typed_row(row):
        return (np.datetime64(row[0], "ms"), *row[1:])

    symbol = snapshot["symbol"]
    tape = {(symbol, tf): [typed_row(row) for row in rows]
            for tf, rows in snapshot["bars"].items()} if not refusing else None
    hours = snapshot["bars"]["1h"]
    start, end = utc(hours[0][0])[:10], utc(hours[-1][0])[:10]
    transport = RefusingSource() if refusing else LocalSource([tape], history_start=start)
    adapter = ModuleType(f"live_trading_indicators.datasources.{SOURCE_ID}")
    adapter.get_source = lambda config, datasource_id, exchange_params: transport
    pool = lti.Indicators(adapter, start, end, with_incomplete_bar=False,
                          quotation_database=str(database), compression_type="no",
                          print_log=False)
    return pool, transport


def setup(directory, snapshot_path):
    from support.environment import TestEnvironment

    environment = TestEnvironment()
    import live_trading_indicators as lti
    import matplotlib
    assert matplotlib.get_backend().lower() == "agg"
    snapshot = json.loads(Path(snapshot_path).read_bytes())
    pool, transport = new_pool(snapshot, directory / "cache.sqlite3")
    return environment, lti, snapshot, pool, transport


def verify_artists(name, result, figure):
    """Inspect semantic data artists on the real public figure."""
    import numpy as np
    from matplotlib.dates import date2num

    def match(expected, candidates):
        expected = np.asarray(expected)
        return any(np.shape(series) == expected.shape and np.allclose(
            expected, series, equal_nan=True) for series in candidates)

    def heights(axis):
        return [p.get_height() for p in sorted(
            (p for p in axis.patches if p.get_visible()),
            key=lambda p: p.get_x() + p.get_width() / 2,
        )]

    figure.canvas.draw()
    axes = figure.axes
    assert axes and all(axis.get_visible() for axis in axes)
    assert len(result) > 0, name
    if name == "RangeBars":
        assert len(axes) == 1
        assert "range bar" in axes[0].get_xlabel().lower()
        bodies_and_wicks = sorted({round(p.get_x() + p.get_width() / 2, 9)
                                   for p in axes[0].patches if p.get_visible()})
        np.testing.assert_array_equal(np.diff(bodies_and_wicks), np.ones(len(result) - 1))
        assert len(bodies_and_wicks) == len(result)
    if name == "OHLCV":
        assert len(axes) >= 2
        centers = sorted({round(p.get_x() + p.get_width() / 2, 9)
                          for p in axes[0].patches if p.get_visible()})
        np.testing.assert_allclose(centers, date2num(result.time), rtol=0, atol=1e-8)
        assert any(match(result.volume, [heights(ax)])
                   for ax in axes[1:]), "volume bars are missing"
    if name == "MACD":
        lines = [line.get_ydata() for ax in axes[1:] for line in ax.lines if line.get_visible()]
        bars = [heights(ax) for ax in axes[1:]]
        for field, artists in [("macd", lines), ("signal", lines), ("hist", bars)]:
            values = result.data[field]
            assert np.isfinite(values).all() and np.ptp(values) > 0, field
            assert match(values, artists), field
    if name == "VolumeClusters":
        mapped = [artist.get_array() for artist in axes[0].collections
                  if artist.get_visible() and artist.get_array() is not None]
        assert mapped, "missing price-bin artists"
        weights = result.clusters_volume
        edges = result.clusters_price
        # Every finite non-degenerate bin is required, even at zero volume.
        # A flat-price zero-width bin must render if it carries any weight.
        active = (np.diff(edges, axis=1) > 0) | (weights > 0)
        np.testing.assert_allclose(np.sort(np.ma.concatenate(mapped).compressed()),
                                   np.sort(weights[active]))
        np.testing.assert_allclose(weights.sum(axis=1), result.volume)
        assert match(result.mv_price, [line.get_ydata() for line in axes[0].lines
                                       if line.get_visible()]), "missing peak-price overlay"
        assert any("volume" in (ax.get_xlabel() + ax.get_ylabel()).lower() for ax in axes[2:])


def publish(name, result, lti, snapshot, window, params, width=None):
    import matplotlib.pyplot as plt
    from IPython.display import Image, display

    # plt.close in finally also handles an assertion or encoder failure.
    figure = result.plot()
    try:
        verify_artists(name, result, figure)
        buffer = BytesIO()
        figure.savefig(buffer, format="png")
        record = dict(example=name, version=lti.__version__, source=snapshot["source"],
                      symbol=snapshot["symbol"], window=window,
                      parameters=params, rows=len(result), status="ok",
                      timeframe="1m" if width else "1h")
        print(json.dumps(record, allow_nan=False))
        display(Image(data=buffer.getvalue(), format="png"))
    finally:
        plt.close(figure)


def code_cells(directory, path):
    setup_code = f"""
import os
from pathlib import Path
from public_small import setup, publish
from lifecycle import assert_network_blocked
from tape import epoch_ms
assert_network_blocked()
directory = Path({str(directory)!r})
environment, lti, snapshot, pool, transport = setup(directory, {str(path)!r})
symbol, windows = snapshot['symbol'], snapshot['windows']
print(f'LTI {{lti.__version__}} | {{snapshot["source"]}} | {{symbol}} | UTC')
print(os.getpid())

def bounds(name):
    a, b = map(epoch_ms, windows[name])
    from numpy import datetime64
    return datetime64(a, "ms"), datetime64(b - 1, "ms")
""".strip()
    charts = {
        "OHLCV": """
params = {}
result = pool.OHLCV(symbol, '1h', *bounds('display'), **params)
publish('OHLCV', result, lti, snapshot, windows['display'], params)
""",
        "MACD": """
params = {'period_short': 6, 'period_long': 12, 'period_signal': 4}
result = pool.MACD(symbol, '1h', *bounds('display'), **params)
publish('MACD', result, lti, snapshot, windows['display'], params)
""",
        "VolumeClusters": """
params = {'timeframe_low': '1m', 'bars_on_bins': 10}
result = pool.VolumeClusters(symbol, '1h', *bounds('clusters'), **params)
publish('VolumeClusters', result, lti, snapshot, windows['clusters'], params)
""",
        "RangeBars": """
from numpy import datetime64
params = {'range_size': snapshot['rangeWidth'], 'timeframe_low': '1m'}
series = pool.range_bars(symbol, **params)
start, end = [datetime64(epoch_ms(value), 'ms') for value in windows['range']]
result = series.OHLCV(start, end)
publish('RangeBars', result, lti, snapshot, windows['range'], params, params['range_size'])
""",
    }
    finish = """
import matplotlib.pyplot as plt
assert not plt.get_fignums()
assert transport.requests and all(entry.response_rows > 0 for entry in transport.requests)
pool.source_data.sql_bars_cache.sl3base.close()
print('figures=0')
environment.close()
""".strip()
    return setup_code, charts, finish


SHUTDOWN_GRACE_SECONDS = 6.0


def _graceful_shutdown(manager, client, process, grace_seconds=None):
    """Finish executed cells with exactly one IPC shutdown_request and one bounded wait.

    The grace budget is for the real graceful exit 0 of the kernel process.
    Grace expiry or any nonzero exit (including a forced-signal death) is an error;
    emergency teardown of a still-living process is left to the owning
    ``setup_kernel(cleanup_kc=True)`` context and is never a success path.
    """
    grace = SHUTDOWN_GRACE_SECONDS if grace_seconds is None else grace_seconds

    # Emergency-only teardown for the context below: nbclient kills just a live
    # process at context exit and never sends a second shutdown_request.
    client.shutdown_kernel = "immediate"
    manager.request_shutdown()
    try:
        exit_code = process.wait(timeout=grace)
    except subprocess.TimeoutExpired as grace_error:
        raise RuntimeError(
            f"kernel shutdown stage failed: no graceful exit within the {grace} s grace "
            "after the single shutdown_request") from grace_error
    if exit_code != 0:
        raise RuntimeError(
            f"kernel shutdown stage failed: process exited {exit_code} after shutdown_request, "
            f"graceful exit 0 is required within the {grace} s grace")
    return exit_code


def run_kernel(directory, snapshot, source_identity):
    import nbformat
    from jupyter_client import KernelManager
    from jupyter_client.kernelspec import KernelSpecManager
    from nbclient import NotebookClient

    spec = directory / "kernels" / "controlled"
    spec.mkdir(parents=True)
    import sys
    (spec / "kernel.json").write_text(json.dumps({
        "argv": [sys.executable, "-B", "-m", "ipykernel_launcher", "-f", "{connection_file}"],
        "display_name": "Controlled showcase kernel", "language": "python",
    }))
    metadata = {"profile": "small", "snapshotSha256": digest(snapshot.read_bytes()),
                "sourceIdentity": source_identity}
    setup_code, charts, finish = code_cells(directory, snapshot)
    make_code = nbformat.v4.new_code_cell
    notebook = nbformat.v4.new_notebook(
        metadata={"showcase": metadata},
        cells=[make_code(setup_code), *[
            make_code(code.strip(), metadata={"showcase": {"example": name}})
            for name, code in charts.items()
        ], make_code(finish)],
    )
    manager = KernelManager(kernel_name="controlled", transport="ipc",
                            connection_file=str(directory / "connection.json"),
                            ip="ipc",
                            kernel_spec_manager=KernelSpecManager(kernel_dirs=[str(spec.parent)]))
    client = NotebookClient(notebook, km=manager, timeout=90, allow_errors=False)
    process = session = None
    try:
        with client.setup_kernel(cleanup_kc=True, cwd=str(directory)):
            process = manager.provisioner.process
            session = client.kc.session.session
            client.execute(cleanup_kc=False)
            _graceful_shutdown(manager, client, process)
    finally:
        nbformat.write(notebook, directory / "executed.ipynb")
        if process is not None:
            (directory / "kernel.json").write_text(json.dumps(
                {"pid": process.pid, "exit": process.poll(), "session": session}, indent=2))
    assert process is not None and process.poll() == 0, "kernel did not exit cleanly"


def export(directory, commit, metadata):
    book_path = directory / "executed.ipynb"
    notebook = json.loads(book_path.read_bytes())
    rows = []
    (directory / "png").mkdir()
    for index, cell in enumerate(notebook["cells"]):
        name = cell.get("metadata", {}).get("showcase", {}).get("example")
        if name is None:
            continue
        png, = [base64.b64decode("".join(output["data"]["image/png"]), validate=True)
                for output in cell["outputs"] if "image/png" in output.get("data", {})]
        record, = [json.loads("".join(output["text"])) for output in cell["outputs"]
                   if output["output_type"] == "stream" and output["name"] == "stdout"]
        assert name == record["example"]
        path = Path("png") / (name + ".png")
        (directory / path).write_bytes(png)
        rows.append(dict(record, cellId=cell["id"], cellIndex=index, image=str(path),
                         sha256=digest(png), commit=commit))
    index = dict(metadata, schemaVersion=1, notebookSha256=digest(book_path.read_bytes()),
                 examples=rows)
    (directory / "index.json").write_text(json.dumps(index, indent=2) + "\n")
