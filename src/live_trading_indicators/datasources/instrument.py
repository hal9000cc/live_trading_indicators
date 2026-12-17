"""Identity of a quote instrument, independent of candle period and request spelling."""

from contextvars import ContextVar
from dataclasses import dataclass


UNVERIFIED_SERIES = ('unverified',)


@dataclass(frozen=True, slots=True)
class Instrument:
    source: str
    symbol: str
    market_id: str | None = None
    series_params: tuple = ()


active_market_read = ContextVar('ohlcv_market_read', default=None)


class MarketRead:
    """Keep the caller's CCXT spelling at the adapter boundary."""

    def __init__(self, source_data, original, instrument, *, market=None, pending=False, catalogue_error=None):
        self.source_data = source_data
        self.original = original
        self.argument = original
        self.instrument = instrument
        self.market = market
        self.instruments_by_period = {}
        self.cacheable = True
        self.pending = pending
        self.catalogue_failures = 0
        self.catalogue_error = catalogue_error

    @property
    def symbol(self):
        if self.instrument is None or self.instrument.market_id is None:
            return self.original
        return self.instrument.symbol

    def matches(self, source_data, symbol):
        return self.source_data is source_data and symbol in (self.original, self.symbol)
