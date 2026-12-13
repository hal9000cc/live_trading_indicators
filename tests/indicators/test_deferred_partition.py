"""Independent TASK-003 split controls; anchors come from TASK-024 / old JUnit.

These are additional controls, not members of the original 721. No external
contract/evidence file is needed by pytest, and membership never uses results.
The frozen 721-era split and its single accepted SMA node-ID migration live in
deferred_partition_inventory.json; later ordinary nodes stay covered by the
full-run report checker instead of being re-anchored to a growing constant.
"""
from collections import Counter
from copy import deepcopy
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from support import reference

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'tests/data/reference/current-processing/manifest.json'
DEFERRED_SHA256 = '61bf1d489e2fad9c1046cd2d29cb08dc42758f8e97337b9cec7432220bfac5ed'
ORIGINAL_SHA256 = '6f6479ec46792096660b8cadf6aa779828a968acded22eb9be24969a22305b46'
MANIFEST_SHA256 = 'b3f549e39f4d2dd85a8c9f00d957ed0c2efa48339392d5d1481f58ac4a391144'
FAMILIES = {'ADL', 'ADX', 'ATR', 'Aroon', 'Awesome', 'BollingerBands', 'CCI',
            'Chandelier', 'Ichimoku', 'Keltner', 'MA', 'MACD', 'MFI', 'OBV',
            'ParabolicSAR', 'ROC', 'RSI', 'Stochastic', 'Supertrend', 'TEMA',
            'TRIX', 'VWAP', 'VWMA', 'WilliamsR', 'ZigZag'}
ARCHIVE_PREFIX = 'tests/indicators/test_archive.py::test_archive_case['
DEFERRED_PREFIX = 'tests/indicators/deferred_zigzag.py::test_archive_case['


def _digest(lines):
    return hashlib.sha256(''.join(line + '\n' for line in sorted(lines)).encode('utf-8')).hexdigest()


@pytest.fixture
def archive():
    # Deliberately lazy: prepared HEAD without the implementation has a real red
    # assertion, while unrelated real RSI smoke tests remain runnable.
    return importlib.import_module('indicators.archive_partition')


def test_fixed_allowlist_matches_independent_contract_fingerprint(archive):
    ids = archive.DEFERRED_CASE_IDS
    assert len(ids) == len(set(ids)) == 58, '58 distinct fixed deferred IDs required'
    assert _digest(ids) == DEFERRED_SHA256, 'deferred IDs differ from frozen TASK-024'
    assert {c['id'] for c in archive.DEFERRED_CASES} == set(ids)


def test_partition_preserves_every_metadata_object_and_other_families(archive):
    assert hashlib.sha256(MANIFEST.read_bytes()).hexdigest() == MANIFEST_SHA256
    source = json.loads(MANIFEST.read_text(encoding='utf-8'))['cases']
    assert archive.CASES == source, 'full source metadata changed'
    before = deepcopy(source)
    mandatory, deferred = archive.partition_cases(source)
    assert source == before, 'partition mutated caller metadata'
    assert (len(source), len(mandatory), len(deferred)) == (362, 304, 58)
    assert not ({c['id'] for c in mandatory} & {c['id'] for c in deferred})
    assert Counter(c['id'] for c in (*mandatory, *deferred)) == Counter(c['id'] for c in source)
    assert _digest(c['id'] for c in deferred) == DEFERRED_SHA256
    for output in (mandatory, deferred):
        indices = []
        for case in output:
            index = next(i for i, original in enumerate(source) if original['id'] == case['id'])
            assert case is source[index], f"metadata object replaced: {case['id']}"
            assert case == before[index], f"metadata fields changed: {case['id']}"
            indices.append(index)
        assert indices == sorted(indices), 'manifest order changed'
    assert tuple(mandatory) == tuple(archive.MANDATORY_CASES)
    assert tuple(deferred) == tuple(archive.DEFERRED_CASES)
    assert {c['indicator'] for c in mandatory} == FAMILIES
    assert {c['indicator'] for c in deferred} == {'ZigZag'}
    assert sum(c['indicator'] == 'ZigZag' for c in source) == 90
    assert sum(c['indicator'] == 'ZigZag' for c in mandatory) == 32
    assert Counter(c['indicator'] for c in mandatory if c['indicator'] != 'ZigZag') == Counter(
        c['indicator'] for c in source if c['indicator'] != 'ZigZag')
    # Reordering the same objects must reorder the two outputs, never select by
    # metadata content, anticipated numeric outcome, or previous output ordering.
    reversed_m, reversed_d = archive.partition_cases(list(reversed(source)))
    assert list(reversed_m) == list(reversed(mandatory))
    assert list(reversed_d) == list(reversed(deferred))


def test_membership_does_not_execute_or_inspect_numeric_results(archive, monkeypatch):
    import live_trading_indicators as lti

    def forbidden(*args, **kwargs):
        raise AssertionError('membership attempted numeric execution')

    monkeypatch.setattr(reference, 'load_case', forbidden)
    monkeypatch.setattr(lti, 'Indicators', forbidden)
    monkeypatch.setattr(archive, 'run_archive_case', forbidden)
    cases = json.loads(MANIFEST.read_text(encoding='utf-8'))['cases']
    mandatory, deferred = archive.partition_cases(cases)
    assert (len(mandatory), len(deferred)) == (304, 58)
    assert _digest(c['id'] for c in deferred) == DEFERRED_SHA256


@pytest.mark.parametrize('damage', ['missing-deferred', 'duplicate-id', 'extraneous-id',
                                  'non-ZigZag-deferred', 'missing-mandatory', 'missing-indicator'])
def test_invalid_partition_inputs_are_rejected_clearly(archive, damage):
    cases = deepcopy(json.loads(MANIFEST.read_text(encoding='utf-8'))['cases'])
    fixed = set(archive.DEFERRED_CASE_IDS)
    deferred = next(i for i, c in enumerate(cases) if c['id'] in fixed)
    mandatory = next(i for i, c in enumerate(cases) if c['indicator'] == 'RSI')
    if damage == 'missing-deferred':
        del cases[deferred]
    elif damage == 'duplicate-id':
        cases[mandatory] = deepcopy(cases[deferred])
    elif damage == 'extraneous-id':
        # Valid legacy syntax, fixed length: not merely a malformed-ID check.
        cases[deferred]['id'] = 'legacy-0000000000000000-000000000000'
    elif damage == 'non-ZigZag-deferred':
        cases[deferred]['indicator'] = 'RSI'
    elif damage == 'missing-mandatory':
        del cases[mandatory]
    else:
        del cases[mandatory]['indicator']
    with pytest.raises((ValueError, AssertionError)) as error:
        archive.partition_cases(cases)
    message = str(error.value)
    assert len(message) > 12 and any(word in message.lower() for word in
        ('case', 'count', 'duplicate', 'missing', 'indicator', 'zigzag', 'partition', 'archive')), message


# The subprocess plugin records actual pytest item IDs, including marks, instead
# of computing a second partition with the production helper.
_COLLECT_PLUGIN = '''
import json
from pathlib import Path
import os
import sys

def pytest_collection_finish(session):
    items = [{'id': item.nodeid, 'marks': [m.name for m in item.iter_markers()]}
             for item in session.items]
    module = sys.modules['live_trading_indicators']
    roots = [str(p._environment.root) for p in session.config.pluginmanager.get_plugins()
             if hasattr(p, '_environment')]
    Path(os.environ['PARTITION_COLLECTION_OUT']).write_text(json.dumps({
        'items': items, 'import': str(Path(module.__file__).resolve()), 'roots': roots}))
'''


@pytest.fixture(scope='module')
def collected_profiles(tmp_path_factory):
    directory = tmp_path_factory.mktemp('partition-collection')
    (directory / 'partition_collection_probe.py').write_text(_COLLECT_PLUGIN, encoding='utf-8')
    result = {}
    profiles = {
        'mandatory': ['tests/indicators', 'tests/test_ZigZag.py',
                      '--ignore=tests/indicators/test_deferred_partition.py',
                      # Supplemental TASK-007 controls are outside the original 721.
                      '--ignore=tests/indicators/test_reduction_contract.py'],
        'deferred': ['tests/indicators/deferred_zigzag.py'],
    }
    for name, targets in profiles.items():
        output = directory / (name + '.json')
        env = os.environ.copy()
        env.pop('PYTEST_ADDOPTS', None)
        env.update(PYTHONPATH=os.pathsep.join(map(str, (ROOT / 'src', ROOT / 'tests', ROOT, directory))),
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTHONDONTWRITEBYTECODE='1',
                   PARTITION_COLLECTION_OUT=str(output))
        argv = [sys.executable, '-m', 'pytest', '--collect-only', '-q', '-p',
                'partition_collection_probe', '-o', 'cache_dir=' + str(directory / 'cache'), *targets]
        run = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        (directory / (name + '.log')).write_text(run.stdout + run.stderr, encoding='utf-8')
        assert run.returncode == 0, f'{argv!r}\n{run.stdout}\n{run.stderr}'
        profile = json.loads(output.read_text(encoding='utf-8'))
        assert profile['import'] == str(ROOT / 'src/live_trading_indicators/__init__.py')
        assert profile['roots'] and all(not Path(p).exists() for p in profile['roots']), 'child cleanup failed'
        for item in profile['items']:
            assert not {'skip', 'skipif', 'xfail'} & set(item['marks']), item
        result[name] = [item['id'] for item in profile['items']]
    return result


def _function(node):
    file, _, case = node.partition('::')
    return file + '::' + case.partition('[')[0]


INVENTORY = Path(__file__).resolve().parent / 'deferred_partition_inventory.json'
SMA_PREFIX = 'tests/indicators/test_manual.py::test_sma['
NEGATIVE_PREFIX = 'tests/indicators/test_manual.py::test_dataframe_source_rejects_'


def load_inventory():
    inventory = json.loads(INVENTORY.read_text(encoding='utf-8'))
    assert inventory['schemaVersion'] == 1, 'unsupported inventory schema'
    original = inventory['original']
    assert original['idSetSha256'] == ORIGINAL_SHA256, 'inventory original anchor differs'
    assert original['deferredIdSetSha256'] == DEFERRED_SHA256, 'inventory deferred anchor differs'
    assert (original['idCount'], original['mandatoryCount'], original['deferredCount']) == (721, 663, 58)
    assert (inventory['archive']['sourceCases'], inventory['archive']['mandatoryCases'],
            inventory['archive']['deferredCases']) == (362, 304, 58)
    return inventory


def test_inventory_is_the_frozen_split_after_one_accepted_migration(archive):
    inventory = load_inventory()
    migration, active = inventory['migration'], inventory['activeMandatoryIds']
    renames, retired = migration['renamedSmaCases'], migration['retiredConstructorRoutes']
    assert len(active) == len(set(active)) == 593, 'active mandatory inventory count changed'
    assert len(renames) == len(retired) == 70, 'accepted SMA migration size changed'
    time_kinds, timeframes = set(migration['timeKinds']), set(migration['timeframes'])
    scenarios = {tuple(pair) for pair in migration['scenarios']}
    assert (len(time_kinds), len(timeframes), len(scenarios)) == (2, 7, 5)
    twins = set()
    for pair in renames:
        old, current = pair['original'], pair['current']
        assert old.startswith(SMA_PREFIX) and current.startswith(SMA_PREFIX), old
        old_parts = old[len(SMA_PREFIX):-1].split('-')
        current_parts = current[len(SMA_PREFIX):-1].split('-')
        assert len(old_parts) == 5 and len(current_parts) == 4, old
        kind, flavor, tf, days, period = old_parts
        assert flavor == 'indicator' and kind in time_kinds and tf in timeframes, old
        assert (int(days), int(period)) in scenarios and current_parts == [kind, tf, days, period], old
        twins.add(SMA_PREFIX + '-'.join([kind, 'pool', tf, days, period]) + ']')
    assert set(retired) == twins, 'retired constructor routes differ from the rename twins'
    assert len(twins) == 70 and not twins & {pair['current'] for pair in renames}
    assert len(migration['negativeApiControls']) == len(set(migration['negativeApiControls'])) == 12
    assert all(n.startswith(NEGATIVE_PREFIX) for n in migration['negativeApiControls'])
    # The frozen 721-era split must be reconstructible from the inventory alone.
    currents = {pair['current'] for pair in renames}
    original_ids = ([n for n in active if n not in currents] + [pair['original'] for pair in renames]
                    + retired + [ARCHIVE_PREFIX + c + ']' for c in archive.DEFERRED_CASE_IDS])
    assert len(original_ids) == len(set(original_ids)) == 721, 'frozen original membership changed'
    assert _digest(original_ids) == ORIGINAL_SHA256, 'frozen original 721 coverage changed'


def _assert_collection_partition(mandatory, deferred, inventory):
    assert len(mandatory) == len(set(mandatory)), 'mandatory duplicate or count changed'
    assert len(deferred) == len(set(deferred)) == 58, 'deferred count/duplicate mismatch'
    assert all(n.startswith(DEFERRED_PREFIX) and n.endswith(']') for n in deferred), 'deferred wrapper/ID changed'
    deferred_ids = [n[len(DEFERRED_PREFIX):-1] for n in deferred]
    assert _digest(deferred_ids) == DEFERRED_SHA256, 'deferred fixed membership changed'
    # Only this filename is remapped; no testcase/parameter rewriting allowed.
    normalized = [n.replace('tests/indicators/deferred_zigzag.py::',
                            'tests/indicators/test_archive.py::', 1) for n in deferred]
    assert not set(mandatory) & set(normalized), 'mandatory/deferred overlap'
    active = inventory['activeMandatoryIds']
    era_functions = {_function(n) for n in active}
    collected_era = [n for n in mandatory if _function(n) in era_functions]
    assert sorted(collected_era) == sorted(active), 'active mandatory inventory membership changed'
    migration = inventory['migration']
    assert not set(migration['retiredConstructorRoutes']) & set(mandatory), \
        'retired constructor route reappeared in the collection'
    assert set(migration['negativeApiControls']) <= set(mandatory), \
        'accepted negative API control missing from the collection'
    # Rebuild the frozen original 721 IDs through the accepted migration and anchors.
    currents = {pair['current'] for pair in migration['renamedSmaCases']}
    original_ids = ([n for n in active if n not in currents]
                    + [pair['original'] for pair in migration['renamedSmaCases']]
                    + migration['retiredConstructorRoutes'] + normalized)
    assert len(original_ids) == 721, 'frozen original membership count changed'
    assert _digest(original_ids) == ORIGINAL_SHA256, 'frozen original 721 coverage changed'
    assert sum(n.startswith(ARCHIVE_PREFIX) for n in mandatory) == 304, 'archive count changed'
    assert any(n.startswith('tests/test_ZigZag.py::') for n in mandatory), 'live ZigZag lost'
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    zigzag = {c['id'] for c in manifest['cases'] if c['indicator'] == 'ZigZag'}
    mandatory_zz = [n for n in mandatory if n.startswith(ARCHIVE_PREFIX) and n[len(ARCHIVE_PREFIX):-1] in zigzag]
    assert len(mandatory_zz) == 32, 'other archival ZigZag cases lost'


def test_actual_pytest_collection_is_exact_original_bijection(collected_profiles):
    _assert_collection_partition(collected_profiles['mandatory'], collected_profiles['deferred'],
                                 load_inventory())


@pytest.mark.parametrize('damage', ['missing-id', 'duplicate-id', 'extraneous-id', 'removed-mandatory',
                                  'deferred-in-mandatory', 'mandatory-in-deferred', 'id-rewrite',
                                  'missing-archival-id', 'duplicate-archival-id', 'extraneous-archival-id',
                                  'same-count-replace', 'false-sma-rename', 'missing-negative-control'])
def test_collection_oracle_rejects_loss_overlap_or_id_mutation(collected_profiles, damage):
    mandatory, deferred = (list(collected_profiles[k]) for k in ('mandatory', 'deferred'))
    inventory = deepcopy(load_inventory())
    archive_ids = [i for i, n in enumerate(mandatory) if n.startswith(ARCHIVE_PREFIX)]
    if damage == 'missing-id':
        deferred.pop()
    elif damage == 'duplicate-id':
        deferred[-1] = deferred[0]
    elif damage == 'extraneous-id':
        deferred[-1] = DEFERRED_PREFIX + 'legacy-0000000000000000-000000000000]'
    elif damage == 'removed-mandatory':
        mandatory.pop(next(i for i, n in enumerate(mandatory) if n.startswith('tests/test_ZigZag.py::')))
    elif damage == 'deferred-in-mandatory':
        mandatory[0] = deferred[0].replace('deferred_zigzag.py', 'test_archive.py')
    elif damage == 'mandatory-in-deferred':
        deferred[0] = next(n for n in mandatory if n.startswith(ARCHIVE_PREFIX)).replace(
            'test_archive.py', 'deferred_zigzag.py')
    elif damage == 'id-rewrite':
        # Rewrite one parameter set inside a frozen era function; the count stays exact.
        era = {_function(n) for n in inventory['activeMandatoryIds']}
        index = next(i for i, n in enumerate(mandatory) if _function(n) in era and n.endswith(']'))
        mandatory[index] = mandatory[index][:-1] + '-renamed]'
    elif damage == 'missing-archival-id':
        mandatory.pop(archive_ids[0])
    elif damage == 'duplicate-archival-id':
        mandatory.append(mandatory[archive_ids[0]])
    elif damage == 'extraneous-archival-id':
        mandatory.append(ARCHIVE_PREFIX + 'legacy-0000000000000000-000000000000]')
    elif damage == 'same-count-replace':
        # One real archive ID is replaced by a well-formed but nonexistent one: counts stay exact.
        mandatory[archive_ids[0]] = ARCHIVE_PREFIX + 'legacy-0000000000000000-000000000000]'
    elif damage == 'false-sma-rename':
        pair = inventory['migration']['renamedSmaCases'][0]
        kind, tf, days, _period = pair['current'][len(SMA_PREFIX):-1].split('-')
        pair['current'] = SMA_PREFIX + '-'.join([kind, tf, days, '99']) + ']'
    else:
        assert damage == 'missing-negative-control'
        victim = next(i for i, n in enumerate(mandatory)
                      if n in set(inventory['migration']['negativeApiControls']))
        mandatory.pop(victim)
    with pytest.raises(AssertionError, match='count|duplicate|membership|overlap|coverage|route|control'):
        _assert_collection_partition(mandatory, deferred, inventory)


@pytest.mark.parametrize('module_name,case_id,expect_mismatch', [
    ('test_archive', 'legacy-a5500bce6379e2ce-c7154d074bf3', False),
    ('test_archive', 'legacy-da142be6bcd1c60c-8e3a4d199967', False),
    ('test_archive', 'legacy-7c2f093e4e5fba44-9c2054fc6b1b', False),
    ('deferred_zigzag', 'legacy-41a6fd8e04244722-b6fea441a801', True),
])
def test_both_wrappers_use_same_real_full_axis_strict_runner(
        archive, monkeypatch, module_name, case_id, expect_mismatch):
    import live_trading_indicators as lti
    module = importlib.import_module('indicators.' + module_name)
    original = reference.load_case(case_id)
    loaded, compared, frames, runner_calls = [], [], [], []
    real_indicators = lti.Indicators

    def construct(frame, *args, **kwargs):
        frames.append(frame.copy(deep=True))
        return real_indicators(frame, *args, **kwargs)

    def load(identifier):
        assert identifier == case_id
        case = reference.load_case(identifier)
        loaded.append(case)
        return case

    def compare(actual, case):
        compared.append((actual, case))
        assert case.dataset is loaded[0].dataset
        assert case.inputs is loaded[0].inputs
        assert case.expected is loaded[0].expected
        assert case.metadata['id'] == case_id
        policy = case.metadata['comparison']
        originals = original.metadata['comparison']
        for p in policy:
            old = next(o for o in originals if o['expected'] == p['expected'])
            for key in old:
                if key == 'actual' and p['expected'] == 'point_type':
                    wanted = 'pivot_types'
                elif key == 'actual' and old[key] == 'OBV' and p['expected'] == 'obv':
                    # The only approved OBV key mapping; every other policy field
                    # (axis, tolerances, slice, reasons) stays strict for that case too.
                    wanted = 'obv'
                else:
                    wanted = old[key]
                assert p[key] == wanted, f'comparison policy changed: {key}'
        return reference.assert_case(actual, case)

    def trace(frame, event, arg):
        if event == 'call' and frame.f_code is archive.run_archive_case.__code__:
            runner_calls.append(frame.f_code)

    monkeypatch.setattr(lti, 'Indicators', construct)
    previous_trace = sys.getprofile()
    try:
        sys.setprofile(trace)
        if expect_mismatch:
            with pytest.raises(AssertionError) as error:
                module.test_archive_case(SimpleNamespace(load_case=load, assert_case=compare), case_id)
            message = str(error.value)
            assert all(t in message for t in (case_id, 'field=pivot_types', 'time=', 'actual=', 'expected=')), message
        else:
            module.test_archive_case(SimpleNamespace(load_case=load, assert_case=compare), case_id)
    finally:
        sys.setprofile(previous_trace)
    assert len(runner_calls) == len(loaded) == len(frames) == 1, 'wrapper bypassed shared real runner'
    assert compared, 'wrapper bypassed strict comparator'
    frame = frames[0]
    assert len(frame) == original.dataset['rows'] == len(original.inputs['time'])
    np.testing.assert_array_equal(frame.time.to_numpy(), original.inputs['time'].astype(
        f'datetime64[{original.dataset["time_unit"]}]'))
    for field in ('open', 'high', 'low', 'close', 'volume'):
        np.testing.assert_array_equal(frame[field].to_numpy(), original.inputs[field])
    for actual, case in compared:
        np.testing.assert_array_equal(actual.time, frame.time.to_numpy())
        # Comparator must still reject a one-bar shift, including history before
        # any comparison start. Mutations are in-memory copies of actual only.
        fields = {p['actual'] for p in case.metadata['comparison']}
        shifted = {'time': actual.time + np.timedelta64(1, 'h'),
                   **{field: getattr(actual, field) for field in fields}}
        with pytest.raises(AssertionError, match='field=.*time=.*time axis differs'):
            reference.assert_case(shifted, case)
        if case.metadata['indicator'] == 'ZigZag':
            assert len(case.metadata['comparison']) == 1
            policy = case.metadata['comparison'][0]
            assert (policy['start'], policy['stop'], policy['atol'], policy['rtol'],
                    policy['nan'], policy['time_shift']) == (0, None, 0, 0, 'exact', 0)
            # An independent comparator probe uses frozen categories, then
            # damages a boundary point. It never supplies indicator expected.
            exact = {'time': actual.time.copy(), 'pivot_types': case.expected['point_type'].copy()}
            reference.assert_case(exact, case)
            exact['pivot_types'][0] = 1 if exact['pivot_types'][0] != 1 else -1
            with pytest.raises(AssertionError, match='field=pivot_types index=0 time=.*category differs'):
                reference.assert_case(exact, case)
