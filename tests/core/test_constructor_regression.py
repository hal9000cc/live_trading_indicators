"""TASK-028 constructor regressions: offline inputs and module data sources.

Expectations are written independently from the approved contract
(docs/tasks/external-review-nov21.md, section TASK-028), the accepted fixtures
and the public SQLite quotes layout, not from the constructor implementation.
"""

from contextlib import closing
import importlib
import sqlite3
import sys
import types

import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import (
    LTIExceptionBadDatasource,
    LTIExceptionBadOfflineDataSource,
    LTIExceptionBadParameterValue,
    LTIExceptionQuotationDataNotFound,
)
from live_trading_indicators.indicators_set import IndicatorsMode
from support.source import LocalSource

from .inputs import assert_quotes, frame

FIELDS = ('time', 'open', 'high', 'low', 'close', 'volume')

# Every supplied value must be rejected by name at construction, including
# falsy values other than None and a supplied empty string.
BAD_BOUNDARIES = [
    pytest.param(0, id='int-zero'),
    pytest.param('', id='empty-string'),
    pytest.param(20220701, id='yyyymmdd'),
    pytest.param('2022-07-01', id='iso-date'),
]

# A reason must point at the missing column or at labels/interval detection;
# the canonical sentence allows either wording side for a doubly broken table.
LABEL_REASON = r'(?i)timeframe|interval|label|bar'

BUILTIN_MODULE = 'live_trading_indicators.datasources.scenario_local'
EXTERNAL_A = 'lti_ext_alpha.datasources.scenario_local'
EXTERNAL_B = 'lti_ext_beta.datasources.scenario_local'


def adapter_rows(hours=48, offset=0.0):
    """Quote rows in the adapter's raw layout; expectations stay in assert_adapter_output."""
    i = np.arange(hours)
    time = np.datetime64('2022-07-01', 'ms') + i * np.timedelta64(1, 'h')
    return [[int(t.astype('datetime64[ms]').astype(np.int64)),
             100.0 + offset + j % 16, 102.0 + offset + j % 16, 98.0 + offset + j % 16,
             101.0 + offset + j % 16, 5.0 + j % 3]
            for j, t in enumerate(time)]


def assert_adapter_output(out, hours=48, offset=0.0):
    i = np.arange(hours)
    np.testing.assert_array_equal(out.data['time'],
                                  np.datetime64('2022-07-01', 'ms') + i * np.timedelta64(1, 'h'))
    np.testing.assert_allclose(out.data['open'], 100.0 + offset + i % 16)
    np.testing.assert_allclose(out.data['high'], 102.0 + offset + i % 16)
    np.testing.assert_allclose(out.data['low'], 98.0 + offset + i % 16)
    np.testing.assert_allclose(out.data['close'], 101.0 + offset + i % 16)
    np.testing.assert_allclose(out.data['volume'], 5.0 + i % 3)


def install_source_module(monkeypatch, module_name, source):
    """Controlled adapter module; records every get_source call with its exact arguments."""
    calls = []

    def get_source(config, datasource_id, exchange_params):
        calls.append((config, datasource_id, exchange_params))
        return source

    module = types.ModuleType(module_name)
    module.get_source = get_source
    monkeypatch.setitem(sys.modules, module_name, module)
    return module, calls


# ---------------------------------------------------------------------------
# Requirement 1: in offline mode the table sets the working period.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('bad_value', BAD_BOUNDARIES)
def test_offline_time_begin_rejected_by_name(local_frame, bad_value):
    with pytest.raises(LTIExceptionBadParameterValue, match='time_begin'):
        lti.Indicators(local_frame, time_begin=bad_value)


@pytest.mark.parametrize('bad_value', BAD_BOUNDARIES)
def test_offline_time_end_rejected_by_name(local_frame, bad_value):
    with pytest.raises(LTIExceptionBadParameterValue, match='time_end'):
        lti.Indicators(local_frame, time_end=bad_value)


def test_offline_with_incomplete_bar_rejected_by_name(local_frame):
    with pytest.raises(LTIExceptionBadParameterValue, match='with_incomplete_bar'):
        lti.Indicators(local_frame, with_incomplete_bar=True)


def test_offline_plain_frame_reads_and_call_can_slice(local_frame):
    indicators = lti.Indicators(local_frame, with_incomplete_bar=False)
    assert indicators.indicators_mode == IndicatorsMode.offline
    assert indicators.time_begin == local_frame.time.iloc[0].to_datetime64()
    assert indicators.time_end == local_frame.time.iloc[-1].to_datetime64()
    out = indicators.OHLCV()
    assert_quotes(out, local_frame)

    # Sub-range filtering belongs to the indicator call, not to the constructor.
    begin = local_frame.time.iloc[10].to_datetime64()
    end = local_frame.time.iloc[-11].to_datetime64()
    sliced = indicators.OHLCV(begin, end)
    assert_quotes(sliced, local_frame.iloc[10:-10])
    ma = indicators.MA(begin, end, period=1)
    assert len(ma) == len(sliced)
    np.testing.assert_array_equal(ma.move_average, local_frame.close.iloc[10:-10].to_numpy())


# ---------------------------------------------------------------------------
# Requirement 2: required columns and label pairs are validated before time
# values are read; the table error names the missing column or the labels.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('column', ['time', 'open', 'high', 'low', 'close', 'volume'])
def test_offline_missing_required_column_names_column(local_frame, column):
    with pytest.raises(LTIExceptionBadOfflineDataSource, match=column):
        lti.Indicators(local_frame.drop(columns=column))


def test_offline_missing_column_checked_before_labels():
    # Doubly broken table (missing 'open' and an unusable label interval):
    # the contract's table error class must win over the raw timeframe lookup,
    # whichever of the two accepted reasons the message names.
    with pytest.raises(LTIExceptionBadOfflineDataSource):
        lti.Indicators(frame(2, 45).drop(columns='open'))


@pytest.mark.parametrize('n_rows', [0, 1], ids=['zero-rows', 'one-row'])
def test_offline_too_few_labels(n_rows):
    with pytest.raises(LTIExceptionBadOfflineDataSource, match=LABEL_REASON):
        lti.Indicators(frame(n_rows))


@pytest.mark.parametrize('defect', ['same-labels', 'descending-labels', 'interval-not-in-enum'])
def test_offline_unusable_label_pair(defect):
    if defect == 'same-labels':
        table = frame(2).iloc[[0, 0]]
    elif defect == 'descending-labels':
        table = frame(2).iloc[::-1]
    else:
        table = frame(2, 45)
    with pytest.raises(LTIExceptionBadOfflineDataSource, match=LABEL_REASON):
        lti.Indicators(table)


def test_offline_two_valid_candles_positive():
    table = frame(2)
    indicators = lti.Indicators(table)
    assert indicators.indicators_mode == IndicatorsMode.offline
    assert indicators.offline_timeframe == lti.Timeframe.cast('1h')
    out = indicators.OHLCV()
    assert len(out) == 2
    assert_quotes(out, table)


def test_offline_keeps_quotation_validation_at_constructor():
    # Existing accepted validation must not be lost by the new checks: a wholly
    # empty quote series is still refused at construction.
    table = frame(4)
    table['close'] = np.nan
    with pytest.raises(LTIExceptionQuotationDataNotFound):
        lti.Indicators(table)


# ---------------------------------------------------------------------------
# Requirement 3: a source module is a supported datasource with a stable id.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('pass_module', [False, True], ids=['string-source', 'module-source'])
def test_source_init_forwards_config_id_and_exchange_params(monkeypatch, pass_module):
    source = LocalSource([{('sym/one', '1h'): adapter_rows()}])
    module, calls = install_source_module(monkeypatch, BUILTIN_MODULE, source)
    target = module if pass_module else 'scenario_local'
    exchange_params = {'limit': 7}
    indicators = lti.Indicators(target, 20220701, 20220702, exchange_params=exchange_params,
                                task028_probe=13)

    assert len(calls) == 1
    passed_config, passed_id, passed_params = calls[0]
    assert passed_id == 'scenario_local'
    assert passed_params == exchange_params
    assert passed_config['task028_probe'] == 13
    assert passed_config == indicators.config

    assert indicators.datasource_id == 'scenario_local'
    assert indicators.indicators_mode == IndicatorsMode.fixed
    out = indicators.OHLCV('sym/one', '1h')
    assert len(out) == 48
    assert_adapter_output(out)


def test_module_form_matches_string_form_parameters(monkeypatch):
    source = LocalSource([{('sym/one', '1h'): adapter_rows()}])
    module, calls = install_source_module(monkeypatch, BUILTIN_MODULE, source)
    string_pool = lti.Indicators('scenario_local', 20220701, 20220702, task028_probe=13)
    module_pool = lti.Indicators(module, 20220701, 20220702, task028_probe=13)

    assert module_pool.datasource_id == string_pool.datasource_id == 'scenario_local'
    assert module_pool.indicators_mode == string_pool.indicators_mode == IndicatorsMode.fixed
    assert module_pool.time_begin == string_pool.time_begin
    assert module_pool.time_end == string_pool.time_end
    assert module_pool.config == string_pool.config
    assert [call[1] for call in calls] == ['scenario_local', 'scenario_local']
    assert len(module_pool.OHLCV('sym/one', '1h')) == 48


def test_builtin_module_and_string_share_one_cache_key_without_extra_reads(monkeypatch, lti_environment):
    database = lti_environment.work / 'scenario.db'
    config = {'quotation_database': str(database)}
    source = LocalSource([{('sym/one', '1h'): adapter_rows()}])
    module, calls = install_source_module(monkeypatch, BUILTIN_MODULE, source)

    string_pool = lti.Indicators('scenario_local', 20220701, 20220702, **config)
    out_string = string_pool.OHLCV('sym/one', '1h')
    requests_after_string = len(source.requests)
    assert requests_after_string > 0

    module_pool = lti.Indicators(module, 20220701, 20220702, **config)
    out_module = module_pool.OHLCV('sym/one', '1h')

    assert [call[1] for call in calls] == ['scenario_local', 'scenario_local']
    assert len(source.requests) == requests_after_string  # served from the shared cache
    for out in (out_string, out_module):
        assert len(out) == 48
        assert_adapter_output(out)

    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(
            'select source, count(*) from quotes JOIN series USING (series_id) group by source').fetchall()
    assert rows == [('scenario_local', 2)]


def test_builtin_string_and_module_share_one_cache_key(binance_http, lti_environment):
    # The real bundled adapter: string and module forms must share the one
    # persistent key and the second form must not repeat the transport reads.
    database = lti_environment.work / 'binance-shared.db'
    config = {'quotation_database': str(database)}
    module = importlib.import_module('live_trading_indicators.datasources.binance')

    string_pool = lti.Indicators('binance', 20220701, 20220702, **config)
    out_string = string_pool.OHLCV('ethusdt', '1h')
    klines_after_string = [call for call in binance_http.calls if '/klines' in call]
    assert klines_after_string

    module_pool = lti.Indicators(module, 20220701, 20220702, **config)
    assert module_pool.datasource_id == string_pool.datasource_id == 'binance'
    assert module_pool.indicators_mode == string_pool.indicators_mode
    assert module_pool.time_begin == string_pool.time_begin
    assert module_pool.time_end == string_pool.time_end
    out_module = module_pool.OHLCV('ethusdt', '1h')

    assert len(out_string) == 48 and len(out_module) == 48
    for field in FIELDS:
        np.testing.assert_array_equal(out_module.data[field], out_string.data[field])
    # One shared cache key: the module run read the rows the string run stored.
    assert [call for call in binance_http.calls if '/klines' in call] == klines_after_string
    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(
            'select source, count(*) from quotes JOIN series USING (series_id) group by source').fetchall()
    assert rows == [('binance', 2)]


def test_external_modules_keep_qualified_cache_keys(monkeypatch, lti_environment):
    database = lti_environment.work / 'external.db'
    source_a = LocalSource([{('sym/one', '1h'): adapter_rows(24, offset=0.0)}])
    source_b = LocalSource([{('sym/one', '1h'): adapter_rows(24, offset=50.0)}])
    module_a, calls_a = install_source_module(monkeypatch, EXTERNAL_A, source_a)
    module_b, calls_b = install_source_module(monkeypatch, EXTERNAL_B, source_b)

    pool_a = lti.Indicators(module_a, 20220701, 20220701,
                            quotation_database=str(database),
                            cache_folder=str(lti_environment.work / 'cache-a'))
    pool_b = lti.Indicators(module_b, 20220701, 20220701,
                            quotation_database=str(database),
                            cache_folder=str(lti_environment.work / 'cache-b'))

    assert pool_a.datasource_id == EXTERNAL_A
    assert pool_b.datasource_id == EXTERNAL_B
    assert calls_a[0][1:] == (EXTERNAL_A, None)
    assert calls_b[0][1:] == (EXTERNAL_B, None)

    out_a = pool_a.OHLCV('sym/one', '1h')
    out_b = pool_b.OHLCV('sym/one', '1h')
    assert len(out_a) == 24 and len(out_b) == 24
    # Same symbol/day under two qualified sources: rows must not merge.
    assert_adapter_output(out_a, hours=24, offset=0.0)
    assert_adapter_output(out_b, hours=24, offset=50.0)

    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(
            'select source, count(*) from quotes join series using (series_id) '
            'group by source order by source').fetchall()
    assert rows == [(EXTERNAL_A, 1), (EXTERNAL_B, 1)]


def test_builtin_ccxt_module_without_exchange_suggests_qualified_string():
    ccxt_module = importlib.import_module('live_trading_indicators.datasources.ccxt')
    with pytest.raises(LTIExceptionBadDatasource, match=r'ccxt\.bybit'):
        lti.Indicators(ccxt_module)


def test_ccxt_qualified_string_api_preserved():
    pool = lti.Indicators('ccxt.bybit')
    assert pool.datasource_id == 'ccxt.bybit'
    assert pool.datasource_name == 'ccxt.bybit'


def test_ccxt_bare_string_rejected():
    # Existing accepted behaviour: an unqualified 'ccxt' string is not a source.
    with pytest.raises(LTIExceptionBadDatasource):
        lti.Indicators('ccxt')


@pytest.mark.parametrize('defect', ['duplicate-time', 'unrepresentable-integer'])
def test_offline_time_conversion_defects_use_table_error(defect):
    import pandas as pd
    table = frame(2)
    if defect == 'duplicate-time':
        table = pd.concat([table, table[['time']]], axis=1)
    else:
        table['time'] = pd.Series([10**30, 10**30 + 1], dtype=object)
    with pytest.raises(LTIExceptionBadOfflineDataSource, match=r'(?i)time|label|timeframe'):
        lti.Indicators(table)


@pytest.mark.parametrize('interval', [-1, -2, -3])
def test_offline_preserves_existing_calendar_interval_sentinels(interval):
    table = frame(2)
    begin = np.datetime64('2022-07-01', 'ms')
    table['time'] = [begin, begin + np.timedelta64(interval, 'ms')]
    pool = lti.Indicators(table)
    assert pool.offline_timeframe == lti.Timeframe.cast(interval)


@pytest.mark.parametrize('exchange_params', [None, {'limit': 7}])
def test_lazy_and_regular_external_module_follow_same_cache_policy(monkeypatch, lti_environment, exchange_params):
    import importlib.util
    plugin = lti_environment.work / 'lazy_adapter.py'
    plugin.write_text(
        'from support.source import LocalSource\n'
        'CALLS = []\n'
        'SOURCE = LocalSource([{("sym/one", "1h"): ' + repr(adapter_rows()) + '}])\n'
        'def get_source(config, datasource_id, exchange_params):\n'
        '    CALLS.append((config, datasource_id, exchange_params))\n'
        '    return SOURCE\n')
    module_name = 'review_pkg.adapter'
    database = lti_environment.work / 'lazy-module.sqlite'
    pools = []
    for lazy in (False, True):
        spec = importlib.util.spec_from_file_location(module_name, plugin)
        if lazy:
            spec.loader = importlib.util.LazyLoader(spec.loader)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, module_name, module)
        spec.loader.exec_module(module)
        if lazy:
            assert type(module).__name__ == '_LazyModule'
        pool = lti.Indicators(module, 20220701, 20220702, exchange_params=exchange_params,
                              quotation_database=str(database), task028_probe=13)
        pools.append(pool)
        assert pool.datasource_id == module_name
        assert len(module.CALLS) == 1
        config, datasource_id, params = module.CALLS[0]
        assert datasource_id == module_name
        assert params == exchange_params and config['task028_probe'] == 13
        out = pool.OHLCV('sym/one', '1h')
        assert_adapter_output(out)
        if lazy and exchange_params is None:
            assert module.SOURCE.requests == []
        else:
            assert len(module.SOURCE.requests) == 1
    for field in FIELDS:
        np.testing.assert_array_equal(pools[0].OHLCV('sym/one', '1h').data[field],
                                      pools[1].OHLCV('sym/one', '1h').data[field])
    with closing(sqlite3.connect(database)) as connection, connection:
        expected = [(module_name, 2)] if exchange_params is None else []
        stored = connection.execute('select source, count(*) from quotes join series using (series_id) group by source')
        assert stored.fetchall() == expected
