"""TASK-106: `lti.metadata(include_suggestions=True)` must offer four form start values only.

Expectations come from the approved TASK-106 contract, never from the implementation. A plain call
keeps the exact schema v1 answer a strict reader was given before, and each extended answer must
reduce to the mode it extends once only `suggested` is removed, key by key and in the same order.
A suggestion is a form hint, so every claim about it is re-read against the machine fields of the
same record and against a real offline call on a small local history.
"""
import builtins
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
import pandas as pd
import pytest

import live_trading_indicators as lti

SPEC_KEYS_V1 = frozenset(('type', 'nullable', 'default', 'enum', 'minimum', 'exclusive_minimum',
                          'null_means', 'when', 'relations'))

# The whole promise of the new mode: four integer windows and nothing else.
SUGGESTED = {('RSI', 'period'): 14, ('MACD', 'period_short'): 12,
             ('MACD', 'period_long'): 26, ('MACD', 'period_signal'): 9}

# Defaults that are real values a form must keep even though Python calls them false.
FALSY_DEFAULTS = {('ADX', 'smooth'): None, ('ADL', 'ma_period'): None, ('HV', 'bars_per_year'): None,
                  ('BollingerBands', 'deviation_up'): None, ('ZigZag', 'pivot_legs'): None,
                  ('Awesome', 'normalized'): False, ('ZigZag', 'end_points'): False,
                  ('CHOP', 'offset'): 0, ('StdDev', 'ddof'): 0}

MODES = [(desc, sugg) for desc in (False, True) for sugg in (False, True)]

MISSING = object()


def answer(include_descriptions=False, include_suggestions=False):
    return lti.metadata(include_descriptions=include_descriptions,
                        include_suggestions=include_suggestions)


def stripped(record, key):
    # A strict reader of the mode without that key: the same JSON, minus only that key.
    result = json.loads(json.dumps(record))
    for spec in result['parameter_specs'].values():
        spec.pop(key, None)

    return result


def all_suggestions(records):
    return {(name, parameter): spec['suggested']
            for name, record in records.items()
            for parameter, spec in record['parameter_specs'].items()
            if 'suggested' in spec}


def hour_frame(rows=96):
    # Ninety-six hourly bars that move: a rising drift plus a swing, so one window is not another.
    i = np.arange(rows)
    closing = 100.0 + 12.0 * np.sin(i / 5.0) + 0.35 * i
    opening = np.concatenate(([closing[0]], closing[:-1]))

    return pd.DataFrame({
        'time': np.datetime64('2024-03-01T00:00', 'ms') + i * np.timedelta64(60, 'm'),
        'open': opening, 'high': np.maximum(opening, closing) + 1.5,
        'low': np.minimum(opening, closing) - 1.5, 'close': closing,
        'volume': 1000.0 + 50.0 * (i % 9),
    })


def form_arguments(records, name):
    # The form model of a consumer: the signature default when the key is present, otherwise the
    # suggested start value, otherwise nothing at all so the user has to type it.
    values = {}
    for parameter, spec in records[name]['parameter_specs'].items():
        if 'default' in spec:
            values[parameter] = spec['default']
        elif 'suggested' in spec:
            values[parameter] = spec['suggested']

    return values


# ---------------------------------------------------------------------- the keyword itself

def test_include_suggestions_is_a_keyword_only_bool_off_by_default():
    parameters = inspect.signature(lti.metadata).parameters

    assert list(parameters) == ['name', 'include_descriptions', 'include_suggestions']
    keyword = parameters['include_suggestions']
    assert keyword.kind is inspect.Parameter.KEYWORD_ONLY
    assert keyword.default is False

    with pytest.raises(TypeError):
        lti.metadata('ADL', True, True)


@pytest.mark.parametrize('rejected', [1, 0, 1.0, None, 'True', '', np.bool_(True),
                                      np.int64(1), ('yes',), {'on': 1}])
def test_a_non_bool_suggestion_request_is_a_type_error(rejected):
    with pytest.raises(TypeError):
        lti.metadata(include_suggestions=rejected)


# --------------------------------------------------------------- plain output stays v1

def test_without_the_flag_and_with_false_the_answer_is_identical():
    without, with_false = lti.metadata(), lti.metadata(include_suggestions=False)

    assert json.dumps(without) == json.dumps(with_false)
    for name in lti.indicators_list():
        assert json.dumps(lti.metadata(name)) == json.dumps(lti.metadata(name, include_suggestions=False))

    for record in without.values():
        for spec in record['parameter_specs'].values():
            assert 'suggested' not in spec, spec


def test_plain_calls_never_leave_the_v1_spec_keys_in_either_other_mode():
    for name, record in lti.metadata(include_descriptions=True).items():
        for argument, spec in record['parameter_specs'].items():
            assert set(spec) <= SPEC_KEYS_V1 | {'description'}, (name, argument, spec)

    for name, record in lti.metadata(include_suggestions=True).items():
        for argument, spec in record['parameter_specs'].items():
            assert set(spec) <= SPEC_KEYS_V1 | {'suggested'}, (name, argument, spec)


# ------------------------------------------------------------- exactly four integers

def test_the_extended_catalog_offers_exactly_these_four_start_values():
    records = lti.metadata(include_suggestions=True)

    assert list(records) == lti.indicators_list()
    assert len(records) == 46
    assert sum(len(record['parameter_specs']) for record in records.values()) == 128
    assert all_suggestions(records) == SUGGESTED

    for (name, parameter), value in SUGGESTED.items():
        spec = records[name]['parameter_specs'][parameter]
        assert type(value) is int and value == SUGGESTED[(name, parameter)]
        assert spec['suggested'] == value
        assert type(spec['suggested']) is int, (name, parameter)
        assert not isinstance(spec['suggested'], (bool, np.bool_, float, np.floating, np.integer))


@pytest.mark.parametrize('name', lti.indicators_list())
def test_suggestions_are_offered_for_no_other_setting(name):
    record = lti.metadata(name, include_suggestions=True)
    expected = {pair: value for pair, value in SUGGESTED.items() if pair[0] == name}

    assert all_suggestions({name: record}) == expected


@pytest.mark.parametrize(('indicator', 'parameter'), sorted(SUGGESTED))
def test_every_suggestion_satisfies_the_machine_fields_of_the_same_setting(indicator, parameter):
    ordinary = lti.metadata(indicator)['parameter_specs'][parameter]
    extended = lti.metadata(indicator, include_suggestions=True)['parameter_specs']
    value = extended[parameter]['suggested']

    assert ordinary['type'] == 'integer'
    assert 'default' not in ordinary, 'a suggested setting has no call default'
    if 'minimum' in ordinary:
        assert value >= ordinary['minimum'], (indicator, parameter)
    if 'exclusive_minimum' in ordinary:
        assert value > ordinary['exclusive_minimum'], (indicator, parameter)
    if 'enum' in ordinary:
        assert value in ordinary['enum'], (indicator, parameter)

    # The value a form assembles for each setting: the default, or the suggestion, or nothing yet.
    resolved = {name: spec['default'] if 'default' in spec else spec.get('suggested', MISSING)
                for name, spec in extended.items()}

    for relation in ordinary.get('relations', ()):
        if relation['op'] not in ('lt', 'lte', 'gt'):
            continue
        operands = [resolved[operand] for operand in relation['parameters']]
        assert MISSING not in operands, (indicator, parameter, relation, operands)
        left, right = operands
        assert {'lt': left < right, 'lte': left <= right, 'gt': left > right}[relation['op']], \
            (indicator, parameter, relation, operands)


def test_the_macd_suggestions_are_jointly_valid_against_the_declared_relation():
    record = lti.metadata(include_suggestions=True)['MACD']
    relations = [relation for spec in record['parameter_specs'].values()
                 for relation in spec.get('relations', ())]

    assert relations == [{'parameters': ['period_short', 'period_long'], 'op': 'lt'}]
    short = record['parameter_specs']['period_short']['suggested']
    long = record['parameter_specs']['period_long']['suggested']
    assert short < long


# ----------------------------------------------------------- both forms and both keywords

@pytest.mark.parametrize(('want_descriptions', 'want_suggestions'), MODES)
@pytest.mark.parametrize('name', lti.indicators_list())
def test_both_record_selection_forms_agree_in_every_mode(name, want_descriptions, want_suggestions):
    whole = answer(want_descriptions, want_suggestions)

    assert lti.metadata(name, include_descriptions=want_descriptions,
                        include_suggestions=want_suggestions) == whole[name]
    assert lti.metadata(name, include_suggestions=want_suggestions,
                        include_descriptions=want_descriptions) == whole[name]


@pytest.mark.parametrize(('want_descriptions', 'want_suggestions'), MODES)
def test_the_requested_keys_are_the_only_ones_the_flags_add(want_descriptions, want_suggestions):
    base = lti.metadata()
    extended = answer(want_descriptions, want_suggestions)

    for name in lti.indicators_list():
        assert set(extended[name]) == set(base[name]), name
        assert list(extended[name]['parameter_specs']) == list(base[name]['parameter_specs']), name

        for argument, spec in extended[name]['parameter_specs'].items():
            ordinary = list(base[name]['parameter_specs'][argument])
            extra = (['suggested'] if want_suggestions and (name, argument) in SUGGESTED else []) \
                    + (['description'] if want_descriptions else [])

            assert list(spec) == ordinary + extra, (name, argument, spec)


@pytest.mark.parametrize(('want_descriptions', 'want_suggestions'), MODES)
def test_dropping_only_the_suggestions_restores_the_matching_mode(want_descriptions, want_suggestions):
    extended = answer(want_descriptions, want_suggestions)
    reduced = {name: stripped(record, 'suggested') for name, record in extended.items()}

    assert json.dumps(reduced) == json.dumps(answer(want_descriptions, False))


def test_the_plain_catalog_is_the_reduced_answer_of_both_extended_modes():
    for flags in [(False, True), (True, True)]:
        extended = answer(*flags)
        reduced = {name: stripped(stripped(record, 'suggested'), 'description')
                   for name, record in extended.items()}

        assert json.dumps(reduced) == json.dumps(lti.metadata()), flags


# ------------------------------------------------------------ the three cases of a form

def initial_value(spec):
    # An independent consumer model: key presence decides, never the truthiness of a value.
    if 'default' in spec:
        return 'default', spec['default']
    if 'suggested' in spec:
        return 'suggested', spec['suggested']

    return 'input', None


def test_a_form_distinguishes_default_suggested_and_explicit_input_by_key_presence():
    records = lti.metadata(include_suggestions=True)

    buckets = {'default': set(), 'suggested': set(), 'input': set()}
    for name, record in records.items():
        for parameter, spec in record['parameter_specs'].items():
            case, value = initial_value(spec)
            buckets[case].add((name, parameter))
            if case == 'input':
                assert value is None, (name, parameter)

    assert buckets['suggested'] == set(SUGGESTED), buckets['suggested']
    assert {'default', 'input'} <= set(buckets), 'the catalog must keep all three cases'
    assert not buckets['default'] & buckets['suggested'], 'the three cases are exclusive'
    assert not buckets['suggested'] & buckets['input']


@pytest.mark.parametrize('indicator,parameter,expected',
                         [(pair[0], pair[1], value) for pair, value in sorted(FALSY_DEFAULTS.items())])
def test_a_falsy_default_stays_the_case_of_a_default(indicator, parameter, expected):
    for want_suggestions in (False, True):
        spec = lti.metadata(indicator, include_suggestions=want_suggestions) \
            ['parameter_specs'][parameter]

        assert 'default' in spec, (indicator, parameter)
        assert spec['default'] == expected and type(spec['default']) is type(expected)
        case, value = initial_value(spec)
        assert (case, value) == ('default', expected), (indicator, parameter)
        assert 'suggested' not in spec, (indicator, parameter)


@pytest.mark.parametrize(('indicator', 'parameter'), [('MA', 'period'), ('RSI', 'period'),
                                                      ('MACD', 'period_short'),
                                                      ('MACD', 'period_long'),
                                                      ('MACD', 'period_signal')])
def test_a_setting_with_neither_key_never_invents_a_value(indicator, parameter):
    spec = lti.metadata(include_suggestions=False)[indicator]['parameter_specs'][parameter]
    assert initial_value(spec) == ('input', None)

    extended = lti.metadata(include_suggestions=True)[indicator]['parameter_specs'][parameter]
    case, value = initial_value(extended)
    if (indicator, parameter) in SUGGESTED:
        assert (case, value) == ('suggested', SUGGESTED[(indicator, parameter)])
    else:
        assert (case, value) == ('input', None)


def test_no_setting_in_any_mode_carries_both_default_and_suggested():
    for want_descriptions, want_suggestions in MODES:
        for name, record in answer(want_descriptions, want_suggestions).items():
            for parameter, spec in record['parameter_specs'].items():
                assert not ('default' in spec and 'suggested' in spec), (name, parameter, spec)


# --------------------------------------------------------------- caches, copies, order

@pytest.mark.parametrize('sequence', [
    [(False, False), (False, True), (True, False), (True, True)],
    [(True, True), (True, False), (False, True), (False, False)],
    [(False, True)] * 3 + [(True, False)] * 3 + [(True, True)] * 2 + [(False, False)],
])
def test_read_orders_with_edited_answers_keep_all_four_caches_intact(sequence):
    baselines = {flags: json.dumps(answer(*flags)) for flags in MODES}

    for flags in sequence:
        records = answer(*flags)
        period = records['RSI']['parameter_specs']['period']
        period['suggested'] = 999
        period.pop('suggested', None)
        records['MACD']['parameter_specs'].pop('period_signal', None)
        records['MACD']['parameter_specs']['period_short']['enum'] = ['injected']
        records['ADX']['parameter_specs']['smooth'].pop('default', None)
        records['ZigZag']['parameter_specs']['type']['enum'].append('injected')
        records['MA']['output_series'].pop()
        del records['OBV']

        for other, baseline in baselines.items():
            assert json.dumps(answer(*other)) == baseline, (flags, other)


def test_mutating_a_suggestion_never_reaches_the_catalog_or_another_mode():
    extended = lti.metadata(include_suggestions=True)
    extended['RSI']['parameter_specs']['period']['suggested'] = 2
    extended['MACD']['parameter_specs']['period_short']['suggested'] = 3
    extended['MACD']['parameter_specs']['period_short']['enum'] = ['injected']

    for name, parameter in SUGGESTED:
        for want_descriptions, want_suggestions in MODES:
            spec = answer(want_descriptions, want_suggestions)[name]['parameter_specs'][parameter]
            if want_suggestions:
                assert spec['suggested'] == SUGGESTED[(name, parameter)], (name, parameter)
            else:
                assert 'suggested' not in spec, (name, parameter)
            assert 'injected' not in spec.get('enum', []), (name, parameter)

    again = lti.metadata(include_suggestions=True)
    assert all_suggestions(again) == SUGGESTED


@pytest.mark.parametrize(('want_descriptions', 'want_suggestions'), MODES)
def test_each_answer_is_a_fresh_deep_copy_in_every_mode(want_descriptions, want_suggestions):
    first, second = answer(want_descriptions, want_suggestions), answer(want_descriptions,
                                                                        want_suggestions)

    assert first is not second
    assert first['MACD'] is not second['MACD']
    assert (first['MACD']['parameter_specs']['period_short']
            is not second['MACD']['parameter_specs']['period_short'])
    assert (first['MACD']['parameter_specs']['period_short']['relations']
            is not second['MACD']['parameter_specs']['period_short']['relations'])
    assert (first['MA']['parameter_specs']['ma_type']['enum']
            is not second['MA']['parameter_specs']['ma_type']['enum'])
    assert (first['RSI']['output_series'] is not second['RSI']['output_series'])


def test_the_suggested_answer_shares_no_nested_object_with_the_plain_answer():
    plain, extended = lti.metadata(), lti.metadata(include_suggestions=True)

    assert plain['MACD'] is not extended['MACD']
    assert (plain['MACD']['parameter_specs']['period_short']
            is not extended['MACD']['parameter_specs']['period_short'])
    assert (plain['MACD']['parameter_specs']['period_short']['relations']
            is not extended['MACD']['parameter_specs']['period_short']['relations'])
    assert plain['RSI']['parameter_specs']['period'] is not extended['RSI']['parameter_specs']['period']


# ------------------------------------------------------------------------ strict JSON

@pytest.mark.parametrize(('want_descriptions', 'want_suggestions'), MODES)
def test_every_mode_serializes_with_strict_json(want_descriptions, want_suggestions):
    records = answer(want_descriptions, want_suggestions)

    assert json.dumps(records, allow_nan=False)
    assert json.loads(json.dumps(records, allow_nan=False)) == records
    for name in lti.indicators_list():
        single = lti.metadata(name, include_descriptions=want_descriptions,
                              include_suggestions=want_suggestions)
        assert json.loads(json.dumps(single, allow_nan=False)) == single


# ------------------------------------------------------------------- lazy and offline

@pytest.mark.parametrize(('want_descriptions', 'want_suggestions'), MODES)
def test_the_first_request_of_every_mode_builds_itself_offline(tmp_path, want_descriptions,
                                                               want_suggestions):
    package = Path(lti.__file__).parent
    flags = f'include_descriptions={want_descriptions}, include_suggestions={want_suggestions}'
    script = '\n'.join((
        'import json, socket, sqlite3',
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
        'def strip(record, key):',
        '    result = json.loads(json.dumps(record))',
        "    for spec in result['parameter_specs'].values():",
        '        spec.pop(key, None)',
        '    return result',
        '',
        f'first = lti.metadata({flags})',
        'assert list(first) == lti.indicators_list()',
        "assert sum(len(record['parameter_specs']) for record in first.values()) == 128",
        'assert json.dumps(first, allow_nan=False)',
        f"assert first['MACD'] == lti.metadata('MACD', {flags})",
        '',
        "FOUR = {('RSI', 'period'), ('MACD', 'period_short'), ('MACD', 'period_long'),",
        "        ('MACD', 'period_signal')}",
        "assert not any('default' in spec and 'suggested' in spec for record in first.values()",
        "               for spec in record['parameter_specs'].values())",
        "offered = {(record['name'], name) for record in first.values()",
        "             for name, spec in record['parameter_specs'].items() if 'suggested' in spec}",
        f'assert offered == (FOUR if {want_suggestions} else set()), offered',
        f"assert all(('description' in spec) is {want_descriptions} for record in first.values()",
        "               for spec in record['parameter_specs'].values())",
        'reduced = {name: strip(record, "suggested") for name, record in first.items()}',
        f'assert json.dumps(reduced) == json.dumps(lti.metadata(include_descriptions={want_descriptions}))',
        "assert all('suggested' not in spec for record in lti.metadata().values()",
        "               for spec in record['parameter_specs'].values())",
        "print('MODE-OK')",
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
    assert 'MODE-OK' in result.stdout
    assert listing() == before, f'building {flags} wrote into the package'
    assert not (tmp_path / '.lti').exists(), f'building {flags} created a configuration'


def test_no_record_is_built_before_the_first_request(tmp_path):
    package = Path(lti.__file__).parent
    script = '\n'.join((
        'import sys',
        '',
        'import live_trading_indicators as lti',
        f"assert lti.__file__ == {str(package / '__init__.py')!r}, lti.__file__",
        '',
        'def built_indicator_modules():',
        "    prefix = 'live_trading_indicators.indicators_set.'",
        '    return sorted(key[len(prefix):] for key in sys.modules',
        "                    if key.startswith(prefix) and '.' not in key[len(prefix):])",
        '',
        "assert 'MACD' not in built_indicator_modules(), built_indicator_modules()",
        "assert 'RSI' not in built_indicator_modules(), built_indicator_modules()",
        '',
        "assert lti.metadata()['RSI']['parameter_specs']['period'].get('suggested') is None",
        "assert 'MACD' in built_indicator_modules(), 'the catalog must build its records on the request'",
        "assert 'suggested' not in lti.metadata()['RSI']['parameter_specs']['period']",
        '',
        'macd = lti.metadata("MACD", include_suggestions=True)',
        "assert macd['parameter_specs']['period_short']['suggested'] == 12",
        "assert all('suggested' not in spec for record in lti.metadata().values()",
        "               for spec in record['parameter_specs'].values())",
        "print('LAZY-OK')",
    ))

    environment = dict(os.environ, HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path / 'cache'),
                       XDG_DATA_HOME=str(tmp_path / 'data'), PYTHONDONTWRITEBYTECODE='1',
                       PYTHONPATH=str(package.parent))
    environment.pop('PYTEST_DISABLE_PLUGIN_AUTOLOAD', None)

    result = subprocess.run([sys.executable, '-c', script], env=environment, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert 'LAZY-OK' in result.stdout


def test_a_catalog_read_needs_no_pool_and_stays_in_memory_after_every_mode(monkeypatch):
    baselines = {flags: answer(*flags) for flags in MODES}

    def deny(*args, **kwargs):
        raise AssertionError('reading a cached catalog may not touch the outside world')

    for owner, attributes in [(builtins, ('open',)), (io, ('open',)),
                              (os, ('open', 'listdir', 'scandir')), (sqlite3, ('connect',)),
                              (socket, ('socket', 'create_connection', 'getaddrinfo'))]:
        for attribute in attributes:
            monkeypatch.setattr(owner, attribute, deny)
    monkeypatch.setattr(lti, 'Indicators', deny)

    for flags, baseline in baselines.items():
        assert answer(*flags) == baseline, flags
        assert lti.metadata('MACD', include_descriptions=flags[0],
                            include_suggestions=flags[1]) == baseline['MACD'], flags


# --------------------------------------------------------- real calls on a local history

def assert_same_result(from_form, direct, expected_name):
    # A consumer must not be able to tell the assembled call from the literal one: same rows, same
    # times including NaN, same series, same reported settings, same drawing description.
    assert from_form.name == direct.name == expected_name
    assert from_form.series_names() == direct.series_names()
    np.testing.assert_array_equal(from_form.time, direct.time)
    assert len(from_form) == len(direct) == 96

    for field in direct.series_names():
        left, right = from_form.data[field], direct.data[field]
        assert left.shape == right.shape, field
        assert np.array_equal(left, right, equal_nan=True), field
        assert np.array_equal(np.isnan(left), np.isnan(right)), field

    assert dict(from_form.parameters) == dict(direct.parameters)
    assert json.dumps(from_form.drawing_metadata(), sort_keys=True) \
        == json.dumps(direct.drawing_metadata(), sort_keys=True)


def test_the_history_moves_so_a_window_choice_is_visible():
    pool = lti.Indicators(hour_frame(), print_log=False)

    short = pool.RSI(period=7)
    long = pool.RSI(period=14)
    assert np.isfinite(short.rsi[40:]).all() and np.isfinite(long.rsi[40:]).all()
    assert not np.array_equal(short.rsi, long.rsi)

    macd = pool.MACD(period_short=12, period_long=26, period_signal=9)
    other = pool.MACD(period_short=6, period_long=18, period_signal=5)
    assert np.array_equal(macd.macd, other.macd, equal_nan=True) is False


def test_the_form_values_of_the_catalog_reproduce_the_direct_rsi_call():
    extended = lti.metadata(include_suggestions=True)
    left = lti.Indicators(hour_frame(), print_log=False)
    right = lti.Indicators(hour_frame(), print_log=False)

    assembled = form_arguments(extended, 'RSI')
    assert assembled == {'period': 14, 'ma_type': 'mma', 'value': 'close'}, assembled

    assert_same_result(left.RSI(**assembled), right.RSI(period=14), 'RSI')


def test_the_form_values_of_the_catalog_reproduce_the_direct_macd_call():
    extended = lti.metadata(include_suggestions=True)
    left = lti.Indicators(hour_frame(), print_log=False)
    right = lti.Indicators(hour_frame(), print_log=False)

    assembled = form_arguments(extended, 'MACD')
    assert assembled == {'period_short': 12, 'period_long': 26, 'period_signal': 9,
                         'ma_type': 'ema', 'ma_type_signal': 'sma', 'value': 'close'}, assembled

    direct = right.MACD(period_short=12, period_long=26, period_signal=9)
    assert direct.series_names() == ['macd', 'signal', 'hist']
    for field in direct.series_names():
        assert np.any(np.isfinite(direct.data[field]) & (direct.data[field] != 0)), field

    assert_same_result(left.MACD(**assembled), direct, 'MACD')


def test_the_suggested_settings_are_the_ones_the_assembled_call_reports():
    extended = lti.metadata(include_suggestions=True)
    pool = lti.Indicators(hour_frame(), print_log=False)

    assert pool.RSI(**form_arguments(extended, 'RSI')).parameters['period'] == 14
    macd = pool.MACD(**form_arguments(extended, 'MACD'))
    assert (macd.parameters['period_short'], macd.parameters['period_long'],
            macd.parameters['period_signal']) == (12, 26, 9)


@pytest.mark.parametrize(('name', 'omitted'), [
    ('RSI', {'period': 14}),
    ('MACD', {'period_short': 12, 'period_long': 26, 'period_signal': 9}),
    ('MA', {'period': 5}),
])
def test_a_suggestion_never_substitutes_a_missing_required_argument(name, omitted):
    pool = lti.Indicators(hour_frame(), print_log=False)

    for argument in omitted:
        arguments = dict(omitted)
        del arguments[argument]
        with pytest.raises(TypeError):
            getattr(pool, name)(**arguments)

    getattr(pool, name)(**omitted)


def test_the_hints_of_the_accepted_release_stay_next_to_the_new_suggestions():
    both = lti.metadata(include_descriptions=True, include_suggestions=True)

    assert all_suggestions(both) == SUGGESTED
    for record in both.values():
        for spec in record['parameter_specs'].values():
            assert isinstance(spec['description'], str) and spec['description']

    plain_hint = lti.metadata('ZigZag', include_descriptions=True)['parameter_specs']['delta']
    assert lti.metadata('ZigZag', include_descriptions=True,
                        include_suggestions=True)['parameter_specs']['delta'] == plain_hint


# ------------------------------------------------------------------------ the README

def readme_text():
    return (Path(lti.__file__).resolve().parents[2] / 'README.md').read_text(encoding='utf-8')


def test_the_readme_documents_the_three_cases_and_the_opt_in():
    text = readme_text()

    assert 'include_suggestions=True' in text
    for presence in ("if 'default' in spec", "if 'suggested' in spec"):
        assert presence in text, 'the README must choose the case by key presence'
    assert 'neither key' in text, 'the README must document the case of an explicit user input'
    assert 'never becomes a call default' in text or 'never a call default' in text
    assert 'MACD(period_short=12, period_long=26, period_signal=9)' in text
    assert 'indicators.RSI(period=14)' in text


def test_the_readme_start_values_are_the_ones_the_catalog_publishes():
    text = ' '.join(readme_text().split())

    for value in sorted(set(SUGGESTED.values())):
        assert f'`{value}`' in text, value

    assembled = form_arguments(lti.metadata(include_suggestions=True), 'MACD')
    assert repr(assembled) in text, 'the README must show the real assembled form values'
