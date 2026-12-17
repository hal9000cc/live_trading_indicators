import json
import logging
import sqlite3 as sql
import numpy as np
from enum import IntEnum
import importlib
import os
from contextlib import contextmanager
from ..indicator_data import OHLCV_day
from ..constants import TIME_TYPE, PRICE_TYPE, VOLUME_TYPE, TIME_UNITS_IN_ONE_SECOND
from ..exceptions import *

from .instrument import Instrument
from .series import legacy_storage_symbol, series_columns
from .sqlite_migrations import DATABASE_VERSION, DATABASE_REVISION, prepare_database, read_config, resolve_series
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
        self._series_ids = {}

        database_folder = os.path.split(self.database_file)[0]
        if database_folder:
            os.makedirs(database_folder, exist_ok=True)

        self.sl3base = sql.connect(self.database_file, isolation_level=None)
        try:
            prepare_database(self.sl3base)
            self.sl3base.execute('PRAGMA foreign_keys = ON')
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

    def _series_id(self, instrument, timeframe, *, create=False):
        key = instrument, timeframe
        series_id = self._series_ids.get(key)
        if series_id is None:
            series_id = resolve_series(self.sl3base, series_columns(*key), create=create)
            if series_id is not None and not self.sl3base.in_transaction:
                self._series_ids[key] = series_id
        return series_id

    @contextmanager
    def _write(self):
        if self.sl3base.in_transaction:
            yield
        else:
            self.sl3base.execute('BEGIN IMMEDIATE')
            with self.sl3base:
                yield

    def _archive_keys(self, instrument, timeframe):
        if instrument.series_params:
            return None, None
        folded = self.quote_symbol(instrument.symbol)
        if instrument.market_id is None:
            return (instrument.source, folded, timeframe), None
        exact = (instrument.source, legacy_storage_symbol(instrument), timeframe)
        return exact, (instrument.source, folded, timeframe) if self.owns_legacy_symbol(instrument) else None

    def _day_keys(self, instrument, timeframe, day):
        exact, folded = self._archive_keys(instrument, timeframe)
        neutral = (instrument.source, instrument.symbol, timeframe, day) if folded is not None else None
        return (*exact, day) if exact else None, (*folded, day) if folded else None, neutral

    def _discard_archived_day(self, exact, folded, neutral):
        for key in (exact, folded):
            if key is not None:
                for table in ('quote_origins_legacy', 'quotes_legacy'):
                    self.sl3base.execute(
                        f'DELETE FROM {table} WHERE (source, symbol, timeframe, day) = (?, ?, ?, ?)', key)
        if neutral is not None:
            self.sl3base.execute("""
                DELETE FROM quotes WHERE series_id = (
                    SELECT series_id FROM series WHERE (source, symbol, timeframe) = (?, ?, ?)
                      AND market_id = '' AND series_params = '{}'
                ) AND day = ?
                """, neutral)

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
            'day': self.day_to_int(day_date),
            'compression_type': compression_type.value
        }

        data_is_empty = bar_data.is_empty()
        for data_name in ('time', 'open', 'high', 'low', 'close', 'volume'):
            params[data_name] = b'' if data_is_empty else self.compress_numpy(bar_data.data[data_name], compression_type)

        insert = """
            INSERT INTO quotes(series_id, day, compression_type, time, open, high, low, close, volume)
            VALUES (:series_id, :day, :compression_type, :time, :open, :high, :low, :close, :volume)
            ON CONFLICT(series_id, day) DO UPDATE SET
                compression_type = excluded.compression_type, time = excluded.time, open = excluded.open,
                high = excluded.high, low = excluded.low, close = excluded.close, volume = excluded.volume,
                migrated = 0
            WHERE quotes.migrated <> 0
            """
        mark = source_observed and not data_is_empty
        reconcile = proof is not None and proof.key is not None and proof.witness is not None
        with self._write():
            series_id = self._series_id(instrument, timeframe, create=True)
            params['series_id'] = series_id
            if self.sl3base.execute(insert, params).rowcount:
                self.sl3base.execute('DELETE FROM quote_origins WHERE (series_id, day) = (:series_id, :day)', params)
                if mark:
                    self.sl3base.execute('INSERT INTO quote_origins VALUES (:series_id, :day)', params)
            self._discard_archived_day(*self._day_keys(instrument, timeframe, params['day']))
            if reconcile:
                self._reconcile_history_start(proof, publish=False)
        if not self.sl3base.in_transaction:
            self._series_ids[instrument, timeframe] = series_id

    def read_symbol_alias(self, source, context, alias):
        pairs, _ = self.read_market_alias(source, context, alias)
        return pairs

    def read_market_alias(self, source, context, alias):
        row = self.sl3base.execute(
            'SELECT candidates FROM symbol_aliases WHERE (source, context, alias) = (?, ?, ?)',
            (source, context, alias)).fetchone()
        if row is None:
            return None, False
        candidates = json.loads(row[0])
        if isinstance(candidates, dict):
            return tuple(tuple(pair) for pair in candidates['pairs']), candidates['stock']
        return tuple(tuple(pair) for pair in candidates), False

    def save_symbol_alias(self, source, context, alias, candidates, *, canonical=False, stock=False):
        legacy_market_id = candidates[0][1] if canonical else None
        # Bitget's Spot stock route cannot be reconstructed from its symbol.
        encoded = json.dumps({'pairs': candidates, 'stock': stock} if stock else candidates)
        current = self.sl3base.execute(
            'SELECT candidates, legacy_market_id FROM symbol_aliases WHERE (source, context, alias) = (?, ?, ?)',
            (source, context, alias)).fetchone()
        if current is not None and current[0] == encoded and (current[1] is not None or not canonical):
            return
        with self._write():
            if canonical:
                # Claim the archive once, in the same transaction that discards
                # overlapping old days. A read or deletion can never see the
                # new ownership while a superseded day is still eligible.
                claimed = self.sl3base.execute("""
                    INSERT INTO symbol_aliases (source, context, alias, candidates, legacy_market_id)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT (source, context, alias) DO UPDATE SET
                        candidates = excluded.candidates, legacy_market_id = excluded.legacy_market_id
                    WHERE symbol_aliases.legacy_market_id IS NULL
                    """, (source, context, alias, encoded, legacy_market_id)).rowcount
                if claimed and self.quote_symbol(alias) == alias.lower():
                    self._discard_superseded_days(source, alias, legacy_market_id)
                if claimed:
                    return
            self.sl3base.execute("""
                INSERT INTO symbol_aliases (source, context, alias, candidates) VALUES (?, ?, ?, ?)
                ON CONFLICT (source, context, alias) DO UPDATE SET candidates = excluded.candidates
                WHERE candidates <> excluded.candidates
                """, (source, context, alias, encoded))

    def _discard_superseded_days(self, source, symbol, market_id):
        # Exact days can be current writes or transfers from a 4/r1 market key.
        # A day inherited from a folded name cannot establish supersession.
        exact_days = """
            SELECT s.timeframe, q.day FROM series s JOIN quotes q USING (series_id)
            WHERE (s.source, s.symbol, s.market_id) = (:source, :symbol, :market_id)
              AND s.series_params = '{}' AND q.migrated IN (0, 1)
        """
        params = dict(source=source, symbol=symbol, market_id=market_id, folded=self.quote_symbol(symbol))
        for table in ('quote_origins_legacy', 'quotes_legacy'):
            self.sl3base.execute(f"""
                DELETE FROM {table} WHERE (source, symbol, timeframe, day) IN (
                    SELECT :source, :folded, timeframe, day FROM ({exact_days})
                )
                """, params)
        self.sl3base.execute(f"""
            DELETE FROM quotes WHERE (series_id, day) IN (
                SELECT n.series_id, d.day FROM ({exact_days}) d
                JOIN series n ON n.timeframe = d.timeframe
                WHERE (n.source, n.symbol, n.market_id, n.series_params) = (:source, :symbol, '', '{{}}')
            )
            """, params)

    def owns_legacy_symbol(self, instrument):
        symbol = instrument.symbol
        if self.quote_symbol(symbol) != symbol.lower():
            return False
        row = self.sl3base.execute(
            "SELECT legacy_market_id FROM symbol_aliases WHERE (source, context, alias) = (?, '', ?)",
            (instrument.source, symbol)).fetchone()
        return row == (instrument.market_id,)

    def read_history_start(self, key):
        return self.sl3base.execute('SELECT first_time, checked_at FROM history_start WHERE series_id = ?',
                                    (self._series_id(*key),)).fetchone()

    def reconcile_history_start(self, proof, *, publish):
        with self._write():
            self._reconcile_history_start(proof, publish=publish)

    def _reconcile_history_start(self, proof, *, publish):
        key = proof.key
        candidate, delete = proof.changes(self.read_history_start(key), publish=publish)
        if candidate is not None:
            self.sl3base.execute("""
                INSERT INTO history_start (series_id, first_time, checked_at)
                VALUES (?, ?, ?)
                ON CONFLICT (series_id) DO UPDATE
                SET first_time = excluded.first_time, checked_at = excluded.checked_at
                """, (self._series_id(*key, create=True), candidate, as_milliseconds(proof.observed_at)))
        elif delete:
            self.sl3base.execute('DELETE FROM history_start WHERE series_id = ?', (self._series_id(*key),))

    def earlier_observation(self, key, first, cutoff):
        return self.first_observation(key, None, min(first - np.timedelta64(1, 'ms'), cutoff))

    def first_observation(self, key, begin, end):
        instrument, timeframe = key
        for date in self.observed_dates(instrument, timeframe, begin, end):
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
        series_id = self._series_id(instrument, timeframe)
        exact, _ = self._archive_keys(instrument, timeframe)
        legacy = exact if instrument.market_id is not None or not self.ccxt_symbols else (None, None, None)
        # If a peer creates the series while moving the only old day, resolve
        # the missing ID in the same SQLite snapshot as both reads.
        if series_id is None:
            identity = ('SELECT series_id FROM series '
                        'WHERE (source, symbol, market_id, timeframe, series_params) = (?, ?, ?, ?, ?)')
            key = series_columns(instrument, timeframe)
        else:
            identity = 'SELECT ?'
            key = (series_id,)
        rows = self.sl3base.execute(f"""
            WITH target(id) AS ({identity})
            SELECT day FROM (
                SELECT day FROM quote_origins JOIN quotes USING (series_id, day)
                WHERE series_id = (SELECT id FROM target) AND migrated <> 2
                UNION ALL
                SELECT old.day FROM quote_origins_legacy old
                JOIN quotes_legacy q USING (source, symbol, timeframe, day)
                WHERE (old.source, old.symbol, old.timeframe) = (?, ?, ?)
                  AND NOT EXISTS (
                      SELECT 1 FROM quotes WHERE (series_id, day) = ((SELECT id FROM target), old.day)
                  )
            )
            WHERE day BETWEEN COALESCE(?, -9223372036854775808) AND ?
            ORDER BY day
            """, (*key, *(legacy or (None, None, None)),
                  None if start is None else self.day_to_int(start), self.day_to_int(end)))
        return (self.day_from_int(day) for day, in rows.fetchall())

    def _current_day(self, series_id, day):
        return self.sl3base.execute("""
            SELECT time, open, high, low, close, volume, compression_type, o.series_id IS NOT NULL, migrated
            FROM quotes LEFT JOIN quote_origins o USING (series_id, day)
            WHERE (quotes.series_id, day) = (?, ?)
            """, (series_id, day)).fetchone()

    def _archived_day(self, instrument, exact, folded, neutral):
        query = """
            SELECT time, open, high, low, close, volume, compression_type, o.source IS NOT NULL, 1
            FROM quotes_legacy LEFT JOIN quote_origins_legacy o USING (source, symbol, timeframe, day)
            WHERE (quotes_legacy.source, symbol, timeframe, day) = (?, ?, ?, ?)
            """
        if exact is not None:
            row = self.sl3base.execute(query, exact).fetchone()
            if row is not None:
                # A canonical name alone from an old CCXT archive does not
                # establish which market produced the candles.
                if self.ccxt_symbols and instrument.market_id is None:
                    return (*row[:-1], 2)
                return row
        if folded is not None:
            row = self.sl3base.execute("""
                SELECT time, open, high, low, close, volume, compression_type, o.series_id IS NOT NULL, 2
                FROM series JOIN quotes USING (series_id)
                LEFT JOIN quote_origins o USING (series_id, day)
                WHERE (source, symbol, timeframe, day) = (?, ?, ?, ?)
                  AND market_id = '' AND series_params = '{}'
                """, neutral).fetchone() or self.sl3base.execute(query, folded).fetchone()
            if row is not None:
                return (*row[:-1], 2)

    def load_day(self, instrument, timeframe, day_date, *, observed=False):
        day = self.day_to_int(day_date)
        series_id = self._series_id(instrument, timeframe)
        day_data = self._current_day(series_id, day)
        if day_data is None:
            keys = self._day_keys(instrument, timeframe, day)
            archived = self._archived_day(instrument, *keys)
            if archived is None:
                # A peer may have transferred the archived row since the first read.
                series_id = self._series_id(instrument, timeframe)
                day_data = self._current_day(series_id, day)
            elif not observed or (archived[-2] and archived[-1] != 2):
                with self._write():
                    series_id = self._series_id(instrument, timeframe)
                    day_data = self._current_day(series_id, day)
                    keys = self._day_keys(instrument, timeframe, day)
                    archived = self._archived_day(instrument, *keys)
                    if archived is not None:
                        if day_data is None:
                            series_id = self._series_id(instrument, timeframe, create=True)
                            self.sl3base.execute("""
                                INSERT INTO quotes(series_id, day, time, open, high, low, close, volume,
                                                   compression_type, migrated)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """, (series_id, day, *archived[:-2], archived[-1]))
                            if archived[-2]:
                                self.sl3base.execute('INSERT INTO quote_origins VALUES (?, ?)', (series_id, day))
                            day_data = archived
                        self._discard_archived_day(*keys)
                if series_id is not None and not self.sl3base.in_transaction:
                    self._series_ids[instrument, timeframe] = series_id

        if day_data is None or (observed and (not day_data[-2] or day_data[-1] == 2)):
            return None

        symbol, source = instrument.symbol, instrument.source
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
