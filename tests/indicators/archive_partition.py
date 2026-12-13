"""Fixed TASK-003/TASK-024 membership and the shared strict public-API runner."""
from dataclasses import replace
import json
import re
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pandas as pd

import live_trading_indicators as lti

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'tests/data/reference/current-processing/manifest.json'
MANIFEST_DATA = json.loads(MANIFEST.read_text())
CASES = MANIFEST_DATA['cases']


def _single_comparison(case, policy):
    return replace(case, metadata=MappingProxyType({
        **case.metadata, 'comparison': (MappingProxyType(dict(policy)),)}))


DEFERRED_CASE_IDS = (
    'legacy-006e1d7b154f785f-1c11dda8d28f',
    'legacy-01a384585ebc2f0a-28e46cdb960f',
    'legacy-027f5be75072be1f-774e7d705836',
    'legacy-037bfffccc61245b-7ec4034cbe15',
    'legacy-05425ce0d545eab5-5193d308617e',
    'legacy-0afac1327d0cfeb6-700d2cc733e0',
    'legacy-1d3d885dd0a52e97-0a291cbdb74a',
    'legacy-217530d8675046d3-ae553b713c7e',
    'legacy-2be9092fcbade5d5-87bfc67dea4b',
    'legacy-32827f9a93981866-b172eed73274',
    'legacy-34d75cf1dcab4a70-9841ca521437',
    'legacy-41a6fd8e04244722-b6fea441a801',
    'legacy-43ed3e2af2323d9b-900870f61d81',
    'legacy-47234deee5c61ef9-9d8a8285cfed',
    'legacy-49b5b01b9b107fe8-13fda6cceb35',
    'legacy-4a9b00eedb5dce2a-4d13b74c3336',
    'legacy-4d1604ed924f0836-e131a9b4e49b',
    'legacy-512b2ab4f5fc636b-2fff2b30afad',
    'legacy-54ac72ce307fa385-f2eb75d34c2e',
    'legacy-54af4dc1c62d6970-747b700de18a',
    'legacy-5517011c86f35c6d-462ba0e92524',
    'legacy-562eadc2b50014d9-44461a2953ad',
    'legacy-5bd0e8ec948338ff-f847fd73945f',
    'legacy-5c8831165f31e4b2-a45f5e55f9e6',
    'legacy-5f99b9d8dbe3bc61-d68132f690d3',
    'legacy-638463b3b51c99a3-a3bf806bf4c9',
    'legacy-6c7a2e1d1ad7b18b-b5191644e59e',
    'legacy-71a51865d1e6671a-ee770dd11554',
    'legacy-770fa47f6838d3a2-9c0e744bdb42',
    'legacy-7fef74d37cf53b6f-39d0bf677319',
    'legacy-854eb91b7bf0f4c1-3e3d6bd55c34',
    'legacy-90ba23068fcddc64-ca37fd59cf1e',
    'legacy-90ba23068fcddc64-f2760651b45e',
    'legacy-959e5baec9ef72a3-e1ea217fc4d3',
    'legacy-95d4a75d59d018be-3cd2a666df76',
    'legacy-96561dac41e3c88e-43a7017def57',
    'legacy-9c06f8c879bf6876-a9a6890c1cab',
    'legacy-a291ec7ad1e59937-b5a4579ac869',
    'legacy-a363c2f82e90a5d3-633ec87952c1',
    'legacy-a39114dd31810c28-5e694c962df5',
    'legacy-a97f8c0c48460893-65d7acb34a96',
    'legacy-ac9b695e8fe74dca-87e00e450a8f',
    'legacy-b65d24bb21795116-0e93250b9ea6',
    'legacy-bbbef0dc95012ec3-29726c99ddaf',
    'legacy-bc08133c9531466a-faa42752f6fa',
    'legacy-bd42580d71b1aa3b-49ff1a0d34c9',
    'legacy-be47bf69a5835509-aa70e43a525e',
    'legacy-bf69854b1d44ee08-44d8f9ebb644',
    'legacy-c3d67e94c185d255-b3b35bb3788f',
    'legacy-d0da96b6e95e61da-329fd4e15c33',
    'legacy-d5d4ec3e0713168a-030d699bc495',
    'legacy-da997316d900b591-36d8f0c4796f',
    'legacy-ddc32a7947d2079d-661f814fb0de',
    'legacy-df3eeb26e2f501e3-d54e1f98d912',
    'legacy-e138eef06da05960-6962d5dc1fa9',
    'legacy-e4bf4fb95db9c9dd-16c9d45931ec',
    'legacy-eff29d7cbe4fa77b-6de50ada97e3',
    'legacy-f0584e4bf1b8fdd4-02722e8d3ca1',
)


def partition_cases(cases):
    """Return mandatory/deferred metadata in manifest order; reject incomplete membership."""
    assert len(DEFERRED_CASE_IDS) == len(set(DEFERRED_CASE_IDS)) == 58, 'invalid fixed deferred IDs'
    assert all(type(identifier) is str and re.fullmatch(r'legacy-[0-9a-f]{16}-[0-9a-f]{12}', identifier)
               for identifier in DEFERRED_CASE_IDS), 'invalid fixed deferred ID schema'
    assert len(cases) == 362, 'incomplete archive matrix'
    assert all(type(case) is dict for case in cases), 'invalid case metadata'
    assert all(type(case.get('id')) is str and re.fullmatch(r'legacy-[0-9a-f]{16}-[0-9a-f]{12}', case['id'])
               for case in cases), 'invalid archive ID schema'
    assert all(type(case.get('indicator')) is str and case['indicator'] for case in cases), 'invalid indicator'
    identifiers = [case['id'] for case in cases]
    assert len(set(identifiers)) == len(identifiers), 'duplicate archive case ID'
    deferred_ids = frozenset(DEFERRED_CASE_IDS)
    assert deferred_ids <= set(identifiers), 'missing deferred case ID'
    mandatory = tuple(case for case in cases if case['id'] not in deferred_ids)
    deferred = tuple(case for case in cases if case['id'] in deferred_ids)
    assert len(mandatory) == 304 and len(deferred) == 58, 'invalid partition counts'
    assert {case['indicator'] for case in deferred} == {'ZigZag'}, 'deferred case must be ZigZag'
    assert sum(case['indicator'] == 'ZigZag' for case in cases) == 90, 'invalid archive ZigZag count'
    assert sum(case['indicator'] == 'ZigZag' for case in mandatory) == 32, 'mandatory ZigZag lost'
    assert len({case['indicator'] for case in mandatory}) == 25, 'mandatory family lost'
    return mandatory, deferred


MANDATORY_CASES, DEFERRED_CASES = partition_cases(CASES)


def run_archive_case(reference, case_id):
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
    if case.metadata['indicator'] == 'OBV':
        # The owner approved (2026-12-13) renaming the public OBV series key to `obv`;
        # the frozen manifest keeps the historical `OBV` actual name. Map that single
        # exact token in copied policies only: expected arrays, axis, tolerances,
        # reasons and every other family stay byte-verbatim.
        policies = [{**p, 'actual': 'obv'} if p['actual'] == 'OBV' else p for p in policies]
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
