"""Read frozen schema-v1 reference pairs without generating or caching data."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

import numpy as np

from tools.testdata import schema

DEFAULT_MANIFEST = Path(__file__).resolve().parents[1] / 'data/reference/current-processing/manifest.json'


@dataclass(frozen=True)
class ReferenceCase:
    metadata: Mapping
    dataset: Mapping
    inputs: Mapping
    expected: Mapping


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, np.ndarray):
        # A bytes-backed array cannot be made writable again with setflags.
        return np.frombuffer(value.tobytes(), dtype=value.dtype).reshape(value.shape)
    return value


def _case_metadata(case):
    identifier = case.get('id', 'unknown-case') if type(case) is dict else 'unknown-case'
    schema.keys(case, ('id', 'dataset_id', 'indicator', 'parameters', 'expected_path', 'expected_sha256',
                       'legacy_filename', 'legacy_sha256', 'generator_version', 'outputs', 'comparison', 'purpose'),
                identifier)
    for name in ('id', 'dataset_id', 'indicator', 'legacy_filename', 'purpose'):
        schema.text_field(case[name], identifier, name)
    if Path(case['legacy_filename']).name != case['legacy_filename']:
        schema.fail(identifier, 'legacy_filename must be basename')
    schema.digest(case['legacy_sha256'], identifier, 'legacy_sha256')
    if case['generator_version'] is not None:
        schema.text_field(case['generator_version'], identifier, 'generator_version')
    if type(case['parameters']) is not dict:
        schema.fail(identifier, 'parameters must be a JSON object')
    schema.json_value(case['parameters'], identifier)
    return identifier


def load_case(case_id, *, manifest_path=None):
    """Validate manifest references and the selected pair on every call (no stale cache)."""
    schema.text_field(case_id, 'case', 'case_id')
    path = DEFAULT_MANIFEST if manifest_path is None else Path(manifest_path)
    try:
        manifest = schema.load_manifest(path)
        cases = {}
        for entry in manifest['cases']:
            identifier = _case_metadata(entry)
            if identifier in cases:
                schema.fail(identifier, 'duplicate case id')
            cases[identifier] = entry
        if case_id not in cases:
            schema.fail(case_id, f'case not found in {path}')
        datasets = {}
        for entry in manifest['datasets']:
            schema.keys(entry, ('id', 'path', 'sha256', 'rows', 'time_unit', 'source', 'symbol', 'timeframe',
                                'requested_range', 'actual_range', 'preprocessing', 'lti_commit', 'acquired_at_utc',
                                'provenance'), case_id)
            schema.text_field(entry['id'], case_id, 'dataset id')
            if entry['id'] in datasets:
                schema.fail(case_id, f'duplicate dataset id: {entry["id"]}')
            datasets[entry['id']] = entry
        for entry in cases.values():
            if entry['dataset_id'] not in datasets:
                schema.fail(entry['id'], 'missing dataset reference')
        unused = set(datasets) - {entry['dataset_id'] for entry in cases.values()}
        if unused:
            schema.fail(case_id, f'unreferenced datasets: {sorted(unused)}')
        case = cases[case_id]
        dataset = datasets[case['dataset_id']]
        inputs = schema.validate_dataset(dataset, path.parent, case_id)
        expected = schema.load_arrays(path.parent, case['expected_path'], case['expected_sha256'], case_id)
        schema.validate_expected(expected, case, dataset['rows'])
    except schema.CorpusError as exc:
        if case_id in str(exc):
            raise
        schema.fail(case_id, str(exc))
    return ReferenceCase(_freeze(case), _freeze(dataset), _freeze(inputs), _freeze(expected))


def _error(case, field, message, index='n/a', max_delta='n/a', actual='n/a', expected='n/a'):
    time = 'n/a'
    if isinstance(index, int) and 0 <= index < len(case.inputs['time']):
        time = case.inputs['time'][index].astype(f'datetime64[{case.dataset["time_unit"]}]')
    raise AssertionError(f'{case.metadata["id"]}: field={field} index={index} time={time} '
                         f'actual={actual} expected={expected} max_delta={max_delta}: {message}')


def _field(actual, field, case):
    try:
        value = actual[field] if isinstance(actual, Mapping) else getattr(actual, field)
    except (AttributeError, KeyError) as exc:
        _error(case, field, f'missing actual field ({exc})')
    if not isinstance(value, np.ndarray) or value.ndim != 1:
        _error(case, field, 'expected a one-dimensional numpy array')
    return value


def _mismatch(case, field, bad, start, message, delta='n/a', actual=None, expected=None):
    if np.any(bad):
        offset = int(np.flatnonzero(bad)[0])
        _error(case, field, message, start + offset, delta,
               'n/a' if actual is None else actual[offset],
               'n/a' if expected is None else expected[offset])


def _time(actual, case, shift, field):
    time = _field(actual, 'time', case)
    ticks = case.inputs['time']
    if time.shape != ticks.shape:
        _error(case, field, f'time shape {time.shape} != {ticks.shape}')
    unit = case.dataset['time_unit']
    step = schema.timeframe_step(case.dataset['timeframe'], unit, case.metadata['id'])
    shifted = ticks + shift * step
    if np.issubdtype(time.dtype, np.datetime64):
        wanted = shifted.astype(f'datetime64[{unit}]')
        # Comparing datetimes directly preserves sub-unit errors instead of truncating them.
    elif time.dtype == np.dtype('int64'):
        wanted = shifted
    else:
        _error(case, field, f'time dtype {time.dtype}: expected datetime64 or int64 in {unit}')
    _mismatch(case, field, time != wanted, 0, f'time axis differs (shift={shift} bars)', actual=time, expected=wanted)


def _compare(actual, expected, kind, policy, case, field):
    rows = case.dataset['rows']
    if actual.shape != (rows,) or expected.shape != (rows,):
        _error(case, field, f'shape actual={actual.shape}, expected={expected.shape}, required=({rows},)')
    start, stop = policy['start'], policy['stop']
    stop = rows if stop is None else stop
    if not 0 <= start < stop <= rows:
        _error(case, field, f'empty or out-of-range comparison [{start}:{stop}]')
    if policy['rtol'] != 0 or policy['atol'] < 0 or policy['nan'] != 'exact':
        _error(case, field, 'invalid absolute-only comparison policy')
    if kind == 'category':
        if not np.issubdtype(actual.dtype, np.integer):
            _error(case, field, 'categories must be integer codes: 0=absent, 1=H, -1=L')
        _mismatch(case, field, ~np.isin(actual, (-1, 0, 1)), 0, 'invalid category')
        delta = np.abs(actual[start:stop].astype(np.int64) - expected[start:stop])
        _mismatch(case, field, delta != 0, start, 'category differs', int(np.max(delta)),
                  actual[start:stop], expected[start:stop])
        return
    if actual.dtype.kind not in 'fiub':
        _error(case, field, f'expected numeric array, got {actual.dtype}')
    if kind == 'nullable_bool':
        _mismatch(case, field, ~(np.isnan(actual) | (actual == 0) | (actual == 1)), 0,
                  'nullable boolean must preserve 0, 1 and missing separately')
    left = actual[start:stop] * policy['actual_scale']
    right = expected[start:stop]
    left_nan, right_nan = np.isnan(left), np.isnan(right)
    _mismatch(case, field, left_nan != right_nan, start, 'NaN masks differ', actual=left, expected=right)
    present = ~right_nan
    # Matching infinities are exact; subtract only finite values to avoid inf-inf becoming NaN.
    finite = np.isfinite(left) & np.isfinite(right) & present
    delta = np.zeros(left.shape, dtype=np.float64)
    delta[finite] = np.abs(left[finite] - right[finite])
    bad_nonfinite = present & ~finite & (left != right)
    maximum = float('inf') if np.any(bad_nonfinite) else float(np.max(delta))
    bad = bad_nonfinite | (delta > policy['atol'])
    _mismatch(case, field, bad, start, f'values differ (atol={policy["atol"]}, rtol=0)', maximum, left, right)


def assert_case(actual, case):
    """Compare all asserted outputs; explicitly retain historically unasserted archive fields.

    Positive time_shift means actual timestamps are later by that many bars.
    ZigZag's old unasserted point-type expression is strengthened to exact categories
    on the full axis. No mismatch fraction, pivot-dependent trim or relaxed tolerance.
    """
    kinds = {output['name']: output['kind'] for output in case.metadata['outputs']}
    compared = 0
    for policy in case.metadata['comparison']:
        field = policy['actual']
        expected_name = policy['expected']
        if field is None and case.metadata['indicator'] == 'ZigZag' and expected_name == 'point_type':
            field = 'pivot_types'
        if field is None:
            continue
        _time(actual, case, policy['time_shift'], field)
        values = _field(actual, field, case)
        expected = case.expected[expected_name]
        # Preserve explicit legacy test-body transformations on separate views.
        # The archive, loaded expected arrays and IndicatorData remain untouched.
        if (case.metadata['indicator'] == 'BollingerBands'
                and field == expected_name == 'z_score'):
            values = np.where(np.isnan(values), 0.0, values)
            expected = np.where(np.isnan(expected), 0.0, expected)
        elif (case.metadata['indicator'] == 'CCI' and field == expected_name == 'cci'):
            expected = np.where(np.isnan(expected), 0.0, expected)
        if (case.metadata['indicator'] == 'ParabolicSAR' and expected_name == 'is_reversal'
                and field == 'signal'):
            # Legacy test_parabolic_SAR: abs(signal) == nan_to_num(is_reversal).
            # Missing remains in case.expected; this explicit compatibility assertion
            # does not claim the signal output distinguishes missing from false.
            if values.dtype.kind not in 'fiu':
                _error(case, field, 'SAR signal must be numeric -1, 0, 1')
            _mismatch(case, field, ~np.isin(values, (-1, 0, 1)), 0, 'invalid SAR signal')
            values = np.abs(values)
            expected = np.where(np.isnan(expected), 0.0, expected)
        _compare(values, expected, kinds[expected_name], policy, case, field)
        compared += 1
    if not compared:
        _error(case, 'comparison', 'no asserted outputs; archive retention is not a passing comparison')
