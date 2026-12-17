"""Small real preparation→public API→SQLite→artifact→restart→exit/cleanup path."""
import json
import os
from pathlib import Path
import sqlite3

import numpy as np

from .helpers import FIELDS, SYMBOL, regular_case, assert_fields
from .test_public_peak import read


def test_small_real_e2e(open_case, tmp_path, record_property):
    # Two real target bars: bypass no stage, but do not require the pending VC fix.
    case = regular_case((0, 1))
    pool, source, snapshot, restart = open_case(case, live=False)
    low = pool.OHLCV(SYMBOL, case.low)
    assert_fields(low, dict(zip(FIELDS, case.raw)))
    actual = read(pool, case, 'OHLCVM')
    assert_fields(actual, {**case.expected, 'mv_price': case.midpoint})
    assert {r[1] for r in source.requests} == {'15m', '1h'}
    sd = pool.source_data
    assert sd.count_datasource_get == 2
    assert sd.count_datasource_bars_get == 10
    connection = sd.sql_bars_cache.sl3base
    saved = connection.execute('SELECT source, symbol, timeframe, count(*) FROM quotes JOIN series USING (series_id) '
                               'GROUP BY source, symbol, timeframe').fetchall()
    assert len(saved) == 2
    assert {r[0] for r in saved} == {pool.datasource_id}
    artifact = tmp_path / 'small-output.npz'
    np.savez(artifact, **{field: getattr(actual, field) for field in (*FIELDS, 'mv_price')})
    with np.load(artifact, allow_pickle=False) as stored:
        for field in stored.files:
            np.testing.assert_array_equal(stored[field], getattr(actual, field))
    if os.environ.get('TASK013_ARTIFACT_DIR'):
        import shutil
        target = Path(os.environ['TASK013_ARTIFACT_DIR'])
        shutil.copyfile(artifact, target / 'small-output.npz')
        (target / 'small-source.json').write_text(json.dumps(dict(
            source_id=pool.datasource_id, requests=source.requests, sqlite_rows=saved,
            native_counts=[len(a) for a in case.raw], counters=[sd.count_datasource_get,
            sd.count_datasource_bars_get, sd.count_file_load]), indent=2) + '\n')
    requests = list(source.requests)
    connection.close()
    other = restart()
    replay = read(other, case, 'OHLCVM')
    assert_fields(replay, {**case.expected, 'mv_price': case.midpoint})
    assert source.requests == requests
    assert other.source_data.count_datasource_get == 0
    assert other.source_data.count_file_load == 2
    source.assert_unchanged(snapshot)
    record_property('small_artifact_roundtrip', 'npz literal equality, SQLite identity/restart, connections closed in finalizer')


def test_small_live_native_source_and_oracle(open_case, tmp_path, record_property):
    # Exercise the short live boundary itself before any bounded/full VC run.
    case = regular_case((0,))
    pool, source, snapshot, _ = open_case(case)
    assert_fields(pool.OHLCV(SYMBOL, case.low), dict(zip(FIELDS, case.raw)))
    actual = read(pool, case, 'OHLCVM')
    assert_fields(actual, {**case.expected, 'mv_price': case.midpoint})
    connection = pool.source_data.sql_bars_cache.sl3base
    # Incomplete current days really go through SQLite lookup, but are not sealed.
    assert connection.execute('SELECT count(*) FROM quotes').fetchone()[0] == 0
    artifact = tmp_path / 'small-live-output.npz'
    np.savez(artifact, **{field: getattr(actual, field) for field in (*FIELDS, 'mv_price')})
    with np.load(artifact, allow_pickle=False) as stored:
        for field in stored.files:
            np.testing.assert_array_equal(stored[field], getattr(actual, field))
    if os.environ.get('TASK013_ARTIFACT_DIR'):
        import shutil
        shutil.copyfile(artifact, Path(os.environ['TASK013_ARTIFACT_DIR']) / artifact.name)
    assert {r[1] for r in source.requests} == {'15m', '1h'}
    source.assert_unchanged(snapshot)
    record_property('small_live_axis', str(actual.time.tolist()))
    record_property('small_live_midpoint', str(actual.mv_price.tolist()))
