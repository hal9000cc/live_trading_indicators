"""Independent validators for the documented notebook and gallery index."""
import base64
from collections import Counter
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import re

from PIL import Image

from tape import digest


def read_json(path):
    return json.loads(path.read_bytes())


def text(value):
    return "".join(value)


def charts(book):
    return [(i, cell, cell["metadata"]["showcase"]["example"])
            for i, cell in enumerate(book["cells"])
            if "example" in cell.get("metadata", {}).get("showcase", {})]


def image_outputs(cell):
    return [base64.b64decode(text(output["data"]["image/png"]), validate=True)
            for output in cell.get("outputs", ()) if "image/png" in output.get("data", {})]


def assert_png(data):
    with Image.open(BytesIO(data)) as image:
        assert image.format == "PNG"
        image.verify()
    with Image.open(BytesIO(data)) as image:
        assert min(image.size) > 1
        assert any(lo < hi for lo, hi in image.convert("RGB").getextrema()), "single-color chart"


def assert_outputs(book):
    errors = [(i, out.get("ename"), out.get("evalue")) for i, cell in enumerate(book["cells"])
              for out in cell.get("outputs", ()) if out["output_type"] == "error"]
    assert not errors
    counts = [cell.get("execution_count") for cell in book["cells"]
              if cell["cell_type"] == "code" and text(cell["source"]).strip()]
    assert counts and all(type(c) is int and c > 0 for c in counts), counts
    assert counts == list(range(1, len(counts) + 1)), counts
    gallery = charts(book)
    assert gallery, "no chart cells bound to gallery examples"
    for _, cell, name in gallery:
        images = image_outputs(cell)
        assert len(images) == 1, name
        assert_png(images[0])
    assert sum(len(image_outputs(cell)) for cell in book["cells"]) == len(gallery)


def utc_window(values):
    assert isinstance(values, list) and len(values) == 2, values
    a, b = [datetime.fromisoformat(value) for value in values]
    assert a.utcoffset() == b.utcoffset() == timedelta(0), values
    assert a < b, values
    return a, b


def safe_artifact(folder, name):
    target = (folder / name).resolve()
    assert target.is_relative_to(folder.resolve()) and not Path(name).is_absolute(), name
    return target


def assert_index(folder, notebook, snapshot, expected, profile, version, *, commit=None):
    index = read_json(folder / "index.json")
    book = read_json(notebook)
    assert_outputs(book)
    metadata = book["metadata"]["showcase"]
    assert index["profile"] == metadata["profile"] == profile
    assert index["snapshotSha256"] == metadata["snapshotSha256"] == digest(snapshot.read_bytes())
    assert index["notebookSha256"] == digest(notebook.read_bytes())
    assert index["sourceIdentity"] == metadata["sourceIdentity"]
    assert index["sourceIdentity"], "missing execution source identity"
    rows = index["examples"]
    assert Counter(row["example"] for row in rows) == Counter(expected)
    by_name = {}
    snapshot_input = read_json(snapshot)
    used_paths = set()
    for row in rows:
        name = row["example"]
        assert 0 <= row["cellIndex"] < len(book["cells"])
        cell = book["cells"][row["cellIndex"]]
        assert cell["id"] == row["cellId"]
        assert cell["metadata"]["showcase"]["example"] == name
        path = safe_artifact(folder, row["image"])
        assert path not in used_paths, "same external PNG used for multiple examples"
        used_paths.add(path)
        png = path.read_bytes()
        assert png == image_outputs(cell)[0], name
        assert row["sha256"] == digest(png), name
        assert row["version"] == version, name
        for key in ("source", "symbol"):
            assert row[key] == snapshot_input[key], (name, key)
        assert isinstance(row["parameters"], dict), name
        assert type(row["rows"]) is int and row["rows"] > 0, name
        assert row["status"].lower() in {"ok", "pass", "success"}, name
        assert re.fullmatch(r"[a-f0-9]{40}", row["commit"]), name
        if commit is not None:
            assert row["commit"] == commit, name
        utc_window(row["window"])
        window = {"VolumeClusters": "clusters", "RangeBars": "range"}.get(name, "display")
        assert utc_window(row["window"]) == utc_window(snapshot_input["windows"][window]), name
        by_name[name] = row
    assert len({row["commit"] for row in rows}) == 1
    assert Counter(name for _, _, name in charts(book)) == Counter(expected)
    return by_name
