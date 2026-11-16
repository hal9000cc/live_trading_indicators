"""Local configuration only; the external run guard is deliberately not vendored."""

import importlib
import json
import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch, record_property):
    config = importlib.import_module("live_trading_indicators.config")
    original_home = os.environ.get("HOME")
    home = tmp_path / "config-home"
    home.mkdir()
    monkeypatch.setattr(config, "get_home_folder", lambda: str(home))
    paths = {
        "cache_folder": str(tmp_path / "cache"),
        "sources_folder": str(tmp_path / "sources"),
        "log_folder": str(tmp_path / "logs"),
        "quotation_database": str(tmp_path / "quotation.db"),
    }
    # config_load runs before Indicators applies kwargs: exercise the real file path.
    (home / config.CONFIG_FILE_NAME).write_text(
        json.dumps(dict(paths, print_log=False)), encoding="utf-8"
    )
    loaded = config.config_load()
    assert all(loaded[key] == value for key, value in paths.items())
    record_property("HOME", original_home)
    record_property("config_home", str(home))
    for key, value in paths.items():
        record_property(key, value)
    yield paths
    assert os.environ.get("HOME") == original_home
    assert all(Path(value).is_relative_to(tmp_path) for value in paths.values())


@pytest.fixture
def writable_exports(monkeypatch):
    """Expose writable NumPy views without bypassing real pandas or public LTI."""
    import numpy as np
    import pandas as pd

    class Exports(list):
        def __init__(self):
            super().__init__()
            self.calls = []

    def install(backing):
        original = pd.Series.to_numpy
        exports = Exports()

        def to_numpy(series, *args, **kwargs):
            result = original(series, *args, **kwargs)
            if any(np.shares_memory(result, array) for array in backing.values()):
                # pandas3 CoW normally exports read-only even over writable buffers.
                # Only this newly created test-owned view gets a writable flag.
                result = result.view()
                result.setflags(write=True)
                exports.append((result, result.copy(), result.flags.writeable))
            # A real copy is not an input alias: observe it, but do not treat its
            # legitimate restoration/read-only transition as input mutation.
            exports.calls.append((series.name, result.flags.writeable))
            return result

        monkeypatch.setattr(pd.Series, "to_numpy", to_numpy)
        return exports

    return install
