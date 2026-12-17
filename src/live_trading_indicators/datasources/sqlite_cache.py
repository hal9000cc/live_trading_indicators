import json
import logging
import sqlite3 as sql
import numpy as np
from enum import IntEnum
import importlib
import os
from contextlib import closing
from ..indicator_data import OHLCV_day
from ..constants import TIME_TYPE, PRICE_TYPE, VOLUME_TYPE, TIME_UNITS_IN_ONE_SECOND
from ..exceptions import *

from .instrument import Instrument
from .sqlite_migrations import DATABASE_VERSION, DATABASE_REVISION, prepare_database, read_config
from .history_bounds import as_milliseconds
from .online_source import strict_times


class CompressionType(IntEnum):
    no = 0
    gzip = 1
    bz2 = 2
    lz4 = 3
    auto = 4

    @staticmethod
    def cast(str_type):
        return getattr(__class__, str_type)


class Sqlite3Cache:

    def __init__(self, config):

        self.database_file = config['quotation_database']
        self.compression_type = CompressionType.cast(config['compression_type'])
        self.compression_modules = dict()
        self.exact_symbols = False
        self.ccxt_symbols = False

        database_folder = os.path.split(self.database_file)[0]
        if database_folder:
            os.makedirs(database_folder, exist_ok=True)

        self.sl3base = sql.connect(self.database_file, isolation_level=None)
        try:
            prepare_database(self.sl3base)
            self.database_config = self.get_config()
        except BaseException:
            self.sl3base.close()
            raise

    @staticmethod
    def day_to_int(day_date):
        return int(day_date.astype('datetime64[D]').astype(np.int64))

    @staticmethod
    def day_from_int(day_int):
        return np.datetime64(day_int, 'D')

    def get_config(self):
        return read_config(self.sl3base)

    def quote_symbol(self, symbol):
        # A legacy folded spelling cannot identify a case-sensitive series.
        if self.exact_symbols or (self.ccxt_symbols and ('/' not in symbol or symbol != symbol.upper())):
            return 'X:' + symbol
        return symbol.lower()

    def _storage_symbol(self, instrument):
        if instrument.market_id is None:
            return self.quote_symbol(instrument.symbol)
        # Released quote keys are folded text. The reserved uppercase prefix
        # and JSON pair preserve both exact strings without rewriting old rows.
        return 'M:' + json.dumps((instrument.symbol, instrument.market_id), separators=(',', ':'))

    def _columns(self, instrument, timeframe):
        assert not instrument.series_params
        return instrument.source, self._storage_symbol(instrument), timeframe

    def get_compression_module(self, compression_type):

        compression_module = self.compression_modules.get(compression_type)
        if compression_module is not None:
            return compression_module

        if compression_type == CompressionType.gzip:
            return importlib.import_module('zlib')
        elif compression_type == CompressionType.bz2:
            return importlib.import_module('bz2')
        elif compression_type == CompressionType.lz4:
            return importlib.import_module('lz4.frame')
        else:
            raise NotImplementedError(f'Unknown compression type: {compression_type}')

    def compress_numpy(self, array, compression_type):

        if compression_type == CompressionType.no:
            return array.tobytes()

        compression_module = self.get_compression_module(compression_type)
        return compression_module.compress(array.tobytes())

    def decompress_numpy(self, array_compressed_bytes, dtype, compression_type):

        if compression_type == CompressionType.no:
            array_bytes = array_compressed_bytes
        else:
            compression_module = self.get_compression_module(compression_type)
            array_bytes = compression_module.decompress(array_compressed_bytes)

        return np.frombuffer(array_bytes, dtype=dtype)

    def save_day(self, instrument, timeframe, day_date, bar_data, *, source_observed=False, proof=None):
        assert isinstance(bar_data, OHLCV_day)

        source, storage_symbol, timeframe = self._columns(instrument, timeframe)
        logging.debug(f'saving to sql {instrument} {timeframe} {day_date}')

        if self.compression_type == CompressionType.auto:
            if timeframe.value <= 1 * TIME_UNITS_IN_ONE_SECOND:
                compression_type = CompressionType.lz4
            elif timeframe.value <= 5 * 60 *  TIME_UNITS_IN_ONE_SECOND:
                compression_type = CompressionType.gzip
            else:
                compression_type = CompressionType.bz2
        else:
            compression_type = self.compression_type

        params = {
            'source': source,
            'symbol': storage_symbol,
            'timeframe': timeframe,
            'day': self.day_to_int(day_date),
            'compression_type': compression_type.value
        }

        data_is_empty = bar_data.is_empty()
        for data_name in ('time', 'open', 'high', 'low', 'close', 'volume'):
            params[data_name] = b'' if data_is_empty else self.compress_numpy(bar_data.data[data_name], compression_type)

        cursor = self.sl3base.cursor()

        insert = """
            INSERT INTO quotes(source, symbol, timeframe, day, compression_type, time, open, high, low, close, volume)
            VALUES (:source, :symbol, :timeframe, :day, :compression_type, :time, :open, :high, :low, :close, :volume)
            ON CONFLICT(source, symbol, timeframe, day) DO NOTHING
            """
        mark = source_observed and not data_is_empty
        reconcile = proof is not None and proof.key is not None and proof.witness is not None
        if not mark and not reconcile:
            cursor.execute(insert, params)
            return

        # A conflicting insert leaves the winning quote's provenance intact.
        self.sl3base.execute('BEGIN')
        with self.sl3base:
            if cursor.execute(insert, params).rowcount and mark:
                cursor.execute("""
                    INSERT INTO quote_origins (source, symbol, timeframe, day)
                    VALUES (:source, :symbol, :timeframe, :day)
                    """, params)
            if reconcile:
                self._reconcile_history_start(proof, publish=False)

    def read_symbol_alias(self, source, context, alias):
        row = self.sl3base.execute(
            'SELECT candidates FROM symbol_aliases WHERE (source, context, alias) = (?, ?, ?)',
            (source, context, alias)).fetchone()
        return None if row is None else tuple(tuple(pair) for pair in json.loads(row[0]))

    def save_symbol_alias(self, source, context, alias, candidates, *, canonical=False):
        legacy_market_id = candidates[0][1] if canonical else None
        encoded = json.dumps(candidates)
        current = self.sl3base.execute(
            'SELECT candidates, legacy_market_id FROM symbol_aliases WHERE (source, context, alias) = (?, ?, ?)',
            (source, context, alias)).fetchone()
        if current is not None and current[0] == encoded and (current[1] is not None or not canonical):
            return
        self.sl3base.execute("""
            INSERT INTO symbol_aliases (source, context, alias, candidates, legacy_market_id) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (source, context, alias) DO UPDATE SET
                candidates = excluded.candidates,
                legacy_market_id = COALESCE(symbol_aliases.legacy_market_id, excluded.legacy_market_id)
            WHERE candidates <> excluded.candidates OR (symbol_aliases.legacy_market_id IS NULL
                                                       AND excluded.legacy_market_id IS NOT NULL)
            """, (source, context, alias, encoded, legacy_market_id))

    def owns_legacy_symbol(self, instrument):
        symbol = instrument.symbol
        if self.quote_symbol(symbol) != symbol.lower():
            return False
        row = self.sl3base.execute(
            "SELECT legacy_market_id FROM symbol_aliases WHERE (source, context, alias) = (?, '', ?)",
            (instrument.source, symbol)).fetchone()
        return row == (instrument.market_id,)

    def read_history_start(self, key):
        return self.sl3base.execute(
            """SELECT first_time, checked_at FROM history_start
               WHERE (source, symbol, timeframe) = (?, ?, ?)""", self._columns(*key)).fetchone()

    def reconcile_history_start(self, proof, *, publish):
        self.sl3base.execute('BEGIN IMMEDIATE')
        with self.sl3base:
            self._reconcile_history_start(proof, publish=publish)

    def _reconcile_history_start(self, proof, *, publish):
        key = proof.key
        candidate, delete = proof.changes(self.read_history_start(key), publish=publish)
        if candidate is not None:
            self.sl3base.execute("""
                INSERT INTO history_start (source, symbol, timeframe, first_time, checked_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (source, symbol, timeframe) DO UPDATE
                SET first_time = excluded.first_time, checked_at = excluded.checked_at
                """, (*self._columns(*key), candidate, as_milliseconds(proof.observed_at)))
        elif delete:
            self.sl3base.execute("""
                DELETE FROM history_start WHERE (source, symbol, timeframe) = (?, ?, ?)
                """, self._columns(*key))

    def earlier_observation(self, key, first, cutoff):
        return self.first_observation(key, None, min(first - np.timedelta64(1, 'ms'), cutoff))

    def first_observation(self, key, begin, end):
        instrument, timeframe = key
        with closing(self.observed_dates(instrument, timeframe, begin, end)) as dates:
            for date in dates:
                labels = self.observed_times(instrument, timeframe, date)
                index = 0 if begin is None else np.searchsorted(labels, begin)
                if index < len(labels) and labels[index] <= end:
                    return labels[index]

    def observed_times(self, instrument, timeframe, date):
        day = self.load_day(instrument, timeframe, date, observed=True)
        if day is None:
            return np.empty(0, dtype=TIME_TYPE)
        return strict_times(timeframe, day.time, day.open, day.high, day.low, day.close, day.volume)

    def observed_dates(self, instrument, timeframe, start, end):
        rows = self.sl3base.execute("""
            SELECT day FROM quote_origins
            WHERE (source, symbol, timeframe) = (?, ?, ?)
              AND day BETWEEN COALESCE(?, -9223372036854775808) AND ?
            ORDER BY day
            """, (*self._columns(instrument, timeframe), None if start is None else self.day_to_int(start),
                  self.day_to_int(end)))
        return (self.day_from_int(day) for day, in rows)

    def load_day(self, instrument, timeframe, day_date, *, observed=False, legacy=False):
        source, storage_symbol, timeframe = self._columns(instrument, timeframe)
        symbol = instrument.symbol

        params = {
            'source': source,
            'symbol': storage_symbol,
            'timeframe': timeframe,
            'day': self.day_to_int(day_date)
        }

        cursor = self.sl3base.cursor()
        origin = """
            AND EXISTS (SELECT 1 FROM quote_origins
                        WHERE (source, symbol, timeframe, day) = (:source, :symbol, :timeframe, :day))
            """ if observed else ''
        query_result = cursor.execute("""
            SELECT
                time, open, high, low, close, volume, compression_type
            FROM
                quotes
            WHERE
                source = :source AND symbol = :symbol AND timeframe = :timeframe AND day = :day
        """ + origin, params)

        day_data = query_result.fetchone()
        if day_data is None:
            if legacy and instrument.market_id is not None:
                return self.load_day(Instrument(source, symbol), timeframe, day_date)
            return None

        if len(day_data[0]) == 0:
            return OHLCV_day.empty_day(symbol, timeframe, source, day_date, False)

        compression_type = CompressionType(day_data[6])

        day_data_decompress = {
            'symbol': symbol,
            'timeframe': timeframe,
            'source': source,
            'is_incomplete_day': False
        }

        blob_types = [TIME_TYPE] + [PRICE_TYPE] * 4 + [VOLUME_TYPE]
        for i_blob, blob_name in enumerate(('time', 'open', 'high', 'low', 'close', 'volume')):
            blob_type = blob_types[i_blob]
            day_data_decompress[blob_name] = self.decompress_numpy(day_data[i_blob], blob_type, compression_type)

        return OHLCV_day(day_data_decompress)
