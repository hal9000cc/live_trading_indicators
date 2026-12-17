"""Atomic quotation database creation and upgrades."""

import re
import sqlite3

from ..exceptions import LTIException


DATABASE_VERSION = 4
DATABASE_REVISION = 1

_CREATE_CONFIG = "CREATE TABLE config (name TEXT NOT NULL, value)"
_CREATE_QUOTES = """
CREATE TABLE quotes (
    source TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe INTEGER NOT NULL,
    day INTEGER NOT NULL,
    compression_type INT,
    time BLOB,
    open BLOB,
    high BLOB,
    low BLOB,
    close BLOB,
    volume BLOB,
    PRIMARY KEY(source, symbol, timeframe, day));
"""
_CREATE_HISTORY_START = """
CREATE TABLE history_start (
    source TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe INTEGER NOT NULL,
    first_time INTEGER NOT NULL,
    checked_at INTEGER NOT NULL,
    PRIMARY KEY (source, symbol, timeframe)
);
"""
_CREATE_QUOTE_ORIGINS = """
CREATE TABLE quote_origins (
    source TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe INTEGER NOT NULL,
    day INTEGER NOT NULL,
    PRIMARY KEY (source, symbol, timeframe, day)
) WITHOUT ROWID;
"""
_CREATE_SYMBOL_ALIASES = """
CREATE TABLE symbol_aliases (
    source TEXT NOT NULL,
    context TEXT NOT NULL,
    alias TEXT NOT NULL,
    candidates TEXT NOT NULL,
    legacy_market_id TEXT,
    PRIMARY KEY (source, context, alias)
) WITHOUT ROWID;
"""
_HISTORICAL_QUOTES = """
CREATE TABLE quotes (
    source TEXT,
    symbol TEXT,
    timeframe INT,
    day INT,
    compression_type INT,
    time BLOB,
    open BLOB,
    high BLOB,
    low BLOB,
    close BLOB,
    volume BLOB,
    PRIMARY KEY (source, symbol, timeframe, day)
) WITHOUT ROWID;
"""

# The released 1 -> 2 and 2 -> 3 transformations, under the common transaction.
# Run their data changes without the old per-step commits and VACUUM.
_V1_TO_V2 = """
CREATE TABLE quotes_new (
    source TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe INTEGER NOT NULL,
    day INTEGER NOT NULL,
    compression_type INT,
    time BLOB,
    open BLOB,
    high BLOB,
    low BLOB,
    close BLOB,
    volume BLOB,
    PRIMARY KEY(source, symbol, timeframe, day)
);

INSERT INTO quotes_new (source, symbol, timeframe, day, compression_type, time, open, high, low, close, volume)
SELECT source, symbol, timeframe, day, compression_type, time, open, high, low, close, volume
FROM quotes;

DROP TABLE quotes;
ALTER TABLE quotes_new RENAME TO quotes;

CREATE TABLE config (
    name TEXT NOT NULL,
    value);
"""
_V2_TO_V3 = """
CREATE TEMPORARY TABLE bad_names
AS
SELECT source, symbol, timeframe, day
FROM quotes
WHERE
    symbol <> lower(symbol);

INSERT INTO quotes(source, symbol, timeframe, day, compression_type, time, open, high, low, close, volume)
SELECT q.source, lower(q.symbol), q.timeframe, q.day, q.compression_type,
       q.time, q.open, q.high, q.low, q.close, q.volume
FROM
    bad_names bn
    JOIN quotes q ON q.source = bn.source AND q.symbol = bn.symbol
        AND q.timeframe = bn.timeframe AND q.day = bn.day
ON CONFLICT DO NOTHING;

DELETE FROM quotes
WHERE ROWID IN (
    SELECT q.ROWID
    FROM
        quotes q JOIN bad_names bn ON q.source = bn.source AND q.symbol = bn.symbol
            AND q.timeframe = bn.timeframe AND q.day = bn.day
);

DROP TABLE bad_names;
"""


def read_config(connection):
    config = {}
    for name, value in connection.execute('SELECT name, value FROM config'):
        if name not in ('version', 'revision') or name in config:
            raise LTIException('Unsupported quotation database format: unknown or duplicate config entry')
        config[name] = value
    return config


def _ddl_tokens(sql):
    # SQLite quotes the table name when the released v1 migration renames it.
    sql = re.sub(r'^CREATE\s+TABLE\s+"quotes"(?=\s|\()', 'CREATE TABLE quotes', sql.strip(), flags=re.IGNORECASE)
    return re.findall(r'[^\s(),]+|[(),]', sql.rstrip(';').lower())


def _match_schema(schema, *definitions):
    expected = {_ddl_tokens(sql)[2]: _ddl_tokens(sql) for sql in definitions}
    if schema != expected:
        raise LTIException('Unsupported quotation database format: unrecognized schema')


def _number(value):
    if type(value) is int or (isinstance(value, str) and value.isascii() and value.isdecimal()):
        return int(value)
    raise ValueError


def _format(connection):
    if any(connection.execute(f'PRAGMA {name}').fetchone()[0] for name in ('application_id', 'user_version')):
        raise LTIException('Unsupported quotation database format: unrecognized SQLite header metadata')

    schema = {}
    for kind, name, sql in connection.execute('SELECT type, name, sql FROM main.sqlite_master WHERE sql IS NOT NULL'):
        if kind != 'table':
            raise LTIException('Unsupported quotation database format: unrecognized schema object')
        schema[name] = _ddl_tokens(sql)
    if not schema:
        if connection.execute('PRAGMA page_count').fetchone()[0] > 1:
            raise LTIException('Unsupported quotation database format: unrecognized empty schema')
        return None
    if 'config' not in schema:
        _match_schema(schema, _HISTORICAL_QUOTES)
        return 1, 0
    if schema['config'] != _ddl_tokens(_CREATE_CONFIG):
        raise LTIException('Unsupported quotation database format: unrecognized config schema')

    config = read_config(connection)
    try:
        version = _number(config['version'])
        revision = _number(config.get('revision', 0))
    except (ValueError, KeyError):
        raise LTIException('Unsupported quotation database format: invalid version or revision') from None
    if (version, revision) == (DATABASE_VERSION, DATABASE_REVISION):
        _match_schema(schema, _CREATE_CONFIG, _CREATE_QUOTES, _CREATE_HISTORY_START, _CREATE_QUOTE_ORIGINS,
                      _CREATE_SYMBOL_ALIASES)
    elif (version, revision) in ((2, 0), (3, 0)):
        _match_schema(schema, _CREATE_CONFIG, _CREATE_QUOTES)
    else:
        raise LTIException(f'Unsupported version of the database: {version}, revision {revision}. '
                           'Update the live_trading_indicators library.')
    return version, revision


def _execute(connection, statements):
    # executescript would implicitly commit the write transaction.
    statement = ''
    for line in statements.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            connection.execute(statement)
            statement = ''
    assert not statement.strip()


def prepare_database(connection):
    target = DATABASE_VERSION, DATABASE_REVISION
    # Read the schema and its format metadata from the same SQLite snapshot.
    connection.execute('BEGIN')
    try:
        current = _format(connection)
    finally:
        connection.rollback()
    if current == target:
        return

    connection.execute('BEGIN IMMEDIATE')
    try:
        current = _format(connection)
        if current == target:
            connection.commit()
            return
        if current is None:
            connection.execute(_CREATE_CONFIG)
            connection.execute(_CREATE_QUOTES)
        else:
            if current == (1, 0):
                _execute(connection, _V1_TO_V2)
            if current[0] <= 2:
                _execute(connection, _V2_TO_V3)
        connection.execute(_CREATE_HISTORY_START)
        connection.execute(_CREATE_QUOTE_ORIGINS)
        connection.execute(_CREATE_SYMBOL_ALIASES)
        connection.execute("DELETE FROM config WHERE name IN ('version', 'revision')")
        connection.executemany('INSERT INTO config(name, value) VALUES (?, ?)',
                               zip(('version', 'revision'), map(str, target)))
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
