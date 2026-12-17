"""TASK-031 independent error paths: SQLite-only quotes cache and re-saving a day.

Expectations are rebuilt from the approved TASK-031 contract and the external-review
spec, never from the implementation:

1. Re-saving the key (source, symbol, timeframe, day) in `quotes` must succeed and keep
   the whole first row. The named means are targeted
   `ON CONFLICT(series_id, day) DO NOTHING`; `INSERT OR IGNORE` and any
   blanket `IntegrityError` suppression do not qualify.
2. A different integrity error (test trigger rejecting INSERT for a new key, a partial
   UNIQUE index) must reach the caller.
3. The old block-file format is gone from the runtime: a valid or corrupt `.ltc` at the
   historical location is not even looked up; a SQLite miss follows the normal source
   rules, and a restart reads the stored day with zero refetches.
4. Current SQLite behaviour, DB version conversion, warm reuse and `count_file_load`
   keep working.

The independent oracles here use only raw `sqlite3`, stdlib decompression and the
historical file layout rebuilt in this file. No production helper is imported to
compute an expectation, and the legacy fixture writer does not need the reader,
`live_trading_indicators.datasources.bars_cache/blocks_cache`, or `construct` — deleting
that production code must not turn these tests into import errors.
"""

import bz2
import hashlib
import os
import re
import shutil
import sqlite3
import struct
import sys
import tomllib
import zlib
from contextlib import closing
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.datasources.instrument import Instrument
from live_trading_indicators.datasources.sqlite_cache import Sqlite3Cache
from live_trading_indicators.indicator_data import OHLCV_day
from live_trading_indicators.timeframe import Timeframe

from support.clock import Clock
from support.source import LocalSource, SOURCE_ID

FIELDS = ('time', 'open', 'high', 'low', 'close', 'volume')
DAY = np.datetime64('2025-01-02', 'D')
SYMBOL = 'task031probe'
LEGACY_FOLDER_TOKEN = 'task031probe-legacy'
# Compression enum documented by the preserved mechanism: no=0, gzip=1, bz2=2, lz4=3.
COMPRESSION_DECOMPRESS = {0: lambda raw: raw, 1: zlib.decompress, 2: bz2.decompress,
                          3: lambda raw: __import__('lz4.frame', fromlist=['x']).decompress(raw)}
COMPRESSION_COMPRESS = {0: lambda raw: raw, 1: zlib.compress, 2: bz2.compress,
                        3: lambda raw: __import__('lz4.frame', fromlist=['x']).compress(raw)}

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_ROOT = _REPO_ROOT / 'src' / 'live_trading_indicators'


# --------------------------------------------------------------------------- helpers

def payload(base=100.0, day=DAY, timeframe=Timeframe.t1h, symbol='task031sym'):
    """One full UTC day of hourly bars built arithmetically, independent of LTI."""
    bars = 24
    time = day.astype('datetime64[ms]') + np.arange(bars) * np.timedelta64(1, 'h')
    opening = base + np.arange(bars, dtype=np.float64)
    return OHLCV_day({
        'symbol': symbol, 'timeframe': timeframe, 'source': 'task031-builder',
        'is_incomplete_day': False, 'time': time,
        'open': opening, 'high': opening + 1.0, 'low': opening - 1.0,
        'close': opening + 0.5, 'volume': 10.0 + 0.25 * np.arange(bars, dtype=np.float64),
    })


def tape_rows(day=DAY, timeframe='1h', base=100.0, volume_step=0.25):
    """Independent adapter tape for one UTC day, values distinct from the file quotes."""
    step = Timeframe.cast(timeframe).timedelta64()
    bars = int(np.timedelta64(1, 'D') / step)
    return [(day.astype('datetime64[ms]') + i * step,
             base + i, base + i + 1.0, base + i - 1.0, base + i + 0.5, 5.0 + i * volume_step)
            for i in range(bars)]


def assert_fields(actual, expected, err):
    assert len(actual) == len(expected['time']), f'{err}: row count'
    np.testing.assert_array_equal(np.asarray(actual.time, dtype='datetime64[ms]'),
                                  expected['time'], err_msg=f'{err}: time')
    for index, field in enumerate(FIELDS[1:], start=1):
        np.testing.assert_array_equal(np.asarray(getattr(actual, field), dtype=np.float64),
                                      expected[field], err_msg=f'{err}: {field}')


def expected_columns(rows):
    time = np.array([int(np.datetime64(row[0], 'ms').astype('int64')) for row in rows],
                    dtype='int64')
    columns = {'time': time.astype('datetime64[ms]')}
    for index, field in enumerate(FIELDS[1:], start=1):
        columns[field] = np.array([float(row[index]) for row in rows], dtype=np.float64)
    return columns


def raw_quotes(db_path):
    """All rows of a stored database, decoded independently of production code."""
    with closing(sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)) as connection:
        connection.execute('PRAGMA query_only = ON')
        rows = connection.execute(
            'SELECT source, symbol, timeframe, day, compression_type, '
            'time, open, high, low, close, volume FROM quotes JOIN series USING (series_id) '
            'UNION ALL SELECT * FROM quotes_legacy').fetchall()
    decoded = []
    for row in rows:
        compression = int(row[4])
        assert compression in COMPRESSION_DECOMPRESS, f'unknown compression {compression}'
        fields = {'time': np.frombuffer(COMPRESSION_DECOMPRESS[compression](row[5]),
                                        dtype='datetime64[ms]')}
        for index, field in enumerate(FIELDS[1:], start=1):
            fields[field] = np.frombuffer(
                COMPRESSION_DECOMPRESS[compression](row[5 + index]), dtype=np.float64)
        decoded.append({'source': row[0], 'symbol': row[1], 'timeframe': int(row[2]),
                        'day': int(row[3]), 'compression_type': compression, **fields})
    return decoded


# --- historical .ltc layout rebuilt for fixtures (baseline format, stdlib only) ------

def legacy_block_file(blocks, n_blocks, signature=b'LTC'):
    """Byte layout the retired reader used: header + allocation table + zlib blocks.

    Header: signature (3 bytes) + Int16be file_version(2) + Int16be n_blocks.
    Table:  Int32be[n_blocks] offsets (-1 unused) then Int32be[n_blocks] lengths.
    Block:  zlib(Int8be block_version(2) + Int32be n_bars + big-endian u8 time,
    f8 open/high/low/close/volume arrays).
    """
    header = signature + struct.pack('>HH', 2, n_blocks)
    table_size = 2 * 4 * n_blocks
    offsets = np.full(n_blocks, -1, dtype='>i4')
    lengths = np.zeros(n_blocks, dtype='>i4')
    data = b''
    for index, raw_block in blocks.items():
        compressed = zlib.compress(raw_block)
        offsets[index] = len(header) + table_size + len(data)
        lengths[index] = len(compressed)
        data += compressed
    return header + offsets.tobytes() + lengths.tobytes() + data


def legacy_day_block(rows):
    block = struct.pack('>bI', 2, len(rows))
    block += b''.join(struct.pack('>q', int(np.datetime64(row[0], 'ms').astype('int64')))
                      for row in rows)
    for column in range(1, 6):
        block += b''.join(struct.pack('>d', float(row[column])) for row in rows)
    return block


def ltc_store_params(symbol, timeframe_str, day):
    """Historical BarsCache store rule, rebuilt independently of production code:
    <1m -> one file per day (1 block); <60m -> one file per UTC month;
    >=1h -> one file per UTC year; the day index is the position inside the file.
    """
    timeframe = Timeframe.cast(timeframe_str)
    if timeframe.value < 60 * 1000:
        date_part = str(np.datetime64(day, 'D'))
        unit, n_blocks = 'D', 1
    elif timeframe.value < 60 * 60 * 1000:
        date_part = str(np.datetime64(day, 'M'))
        unit, n_blocks = 'M', int(((np.datetime64(day, 'M') + np.timedelta64(1, 'M')).astype('datetime64[D]')
                                   - np.datetime64(day, 'M')).astype('timedelta64[D]').astype(int))
    else:
        date_part = str(np.datetime64(day, 'Y'))
        year = np.datetime64(day, 'Y')
        unit, n_blocks = 'Y', int(((year + np.timedelta64(1, 'Y')).astype('datetime64[D]') - year)
                                  .astype('timedelta64[D]').astype(int))
    day_index = int((np.datetime64(day, 'D') - np.datetime64(day, unit).astype('datetime64[D]'))
                    .astype('timedelta64[D]').astype(int))
    return f'{symbol}-{timeframe_str}-{date_part}.ltc', n_blocks, day_index


def ltc_store_path(root, symbol, timeframe_str, day):
    filename, _, _ = ltc_store_params(symbol, timeframe_str, day)
    return Path(root) / SOURCE_ID / filename


def place_valid_ltc(root, day, rows, timeframe_str='1h'):
    _, n_blocks, day_index = ltc_store_params(SYMBOL, timeframe_str, day)
    path = ltc_store_path(root, SYMBOL, timeframe_str, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(legacy_block_file({day_index: legacy_day_block(rows)}, n_blocks))
    return path


def place_corrupt_ltc(root, day, timeframe_str='5m'):
    path = ltc_store_path(root, SYMBOL, timeframe_str, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'LTCX' + bytes((0xE7, 0x00, 0x11, 0x9A) * 7))
    return path


def file_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --- filesystem watcher: proves "not even searched" beyond mtime/hash -----------------
# `os.stat` has no CPython audit event, and the retired reader searched via
# os.path.isfile -> os.stat, so the watcher wraps the Python-level boundaries:
# stat/listdir/scandir/remove/rename/replace/mkdir/rmdir plus builtins.open.
# Reads/writes of the old files additionally surface as sys.audit('open'/'os.remove').

_LEGACY_FS_OPS = ('stat', 'listdir', 'scandir', 'remove', 'rename', 'replace', 'mkdir', 'rmdir')


def _watch_hit(path):
    try:
        text = os.fsdecode(os.fspath(path))
    except (TypeError, ValueError):
        return None
    return text if LEGACY_FOLDER_TOKEN in text or text.endswith(('.ltc', '.lti')) else None


# --------------------------------------------------------------------------- fixtures

@pytest.fixture
def scenario_clock(monkeypatch):
    clock = Clock('2025-01-10T12:00:00')
    clock.install(monkeypatch)
    return clock


@pytest.fixture
def source_factory(monkeypatch):
    def install(states, **kwargs):
        source = LocalSource(states, **kwargs)
        source.install(monkeypatch)
        return source

    return install


@pytest.fixture
def pool_config(tmp_path):
    return {
        'quotation_database': str(tmp_path / 'db' / 'quotes.db'),
        'cache_folder': str(tmp_path / LEGACY_FOLDER_TOKEN),
        'sources_folder': str(tmp_path / 'sources'),
        'log_folder': str(tmp_path / 'logs'),
        'print_log': False,
    }


@pytest.fixture
def legacy_fs_watcher(monkeypatch):
    """Records every stat/open/list/write touch of the historical cache location.

    The list is live; tests set their own mark after placing fixtures so only the
    production call windows are inspected.
    """
    import builtins

    events = []

    def make_wrapper(operation, original):
        def wrapper(path, *args, **kwargs):
            hit = _watch_hit(path)
            if hit is not None:
                events.append((operation, hit))
            return original(path, *args, **kwargs)
        return wrapper

    for operation in _LEGACY_FS_OPS:
        monkeypatch.setattr(os, operation, make_wrapper(operation, getattr(os, operation)))

    real_open = builtins.open

    def opener(file, *args, **kwargs):
        hit = _watch_hit(file)
        if hit is not None:
            events.append(('open', hit))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, 'open', opener)
    return events


class RefusingSource:
    """Public-API witness: a successful read can only come from the stored database."""

    history_start = np.datetime64('2020-01-01', 'ms')

    @staticmethod
    def datasource_name():
        return SOURCE_ID

    @staticmethod
    def get_store_names(symbol):
        return '', symbol

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        raise AssertionError('TASK-031 restart control: the retained SQLite must serve this read')


def install_refusing_source(monkeypatch):
    module = ModuleType(f'live_trading_indicators.datasources.{SOURCE_ID}')
    module.get_source = lambda config, datasource_id, exchange_params: RefusingSource()
    monkeypatch.setitem(sys.modules, module.__name__, module)


def open_cache(db_path, compression='auto'):
    return Sqlite3Cache({'quotation_database': str(db_path), 'compression_type': compression})


def day_int(day):
    return int(np.datetime64(day, 'D').astype('int64'))


# --------------------------------------------------------------------------- group A
# Re-saving the same key: both calls succeed and the whole first row is preserved.

def test_duplicate_key_saves_succeed_and_first_row_is_fully_preserved(tmp_path):
    db = tmp_path / 'dup' / 'quotes.db'
    cache = open_cache(db)
    first, second = payload(base=100.0), payload(base=500.0)

    # Both calls must return normally: the re-save is a success, not an error path.
    cache.save_day(Instrument('task031src', 'symdup'), Timeframe.t1h, DAY, first)
    cache.save_day(Instrument('task031src', 'symdup'), Timeframe.t1h, DAY, second)
    cache.sl3base.close()

    rows = raw_quotes(db)
    assert len(rows) == 1, f'exactly one row must survive a re-save, got {len(rows)}'
    stored = rows[0]
    assert (stored['source'], stored['symbol'], stored['timeframe'], stored['day']) == (
        'task031src', 'symdup', Timeframe.t1h.value, day_int(DAY))
    for field in FIELDS:
        np.testing.assert_array_equal(
            stored[field], np.asarray(first.data[field]),
            err_msg=f'the preserved row must keep the whole first payload ({field})')

    # The public loader on the reopened file must agree with the independent oracle.
    reopened = open_cache(db)
    loaded = reopened.load_day(Instrument('task031src', 'symdup'), Timeframe.t1h, DAY)
    assert_fields(loaded, {name: np.asarray(first.data[name]) for name in FIELDS},
                  'reopened load_day')
    reopened.sl3base.close()


def test_empty_day_stays_the_first_row_for_its_key(tmp_path):
    db = tmp_path / 'dupempty' / 'quotes.db'
    cache = open_cache(db)
    empty = OHLCV_day.empty_day('symempty', Timeframe.t1h, 'task031src', DAY, False)
    real = payload()
    cache.save_day(Instrument('task031src', 'symempty'), Timeframe.t1h, DAY, empty)
    cache.save_day(Instrument('task031src', 'symempty'), Timeframe.t1h, DAY, real)
    cache.sl3base.close()

    rows = raw_quotes(db)
    assert len(rows) == 1
    assert len(rows[0]['time']) == 0, 'the stored empty day must stay empty'
    reopened = open_cache(db)
    loaded = reopened.load_day(Instrument('task031src', 'symempty'), Timeframe.t1h, DAY)
    assert loaded is not None and loaded.is_empty(), 'load_day must restore the empty day'
    reopened.sl3base.close()


def test_different_keys_keep_storing_independently(tmp_path):
    db = tmp_path / 'keys' / 'quotes.db'
    cache = open_cache(db)
    writes = [
        ('srcA', 'k1', Timeframe.t1h, DAY, 100.0),
        ('srcA', 'k1', Timeframe.t1h, DAY + np.timedelta64(1, 'D'), 200.0),      # different day
        ('srcA', 'k1', Timeframe.t5m, DAY, 300.0),          # different timeframe
        ('srcB', 'k1', Timeframe.t1h, DAY, 400.0),          # different source
        ('srcA', 'k2', Timeframe.t1h, DAY, 500.0),          # different symbol
    ]
    for source, symbol, timeframe, day, base in writes:
        cache.save_day(Instrument(source, symbol.lower()), timeframe, day, payload(base=base, day=day))
    cache.sl3base.close()

    rows = raw_quotes(db)
    assert len(rows) == len(writes)
    for (source, symbol, timeframe, day, base), _ in zip(writes, range(len(writes))):
        matches = [row for row in rows if (row['source'], row['symbol'], row['timeframe'],
                                           row['day']) == (source, symbol.lower(),
                                                           timeframe.value, day_int(day))]
        assert len(matches) == 1, f'key {(source, symbol, str(timeframe), str(day))} missing'
        expected = np.asarray(payload(base=base, day=day).data['open'])
        np.testing.assert_allclose(matches[0]['open'], expected, rtol=0, atol=1e-12,
                                   err_msg=f'stored open differs for {source}/{symbol}')


def test_symbol_case_is_one_key_and_the_first_row_wins(tmp_path):
    db = tmp_path / 'case' / 'quotes.db'
    cache = open_cache(db)
    first = payload(base=100.0)
    second = payload(base=900.0)
    cache.save_day(Instrument('task031src', 'SymCase'.lower()), Timeframe.t1h, DAY, first)
    cache.save_day(Instrument('task031src', 'symcase'), Timeframe.t1h, DAY, second)  # same normalized key
    cache.sl3base.close()

    rows = raw_quotes(db)
    assert [row['symbol'] for row in rows] == ['symcase'], 'symbols store lowercased'
    np.testing.assert_array_equal(rows[0]['open'], np.asarray(first.data['open']),
                                  err_msg='the first row must win for one key')


# --------------------------------------------------------------------------- group B
# Other integrity errors and database errors must reach the caller.

_POISON_SOURCE = 'task031-poison'
_POISON_TRIGGER = (
    "CREATE TRIGGER task031_refuse_poison BEFORE INSERT ON quotes "
    f"WHEN (SELECT source FROM series WHERE series_id = NEW.series_id) = '{_POISON_SOURCE}' "
    "BEGIN SELECT RAISE(ABORT, 'TASK-031 independent integrity trigger'); END")


def test_trigger_integrity_error_for_a_new_key_propagates(tmp_path):
    db = tmp_path / 'trigger' / 'quotes.db'
    cache = open_cache(db)
    cache.sl3base.execute(_POISON_TRIGGER)

    with pytest.raises(sqlite3.IntegrityError) as error:
        cache.save_day(Instrument(_POISON_SOURCE, 'sympoison'), Timeframe.t1h, DAY, payload())
    assert 'TASK-031 independent integrity trigger' in str(error.value), (
        'the real integrity reason must be visible, not swallowed')

    # Nothing was stored for the refused key, and the connection keeps working normally.
    rows = raw_quotes(db)
    assert all(row['source'] != _POISON_SOURCE for row in rows), 'refused INSERT must not persist'
    cache.save_day(Instrument('task031normal', 'symok'), Timeframe.t1h, DAY, payload())
    rows = raw_quotes(db)
    assert [row['symbol'] for row in rows] == ['symok'], 'unrelated keys keep working'
    cache.sl3base.close()


def test_conflict_on_a_different_constraint_propagates(tmp_path):
    """A UNIQUE violation the PK conflict clause does not cover must not be ignored.

    This node is what separates the targeted ON CONFLICT(series_id, day)
    DO NOTHING from INSERT OR IGNORE: a second row with a different day key still breaks
    this partial index, OR IGNORE would hide that, the targeted clause must not.
    """
    db = tmp_path / 'partial' / 'quotes.db'
    cache = open_cache(db)
    cache.sl3base.execute('CREATE UNIQUE INDEX task031_one_day_per_series ON quotes(series_id)')
    cache.save_day(Instrument('task031src', 'symux'), Timeframe.t1h, DAY, payload())

    with pytest.raises(sqlite3.IntegrityError):
        # Different day -> no PK conflict; violates the extra UNIQUE index instead.
        cache.save_day(Instrument('task031src', 'symux'), Timeframe.t1h, DAY + np.timedelta64(1, 'D'), payload())
    rows = raw_quotes(db)
    assert len(rows) == 1, 'the violated second INSERT must have changed nothing'
    cache.sl3base.close()


def test_plain_database_errors_propagate(tmp_path):
    db = tmp_path / 'closed' / 'quotes.db'
    cache = open_cache(db)
    cache.sl3base.close()
    with pytest.raises(sqlite3.ProgrammingError):
        cache.save_day(Instrument('task031src', 'symclosed'), Timeframe.t1h, DAY, payload())


# --------------------------------------------------------------------------- group C
# The old block-file reader is gone from the runtime path.

def test_sqlite_miss_fetches_tape_and_ignores_a_valid_legacy_file(tmp_path, scenario_clock,
                                                                  source_factory, monkeypatch,
                                                                  pool_config):
    rows = tape_rows(base=100.0)
    source = source_factory([{(SYMBOL, '1h'): rows}])
    file_rows = tape_rows(base=900.0, volume_step=1.5)  # clearly distinct from the tape
    legacy = place_valid_ltc(Path(pool_config['cache_folder']), DAY, file_rows)
    before = file_digest(legacy)

    pool = lti.Indicators(SOURCE_ID, **pool_config)
    ohlcv = pool.OHLCV(SYMBOL, '1h', str(DAY), str(DAY))
    assert_fields(ohlcv, expected_columns(rows), 'SQLite miss must serve the adapter tape')
    assert len(source.requests) == 1 and source.requests[0].response_rows == 24, (
        'the source must be asked exactly once for the missing day')
    assert pool.source_data.count_file_load == 0, 'a cold miss is not a cache hit'
    assert legacy.exists(), 'the library leaves existing user files on disk'
    assert file_digest(legacy) == before, 'the old file bytes must be untouched'
    pool.source_data.sql_bars_cache.sl3base.close()

    # The stored day alone must serve a restart: the refusing source can answer nothing.
    install_refusing_source(monkeypatch)
    restarted = lti.Indicators(SOURCE_ID, **pool_config)
    again = restarted.OHLCV(SYMBOL, '1h', str(DAY), str(DAY))
    assert_fields(again, expected_columns(rows), 'restart after a tape fetch must replay SQLite')
    assert restarted.source_data.count_file_load == 1
    assert legacy.exists() and file_digest(legacy) == before, 'user file untouched and kept'
    restarted.source_data.sql_bars_cache.sl3base.close()


def test_sqlite_miss_ignores_a_corrupt_legacy_file(tmp_path, scenario_clock, source_factory,
                                                   pool_config):
    rows = tape_rows(day=DAY, timeframe='5m', base=120.0)
    source_factory([{(SYMBOL, '5m'): rows}])
    corrupt = place_corrupt_ltc(Path(pool_config['cache_folder']), DAY)

    pool = lti.Indicators(SOURCE_ID, **pool_config)
    # The retired reader used to parse this path and raise on garbage; now the file must
    # simply not exist for the runtime: the public call succeeds with the tape.
    ohlcv = pool.OHLCV(SYMBOL, '5m', str(DAY), str(DAY))
    assert_fields(ohlcv, expected_columns(rows), 'a corrupt old file must not affect the request')
    assert corrupt.exists()
    pool.source_data.sql_bars_cache.sl3base.close()


def test_old_paths_are_not_even_looked_up_on_a_miss(tmp_path, scenario_clock, source_factory,
                                                    pool_config, legacy_fs_watcher):
    rows = tape_rows(day=DAY, base=140.0)
    source_factory([{(SYMBOL, '1h'): rows}])
    legacy_root = Path(pool_config['cache_folder'])
    (legacy_root / SOURCE_ID).mkdir(parents=True, exist_ok=True)

    pool = lti.Indicators(SOURCE_ID, **pool_config)
    mark = len(legacy_fs_watcher)
    ohlcv = pool.OHLCV(SYMBOL, '1h', str(DAY), str(DAY))
    assert_fields(ohlcv, expected_columns(rows), 'cold miss tape')
    touched = list(legacy_fs_watcher[mark:])
    assert touched == [], f'no search/read/write of old files allowed, saw {touched[:8]}'
    pool.source_data.sql_bars_cache.sl3base.close()


def test_restart_reads_the_stored_day_from_sqlite_with_zero_refetch(tmp_path, scenario_clock,
                                                                    source_factory, monkeypatch,
                                                                    pool_config):
    rows = tape_rows(base=180.0)
    source = source_factory([{(SYMBOL, '1h'): rows}])

    pool = lti.Indicators(SOURCE_ID, **pool_config)
    first = pool.OHLCV(SYMBOL, '1h', str(DAY), str(DAY))
    assert_fields(first, expected_columns(rows), 'first fetch comes from the tape')
    requests_before = list(source.requests)
    pool.source_data.sql_bars_cache.sl3base.close()

    # A brand-new pool whose source refuses any request: success proves the stored
    # database alone served the read.
    install_refusing_source(monkeypatch)
    restarted = lti.Indicators(SOURCE_ID, **pool_config)
    again = restarted.OHLCV(SYMBOL, '1h', str(DAY), str(DAY))
    assert_fields(again, expected_columns(rows), 'restart must replay the stored day')
    assert restarted.source_data.count_file_load == 1, 'one stored day is one cache hit'
    assert source.requests == requests_before, 'the old source object must not be asked again'
    restarted.source_data.sql_bars_cache.sl3base.close()


# --------------------------------------------------------------------------- group D
# Source-level removal in the currently installed package and pyproject.

_REMOVED_TOKENS = (
    r'\bBarsCache\b', r'\bBlockCache\b', r'\bload_from_blocks_cache\b',
    r'\bblocks_cache\b', r'\bbars_cache\b', r'\bBLOCK_FILE_EXT\b',
    r'\bCACHE_BLOCK_VERSION\b', r'\bsave_to_cache\b', r'\bblock_header_struct\b',
    r'\bfilename_day_data\b', r'\bbuild_signature_and_version\b',
    r'\bget_store_names\b',
    r'import\s+construct\b', r'construct\s+as\s+cs\b',
)


def _scan_package_sources():
    assert _SRC_ROOT.is_dir(), f'expected the current checkout package at {_SRC_ROOT}'
    assert Path(lti.__file__).resolve() == (_SRC_ROOT / '__init__.py'), (
        'the imported package must be the source tree under test')
    return sorted(_SRC_ROOT.rglob('*.py'))


def test_removed_reader_symbols_absent_from_package_sources():
    offenders = {}
    for module_path in _scan_package_sources():
        text = module_path.read_text(encoding='utf-8')
        hits = [pattern for pattern in _REMOVED_TOKENS if re.search(pattern, text)]
        if hits:
            offenders[str(module_path.relative_to(_REPO_ROOT))] = hits
    assert not offenders, f'retired block-cache code still present: {offenders}'


def test_legacy_cache_modules_absent_from_the_package():
    for module in ('live_trading_indicators.datasources.blocks_cache',
                   'live_trading_indicators.datasources.bars_cache'):
        relative = module.split('live_trading_indicators.', 1)[1].replace('.', '/') + '.py'
        assert not (_SRC_ROOT / relative).exists(), f'{module} must be deleted from the package'
        import importlib.util
        spec = importlib.util.find_spec(module)
        assert spec is None, f'{module} must not be importable from the package'


def test_construct_is_not_a_direct_dependency():
    pyproject = _REPO_ROOT / 'pyproject.toml'
    data = tomllib.loads(pyproject.read_text(encoding='utf-8'))
    dependencies = data['project']['dependencies']
    names = [re.split(r'[<>=!;\[]', item, maxsplit=1)[0].strip().lower().replace('_', '-')
             for item in dependencies]
    assert 'construct' not in names, f'construct must be removed from pyproject: {dependencies}'


# --------------------------------------------------------------------------- group E
# Preserved mechanisms: storage encoding, DB conversion, warm reuse.

@pytest.mark.parametrize('compression,stored_type', [('no', 0), ('gzip', 1), ('bz2', 2),
                                                     ('lz4', 3)],
                         ids=['no', 'gzip', 'bz2', 'lz4'])
def test_explicit_compression_stores_the_documented_bytes(tmp_path, compression, stored_type):
    db = tmp_path / f'comp-{compression}' / 'quotes.db'
    cache = open_cache(db, compression=compression)
    day_data = payload(base=150.0)
    cache.save_day(Instrument('task031src', f'sym{compression}'), Timeframe.t1h, DAY, day_data)
    cache.sl3base.close()

    rows = raw_quotes(db)
    assert len(rows) == 1 and rows[0]['compression_type'] == stored_type
    for field in FIELDS:
        raw = np.asarray(day_data.data[field]).tobytes()
        with closing(sqlite3.connect(f'file:{db}?mode=ro', uri=True)) as connection:
            blob = connection.execute(
                f'SELECT "{field}" FROM quotes').fetchone()[0]
        decompressed = COMPRESSION_DECOMPRESS[stored_type](blob)
        assert decompressed == raw, f'{field} must round-trip exactly via {compression}'


def test_database_version_conversion_v1_and_v2_reach_the_current_version(tmp_path):
    from .test_sqlite_migrations import LEGACY_QUOTES, V1_QUOTES

    for version, stored_symbol in ((1, 'ETHUSDT'), (2, 'BTCUSDT')):
        db = tmp_path / f'v{version}' / 'quotes.db'
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as connection:
            connection.execute(V1_QUOTES if version == 1 else LEGACY_QUOTES)
            if version >= 2:
                connection.execute('CREATE TABLE config (name TEXT NOT NULL, value)')
                connection.execute("INSERT INTO config(name, value) VALUES ('version', '2')")
            day_data = payload(base=250.0)
            connection.execute(
                'INSERT INTO quotes(source, symbol, timeframe, day, compression_type, '
                'time, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                ('vsrc', stored_symbol, Timeframe.t1h.value, day_int(DAY), 0,
                 *[np.asarray(day_data.data[name]).tobytes() for name in FIELDS]))
            connection.commit()  # closing() alone would roll the fixture back

        cache = open_cache(db)  # opening must convert v1/v2 -> current without prompting
        # The current DB format version is a documented data-format constant of the
        # preserved conversion mechanism, not an implementation detail under change.
        from live_trading_indicators.datasources.sqlite_cache import DATABASE_VERSION
        assert cache.get_config()['version'] == str(DATABASE_VERSION), f'v{version} must convert'
        rows = raw_quotes(db)
        assert len(rows) == 1
        assert rows[0]['symbol'] == stored_symbol.lower(), 'conversion lowercases symbols'
        for field in FIELDS:
            np.testing.assert_array_equal(rows[0][field], np.asarray(day_data.data[field]),
                                          err_msg=f'v{version} conversion lost {field}')
        loaded = cache.load_day(Instrument('vsrc', stored_symbol), Timeframe.t1h, DAY)
        assert loaded is not None, 'a converted day must load'
        cache.sl3base.close()


def test_warm_pool_second_call_uses_cache_without_new_requests(tmp_path, scenario_clock,
                                                               source_factory, pool_config):
    rows = tape_rows(day=np.datetime64('2025-01-01', 'D'), timeframe='1d') + \
        tape_rows(day=np.datetime64('2025-01-02', 'D'), timeframe='1d')
    source = source_factory([{(SYMBOL, '1d'): rows}])
    pool = lti.Indicators(SOURCE_ID, **pool_config)
    first = pool.OHLCV(SYMBOL, '1d', '2025-01-01', '2025-01-02')
    assert len(first) == 2 and len(source.requests) == 1
    assert pool.source_data.count_file_load == 0, 'a cold download is not a cache load'

    again = pool.OHLCV(SYMBOL, '1d', '2025-01-01', '2025-01-02')
    assert len(source.requests) == 1, 'the repeated call must not touch the source'
    np.testing.assert_array_equal(np.asarray(again.close), np.asarray(first.close))

    # Dropping only the in-memory result must reuse SQLite: no new source request,
    # and the ordinary count_file_load increases by one per stored day.
    pool.reset()
    warm = pool.OHLCV(SYMBOL, '1d', '2025-01-01', '2025-01-02')
    assert len(source.requests) == 1, 'a warm read must not refetch'
    assert pool.source_data.count_file_load == 2, 'two stored days are two cache loads'
    np.testing.assert_array_equal(np.asarray(warm.close), np.asarray(first.close))
    pool.source_data.sql_bars_cache.sl3base.close()


# --------------------------------------------------------------------------- group F
# Negative control for the independent oracle itself (no production code involved).

def test_independent_decoder_detects_a_single_byte_mutation(tmp_path):
    db = tmp_path / 'oracle' / 'quotes.db'
    cache = open_cache(db)
    cache.save_day(Instrument('task031src', 'symorc'), Timeframe.t1h, DAY, payload())
    cache.sl3base.close()
    clean = raw_quotes(db)
    expected = {field: np.asarray(payload().data[field]) for field in FIELDS}
    for field in FIELDS:
        np.testing.assert_array_equal(clean[0][field], expected[field])

    mutated_db = tmp_path / 'oracle-mut'
    mutated_db.mkdir()
    shutil.copy(db, mutated_db / 'quotes.db')
    with closing(sqlite3.connect(mutated_db / 'quotes.db')) as connection:
        stored_type, blob = connection.execute(
            'SELECT compression_type, "close" FROM quotes').fetchone()
        raw = bytearray(COMPRESSION_DECOMPRESS[stored_type](blob))
        raw[0] ^= 0x01
        connection.execute('UPDATE quotes SET "close" = ?',
                           (COMPRESSION_COMPRESS[stored_type](bytes(raw)),))
        connection.commit()
    mutated = raw_quotes(mutated_db / 'quotes.db')
    with pytest.raises(AssertionError):
        np.testing.assert_array_equal(mutated[0]['close'], expected['close'])
    # The untouched fields of the mutated copy still match: the control is field-local.
    np.testing.assert_array_equal(mutated[0]['open'], expected['open'])
