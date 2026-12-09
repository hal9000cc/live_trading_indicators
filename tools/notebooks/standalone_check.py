"""Read-only verifier for TASK-060 notebook execution artifacts."""
from __future__ import annotations

import argparse
import ast
import base64
from collections import Counter
import datetime as dt
import csv
import io
from email.parser import BytesParser
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tomllib
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile
import zlib

ROOT = Path(__file__).resolve().parents[2]
BASE = "ff24e12badb0773da42e1b77eb66bc72d0dba192"
CONTRACT = "e977e9c3e1f4f269bb9d07c6602d183fc3891e7c8333fd10143d422b38b595f7"
PACKAGE = "live_trading_indicators"
PACKAGE_PATH = f"src/{PACKAGE}"
EXTRAS = {
    "examples.ipynb": ["pandas", "ccxt", "plotting"],
    "examples_show.ipynb": ["plotting"],
    "benchmarks.ipynb": [],
}
EXTRA_PACKAGES = {"pandas": "pandas", "ccxt": "ccxt", "plotting": "matplotlib"}
MODES = {"wheel", "editable"}
ENV = {"HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "JUPYTER_RUNTIME_DIR"}
GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
GIT_ENV.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")


class InvalidEvidence(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise InvalidEvidence(reason)


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(ROOT), *args],
        env=GIT_ENV, stderr=subprocess.PIPE,
    )


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_digest(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unique_object(items):
    result = dict(items)
    require(len(result) == len(items), "duplicate JSON key")
    return result


def read_json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_object)


def inside(root, name):
    relative = Path(name)
    require(not relative.is_absolute() and ".." not in relative.parts and relative.parts,
            f"invalid evidence path {name!r}")
    path = root / relative
    require(path.resolve().is_relative_to(root), f"evidence path escapes bundle: {name}")
    return path


def artifact(root, record):
    path = inside(root, record["path"])
    require(path.is_file() and file_digest(path) == record["sha256"],
            f"missing artifact or SHA-256 mismatch: {path}")
    return path


def load(root, record):
    return read_json(artifact(root, record))


def source(cell):
    value = cell["source"]
    return value if isinstance(value, str) else "".join(value)


def text_field(value):
    return value if isinstance(value, str) else "".join(value)


def normalized_output(output):
    result = dict(output)
    if "text" in result:
        result["text"] = text_field(result["text"])
    if "data" in result:
        result["data"] = {k: text_field(v) if not k.endswith("json") and isinstance(v, list) else v
                          for k, v in result["data"].items()}
    return result


def code_cells(notebook):
    return [cell for cell in notebook["cells"] if cell["cell_type"] == "code"]


def notebook_source(notebook):
    """Compare code, prose and tags, allowing Jupyter's execution metadata."""
    require(notebook["nbformat"] == 4, "expected nbformat 4")
    metadata = dict(notebook["metadata"])
    require(metadata.get("kernelspec", {}).get("name") == "python3"
            and metadata["kernelspec"]["language"] == "python", "expected standard python3 kernel")
    metadata.pop("language_info", None)
    cells = []
    for cell in notebook["cells"]:
        stable = {k: v for k, v in cell.items() if k not in {"execution_count", "outputs"}}
        stable["source"] = source(cell)
        stable["metadata"] = {k: v for k, v in cell["metadata"].items() if k != "execution"}
        cells.append(stable)
    return metadata, cells


def inspect_source(name, notebook, package_config):
    first = notebook["cells"][0]
    intro = source(first)
    require(first["cell_type"] == "markdown"
            and re.search(r"internet|интернет", intro, re.I)
            and (package_config["requires-python"] in intro
                 or re.search(rf'{re.escape(package_config["requires-python"].removeprefix(">="))}\s+or\s+newer',
                              intro, re.I)),
            "opening markdown must state internet and supported Python")
    installs = re.findall(r"pip\s+install\s+[\"']?live[-_]trading[-_]indicators(?:\[([a-z,]+)\])?",
                          intro, re.I)
    require(any(set(filter(None, extras.split(","))) == set(EXTRAS[name]) for extras in installs),
            "opening installation command does not match declared extras")
    code = "\n\n".join(map(source, code_cells(notebook)))
    require(not re.search(
        r"(?m)^\s*[!%]|sys\s*\.\s*path|os\s*\.\s*chdir|\bget_ipython\s*\("
        r"|PYTHONPATH|SHOWCASE_[A-Z_]+|LTI_STAND_ROOT|/proc/|tests/data|/home/t3agent|\ballow_errors\b",
        code,
    ), "notebook contains a forbidden launcher, path or execution dependency")
    nodes = list(ast.walk(ast.parse(code)))
    modules = []
    for node in nodes:
        if isinstance(node, ast.Import):
            modules.extend(alias.name.split(".")[0] for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            modules.append((node.module or "").split(".")[0])
    require(PACKAGE in modules and not {"tools", "tests"} & set(modules),
            "expected LTI import and no repository service imports")
    if name == "examples.ipynb":
        require(any(isinstance(n, ast.Attribute) and n.attr == "pandas" for n in nodes)
                and any(isinstance(n, ast.Constant) and isinstance(n.value, str)
                        and "ccxt." in n.value.lower() for n in nodes)
                and any(isinstance(n, ast.Attribute) and n.attr == "read_csv" for n in nodes),
                "examples must execute pandas, CCXT and CSV paths")


def published_outputs(notebook):
    return [(cell["execution_count"], [normalized_output(o) for o in cell["outputs"]])
            for cell in code_cells(notebook)]


def check_executed(notebook):
    code = code_cells(notebook)
    require(bool(code), "no code cells")
    for count, cell in enumerate(code, 1):
        require(bool(source(cell).strip()) and type(cell["execution_count"]) is int
                and cell["execution_count"] == count, f"unexecuted/out-of-order code cell {count}")
        require(not {"skip-execution", "raises-exception", "skip"} & set(cell["metadata"].get("tags", [])),
                f"skip or error allowance in code cell {count}")
        for output in cell["outputs"]:
            require(output["output_type"] in {"stream", "display_data", "execute_result"},
                    f"error or unknown output in code cell {count}")
            if output["output_type"] == "execute_result":
                require(output["execution_count"] == count, f"stale execute_result in code cell {count}")


def png_sha(encoded):
    data = base64.b64decode(text_field(encoded), validate=True)
    require(data.startswith(b"\x89PNG\r\n\x1a\n"), "invalid PNG signature")
    offset, kinds, compressed = 8, [], []
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + size
        require(end + 4 <= len(data), "truncated PNG chunk")
        payload = data[offset + 8:end]
        require(zlib.crc32(kind + payload) == struct.unpack_from(">I", data, end)[0], "invalid PNG CRC")
        kinds.append(kind)
        if kind == b"IHDR":
            require(size == 13 and min(struct.unpack_from(">II", payload)) > 1, "invalid plot dimensions")
        if kind == b"IDAT":
            compressed.append(payload)
        offset = end + 4
        if kind == b"IEND":
            break
    require(kinds and kinds[0] == b"IHDR" and kinds[-1] == b"IEND" and offset == len(data)
            and compressed, "PNG lacks image data or end marker")
    decoder = zlib.decompressobj()
    raw = decoder.decompress(b"".join(compressed), 64 * 1024 * 1024)
    require(decoder.eof and len(raw) > 4 and len(set(raw)) > 1, "invalid or empty PNG pixels")
    return digest(data)


def check_gallery(case, notebook, catalogue, evidence_plots, version):
    labels = []
    plots = {}
    for cell in code_cells(notebook):
        data = cell["metadata"]
        label = data.get("showcase", {}).get("example")
        tags = data.get("tags", [])
        pngs = [o["data"]["image/png"] for o in cell["outputs"]
                if "image/png" in o.get("data", {})]
        if label is None:
            require(not pngs and not any(tag.startswith("showcase") for tag in tags),
                    "unlabelled gallery result")
            continue
        labels.append(label)
        require(tags.count("showcase-example") == 1
                and [tag for tag in tags if tag.startswith("showcase:")] == [f"showcase:{label}"]
                and len(pngs) == 1, f"gallery tag/PNG mismatch for {label}")
        calls = [node.func.attr for node in ast.walk(ast.parse(source(cell)))
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
        expected = "range_bars" if label == "RangeBars" else label
        require(expected in calls, f"gallery cell does not visibly call {expected}")
        require(label in {*catalogue, "RangeBars"}, f"unknown gallery label {label}")
        summary, = output_events([cell], "SHOWCASE ")
        first, last = map(utc, summary["window"])
        rows, series = summary["rows"], summary["finiteValues"]
        require(summary["example"] == label and summary["version"] == version
                and summary["symbol"] == "um/btcusdt" and summary["status"] == "ok"
                and first < last and isinstance(summary["parameters"], dict)
                and summary["timeframe"] and type(rows) is int and rows > 0
                and series and all(type(count) is int and count > 0 for count in series.values()),
                f"empty or inconsistent calculated plot: {label}")
        if label == "RangeBars":
            require(summary["parameters"].get("timeframe_low") == "1m",
                    "RangeBars did not use minute input")
        plots[label] = png_sha(pngs[0])
        require(file_digest(inside(case, f"plots/{label}.png")) == plots[label],
                f"retained plot differs from cell {label}")
    require(Counter(labels) == Counter([*catalogue, "RangeBars"]), "gallery catalogue Counter mismatch")
    require(len(set(plots.values())) == len(plots) and plots == evidence_plots,
            "duplicate plot or plot hash differs from independent readback")


@cache
def package_files(commit):
    names = git("ls-tree", "-r", "--name-only", "-z", commit, "--", PACKAGE_PATH).decode().split("\0")
    return {path.removeprefix(PACKAGE_PATH + "/"): digest(git("show", f"{commit}:{path}"))
            for path in names if path}


def source_identity(run, name, input_bytes, current, head):
    commit = run["sourceCommit"]
    require(re.fullmatch(r"[a-f0-9]{40}", commit) and git("cat-file", "-t", commit) == b"commit\n"
            and git("rev-parse", f"{commit}^{{tree}}").decode().strip() == run["sourceTree"],
            "invalid execution commit/tree")
    git("merge-base", "--is-ancestor", BASE, commit)
    git("merge-base", "--is-ancestor", commit, head)
    require(input_bytes == git("show", f"{commit}:{name}"), "input notebook is not the Git execution blob")
    config_bytes = git("show", f"{commit}:pyproject.toml")
    require(config_bytes == git("show", f"{head}:pyproject.toml")
            and config_bytes == (ROOT / "pyproject.toml").read_bytes()
            and package_files(commit) == package_files(head), "package or build configuration changed")
    files = package_files(commit)
    require(bool(files) and disk_package(ROOT / PACKAGE_PATH) == files, "working package source differs")
    config = tomllib.loads(config_bytes.decode())["project"]
    require(set(run["extras"]) == set(EXTRAS[name]) and len(run["extras"]) == len(EXTRAS[name])
            and set(run["extras"]) <= config["optional-dependencies"].keys(), "extras mismatch")
    input_nb = json.loads(input_bytes, object_pairs_hook=unique_object)
    require(notebook_source(input_nb) == notebook_source(current), "stale execution notebook source")
    inspect_source(name, input_nb, config)
    return input_nb, files


def disk_package(directory):
    return {str(path.relative_to(directory)): file_digest(path) for path in directory.rglob("*")
            if path.is_file() and "__pycache__" not in path.relative_to(directory).parts}


def utc(value):
    instant = dt.datetime.fromisoformat(value)
    require(instant.utcoffset() == dt.timedelta(0), "timestamp must have UTC timezone")
    return instant


def check_process(record, code=0):
    require(type(record["pid"]) is int and record["pid"] > 1
            and type(record["exitCode"]) is int and record["exitCode"] == code and record["waited"] is True
            and utc(record["startedUtc"]) <= utc(record["endedUtc"])
            and Path(record["cwd"]).is_absolute() and bool(record["argv"]),
            "invalid process lifecycle record")


def check_identity(identity, executable):
    require(type(identity["pid"]) is int and identity["pid"] > 1
            and type(identity["startTicks"]) is int and identity["startTicks"] > 0
            and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", identity["bootId"])
            and identity["session"] == identity["pgid"] == identity["pid"]
            and identity["exe"] == str(executable), "invalid observed process identity")


def check_launch(case, command, name, argv, cwd, env, run, install, executable, not_before):
    check_process(command)
    artifact(case, command["log"])
    require(command["log"]["path"] == f"{name}.log" and command["argv"] == argv
            and command["cwd"] == str(cwd) and command["env"] == env, f"{name}: command mismatch")
    require(command["launch"]["path"] == f"{name}-launch.json", f"{name}: foreign launch snapshot")
    launch = load(case, command["launch"])
    require(launch["driver"] == run["driver"], f"{name}: driver differs from pre-launch snapshot")
    require(launch["installEnvironment"] == install["environment"]
            and launch["python"] == install["python"]
            and launch["pth"] == install["pth"] and launch["kernelSpec"] == install["kernelSpec"]
            and not_before <= utc(launch["capturedUtc"]) <= utc(command["startedUtc"])
            and all(launch[key] == command[key] for key in ("argv", "cwd", "env")),
            f"{name}: launch snapshot mismatch")
    identity = command["identity"]
    check_identity(identity, executable)
    require(all(identity[key] == command[key] for key in ("pid", "argv", "cwd", "env")),
            f"{name}: observed process differs from launch")


def check_record(case, site, record, installed_file):
    with inside(case, str(record.relative_to(case))).open(newline="") as stream:
        rows = [row for row in csv.reader(stream)
                if Path(os.path.normpath(site / row[0])) == installed_file]
    checksum = base64.urlsafe_b64encode(bytes.fromhex(file_digest(installed_file))).decode().rstrip("=")
    require(len(rows) == 1 and rows[0][1:] == [f"sha256={checksum}", str(installed_file.stat().st_size)],
            f"pip RECORD does not identify installed {installed_file.name}")


def check_installed_environment(case, run, install, command, probe, metadata, origin):
    record = install["environment"]
    require(record["path"] == "install-environment.json", "foreign installation snapshot")
    snapshot = load(case, record)
    site = metadata.parent.parent
    require(site.parent.parent == case / "venv/lib"
            and re.fullmatch(r"python3\.\d+", site.parent.name)
            and site.name == "site-packages"
            and site.resolve() == site
            and str(origin / site.relative_to(case)) in probe["sysPath"]
            and snapshot["sitePackages"] == str(site.relative_to(case))
            and snapshot["installCommand"] == install["command"]
            and snapshot["installReport"] == install["report"]
            and utc(command["endedUtc"]) <= utc(snapshot["capturedUtc"]),
            "install snapshot differs from installation")

    pth = [artifact(case, entry) for entry in snapshot["pth"]]
    require(pth == sorted(site.glob("*.pth")), "installed .pth inventory differs from install snapshot")
    if run["mode"] == "editable":
        expected = origin / "source/src"
        src = case / "source/src"
        require(len(pth) == 1 and pth[0].name == f'__editable__.{PACKAGE}-{probe["ltiVersion"]}.pth'
                and not pth[0].is_symlink() and pth[0].read_text().splitlines() == [str(expected)]
                and probe["sysPath"].count(str(expected)) == 1 and src.resolve() == src
                and not any((src / name).exists() for name in ("tools", "tools.py", "tests", "tests.py")),
                "editable .pth must map exclusively to the installed source/src")
        check_record(case, site, metadata.with_name("RECORD"), pth[0])
    else:
        require(not pth, "wheel environment contains an unexpected .pth mapping")

    python = snapshot["python"]
    require(python == {"path": "venv/bin/python", "sha256": probe["interpreterSha256"]},
            "interpreter differs from installation snapshot")
    spec_ref = snapshot["kernelSpec"]
    require(spec_ref["path"] == "venv/share/jupyter/kernels/python3/kernel.json",
            "expected the installed standard python3 kernelspec")
    spec_path = artifact(case, spec_ref)
    spec = read_json(spec_path)
    spec_argv = spec["argv"]
    require(not spec_path.is_symlink() and spec["language"] == "python"
            and spec.get("env", {}) == {} and "kernel_provisioner" not in spec.get("metadata", {})
            and spec_argv in (["python", "-m", "ipykernel_launcher", "-f", "{connection_file}"],
                              [str(origin / python["path"]), "-m", "ipykernel_launcher", "-f", "{connection_file}"]),
            "installed python3 kernelspec is not the standard interpreter command")
    ipykernel_record = site / f'ipykernel-{probe["versions"]["ipykernel"]}.dist-info/RECORD'
    check_record(case, site, ipykernel_record, spec_path)
    return {**snapshot, "environment": record,
            "kernelspec": {"name": "python3", "resourceDir": str((origin / spec_ref["path"]).parent),
                           "argv": spec_argv, "env": {}}}


def check_install(case, run, probe, files, setup, interpreter, origin):
    install = load(case, run["install"])
    command = load(case, install["command"])
    check_process(command)
    artifact(case, command["log"])
    report = load(case, install["report"])
    require(command["argv"][:4] == [str(interpreter), "-B", "-m", "pip"]
            and "jupyter" in command["argv"]
            and str(origin / install["report"]["path"]) in command["argv"]
            and command["env"] == setup["installEnv"] and command["cwd"] == str(origin)
            and command["env"]["HOME"] == str(origin / "prepare-home")
            and set(command["env"]) <= ENV,
            "invalid installation command")
    packages = {re.sub(r"[-_.]+", "-", p["metadata"]["name"]).lower(): p for p in report["install"]}
    package = packages["live-trading-indicators"]
    require({key for key, entry in packages.items() if entry["requested"]} == {"live-trading-indicators", "jupyter"}
            and set(package.get("requested_extras", [])) == set(run["extras"])
            and package["metadata"]["version"] == probe["ltiVersion"]
            and package["download_info"] == probe["directUrl"]
            and "site-packages" in probe["metadataPath"], "installed distribution/extras mismatch")
    for name in [PACKAGE, "jupyter", "ipykernel", "nbclient", "nbformat", "numpy", "numba", "lz4",
                 *(EXTRA_PACKAGES[extra] for extra in run["extras"])]:
        entry = packages[re.sub(r"[-_.]+", "-", name)]
        require(probe["versions"][name] == entry["metadata"]["version"], f"version mismatch: {name}")
    require(probe["packageFiles"] == files, "installed package files differ from execution source")

    location = urlsplit(package["download_info"]["url"])
    require(location.scheme == "file" and not location.netloc and not location.query
            and not location.fragment, "expected local install URL")
    source_path = origin / "source"
    lti_file = Path(probe["ltiFile"])
    if run["mode"] == "editable":
        require(package["download_info"].get("dir_info", {}).get("editable") is True
                and "--editable" in command["argv"] and unquote(location.path) == str(source_path)
                and lti_file == source_path / PACKAGE_PATH / "__init__.py"
                and "wheel" not in run, "invalid editable provenance")
    else:
        wheel = artifact(case, run["wheel"])
        require(unquote(location.path) == str(origin / run["wheel"]["path"])
                and package["download_info"]["archive_info"]["hashes"]["sha256"] == run["wheel"]["sha256"]
                and lti_file.is_relative_to(interpreter.parent.parent / "lib")
                and "site-packages" in lti_file.parts and "--editable" not in command["argv"],
                "invalid wheel provenance")
        with ZipFile(wheel) as archive:
            members = archive.namelist()
            require(len(set(members)) == len(members), "duplicate wheel members")
            contents = {path.removeprefix(PACKAGE + "/"): digest(archive.read(path))
                        for path in members if path.startswith(PACKAGE + "/") and not path.endswith("/")}
            require(all(path.startswith(PACKAGE + "/") or ".dist-info/" in path for path in members),
                    "unexpected wheel contents")
        require(contents == files, "wheel package bytes do not match execution source")
    retained = inside(case, str(lti_file.parent.relative_to(origin)))
    require(disk_package(retained) == files and disk_package(case / "source" / PACKAGE_PATH) == files
            and (case / "source/pyproject.toml").read_bytes() == git("show", f'{run["sourceCommit"]}:pyproject.toml'),
            "retained installation or build source differs")
    metadata = inside(case, str(Path(probe["metadataPath"]).relative_to(origin)))
    distribution = BytesParser().parsebytes(metadata.read_bytes())
    require(metadata.name == "METADATA" and metadata.parent.name.endswith(".dist-info")
            and metadata.is_relative_to(case / "venv")
            and file_digest(metadata) == probe["metadataSha256"]
            and re.sub(r"[-_.]+", "-", distribution["Name"]).lower() == "live-trading-indicators"
            and distribution["Version"] == probe["ltiVersion"]
            and read_json(metadata.with_name("direct_url.json")) == probe["directUrl"],
            "installed metadata changed")
    return check_installed_environment(case, run, install, command, probe, metadata, origin)


def check_kernel(case, kernel, parent, install, executable, interpreter, origin):
    check_identity(kernel, executable)
    require(kernel["cwd"] == parent["cwd"] and kernel["pid"] != parent["pid"]
            and kernel["exited"] is True and type(kernel["exitCode"]) is int and kernel["exitCode"] == 0
            and kernel["argv"][:4] == [str(interpreter), "-m", "ipykernel_launcher", "-f"]
            and Path(kernel["argv"][4]).parent == origin / "runtime"
            and kernel["argv"][5:] in ([], ["--HistoryManager.hist_file=:memory:"])
            and kernel["env"].get("JPY_PARENT_PID") == str(parent["pid"])
            and set(kernel["env"]) - set(parent["env"]) <= {"JPY_PARENT_PID", "JPY_SESSION_NAME"}
            and all(kernel["env"].get(k) == v for k, v in parent["env"].items()),
            "standard kernel process identity, environment or completion mismatch")
    require(kernel["launch"]["path"] == "kernel-launch.json", "foreign kernel launch snapshot")
    launch = load(case, kernel["launch"])
    require(launch["kernelSpec"] == install["kernelSpec"]
            and launch["kernelspec"] == kernel["kernelspec"] == install["kernelspec"]
            and utc(parent["startedUtc"]) <= utc(launch["capturedUtc"]) <= utc(kernel["startedUtc"])
            <= utc(kernel["endedUtc"]) <= utc(parent["endedUtc"]),
            "kernel launch differs from installed python3 kernelspec")


def check_post_cleanup(case, receipt, run, readback, parent, kernel, origin, install, executable):
    require("postCleanup" in receipt and "postCleanupCommand" in receipt and "cleanupUtc" in receipt,
            "missing mandatory post-cleanup process evidence")
    require(receipt["postCleanup"]["path"] == "post-cleanup-result.json"
            and receipt["postCleanupCommand"]["path"] == "post-cleanup-command.json",
            "foreign post-cleanup process evidence")
    command = load(case, receipt["postCleanupCommand"])
    result = load(case, receipt["postCleanup"])
    cwd = origin / "cwd"
    argv = [str(origin / "venv/bin/python"), "-IB", str(origin / run["driver"]["path"]),
            "_post_cleanup", str(origin), run["notebook"], str(origin / "readback-result.json"),
            str(origin / receipt["postCleanup"]["path"])]
    cleanup = utc(receipt["cleanupUtc"])
    check_launch(case, command, "post-cleanup-command", argv, cwd, parent["env"],
                 run, install, executable, cleanup)
    previous = readback["command"]
    require(utc(previous["endedUtc"]) <= cleanup
            and utc(command["startedUtc"]) <= utc(result["endedUtc"]) <= utc(command["endedUtc"])
            <= utc(receipt["endedUtc"]), "invalid post-cleanup chronology")

    observed = readback["result"]
    require(result["readback"]["path"] == "readback-result.json"
            and load(case, result["readback"]) == observed
            and result["pid"] == command["pid"]
            and result["sessions"] == sorted({parent["identity"]["session"], kernel["session"]})
            and result["liveSessionMembers"] == []
            and result["outputSha256"] == observed["outputSha256"] == run["output"]["sha256"]
            and result["data"] == observed["data"] and result["cwdData"] == observed["cwdData"]
            and result["dataUnchanged"] is True and result["cwdDataUnchanged"] is True,
            "post-cleanup result differs from saved execution/readback")
    databases = {f"cwd/{name}" for name in observed["cwdData"] if name.endswith(".sqlite3")}
    require(bool(databases) and result["sqlite"] == dict.fromkeys(databases, [["ok"]]),
            "missing or failed post-cleanup SQLite integrity results")
    return command["identity"]


def check_runtime(case, run, probe_record, setup, output, files):
    record = load(case, run["execution"])
    parent, kernel = record["parent"], record["kernel"]
    readback = load(case, run["readback"])
    receipt = load(case, run["receipt"])
    probe, probe_command = probe_record["result"], probe_record["command"]
    cwd = Path(parent["cwd"])
    origin = cwd.parent
    interpreter = origin / "venv/bin/python"
    retained_python = case / "venv/bin/python"
    executable = retained_python.resolve()
    home = origin / "data"
    env = setup["env"]
    command_prefix = [str(interpreter), "-IB", str(origin / run["driver"]["path"])]
    require(cwd == origin / "cwd" and not origin.is_relative_to(ROOT)
            and not ROOT.is_relative_to(origin)
            and set(env) <= ENV and env["HOME"] == str(home)
            and env["PATH"] == f"{interpreter.parent}:/usr/bin:/bin"
            and env["JUPYTER_RUNTIME_DIR"] == str(origin / "runtime")
            and env["TMPDIR"] == str(origin / "runtime")
            and setup["initialEntries"] == [run["notebook"]] and setup["initialHome"] == []
            and file_digest(case / "cwd" / run["notebook"]) == run["input"]["sha256"],
            "external single-notebook cwd or command/environment mismatch")
    require(probe["interpreter"] == str(interpreter) and probe["prefix"] == str(interpreter.parent.parent)
            and file_digest(retained_python) == probe["interpreterSha256"]
            and re.search(r"(?m)^include-system-site-packages = false$", (case / "venv/pyvenv.cfg").read_text())
            and probe["findSpec"] == {"tools": False, "tests": False}
            and all(path and not Path(path).is_relative_to(ROOT)
                    and (not Path(path).is_relative_to(origin) or Path(path).is_relative_to(origin / "venv")
                         or (run["mode"] == "editable" and path == str(origin / "source/src")))
                    for path in probe["sysPath"]), "interpreter/import isolation mismatch")
    install = check_install(case, run, probe, files, setup, interpreter, origin)
    check_launch(case, probe_command, "probe-command",
                 [*command_prefix, "_probe", str(origin / "probe-result.json")],
                 cwd, env, run, install, executable, utc(install["capturedUtc"]))
    check_launch(case, parent, "execution-command",
                 [*command_prefix, "_execute", str(cwd / run["notebook"]),
                  str(origin / run["output"]["path"]), str(origin / "kernel.json")],
                 cwd, env, run, install, executable, utc(probe_command["endedUtc"]))
    check_kernel(case, kernel, parent, install, executable, interpreter, origin)
    reader = readback["command"]
    check_launch(case, reader, "readback-command",
                 [*command_prefix, "_readback", str(origin / run["output"]["path"]),
                  str(origin / "readback-result.json"), str(origin), run["notebook"]],
                 cwd, env, run, install, executable, utc(parent["endedUtc"]))
    require(probe["pid"] == probe_command["pid"] and readback["result"]["pid"] == reader["pid"]
            and readback["result"]["outputSha256"] == file_digest(output)
            and all(receipt[key] is True for key in ("parentExited", "kernelExited", "runtimeRemoved"))
            and not (case / "runtime").exists() and not (case / "runtime").is_symlink(),
            "post-exit readback or cleanup receipt invalid")
    binding = {key: run[key] for key in ("input", "output", "install", "probe", "execution", "readback", "setup", "driver")}
    require(receipt["artifacts"] == binding and receipt["data"] == run["data"]
            and receipt["retainedData"] == readback["result"]["data"]
            and receipt["sourceCommit"] == run["sourceCommit"], "receipt artifact binding mismatch")
    post = check_post_cleanup(case, receipt, run, readback, parent, kernel, origin, install, executable)
    identities = [probe_command["identity"], parent["identity"], kernel, reader["identity"], post]
    ticks = [identity["startTicks"] for identity in identities]
    require(len({identity["pid"] for identity in identities}) == len(identities)
            and len({identity["bootId"] for identity in identities}) == 1 and ticks == sorted(ticks),
            "probe, execution, kernel, readback and cleanup identities or order differ")
    return readback["result"], origin


def check_raw_records(case, run):
    probe = load(case, run["probe"])
    execution = load(case, run["execution"])
    readback = load(case, run["readback"])
    expected = {"probe-command": probe["command"], "probe-result": probe["result"],
                "execution-command": execution["parent"], "kernel": execution["kernel"],
                "readback-command": readback["command"], "readback-result": readback["result"]}
    for name, record in expected.items():
        require(read_json(inside(case, f"{name}.json")) == record, f"retained {name} differs from wrapper")


def output_events(cells, prefix):
    return [json.loads(line.removeprefix(prefix), object_pairs_hook=unique_object)
            for cell in cells for out in cell["outputs"] if out["output_type"] == "stream"
            for line in text_field(out["text"]).splitlines() if line.startswith(prefix)]


def check_npz(path, rows, first, last):
    """Check the six one-dimensional bounded NumPy arrays without importing NumPy."""
    with ZipFile(path) as archive:
        fields = {"time", "open", "high", "low", "close", "volume"}
        require(Counter(archive.namelist()) == Counter(f"{field}.npy" for field in fields),
                "benchmark NPZ columns differ")
        for entry in archive.infolist():
            require(entry.file_size <= 1024 + rows * 8, "oversize benchmark array")
            with archive.open(entry) as stream:
                require(stream.read(8) == b"\x93NUMPY\x01\x00", "expected NumPy v1 data header")
                header_size, = struct.unpack("<H", stream.read(2))
                require(header_size <= 1024, "oversize NumPy header")
                header = ast.literal_eval(stream.read(header_size).decode("ascii"))
                values = stream.read()
                timestamp = entry.filename == "time.npy"
                require(header["shape"] == (rows,) and header["fortran_order"] is False
                        and header["descr"][0] in "<>"
                        and header["descr"][1:] == ("M8[ms]" if timestamp else "f8")
                        and len(values) == rows * 8, "benchmark array shape or type differs")
                if timestamp:
                    encoding = header["descr"][0] + "q"
                    bounds = [struct.unpack_from(encoding, values, offset)[0]
                              for offset in (0, (rows - 1) * 8)]
                    require(bounds == [round(instant.timestamp() * 1000) for instant in (first, last)],
                            "benchmark array time window differs")


def check_data(case, run, readback, output):
    files = {record["path"]: record["sha256"] for record in run["data"]}
    require(len(files) == len(run["data"]) and bool(files), "missing/duplicate retained runtime data")
    for record in run["data"]:
        require(record["path"].startswith(("data/", "cwd/"))
                and record["path"] != f"cwd/{run['notebook']}", "invalid retained data path")
        artifact(case, record)
    observed = {f"{prefix}/{name}": sha for prefix, section in (("data", "data"), ("cwd", "cwdData"))
                for name, sha in readback[section].items()}
    on_disk = {str(path.relative_to(case)) for prefix in ("data", "cwd")
               for path in (case / prefix).rglob("*")
               if path.is_file() and path != case / "cwd" / run["notebook"]}
    require(files == observed and files.keys() == on_disk, "retained data inventory differs from readback")
    events = output_events(code_cells(output), "LTI_INPUT ")
    require(bool(events) and events == readback["events"], "missing or altered input provenance")
    hosts = set()
    for event in events:
        address = urlsplit(event["source"])
        first, last = map(utc, (event["firstUtc"], event["lastUtc"]))
        require(address.scheme == "https" and address.hostname and address.username is None
                and event["symbol"] and event["timeframe"]
                and type(event["rows"]) is int and event["rows"] > 0 and first <= last
                and re.fullmatch(r"[0-9a-f]{64}", event["sha256"]), "invalid input provenance event")
        hosts.add(address.hostname)
        path = f'cwd/{event["file"]}'
        require(files.get(path) == event["sha256"], "input event digest does not identify retained bytes")
        data = inside(case, path)
        if data.suffix == ".npz" and run["notebook"] == "benchmarks.ipynb":
            require(event["rows"] <= 2880, "benchmark data exceeds day profile")
            check_npz(data, event["rows"], first, last)
        elif data.suffix == ".csv":
            with data.open(newline="") as stream:
                rows = csv.reader(stream)
                require(next(rows) == ["time_ms", "open", "high", "low", "close", "volume"],
                        "retained input CSV columns differ")
                stamps = [int(row[0]) for row in rows if len(row) == 6]
            require(len(stamps) == event["rows"] and stamps[0] == round(first.timestamp() * 1000)
                    and stamps[-1] == round(last.timestamp() * 1000), "retained input CSV count/window differs")
        elif data.suffix == ".zip":
            with ZipFile(data) as archive:
                entry, = archive.infolist()
                require(entry.file_size <= 2_000_000 and entry.filename.endswith(".csv"), "unexpected ZIP input")
                with io.TextIOWrapper(archive.open(entry), newline="") as stream:
                    count = sum(1 for _ in csv.reader(stream))
                require(count == event["rows"], "retained ZIP row count differs")
        else:
            raise InvalidEvidence("expected retained CSV, bounded NPZ, or downloaded ZIP")
    if run["notebook"] == "examples.ipynb":
        require({"api.bybit.com", "api.binance.com"} <= hosts
                and any(event["file"].endswith(".zip") and (
                    urlsplit(event["source"]).hostname == "data.binance.vision"
                    or (urlsplit(event["source"]).hostname == "s3-ap-northeast-1.amazonaws.com"
                        and urlsplit(event["source"]).path.startswith("/data.binance.vision/")))
                    for event in events),
                "missing executed CCXT, ZIP or Binance example")
    if run["notebook"] == "examples_show.ipynb":
        require(all(event["symbol"] == "um/btcusdt" for event in events)
                and {"1h", "1m", "1d"} <= {event["timeframe"] for event in events},
                "gallery inputs omit market or lower timeframes")
    if run["notebook"] == "benchmarks.ipynb":
        check_benchmark(output, events)


def check_benchmark(output, events):
    event, = events
    printed = "\n".join(text_field(out["text"]) for cell in code_cells(output)
                        for out in cell["outputs"] if out["output_type"] == "stream")
    counts = re.search(r"([0-9,]+) input bars \| ([0-9,]+) warmup bars \| ([0-9,]+) measured bars", printed)
    require(counts and event["timeframe"] == "1m"
            and "First (s)" in printed and "Repeat (s)" in printed and "Cached (s)" in printed
            and re.search(r"(?m)^\w+\s+\d+\.\d+\s+\d+\.\d+\s+\d+\.\d+$", printed),
            "missing bounded benchmark counts or separate calculation timings")
    loaded, warmup, measured = (int(value.replace(",", "")) for value in counts.groups())
    require(loaded == event["rows"] == warmup + measured
            and 0 < warmup <= 1440 and 0 < measured <= 1440
            and utc(event["lastUtc"]) - utc(event["firstUtc"]) < dt.timedelta(days=2),
            "benchmark did not execute the bounded day profile")


def verify_run(root, run, name, current, head):
    require(run["profile"] == "default", "only complete default profiles count")
    case = inside(root, run["case"])
    input_path, output_path = artifact(case, run["input"]), artifact(case, run["output"])
    input_nb, files = source_identity(run, name, input_path.read_bytes(), current, head)
    output = read_json(output_path)
    require(notebook_source(output) == notebook_source(input_nb), "executed source/metadata changed")
    check_executed(output)
    artifact(case, run["driver"])
    setup = load(case, run["setup"])
    require(all(setup[key] == run[key] for key in ("sourceCommit", "sourceTree", "mode", "profile", "extras", "input"))
            and setup["executedModel"] is None, "foreign preparation record")
    probe_record = load(case, run["probe"])
    probe = probe_record["result"]
    readback, origin = check_runtime(case, run, probe_record, setup, output_path, files)
    counts, outputs = zip(*published_outputs(output))
    code_hash = json_digest([source(cell) for cell in code_cells(output)])
    outputs_hash = json_digest(outputs)
    require(readback["executionCounts"] == list(counts) and not readback["errors"]
            and readback["codeSha256"] == run["codeSha256"] == code_hash
            and readback["outputsSha256"] == run["outputsSha256"] == outputs_hash,
            "readback code/output digest or execution counts differ")
    check_data(case, run, readback, output)
    catalogue = [Path(path).stem for path in files if re.fullmatch(r"indicators_set/[^_][^/]*\.py", path)]
    require(Counter(probe["catalogue"]) == Counter(catalogue) and bool(catalogue),
            "public catalogue probe differs from installed source")
    if name == "examples_show.ipynb":
        check_gallery(case, output, probe["catalogue"], readback["plots"], probe["ltiVersion"])
    check_raw_records(case, run)
    return origin, file_digest(output_path)


def verify(root):
    manifest = read_json(root / "manifest.json")
    require(type(manifest["schemaVersion"]) is int and manifest["schemaVersion"] == 2
            and manifest["taskId"] == "TASK-060" and manifest["contractSha256"] == CONTRACT
            and manifest["executedModel"] is None, "foreign task, schema or unattested executedModel")
    expected = Counter((notebook, mode) for notebook in EXTRAS for mode in MODES)
    runs = manifest["runs"]
    require(Counter((run["notebook"], run["mode"]) for run in runs) == expected,
            "expected the full three-notebook by wheel/editable matrix")
    require(len({inside(root, run["case"]).resolve() for run in runs}) == len(runs),
            "each run requires its own case directory")
    head = git("rev-parse", "HEAD").decode().strip()
    notebooks = [name for name in git("ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()
                 if name.endswith(".ipynb")]
    require(set(notebooks) == set(EXTRAS), "published notebook inventory changed")
    current = {name: read_json(ROOT / name) for name in EXTRAS}
    for name in EXTRAS:
        committed = json.loads(git("show", f"{head}:{name}"), object_pairs_hook=unique_object)
        require(current[name] == committed, f"working notebook differs from HEAD: {name}")
        check_executed(current[name])
    current_hashes = {name: file_digest(ROOT / name) for name in EXTRAS}
    published = set()
    seen = set()
    for run in runs:
        name, mode = run["notebook"], run["mode"]
        try:
            origin, output_hash = verify_run(root, run, name, current[name], head)
            require(origin not in seen, "a runtime case was reused")
            seen.add(origin)
            if output_hash == current_hashes[name]:
                published.add(name)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, zlib.error, SyntaxError,
                struct.error, IndexError, AttributeError, StopIteration, BadZipFile) as error:
            raise InvalidEvidence(f"{name}/{mode}: {error}") from error
    require(published == set(EXTRAS), "published outputs do not match the retained executions")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify")
    check.add_argument("--evidence", required=True, type=Path)
    check.add_argument("--require-current-source", action="store_true",
                       help="all v2 verification is bound to the current source")
    args = parser.parse_args()
    try:
        verify(args.evidence.resolve())
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, IndexError, AttributeError) as error:
        print(f"FAIL TASK-060 standalone: {error}", file=sys.stderr)
        return 1
    print("PASS TASK-060 standalone: 6 complete default executions match the current source")
    return 0


if __name__ == "__main__":
    sys.exit(main())
