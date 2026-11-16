"""Local inputs and HTTP response boundary; LTI validation stays real."""
import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import numpy as np
import pytest

from .inputs import frame


@pytest.fixture
def local_frame():
    return frame(96)


@pytest.fixture
def binance_http(monkeypatch):
    """Six fixed days, three markets; never calls a real transport.

    Klines are input quotes, not indicator expectations. Unknown instruments
    receive HTTP 400, so Binance's real error/metadata validation must run.
    """
    state = SimpleNamespace(calls=[], empty=False, zero_at=None)
    markets = {
        'api.binance.com': {'ETHUSDT', 'ETCUSDT', 'BTCUSDT'},
        'fapi.binance.com': {'ETHUSDT', 'ETCUSDT', 'BTCUSDT'},
        'dapi.binance.com': {'ETHUSD_PERP'},
    }
    start = int(np.datetime64('2022-07-01', 'ms').astype(np.int64))
    stop = int(np.datetime64('2022-07-07', 'ms').astype(np.int64))

    def urlopen(url, timeout=None):
        state.calls.append(url)
        parsed = urlparse(url)
        assert parsed.hostname in markets, url
        known = markets[parsed.hostname]
        if parsed.path.endswith('/exchangeInfo'):
            payload = {'symbols': [{'symbol': symbol} for symbol in sorted(known)]}
        else:
            assert parsed.path.endswith('/klines'), url
            query = parse_qs(parsed.query)
            symbol = query['symbol'][0]
            if symbol not in known:
                raise HTTPError(url, 400, 'Invalid symbol', {}, io.BytesIO(b''))
            tf = query['interval'][0]
            unit_ms = {'s': 1000, 'm': 60000, 'h': 3600000, 'd': 86400000}
            step = int(tf[:-1]) * unit_ms[tf[-1]]
            begin, end = int(query['startTime'][0]), int(query['endTime'][0])
            limit = int(query['limit'][0])
            payload = []
            if not state.empty:
                for timestamp in range(max(begin, start), min(end + 1, stop), step):
                    i = (timestamp - start) // step
                    opening = 100.0 + i % 16
                    closing = opening + (0.5 if i % 2 else -0.5)
                    high, low = max(opening, closing) + 2, min(opening, closing) - 2
                    volume = 10.0 + i % 7
                    if state.zero_at == i:
                        opening = high = low = closing = volume = 0.0
                    payload.append([timestamp, str(opening), str(high), str(low), str(closing), str(volume)])
                    if len(payload) == limit:
                        break
        response = io.BytesIO(json.dumps(payload).encode())
        response.headers = {'X-MBX-USED-WEIGHT-1M': '1'}
        return response

    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    return state
