"""Independent comparator mutations and one real archived RSI end-to-end path."""
from collections.abc import Mapping
from dataclasses import replace
from importlib.machinery import PathFinder
import json
import sys

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from support.network import NetworkAccessError
from support.reference import assert_case, load_case
from indicators.test_reference_contract import (CORPUS, digest, load_probe, probe,
                                               assert_metadata_preserved)


def thaw(value):
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [thaw(v) for v in value]
    return value


def changed_metadata(case, **policy_changes):
    metadata = thaw(case.metadata)
    for policy in metadata['comparison']:
        policy.update(policy_changes)
    return replace(case, metadata=metadata)


def exact_actual(case):
    return {'time': case.inputs['time'].astype(f'datetime64[{case.dataset["time_unit"]}]'),
            **{name: values.copy() for name, values in case.expected.items()}}


def assert_diagnostic(error, case, field, index):
    message = str(error.value)
    time = str(case.inputs['time'][index].astype(f'datetime64[{case.dataset["time_unit"]}]'))
    for token in (case.metadata['id'], f'field={field}', f'index={index}',
                  f'time={time}', 'actual=', 'expected=', 'max_delta='):
        assert token in message, message
    return message


def test_real_archived_rsi_and_in_memory_expected_mutation(clear_data, lti_environment, record_property):
    # The existing guard is exercised via its audit boundary without sending a packet.
    with pytest.raises(NetworkAccessError):
        sys.audit('socket.connect', None, ('127.0.0.1', 9))
    for package in ('stock_indicators', 'pythonnet', 'clr'):
        # Inspect installed modules without invoking the deliberate import blocker.
        assert PathFinder.find_spec(package) is None, package
    manifest = json.loads((CORPUS / 'manifest.json').read_text())
    entry = next(c for c in manifest['cases'] if c['indicator'] == 'RSI'
                 and c['parameters'] == {'period': 2})
    data = next(d for d in manifest['datasets'] if d['id'] == entry['dataset_id'])
    paths = [CORPUS / 'manifest.json', CORPUS / data['path'], CORPUS / entry['expected_path']]
    before = {str(p): (digest(p), p.stat().st_mtime_ns) for p in paths}
    case = load_case(entry['id'], manifest_path=CORPUS / 'manifest.json')
    assert_metadata_preserved(entry, case.metadata)
    assert_metadata_preserved(data, case.dataset)
    frame = pd.DataFrame({**case.inputs, 'time': case.inputs['time'].astype(
        f'datetime64[{case.dataset["time_unit"]}]')})
    # Use the real TASK-002 per-test configuration/DB boundary and public LTI API.
    assert str(lti_environment.root) in clear_data['quotation_database']
    indicators = lti.Indicators(frame, **clear_data)
    actual = indicators.RSI(period=2)
    assert len(actual.rsi) == len(case.expected['rsi']) > 2
    # Independent period=2 boundary: two price changes are required for the first RSI.
    assert np.isnan(actual.rsi[:2]).all()
    assert np.isfinite(actual.rsi[2])
    assert_case(actual, case)
    index = int(np.flatnonzero(np.isfinite(case.expected['rsi']))[-1])
    assert index >= 2
    expected = dict(case.expected)
    expected['rsi'] = case.expected['rsi'].copy()
    old_value = float(expected['rsi'][index])
    expected['rsi'][index] += 1.
    mutated = replace(case, expected=expected)
    with pytest.raises(AssertionError) as error:
        assert_case(actual, mutated)
    message = assert_diagnostic(error, case, 'rsi', index)
    assert 'max_delta=n/a' not in message
    record_property('case_id', case.metadata['id'])
    record_property('mutation_diagnostic', message)
    record_property('guard', 'active; socket.connect audit rejected')
    assert case.expected['rsi'][index] == old_value
    assert_case(actual, case)
    assert before == {str(p): (digest(p), p.stat().st_mtime_ns) for p in paths}


def test_handwritten_numeric_category_and_nullable_vectors_compare(probe):
    case = load_probe(probe)
    actual = exact_actual(case)
    before = {k: v.tobytes() for k, v in actual.items()}
    assert_case(actual, case)
    assert before == {k: v.tobytes() for k, v in actual.items()}


@pytest.mark.parametrize('field,index,value', [
    ('value', 0, 0.), ('value', 2, np.nan), ('value', 7, 1.250001),
    ('is_reversal', 0, 0.), ('is_reversal', 1, np.nan), ('is_reversal', 2, 0.),
    ('point_type', 2, -1), ('point_type', 0, 1), ('point_type', 7, -1)])
def test_value_mask_and_category_mutations_have_precise_diagnostics(probe, field, index, value):
    case = load_probe(probe)
    actual = exact_actual(case)
    actual[field][index] = value
    with pytest.raises(AssertionError) as error:
        assert_case(actual, case)
    assert_diagnostic(error, case, field, index)


@pytest.mark.parametrize('field,value', [('point_type', 2), ('point_type', -2), ('is_reversal', 2.)])
def test_invalid_actual_categories_and_nullable_flags_are_rejected(probe, field, value):
    case = load_probe(probe)
    actual = exact_actual(case)
    actual[field][3] = value
    with pytest.raises(AssertionError) as error:
        assert_case(actual, case)
    assert_diagnostic(error, case, field, 3)


@pytest.mark.parametrize('damage', ['short', 'long', 'rank', 'missing_field', 'missing_time',
                                    'short_time', 'float_time', 'string_category'])
def test_actual_forms_are_checked_before_numeric_broadcasting(probe, damage):
    case = load_probe(probe)
    actual = exact_actual(case)
    if damage == 'short':
        actual['value'] = actual['value'][:-1]
    elif damage == 'long':
        actual['value'] = np.append(actual['value'], 1.25)
    elif damage == 'rank':
        actual['value'] = actual['value'].reshape(2, 4)
    elif damage == 'missing_field':
        del actual['value']
    elif damage == 'missing_time':
        del actual['time']
    elif damage == 'short_time':
        actual['time'] = actual['time'][:-1]
    elif damage == 'float_time':
        actual['time'] = case.inputs['time'].astype(float)
    else:
        actual['point_type'] = np.array(['', '', 'H', 'L', '', 'H', 'L', ''])
    with pytest.raises(AssertionError):
        assert_case(actual, case)


@pytest.mark.parametrize('shift', [-2, 0, 1])
def test_declared_time_shifts_are_in_bars_and_not_silently_realigned(probe, shift):
    case = changed_metadata(load_probe(probe), time_shift=shift)
    actual = exact_actual(case)
    actual['time'] += np.timedelta64(shift, 'h')
    assert_case(actual, case)
    actual['time'][3] += np.timedelta64(1, 'ms')
    with pytest.raises(AssertionError) as error:
        assert_case(actual, case)
    assert_diagnostic(error, case, 'value', 3)


def test_subunit_timestamp_damage_is_not_lost_by_casting(probe):
    case = load_probe(probe)
    actual = exact_actual(case)
    actual['time'] = actual['time'].astype('datetime64[ns]')
    actual['time'][0] += np.timedelta64(1, 'ns')
    with pytest.raises(AssertionError) as error:
        assert_case(actual, case)
    assert_diagnostic(error, case, 'value', 0)


@pytest.mark.parametrize('delta,accepted', [(5e-9, True), (1e-8, True),
                                          (np.nextafter(1e-8, np.inf), False),
                                          (2e-8, False), (1e-4, False)])
def test_absolute_tolerance_is_neither_zeroed_nor_relativized(probe, delta, accepted):
    case = load_probe(probe)
    actual = exact_actual(case)
    # At 1e8 a 1e-4 error would pass numpy's default relative tolerance.
    index = 2 if delta < 1e-6 else 4
    actual['value'][index] += delta
    if accepted:
        assert_case(actual, case)
    else:
        with pytest.raises(AssertionError) as error:
            assert_case(actual, case)
        assert_diagnostic(error, case, 'value', index)


def test_warmup_slice_keeps_first_compared_value_and_full_time_axis(probe):
    case = changed_metadata(load_probe(probe), start=2)
    actual = exact_actual(case)
    actual['value'][:2] = 123.
    assert_case(actual, case)
    actual['value'][2] = 1.
    with pytest.raises(AssertionError) as error:
        assert_case(actual, case)
    assert_diagnostic(error, case, 'value', 2)
    actual = exact_actual(case)
    actual['time'][0] += np.timedelta64(1, 'ms')
    with pytest.raises(AssertionError):
        assert_case(actual, case)


@pytest.mark.parametrize('start,stop', [(8, None), (3, 3), (4, 3), (0, 0)])
def test_empty_comparison_cannot_pass_even_on_in_memory_case(probe, start, stop):
    case = changed_metadata(load_probe(probe), start=start, stop=stop)
    with pytest.raises(AssertionError):
        assert_case(exact_actual(case), case)


def test_retention_without_any_asserted_field_cannot_claim_passing_test(probe):
    case = changed_metadata(load_probe(probe), actual=None)
    with pytest.raises(AssertionError):
        assert_case(exact_actual(case), case)


@pytest.mark.parametrize('family,field,kind,actual,expected,accept', [
    ('BollingerBands', 'z_score', 'number', [np.nan, 0., 2.], [0., np.nan, 2.], True),
    ('BollingerBands', 'z_score', 'number', [0., 0., 2.], [0., np.nan, 3.], False),
    ('CCI', 'cci', 'number', [0., 0., 2.], [np.nan, 0., 2.], True),
    ('CCI', 'cci', 'number', [np.nan, 0., 2.], [np.nan, 0., 2.], False),
    ('RSI', 'rsi', 'number', [0., 0., 2.], [np.nan, 0., 2.], False),
    ('ParabolicSAR', 'signal', 'nullable_bool', [0., -1., 1.], [np.nan, 1., 1.], True),
    ('ParabolicSAR', 'signal', 'nullable_bool', [0., 0., 1.], [np.nan, 1., 1.], False)])
def test_legacy_nan_transformations_are_field_specific_and_do_not_mutate_inputs(
        probe, family, field, kind, actual, expected, accept):
    # Transcribed from original SAR/CCI/BB bodies; RSI deliberately has no such exception.
    original = load_probe(probe)
    expected_name = 'is_reversal' if family == 'ParabolicSAR' else field
    metadata = thaw(original.metadata)
    metadata.update(indicator=family,
                    outputs=[{'name': expected_name, 'dtype': 'float64', 'kind': kind}])
    policy = metadata['comparison'][0]
    policy.update(actual=field, expected=expected_name, atol=0. if kind == 'nullable_bool' else 1e-8)
    metadata['comparison'] = [policy]
    wanted = np.resize(np.array(expected), 8)
    case = replace(original, metadata=metadata, expected={expected_name: wanted})
    result = {'time': original.inputs['time'].copy(), field: np.resize(np.array(actual), 8)}
    before = (wanted.tobytes(), result[field].tobytes())
    if accept:
        assert_case(result, case)
    else:
        with pytest.raises(AssertionError):
            assert_case(result, case)
    assert before == (wanted.tobytes(), result[field].tobytes())


@pytest.mark.parametrize('index', [0, 128])
def test_zigzag_category_check_cannot_drop_first_pivots_or_allow_mismatch_fraction(probe, index):
    original = load_probe(probe)
    metadata = thaw(original.metadata)
    metadata['indicator'] = 'ZigZag'
    metadata['outputs'] = [metadata['outputs'][2]]
    metadata['comparison'] = [metadata['comparison'][2]]
    metadata['comparison'][0]['actual'] = None
    # One error in 256 rows is <2%; index 0 also exercises the old pivot trim.
    inputs = {k: np.resize(v, 256) for k, v in original.inputs.items()}
    inputs['time'] = original.inputs['time'][0] + np.arange(256, dtype=np.int64) * 3600000
    dataset = thaw(original.dataset)
    dataset.update(rows=256, requested_range=['2022-01-01', '2022-01-11'],
                   actual_range=['2022-01-01T00:00:00Z', '2022-01-11T15:00:00Z'])
    expected = {'point_type': np.resize(original.expected['point_type'], 256)}
    case = replace(original, metadata=metadata, dataset=dataset, inputs=inputs, expected=expected)
    actual = {'time': case.inputs['time'].copy(), 'pivot_types': case.expected['point_type'].copy()}
    assert_case(actual, case)
    actual['pivot_types'][index] = 1
    with pytest.raises(AssertionError) as error:
        assert_case(actual, case)
    assert_diagnostic(error, case, 'pivot_types', index)


def test_actual_scale_is_applied_before_absolute_comparison(probe):
    original = load_probe(probe)
    case = changed_metadata(original, actual_scale=100.)
    # Scale applies to numeric fields; category and nullable flags keep their own policy.
    metadata = thaw(case.metadata)
    metadata['comparison'] = metadata['comparison'][:1]
    metadata['outputs'] = metadata['outputs'][:1]
    case = replace(case, metadata=metadata)
    actual = exact_actual(case)
    actual['value'] /= 100.
    assert_case(actual, case)
    actual['value'][2] = 1e-9  # scaled error 1e-7 exceeds the original 1e-8
    with pytest.raises(AssertionError) as error:
        assert_case(actual, case)
    assert_diagnostic(error, case, 'value', 2)


@pytest.mark.parametrize('family,field,start', [('ATR', 'tr', 1), ('ATR', 'atr', 300),
                                                 ('ATR', 'atrp', 300), ('ADX', 'adx', 0),
                                                 ('ADX', 'pdi', 200), ('ADX', 'mdi', 200)])
def test_archived_atr_adx_warmup_boundary_is_not_extended(family, field, start):
    manifest = json.loads((CORPUS / 'manifest.json').read_text())
    entry = next(c for c in manifest['cases'] if c['indicator'] == family)
    case = load_case(entry['id'], manifest_path=CORPUS / 'manifest.json')
    assert_metadata_preserved(entry, case.metadata)
    policies = {p['expected']: p for p in case.metadata['comparison']}
    assert policies[field]['start'] == start
    actual = {'time': case.inputs['time'].copy(),
              **{p['actual']: case.expected[p['expected']].copy() for p in policies.values()}}
    name = policies[field]['actual']
    if start:
        actual[name][:start] = 1e100
    assert_case(actual, case)
    value = case.expected[field][start]
    actual[name][start] = 0. if np.isnan(value) else value + 1.
    with pytest.raises(AssertionError) as error:
        assert_case(actual, case)
    assert_diagnostic(error, case, name, start)
