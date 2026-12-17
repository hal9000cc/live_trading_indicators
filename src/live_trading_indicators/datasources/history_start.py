"""Proofs of a native series' first opening."""

from contextvars import ContextVar
from hashlib import sha256
import json
import logging

import numpy as np

from ..constants import TIME_TYPE_UNIT
from ..exceptions import LTIExceptionBadParameterValue
from .history_bounds import EMPTY, UNKNOWN, as_milliseconds, known
from ..history_bounds import HistoryBounds


active_history_start = ContextVar('active_history_start', default=None)


def current_history_start(adapter, symbol, timeframe, observed_at):
    scope = active_history_start.get()
    if scope is not None and scope[:3] == (adapter, symbol, timeframe):
        return scope[3]
    return HistoryStart(None, None, observed_at)


def binance_history_symbol(symbol):
    # The direct adapter routes by the whole lowercased symbol, including um/ or cm/.
    return symbol.lower() if symbol.isascii() else None


def quote_parameters_are_ambiguous(source, exchange_params, *, builtin):
    params = exchange_params or {}
    if builtin and source == 'binance':
        return False
    return bool(params) and (not builtin or not source.startswith('ccxt.'))


def ccxt_unified_symbol(symbol):
    # Unified pairs carry a slash; derivatives also carry settlement and expiry.
    return isinstance(symbol, str) and '/' in symbol


def alias_market_context(params, options=(), *, source=None):
    names = ('type', 'subType', 'category', 'marketType', 'contractType', 'productType',
             'defaultType', 'defaultSubType', 'settle', 'defaultSettle', 'uta')
    if source in ('ccxt.kucoin', 'ccxt.kucoinfutures'):
        names = tuple(key for key in names if key != 'uta')
    if source == 'ccxt.bitget':
        # These fields select the candle product after the catalogue resolves the market.
        names = tuple(key for key in names if key not in ('category', 'productType'))
    selectors = [(key, params[key]) for key in names if key in params]
    if not selectors and not options:
        return ''
    # Store only an identity digest, never the caller's selector values.
    encoded = json.dumps([selectors, options], separators=(',', ':'), default=repr).encode()
    return sha256(encoded).hexdigest()


def alias_market(alias, candidates, *, bounds=False):
    if candidates is None:
        return None
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        symbols = ', '.join(dict.fromkeys(symbol for symbol, _ in candidates))
        message = f'Ambiguous market {alias!r}. Use a canonical symbol: {symbols}'
        if bounds:
            logging.warning(message)
        else:
            raise LTIExceptionBadParameterValue(message)
    return None


class HistoryStart:
    def __init__(self, cache, key, observed_at, refresh=False):
        self.cache = cache
        self.key = key
        self.observed_at = observed_at
        self.refresh = refresh
        self.entry = cache.read_history_start(key) if key is not None else None
        self.candidate = None
        self.witness = None
        self.relied_on = None

    def bind(self, key):
        if self.key is None and key is not None:
            self.key = key
            self.entry = self.cache.read_history_start(key)
            self.check(invalidate=False)
        return self.key == key

    def witness_page(self, timeframe, first):
        if self.key is None or timeframe == self.key[1]:
            self.observe(first)

    def use(self, first):
        if self.relied_on is None or self.relied_on < first:
            self.relied_on = first

    @property
    def contradicted(self):
        return (self.relied_on is not None and self.witness is not None
                and self.witness < self.relied_on)

    @property
    def first(self):
        if self.candidate is not None:
            return self.candidate
        if self.entry is not None and not self.refresh:
            first = np.datetime64(self.entry[0], TIME_TYPE_UNIT)
            if self.witness is None or self.witness >= first:
                return first

    def confirm(self, first):
        if self.witness is None or first <= self.witness:
            self.candidate = first

    def observe(self, first):
        if first > self.observed_at:
            return
        if self.witness is None or first < self.witness:
            self.witness = first
        if self.candidate is not None and first < self.candidate:
            self.candidate = None

    def check(self, *day_sets, retained=(), invalidate=True):
        if self.key is None:
            return
        for labels in retained:
            if len(labels):
                self.observe(labels[0])
        for days in day_sets:
            for day in days:
                labels = () if day is None else vars(day).get('source_labels', ())
                if len(labels):
                    self.observe(labels[0])

        if self.entry is not None:
            first = np.datetime64(self.entry[0], TIME_TYPE_UNIT)
            self.check_quotes(first)
            if invalidate and self.witness is not None and self.witness < first:
                self.save(publish=False)

    def check_quotes(self, first):
        if first is not None and (self.witness is None or first <= self.witness):
            witness = self.cache.earlier_observation(self.key, first, self.observed_at)
            if witness is not None:
                self.observe(witness)

    def save(self, *, publish=True):
        if self.key is None:
            return
        if self.witness is not None or self.relied_on is not None or self.candidate is not None:
            self.cache.reconcile_history_start(self, publish=publish)

    def changes(self, current, *, publish):
        current_time = None if current is None else np.datetime64(current[0], TIME_TYPE_UNIT)
        floors = [first for first in (current_time, self.candidate, self.relied_on)
                  if first is not None and (self.witness is None or self.witness >= first)]
        if floors:
            self.check_quotes(max(floors))
        contradicted = (current_time is not None and self.witness is not None
                        and self.witness < current_time)
        candidate = self.candidate
        if publish and candidate is not None and candidate <= self.observed_at:
            if current == self.entry or contradicted:
                return as_milliseconds(candidate), False
        # A complete native left proof also contradicts a displaced date when
        # only the subsequent right-edge read failed.
        replaced = (not publish and current is not None and current == self.entry
                    and candidate is not None and candidate <= self.observed_at and candidate != current_time)
        return None, contradicted or replaced


def local_bounds(floor, begin, end, has_bar):
    if floor is not None and end < floor:
        return EMPTY
    first = floor if floor is not None and (begin is None or floor >= begin) else None
    if first is None and begin is not None and has_bar(begin):
        first = begin
    last = end if first == end or has_bar(end) else None
    if first is not None and last is not None:
        return known(first, last)
    if first is not None or last is not None:
        return HistoryBounds('partial', first, last)
    return UNKNOWN
