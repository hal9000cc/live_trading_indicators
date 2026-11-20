"""Every frozen current-processing pair, through the real public dataframe API."""
from dataclasses import replace
import json
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'tests/data/reference/current-processing/manifest.json'
MANIFEST_DATA = json.loads(MANIFEST.read_text())
CASES = MANIFEST_DATA['cases']


def _single_comparison(case, policy):
    return replace(case, metadata=MappingProxyType({
        **case.metadata, 'comparison': (MappingProxyType(dict(policy)),)}))


@pytest.mark.parametrize('case_id', [c['id'] for c in CASES])
def test_archive_case(reference, case_id):
    case = reference.load_case(case_id)
    # No crop, tail-only calculation, batch mock, or online source: retain every
    # input bar, including all history preceding the comparison's warmup start.
    frame = pd.DataFrame({k: v.copy() for k, v in case.inputs.items()})
    frame['time'] = pd.to_datetime(frame.time, unit=case.dataset['time_unit'])
    pool = lti.Indicators(frame, symbol=case.dataset['symbol'])
    actual = getattr(pool, case.metadata['indicator'])(
        **case.metadata['parameters'])
    assert len(actual.time) == len(frame), case_id
    assert actual.time.dtype.kind == 'M', case_id
    np.testing.assert_array_equal(actual.time, frame.time.to_numpy(), err_msg=case_id)
    policies = [p for p in case.metadata['comparison'] if p['actual'] is not None]
    if case.metadata['indicator'] == 'ZigZag':
        # Legacy test_zig_zag{,1} computed H/L -> -1/0/1 but forgot assert.
        # Compare that same category directly and strictly over full history.
        # retrace_high/low and interpolated zig_zag have no LTI equivalent.
        policy = next(p for p in case.metadata['comparison'] if p['expected'] == 'point_type')
        policies = [{**policy, 'actual': 'pivot_types'}]
        endpoints = pool.ZigZag(**case.metadata['parameters'], end_points=True)
        np.testing.assert_array_equal(endpoints.time, actual.time, err_msg=case_id)
        assert set(np.unique(endpoints.pivot_types)) <= {-1, 0, 1}, case_id
    assert policies, f'{case_id}: no asserted output comparisons'
    errors = []
    for policy in policies:
        try:
            if case.metadata['indicator'] == 'BollingerBands' and policy['actual'] == 'z_score':
                # Preserve the original NaN->0 assertion on copies; the helper
                # applies that same field-specific policy, not a new raw-mask rule.
                # No expected data, policy or actual IndicatorData is changed.
                z_score = np.where(np.isnan(actual.z_score), 0., actual.z_score)
                wanted = np.where(np.isnan(case.expected['z_score']), 0., case.expected['z_score'])
                np.testing.assert_allclose(z_score, wanted, atol=policy['atol'], rtol=0,
                                           err_msg=f'{case_id}: legacy z_score assertion')
            reference.assert_case(actual, _single_comparison(case, policy))
        except AssertionError as exc:
            errors.append(str(exc))
    assert not errors, f'{case_id}\n' + '\n'.join(errors)


def test_complete_default_matrix():
    assert len(CASES) == 362
    assert len(MANIFEST_DATA['datasets']) == 174
    assert len({c['indicator'] for c in CASES}) == 25
    assert len({c['id'] for c in CASES}) == len(CASES)
    assert {c['dataset_id'] for c in CASES} == {d['id'] for d in MANIFEST_DATA['datasets']}


def test_actual_source_is_this_checkout():
    assert Path(lti.__file__).resolve() == ROOT / 'src/live_trading_indicators/__init__.py'


@pytest.mark.parametrize('module', ['stock_indicators', 'pythonnet', 'clr', 'clr_loader', 'System'])
def test_obsolete_runtime_import_is_blocked(module):
    import importlib
    with pytest.raises(ImportError, match='TASK-003 forbids reference runtime'):
        importlib.import_module(module)
