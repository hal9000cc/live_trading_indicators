"""Every built-in result must name itself with the catalog key of the indicator that produced it.

A client that received a result looks up its description with `lti.metadata(out.name)`. A name owned
by another indicator silently returns the record of that other indicator, and a name the catalog does
not carry raises `KeyError`, so `name` is a public lookup key and not a free-form label. Expectations
here come from the catalog keys, the accepted drawing metadata and independent arithmetic, never from
the indicator modules.
"""
import numpy as np
import pytest

import live_trading_indicators as lti

from support.source import LocalSource

from .inputs import frame

MA_TYPES = ('ema', 'sma', 'mma', 'ema0', 'mma0', 'wma', 'emaw', 'mmaw')

# Only the arguments a public signature requires, so the sweep calls every name the way a client must.
BASE_ARGUMENTS = {
    'EMA': {'period': 5},
    'MA': {'period': 5},
    'MACD': {'period_short': 12, 'period_long': 26, 'period_signal': 9},
    'RSI': {'period': 7},
    'SMA': {'period': 5},
    'TEMA': {'period': 5},
    'TRIX': {'period': 5},
    'VWMA': {'period': 5},
}

# The whole set of lookup keys a result name may use: a name fix must not add an alias, an extra
# identifier or a case variant of any entry.
CATALOG_KEYS = [
    'AC', 'ADL', 'ADX', 'ATR', 'Aroon', 'Awesome', 'BBTrend', 'BBW', 'BollingerBands', 'CCI', 'CHOP',
    'CMF', 'Chandelier', 'DonchianChannels', 'EMA', 'FibonacciRetracement', 'HV', 'Ichimoku',
    'Keltner', 'MA', 'MACD', 'MFI', 'MOM', 'OBV', 'OHLCV', 'OHLCVM', 'PPO', 'ParabolicSAR',
    'PivotPoints', 'ROC', 'RSI', 'SMA', 'StdDev', 'StochRSI', 'Stochastic', 'Supertrend', 'TEMA',
    'TRIX', 'UO', 'VWAP', 'VWMA', 'VolumeClusters', 'VolumeOsc', 'WMA', 'WilliamsR', 'ZigZag',
]

# Quotes are their own result type and carry no indicator name.
QUOTES = 'OHLCV'

# These two aggregate a second, lower timeframe, so they are checked against a real local two-series
# source instead of the single-series offline pool.
LOWER_TIMEFRAME = ('OHLCVM', 'VolumeClusters')

# The drawing projection accepted on the base revision; the name fix may not move it.
MA_DRAWING = {
    'schema_version': 1,
    'series': {'move_average': {'rank': 1, 'unit': 'price', 'scale': 'price',
                                'source_field': 'close', 'range': None}},
    'layers': [{'kind': 'line', 'field': 'move_average', 'panel': 'price'}],
}
AWESOME_DRAWING = {
    'schema_version': 1,
    'series': {'awesome': {'rank': 1, 'unit': None, 'scale': 'awesome', 'range': None}},
    'layers': [{'kind': 'bars', 'field': 'awesome', 'color_by': 'increment'}],
}

HOURS = 120
MINUTES_PER_HOUR = 60
START = '2024-03-01'
END = '2024-03-06'
SYMBOL = 'FIX/USDT'


def rolling_mean(values, period):
    """Independent rolling mean: the first value appears when the window is full."""
    result = np.full(len(values), np.nan)
    for index in range(period - 1, len(values)):
        result[index] = values[index - period + 1:index + 1].mean()
    return result


def minute_rows():
    """One flat hour per block, closed one point higher on a heavier last minute."""
    rows = []
    for hour in range(HOURS):
        base = 100.0 + hour % 5
        for minute in range(MINUTES_PER_HOUR):
            last = minute == MINUTES_PER_HOUR - 1
            price = base + (1.0 if last else 0.0)
            rows.append((np.datetime64(START, 'ms') + (hour * MINUTES_PER_HOUR + minute) * np.timedelta64(1, 'm'),
                         price, price, price, price, 9.0 if last else 3.0))
    return rows


def hourly_rows(rows):
    """Arithmetic rollup of the rows above: open at the block price, close one point higher."""
    result = []
    for hour in range(HOURS):
        block = rows[hour * MINUTES_PER_HOUR:(hour + 1) * MINUTES_PER_HOUR]
        prices = [row[1] for row in block]
        result.append((block[0][0], block[0][1], max(prices), min(prices), block[-1][4],
                       sum(row[5] for row in block)))
    return result


@pytest.fixture
def pool():
    return lti.Indicators(frame(96), print_log=False)


@pytest.fixture
def lower_timeframe_pool(monkeypatch, lti_environment):
    """A real source read through the online path: one-minute rows behind hourly calls."""
    minutes = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): minutes, (SYMBOL, '1h'): hourly_rows(minutes)}],
                         history_start=START)
    database = lti_environment.work / 'result-names.sqlite'
    indicators = lti.Indicators(source.install(monkeypatch), START, END,
                                quotation_database=str(database), print_log=False)
    try:
        yield indicators, source
    finally:
        indicators.source_data.sql_bars_cache.sl3base.close()


def described(out):
    """What a client reads back for a result it was handed."""
    return lti.metadata(out.name)


# ------------------------------------------------------------------- the corrected indicators

@pytest.mark.parametrize('ma_type', MA_TYPES)
def test_ma_names_itself_whichever_average_type_calculates(pool, ma_type):
    out = pool.MA(period=5, ma_type=ma_type)

    assert out.name == 'MA'
    assert out.data['name'] == 'MA'
    assert described(out) == lti.metadata('MA')
    assert described(out)['signature'] == lti.metadata('MA')['signature']


def test_sma_keeps_its_own_name_and_record(pool):
    out = pool.SMA(period=5)

    assert out.name == 'SMA'
    assert described(out) == lti.metadata('SMA')
    # The lookup must still distinguish the two averages, so the records may not collapse.
    assert lti.metadata('SMA') != lti.metadata('MA')


@pytest.mark.parametrize('normalized', [False, True])
def test_awesome_names_itself_in_both_modes(pool, normalized):
    out = pool.Awesome(normalized=normalized)

    assert out.name == 'Awesome'
    assert described(out) == lti.metadata('Awesome')


def test_alternating_and_repeated_calls_keep_their_own_names(pool):
    sequence = [('MA', {'period': 5, 'ma_type': 'ema'}, 'MA'),
                ('SMA', {'period': 5}, 'SMA'),
                ('MA', {'period': 5, 'ma_type': 'sma'}, 'MA'),
                ('Awesome', {'normalized': True}, 'Awesome'),
                ('MA', {'period': 9, 'ma_type': 'wma'}, 'MA'),
                ('Awesome', {}, 'Awesome'),
                ('SMA', {'period': 9}, 'SMA'),
                ('MA', {'period': 5, 'ma_type': 'ema'}, 'MA'),
                ('Awesome', {'normalized': True}, 'Awesome')]

    results = [(name, arguments, expected, getattr(pool, name)(**arguments))
               for name, arguments, expected in sequence]

    for name, arguments, expected, out in results:
        assert out.name == expected, (name, arguments)
        assert described(out)['name'] == expected, (name, arguments)
        for argument, value in arguments.items():
            assert out.data['parameters'][argument] == value, (name, arguments)

    # Reading later results may not rewrite a result a client is still holding.
    for name, arguments, expected, out in results:
        assert out.data['name'] == expected, (name, arguments)

    ema_call = results[0][3]
    sma_call = results[1][3]
    same_average = results[2][3]
    assert ema_call.data is not sma_call.data
    assert ema_call.data['name'] == 'MA'
    np.testing.assert_array_equal(same_average.move_average, sma_call.sma)


@pytest.mark.parametrize(('name', 'arguments', 'expected'), [
    ('MA', {'period': 5, 'ma_type': 'ema'}, 'MA'),
    ('MA', {'period': 5, 'ma_type': 'sma'}, 'MA'),
    ('MA', {'period': 5, 'value': 'volume', 'ma_type': 'wma'}, 'MA'),
    ('SMA', {'period': 5}, 'SMA'),
    ('Awesome', {}, 'Awesome'),
    ('Awesome', {'normalized': True}, 'Awesome'),
])
def test_slices_and_copies_keep_the_name_of_their_indicator(pool, name, arguments, expected):
    out = getattr(pool, name)(**arguments)
    series = out.series_names()

    for part, window in ((out[:50], slice(0, 50)), (out[30:60], slice(30, 60)),
                         (out[-5:], slice(-5, None)), (out.copy(), slice(None))):
        assert part.name == expected
        assert described(part)['name'] == expected
        assert part.series_names() == series
        for field in series:
            np.testing.assert_array_equal(part.data[field], out.data[field][window])


def test_ma_and_awesome_keep_their_numbers_axis_and_projection(pool):
    quotes = frame(96)
    close = quotes.close.to_numpy(dtype=np.float64)
    median = (quotes.high.to_numpy(dtype=np.float64) + quotes.low.to_numpy(dtype=np.float64)) / 2

    ma = pool.MA(period=5, ma_type='sma')
    np.testing.assert_allclose(ma.move_average, rolling_mean(close, 5), rtol=1e-12, atol=1e-12)
    assert ma.series_names() == ['move_average']
    assert ma.drawing_metadata() == MA_DRAWING
    assert set(ma.data) == {'allowed_nan', 'indicators', 'move_average', 'name', 'output_series',
                            'parameters', 'source', 'symbol', 'time', 'timeframe'}

    awesome = pool.Awesome()
    np.testing.assert_allclose(awesome.awesome, rolling_mean(median, 5) - rolling_mean(median, 34),
                               rtol=1e-12, atol=1e-12)
    assert awesome.series_names() == ['awesome']
    assert awesome.drawing_metadata() == AWESOME_DRAWING

    normalized = pool.Awesome(normalized=True)
    expected = (rolling_mean(median, 5) - rolling_mean(median, 34)) / median
    np.testing.assert_allclose(normalized.awesome, expected, rtol=1e-12, atol=1e-12)
    assert normalized.drawing_metadata() == AWESOME_DRAWING

    for out in (ma, awesome, normalized):
        np.testing.assert_array_equal(out.time, quotes.time.to_numpy(dtype='datetime64[ms]'))
        assert out.data['name'] == described(out)['name']


def test_emaw_and_mmaw_name_themselves_like_the_other_types(pool):
    # The sequential warm-up arithmetic of these two types is pinned in
    # tests/indicators/test_ma_warmup.py; here they answer the same name contract as the other six.
    for ma_type in ('emaw', 'mmaw'):
        out = pool.MA(period=7, ma_type=ma_type)

        assert out.name == 'MA'
        assert described(out)['name'] == 'MA'
        assert out.series_names() == ['move_average']
        assert np.isnan(out.move_average[:6]).all()
        assert np.isfinite(out.move_average[6:]).all()


# ------------------------------------------------------------------------ the whole catalog

@pytest.mark.parametrize('name', [key for key in CATALOG_KEYS
                                  if key not in {QUOTES, *LOWER_TIMEFRAME}])
def test_every_builtin_result_names_itself_with_its_catalog_key(pool, name):
    out = getattr(pool, name)(**BASE_ARGUMENTS.get(name, {}))

    assert out.name == name
    assert described(out) == lti.metadata(name)

    part = out[:max(len(out) - 1, 1)]
    assert part.name == name
    assert out.copy().name == name


def test_the_catalog_keys_are_exactly_these_names():
    assert lti.indicators_list() == CATALOG_KEYS


def test_quotes_carry_no_indicator_name_and_are_still_in_the_catalog(pool):
    quotes = pool.OHLCV()

    assert type(quotes).__name__ == 'OHLCV_data'
    assert 'name' not in quotes.data
    assert lti.metadata(QUOTES)['name'] == QUOTES
    assert quotes.series_names() == ['open', 'high', 'low', 'close', 'volume']


@pytest.mark.parametrize('name', LOWER_TIMEFRAME)
def test_the_lower_timeframe_indicators_name_themselves(name, lower_timeframe_pool):
    indicators, source = lower_timeframe_pool

    out = getattr(indicators, name)(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=5)

    assert out.name == name
    assert described(out) == lti.metadata(name)
    assert any(request.timeframe == '1m' for request in source.requests), \
        'the call must really read the local one-minute series'

    # The result sits on the real aggregated quotes axis: every supplied hour carries its volume.
    np.testing.assert_array_equal(out.time, indicators.OHLCV(SYMBOL, '1h').time)
    assert int((out.volume > 0).sum()) == HOURS

    for part in (out[:5], out.copy()):
        assert part.name == name
        assert described(part)['name'] == name

    assert out.data['parameters'] == {'timeframe_low': '1m', 'bars_on_bins': 5}


def test_the_two_aggregating_indicators_do_not_share_a_name(lower_timeframe_pool):
    indicators, _ = lower_timeframe_pool

    clusters = indicators.VolumeClusters(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=5)
    ohlcvvm = indicators.OHLCVM(SYMBOL, '1h', timeframe_low='1m', bars_on_bins=5)

    assert clusters.name == 'VolumeClusters'
    assert ohlcvvm.name == 'OHLCVM'
    assert lti.metadata(clusters.name)['output_series'] != lti.metadata(ohlcvvm.name)['output_series']
