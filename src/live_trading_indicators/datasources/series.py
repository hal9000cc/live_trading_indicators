"""SQLite encoding for the immutable instrument and its native timeframe."""

import json

from .instrument import Instrument


def series_columns(instrument, timeframe):
    return (instrument.source, instrument.symbol, instrument.market_id or '', timeframe,
            json.dumps(dict(instrument.series_params), sort_keys=True, separators=(',', ':'), allow_nan=False))


def legacy_storage_symbol(instrument):
    return 'M:' + json.dumps((instrument.symbol, instrument.market_id), separators=(',', ':'))


def decode_legacy_symbol(source, symbol):
    if symbol.startswith('M:'):
        return Instrument(source, *json.loads(symbol[2:]))
    if symbol.startswith('X:'):
        return Instrument(source, symbol[2:])
    return Instrument(source, symbol)
