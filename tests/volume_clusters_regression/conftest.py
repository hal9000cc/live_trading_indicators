"""Public string API fixture; the accepted parent bootstrap owns environment isolation."""
import datetime as dt
import hashlib
import importlib
import os
from pathlib import Path
import sqlite3
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest
import live_trading_indicators as lti

from .helpers import FIELDS, SOURCE_ID, SYMBOL, NativeSource, prove_raw_oracle


@pytest.fixture(autouse=True)
def runtime_identity(record_property, lti_environment):
    repo = Path(__file__).resolve().parents[2]
    module = Path(lti.__file__).resolve()
    assert module == repo / 'src/live_trading_indicators/__init__.py'
    record_property('lti_module', str(module))
    record_property('volume_clusters_sha256', hashlib.sha256(
        (repo / 'src/live_trading_indicators/indicators_set/VolumeClusters.py').read_bytes()).hexdigest())
    record_property('numpy_version', np.__version__)
    record_property('HOME', os.environ.get('HOME'))
    record_property('temporary_root', str(lti_environment.root))


@pytest.fixture
def open_case(monkeypatch, clear_data, record_property):
    opened = []
    home = os.environ.get('HOME')

    def create(case, *, readonly=True, live=None):
        live = case.timeframe == "1h" if live is None else live
        prove_raw_oracle(case)  # Must precede any actual API call.
        arrays = list(case.raw) + list(case.expected.values())
        for array in arrays:
            array.setflags(write=not readonly)
        snapshot = [(a, a.copy(), a.flags.writeable) for a in arrays]
        source = NativeSource(case)
        module = ModuleType(f'live_trading_indicators.datasources.{SOURCE_ID}')
        def get_source(config, datasource_id, exchange_params):
            assert datasource_id == SOURCE_ID
            return source
        module.get_source = get_source
        monkeypatch.setitem(sys.modules, module.__name__, module)
        end = (case.raw[0][-1] + np.timedelta64(1, 'D') - np.timedelta64(1, 'ms')
               if case.timeframe == '1M' else case.raw[0][-1])

        if live:
            now = case.raw[0][0] + len(case.midpoint) * np.timedelta64(1, 'h') + np.timedelta64(5, 'm')
            class FrozenUtc(dt.datetime):
                @classmethod
                def utcnow(cls):
                    return now.item()

                @classmethod
                def now(cls, tz=None):
                    instant = now.item().replace(tzinfo=dt.timezone.utc)
                    return instant.replace(tzinfo=None) if tz is None else instant.astimezone(tz)
            for suffix in ('indicators_set', 'datasources'):
                monkeypatch.setattr(importlib.import_module('live_trading_indicators.' + suffix),
                                    'dt', SimpleNamespace(datetime=FrozenUtc))

        def restart():
            pool = lti.Indicators(SOURCE_ID, str(case.raw[0][0]), None if live else str(end),
                                  with_incomplete_bar=live,
                                  **{**clear_data, 'print_log': False})
            opened.append((pool, source, snapshot))
            assert pool.source_data.online_source is source
            assert type(pool.source_data).__name__ == 'SourceData'
            assert pool.datasource_id == SOURCE_ID
            record_property('sqlite_file', pool.config['quotation_database'])
            return pool
        return restart(), source, snapshot, restart

    yield create
    for pool, source, snapshot in opened:
        try:
            source.assert_unchanged(snapshot)
        finally:
            connection = pool.source_data.sql_bars_cache.sl3base
            connection.close()
            with pytest.raises(sqlite3.ProgrammingError, match='closed'):
                connection.execute('SELECT 1')
    assert os.environ.get('HOME') == home
