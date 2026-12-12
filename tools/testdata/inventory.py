"""Static inventory: test modules are parsed, never imported or collected."""

import ast
import datetime as dt
import hashlib
import itertools
import re
import subprocess
from pathlib import Path

from .legacy import encode_outputs, read_legacy
from .schema import sha256

BASE_COMMIT = '8b0287ec427898abead5a15e6c5042e019ab3b75'
SYMBOLS = [p + s for s in ('btcusdt', 'ethusdt', 'etcusdt') for p in ('', 'um/', 'cm/')]
SYMBOLS = [s.replace('usdt', 'usd_perp') if s.startswith('cm/') else s for s in SYMBOLS] + ['um/xrpusdt']
DOMAINS = {
    'a_symbol': SYMBOLS, 'test_symbol': ['um/btcusdt'], 'test_source': ['binance'],
    'a_big_timeframe': ['1h', '2h', '4h', '6h', '8h', '12h', '1d'],
}
DOMAINS.update({
    'a_timeframe': ['1m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h', '12h', '1d'],
    'a_timeframe_short': ['1m', '1h', '12h', '1d'],
    'a_ccxt_symbol': ['BTC/USDT', 'ETH/USDT', 'ETC/USDT'],
})


PATTERN = re.compile(r'^(get_\w+)-(.+?)-(\d+[mhdw])-(\d{4}-\d\d-\d\d)-(\d{4}-\d\d-\d\d)(.*)\.test_dat$')


def value(node, env):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        return [value(n, env) for n in node.elts]
    if isinstance(node, ast.Attribute) and re.fullmatch(r't\d+[mhdw]', node.attr):
        return node.attr[1:]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        return value(node.left, env) * value(node.right, env)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -value(node.operand, env)
    raise ValueError(f'dynamic expression: {ast.unparse(node)}')


def parameter_sets(function):
    variants = [{}]
    for decorator in function.decorator_list:
        if not isinstance(decorator, ast.Call) or not ast.unparse(decorator.func).endswith('.parametrize'):
            continue
        names = [n.strip() for n in value(decorator.args[0], {}).split(',')]
        rows = []
        if not isinstance(decorator.args[1], (ast.List, ast.Tuple)):
            return []
        for row in decorator.args[1].elts:
            if isinstance(row, ast.Call):
                continue  # Dynamic live pytest.param rows remain in the textual node inventory.
            try:
                data = value(row, {})
                rows.append(dict(zip(names, data if len(names) > 1 else [data])))
            except ValueError:
                continue
        variants = [dict(a, **b) for a in variants for b in rows]
    fixtures = [a.arg for a in function.args.args if a.arg in DOMAINS]
    return [dict(row, **dict(zip(fixtures, fixture_values))) for row in variants
            for fixture_values in itertools.product(*(DOMAINS[n] for n in fixtures))]


def comparisons(function, variable, fields, env):
    result = []
    for call in ast.walk(function):
        if not isinstance(call, ast.Call) or ast.unparse(call.func) != 'compare_with_nan':
            continue
        if not ast.unparse(call.args[1]).startswith(variable + '.'):
            continue
        ref = call.args[1]
        start, stop = 0, None
        if isinstance(ref, ast.Subscript):
            if not isinstance(ref.slice, ast.Slice):
                raise ValueError('unsupported comparison index')
            start = value(ref.slice.lower, {}) if ref.slice.lower else 0
            stop = value(ref.slice.upper, {}) if ref.slice.upper else None
            ref = ref.value
        actual = call.args[0]
        if isinstance(actual, ast.Subscript):
            actual = actual.value
        scale = 1.0
        if isinstance(actual, ast.BinOp) and isinstance(actual.op, ast.Mult):
            scale, actual = value(actual.right, {}), actual.left
        result.append({'actual': actual.attr, 'expected': ref.attr, 'atol': value(call.args[2], {})
                       if len(call.args) > 2 else 1e-8, 'rtol': 0.0, 'start': start, 'stop': stop,
                       'nan': 'exact', 'time_shift': 0, 'actual_scale': scale,
                       'reason': 'Original compare_with_nan slice and absolute tolerance.'})
    for field in set(fields) - {r['expected'] for r in result}:
        result.append({'actual': 'signal' if field == 'is_reversal' else None, 'expected': field,
                       'atol': 0.0, 'rtol': 0.0, 'start': 0, 'stop': None, 'nan': 'exact', 'time_shift': 0,
                       'actual_scale': 1.0, 'reason': 'Original abs(signal) comparison maps missing flag to zero.'
                       if field == 'is_reversal' else 'Archived output retained; original has no asserted comparison.'})
    if function.name == 'test_stohastic' and env.get('smooth') != 1:
        for policy in result:
            if policy['expected'] == 'oscillator':
                policy.update(actual=None, reason='Original comparison guarded by smooth == 1; output preserved.')
    return sorted(result, key=lambda r: r['expected'])


def category(path, function=None):
    name = path.stem
    if function is not None and function.name == 'test_calendar_volume_indicators_match_manual_4h':
        return ['core']
    if function is not None and function.name == 'test_sma_after_ohlcv_live_with_incomplete_bar':
        return ['scenarios']
    if name.startswith('test_scenario_'):
        return ['scenarios']
    if name in ('test_ccxt', 'test_ccxt_others', 'test_calendar_ccxt'):
        return ['adapters', 'network']
    if name == 'test_downloads':
        return ['core', 'adapters']
    if name in {'test_' + n for n in ('common', 'bad_parameters', 'input_parameters', 'output_series',
                                     'pandas_source', 'blocks_cach', 'calendar_tf', '1w_tf', 'restore_bar_data',
                                     'check_bar_data', 'OHLCV_fix_errors', 'plot', 'benchmark')}:
        return ['core']
    return ['indicators']


def scan_tests(root):
    tests, candidates = [], []
    root = Path(root)
    tracked = subprocess.check_output(
        ['git', '-C', str(root), 'ls-tree', '-r', '--name-only', BASE_COMMIT, '--', 'tests'], text=True)
    for relative in sorted(tracked.splitlines()):
        path = root / relative
        if not path.name.startswith('test_') or path.suffix != '.py':
            continue
        source_bytes = subprocess.check_output(['git', '-C', str(root), 'show', BASE_COMMIT + ':' + relative])
        tree = ast.parse(source_bytes)
        for function in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith('test_')):
            node = f'{path.relative_to(root).as_posix()}::{function.name}@{function.lineno}'
            tests.append({'node': node, 'source_sha256': hashlib.sha256(source_bytes).hexdigest(),
                          'categories': category(path, function),
                          'parameters': [ast.unparse(d) for d in function.decorator_list],
                          'fixtures': [a.arg for a in function.args.args],
                          'status': 'preserved', 'target': '/'.join(category(path, function)),
                          'assertions': [ast.unparse(n.test) for n in ast.walk(function) if isinstance(n, ast.Assert)]})
            for initial in parameter_sets(function):
                env = dict(initial)
                source = env.get('test_source', env.get('source'))
                begin, end = env.get('time_begin'), env.get('time_end')
                ohlcv = None
                indicator_name, indicator_parameters = None, {}
                for stmt in function.body:
                    if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
                        continue
                    if not isinstance(stmt.targets[0], ast.Name):
                        continue
                    variable, expr = stmt.targets[0].id, stmt.value
                    if isinstance(expr, ast.Call) and ast.unparse(expr.func) == 'lti.Indicators':
                        try:
                            source = value(expr.args[0], env)
                            if len(expr.args) >= 3:
                                begin, end = value(expr.args[1], env), value(expr.args[2], env)
                        except ValueError:
                            pass
                    elif isinstance(expr, ast.Call) and ast.unparse(expr.func).endswith('.OHLCV'):
                        try:
                            symbol, timeframe = [value(a, env) for a in expr.args[:2]]
                            if len(expr.args) >= 4:
                                begin, end = [value(a, env) for a in expr.args[2:4]]
                            ohlcv = {'source': source, 'symbol': symbol, 'timeframe': timeframe,
                                     'requested_range': [begin, end]}
                        except ValueError:
                            ohlcv = None
                    elif (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
                          and isinstance(expr.func.value, ast.Name) and expr.func.value.id == 'indicators'):
                        indicator_name = expr.func.attr
                        try:
                            indicator_parameters = {kw.arg: value(kw.value, env) for kw in expr.keywords}
                        except ValueError:
                            indicator_name = None
                    elif isinstance(expr, ast.Call) and ast.unparse(expr.func) == 'get_ref_values' and ohlcv:
                        try:
                            family = value(expr.args[0], env)
                            fields = [f.strip() for f in value(expr.args[2], env).split(',')]
                            args = [value(a, env) for a in expr.args[3:]]
                            if not all(type(x) is str for x in (source, symbol, timeframe, begin, end)):
                                continue
                            if indicator_name is None:
                                continue
                            key = f'{family}-{symbol.replace("/", "_")}-{timeframe}-{begin}-{end}'
                            key += ','.join(str(a) for a in args) + '.test_dat'
                            candidates.append(dict(ohlcv, legacy_filename=key, indicator=indicator_name,
                                                   parameters=indicator_parameters, legacy_arguments=args,
                                                   outputs=fields,
                                                   comparison=comparisons(function, variable, fields, env),
                                                   source_node=node))
                        except ValueError:
                            continue
                    else:
                        try:
                            env[variable] = value(expr, env)
                        except ValueError:
                            pass
    return tests, candidates


def inventory(archive, source_root):
    tests, candidates = scan_tests(source_root)
    by_name = {}
    for candidate in candidates:
        by_name.setdefault(candidate['legacy_filename'], []).append(candidate)
    files = []
    for path in sorted(Path(archive).iterdir()):
        if not path.is_file():
            raise ValueError(f'archive entry is not a file: {path}')
        entry = {'filename': path.name, 'sha256': sha256(path), 'bytes': path.stat().st_size,
                 'generator_version': None}
        if path.suffix == '.zip':
            entry.update(kind='ohlcv_source_archive', status='retained-original')
        else:
            match = PATTERN.fullmatch(path.name)
            entry.update(kind='expected', family=match[1] if match else None)
            if match:
                entry['legacy_key'] = {'symbol_token': match[2], 'timeframe': match[3],
                                       'date_bounds': [match[4], match[5]], 'parameter_suffix': match[6]}
            arrays, outputs = encode_outputs(read_legacy(path, path.name), path.name)
            entry.update(rows=len(next(iter(arrays.values()))), outputs=outputs)
            matches = by_name.get(path.name, [])
            unique = {}
            for candidate in matches:
                semantic = {k: v for k, v in candidate.items() if k != 'source_node'}
                unique.setdefault(repr(semantic), dict(semantic, source_nodes=[]))['source_nodes'].append(
                    candidate['source_node'])
            entry['candidates'] = list(unique.values())
            entry['status'] = 'matched' if len(unique) == 1 else 'unresolved'
            if len(unique) != 1:
                entry['reason'] = 'No exact static test key' if not unique else 'Ambiguous legacy key'
            elif set(unique[next(iter(unique))]['outputs']) != set(arrays):
                entry.update(status='unresolved', reason='Legacy fields differ from source test')
            elif match:
                days = (dt.date.fromisoformat(match[5]) - dt.date.fromisoformat(match[4])).days + 1
                minutes = int(match[3][:-1]) * {'m': 1, 'h': 60, 'd': 1440, 'w': 10080}[match[3][-1]]
                if days * 1440 // minutes != entry['rows']:
                    entry.update(status='unresolved', reason='Length differs from full requested time grid')
        files.append(entry)
    conftest = subprocess.check_output(
        ['git', '-C', str(source_root), 'show', BASE_COMMIT + ':tests/conftest.py'])
    fixture_domains = dict(DOMAINS)
    fixture_domains['ohlcv_set'] = [
        {'files': value(call.args[0], {}), 'timeframe': value(call.args[1], {}),
         'symbol': value(call.args[2], {}), 'date_start': value(call.args[3], {})}
        for call in ast.walk(ast.parse(conftest)) if isinstance(call, ast.Call)
        and ast.unparse(call.func) == 'ohlcv_set']
    return {'source_commit': BASE_COMMIT, 'tests': tests, 'files': files,
            'fixture_domains': fixture_domains,
            'unarchived_static_keys': sorted(set(by_name) - {f['filename'] for f in files})}
