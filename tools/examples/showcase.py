"""Run the internal snapshot replay and write its artifacts to a run directory.

The standalone examples_show.ipynb is executed and published separately.
"""

import argparse
from datetime import UTC, datetime
import importlib.metadata
import json
import os
from pathlib import Path
from html import escape
import subprocess
import sys
from tempfile import TemporaryDirectory, mkstemp

from .snapshot import ARCHIVE_ORIGINS, acquire_binance, digest, load_snapshot, make_small, sha256, write_json
from .verify import (
    check_outputs, notebook_images, observe, process_identity, read_db, read_json, require_session_exited, seal,
)


ROOT = Path(__file__).resolve().parents[2]
STAND = Path(os.environ.get("LTI_STAND_ROOT", "/home/t3agent/.local/share/live-trading-indicators/jupyter"))
KERNEL = "lti-showcase"
SMALL_EXAMPLES = ("OHLCV", "MACD", "VolumeClusters", "RangeBars")
NOTES = {
    "FibonacciRetracement": "Eleven retracement and extension levels from the latest confirmed pivot pair.",
    "OHLCVM": "The blue marks show the estimated highest-volume price bin in each hour.",
    "VolumeClusters": (
        "Each hourly column shows all estimated price bins from one-minute candles. "
        "The color scale is volume per bin and the amber dot marks the highest-volume bin. "
        "The lower panel shows total hourly volume. These are candle-based estimates of volume by price."
    ),
    "RangeBars": (
        "The chart contains only Range Bars OHLCV. The x-axis shows sequential bar order. "
        "Multiple bars can come from the same minute. Width is measured in the instrument's price units."
    ),
}


def hardware_markdown():
    """Report the persistent stand machine facts, cross-checked live so a stale registry cannot leak in."""
    hardware = read_json(STAND / "environment.json")["hardware"]
    cpu_model = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                      if line.startswith("model name")), "unknown")
    memory_bytes = int(next(line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
                            if line.startswith("MemTotal:"))) * 1024
    kernel = os.uname().release
    recorded = (hardware["cpu"]["model"], hardware["memory"]["totalBytes"], hardware["operatingSystem"]["kernel"])
    if (cpu_model, memory_bytes, kernel) != recorded:
        raise RuntimeError(f"This machine differs from the stand hardware registry: {recorded} != "
                           f"{(cpu_model, memory_bytes, kernel)}")

    cpu, virtual = hardware["cpu"], hardware["virtualization"]
    logical, usable = os.cpu_count(), len(os.sched_getaffinity(0))
    operating = hardware["operatingSystem"]
    storage = "; ".join(f"{disk['name']} is {disk['bytes'] / 2**30:.0f} GiB, rotational={disk['rotational']}, "
                        f"{disk['note']}" for disk in hardware["blockDevices"])
    return (f"## Execution environment\n\n"
            f"Executed on the persistent Jupyter stand machine on {datetime.now(UTC):%Y-%m-%d %H:%M} UTC. "
            f"The values below come from the stand registry `environment.json` "
            f"(collected {hardware['collectedAt']}) with CPU model, total RAM and kernel checked live at launch. CPU counts and affinity are measured live; "
            f"OS distribution, storage and virtualization below are registry observations, not live re-probes.\n\n"
            f"- CPU: {cpu['model']} — {logical} logical, {usable} usable vCPU\n"
            f"- Memory: {hardware['memory']['totalBytes'] / 2**30:.1f} GiB\n"
            f"- Storage: {storage}\n"
            f"- Operating system: {operating['pretty']}, kernel {operating['kernel']} ({operating['machine']})\n"
            f"- Virtualization: {virtual['detected']}. {virtual['note']}")


def replay_notebook(profile, snapshot, source, lti):
    from nbformat import v4

    names = SMALL_EXAMPLES if profile == "small" else (*lti.indicators_list(), "RangeBars")
    window = snapshot["windows"]["display"]
    title = f"Live Trading Indicators internal snapshot replay ({profile})"
    description = (
        f"# {title}\n\n"
        f'{snapshot["source"]} · **{snapshot["symbol"]}** · {snapshot["kind"]} input\n\n'
        f"Hourly display window: **{window[0]} to {window[1]}**, end exclusive. "
        f"Calendar dates: {window[0][:10]} through {window[1][:10]} (end exclusive). "
        "All timestamps are UTC. The calculation uses earlier candles for warmup.\n\n"
        "See [the showcase guide](docs/examples/showcase.md) for the persistent Jupyter stand, "
        "snapshot and fresh-kernel replay commands. The launcher supplies the input and cache paths. "
        "Use the separately published examples_show.ipynb for a standalone Jupyter session."
    )
    cells = [v4.new_markdown_cell(description, id="introduction"),
             v4.new_markdown_cell(hardware_markdown(), id="execution-environment"),
             v4.new_code_cell("from tools.examples.render import Showcase\n\nshowcase = Showcase()", id="setup")]

    for example in names:
        heading = "Range Bars" if example == "RangeBars" else example
        note = NOTES.get(example, "")
        cells.append(v4.new_markdown_cell(f"## {heading}" + (f"\n\n{note}" if note else ""),
                                          id=f"about-{example}"))
        cells.append(v4.new_code_cell(f"showcase.plot({example!r})", id=f"plot-{example}", metadata={
            "tags": ["showcase-example", f"showcase:{example}"], "showcase": {"example": example},
        }))
    cells.append(v4.new_code_cell("showcase.finish()", id="finish"))
    return v4.new_notebook(cells=cells, metadata={
        "kernelspec": {"display_name": "LTI showcase (isolated)", "name": KERNEL, "language": "python"},
        "showcase": source,
    })


def source_identity():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    return {"headAtExecution": git("rev-parse", "HEAD"), "baseTreeAtExecution": git("rev-parse", "HEAD^{tree}"),
            "libraryTreeAtExecution": git("rev-parse", "HEAD:src/live_trading_indicators"),
            "libraryDiffSha256": sha256(subprocess.check_output(
                ["git", "diff", "--binary", "HEAD", "--", "src/live_trading_indicators"], cwd=ROOT)),
            "files": {str(path.relative_to(ROOT)): digest(path) for path in
                      sorted((ROOT / "tools/examples").glob("*.py"))}}


def produce(output, path, profile):
    from nbclient import NotebookClient
    from jupyter_client import KernelManager
    from jupyter_client.kernelspec import KernelSpecManager
    import nbformat
    import live_trading_indicators as lti

    snapshot = load_snapshot(path)
    provenance = {"profile": profile, "snapshotSha256": digest(path), "sourceIdentity": source_identity()}
    notebook = replay_notebook(profile, snapshot, provenance, lti)
    kernel_dir = output / ".runtime" / "kernels" / KERNEL
    kernel_dir.mkdir(parents=True)
    write_json(kernel_dir / "kernel.json", {
        "argv": [sys.executable, "-B", "-m", "ipykernel_launcher", "-f", "{connection_file}"],
        "display_name": "LTI showcase (isolated)", "language": "python",
    })
    manager = KernelManager(kernel_name=KERNEL, ip="127.0.0.1",
                            connection_file=str(output / ".runtime" / "kernel-connection.json"),
                            kernel_spec_manager=KernelSpecManager(kernel_dirs=[str(kernel_dir.parent)]))
    if Path(lti.__file__).resolve().parent != ROOT / "src" / "live_trading_indicators":
        raise RuntimeError(f"Unexpected library import path: {lti.__file__}")
    client = NotebookClient(notebook, km=manager, timeout=180, startup_timeout=60,
                            allow_errors=False, record_timing=False, shutdown_kernel="graceful")
    try:
        client.execute(cwd=str(ROOT), cleanup_kc=True)
    finally:
        nbformat.write(notebook, output / "executed.ipynb")
    require_session_exited(read_json(output / "kernel.json"))
    write_json(output / "producer.json", {"process": process_identity(), "executor": "nbclient",
                                          "versions": {key: importlib.metadata.version(key) for key in
                                                       ("nbclient", "nbformat", "ipykernel", "matplotlib", "numpy")}})
    print(f"Fresh kernel exited; executed {len(notebook.cells)} cells", flush=True)


def export(output, expected):
    from PIL import Image, ImageDraw, ImageOps

    notebook = output / "executed.ipynb"
    provenance = read_json(notebook)["metadata"]["showcase"]
    samples = list(notebook_images(notebook))
    if [item["example"] for item, _ in samples] != list(expected):
        raise ValueError("Executed chart order differs from the requested catalog")
    (output / "png").mkdir()
    records = []
    for details, png in samples:
        image = f"png/{details['example']}.png"
        target = output / image
        target.write_bytes(png)
        with Image.open(target, formats=["PNG"]) as picture:
            picture.verify()
        with Image.open(target) as picture:
            if all(low == high for low, high in picture.convert("RGB").getextrema()):
                raise ValueError(f"Image is blank: {image}")
        records.append({**details, "image": image, "sha256": sha256(png),
                        "commit": provenance["sourceIdentity"]["headAtExecution"]})
    index = {"schemaVersion": 1, **provenance, "notebookSha256": digest(notebook), "examples": records}
    write_json(output / "index.json", index)
    check_outputs(output, read_json(output / "index.json"))

    for start in range(0, len(records), 8):
        group = records[start:start + 8]
        with Image.new("RGB", (1440, 450 * ((len(group) + 1) // 2)), "#e9edf2") as sheet:
            draw = ImageDraw.Draw(sheet)
            for position, record in enumerate(group):
                with Image.open(output / record["image"]) as image:
                    preview = ImageOps.contain(image.convert("RGB"), (690, 414))
                left, top = (position % 2) * 720, (position // 2) * 450
                draw.text((left + 15, top + 8), record["example"], fill="#233247", font_size=18)
                sheet.paste(preview, (left + 15, top + 30))
            sheet.save(output / f"contact-{start // 8 + 1:02d}.png")
    cards = "\n".join(
        f'<section><h2>{escape(record["example"])}</h2>'
        f'<a href="{escape(record["image"], quote=True)}">'
        f'<img src="{escape(record["image"], quote=True)}" alt="{escape(record["example"], quote=True)}"></a>'
        f'<p>SHA-256: <code>{record["sha256"]}</code></p></section>' for record in records)
    (output / "gallery.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>LTI showcase</title>'
        '<style>body{font:16px sans-serif;max-width:1000px;margin:2em auto;padding:0 1em}'
        'img{width:100%;height:auto}code{overflow-wrap:anywhere}section{margin-bottom:3em}</style>'
        '<h1>LTI showcase</h1><p><a href="executed.ipynb">Executed notebook</a> · '
        '<a href="index.json">Image index</a>. Click an image for its native PNG.</p>' + cards + '</html>',
        encoding="utf-8")
    return index


def isolated_env(runtime):
    home = runtime / "home"
    home.mkdir()
    variables = {
        "HOME": str(home), "MPLCONFIGDIR": str(runtime / "matplotlib"), "IPYTHONDIR": str(runtime / "ipython"),
        "JUPYTER_CONFIG_DIR": str(runtime / "jupyter-config"), "JUPYTER_RUNTIME_DIR": str(runtime / "jupyter-runtime"),
        "JUPYTER_DATA_DIR": str(runtime / "jupyter-data"), "XDG_CACHE_HOME": str(runtime / "cache"),
        "XDG_CONFIG_HOME": str(runtime / "config"), "NUMBA_CACHE_DIR": str(runtime / "numba"),
        "PYTHONPATH": os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), str(ROOT / "src")))),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        "MPLBACKEND": "Agg", "TZ": "UTC", "PYDEVD_DISABLE_FILE_VALIDATION": "1",
    }
    return {**os.environ, **variables}, variables


def _validate_run_snapshot(path, profile):
    snapshot = load_snapshot(path)
    if profile == "full" and snapshot["kind"] != "market":
        raise ValueError("The full profile requires a market snapshot")


def run(output, path, profile):
    if profile == "full":
        _validate_run_snapshot(path, profile)

    from tools.notebooks.environment import stand_lock

    with stand_lock(STAND) as lock:
        return run_locked(output, path, profile, lock.fileno())


def run_locked(output, path, profile, lock_fd):
    from nbformat import read

    # Re-read under the stand lock in case the snapshot changed after preflight.
    _validate_run_snapshot(path, profile)
    expected_identity = source_identity()
    output.mkdir()
    runtime = output / ".runtime"
    runtime.mkdir()
    env, recorded = isolated_env(runtime)
    recorded.update(SHOWCASE_SNAPSHOT=str(path), SHOWCASE_OUTPUT=str(output), SHOWCASE_PROFILE=profile)
    env.update(recorded)
    env["LTI_STAND_LOCK_FD"] = str(lock_fd)
    argv = [sys.executable, "-B", "-m", "tools.examples.showcase", "_produce",
            "--snapshot", str(path), "--output", str(output), "--profile", profile]
    parent = process_identity()
    with (output / "producer.log").open("wb") as log:
        child = subprocess.Popen(argv, env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True, pass_fds=(lock_fd,))
        producer = process_identity(child.pid)
        write_json(output / "launch.json",
                   {"argv": argv, "cwd": str(ROOT), "env": recorded,
                    "parent": parent, "producer": producer, "startedAt": datetime.now(UTC).isoformat()})
        status = child.wait()
    write_json(output / "producer-exit.json", {"process": producer, "exitCode": status})
    if status != 0:
        raise RuntimeError(f"Notebook producer exited {status}; see {output / 'producer.log'}")

    require_session_exited(producer)
    kernel = read_json(output / "kernel.json")
    require_session_exited(kernel)
    if producer != read_json(output / "producer.json")["process"]:
        raise RuntimeError("Producer identity changed")
    if profile == "small":
        expected = SMALL_EXAMPLES
    else:
        # Derive the expected catalog independently of the saved notebook cells.
        expected = (*sorted(path.stem for path in (ROOT / "src/live_trading_indicators/indicators_set").glob("*.py")
                            if not path.stem.startswith("_")), "RangeBars")
    with (output / "executed.ipynb").open() as file:
        read(file, as_version=4)
    index = export(output, expected)
    if index["sourceIdentity"] != expected_identity or source_identity() != expected_identity:
        raise RuntimeError("Execution source changed during launch")
    if digest(path) != index["snapshotSha256"]:
        raise RuntimeError("Snapshot digest changed during launch")
    write_json(output / "run.json", {
        "profile": profile, "parent": parent, "producer": producer, "kernel": kernel, "producerExit": status,
        "producerExited": True, "kernelExited": True, "completedAt": datetime.now(UTC).isoformat(),
        "sourceIdentity": index["sourceIdentity"], "snapshotSha256": index["snapshotSha256"],
        "databaseSha256": digest(output / "cache.sqlite3"), "notebookSha256": index["notebookSha256"],
    })
    print(f"{profile}: {len(index['examples'])} images verified against saved notebook bytes", flush=True)


def cleanup(output):
    """Clean an identified, stopped attempt under the same lock used by its writer."""
    from tools.notebooks.environment import stand_lock

    if any(path.is_symlink() for path in (output, *output.parents)):
        raise ValueError("Cleanup does not accept a symlink path")
    output = output.resolve(strict=True)
    with stand_lock(STAND):
        report = output / "cleanup.json"
        if report.is_symlink() or (report.exists() and not report.is_file()):
            raise ValueError("Cleanup report must be a regular file, not a symlink")
        launch = read_json(output / "launch.json")
        if (launch["env"]["SHOWCASE_OUTPUT"] != str(output)
                or launch["env"]["HOME"] != str(output / ".runtime" / "home")
                or launch["argv"][2:5] != ["-m", "tools.examples.showcase", "_produce"]):
            raise ValueError("Cleanup target does not belong to this launch")
        for identity in (launch["parent"], launch["producer"]):
            require_session_exited(identity)
        for receipt in ("kernel.json", "producer.json", "run.json"):
            path = output / receipt
            if path.is_file():
                data = read_json(path)
                identities = ([data] if receipt == "kernel.json" else
                              [data["process"]] if receipt == "producer.json" else
                              [data[key] for key in ("parent", "producer", "kernel")])
                for identity in identities:
                    require_session_exited(identity)

        runtime = output / ".runtime"
        if runtime.is_symlink() or not runtime.is_dir():
            raise ValueError("Cleanup requires the attempt's real runtime directory")
        allowed = {"home", "matplotlib", "ipython", "jupyter-config", "jupyter-runtime", "jupyter-data",
                   "cache", "config", "numba", "kernels", "kernel-connection.json", "logs"}
        for path in runtime.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Cleanup refuses runtime symlinks: {path}")
            if (path.suffix in {".db", ".sqlite3"}
                    or path.name.endswith(("-wal", "-shm", "-journal"))):
                raise ValueError(f"Cleanup refuses potential quotation data: {path}")
        if any(entry.name not in allowed for entry in runtime.iterdir()):
            raise ValueError("Cleanup refuses unknown runtime entries")
        removed = []
        connection = runtime / "kernel-connection.json"
        if connection.exists():
            if not connection.is_file():
                raise ValueError("Kernel connection must be a regular file")
            connection.unlink()
            removed.append(str(connection.relative_to(output)))
        result = {
            "status": "ok", "process": process_identity(), "completedAt": datetime.now(UTC).isoformat(),
            "policy": "identified stopped attempt; only kernel connection removed; all other runtime files retained",
            "retainedRuntime": sorted(str(path.relative_to(output)) for path in runtime.rglob("*")),
            "removed": removed, "kept": sorted(path.name for path in output.iterdir()),
        }
        descriptor, temporary = mkstemp(prefix=".cleanup-", suffix=".json", dir=output)
        temporary = Path(temporary)
        try:
            with os.fdopen(descriptor, "w") as file:
                json.dump(result, file, indent=2)
                file.write("\n")
            os.replace(temporary, report)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["run", "read-db", "observe", "seal", "cleanup", "make-small",
                                            "acquire-binance", "_produce"])
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", choices=["small", "full"])
    parser.add_argument("--archives", type=Path)
    parser.add_argument("--archive-host", choices=ARCHIVE_ORIGINS, default="vision")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.command == "make-small":
        make_small(output)
        return
    if args.command == "acquire-binance":
        if args.archives is None:
            parser.error("--archives is required to preserve archive provenance")
        acquire_binance(output, args.archives.resolve(), args.archive_host)
        return
    if args.command == "cleanup":
        cleanup(args.output.absolute())
        return
    if args.snapshot is None:
        parser.error("--snapshot is required")
    snapshot = args.snapshot.resolve(strict=True)
    if args.command in {"run", "_produce"}:
        if args.profile is None:
            parser.error("--profile is required")
        operation = run if args.command == "run" else produce
        operation(output, snapshot, args.profile)
    elif args.command == "observe":
        with TemporaryDirectory(prefix="observer-", dir=output) as temporary:
            env, _ = isolated_env(Path(temporary))
            os.environ.update(env)
            sys.path.insert(0, str(ROOT / "src"))
            observe(snapshot, output)
    else:
        operation = read_db if args.command == "read-db" else seal
        operation(snapshot, output)


if __name__ == "__main__":
    main()
