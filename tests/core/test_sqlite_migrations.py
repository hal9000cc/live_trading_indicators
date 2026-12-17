"""ADR-0004 quotation migration contract for version 4, revision 2."""

import bz2
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import zlib

import lz4.frame
import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.datasources.instrument import Instrument
from live_trading_indicators.constants import PRICE_TYPE, TIME_TYPE, VOLUME_TYPE
from live_trading_indicators.datasources.sqlite_cache import Sqlite3Cache
from live_trading_indicators.exceptions import LTIException, LTIExceptionCacheMiss
from live_trading_indicators.timeframe import Timeframe


# Released v1 layout (638539039690cf7b5fd6e56530e9e90af1d9e9db).
V1_QUOTES = """
CREATE TABLE quotes (
    source TEXT, symbol TEXT, timeframe INT, day INT,
    compression_type INT, time BLOB, open BLOB, high BLOB, low BLOB, close BLOB, volume BLOB,
    PRIMARY KEY (source, symbol, timeframe, day)
) WITHOUT ROWID
"""
LEGACY_QUOTES = """
CREATE TABLE quotes (
    source TEXT NOT NULL, symbol TEXT NOT NULL, timeframe INTEGER NOT NULL, day INTEGER NOT NULL,
    compression_type INT, time BLOB, open BLOB, high BLOB, low BLOB, close BLOB, volume BLOB,
    PRIMARY KEY (source, symbol, timeframe, day)
)
"""
R1_METADATA = """
CREATE TABLE history_start (
    source TEXT NOT NULL, symbol TEXT NOT NULL, timeframe INTEGER NOT NULL,
    first_time INTEGER NOT NULL, checked_at INTEGER NOT NULL,
    PRIMARY KEY (source, symbol, timeframe)
);
CREATE TABLE quote_origins (
    source TEXT NOT NULL, symbol TEXT NOT NULL, timeframe INTEGER NOT NULL, day INTEGER NOT NULL,
    PRIMARY KEY (source, symbol, timeframe, day)
) WITHOUT ROWID;
CREATE TABLE symbol_aliases (
    source TEXT NOT NULL, context TEXT NOT NULL, alias TEXT NOT NULL, candidates TEXT NOT NULL,
    legacy_market_id TEXT, PRIMARY KEY (source, context, alias)
) WITHOUT ROWID;
"""
CODECS = (bytes, zlib.compress, bz2.compress, lz4.frame.compress)
FIELDS = ('time', 'open', 'high', 'low', 'close', 'volume')
DAY = np.datetime64('2024-01-03', 'D')
TARGET = {'version': '4', 'revision': '2'}


def settings(path, compression='auto'):
    return {'quotation_database': str(path), 'compression_type': compression}


def columns(day, seed):
    times = day.astype(TIME_TYPE) + np.arange(24) * np.timedelta64(1, 'h')
    prices = np.arange(24, dtype=PRICE_TYPE) + 100 + seed
    prices[4] = np.nan
    volumes = np.arange(24, dtype=VOLUME_TYPE)
    volumes[4] = 0
    return (times, prices, prices + 2, prices - 2, prices + 1, volumes)


def fixture_database(path, version, revision=None):
    rows, expected = [], {}
    for codec, encode in enumerate(CODECS):
        day = DAY + codec * np.timedelta64(1, 'D')
        fields = columns(day, codec)
        symbol = 'BTCUSDT' if version in (1, 2) else 'btcusdt'
        key = ('binance', symbol, 3600000, int(day.astype(np.int64)), codec)
        rows.append((*key, *(encode(field.tobytes()) for field in fields)))
        expected[day] = fields
    # Distinct primary keys with the same day. Preserve explicitly empty
    # records separately from days absent from the table.
    for source, symbol, frame in [('binance', 'ethusdt', 3600000), ('binance', 'btcusdt', 86400000),
                                  ('ccxt.binance', 'btcusdt', 3600000)]:
        rows.append((source, symbol, frame, int(DAY.astype(np.int64)), 3, *([b''] * 6)))
    if version in (1, 2):
        fields = columns(DAY, 99)
        rows.append(('binance', 'DUPUSDT', 3600000, rows[0][3], 0, *[field.tobytes() for field in fields]))
        rows.append(('binance', 'dupusdt', 3600000, rows[0][3], 0, *[field.tobytes() for field in expected[DAY]]))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(V1_QUOTES if version == 1 else LEGACY_QUOTES)
        if version != 1:
            db.execute('CREATE TABLE config (name TEXT NOT NULL, value)')
            db.execute("INSERT INTO config VALUES ('version', ?)", (str(version),))
            if revision is not None:
                db.execute("INSERT INTO config VALUES ('revision', ?)", (str(revision),))
        db.executemany('INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)', rows)
        if (version, revision) == (4, 1):
            db.commit()
            db.executescript(R1_METADATA)
    return rows, expected


def supported_database(path, version):
    return fixture_database(path, version, 1 if version == 4 else None)


def schema(db):
    result = {}
    for name, in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
        table = db.execute(f'PRAGMA table_info({name})').fetchall()
        indexes = {index[1]: (index[2:], db.execute(f'PRAGMA index_xinfo({index[1]})').fetchall())
                   for index in db.execute(f'PRAGMA index_list({name})')}
        result[name] = table, indexes
    return result


def contents(path):
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        tables = schema(db)
        return tables, {
            table: db.execute(f'SELECT * FROM {table} ORDER BY ' +
                              ', '.join(map(str, range(1, len(columns) + 1)))).fetchall()
            for table, (columns, _) in tables.items()
        }


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize('version', [1, 2, 3, 4])
def test_direct_upgrade_matches_fresh_schema_and_public_readback(tmp_path, version):
    path = tmp_path / 'upgrade.db'
    fresh = tmp_path / 'fresh.db'
    original, expected = supported_database(path, version)
    before = digest(path)
    with closing(Sqlite3Cache(settings(fresh)).sl3base) as db:
        fresh_schema = schema(db)
        assert dict(db.execute('SELECT * FROM config')) == TARGET
        assert db.execute('SELECT * FROM history_start').fetchall() == []
    with closing(Sqlite3Cache(settings(path)).sl3base) as db:
        assert schema(db) == fresh_schema
        assert dict(db.execute('SELECT * FROM config')) == TARGET
        assert db.execute('SELECT * FROM history_start').fetchall() == []
        stored = {row[:4]: row[4:] for row in db.execute('SELECT * FROM quotes_legacy')}
        expected_rows = {row[:4]: row[4:] for row in original if row[1].islower()}
        for source, symbol, tf, day, *blobs in original:
            expected_rows.setdefault((source, symbol.lower(), tf, day), tuple(blobs))
        assert stored == expected_rows
        assert db.execute('SELECT count(*) FROM quotes').fetchone() == (0,)

    pool = lti.Indicators('binance', DAY, max(expected), cache_only=True,
                          restore_empty_bars=False, **settings(path))
    with closing(pool.source_data.sql_bars_cache.sl3base):
        out = pool.OHLCV('BTCUSDT', '1h')
        for field, chunks in zip(FIELDS, zip(*expected.values())):
            np.testing.assert_array_equal(out.data[field], np.concatenate(chunks))
        for source, symbol, tf in [('binance', 'ethusdt', Timeframe.t1h),
                                   ('binance', 'btcusdt', Timeframe.t1d),
                                   ('ccxt.binance', 'btcusdt', Timeframe.t1h)]:
            row = pool.source_data.sql_bars_cache.load_day(Instrument(source, symbol), tf, DAY)
            assert row.is_empty() and np.isnan(row.close).all()
        assert pool.source_data.sql_bars_cache.load_day(Instrument('binance', 'ethusdt'), Timeframe.t1h,
                                                        DAY + np.timedelta64(1, 'D')) is None
        with pytest.raises(LTIExceptionCacheMiss):
            pool.OHLCV('missing', '1h')

    after = digest(path)
    prior = contents(path)
    with closing(Sqlite3Cache(settings(path)).sl3base) as db:
        assert dict(db.execute('SELECT * FROM config')) == TARGET
    assert (digest(path), contents(path)) == (after, prior)
    print(f'TASK113_MIGRATION v{version} -> 4.2 input={before} output={after} integrity=ok codecs=0,1,2,3')


@pytest.mark.parametrize('codec,output', [('no', 0), ('gzip', 1), ('bz2', 2), ('lz4', 3), ('auto', 2)])
@pytest.mark.parametrize('version', [None, 1, 2, 3, 4])
def test_cold_writer_and_reopened_reader_share_the_same_schema(tmp_path, monkeypatch, version, codec, output):
    import datetime as dt
    from live_trading_indicators import datasources
    from live_trading_indicators import indicators_set

    path = tmp_path / 'writer.db'
    if version is not None:
        supported_database(path, version)
    now = np.datetime64('2024-02-01T10:00', 'ms')
    monkeypatch.setattr(datasources, '_utc_now', lambda: now)
    monkeypatch.setattr(indicators_set, '_history_bounds_now', lambda: now)
    stamp = dt.datetime(2024, 1, 15, tzinfo=dt.timezone.utc)
    instant = int(stamp.timestamp() * 1000)
    attempts = []

    def candles(url, timeout):
        from io import BytesIO

        attempts.append(url)
        assert 'symbol=ETHUSDT&interval=1d' in url
        result = BytesIO(json.dumps([[instant, 5, 6, 3, 4, 0]]).encode())
        result.headers = {'X-MBX-USED-WEIGHT-1M': '1'}
        return result

    monkeypatch.setattr('urllib.request.urlopen', candles)
    sigma = dict(settings(path, codec), restore_empty_bars=False)
    writer = lti.Indicators('binance', '2024-01-15', '2024-01-15', **sigma)
    with closing(writer.source_data.sql_bars_cache.sl3base):
        fresh = writer.OHLCV('ethusdt', '1d')
        assert len(attempts) == 1
    reader = lti.Indicators('binance', '2024-01-15', '2024-01-15', cache_only=True, **sigma)
    with closing(reader.source_data.sql_bars_cache.sl3base) as db:
        assert reader.OHLCV('ethusdt', '1d') == fresh
        stored = db.execute("SELECT compression_type FROM quotes JOIN series USING (series_id) "
                            "WHERE symbol = 'ethusdt' AND timeframe = 86400000")
        assert stored.fetchall() == [(output,)]
    assert len(attempts) == 1


@pytest.mark.parametrize('version, revision', [(5, 0), (4, 3), (3, 1), (0, 0), ('bad', None)])
def test_unsupported_format_preserves_every_byte(tmp_path, version, revision):
    path = tmp_path / 'future.db'
    fixture_database(path, version, revision)
    before, previous = digest(path), contents(path)
    with pytest.raises(LTIException, match='Unsupported'):
        Sqlite3Cache(settings(path))
    assert (digest(path), contents(path)) == (before, previous)
    print(f'TASK113_UNSUPPORTED version={version} revision={revision} sha256={before}')


@pytest.mark.parametrize('case', ['extension', 'foreign', 'duplicate', 'fractional', 'unknown-config', 'missing-table'])
def test_unrecognized_databases_are_untouched(tmp_path, case):
    path = tmp_path / 'unknown.db'
    with closing(sqlite3.connect(path)) as db, db:
        if case == 'extension':
            db.execute(V1_QUOTES)
            db.execute('ALTER TABLE quotes ADD COLUMN other_data TEXT')
            db.execute("INSERT INTO quotes(source, symbol, timeframe, day, other_data) VALUES ('s','a',1,0,'keep')")
        elif case == 'foreign':
            db.execute('CREATE TABLE unrelated(value)')
            db.execute("INSERT INTO unrelated VALUES ('keep')")
        else:
            db.execute(LEGACY_QUOTES)
            db.execute('CREATE TABLE config(name TEXT NOT NULL, value)')
            entries = {
                'duplicate': [('version', '5'), ('version', '3')],
                'fractional': [('version', 3.5)],
                'unknown-config': [('version', '3'), ('future-option', 'keep')],
                'missing-table': [('version', '4'), ('revision', '1')],
            }
            db.executemany('INSERT INTO config VALUES (?, ?)', entries[case])

    before = digest(path), contents(path)
    with pytest.raises(LTIException, match='Unsupported'):
        Sqlite3Cache(settings(path))
    assert (digest(path), contents(path)) == before


def test_format_is_rechecked_after_acquiring_the_writer_lock(tmp_path):
    from live_trading_indicators.datasources.sqlite_migrations import prepare_database

    path = tmp_path / 'changed.db'
    fixture_database(path, 3)
    unknown = []
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        def intervene(statement):
            if statement == 'BEGIN IMMEDIATE':
                with closing(sqlite3.connect(path, isolation_level=None)) as peer:
                    peer.execute("INSERT INTO config VALUES ('version', '5')")
                unknown.append((digest(path), contents(path)))

        db.set_trace_callback(intervene)
        with pytest.raises(LTIException, match='duplicate'):
            prepare_database(db)
    assert unknown == [(digest(path), contents(path))]


def test_legacy_repaired_rows_keep_values_without_proving_local_edges(tmp_path, monkeypatch):
    from live_trading_indicators import indicators_set

    path = tmp_path / 'restored.db'
    now = np.datetime64('2024-02-20T12:15', 'ms')
    monkeypatch.setattr(indicators_set, '_history_bounds_now', lambda: now)
    times, *fields = columns(DAY, 0)
    for prices in fields[:4]:
        prices[22:] = fields[3][21]
    fields[4][22:] = 0
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(LEGACY_QUOTES)
        db.execute('CREATE TABLE config (name TEXT NOT NULL, value)')
        db.execute("INSERT INTO config VALUES ('version', '3')")
        db.execute('INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   ('ccxt.binance', 'btc/usdt', 3600000, int(DAY.astype(np.int64)), 0,
                    *(field.tobytes() for field in (times, *fields))))

    local = lti.Indicators('ccxt.binance', times[22], times[23], cache_only=True, **settings(path))
    with closing(local.source_data.sql_bars_cache.sl3base) as db:
        result = local.history_bounds('BTC/USDT', '1h')
        assert (result.status, result.first_available_time, result.last_available_time) == ('unknown', None, None)
        quotes = local.OHLCV('BTC/USDT', '1h')
        for field, column in zip(FIELDS, (times, *fields)):
            np.testing.assert_array_equal(quotes.data[field], column[22:])
        assert db.execute('SELECT * FROM quote_origins').fetchall() == []
        assert db.execute('SELECT count(*) FROM quotes').fetchone() == (1,)
        assert not db.execute('SELECT * FROM quotes_legacy').fetchall()


@pytest.mark.parametrize('version', [1, 2, 3, 4])
def test_migration_rolls_back_all_steps_when_config_write_fails(tmp_path, monkeypatch, version):
    from live_trading_indicators.datasources import sqlite_migrations

    path = tmp_path / 'rollback.db'
    supported_database(path, version)
    before, previous = digest(path), contents(path)
    prepare = sqlite_migrations._format

    def stop_final_write(connection):
        current = prepare(connection)
        connection.set_authorizer(
            lambda action, table, *_: sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_INSERT and table == 'config' else sqlite3.SQLITE_OK)
        return current

    with monkeypatch.context() as patch:
        patch.setattr(sqlite_migrations, '_format', stop_final_write)
        with pytest.raises(sqlite3.DatabaseError, match='not authorized'):
            Sqlite3Cache(settings(path))
    assert (digest(path), contents(path)) == (before, previous)
    with closing(Sqlite3Cache(settings(path)).sl3base) as db:
        assert dict(db.execute('SELECT * FROM config')) == TARGET
    print(f'TASK113_ROLLBACK version={version} restored={before} retry={digest(path)}')


WORKER = """
import os
from pathlib import Path
import sqlite3
import sys
import time
from support.network import NetworkGuard
NetworkGuard().install()
from live_trading_indicators.datasources.sqlite_cache import Sqlite3Cache
import live_trading_indicators as lti

assert Path(lti.__file__).resolve().is_relative_to(Path.cwd() / 'src')

db, start, write, release, mode = map(Path, sys.argv[1:])
connect = sqlite3.connect

def instrumented(*args, **kwargs):
    connection = connect(*args, **kwargs)
    def trace(statement):
        if statement == 'BEGIN IMMEDIATE':
            start.write_text(str(os.getpid()))
        if statement.lstrip().startswith('CREATE TABLE series'):
            write.write_text(str(os.getpid()))
        schema_stop = statement.startswith("DELETE FROM config") and mode.name in ('interrupt', 'hold')
        day_stop = statement.startswith('DELETE FROM quote_origins_legacy') and mode.name == 'interrupt-day'
        if schema_stop or day_stop:
            write.with_suffix('.ready').write_text(str(os.getpid()))
            deadline = time.monotonic() + 10
            while not release.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
    connection.set_trace_callback(trace)
    return connection

sqlite3.connect = instrumented
cache = Sqlite3Cache({'quotation_database': str(db), 'compression_type': 'auto'})
if mode.name in ('interrupt-day', 'retry-day'):
    from live_trading_indicators.datasources.instrument import Instrument
    from live_trading_indicators.timeframe import Timeframe
    import numpy as np
    result = cache.load_day(Instrument('binance', 'btcusdt'), Timeframe.t1h, np.datetime64('2024-01-03', 'D'))
    assert result.close[0] == 101
print(os.getpid(), cache.get_config(), cache.sl3base.execute('PRAGMA integrity_check').fetchone(), flush=True)
cache.sl3base.close()
"""


def start_worker(path, mode):
    start, write, release = [path.with_name(f'{mode}.{kind}') for kind in ('start', 'write', 'release')]
    argv = [sys.executable, '-u', '-c', WORKER, str(path), str(start), str(write), str(release), mode]
    # Keep the tester's private environment and source path. Do not rely on an editable installation.
    base = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env.setdefault('PYTHONPATH', os.pathsep.join(map(str, (base / 'src', base / 'tests'))))
    worker = subprocess.Popen(argv, cwd=base, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    print('TASK113_CHILD ' + json.dumps({'pid': worker.pid, 'argv': argv}))
    return worker, start, write, release


def wait_file(path, worker):
    deadline = time.monotonic() + 10
    while not path.exists() and worker.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert path.exists(), (path, worker.poll())


@pytest.mark.parametrize('version', [1, 2, 3, 4])
def test_interrupted_transaction_recovers_on_a_new_process(tmp_path, version):
    path = tmp_path / 'interrupted.db'
    supported_database(path, version)
    before, previous = digest(path), contents(path)
    worker, start, write, _ = start_worker(path, 'interrupt')
    try:
        wait_file(write.with_suffix('.ready'), worker)
        assert int(start.read_text()) == int(write.read_text()) == worker.pid
        assert contents(path) == previous
    finally:
        worker.kill()
        output, _ = worker.communicate(timeout=10)
        if output:
            print(output, end='')
    assert worker.returncode != 0, output
    assert contents(path) == previous
    assert digest(path) == before

    retry, _, retry_write, _ = start_worker(path, 'retry')
    try:
        output, _ = retry.communicate(timeout=10)
    finally:
        if retry.poll() is None:
            retry.kill()
            retry.communicate()
    assert retry.returncode == 0 and retry_write.exists(), output
    assert str(TARGET) in output and "('ok',)" in output
    direct = tmp_path / 'direct.db'
    supported_database(direct, version)
    with closing(Sqlite3Cache(settings(direct)).sl3base):
        assert contents(path) == contents(direct)
    print(f'TASK113_INTERRUPT version={version} killed={worker.pid}:{worker.returncode} '
          f'old={before} retried={retry.pid}:{retry.returncode} new={digest(path)}')


@pytest.mark.parametrize('version', [None, 1, 2, 3, 4])
def test_two_processes_serialize_creation_or_upgrade(tmp_path, version):
    path = tmp_path / 'race.db'
    if version is not None:
        supported_database(path, version)
    first, first_start, first_write, release = start_worker(path, 'hold')
    second = None
    try:
        wait_file(first_write.with_suffix('.ready'), first)
        second, second_start, second_write, _ = start_worker(path, 'contender')
        wait_file(second_start, second)
        assert first.poll() is None and second.poll() is None
        release.touch()
        observed = []
        for worker in (first, second):
            output, _ = worker.communicate(timeout=10)
            assert worker.returncode == 0 and str(TARGET) in output and "('ok',)" in output, output
            observed.append(output.strip())
        assert first_start.exists() and first_write.exists() and not second_write.exists()
    finally:
        for worker in (first, second):
            if worker is not None and worker.poll() is None:
                worker.kill()
                worker.communicate()
    print(f'TASK113_CONCURRENT from={version} writers=1 reports={observed} hash={digest(path)}')


def test_v3_revision_step_does_not_read_or_rewrite_quotes(tmp_path):
    from live_trading_indicators.datasources.sqlite_migrations import prepare_database

    path = tmp_path / 'metadata-only.db'
    fixture_database(path, 3)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        initial = db.execute('PRAGMA page_count').fetchone()[0]
        db.set_authorizer(
            lambda action, table, column, *_: sqlite3.SQLITE_DENY
            if (table in ('quotes', 'quotes_legacy') and action in (
                sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)
                and not (table == 'quotes' and action == sqlite3.SQLITE_READ
                         and column in ('series_id', 'day', 'migrated')))
            else sqlite3.SQLITE_OK)
        statements = []
        db.set_trace_callback(statements.append)
        prepare_database(db)
        assert not any('VACUUM' in statement.upper() for statement in statements)
        final = db.execute('PRAGMA page_count').fetchone()[0]
        assert final - initial <= 10  # Fixed metadata pages, independent of the archive size.
        print(f'TASK113_METADATA_ONLY initial_pages={initial} final_pages={final} quote_access=denied')


def test_market_key_keeps_exact_strings_and_old_quote_rows(tmp_path):
    path = tmp_path / 'exact-market.db'
    fixture_database(path, 3)
    with closing(sqlite3.connect(path)) as db:
        legacy = db.execute('SELECT * FROM quotes ORDER BY 1, 2, 3, 4').fetchall()

    cache = Sqlite3Cache(settings(path))
    with closing(cache.sl3base) as db:
        instrument = Instrument('ccxt.hyperliquid', 'AB/USDC', 'dex:AB')
        other_id = Instrument(instrument.source, instrument.symbol, 'dex:ab')
        other_symbol = Instrument(instrument.source, 'Ab/USDC', instrument.market_id)
        archive = Instrument(instrument.source, instrument.symbol)
        assert len({instrument, other_id, other_symbol, archive,
                    Instrument('ccxt.other', instrument.symbol, instrument.market_id),
                    Instrument(instrument.source, instrument.symbol, instrument.market_id, ('unverified',))}) == 6

        from live_trading_indicators.indicator_data import OHLCV_day

        for identity in (instrument, other_id, other_symbol):
            day = OHLCV_day.empty_day(identity.symbol, Timeframe.t1h, identity.source, DAY, False)
            cache.save_day(identity, Timeframe.t1h, DAY, day)
            assert cache.load_day(identity, Timeframe.t1h, DAY).is_empty()
        assert cache.load_day(archive, Timeframe.t1h, DAY) is None
        stored = db.execute('SELECT symbol, market_id FROM quotes JOIN series USING (series_id) '
                            'WHERE source = ? ORDER BY 1, 2', (instrument.source,))
        assert stored.fetchall() == [
            ('AB/USDC', 'dex:AB'), ('AB/USDC', 'dex:ab'), ('Ab/USDC', 'dex:AB')]
        assert db.execute('SELECT * FROM quotes_legacy ORDER BY 1, 2, 3, 4').fetchall() == legacy
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)


def test_lazy_4r1_retains_exact_market_bytes_dates_and_proofs(tmp_path):
    path = tmp_path / 'r1-origin.db'
    supported_database(path, 4)
    legacy_key = ('ccxt.hyperliquid', 'M:["PUMP/USDC","@188"]', 3600000)
    selected = Instrument('ccxt.hyperliquid', 'PUMP/USDC', '@188')
    other = Instrument(selected.source, selected.symbol, '@20')
    when = DAY.astype(TIME_TYPE)
    next_day = DAY + np.timedelta64(1, 'D')
    days = [DAY, next_day]
    dates_in_storage = [int(day.astype(int)) for day in days]
    with closing(sqlite3.connect(path)) as db, db:
        raw = [(*legacy_key, storage, 0, *(a.tobytes() for a in columns(day, storage)))
               for day, storage in zip(days, dates_in_storage)]
        db.executemany('INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)', raw)
        db.executemany('INSERT INTO quote_origins VALUES (?,?,?,?)', [row[:4] for row in raw])
        first = int(when.astype(int))
        db.execute('INSERT INTO history_start VALUES (?,?,?,?,?)', (*legacy_key, first, first + 1))
        db.execute("INSERT INTO symbol_aliases VALUES (?, '', ?, ?, ?)",
                   (selected.source, selected.symbol, '[["PUMP/USDC", "@188"]]', '@188'))

    for migrated in (False, True):
        cache = Sqlite3Cache(settings(path))
        cache.ccxt_symbols = True
        with closing(cache.sl3base) as db:
            key = selected, Timeframe.t1h
            assert cache.read_history_start(key) == (first, first + 1)
            assert cache.read_history_start((other, Timeframe.t1h)) is None
            assert cache.load_day(other, Timeframe.t1h, DAY) is None
            assert list(cache.observed_dates(*key, None, next_day)) == days
            assert db.execute('SELECT day FROM quotes_legacy WHERE symbol = ? ORDER BY day', (legacy_key[1],)
                              ).fetchall() == [(day,) for day in dates_in_storage[int(migrated):]]
            result = cache.load_day(*key, DAY)
            for name, blob in zip(FIELDS, raw[0][5:]):
                assert result.data[name].tobytes() == blob
            assert db.execute('SELECT day, compression_type, time, open, high, low, close, volume FROM quotes'
                              ).fetchall() == [raw[0][3:]]
            assert list(cache.observed_dates(*key, None, next_day)) == days
            assert db.execute('PRAGMA foreign_key_check').fetchall() == []
            assert db.execute('SELECT day FROM quote_origins').fetchall() == [(dates_in_storage[0],)]


@pytest.mark.parametrize('first_writer', ['fresh', 'migration'])
def test_fresh_day_wins_on_either_side_of_lazy_transfer(tmp_path, first_writer):
    path = tmp_path / 'fresh-wins.db'
    supported_database(path, 4)
    cache = Sqlite3Cache(settings(path))
    writer = Sqlite3Cache(settings(path))
    key = Instrument('binance', 'btcusdt'), Timeframe.t1h
    try:
        # Use the known valid next day as a fresh payload with a distinct marker.
        legacy = cache.sl3base.execute("SELECT * FROM quotes_legacy WHERE symbol = 'btcusdt' AND day = ? "
                                       "AND timeframe = 3600000", (int(DAY.astype(int)),)).fetchone()
        assert legacy is not None
        from live_trading_indicators.indicator_data import OHLCV_day
        bars = OHLCV_day(dict(zip(FIELDS, columns(DAY, 900))) |
                         {'symbol': key[0].symbol, 'timeframe': key[1], 'source': key[0].source,
                          'is_incomplete_day': False})
        fired = False

        def inject_peer(statement):
            nonlocal fired
            if statement == 'BEGIN IMMEDIATE' and not fired:
                fired = True
                writer.save_day(*key, DAY, bars, source_observed=True)

        if first_writer == 'fresh':
            cache.sl3base.set_trace_callback(inject_peer)
        result = cache.load_day(*key, DAY)
        if first_writer == 'migration':
            assert result.close[0] != bars.close[0]
            writer.save_day(*key, DAY, bars, source_observed=True)
        else:
            assert fired and result.close[0] == bars.close[0]
        np.testing.assert_array_equal(cache.load_day(*key, DAY, observed=True).close, bars.close)
        cache.sl3base.execute('DELETE FROM quotes WHERE day = ?', (int(DAY.astype(int)),))
        assert cache.load_day(*key, DAY) is None
        assert cache.sl3base.execute('PRAGMA foreign_key_check').fetchall() == []
    finally:
        writer.sl3base.close()
        cache.sl3base.close()


def test_lazy_rollback_keeps_bytes_and_does_not_cache_rolled_back_id(tmp_path):
    path = tmp_path / 'lazy-failure.db'
    supported_database(path, 4)
    key = Instrument('binance', 'btcusdt'), Timeframe.t1h
    cache = Sqlite3Cache(settings(path))
    with closing(cache.sl3base) as db:
        before = contents(path)
        db.set_authorizer(
            lambda action, table, *_: sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_DELETE and table == 'quotes_legacy' else sqlite3.SQLITE_OK)
        with pytest.raises(sqlite3.DatabaseError, match='not authorized'):
            cache.load_day(*key, DAY)
        db.set_authorizer(None)
        assert contents(path) == before
        unrelated = Instrument('binance', 'ethusdt'), Timeframe.t1h
        assert cache._series_id(*unrelated, create=True) == 1
        assert cache.load_day(*key, DAY).close[0] == 101
        assert cache._series_id(*key) == 2

    separate = Sqlite3Cache(settings(tmp_path / 'separate.db'))
    with closing(separate.sl3base):
        assert separate._series_id(*key, create=True) == 1
        assert separate.load_day(*key, DAY) is None


def test_lazy_transfer_busy_preserves_the_archive_and_retries(tmp_path):
    path = tmp_path / 'busy.db'
    supported_database(path, 4)
    cache = Sqlite3Cache(settings(path))
    key = Instrument('binance', 'btcusdt'), Timeframe.t1h
    with closing(cache.sl3base) as db, closing(sqlite3.connect(path, isolation_level=None)) as peer:
        db.execute('PRAGMA busy_timeout = 0')
        before = contents(path)
        peer.execute('BEGIN IMMEDIATE')
        try:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                cache.load_day(*key, DAY)
            assert contents(path) == before
        finally:
            peer.rollback()
        assert cache.load_day(*key, DAY).close[0] == 101


def test_direct_and_intermediate_upgrades_are_equivalent(tmp_path):
    paths = [tmp_path / 'v3.db', tmp_path / 'r1.db']
    for path, version in zip(paths, (3, 4)):
        supported_database(path, version)
        cache = Sqlite3Cache(settings(path))
        with closing(cache.sl3base):
            assert cache.load_day(Instrument('binance', 'btcusdt'), Timeframe.t1h, DAY).close[0] == 101
    assert contents(paths[0]) == contents(paths[1])


def test_interrupted_lazy_day_recovers_in_another_process(tmp_path):
    path = tmp_path / 'interrupt-day.db'
    supported_database(path, 4)
    with closing(Sqlite3Cache(settings(path)).sl3base):
        pass
    before = digest(path), contents(path)
    worker, start, write, _ = start_worker(path, 'interrupt-day')
    try:
        wait_file(write.with_suffix('.ready'), worker)
        assert int(start.read_text()) == worker.pid
        assert contents(path) == before[1]
    finally:
        worker.kill()
        worker.communicate(timeout=10)
    assert worker.returncode != 0 and (digest(path), contents(path)) == before

    retry, _, _, _ = start_worker(path, 'retry-day')
    try:
        output, _ = retry.communicate(timeout=10)
        assert retry.returncode == 0 and str(TARGET) in output and "('ok',)" in output, output
        print(f'TASK117_INTERRUPTED_DAY first={worker.pid}:{worker.returncode} retry={retry.pid}:{retry.returncode}')
    finally:
        if retry.poll() is None:
            retry.kill()
            retry.communicate()


def test_schema_upgrade_busy_leaves_4r1_untouched(tmp_path):
    from live_trading_indicators.datasources.sqlite_migrations import prepare_database

    path = tmp_path / 'busy-upgrade.db'
    supported_database(path, 4)
    before = digest(path), contents(path)
    with closing(sqlite3.connect(path, isolation_level=None, timeout=0)) as blocked, \
            closing(sqlite3.connect(path, isolation_level=None)) as peer:
        peer.execute('BEGIN IMMEDIATE')
        try:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                prepare_database(blocked)
            assert contents(path) == before[1]
        finally:
            peer.rollback()
        assert digest(path) == before[0]
        prepare_database(blocked)
        assert dict(blocked.execute('SELECT * FROM config')) == TARGET


def test_observed_dates_survive_first_transfer_between_connections(tmp_path):
    path = tmp_path / 'observed-transfer.db'
    supported_database(path, 4)
    first = np.datetime64('2024-02-05', 'D')
    key = Instrument('binance', 'btcusdt'), Timeframe.t1d
    with closing(sqlite3.connect(path)) as db, db:
        row = ('binance', 'btcusdt', 86400000, int(first.astype(int)))
        fields = [first.astype(TIME_TYPE).tobytes(),
                  *(np.array([value], dtype=PRICE_TYPE).tobytes() for value in (101, 104, 97, 102)),
                  np.array([7], dtype=VOLUME_TYPE).tobytes()]
        db.execute('INSERT INTO quotes VALUES (?,?,?,?,0,?,?,?,?,?,?)', (*row, *fields))
        db.execute('INSERT INTO quote_origins VALUES (?,?,?,?)', row)

    reader, writer = (Sqlite3Cache(settings(path)) for _ in range(2))
    with closing(reader.sl3base) as db, closing(writer.sl3base):
        assert list(reader.observed_dates(*key, first, first)) == [first]
        moved = []

        def transfer(statement):
            if 'FROM quote_origins_legacy old' in statement and not moved:
                moved.append(writer.load_day(*key, first).close.tolist())

        db.set_trace_callback(transfer)
        assert list(reader.observed_dates(*key, first, first)) == [first]
        db.set_trace_callback(None)
        assert moved == [[102]]
        assert list(reader.observed_dates(*key, first, first)) == [first]
        assert writer.sl3base.execute('PRAGMA foreign_key_check').fetchall() == []


@pytest.mark.parametrize('transfer_neutral', (False, True))
@pytest.mark.parametrize('exact_r1', (False, True))
@pytest.mark.parametrize('exact_first', (False, True))
def test_late_legacy_owner_discards_only_days_superseded_by_its_market(
        tmp_path, transfer_neutral, exact_first, exact_r1):
    from live_trading_indicators.indicator_data import OHLCV_day

    path = tmp_path / 'legacy-owner.db'
    supported_database(path, 4)
    source, symbol, timeframe = 'ccxt.hyperliquid', 'PUMP/USDC', Timeframe.t1h
    neutral, owner, other = (Instrument(source, symbol, market_id) for market_id in (None, '@20', '@188'))
    neighbor = DAY + np.timedelta64(1, 'D')
    with closing(sqlite3.connect(path)) as db, db:
        for day in (DAY, neighbor):
            archived = source, symbol.lower(), timeframe, int(day.astype(int))
            db.execute('INSERT INTO quotes VALUES (?,?,?,?,0,?,?,?,?,?,?)',
                       (*archived, *(field.tobytes() for field in columns(day, 300))))
            db.execute('INSERT INTO quote_origins VALUES (?,?,?,?)', archived)
        if exact_r1:
            exact = source, 'M:["PUMP/USDC","@20"]', timeframe, int(DAY.astype(int))
            db.execute('INSERT INTO quotes VALUES (?,?,?,?,0,?,?,?,?,?,?)',
                       (*exact, *(field.tobytes() for field in columns(DAY, 1))))
            db.execute('INSERT INTO quote_origins VALUES (?,?,?,?)', exact)

    cache = Sqlite3Cache(settings(path))
    cache.ccxt_symbols = True
    candidates = ((symbol, owner.market_id),)

    def fresh(instrument, day, marker, period=timeframe):
        fields = columns(day, marker)
        if period == Timeframe.t2h:
            fields = tuple(field[::2] for field in fields)
        bars = OHLCV_day(dict(zip(FIELDS, fields)) |
                         {'symbol': symbol, 'timeframe': period, 'source': source, 'is_incomplete_day': False})
        cache.save_day(instrument, period, day, bars, source_observed=True)

    def bind():
        cache.save_symbol_alias(source, '', symbol, candidates, canonical=True)

    with closing(cache.sl3base) as db:
        if transfer_neutral:
            assert cache.load_day(neutral, timeframe, DAY).close[0] == 401
        mark = Instrument(source, symbol, '@20', (('price', 'mark'),))
        fresh(other, DAY, 600)
        fresh(mark, DAY, 100)
        fresh(owner, DAY, 200, period=Timeframe.t2h)
        assert cache.load_day(neutral, timeframe, neighbor).close[0] == 401
        if exact_first:
            if exact_r1:
                assert cache.load_day(owner, timeframe, DAY, observed=True).close[0] == 102
            else:
                assert cache.load_day(owner, timeframe, DAY) is None
                fresh(owner, DAY, 1)
            target = 'quotes' if transfer_neutral else 'quotes_legacy'

            def deny_cleanup(action, table, *_):
                if action == sqlite3.SQLITE_DELETE and table == target:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            before = list(db.iterdump())
            db.set_authorizer(deny_cleanup)
            with pytest.raises(sqlite3.DatabaseError, match='not authorized'):
                bind()
            db.set_authorizer(None)
            assert not db.in_transaction and list(db.iterdump()) == before
        bind()
        if not exact_first and not exact_r1:
            fresh(owner, DAY, 1)

        assert cache.load_day(owner, timeframe, DAY).close[0] == 102
        assert cache.load_day(neutral, timeframe, DAY) is None
        assert db.execute('SELECT day FROM quote_origins_legacy WHERE source = ?', (source,)).fetchall() == []
        assert db.execute("""
            SELECT market_id, day FROM quote_origins JOIN series USING (series_id)
            WHERE source = ? AND timeframe = 3600000 AND series_params = '{}' ORDER BY day, market_id
            """, (source,)).fetchall() == [
                ('@188', int(DAY.astype(int))), ('@20', int(DAY.astype(int))), ('', int(neighbor.astype(int)))]
        db.execute('DELETE FROM quotes WHERE series_id = ? AND day = ?',
                   (cache._series_id(owner, timeframe), int(DAY.astype(int))))
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []

    local = lti.Indicators(source, DAY, DAY, cache_only=True, **settings(path))
    with closing(local.source_data.sql_bars_cache.sl3base):
        with pytest.raises(LTIExceptionCacheMiss):
            local.OHLCV(symbol, '1h')
        cache = local.source_data.sql_bars_cache
        assert cache.load_day(other, timeframe, DAY, observed=True).close[0] == 701
        assert cache.load_day(mark, timeframe, DAY, observed=True).close[0] == 201
        assert cache.load_day(owner, Timeframe.t2h, DAY, observed=True).close[0] == 301
    local_neighbor = lti.Indicators(source, neighbor, neighbor, cache_only=True, **settings(path))
    with closing(local_neighbor.source_data.sql_bars_cache.sl3base):
        assert local_neighbor.OHLCV(symbol, '1h').close[0] == 401
