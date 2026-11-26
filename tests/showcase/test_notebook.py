"""Saved notebook contract checks, with expectations from the current public catalog."""
import ast
from collections import Counter
from pathlib import Path
import re

import pytest
import live_trading_indicators as lti

from artifacts import assert_outputs, charts, read_json, text


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def notebook():
    return read_json(ROOT / "examples_show.ipynb")


def test_saved_notebook_outputs_are_executed_and_nonempty(notebook):
    assert_outputs(notebook)


def test_gallery_covers_live_catalog_and_a_separate_range_chart(notebook):
    expected = Counter([*lti.indicators_list(), "RangeBars"])
    actual = Counter(name for _, _, name in charts(notebook))
    assert actual == expected, f"missing={dict(expected - actual)} extra={dict(actual - expected)}"
    for index, cell, name in charts(notebook):
        assert cell["cell_type"] == "code"
        nearby = " ".join(text(c["source"]) for c in notebook["cells"][max(index - 1, 0):index + 1])
        visible_outputs = " ".join(text(out.get("text", "")) + text(out.get("data", {}).get(
            "text/plain", "")) for out in cell["outputs"])
        label = "range bars" if name == "RangeBars" else name.lower()
        assert label in (nearby + visible_outputs).lower(), f"missing readable heading: {name}"


def test_saved_notebook_explains_actual_version_and_market_window_in_utc(notebook):
    prose = "\n".join(text(cell["source"]) for cell in notebook["cells"]
                      if cell["cell_type"] == "markdown")
    assert prose.strip(), "missing English reader-facing introduction"
    assert re.search(r"\b(?:run|running|execute|execution|launch|replay)\b", prose, re.I), prose[:200]
    assert "UTC" in prose
    assert re.search(r"\b\d{4}-\d{2}-\d{2}\b", prose)
    stdout = "\n".join(text(out["text"]) for cell in notebook["cells"]
                       for out in cell.get("outputs", ())
                       if out["output_type"] == "stream" and out["name"] == "stdout")
    assert lti.__version__ in stdout, "version must be reported by execution"
    assert any(word in stdout.lower() for word in ("source", "market", "exchange"))


def test_notebook_never_silently_skips_catalog_entries(notebook):
    for index, cell in enumerate(notebook["cells"]):
        if cell["cell_type"] != "code":
            continue
        source = text(cell["source"])
        tree = ast.parse(source, filename=f"examples_show.ipynb cell {index}")
        for node in ast.walk(tree):
            if isinstance(node, (ast.For, ast.AsyncFor)):
                # Exclusions in the public dynamic catalog traversal are forbidden.
                traversal = ast.unparse(node.iter)
                if "indicators_list" in traversal:
                    assert not any(isinstance(part, (ast.Continue, ast.Break))
                                   for part in ast.walk(node)), source
            elif isinstance(node, ast.ExceptHandler):
                broad = node.type is None or any(
                    isinstance(part, ast.Name) and part.id in {"Exception", "BaseException"}
                    for part in ast.walk(node.type)
                )
                if broad:
                    assert node.body and isinstance(node.body[-1], ast.Raise), source
            elif isinstance(node, ast.Attribute):
                assert node.attr not in {"xfail", "skip", "skipif", "fillna", "nan_to_num"}, source
