"""TASK-086: `lti.metadata()` must describe the real catalog instead of a copy of someone's notes.

Expectations come from the approved TASK-086 contract and the record format agreed with pyita
(`metadata-alignment.md`, items 1-12), never from the implementation. Formulas, call signatures,
defaults and accepted values stay exactly as they are on the accepted base: every declared type,
enum, bound, null substitution, condition and relation is checked against the real functions.
"""
import ast
import builtins
import importlib
import inspect
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys

import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.drawing_metadata import OHLCV_DRAWING, OHLCV_OUTPUTS
from live_trading_indicators.indicator_data import IndicatorData
from live_trading_indicators.move_average import MA_Type
from live_trading_indicators.timeframe import Timeframe

from .inputs import HOURS, START, SYMBOL, lower_timeframe_pool

RECORD_KEYS = ('schema_version', 'name', 'signature', 'description', 'parameters',
               'parameter_specs', 'output_series')
SPEC_KEYS = {'type', 'nullable', 'default', 'enum', 'minimum', 'exclusive_minimum',
             'null_means', 'when', 'relations'}
OUTPUT_KEYS = {'name', 'type', 'range', 'rank', 'unit', 'source_parameter', 'when'}

# Settings the contract pins down. A catalog entry may not quietly gain, lose or rename one.
NO_SETTINGS = ('OBV', 'OHLCV', 'VWAP')
REQUIRED_ARGUMENTS = {
    'EMA': ('period',),
    'MA': ('period',),
    'MACD': ('period_short', 'period_long', 'period_signal'),
    'RSI': ('period',),
    'SMA': ('period',),
    'TEMA': ('period',),
    'TRIX': ('period',),
    'VWMA': ('period',),
}

# Exact literals with their kind: an absent default, None, False and 0 are four different facts.
DEFAULT_LITERALS = {
    ('ADL', 'ma_period'): (type(None), None),
    ('ADX', 'smooth'): (type(None), None),
    ('Awesome', 'normalized'): (bool, False),
    ('BBTrend', 'deviation'): (float, 2.0),
    ('BollingerBands', 'deviation'): (int, 2),
    ('BollingerBands', 'deviation_up'): (type(None), None),
    ('BollingerBands', 'deviation_down'): (type(None), None),
    ('CCI', 'period'): (int, 20),
    ('CHOP', 'offset'): (int, 0),
    ('Chandelier', 'use_close'): (bool, False),
    ('DonchianChannels', 'offset'): (int, 1),
    ('HV', 'bars_per_year'): (type(None), None),
    ('StdDev', 'ddof'): (int, 0),
    ('Stochastic', 'period'): (int, 5),
    ('Stochastic', 'period_d'): (int, 3),
    ('ZigZag', 'delta'): (float, 0.02),
    ('ZigZag', 'end_points'): (bool, False),
    ('ZigZag', 'pivot_legs'): (type(None), None),
}

# The complete list of bound claims: an inclusive minimum, and a strictly positive domain where the
# public entry rejects zero. Any other parameter must stay unbounded in the catalog.
INCLUSIVE_MINIMUM = {
    ('AC', 'period_fast'): 1, ('AC', 'period_slow'): 1, ('AC', 'period_signal'): 1,
    ('ADL', 'ma_period'): 1,
    ('ADX', 'period'): 1,
    ('ADX', 'smooth'): 1,
    ('ATR', 'smooth'): 1,
    ('Aroon', 'period'): 1,
    ('Awesome', 'period_fast'): 1, ('Awesome', 'period_slow'): 1,
    ('BBTrend', 'period_short'): 1, ('BBTrend', 'period_long'): 1, ('BBTrend', 'deviation'): 0.001,
    ('BBW', 'period'): 1,
    ('BBW', 'highest_expansion_length'): 0, ('BBW', 'lowest_contraction_length'): 0,
    ('BollingerBands', 'period'): 1,
    ('CCI', 'period'): 1,
    ('CHOP', 'period'): 2, ('CMF', 'period'): 1, ('DonchianChannels', 'period'): 1,
    ('Chandelier', 'period'): 1,
    ('EMA', 'period'): 1,
    ('FibonacciRetracement', 'deviation'): 0, ('FibonacciRetracement', 'pivot_legs'): 2,
    ('HV', 'period'): 1,
    ('Ichimoku', 'period_short'): 1, ('Ichimoku', 'period_mid'): 1, ('Ichimoku', 'period_long'): 1,
    ('Keltner', 'period'): 1, ('Keltner', 'period_atr'): 1,
    ('MA', 'period'): 1,
    ('MACD', 'period_short'): 1, ('MACD', 'period_long'): 1, ('MACD', 'period_signal'): 1,
    ('MFI', 'period'): 1,
    ('MOM', 'period'): 1,
    ('OHLCVM', 'bars_on_bins'): 1, ('VolumeClusters', 'bars_on_bins'): 1,
    ('PPO', 'period_short'): 1, ('PPO', 'period_long'): 1, ('PPO', 'period_signal'): 0,
    ('ROC', 'period'): 1, ('ROC', 'ma_period'): 1,
    ('RSI', 'period'): 1,
    ('SMA', 'period'): 1,
    ('StdDev', 'period'): 1,
    ('StochRSI', 'period_rsi'): 1, ('StochRSI', 'period_stoch'): 1, ('StochRSI', 'smooth_k'): 1,
    ('StochRSI', 'smooth_d'): 0,
    ('Stochastic', 'period'): 1, ('Stochastic', 'period_d'): 1, ('Stochastic', 'smooth'): 1,
    ('Supertrend', 'period'): 1,
    ('TEMA', 'period'): 1,
    ('TRIX', 'period'): 1,
    ('UO', 'period_fast'): 1, ('UO', 'period_mid'): 1, ('UO', 'period_slow'): 1,
    ('VWMA', 'period'): 1,
    ('VolumeOsc', 'period_short'): 1, ('VolumeOsc', 'period_long'): 1,
    ('WilliamsR', 'period'): 1,
    ('WMA', 'period'): 1,
    ('ZigZag', 'pivot_legs'): 2,
}
EXCLUSIVE_MINIMUM = {('BollingerBands', 'deviation_up'): 0, ('BollingerBands', 'deviation_down'): 0,
                     ('HV', 'bars_per_year'): 0}

# A rejected value and a legal value for every inclusive bound that the single-series offline pool
# can express, with the companion settings the other rules of the same indicator require.
BOUND_CASES = [
    ('AC', 'period_fast', 0, {'period_fast': 1, 'period_slow': 6}),
    ('AC', 'period_slow', 0, {'period_fast': 1, 'period_slow': 2}),
    ('AC', 'period_signal', 0, {'period_signal': 1}),
    ('ADL', 'ma_period', 0, {'ma_period': 1}),
    ('ADX', 'period', 0, {'period': 1}),
    ('ADX', 'smooth', 0, {'smooth': 1}),
    ('ATR', 'smooth', 0, {'smooth': 1}),
    ('Aroon', 'period', 0, {'period': 1}),
    ('Awesome', 'period_fast', 0, {'period_fast': 1, 'period_slow': 2}),
    ('Awesome', 'period_slow', 0, {'period_fast': 1, 'period_slow': 2}),
    ('BBTrend', 'period_short', 0, {'period_short': 1}),
    ('BBTrend', 'period_long', 0, {'period_long': 1}),
    ('BBTrend', 'deviation', 0.0005, {'deviation': 0.001}),
    ('BBW', 'period', 0, {'period': 1}),
    ('BBW', 'highest_expansion_length', -1, {'highest_expansion_length': 0}),
    ('BBW', 'lowest_contraction_length', -1, {'lowest_contraction_length': 0}),
    ('BollingerBands', 'period', 0, {'period': 1}),
    ('CCI', 'period', 0, {'period': 1}),
    ('CHOP', 'period', 1, {'period': 2}),
    ('CMF', 'period', 0, {'period': 1}),
    ('Chandelier', 'period', 0, {'period': 1}),
    ('DonchianChannels', 'period', 0, {'period': 1}),
    ('EMA', 'period', 0, {'period': 1}),
    ('FibonacciRetracement', 'deviation', -0.5, {'deviation': 0}),
    ('FibonacciRetracement', 'pivot_legs', 1, {'pivot_legs': 2}),
    ('HV', 'period', 0, {'period': 1}),
    ('Ichimoku', 'period_short', 0, {'period_short': 1}),
    ('Ichimoku', 'period_mid', 0, {'period_mid': 1}),
    ('Ichimoku', 'period_long', 0, {'period_long': 1}),
    ('Keltner', 'period', 0, {'period': 1}),
    ('Keltner', 'period_atr', 0, {'period_atr': 1}),
    ('MA', 'period', 0, {'period': 1}),
    ('MACD', 'period_short', 0, {'period_short': 1}),
    ('MACD', 'period_long', 0, {'period_short': 1, 'period_long': 2}),
    ('MACD', 'period_signal', 0, {'period_signal': 1}),
    ('MFI', 'period', 0, {'period': 1}),
    ('MOM', 'period', 0, {'period': 1}),
    ('PPO', 'period_short', 0, {'period_short': 1}),
    ('PPO', 'period_long', 0, {'period_short': 1, 'period_long': 2}),
    ('PPO', 'period_signal', -1, {'period_signal': 0}),
    ('ROC', 'period', 0, {'period': 1}),
    ('ROC', 'ma_period', 0, {'ma_period': 1}),
    ('RSI', 'period', 0, {'period': 1}),
    ('SMA', 'period', 0, {'period': 1}),
    ('StdDev', 'period', 0, {'period': 1}),
    ('StochRSI', 'period_rsi', 0, {'period_rsi': 1}),
    ('StochRSI', 'period_stoch', 0, {'period_stoch': 1}),
    ('StochRSI', 'smooth_k', 0, {'smooth_k': 1}),
    ('StochRSI', 'smooth_d', -1, {'smooth_d': 0}),
    ('Stochastic', 'period', 0, {'period': 1}),
    ('Stochastic', 'period_d', 0, {'period_d': 1}),
    ('Stochastic', 'smooth', 0, {'smooth': 1}),
    ('Supertrend', 'period', 0, {'period': 1}),
    ('TEMA', 'period', 0, {'period': 1}),
    ('TRIX', 'period', 0, {'period': 1}),
    ('UO', 'period_fast', 0, {'period_fast': 1}),
    ('UO', 'period_mid', 0, {'period_mid': 1}),
    ('UO', 'period_slow', 0, {'period_slow': 1}),
    ('VWMA', 'period', 0, {'period': 1}),
    ('VolumeOsc', 'period_short', 0, {'period_short': 1}),
    ('VolumeOsc', 'period_long', 0, {'period_short': 1, 'period_long': 2}),
    ('WMA', 'period', 0, {'period': 1}),
    ('WilliamsR', 'period', 0, {'period': 1}),
    ('ZigZag', 'pivot_legs', 1, {'pivot_legs': 2}),
]

ORDER_RELATIONS = [
    # indicator, relation owner, op, pairs that must be rejected, pairs that must be accepted
    ('AC', 'lt', [(34, 34), (40, 34)], [(5, 34), (1, 2)]),
    ('Awesome', 'lt', [(34, 34), (40, 34)], [(5, 34), (1, 2)]),
    ('MACD', 'lt', [(26, 26), (30, 26)], [(12, 26), (1, 2)]),
    ('VolumeOsc', 'lt', [(10, 10), (12, 10)], [(5, 10), (1, 2)]),
    ('PPO', 'gt', [(12, 12), (5, 12)], [(26, 12), (2, 1)]),
    ('ParabolicSAR', 'lte', [(0.3, 0.2)], [(0.2, 0.2), (0.02, 0.2)]),
]

# Arguments a real call needs in addition to the parameter under test on the 96-bar hourly frame.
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

# A lower timeframe aggregates a second series, so these two are covered against a dedicated source
# in tests/drawing_metadata/test_public_metadata.py instead of the single-series offline pool. Their
# own bounds are exercised there too: the divisor of both is checked below 1 and on it with a real
# 1h/1m and 1M/1d pair in tests/core/test_indicator_bounds.py.
NEEDS_A_LOWER_TIMEFRAME = ('OHLCVM', 'VolumeClusters')

LOWER_TIMEFRAME_MINIMUM = {key for key in INCLUSIVE_MINIMUM if key[0] in NEEDS_A_LOWER_TIMEFRAME}

MISSING = object()


def catalog():
    return lti.metadata()


def frame(rows=96):
    from core.inputs import frame as make_frame
    return make_frame(rows)


def pool_of(rows=96):
    return lti.Indicators(frame(rows), print_log=False)


def public_parameters(name):
    # The real call form: the module function behind any __wrapped__ alias, minus the pool protocol.
    module = importlib.import_module(f'live_trading_indicators.indicators_set.{name}')
    function = module.get_indicator_out
    while hasattr(function, '__wrapped__'):
        function = function.__wrapped__

    parameters = list(inspect.signature(function).parameters.values())
    assert [parameter.name for parameter in parameters[:3]] == ['indicators', 'symbol', 'timeframe'], name
    settings = parameters[3:]
    if settings and settings[0].name == 'out_for_grow':
        settings = settings[1:]
    else:
        assert [parameter.name for parameter in settings[:2]] == ['time_begin', 'time_end'], name
        settings = settings[2:]

    return {parameter.name: parameter for parameter in settings
            if parameter.kind is not inspect.Parameter.VAR_KEYWORD}


def parse_signature(text):
    # "Name(a=1, b='x')" -> [('a', 1), ('b', 'x')]; a bare argument keeps the MISSING marker.
    head, _, tail = text.strip().partition('(')
    assert tail.endswith(')'), text
    arguments = ast.parse(f'def _probe({tail[:-1]}): pass').body[0].args
    defaults = [ast.literal_eval(node) for node in arguments.defaults]
    names = [argument.arg for argument in arguments.args]
    offset = len(names) - len(defaults)
    assert offset >= 0, text

    return head, [(name, defaults[index - offset] if index >= offset else MISSING)
                  for index, name in enumerate(names)]


def forecast(record, **overrides):
    """The series the record promises after defaults, resolved as a client would."""
    values = {name: spec['default'] for name, spec in record['parameter_specs'].items() if 'default' in spec}
    values.update(overrides)

    def holds(condition):
        actual = values[condition['parameter']]
        if condition['op'] == 'is_null':
            return actual is None
        if condition['op'] == 'not_null':
            return actual is not None
        assert condition['op'] == 'gt', condition
        return actual > condition['value']

    return [entry['name'] for entry in record['output_series']
            if 'when' not in entry or holds(entry['when'])]


def wilder_average(values, period):
    """Independent seed-and-carry average: the mean of the first window, then 1/period weighting."""
    result = np.full(len(values), np.nan)
    if len(values) < period:
        return result

    result[period - 1] = values[:period].mean()
    for index in range(period, len(values)):
        result[index] = values[index] / period + result[index - 1] * (1 - 1 / period)

    return result


# ------------------------------------------------------------------ the public surface

def test_metadata_returns_the_whole_builtin_catalog():
    names = lti.indicators_list()
    records = catalog()

    assert isinstance(records, dict)
    assert list(records) == names
    assert len(names) == 46
    assert {'ADL', 'MACD', 'ZigZag', 'VolumeClusters'} <= set(records)


@pytest.mark.parametrize('name', lti.indicators_list())
def test_every_record_has_the_common_shape(name):
    record = catalog()[name]

    assert list(record) == list(RECORD_KEYS)
    assert record['schema_version'] == 1
    assert record['name'] == name
    assert isinstance(record['signature'], str) and record['signature'].startswith(f'{name}(')
    assert record['description'] and record['description'].strip() == record['description']
    assert '\n' not in record['description']

    assert isinstance(record['parameters'], list)
    assert list(record['parameter_specs']) == record['parameters']
    assert isinstance(record['output_series'], list) and record['output_series']

    for spec in record['parameter_specs'].values():
        assert set(spec) <= SPEC_KEYS, spec
        assert spec['type'] in ('boolean', 'integer', 'number', 'string', 'timeframe'), spec

    published = [entry['name'] for entry in record['output_series']]
    assert len(published) == len(set(published)), published


@pytest.mark.parametrize('name', lti.indicators_list())
def test_every_record_serializes_to_strict_json(name):
    records = catalog()

    assert json.loads(json.dumps(records[name], allow_nan=False)) == records[name]
    assert json.dumps(records, allow_nan=False)


@pytest.mark.parametrize('name', lti.indicators_list())
def test_metadata_selects_the_same_record_by_name(name):
    assert lti.metadata(name) == catalog()[name]


@pytest.mark.parametrize(('name', 'arguments'), [
    ('MA', {'period': 5}),
    ('MA', {'period': 5, 'ma_type': 'ema'}),
    ('MA', {'period': 5, 'ma_type': 'mmaw'}),
    ('SMA', {'period': 5}),
    ('Awesome', {}),
    ('Awesome', {'normalized': True}),
])
def test_a_result_name_selects_the_record_of_the_called_indicator(pool, name, arguments):
    # `lti.metadata(out.name)` is how a client describes a result it was handed, so the string a
    # result carries must be the key of the record of that very call. The full catalog sweep,
    # repeats, slices and copies are in tests/core/test_result_names.py.
    out = getattr(pool, name)(**arguments)

    assert out.name == name
    assert lti.metadata(out.name) == catalog()[name]


@pytest.mark.parametrize('name', ['Nope', 'adl', 'ADL ', '', 'ADL.py', 'core.custom_double'])
def test_an_unknown_name_raises_key_error_with_that_name(name):
    with pytest.raises(KeyError) as error:
        lti.metadata(name)

    assert error.value.args == (name,)


@pytest.mark.parametrize('name', [5, None, 2.5, True, ['ADL'], {'name': 'ADL'}, Timeframe.t1h])
def test_a_name_of_the_wrong_type_raises_type_error(name):
    with pytest.raises(TypeError):
        lti.metadata(name)


def test_client_edits_never_reach_the_catalog():
    original = catalog()

    records = lti.metadata()
    records['ADL']['parameters'].append('injected')
    records['ADL']['parameter_specs']['ma_type']['enum'].append('injected')
    records['ADL']['output_series'].pop()
    records['ADL']['output_series'].append({'name': 'injected'})
    records['ZigZag']['parameter_specs'].clear()
    del records['OBV']

    assert lti.metadata() == original
    assert lti.metadata('ADL') == original['ADL']
    assert lti.metadata('ZigZag') == original['ZigZag']

    record = lti.metadata('BBW')
    record['output_series'][0]['when'] = {'parameter': 'injected', 'op': 'not_null'}
    assert lti.metadata('BBW') == original['BBW']


def test_each_answer_is_a_fresh_copy():
    first, second = lti.metadata(), lti.metadata()

    assert first is not second
    assert first['ADL'] is not second['ADL']
    assert first['ADL']['output_series'] is not second['ADL']['output_series']
    assert (first['MA']['parameter_specs']['ma_type']['enum']
            is not second['MA']['parameter_specs']['ma_type']['enum'])


def test_reading_a_cached_catalog_touches_no_io(monkeypatch):
    records = catalog()

    def deny(*args, **kwargs):
        raise AssertionError('a catalog read may not touch the outside world')

    for owner, attributes in [(builtins, ('open',)), (io, ('open',)),
                              (os, ('open', 'listdir', 'scandir')), (sqlite3, ('connect',)),
                              (socket, ('socket', 'create_connection', 'getaddrinfo'))]:
        for attribute in attributes:
            monkeypatch.setattr(owner, attribute, deny)
    monkeypatch.setattr(lti, 'Indicators', deny)

    assert lti.metadata() == records
    assert lti.metadata('PPO') == records['PPO']


def test_the_first_catalog_request_needs_no_configuration_and_writes_nothing(tmp_path):
    package = Path(lti.__file__).parent
    script = '\n'.join((
        'import json, socket, sqlite3, sys',
        '',
        'def deny(*args, **kwargs):',
        "    raise AssertionError('the catalog must stay offline')",
        '',
        'import live_trading_indicators as lti',
        f"assert lti.__file__ == {str(package / '__init__.py')!r}, lti.__file__",
        'socket.socket = socket.create_connection = socket.getaddrinfo = deny',
        'sqlite3.connect = deny',
        'lti.Indicators = deny',
        '',
        'records = lti.metadata()',
        "assert len(records) == len(lti.indicators_list()) == 46, len(records)",
        "assert records['ADL'] == lti.metadata('ADL')",
        'assert json.dumps(records, allow_nan=False)',
        "assert records['MA']['parameter_specs']['period'].get('default', 'unset') == 'unset'",
        "print('CATALOG-OK')",
    ))

    environment = dict(os.environ, HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path / 'cache'),
                       XDG_DATA_HOME=str(tmp_path / 'data'), PYTHONDONTWRITEBYTECODE='1',
                       PYTHONPATH=str(package.parent))
    environment.pop('PYTEST_DISABLE_PLUGIN_AUTOLOAD', None)

    def listing():
        return sorted(path.relative_to(package).as_posix() for path in package.rglob('*'))

    before = listing()
    result = subprocess.run([sys.executable, '-c', script], env=environment, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert 'CATALOG-OK' in result.stdout
    assert listing() == before, 'building the catalog wrote into the package'
    assert not (tmp_path / '.lti').exists(), 'building the catalog created a configuration'


# ----------------------------------------------------- signature, help text and defaults

@pytest.mark.parametrize('name', lti.indicators_list())
def test_record_signature_is_the_real_call_form(name):
    settings = public_parameters(name)
    head, documented = parse_signature(catalog()[name]['signature'])

    assert head == name
    assert [parameter_name for parameter_name, _ in documented] == list(settings), name
    for parameter_name, default in documented:
        real = settings[parameter_name].default
        if default is MISSING:
            assert real is inspect.Parameter.empty, (name, parameter_name)
        else:
            assert type(default) is type(real), (name, parameter_name)
            assert default == real, (name, parameter_name)


@pytest.mark.parametrize('name', lti.indicators_list())
def test_protocol_and_source_arguments_never_enter_the_catalog(name):
    record = catalog()[name]
    excluded = {'indicators', 'symbol', 'timeframe', 'out_for_grow', 'time_begin', 'time_end', 'kwargs'}

    assert not excluded & set(record['parameters']), (name, record['parameters'])
    assert not excluded & {parameter_name for parameter_name, _ in parse_signature(record['signature'])[1]}


@pytest.mark.parametrize('name', lti.indicators_list())
def test_the_docstring_headline_is_the_record_signature(name):
    module = importlib.import_module(f'live_trading_indicators.indicators_set.{name}')

    assert module.__doc__.strip().splitlines()[0] == catalog()[name]['signature']


@pytest.mark.parametrize('name', NO_SETTINGS)
def test_indicators_without_settings_publish_an_empty_form(name):
    record = catalog()[name]

    assert record['parameters'] == []
    assert record['parameter_specs'] == {}
    assert record['signature'] == f'{name}()'


@pytest.mark.parametrize(('name', 'arguments'), REQUIRED_ARGUMENTS.items())
def test_required_arguments_have_no_default_and_must_be_given(name, arguments):
    record = catalog()[name]

    for argument in arguments:
        assert 'default' not in record['parameter_specs'][argument], (name, argument)
    assert [argument for argument in record['parameters']
            if 'default' not in record['parameter_specs'][argument]] == list(arguments)

    with pytest.raises(TypeError):
        getattr(pool_of(), name)()


@pytest.mark.parametrize(('name', 'argument'), sorted(DEFAULT_LITERALS))
def test_default_literals_keep_their_exact_kind(name, argument):
    expected_type, expected_value = DEFAULT_LITERALS[(name, argument)]
    default = catalog()[name]['parameter_specs'][argument]['default']

    assert type(default) is expected_type
    assert default == expected_value


def test_description_text_comes_from_the_module_docstring():
    for name, record in catalog().items():
        module = importlib.import_module(f'live_trading_indicators.indicators_set.{name}')
        prose = ' '.join(line.strip() for line in module.__doc__.strip().splitlines()[1:] if line.strip())

        assert prose.startswith(record['description'].rstrip('.')), name
        assert record['description'] in prose, name


# ----------------------------------------------------------------- enums and value domains

def test_moving_average_enums_are_the_real_dispatcher_members():
    expected = [member.name for member in MA_Type]
    assert expected == ['ema', 'sma', 'mma', 'ema0', 'mma0', 'wma', 'emaw', 'mmaw']

    enumerated = {(name, argument)
                  for name, record in catalog().items()
                  for argument, spec in record['parameter_specs'].items()
                  if spec.get('enum') == expected}

    assert enumerated == {
        ('ADL', 'ma_type'), ('ADX', 'ma_type'), ('ATR', 'ma_type'),
        ('Awesome', 'ma_type_fast'), ('Awesome', 'ma_type_slow'),
        ('BBW', 'ma_type'), ('BollingerBands', 'ma_type'), ('Keltner', 'ma_type'),
        ('Keltner', 'ma_type_atr'), ('MA', 'ma_type'), ('MACD', 'ma_type'),
        ('MACD', 'ma_type_signal'), ('PPO', 'ma_type'), ('PPO', 'ma_type_signal'), ('ROC', 'ma_type'),
        ('RSI', 'ma_type'), ('Stochastic', 'ma_type'), ('Supertrend', 'ma_type'), ('VolumeOsc', 'ma_type'),
    }
    assert enumerated
    for member in expected:
        assert MA_Type.cast(member).name == member


def test_value_enums_are_the_ohlcv_fields_a_source_parameter_can_select():
    expected = list(OHLCV_OUTPUTS)
    assert expected == ['open', 'high', 'low', 'close', 'volume']

    declared = {(name, argument)
                for name, record in catalog().items()
                for argument, spec in record['parameter_specs'].items()
                if argument == 'value'}
    assert declared == {
        ('BBTrend', 'value'), ('BBW', 'value'), ('BollingerBands', 'value'), ('EMA', 'value'),
        ('MA', 'value'), ('MACD', 'value'), ('MOM', 'value'), ('PPO', 'value'), ('ROC', 'value'),
        ('RSI', 'value'), ('SMA', 'value'), ('StdDev', 'value'), ('StochRSI', 'value'),
        ('TEMA', 'value'), ('TRIX', 'value'), ('VWMA', 'value'), ('WMA', 'value'),
    }

    for name, record in catalog().items():
        for argument, spec in record['parameter_specs'].items():
            if argument == 'value':
                assert spec['enum'] == expected, (name, argument)

        for entry in record['output_series']:
            if 'source_parameter' not in entry:
                continue
            selected = record['parameter_specs'][entry['source_parameter']]
            assert selected.get('enum') == expected, (name, entry)
            assert 'unit' not in entry, (name, entry)


@pytest.mark.parametrize('name', sorted({name for name, record in catalog().items()
                                         if 'value' in record['parameter_specs']}))
def test_every_declared_source_field_is_accepted_by_a_real_call(pool, name):
    base = dict(BASE_ARGUMENTS.get(name, {}))

    for value in list(OHLCV_OUTPUTS):
        out = getattr(pool, name)(**base, value=value)
        assert out.series_names(), (name, value)


def test_an_undeclared_source_field_is_rejected_where_the_entry_checks_it(pool):
    for name, arguments in [('MOM', {'period': 5}), ('PPO', {}), ('StdDev', {'period': 10}),
                            ('BBTrend', {}), ('StochRSI', {})]:
        with pytest.raises(lti.LTIExceptionBadParameterValue):
            getattr(pool, name)(**arguments, value='nope')


@pytest.mark.parametrize('name', ['MA', 'ADL', 'PPO', 'Stochastic', 'ATR'])
def test_every_moving_average_type_reaches_the_real_dispatcher(pool, name):
    for ma_type in [member.name for member in MA_Type]:
        arguments = dict(BASE_ARGUMENTS.get(name, {}))
        if name == 'ADL':
            arguments['ma_period'] = 14
        arguments['ma_type'] = ma_type

        out = getattr(pool, name)(**arguments)
        assert out.series_names(), (name, ma_type)

    with pytest.raises(ValueError):
        pool.RSI(period=7, ma_type='no-such-average')


def test_timeframe_enums_are_the_real_timeframe_members():
    all_names = [member.name[1:] for member in Timeframe]
    intraday = [member.name[1:] for member in Timeframe if not member.is_calendar]

    assert catalog()['PivotPoints']['parameter_specs']['pivot_timeframe']['enum'] == all_names
    assert catalog()['PivotPoints']['parameter_specs']['pivot_timeframe']['default'] == '1d'

    for name in NEEDS_A_LOWER_TIMEFRAME:
        spec = catalog()[name]['parameter_specs']['timeframe_low']
        assert spec['enum'] == intraday
        assert all(Timeframe.cast(value).is_calendar is False for value in intraday)


def test_zigzag_type_enum_follows_the_real_accepted_set(pool):
    spec = catalog()['ZigZag']['parameter_specs']['type']

    assert spec['enum'] == ['high_low', 'open', 'high', 'low', 'close']
    assert spec['default'] == 'high_low'

    for rejected in ('volume', 'nope', ''):
        with pytest.raises(lti.LTIExceptionBadParameterValue):
            pool.ZigZag(type=rejected)


def test_stddev_ddof_enum_is_the_population_and_the_sample_value(pool):
    spec = catalog()['StdDev']['parameter_specs']['ddof']
    assert spec == {'type': 'integer', 'enum': [0, 1], 'default': 0}

    population, sample = pool.StdDev(period=10, ddof=0), pool.StdDev(period=10, ddof=1)
    with pytest.raises(lti.LTIExceptionBadParameterValue):
        pool.StdDev(period=10, ddof=2)

    assert not np.array_equal(population.stddev[20:], sample.stddev[20:])


def test_the_chop_offset_is_signed_and_unbounded(pool):
    spec = catalog()['CHOP']['parameter_specs']['offset']
    assert spec == {'type': 'integer', 'default': 0}
    assert 'minimum' not in spec and 'exclusive_minimum' not in spec

    shifted = pool.CHOP(period=14, offset=-2)
    base = pool.CHOP(period=14, offset=0)
    np.testing.assert_array_equal(shifted.chop[:-2], base.chop[2:])


# ------------------------------------------------------------- bounds and null handling

@pytest.fixture
def pool():
    return pool_of()


def test_the_catalog_claims_exactly_these_bounds():
    inclusive = {(name, argument): spec['minimum']
                 for name, record in catalog().items()
                 for argument, spec in record['parameter_specs'].items()
                 if 'minimum' in spec}
    exclusive = {(name, argument): spec['exclusive_minimum']
                 for name, record in catalog().items()
                 for argument, spec in record['parameter_specs'].items()
                 if 'exclusive_minimum' in spec}

    assert inclusive == INCLUSIVE_MINIMUM
    assert exclusive == EXCLUSIVE_MINIMUM
    asserted = {(name, argument) for name, argument, _, _ in BOUND_CASES} | set(LOWER_TIMEFRAME_MINIMUM)
    assert asserted == set(INCLUSIVE_MINIMUM)
    assert {name for name, _ in LOWER_TIMEFRAME_MINIMUM} == set(NEEDS_A_LOWER_TIMEFRAME)


@pytest.mark.parametrize(('name', 'argument', 'rejected', 'legal'), BOUND_CASES)
def test_declared_minimum_matches_the_public_check(pool, name, argument, rejected, legal):
    # One merged call form: the case has to be able to replace the companion argument of the base.
    base = dict(BASE_ARGUMENTS.get(name, {}))

    with pytest.raises(lti.LTIExceptionBadParameterValue) as error:
        getattr(pool, name)(**{**base, argument: rejected})
    assert argument in str(error.value)

    getattr(pool, name)(**{**base, **legal})


@pytest.mark.parametrize(('name', 'argument'), sorted(EXCLUSIVE_MINIMUM))
def test_declared_exclusive_minimum_matches_the_public_check(pool, name, argument):
    spec = catalog()[name]['parameter_specs'][argument]
    assert spec['exclusive_minimum'] == 0

    with pytest.raises(lti.LTIExceptionBadParameterValue) as error:
        getattr(pool, name)(**{argument: 0})
    assert argument in str(error.value)

    getattr(pool, name)(**{argument: 0.5})


@pytest.mark.parametrize(('name', 'argument', 'dropped'), [
    ('ADL', 'ma_period', 'adl_smooth'),
    ('ZigZag', 'pivot_legs', 'pivot_highs'),
])
def test_nullable_parameters_turn_their_optional_part_off(pool, name, argument, dropped):
    spec = catalog()[name]['parameter_specs'][argument]

    assert spec['nullable'] is True and spec['default'] is None
    assert dropped not in getattr(pool, name)(**{argument: None}).data


def test_only_the_documented_parameters_are_nullable():
    declared = {(name, argument)
                for name, record in catalog().items()
                for argument, spec in record['parameter_specs'].items()
                if spec.get('nullable')}

    assert declared == {('ADL', 'ma_period'), ('ADX', 'smooth'),
                        ('BollingerBands', 'deviation_up'), ('BollingerBands', 'deviation_down'),
                        ('HV', 'bars_per_year'), ('ZigZag', 'pivot_legs')}


def test_adx_smooth_none_inherits_the_period(pool):
    inherited = pool.ADX(period=7)
    explicit = pool.ADX(period=7, smooth=7)
    other = pool.ADX(period=7, smooth=3)

    for field in ('adx', 'p_di', 'm_di'):
        np.testing.assert_array_equal(inherited.data[field], explicit.data[field])
    assert not np.array_equal(inherited.adx, other.adx, equal_nan=True)

    spec = catalog()['ADX']['parameter_specs']['smooth']
    assert spec['null_means'] == {'parameter': 'period'}
    assert spec['minimum'] == 1 and spec['nullable'] is True


def test_bollinger_bands_sides_inherit_the_general_deviation(pool):
    specs = catalog()['BollingerBands']['parameter_specs']
    assert specs['deviation_up']['null_means'] == {'parameter': 'deviation'}
    assert specs['deviation_down']['null_means'] == {'parameter': 'deviation'}

    symmetric = pool.BollingerBands(period=10, deviation=3)
    written = pool.BollingerBands(period=10, deviation=2, deviation_up=3, deviation_down=3)
    for field in ('mid_line', 'up_line', 'down_line'):
        np.testing.assert_array_equal(symmetric.data[field], written.data[field])

    one_side = pool.BollingerBands(period=10, deviation=2, deviation_up=4)
    historical = pool.BollingerBands(period=10, deviation=2)
    assert not np.array_equal(one_side.up_line, historical.up_line, equal_nan=True)
    np.testing.assert_array_equal(one_side.down_line, historical.down_line)


def test_hv_bars_per_year_none_follows_the_call_timeframe(pool):
    hourly = pool.HV(period=10, bars_per_year=None)

    assert np.isfinite(hourly.hv[30:]).any()
    assert catalog()['HV']['parameter_specs']['bars_per_year']['null_means'] == {'parameter': 'timeframe'}


# --------------------------------------------------------------------------- relations

def test_the_catalog_declares_exactly_the_enforced_relations():
    declared = {(name, argument, relation['op'], tuple(relation['parameters']))
                for name, record in catalog().items()
                for argument, spec in record['parameter_specs'].items()
                for relation in spec.get('relations', ())}

    assert declared == {
        ('AC', 'period_fast', 'lt', ('period_fast', 'period_slow')),
        ('Awesome', 'period_fast', 'lt', ('period_fast', 'period_slow')),
        ('MACD', 'period_short', 'lt', ('period_short', 'period_long')),
        ('OHLCVM', 'timeframe_low', 'divides', ('timeframe_low', 'timeframe')),
        ('OHLCVM', 'bars_on_bins', 'two_bins_min', ('bars_on_bins', 'timeframe_low', 'timeframe')),
        ('PPO', 'period_long', 'gt', ('period_long', 'period_short')),
        ('ParabolicSAR', 'start', 'lte', ('start', 'maximum')),
        ('PivotPoints', 'pivot_timeframe', 'nests', ('pivot_timeframe', 'timeframe')),
        ('VolumeClusters', 'timeframe_low', 'divides', ('timeframe_low', 'timeframe')),
        ('VolumeClusters', 'bars_on_bins', 'two_bins_min',
         ('bars_on_bins', 'timeframe_low', 'timeframe')),
        ('VolumeOsc', 'period_short', 'lt', ('period_short', 'period_long')),
    }


@pytest.mark.parametrize(('name', 'op', 'rejected_pairs', 'accepted_pairs'), ORDER_RELATIONS)
def test_declared_order_relation_is_enforced(pool, name, op, rejected_pairs, accepted_pairs):
    relations = [relation
                 for spec in catalog()[name]['parameter_specs'].values()
                 for relation in spec.get('relations', ())
                 if relation['op'] == op]
    assert len(relations) == 1, (name, relations)
    parameters = relations[0]['parameters']

    base = dict(BASE_ARGUMENTS.get(name, {}))
    for rejected in rejected_pairs:
        with pytest.raises(lti.LTIExceptionBadParameterValue):
            getattr(pool, name)(**{**base, **dict(zip(parameters, rejected))})

    for accepted in accepted_pairs:
        getattr(pool, name)(**{**base, **dict(zip(parameters, accepted))})


def test_pivot_timeframe_relation_is_the_utc_grid_nesting(pool):
    for accepted in ('1h', '2h', '4h', '12h', '1d', '1w', '1M', '3M', '1Y'):
        pool.PivotPoints(pivot_timeframe=accepted)
    for rejected in ('30m', '15m', '10m', '1s'):
        with pytest.raises(lti.LTIExceptionBadParameterValue):
            pool.PivotPoints(pivot_timeframe=rejected)


def test_every_reference_in_the_catalog_resolves():
    for name, record in catalog().items():
        names = set(record['parameters']) | {'timeframe'}

        for argument, spec in record['parameter_specs'].items():
            if 'when' in spec:
                assert spec['when']['parameter'] in names - {argument}, (name, argument)
            if 'null_means' in spec:
                assert spec['null_means']['parameter'] in names - {argument}, (name, argument)
            for relation in spec.get('relations', ()):
                assert set(relation['parameters']) <= names, (name, argument)
                assert argument in relation['parameters'], (name, argument)

        for entry in record['output_series']:
            if 'when' in entry:
                assert entry['when']['parameter'] in names, (name, entry)


# ---------------------------------------------------------- forecast against real results

@pytest.mark.parametrize('name', lti.indicators_list())
def test_the_forecast_matches_the_actual_result_with_default_settings(pool, name, request):
    record = catalog()[name]
    promised = forecast(record)
    if name in NEEDS_A_LOWER_TIMEFRAME:
        indicators, source = request.getfixturevalue('lower_timeframe_pool')
        assert not source.requests
        out = getattr(indicators, name)(SYMBOL, '1h')

        assert out.data['parameters'] == {'timeframe_low': '1m', 'bars_on_bins': 5}
        assert any(read.symbol == SYMBOL and read.timeframe == '1m' and read.response_rows > 0
                   for read in source.requests)
        traded = out.volume > 0
        expected_hours = np.datetime64(START, 'ms') + np.arange(HOURS) * np.timedelta64(1, 'h')
        np.testing.assert_array_equal(out.time[traded], expected_hours)
        peak_prices = out.mv_price[traded]
        assert np.isfinite(peak_prices).all() and np.ptp(peak_prices) > 0
    else:
        out = getattr(pool, name)(**BASE_ARGUMENTS.get(name, {}))

    assert sorted(out.series_names()) == sorted(promised), name
    assert sorted(out.drawing_metadata()['series']) == sorted(promised), name

    part = out[: max(len(out) - 1, 1)]
    assert sorted(part.series_names()) == sorted(promised), name
    assert sorted(out.copy().series_names()) == sorted(promised), name


@pytest.mark.parametrize(('name', 'off', 'on'), [
    ('ADL', {'ma_period': None}, {'ma_period': 14}),
    ('PPO', {'period_signal': 0}, {'period_signal': 9}),
    ('StochRSI', {'smooth_d': 0}, {'smooth_d': 3}),
    ('ZigZag', {'pivot_legs': None}, {'pivot_legs': 10}),
])
def test_the_switch_forecast_matches_the_actual_result(pool, name, off, on):
    record = catalog()[name]
    base = dict(BASE_ARGUMENTS.get(name, {}))

    out = getattr(pool, name)(**base, **off)
    assert sorted(out.series_names()) == sorted(forecast(record, **off)), (name, off)

    switched = getattr(pool, name)(**base, **on)
    assert sorted(switched.series_names()) == sorted(forecast(record, **on)), (name, on)
    assert set(out.series_names()) < set(switched.series_names()), (name, off)


def test_bbw_switches_are_independent(pool):
    record = catalog()['BBW']

    both = pool.BBW(period=10, highest_expansion_length=3, lowest_contraction_length=2)
    assert sorted(both.series_names()) == sorted(forecast(record, highest_expansion_length=3,
                                                          lowest_contraction_length=2))

    only_high = pool.BBW(period=10, highest_expansion_length=3, lowest_contraction_length=0)
    assert sorted(only_high.series_names()) == sorted(forecast(record, highest_expansion_length=3,
                                                               lowest_contraction_length=0))

    only_low = pool.BBW(period=10, highest_expansion_length=0, lowest_contraction_length=2)
    assert sorted(only_low.series_names()) == sorted(forecast(record, highest_expansion_length=0,
                                                              lowest_contraction_length=2))

    assert sorted(both.series_names()) == ['bbw', 'highest_expansion', 'lowest_contraction']
    assert sorted(only_high.series_names()) == ['bbw', 'highest_expansion']
    assert sorted(only_low.series_names()) == ['bbw', 'lowest_contraction']

    off = pool.BBW(period=10, highest_expansion_length=0, lowest_contraction_length=0)
    assert sorted(off.series_names()) == ['bbw']


def test_adl_applicability_forecast_follows_the_ma_period(pool):
    record = catalog()['ADL']
    condition = {'parameter': 'ma_period', 'op': 'not_null'}
    assert record['parameter_specs']['ma_type']['when'] == condition
    assert [entry for entry in record['output_series'] if entry['name'] == 'adl_smooth'][0]['when'] == condition

    off = pool.ADL(ma_period=None)
    assert off.series_names() == ['adl']
    # While ma_period is off, ma_type is not applicable: the smoothing is never reached.
    pool.ADL(ma_period=None, ma_type='no-such-average')

    on = pool.ADL(ma_period=14, ma_type='mma')
    assert on.series_names() == ['adl', 'adl_smooth']
    np.testing.assert_allclose(on.adl_smooth, wilder_average(on.adl, 14), rtol=1e-12, atol=1e-12)


def test_a_series_of_only_nan_still_counts_as_present(pool):
    record = catalog()['StochRSI']
    assert forecast(record, smooth_d=3) == ['value_k', 'value_d']
    assert forecast(record, smooth_d=0) == ['value_k']

    tiny = lti.Indicators(frame(20), print_log=False)
    short = tiny.StochRSI(period_rsi=14, period_stoch=14, smooth_k=3, smooth_d=3)

    assert 'value_d' in short.series_names()
    assert np.isnan(short.value_d).all()
    assert 'value_d' in short.drawing_metadata()['series']


def test_zigzag_pivot_legs_forecasts_series_and_layers(pool):
    record = catalog()['ZigZag']
    classic = pool.ZigZag(delta=0.05)
    confirmed = pool.ZigZag(delta=0.05, pivot_legs=10)

    assert sorted(classic.series_names()) == sorted(forecast(record, pivot_legs=None))
    assert sorted(confirmed.series_names()) == sorted(forecast(record, pivot_legs=10))
    assert {'pivot_highs', 'pivot_lows'} <= set(confirmed.series_names())

    def line_roles(out):
        return [layer for layer in out.drawing_metadata()['layers']
                if layer['kind'] == 'line' and 'high' in layer and 'low' in layer]

    assert line_roles(confirmed) == [{'kind': 'line', 'id': 'zigzag',
                                      'high': 'pivot_highs', 'low': 'pivot_lows'}]
    assert not line_roles(classic)

    for part in (confirmed[:20], confirmed.copy()):
        assert sorted(part.series_names()) == sorted(confirmed.series_names())
        assert line_roles(part) == line_roles(confirmed)


# --------------------------------------------------------------- output declarations

@pytest.mark.parametrize('name', lti.indicators_list())
def test_output_series_keep_the_declared_result_format(name):
    module = importlib.import_module(f'live_trading_indicators.indicators_set.{name}')
    declared = OHLCV_DRAWING.output_series() if name == 'OHLCV' else module.OUTPUT_SERIES

    published = [{key: entry[key] for key in ('name', 'type', 'range')}
                 for entry in catalog()[name]['output_series']]

    assert published[:len(declared)] == list(declared), name
    for entry in catalog()[name]['output_series'][len(declared):]:
        assert 'when' in entry, (name, entry)

    for entry in catalog()[name]['output_series']:
        assert set(entry) <= OUTPUT_KEYS, entry
        assert entry['type'] in ('price', 'none', 'as_source'), entry
        assert entry['range'] is None or entry['range'] == 'as_source' or set(entry['range']) == {'min', 'max'}
        assert type(entry['rank']) is int and entry['rank'] >= 1
        assert 'unit' not in entry or isinstance(entry['unit'], str)
        assert not ('unit' in entry and 'source_parameter' in entry), entry


def test_matrix_fields_are_published_with_their_rank():
    ranks = {entry['name']: entry['rank'] for entry in catalog()['VolumeClusters']['output_series']}

    assert ranks['clusters_price'] == 2 and ranks['clusters_volume'] == 2
    assert ranks['mv_price'] == 1 and ranks['open'] == 1
    assert [entry['name'] for entry in catalog()['VolumeClusters']['output_series']
            if entry['rank'] == 2] == ['clusters_price', 'clusters_volume']

    for name, record in catalog().items():
        if name != 'VolumeClusters':
            assert all(entry['rank'] == 1 for entry in record['output_series']), name


def test_a_source_parameter_decides_the_unit_of_a_selected_field(pool):
    for name in ('MA', 'BollingerBands', 'TEMA'):
        for entry in catalog()[name]['output_series']:
            if entry['name'] == 'z_score':
                assert entry['unit'] == 'index', entry
                continue
            assert entry.get('source_parameter') == 'value', (name, entry)
            assert 'unit' not in entry, (name, entry)

    assert pool.MA(period=3, value='volume').drawing_metadata()['series']['move_average']['unit'] == 'volume'
    assert pool.MA(period=3, value='close').drawing_metadata()['series']['move_average']['unit'] == 'price'


def test_atr_and_adx_publish_their_units_and_ranges():
    atr = {entry['name']: entry for entry in catalog()['ATR']['output_series']}
    adx = {entry['name']: entry for entry in catalog()['ADX']['output_series']}

    assert atr['atr']['unit'] == 'price' and atr['atrp']['unit'] == 'percent'
    assert adx['adx']['range'] == {'min': 0, 'max': 100} and adx['adx']['unit'] == 'index'


# ----------------------------------------------------------------------- series_names()

def test_series_names_report_the_actual_fields_of_result_copies_and_slices(pool):
    out = pool.ADL(ma_period=14)

    assert out.series_names() == ['adl', 'adl_smooth']
    assert out[:5].series_names() == ['adl', 'adl_smooth']
    assert out.copy().series_names() == ['adl', 'adl_smooth']

    off = pool.ADL(ma_period=None)
    assert off.series_names() == ['adl']
    assert off[10:].series_names() == ['adl']


def test_series_names_agree_with_the_drawing_projection(pool):
    for name in lti.indicators_list():
        if name in NEEDS_A_LOWER_TIMEFRAME:
            continue
        out = getattr(pool, name)(**BASE_ARGUMENTS.get(name, {}))
        for part in (out, out[: max(len(out) - 1, 1)], out.copy()):
            assert part.series_names() == list(part.drawing_metadata()['series']), name


def test_series_names_excludes_the_time_axis(pool):
    quotes = pool.OHLCV()

    assert quotes.series_names() == ['open', 'high', 'low', 'close', 'volume']
    assert 'time' not in quotes.series_names()


def test_series_names_reports_undeclared_fields_of_a_custom_indicator(pool):
    out = IndicatorData({
        'indicators': pool, 'name': 'Custom', 'symbol': 'FIX', 'timeframe': Timeframe.t1h,
        'time': pool.OHLCV().time[:6], 'label': 'no array', 'signal': np.arange(6, dtype=np.float64),
        'weights': np.ones(6), 'wide': np.ones((6, 2)),
    })

    assert out.series_names() == ['signal', 'weights', 'wide']
    assert out[:4].series_names() == ['signal', 'weights', 'wide']
    assert out.copy().series_names() == ['signal', 'weights', 'wide']
    assert out.drawing_metadata()['series']['wide']['rank'] == 2


def test_series_names_skips_axes_that_are_not_numeric_or_not_on_the_time_axis():
    from live_trading_indicators.indicator_data import TimeframeData

    data = TimeframeData({
        'time': pool_of().OHLCV().time[:5],
        'signal': np.arange(5, dtype=np.float64),
        'flag': np.zeros(5, dtype=bool),
        'note': np.array(['a'] * 5),
        'wide': np.ones((5, 3)),
        'cube': np.ones((2, 2, 2)),
    })

    assert data.series_names() == ['signal', 'wide']


def test_no_catalog_series_hides_a_result_attribute():
    reserved = {name for name in dir(IndicatorData) if not name.startswith('_')}
    series = {entry['name'] for record in catalog().values() for entry in record['output_series']}

    assert 'series_names' in reserved and 'data_keys' in reserved
    assert not series & reserved, series & reserved


def test_custom_series_names_field_keeps_attribute_access(tmp_path, monkeypatch):
    module = tmp_path / 'field_collision.py'
    module.write_text(
        'from live_trading_indicators import IndicatorData\n'
        'def get_indicator_out(indicators, symbol, timeframe, out_for_grow):\n'
        '    quotes = indicators.OHLCV.full_data(symbol, timeframe)\n'
        '    return IndicatorData(dict(indicators=indicators, parameters={},\n'
        '        name="field_collision", symbol=symbol, timeframe=timeframe,\n'
        '        time=quotes.time, series_names=2 * quotes.close))\n'
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    indicators = lti.Indicators(frame(), custom_indicators='', print_log=False)
    out = indicators.field_collision()
    expected = 2 * indicators.OHLCV().close
    try:
        for part, values in ((out, expected), (out[:4], expected[:4]), (out.copy(), expected)):
            assert part.series_names is part.data['series_names']
            np.testing.assert_array_equal(part.series_names, values)
            assert IndicatorData.series_names(part) == ['series_names']
        ordinary = indicators.MA(period=5)
        assert ordinary.series_names() == IndicatorData.series_names(ordinary) == ['move_average']
    finally:
        sys.modules.pop('field_collision', None)


def test_ppo_signal_average_applies_only_when_signal_is_enabled(pool):
    spec = catalog()['PPO']['parameter_specs']['ma_type_signal']
    assert spec['when'] == {'parameter': 'period_signal', 'op': 'gt', 'value': 0}

    off_sma = pool.PPO(period_signal=0, ma_type_signal='sma')
    off_ema = pool.PPO(period_signal=0, ma_type_signal='ema')
    assert off_sma.series_names() == off_ema.series_names() == ['ppo']
    np.testing.assert_array_equal(off_sma.ppo, off_ema.ppo)
    on_sma = pool.PPO(period_signal=9, ma_type_signal='sma')
    on_ema = pool.PPO(period_signal=9, ma_type_signal='ema')
    for field in ('signal', 'hist'):
        assert not np.array_equal(on_sma.data[field], on_ema.data[field], equal_nan=True)
    with pytest.raises(ValueError):
        pool.PPO(period_signal=0, ma_type_signal='not-a-moving-average')


def test_zigzag_type_description_offers_all_five_sources_in_both_modes():
    # The owner kept every price source in both modes, so the description states that instead of
    # reserving one mode for one value of type.
    record = catalog()['ZigZag']
    spec = record['parameter_specs']['type']

    assert spec['enum'] == ['high_low', 'open', 'high', 'low', 'close']
    assert spec['default'] == 'high_low'
    assert 'when' not in spec, 'a price source applies in both modes: no condition may restrict it'

    description = record['description']
    assert 'all five' in description
    assert 'pivot_legs=None' in description and 'pivot_legs set' in description
    for retired in ("use type='high_low' when", 'work only with', 'require pivot_legs'):
        assert retired not in description, f'the retired limitation is still published: {retired!r}'


@pytest.mark.parametrize(('pivot_legs', 'price_type'),
                         [(legs, name) for legs in (None, 10)
                          for name in ('high_low', 'open', 'high', 'low', 'close')])
def test_zigzag_documented_type_combinations_are_usable(pool, pivot_legs, price_type):
    record = catalog()['ZigZag']
    out = pool.ZigZag(pivot_legs=pivot_legs, type=price_type)
    expected = set(forecast(record, pivot_legs=pivot_legs))

    assert expected == ({'pivots', 'pivot_types'} if pivot_legs is None
                        else {'pivots', 'pivot_types', 'pivot_highs', 'pivot_lows'})
    assert set(out.series_names()) == expected
    assert set(out.drawing_metadata()['series']) == expected
