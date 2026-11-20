"""Account for every collected baseline ID without executing any indicator."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

CORE = 'tests/core/test_input_parameters.py::test_dates['
BOUNDS = 'tests/scenarios/test_intervals.py::test_fixed_bounds['
RANGES = 'tests/scenarios/test_indicator_ranges.py::test_legacy_indicator_range['
ARCHIVE = 'tests/indicators/test_archive.py::test_archive_case['
DUPLICATES = {'test_supertrend@13-v1-c0': 'test_supertrend@13-v0-c0',
              'test_supertrend@13-v3-c0': 'test_supertrend@13-v2-c0',
              'test_vwap1@11-v1-c0': 'test_vwap1@11-v0-c0',
              'test_vwap2@28-v1-c0': 'test_vwap2@28-v0-c0'}


def digest(ids):
    return hashlib.sha256(''.join(i + '\n' for i in sorted(ids)).encode()).hexdigest()


def account(before, after):
    for profile in (before, after):
        assert all(not {'skip', 'skipif', 'xfail'} & set(i['marks']) for i in profile['items'])
    old = [i['id'] for i in before['items']]
    new = [i['id'] for i in after['items']]
    assert len(old) == len(set(old)), 'duplicate baseline ID'
    assert len(new) == len(set(new)), 'duplicate candidate ID'
    available = set(new)
    rows = []
    for source in old:
        targets = [source]
        status, reason = 'preserved', 'Same collected ID and unchanged assertions/input history.'
        if source not in available:
            status = 'removed-duplicate'
            if source.startswith(CORE):
                date, api, tf, symbol = source[len(CORE):-1].split('-', 3)
                assert tf not in ('1m', '5m', '1h') and symbol != 'etcusdt'
                assert (date, api) != ('int', 'pool')
                # Preserve the complete date/API/timeframe interaction and the
                # complete date/API/market interaction as well as market/timeframe.
                targets = [f'{CORE}{date}-{api}-{tf}-etcusdt]',
                           f'{CORE}{date}-{api}-1h-{symbol}]',
                           f'{CORE}int-pool-{tf}-{symbol}]']
                reason = ('Identical local quotes for each market; date conversion precedes market dispatch. '
                          'Full 1m/5m crosses retain market-specific pagination limits 1000/1500/500. '
                          'Targets preserve date/API/TF, date/API/market and market/TF combinations; '
                          'no history length, output, dtype or assertion changes.')
            elif source.startswith(BOUNDS):
                config, tf, symbol = source[len(BOUNDS):-1].split('-', 2)
                assert config == 'clear' and tf != '1h'
                targets = [f'{BOUNDS}default-{tf}-{symbol}]', f'{BOUNDS}clear-1h-{symbol}]']
                reason = ('Fixture already applies the same clear_data configuration in both cases; '
                          'only log_level DEBUG/INFO differs. Preserve full range/cache checks for '
                          'this symbol/TF and both log levels for every symbol at 1h.')
            elif source.startswith(RANGES):
                matches = [(a, b) for a, b in DUPLICATES.items() if source[len(RANGES):].startswith(a + '-')]
                assert len(matches) == 1, source
                a, b = matches[0]
                targets = [RANGES + source[len(RANGES):].replace(a + '-', b + '-', 1)]
                reason = ('Identical complete runtime record except historical variant label; '
                          'same symbol, TF, kwargs, requested dates, pool history, incomplete flag, '
                          'source states, warmup, restart assertions and runner. No archived oracle removed.')
            else:
                raise AssertionError('Unaccounted baseline ID: ' + source)
        assert targets and set(targets) <= available, (source, targets)
        rows.append({'source': source, 'status': status, 'targets': targets, 'reason': reason})
    assert Counter(r['status'] for r in rows)['removed-duplicate'] == 100
    inventory = json.loads((Path(__file__).resolve().parents[2] /
                            'tests/scenarios/legacy_indicator_cases.json').read_text())['cases']
    proofs = []
    for source, target in DUPLICATES.items():
        def record(key):
            name, variant, call = key.rsplit('-', 2)
            matches = [c for c in inventory if c['legacy'].split('::')[-1] == name and
                       c['variant'] == int(variant[1:]) and c['call'] == int(call[1:])]
            assert len(matches) == 1, key
            return {k: v for k, v in matches[0].items() if k != 'variant'}
        original, replacement = record(source), record(target)
        assert json.dumps(original, sort_keys=True) == json.dumps(replacement, sort_keys=True), (source, target)
        proofs.append({'source_variant': source, 'target_variant': target,
                       'runtime_record': original,
                       'sha256': hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()})
    added = sorted(available - set(old))
    assert sum(i.startswith('tests/core/test_reduction_examples.py::') for i in added) == 8
    assert all(i.startswith('tests/core/test_reduction_examples.py::') or
               i.startswith('tests/indicators/test_reduction_contract.py::') for i in added), added
    assert {i for i in old if i.startswith(ARCHIVE)} == {i for i in new if i.startswith(ARCHIVE)}
    assert sum(i.startswith(ARCHIVE) for i in old) == 304
    assert sum(i.startswith('tests/indicators/test_deferred_partition.py::') for i in old) == 20
    assert {i for i in old if i.startswith('tests/indicators/')} <= set(new)
    budget = 'tests/scenarios/test_live_refresh_budget.py::'
    assert {i for i in old if i.startswith(budget)} == {i for i in new if i.startswith(budget)}
    assert sum(i.startswith(budget) for i in old) == 64
    scenario_old = [i for i in old if i.startswith('tests/scenarios/') and not i.startswith(budget)]
    assert len(scenario_old) == 1040
    for protected in ('test_live.py', 'test_calendar.py', 'test_repainting.py', 'test_range_contract.py'):
        prefix = 'tests/scenarios/' + protected + '::'
        assert {i for i in old if i.startswith(prefix)} == {i for i in new if i.startswith(prefix)}
    return {'schema_version': 1,
            'base': 'b321328c2ca310e4e87c42b4367e792b5fb2a8ce', 'baseline_count': len(old), 'candidate_count': len(new),
            'baseline_ids_sha256': digest(old), 'candidate_ids_sha256': digest(new),
            'runtime_equivalence_proofs': proofs,
            'statuses': {key: sum(r['status'] == key for r in rows)
                         for key in ('preserved', 'replaced', 'removed-duplicate')}, 'added': added, 'mapping': rows,
            'historical_scenarios': {'original': 1040, 'budget': 64,
                'preserved': sum(r['status'] == 'preserved' and r['source'] in scenario_old for r in rows),
                'removed_duplicate': sum(r['status'] != 'preserved' and r['source'] in scenario_old for r in rows)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = account(json.loads(args.baseline.read_text()), json.loads(args.candidate.read_text()))
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'mapping'}, indent=2))


if __name__ == '__main__':
    main()
