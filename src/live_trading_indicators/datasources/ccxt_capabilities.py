"""Declared per-market CCXT candle capabilities used by the global bounds search.

Each entry describes how one exchange market behaves at the public CCXT
boundary. The table is a maintained declaration, verified offline with
``tools/testing/check_ccxt_capabilities.py`` when CCXT is updated or a release
is prepared; ordinary ``history_bounds`` calls never probe the network to
discover these values, and the SQLite schema does not store them.
"""

from dataclasses import dataclass
from enum import Enum


class SelectionOrder(Enum):
    """Which edge of the requested window a limited page answers before CCXT
    normalizes the row order."""

    FORWARD = 'forward'
    BACKWARD = 'backward'


@dataclass(frozen=True)
class HistoryCapabilities:
    full_range: bool
    order: SelectionOrder


HISTORY_CAPABILITIES = {
    ('binance', 'spot'): HistoryCapabilities(full_range=True, order=SelectionOrder.FORWARD),
    ('bybit', 'spot'): HistoryCapabilities(full_range=True, order=SelectionOrder.BACKWARD),
}
