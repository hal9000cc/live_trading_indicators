"""TASK-019 real public-market probes using the TASK-006 network opt-in."""

import logging
import math
import os
from pathlib import Path
import shlex
from time import monotonic
from urllib.parse import parse_qs, urlparse

import pytest

from test_smoke import record_provenance


# Register the selection hook with pytest, including embedded pytest.main().
# The unqualified directory report remains TASK-006's eight legacy cases;
# selecting this file or a marker expression includes the bounds probes.
pytest_plugins = [__name__]
pytestmark = pytest.mark.network


def pytest_pycollect_makeitem(collector, name, obj):
    config = collector.config
    explicit = any(Path(str(arg).split('::', 1)[0]).name == 'test_history_bounds.py'
                   for arg in config.args)
    # Detect an explicitly supplied selector, excluding pyproject's default
    # "not benchmark". Pytest owns expression parsing (including parentheses).
    selection_args = (*config.invocation_params.args,
                      *shlex.split(os.environ.get('PYTEST_ADDOPTS', '')))
    marker_selected = any(str(arg).startswith(('-m', '--markexpr')) for arg in selection_args)
    keyword_selected = 'history_bounds' in config.option.keyword
    if explicit or marker_selected or keyword_selected:
        return
    if collector.path == Path(__file__) and name.startswith('test_'):
        return []

PATHS = [
    ('binance_spot', 'binance', 'btcusdt'),
    ('ccxt_binance', 'ccxt.binance', 'BTC/USDT'),
    ('ccxt_bybit', 'ccxt.bybit', 'BTC/USDT'),
]
OBSERVED_UTC = '2024-03-01T12:30:00'
FEBRUARY_FIRST = '2024-02-01T00:00'
FEBRUARY_LAST = '2024-02-29T23:00'
BINANCE_FIRST = '2017-08-17T04:00'
GLOBAL_LAST = '2024-03-01T11:00'


@pytest.fixture
def run_probe(monkeypatch, request):
    """Count actual wire requests including market discovery, and bound elapsed time."""
    import urllib.request

    import ccxt
    import numpy as np

    import live_trading_indicators as lti
    import live_trading_indicators.indicators_set as indicator_module
    from live_trading_indicators.constants import TIME_TYPE_UNIT

    timeout_seconds = 8
    # February validates connectivity and both labels before the separate
    # invocation containing the longer global controls.
    smoke = 'february' in request.node.name
    request_limit, deadline_seconds = (12, 45) if smoke else (64, 100)
    started = monotonic()
    calls = []
    observations = []
    original_urlopen = urllib.request.urlopen
    original_fetch = ccxt.Exchange.fetch

    def record(url):
        parsed = urlparse(url)
        assert parsed.scheme == 'https'
        remaining = deadline_seconds - (monotonic() - started)
        if len(calls) == request_limit or remaining <= 0:
            pytest.fail(f'Wire budget exceeded ({len(calls)}/{request_limit}, '
                        f'{deadline_seconds}s elapsed ceiling)')
        calls.append((parsed.hostname, parsed.path, parse_qs(parsed.query)))
        return min(timeout_seconds, remaining)

    def urlopen(url, data=None, timeout=None, *, context=None):
        address = url.full_url if isinstance(url, urllib.request.Request) else url
        timeout = record(address)
        return original_urlopen(url, data, timeout, context=context)

    def fetch(exchange, url, *args, **kwargs):
        timeout = record(url)
        previous = exchange.timeout
        exchange.timeout = math.ceil(timeout * 1000)
        try:
            return original_fetch(exchange, url, *args, **kwargs)
        finally:
            exchange.timeout = previous

    def observed():
        observations.append(OBSERVED_UTC)
        return np.datetime64(OBSERVED_UTC, TIME_TYPE_UNIT)

    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(ccxt.Exchange, 'fetch', fetch)
    monkeypatch.setattr(indicator_module, '_history_bounds_now', observed)

    def probe(source_id, source, symbol, begin=None, end=None, log_handler=None):
        record_provenance(request, source_id)
        request.node.user_properties.append(('observed_utc', OBSERVED_UTC + 'Z'))
        pool = lti.Indicators(source, begin, end, request_trys=1,
                              request_timeout=timeout_seconds)
        logger = logging.getLogger()
        if log_handler is not None:
            # Indicators configures logging on construction.
            logger.addHandler(log_handler)
            logger.setLevel(logging.DEBUG)
        try:
            result = pool.history_bounds(symbol, '1h')
        finally:
            if log_handler is not None:
                logger.removeHandler(log_handler)
        assert observations == [OBSERVED_UTC]
        assert calls
        request.node.user_properties.extend([
            ('bounds_status', result.status),
            ('first_available_time', str(result.first_available_time)),
            ('last_available_time', str(result.last_available_time)),
        ])
        return result

    yield probe, calls
    request.node.user_properties.extend([
        ('request_count', len(calls)),
        ('request_limit', request_limit),
        ('request_timeout_s', timeout_seconds),
        ('probe_deadline_s', deadline_seconds),
        ('elapsed_s', f'{monotonic() - started:.3f}'),
    ])
    print(f'TASK019_NETWORK {request.node.name} {len(calls)}/{request_limit} requests')
    for host, path, query in calls:
        # Report only public routing/interval parameters and never headers.
        keys = ('symbol', 'interval', 'limit', 'start', 'end',
                'startTime', 'endTime', 'category')
        print(host, path, {key: query[key] for key in keys if key in query})


def assert_known(result, first, last):
    import numpy as np

    from live_trading_indicators.constants import TIME_TYPE, TIME_TYPE_UNIT

    assert result.status == 'known'
    for actual, expected in ((result.first_available_time, first),
                             (result.last_available_time, last)):
        assert isinstance(actual, np.datetime64)
        assert actual.dtype == np.dtype(TIME_TYPE)
        assert actual == np.datetime64(expected, TIME_TYPE_UNIT)


@pytest.mark.parametrize('source_id,source,symbol', PATHS, ids=[item[0] for item in PATHS])
def test_february_2024_hourly(run_probe, source_id, source, symbol):
    probe, _ = run_probe
    assert_known(probe(source_id, source, symbol, '2024-02-01', '2024-02-29'),
                 FEBRUARY_FIRST, FEBRUARY_LAST)


@pytest.mark.parametrize('source_id,source,symbol', PATHS[:2], ids=[item[0] for item in PATHS[:2]])
def test_binance_global_hourly(run_probe, source_id, source, symbol):
    probe, _ = run_probe
    assert_known(probe(source_id, source, symbol), BINANCE_FIRST, GLOBAL_LAST)


@pytest.mark.parametrize('source_id,source,symbol', PATHS[:2], ids=[item[0] for item in PATHS[:2]])
def test_binance_before_listing(run_probe, source_id, source, symbol):
    probe, _ = run_probe
    result = probe(source_id, source, symbol, '2017-01-01', '2017-07-31')
    assert result.status == 'empty'
    assert result.first_available_time is None
    assert result.last_available_time is None


def test_bybit_global_start_is_proven_or_unknown(run_probe, caplog, request):
    probe, calls = run_probe
    # TASK-114 searches the Bybit Spot global left on the requested source
    # timeframe and proves it with one survey of the whole scale strictly below
    # the candidate. A correct empty survey yields a known start; an exhausted
    # budget or an inconsistent answer yields unknown with a logged reason. The
    # search must never fall back to a coarse monthly bucket.
    with caplog.at_level(logging.DEBUG):
        result = probe(*PATHS[2], log_handler=caplog.handler)
    assert result.status in ('known', 'unknown'), result

    kline = [args for _, path, args in calls if path == '/v5/market/kline']
    assert any(args.get('category') == ['spot'] and args.get('interval') == ['60']
               for args in kline), kline
    # No monthly candidate is ever consulted: the search runs on hourly candles.
    assert not any(args.get('interval') == ['M'] for args in kline), kline

    if result.status == 'known':
        import numpy as np
        from live_trading_indicators.timeframe import Timeframe

        first_ms = int(result.first_available_time.astype('datetime64[ms]').astype('int64'))
        last = np.datetime64(GLOBAL_LAST, 'ms')
        assert result.last_available_time == last
        cutoff = int(Timeframe.t1h.next_bar_time(last).astype('int64')) - 1
        prefix = next((i for i, args in enumerate(kline)
                       if args.get('category') == ['spot'] and args.get('interval') == ['60']
                       and args.get('start') == ['0'] and args.get('end') == [str(first_ms - 1)]
                       and args.get('limit') == ['1']), None)
        assert prefix is not None, kline
        assert any('verified empty full prefix strictly before' in record.getMessage()
                   for record in caplog.records)
        right = next((args for args in kline[prefix + 1:] if 'start' not in args), None)
        assert right == {'category': ['spot'], 'interval': ['60'], 'symbol': ['BTCUSDT'],
                         'limit': ['1'], 'end': [str(cutoff)]}, kline
    else:
        assert result.first_available_time is None
        assert result.last_available_time is None
        reasons = [
            record.getMessage() for record in caplog.records
            if any(word in record.getMessage().lower()
                   for word in ('budget', 'coverage', 'prefix', 'unverified', 'unproved'))
            and any(word in record.getMessage().lower()
                    for word in ('bybit', 'history bounds'))
        ]
        assert reasons, 'Bybit unknown needs a recorded proof gap or budget boundary'
        request.node.user_properties.append(('bounds_reason', ' | '.join(reasons)))
