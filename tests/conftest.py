# Bootstrap before importing pandas, numpy, LTI, or collected test modules.
from support.network import NetworkGuard

_network = NetworkGuard()
_network.install()

from support.environment import TestEnvironment

_environment = TestEnvironment()

import pytest
import os.path as path
from pathlib import Path
import pandas as pd
import numpy as np
from live_trading_indicators.constants import PRICE_TYPE, VOLUME_TYPE, TIME_TYPE
import live_trading_indicators as lti
from live_trading_indicators.timeframe import Timeframe

LOG_LEVEL = 'INFO'
TESTS_DATA_DIR = path.join(path.dirname(__file__), 'data')


def pytest_addoption(parser):
    parser.addoption('--run-network', action='store_true', default=False,
                     help='Allow network only in network-marked tests (not collection)')


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    # This legacy file contains only the performance benchmark. Do not classify
    # functional tests by a substring or by their running time.
    benchmark_file = Path(__file__).parent / 'test_benchmark.py'
    for item in items:
        if item.path == benchmark_file:
            item.add_marker(pytest.mark.benchmark)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    with _network.test_scope(False), _environment.test_scope():
        yield


def _network_enabled(item):
    return (item.get_closest_marker('network') is not None
            and item.config.getoption('--run-network'))


@pytest.hookimpl(hookwrapper=True, tryfirst=True, specname='pytest_runtest_setup')
def pytest_network_setup(item):
    with _network.test_scope(_network_enabled(item)):
        yield


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_call(item):
    with _network.test_scope(_network_enabled(item)):
        yield


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_teardown(item, nextitem):
    with _network.test_scope(_network_enabled(item)):
        yield


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    if item.get_closest_marker('network') is not None and not item.config.getoption('--run-network'):
        pytest.skip('network test requires explicit --run-network (network remains blocked)')


def pytest_unconfigure(config):
    try:
        _environment.close()
    finally:
        _network.restore()


@pytest.fixture
def lti_environment():
    """Per-item paths, already active before any fixture setup."""
    return _environment.paths


@pytest.fixture
def test_source():
    return 'binance'


@pytest.fixture
def test_symbol():
    #return 'um/ethusdt'
    return 'um/btcusdt'


def test_symbols():

    symbols = []
    for symbol in ('btcusd', 'ethusd', 'etcusd'):
        symbols += [f'{symbol}t', f'um/{symbol}t', f'cm/{symbol}_perp']

    symbols.append('um/xrpusdt')
    return symbols


def test_ccxt_symbols():
    return ['BTC/USDT', 'ETH/USDT', 'ETC/USDT']


def test_timeframes():

    timeframes = []
    for tf_str in ('1m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h', '12h', '1d'):
        timeframes.append(Timeframe.cast(tf_str))

    return timeframes


def test_big_timeframes():

    timeframes = []
    for tf_str in ('1h', '2h', '4h', '6h', '8h', '12h', '1d'):
        timeframes.append(Timeframe.cast(tf_str))

    return timeframes


def ohlcv_set(files, timeframe, symbol, date_start):

    dfs = []
    for file in files:
        filename = path.join(TESTS_DATA_DIR, file)
        df = pd.read_csv(filename, header=None)
        if df[df.columns[0]].dtype != np.int64:
            df = pd.read_csv(filename)
        dfs.append(df)

    pd_data = pd.concat(dfs)

    use_timeframe = Timeframe.cast(timeframe)
    time = pd_data[df.columns[0]].to_numpy(TIME_TYPE)
    open = pd_data[df.columns[1]].to_numpy(PRICE_TYPE)
    high = pd_data[df.columns[2]].to_numpy(PRICE_TYPE)
    low = pd_data[df.columns[3]].to_numpy(PRICE_TYPE)
    close = pd_data[df.columns[4]].to_numpy(PRICE_TYPE)
    volume = pd_data[df.columns[5]].to_numpy(VOLUME_TYPE)
    return (symbol, use_timeframe, date_start, (time, open, high, low, close, volume), pd_data)


def pytest_generate_tests(metafunc):

    if 'a_symbol' in metafunc.fixturenames:
        metafunc.parametrize('a_symbol', test_symbols())

    if 'a_ccxt_symbol' in metafunc.fixturenames:
        metafunc.parametrize('a_ccxt_symbol', test_ccxt_symbols())

    # if 'a_ccxt_source' in metafunc.fixturenames:
    #     metafunc.parametrize('a_ccxt_source', test_ccxt_sources())

    if 'a_timeframe' in metafunc.fixturenames:
        metafunc.parametrize("a_timeframe", test_timeframes())

    if 'a_big_timeframe' in metafunc.fixturenames:
        metafunc.parametrize("a_big_timeframe", test_big_timeframes())

    if 'a_timeframe_short' in metafunc.fixturenames:
        metafunc.parametrize("a_timeframe_short", [Timeframe.t1m, Timeframe.t1h, Timeframe.t12h, Timeframe.t1d])

    if 'ohlcv_set' in metafunc.fixturenames:
        metafunc.parametrize('ohlcv_set', [

                ohlcv_set(['BTCUSD_PERP-1m-2022-10-24.zip'], '1m', 'cm/btcusd_perp', '2022-10-24'),
                ohlcv_set(['BTCUSD_PERP-1m-2022-10-25.zip'], '1m', 'cm/btcusd_perp', '2022-10-25'),
                ohlcv_set(['BTCUSD_PERP-1m-2022-10-24.zip', 'BTCUSD_PERP-1m-2022-10-25.zip'], '1m', 'cm/btcusd_perp', '2022-10-24'),

                ohlcv_set(['BTCUSDT-1m-2022-09-05.zip'], '1m', 'um/btcusdt', '2022-09-05'),
                ohlcv_set(['BTCUSDT-1m-2022-09-06.zip'], '1m', 'um/btcusdt', '2022-09-06'),
                ohlcv_set(['BTCUSDT-1m-2022-09-05.zip', 'BTCUSDT-1m-2022-09-06.zip'], '1m', 'um/btcusdt', '2022-09-05'),

                ohlcv_set(['ETHUSDT-1m-2022-08-14.zip'], '1m', 'ethusdt', '2022-08-14'),
                ohlcv_set(['ETHUSDT-1m-2022-08-15.zip'], '1m', 'ethusdt', '2022-08-15'),
                ohlcv_set(['ETHUSDT-1m-2022-08-14.zip', 'ETHUSDT-1m-2022-08-15.zip'], '1m', 'ethusdt', '2022-08-14'),

                ohlcv_set(['ETHUSDT-1h-2022-08-24.zip'], '1h', 'um/ethusdt', '2022-08-24'),
                ohlcv_set(['ETHUSDT-1h-2022-08-25.zip'], '1h', 'um/ethusdt', '2022-08-25'),
                ohlcv_set(['ETHUSDT-1h-2022-08-24.zip', 'ETHUSDT-1h-2022-08-25.zip'], '1h', 'um/ethusdt', '2022-08-24'),

                ohlcv_set(['BTCUSDT-1h-2022-09-07.zip'], '1h', 'btcusdt', '2022-09-07'),
                ohlcv_set(['BTCUSDT-1h-2022-09-08.zip'], '1h', 'btcusdt', '2022-09-08'),
                ohlcv_set(['BTCUSDT-1h-2022-09-07.zip', 'BTCUSDT-1h-2022-09-08.zip'], '1h', 'btcusdt', '2022-09-07')])


@pytest.fixture
def clear_data(lti_environment):
    lti.config('set_default')
    defaults = lti.config()
    return {
        'cache_folder': defaults['cache_folder'],
        'sources_folder': defaults['sources_folder'],
        'log_folder': defaults['log_folder'],
        'log_level': LOG_LEVEL,
        'timeout': 30,
        'quotation_database': defaults['quotation_database']
    }


@pytest.fixture
def empty_test_folder(lti_environment):
    return str(lti_environment.work / 'empty_folder')


@pytest.fixture
def config_default():
    lti.config('set_default')
    return {'log_level': LOG_LEVEL}
    #return {}

