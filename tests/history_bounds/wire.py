from dataclasses import dataclass, field
from typing import Optional

import numpy as np


def ms(label):
    return int(np.datetime64(label, 'ms').astype(np.int64))


def candle(label, volume=7):
    return [ms(label), 100, 104, 98, 102, volume]


@dataclass(frozen=True)
class Query:
    market: str
    symbol: str
    timeframe: str
    start: Optional[int]
    end: Optional[int]
    limit: int
    series: str = 'trade'


@dataclass
class MarketTape:
    rows: dict = field(default_factory=dict)
    queries: list = field(default_factory=list)
    metadata_queries: list = field(default_factory=list)
    transport_attempts: list = field(default_factory=list)
    response_override: object = None

    def page(self, query, reverse=False):
        self.queries.append(query)
        assert len(self.queries) <= 128, 'fixture wire request ceiling exceeded'
        rows = sorted(self.rows.get(
            (query.market, query.symbol, query.timeframe, query.series), []
        ), key=lambda row: row[0])
        if self.response_override is not None:
            override = self.response_override(query, rows)
            if override is not None:
                return override
        filtered = [
            row for row in rows
            if (query.start is None or query.start <= row[0])
            and (query.end is None or row[0] <= query.end)
        ]
        if reverse:
            return filtered[::-1][:query.limit]
        if query.start is None:
            return filtered[-query.limit:]
        return filtered[:query.limit]

    def put(self, market, symbol, timeframe, rows, series='trade'):
        self.rows[market, symbol, timeframe, series] = rows
