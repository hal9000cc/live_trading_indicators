"""Small independent wire fixtures, not an implementation of LTI aggregation."""

import json
from urllib.parse import parse_qs, urlsplit

import numpy as np


def row(timestamp):
    return [int(timestamp), 100.0, 104.0, 98.0, 102.0, 7.0]


class Response:
    headers = {'X-MBX-USED-WEIGHT-1M': '1'}

    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def read(self):
        return self.data


class HistoryTransport:
    """Serve fixed candles at the external HTTP/CCXT boundary.

    No LTI time helpers are used to manufacture the input. Calendar fixture
    rows, when requested, are month starts from numpy's calendar arithmetic.
    """

    def __init__(self):
        self.http_calls = []
        self.ccxt_calls = []
        self.empty = False
        self.missing = set()
        self.close_by_exchange = {}

    def candles(self, since, interval, limit, end=None):
        if self.empty:
            return []
        if interval == '1M':
            month = np.datetime64(int(since), 'ms').astype('datetime64[M]')
            stamps = (month + np.arange(limit) * np.timedelta64(1, 'M')).astype('datetime64[ms]').astype('int64')
        else:
            units = {'s': 1000, 'm': 60000, 'h': 3600000, 'd': 86400000,
                     'w': 604800000}
            step = int(interval[:-1]) * units[interval[-1]]
            stamps = int(since) + np.arange(int(limit)) * step
        rows = [row(t) for t in stamps if int(t) not in self.missing
                and (end is None or t <= end)]
        if interval == '1M':
            for candle in rows:
                month = np.datetime64(candle[0], 'ms').astype('datetime64[M]')
                days = int(((month + np.timedelta64(1, 'M')).astype('datetime64[D]')
                            - month.astype('datetime64[D]')).astype('int64'))
                candle[5] = days * 7.0
        return rows

    def urlopen(self, url, timeout=None):
        self.http_calls.append((url, timeout))
        parsed = urlsplit(url)
        if parsed.path.endswith('/exchangeInfo'):
            return Response({'symbols': [{'symbol': symbol} for symbol in
                            ('BTCUSDT', 'ETHUSDT', 'ETCUSDT', 'BTCUSD_PERP')]})
        assert parsed.path.endswith('/klines'), url
        query = parse_qs(parsed.query)
        return Response(self.candles(int(query['startTime'][0]), query['interval'][0],
                                    int(query['limit'][0]), int(query['endTime'][0])))

    def client(self, name):
        transport = self

        class Client:
            timeframes = {'1m': '1m', '5m': '5m', '1h': '1h', '4h': '4h',
                          '1d': '1d', '1M': '1M', 'unsupported': 'unsupported'}

            def fetch_ohlcv(self, symbol, timeframe, since, limit, params=None):
                transport.ccxt_calls.append((name, symbol, timeframe, since, limit, params))
                rows = transport.candles(since, timeframe, limit)
                for candle in rows:
                    candle[4] = transport.close_by_exchange.get(name, 102.0)
                return rows

        return Client


def install_history(monkeypatch):
    import urllib.request
    import ccxt

    transport = HistoryTransport()
    monkeypatch.setattr(urllib.request, 'urlopen', transport.urlopen)
    for name in ('binance', 'binanceusdm', 'binancecoinm', 'bybit', 'bitget'):
        monkeypatch.setattr(ccxt, name, transport.client(name))
    return transport
