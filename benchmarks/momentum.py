"""TASK-037: choose the MOM numerical kernel (Numba loop vs vectorized NumPy) by measurement.

Two equivalent kernels are compared. The `numba` arm is the accepted TASK-036 loop with
`@njit(cache=True)`; the `numpy` arm is the vectorized candidate: one new float64 result, NaN
prefix, `np.subtract(values[period:], values[:n - period], out=result[period:])` for period < n
and an all-NaN result for period >= n. Result allocation and filling are inside the timed call
for both arms; data preparation, verification and reporting are outside.

The shipped library module keeps exactly one kernel and no public switch. This benchmark keeps
both copies for reproduction and rebinds `MOM.mom_calculate` inside the benchmark process only,
always through the same minimal counting observer (identical for both arms, disclosed per record).

All caches stay outside the Git checkout: the parent `run` sets NUMBA_CACHE_DIR, MPLCONFIGDIR,
XDG_CACHE_HOME and TMPDIR under --evidence and PYTHONDONTWRITEBYTECODE=1 for every child.

Roles (see the task evidence API.md for the full report schema):

    env          environment receipt (CPU, versions, git, loadavg)
    equivalence  edge matrix + numeric equivalence of both kernels on identical inputs
    warm         one independent timed series of warm kernel calls in a new process
    cold         first kernel calculation in a new process (jit disk cache empty/populated)
    public       one independent series of real offline `pool.MOM(...)` calls, both variants
    run          parent orchestrator: children, raw save, report.json, summary.md, cleanup check
    verify       separate readback: schema, recomputed medians, digests, counters, receipt
"""

import argparse
import gc
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import time
from time import perf_counter, perf_counter_ns

import numpy as np
from numba import njit

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261121
VARIANTS = ('numba', 'numpy')
FULL_LENGTHS = (300_000, 600_000)
SMALL_LENGTHS = (2_000, 4_000)
PERIODS = (10, 1, 252)          # primary first, then the lag controls
SCHEMA = 'lti-mom-bench/1'


# ------------------------------------------------------------------------------ kernels

@njit(cache=True)
def numba_kernel(values, period):
    n = len(values)
    result = np.empty(n, dtype=np.float64)

    warmup = period if period < n else n
    result[:warmup] = np.nan

    for t in range(period, n):
        result[t] = values[t] - values[t - period]

    return result


def numpy_kernel(values, period):
    n = len(values)
    result = np.empty(n, dtype=np.float64)

    if period >= n:
        result[:] = np.nan
        return result

    result[:period] = np.nan
    # values[:n - period] is the same view as values[:-period] for every reachable period >= 1
    # and keeps the numba loop's degenerate behavior if a direct caller passes period == 0.
    np.subtract(values[period:], values[:n - period], out=result[period:])

    return result


KERNELS = {'numba': numba_kernel, 'numpy': numpy_kernel}


# ----------------------------------------------------------------------- deterministic data

def make_close(n, seed=SEED):
    rng = np.random.default_rng(seed)
    steps = rng.normal(0.0, 0.001, n)
    return 100.0 * np.exp(np.cumsum(steps))


def make_values(n, seed=SEED):
    """Kernel input with the real offline OHLCV field properties: 1-D float64, C-contiguous,
    read-only (offline pools set read_only = True on the source columns)."""
    arr = np.ascontiguousarray(make_close(n, seed), dtype=np.float64)
    arr.setflags(write=False)
    return arr


def offline_frame(n):
    close = make_close(n)
    opening = np.empty(n)
    opening[0] = close[0]
    opening[1:] = close[:-1]
    high = np.maximum(opening, close) + 0.5
    low = np.minimum(opening, close) - 0.5
    volume = (np.arange(n, dtype=np.float64) * 17) % 29 + 0.5

    import pandas as pd
    return pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=n,
                              freq=pd.to_timedelta(np.timedelta64(1, 'm'))),
        'open': opening, 'high': high, 'low': low, 'close': close, 'volume': volume,
    })


def profiles(mode):
    lengths = FULL_LENGTHS if mode == 'full' else SMALL_LENGTHS
    return [(n, period) for n in lengths for period in PERIODS]


def field_properties(arr):
    return {
        'dtype': str(arr.dtype),
        'ndim': int(arr.ndim),
        'shape': list(arr.shape),
        'strides': list(arr.strides),
        'c_contiguous': bool(arr.flags['C_CONTIGUOUS']),
        'aligned': bool(arr.flags['ALIGNED']),
        'writeable': bool(arr.flags['WRITEABLE']),
    }


def array_digest(arr):
    return 'sha256:' + hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()


def properties_match(left, right):
    keys = ('dtype', 'ndim', 'strides', 'c_contiguous', 'aligned', 'writeable')
    return all(left[key] == right[key] for key in keys)


# --------------------------------------------------------------------------- verification

def mom_oracle(values, period):
    """Independent scalar reference: mom[t] = x[t] - x[t-period], first min(p, n) entries NaN."""
    source = [float(value) for value in values]
    out = [float('nan')] * len(source)
    for index in range(len(source)):
        if index >= period:
            out[index] = source[index] - source[index - period]
    return out


def result_problems(values, period, result):
    problems = []
    n = len(values)

    if not isinstance(result, np.ndarray):
        return [f'type={type(result).__name__} expected numpy.ndarray']
    if result.dtype != np.dtype('float64'):
        problems.append(f'dtype={result.dtype} expected float64')
    if result.shape != (n,):
        problems.append(f'shape={result.shape} expected {(n,)}')
        return problems

    warmup = min(period, n)
    expected_nan = np.zeros(n, dtype=bool)
    if warmup:
        expected_nan[:warmup] = True
    if period < n:
        expected_nan[period:] = np.isnan(values[period:]) | np.isnan(values[:n - period])
    if not np.array_equal(np.isnan(result), expected_nan):
        problems.append('nan mask differs')

    candidates = {warmup, warmup + 1, n // 3, n // 2, (2 * n) // 3, n - 1, n - 2}
    for index in sorted(candidates):
        if period <= index < n:
            left, right = float(values[index]), float(values[index - period])
            if math.isnan(left) or math.isnan(right):
                continue  # NaN endpoints are covered by the NaN mask check above
            if result[index] != left - right:
                problems.append(f'value differs at index={index}')
                break

    return problems


def vectors_equal_nan(left, right):
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def bytes_identical(left, right):
    if left.shape != right.shape:
        return False
    return np.array_equal(np.ascontiguousarray(left).view(np.uint64),
                          np.ascontiguousarray(right).view(np.uint64))


# ------------------------------------------------------------------------------ support

def git(*args):
    return subprocess.run(('git', *args), cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()


def git_state():
    status = subprocess.run(('git', 'status', '--porcelain', '--ignored'), cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout
    return {'head': git('rev-parse', 'HEAD'), 'branch': git('branch', '--show-current'),
            'clean': status == '', 'porcelain': status.splitlines()[:20]}


def source_receipt():
    """Actual imported modules with sha256 and the git blob at HEAD."""
    receipt = {}
    for name in ('live_trading_indicators.indicators_set.MOM',
                 'live_trading_indicators.indicators_set',
                 'live_trading_indicators.indicator_data'):
        module = importlib.import_module(name)
        path = Path(module.__file__).resolve()
        raw = path.read_bytes()
        relative = path.relative_to(ROOT).as_posix()
        try:
            blob = git('rev-parse', f'HEAD:{relative}')
            actual = subprocess.run(('git', 'hash-object', '--stdin'), cwd=ROOT, input=raw,
                                    capture_output=True, check=True).stdout.decode().strip()
            matches = actual == blob
        except subprocess.CalledProcessError:
            blob, matches = None, False
        receipt[name] = {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
                         'git_blob_head': blob, 'matches_head_blob': bool(matches)}
    return receipt


def module_state():
    module = importlib.import_module('live_trading_indicators.indicators_set.MOM')
    source = Path(module.__file__).read_text()
    has_njit = '@njit' in source
    has_subtract = 'np.subtract(' in source
    if has_njit and not has_subtract:
        shipped = 'numba'
    elif has_subtract and not has_njit:
        shipped = 'numpy'
    else:
        shipped = 'mixed'
    kernel = module.mom_calculate
    return {'shipped_kernel': shipped, 'mom_module': str(module.__file__),
            'kernel_is_numba_dispatcher': type(kernel).__module__.startswith('numba')}


def env_receipt():
    import llvmlite
    import numba
    model = ''
    try:
        with open('/proc/cpuinfo') as handle:
            for line in handle:
                if line.startswith('model name'):
                    model = line.split(':', 1)[1].strip()
                    break
    except OSError:
        pass
    return {
        'cpu_model': model or platform.processor(),
        'cpu_count': os.cpu_count(),
        'affinity': len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else None,
        'platform': platform.platform(),
        'python': sys.version.split()[0],
        'numpy': np.__version__,
        'numba': numba.__version__,
        'llvmlite': llvmlite.__version__,
        'git': git_state(),
        'loadavg': list(os.getloadavg()),
    }


def timed_calls(kernel, values, period, repeats, warmups=3):
    """Warm the kernel (compilation included) outside the timer, then time each call."""
    for _ in range(warmups):
        result = kernel(values, period)

    times = []
    gc.disable()
    try:
        for _ in range(repeats):
            start = perf_counter_ns()
            result = kernel(values, period)
            times.append(perf_counter_ns() - start)
    finally:
        gc.enable()
    return result, times


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, default=str) + '\n')


def read_json(path):
    return json.loads(Path(path).read_text())


def resolve_raw(raw, raw_dir):
    path = Path(raw)
    if path.is_file():
        return path
    candidate = Path(raw_dir) / path.name
    return candidate if candidate.is_file() else path


def evict_mom_keys(pool):
    """Remove only MOM result-cache entries; OHLCV and everything else stay put."""
    keys = [key for key in tuple(pool.cache) if key[0] == 'MOM']
    for key in keys:
        del pool.cache[key]
    return len(keys)


class Observer:
    """Minimal identical observer: counts kernel invocations, the same wrapper for both arms.

    It lives on the public path (not in the kernel-level warm/cold timings) and adds one Python
    call layer per MOM calculation to BOTH variants equally; every public record discloses it."""

    def __init__(self, kernel):
        self.kernel = kernel
        self.count = 0

    def __call__(self, values, period):
        self.count += 1
        return self.kernel(values, period)


# ------------------------------------------------------------------------------ roles

def role_env(args):
    receipt = env_receipt()
    receipt['argv'] = list(sys.argv)
    print(json.dumps(receipt, indent=1))
    return 0


def role_equivalence(args):
    module = importlib.import_module('live_trading_indicators.indicators_set.MOM')
    lengths = SMALL_LENGTHS if args.profile_mode == 'small' else FULL_LENGTHS
    cases = []
    problems = []

    def run_case(label, values, period):
        before = array_digest(values)
        result_n = numba_kernel(values, period)
        result_v = numpy_kernel(values, period)
        case = {'label': label, 'n': len(values), 'period': int(period),
                'numba_problems': result_problems(values, period, result_n),
                'numpy_problems': result_problems(values, period, result_v),
                'equal_nan': bool(vectors_equal_nan(result_n, result_v)),
                'byte_identical': bool(bytes_identical(result_n, result_v)),
                'digest_numba': array_digest(result_n),
                'digest_numpy': array_digest(result_v),
                'input_unchanged': array_digest(values) == before}
        problems.extend(f'{label}: {p}' for p in case['numba_problems'])
        problems.extend(f'{label}: {p}' for p in case['numpy_problems'])
        if not case['equal_nan']:
            problems.append(f'{label}: kernels differ under equal_nan')
        if not case['input_unchanged']:
            problems.append(f'{label}: input array changed')
        oracle = np.array(mom_oracle(values, period))
        for name, result in (('numba', result_n), ('numpy', result_v)):
            if not vectors_equal_nan(result, oracle):
                problems.append(f'{label}: {name} differs from the scalar oracle')
        cases.append(case)
        return result_n, result_v

    for n in (1, 2, 3, 6, 12, 17):
        walk = make_values(n)
        arrays = {'walk': walk, 'zeros': np.zeros(n, dtype=np.float64)}
        for name in ('head-nan', 'tail-nan', 'middle-nan', 'pair-nan'):
            arrays[name] = walk.copy()
        arrays['head-nan'][0] = np.nan
        arrays['tail-nan'][-1] = np.nan
        arrays['middle-nan'][n // 2] = np.nan
        if n > 4:
            arrays['pair-nan'][2] = np.nan
            arrays['pair-nan'][min(2 + 3, n - 1)] = np.nan
        for name, array in arrays.items():
            array.setflags(write=False)
            for period in (1, 2, 3, 5, 6, 7, 10, n, n + 1, 2 ** 31):
                run_case(f'edge/{name}/n{n}/p{period}', array, period)

    profile_digests = []
    for n in lengths:
        values = make_values(n)
        for period in PERIODS:
            result_n, result_v = run_case(f'profile/n{n}/p{period}', values, period)
            profile_digests.append({'n': n, 'period': period, 'digest': array_digest(result_n),
                                    'byte_identical': bytes_identical(result_n, result_v)})

    import live_trading_indicators as lti
    real_n = min(lengths[0], 20_000)
    pool = lti.Indicators(offline_frame(real_n), print_log=False)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    real_props = field_properties(np.asarray(ohlcv.data['close']))
    synthetic_props = field_properties(make_values(real_n))
    field = {'real_offline_close': real_props, 'synthetic_input': synthetic_props,
             'match': properties_match(real_props, synthetic_props), 'n': real_n}
    if not field['match']:
        problems.append('synthetic inputs do not match the real offline OHLCV field properties')

    state = module_state()
    shipped = state['shipped_kernel']
    shipped_ok = shipped in KERNELS
    if shipped_ok:
        probe = make_values(real_n)
        for period in (1, 10):
            if not bytes_identical(KERNELS[shipped](probe, period), module.mom_calculate(probe, period)):
                shipped_ok = False
                problems.append(f'shipped kernel does not byte-match the {shipped} benchmark arm')

    record = {'role': 'equivalence', 'schema': SCHEMA, 'profile_mode': args.profile_mode,
              'status': 'pass' if not problems else 'fail', 'cases': len(cases),
              'cases_problems': problems[:40], 'profile_digests': profile_digests,
              'field_properties': field, 'module': state, 'shipped_matches_arm': shipped_ok,
              'source': source_receipt(), 'observer': 'none (kernels called directly)'}
    write_json(args.out, record)
    print(json.dumps({'status': record['status'], 'cases': len(cases), 'problems': problems[:10]}))
    return 0 if record['status'] == 'pass' else 1


def role_warm(args):
    records = []
    problems = []
    order = []
    for index, (n, period) in enumerate(profiles(args.profile_mode)):
        first = VARIANTS[(args.series_index + index) % len(VARIANTS)]
        order.append({'n': n, 'period': period, 'order_first': first})
        values = make_values(n)
        provenance = {'n': n, 'seed': SEED, 'formula': '100*exp(cumsum(normal(0, 0.001)))',
                      'properties': field_properties(values), 'digest': array_digest(values)}
        results = {}
        for variant in (first,) + tuple(v for v in VARIANTS if v != first):
            result, times = timed_calls(KERNELS[variant], values, period, args.repeats)
            problems.extend(f'warm/{variant}/n{n}/p{period}: {p}'
                            for p in result_problems(values, period, result))
            results[variant] = {'variant': variant, 'n': n, 'period': period,
                                'series_index': args.series_index, 'order_first': first,
                                'times_ns': [int(t) for t in times],
                                'digest': array_digest(result), 'provenance': provenance,
                                'gc_disabled_during_timing': True,
                                'observer': 'none (kernel called directly)'}
        if results['numba']['digest'] != results['numpy']['digest']:
            problems.append(f'warm/n{n}/p{period}: digests differ between arms')
        records.extend([results['numba'], results['numpy']])

    record = {'role': 'warm', 'schema': SCHEMA, 'profile_mode': args.profile_mode,
              'series_index': args.series_index, 'repeats': args.repeats, 'order': order,
              'records': records, 'problems': problems, 'module': module_state(),
              'git': git_state(), 'loadavg_start': list(os.getloadavg())}
    write_json(args.out, record)
    print(json.dumps({'role': 'warm', 'series': args.series_index, 'problems': len(problems)}))
    return 0 if not problems else 1


def jit_listing(directory):
    path = Path(directory)
    if not path.is_dir():
        return {'exists': False, 'files': 0, 'bytes': 0, 'names': []}
    names = sorted(item.name for item in path.rglob('*') if item.is_file())
    total = sum(item.stat().st_size for item in path.rglob('*') if item.is_file())
    return {'exists': True, 'files': len(names), 'bytes': total, 'names': names[:20]}


def shipped_import_ms():
    """Fresh-interpreter import of the shipped MOM module, without this benchmark's imports."""
    code = ('import time; _t = time.perf_counter_ns(); '
            'import live_trading_indicators.indicators_set.MOM; '
            'print((time.perf_counter_ns() - _t) / 1e6)')
    proc = subprocess.run((sys.executable, '-c', code), cwd=ROOT, env=os.environ.copy(),
                          capture_output=True, text=True, check=True)
    return float(proc.stdout.strip())


def role_cold(args):
    jit_before = jit_listing(args.jit_dir)
    import_ms = shipped_import_ms()

    import live_trading_indicators.indicators_set.MOM as MOM_module
    values = make_values(args.n)
    kernel = KERNELS[args.variant]

    start = perf_counter_ns()
    first = kernel(values, args.period)
    first_ns = perf_counter_ns() - start

    start = perf_counter_ns()
    second = kernel(values, args.period)
    second_ns = perf_counter_ns() - start

    problems = [str(p) for p in result_problems(values, args.period, first)]
    if not bytes_identical(first, second):
        problems.append('first and second cold results differ')

    record = {'role': 'cold', 'schema': SCHEMA, 'variant': args.variant, 'n': args.n,
              'period': args.period, 'jit_state': args.jit_state,
              'numba_cache_dir': args.jit_dir, 'jit_before_call': jit_before,
              'jit_after_call': jit_listing(args.jit_dir),
              'shipped_module_import_ms_in_subprocess': import_ms,
              'shipped_module_present': str(MOM_module.__file__),
              'first_call_ms': first_ns / 1e6, 'second_call_ms': second_ns / 1e6,
              'digest': array_digest(first), 'problems': problems, 'pid': os.getpid(),
              'env_numba_cache_dir': os.environ.get('NUMBA_CACHE_DIR'),
              'module': module_state()}
    write_json(args.out, record)
    print(json.dumps({'role': 'cold', 'variant': args.variant, 'jit_state': args.jit_state,
                      'first_call_ms': round(record['first_call_ms'], 3), 'problems': len(problems)}))
    return 0 if not problems else 1


def role_public(args):
    import live_trading_indicators as lti
    import live_trading_indicators.indicators_set.MOM as MOM_module

    original_kernel = MOM_module.mom_calculate
    problems = []
    records = []

    try:
        for n_index, n in enumerate(FULL_LENGTHS if args.profile_mode == 'full' else SMALL_LENGTHS):
            start = perf_counter()
            pool = lti.Indicators(offline_frame(n), print_log=False)
            ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
            source_close = np.asarray(ohlcv.data['close'])
            warm = pool.MOM(period=PERIODS[0])
            prep_problems = result_problems(source_close, PERIODS[0], warm.mom)
            evict_mom_keys(pool)
            prep_ms = (perf_counter() - start) * 1000.0
            problems.extend(f'public prep n{n}: {p}' for p in prep_problems)
            real_props = field_properties(source_close)

            for period_index, period in enumerate(PERIODS):
                first = VARIANTS[(args.series_index + n_index + period_index) % len(VARIANTS)]
                for variant in (first,) + tuple(v for v in VARIANTS if v != first):
                    observer = Observer(KERNELS[variant])
                    MOM_module.mom_calculate = observer
                    evict_mom_keys(pool)
                    pool.MOM(period=period)
                    observer.count = 0

                    times = []
                    absent_before = 0
                    present_after = 0
                    evicted_total = 0
                    for _ in range(args.repeats):
                        evicted_total += evict_mom_keys(pool)
                        if not any(key[0] == 'MOM' for key in pool.cache):
                            absent_before += 1
                        gc.disable()
                        try:
                            start = perf_counter_ns()
                            result = pool.MOM(period=period)
                            times.append(perf_counter_ns() - start)
                        finally:
                            gc.enable()
                        if any(key[0] == 'MOM' for key in pool.cache):
                            present_after += 1

                    if observer.count != args.repeats:
                        problems.append(f'public/{variant}/n{n}/p{period}: kernel calls '
                                        f'{observer.count} != expected {args.repeats}')
                    if absent_before != args.repeats or present_after != args.repeats:
                        problems.append(f'public/{variant}/n{n}/p{period}: cache proof '
                                        f'absent_before={absent_before} present_after={present_after}')
                    problems.extend(f'public/{variant}/n{n}/p{period}: {p}'
                                    for p in result_problems(source_close, period, result.mom))

                    records.append({'variant': variant, 'n': n, 'period': period,
                                    'series_index': args.series_index, 'order_first': first,
                                    'prep_ms': prep_ms, 'times_ns': [int(t) for t in times],
                                    'kernel_calls_expected': args.repeats,
                                    'kernel_calls_actual': observer.count,
                                    'mom_cache_absent_before': absent_before,
                                    'mom_cache_present_after': present_after,
                                    'evicted_mom_keys_total': evicted_total,
                                    'digest': array_digest(np.asarray(result.mom)),
                                    'real_close_properties': real_props,
                                    'observer': 'python counting wrapper identical for both arms',
                                    'warmup_calls': 1})

            evict_mom_keys(pool)
    finally:
        MOM_module.mom_calculate = original_kernel

    digests = {}
    for item in records:
        digests.setdefault((item['n'], item['period']), {})[item['variant']] = item['digest']
    for key, arms in digests.items():
        if len(arms) == 2 and arms['numba'] != arms['numpy']:
            problems.append(f'public/n{key[0]}/p{key[1]}: result digests differ between arms')

    record = {'role': 'public', 'schema': SCHEMA, 'profile_mode': args.profile_mode,
              'series_index': args.series_index, 'repeats': args.repeats, 'records': records,
              'problems': problems, 'module': module_state(), 'source': source_receipt(),
              'kernel_restored': MOM_module.mom_calculate is original_kernel,
              'git': git_state(), 'loadavg_start': list(os.getloadavg())}
    write_json(args.out, record)
    print(json.dumps({'role': 'public', 'series': args.series_index, 'problems': len(problems)}))
    return 0 if not problems else 1


# ---------------------------------------------------------------------------------- run

def child_env(evidence, numba_cache_dir):
    env = os.environ.copy()
    env.update({
        'PYTHONPATH': f'{ROOT / "src"}{os.pathsep}{ROOT / "tests"}',
        'PYTHONDONTWRITEBYTECODE': '1',
        'PYTHONHASHSEED': '0',
        'NUMBA_CACHE_DIR': str(numba_cache_dir),
        'MPLCONFIGDIR': str(evidence / 'mpl'),
        'XDG_CACHE_HOME': str(evidence / 'cache' / 'xdg'),
        'TMPDIR': str(evidence / 'tmp'),
        'LANG': 'C.UTF-8',
    })
    return env


def run_child(name, argv, evidence, env, timeout, steps):
    out_path = None
    if '--out' in argv:
        out_path = Path(argv[argv.index('--out') + 1])
        out_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    step = {'name': name, 'argv': argv, 'cwd': str(ROOT)}
    try:
        proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
        step['exit'] = proc.returncode
        step['stdout_tail'] = proc.stdout.strip().splitlines()[-5:]
        if proc.returncode != 0:
            error_log = evidence / f'{name}.stderr.log'
            error_log.write_text(f'argv: {argv}\nexit: {proc.returncode}\n\n{proc.stderr}')
            step['stderr_log'] = str(error_log)
            step['stderr_tail'] = proc.stderr.strip().splitlines()[-15:]
    except subprocess.TimeoutExpired as expired:
        step['exit'] = 'timeout'
        step['timeout_s'] = timeout
        if expired.stderr:
            step['stderr_tail'] = str(expired.stderr)[-1500:]
    step['duration_s'] = round(time.time() - started, 3)
    step['raw'] = str(out_path) if out_path else None
    steps.append(step)
    print(f'[{name}] exit={step["exit"]} {step["duration_s"]}s', flush=True)
    return step


def pooled_verdict(medians):
    """Mechanical per-profile verdict: separated distributions and >1% difference = winner."""
    pooled = {key: float(statistics.median(values)) for key, values in medians.items()}
    spread = {}
    for key, values in medians.items():
        span = max(values) - min(values)
        spread[key] = 100.0 * span / pooled[key] if pooled[key] else 0.0
    diff_pct = 100.0 * (pooled['numpy'] - pooled['numba']) / pooled['numba'] if pooled['numba'] else 0.0
    separated = max(medians['numba']) < min(medians['numpy']) or max(medians['numpy']) < min(medians['numba'])
    if abs(diff_pct) <= 1.0:
        verdict = 'tie'
    elif separated:
        verdict = 'numpy faster' if diff_pct < 0 else 'numba faster'
    else:
        verdict = f'leaning {"numpy" if diff_pct < 0 else "numba"} (series ranges overlap)'
    return {'series_medians_ns': {key: list(values) for key, values in medians.items()},
            'pooled_median_ns': pooled, 'spread_pct': spread,
            'diff_numpy_vs_numba_pct': diff_pct, 'separated': separated, 'verdict': verdict}


def collect_medians(report, raw_dir):
    """Per (n, period) the list of per-series medians for each variant, from the raw files."""
    per_series = {}
    per_record = {}
    for raw in report['warm_files']:
        path = resolve_raw(raw, raw_dir)
        if not path.is_file():
            continue
        record = read_json(path)
        for item in record['records']:
            profile = (item['n'], item['period'])
            bucket = per_series.setdefault(profile, {'numba': [], 'numpy': []})
            bucket[item['variant']].append(float(statistics.median(item['times_ns'])))
            per_record.setdefault(profile + (record['series_index'],), {})[item['variant']] = item
    return per_series, per_record


def summarize(report, raw_dir):
    per_series, _ = collect_medians(report, raw_dir)
    summary = []
    for (n, period), medians in sorted(per_series.items()):
        if not (medians['numba'] and medians['numpy']):
            continue
        row = {'n': n, 'period': period}
        row.update(pooled_verdict(medians))
        summary.append(row)

    public_records = []
    for raw in report['public_files']:
        path = resolve_raw(raw, raw_dir)
        if not path.is_file():
            continue
        record = read_json(path)
        for item in record['records']:
            public_records.append({'series_index': record['series_index'], 'variant': item['variant'],
                                   'n': item['n'], 'period': item['period'],
                                   'median_ns': float(statistics.median(item['times_ns'])),
                                   'kernel_calls_expected': item['kernel_calls_expected'],
                                   'kernel_calls_actual': item['kernel_calls_actual'],
                                   'prep_ms': item['prep_ms']})

    report['summary'] = {'per_profile': summary, 'public_records': public_records,
                         'tie_rule': 'abs(diff of pooled medians) <= 1% or overlapping series '
                                     'ranges => tie; the final decision (including tie-breaking '
                                     'by simplicity and first-call cost) is made in REPORT.md'}


def role_run(args):
    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    raw_dir = evidence / ('raw-full' if args.profile_mode == 'full' else 'raw-small')
    if raw_dir.is_dir():
        shutil.rmtree(raw_dir)
    raw_dir.mkdir(parents=True)

    steps = []
    repeats = args.repeats or (21 if args.profile_mode == 'full' else 5)
    series = args.series or (5 if args.profile_mode == 'full' else 2)
    public_repeats = max(3, repeats // 2)
    timeout = args.timeout or (900 if args.profile_mode == 'full' else 120)
    base_env = child_env(evidence, evidence / 'cache' / 'numba')
    (evidence / 'cache' / 'numba').mkdir(parents=True, exist_ok=True)

    started = time.time()
    report = {'schema': SCHEMA, 'role': 'run', 'mode': args.profile_mode,
              'not_a_baseline': args.profile_mode != 'full',
              'created_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
              'command': list(sys.argv), 'git': git_state(), 'env': env_receipt(),
              'repeats': repeats, 'series': series, 'public_repeats': public_repeats,
              'timeout_s': timeout, 'python': sys.executable, 'bench': str(Path(__file__).resolve())}

    bench = str(Path(__file__).resolve())
    run_child('env', [sys.executable, bench, 'env'], evidence, base_env, timeout, steps)

    equivalence_out = raw_dir / 'equivalence.json'
    run_child('equivalence', [sys.executable, bench, 'equivalence', '--profile-mode',
                              args.profile_mode, '--out', str(equivalence_out)],
              evidence, base_env, timeout, steps)

    cold_files = []
    cold_n = FULL_LENGTHS[0] if args.profile_mode == 'full' else SMALL_LENGTHS[1]
    for variant in VARIANTS:
        for state in ('empty', 'populated'):
            jit_dir = evidence / 'jit' / f'{variant}-{state}'
            if jit_dir.is_dir():
                shutil.rmtree(jit_dir)
            jit_dir.mkdir(parents=True)
            cold_env = child_env(evidence, jit_dir)
            if state == 'populated':
                prime_out = raw_dir / f'cold-{variant}-prime.json'
                prime_label = 'populated-prime' if variant == 'numba' else 'not-applicable-prime'
                run_child(f'cold-{variant}-prime',
                          [sys.executable, bench, 'cold', '--variant', variant, '--jit-state',
                           prime_label, '--jit-dir', str(jit_dir), '--n', str(cold_n),
                           '--period', '10', '--out', str(prime_out)],
                          evidence, cold_env, timeout, steps)
            label = state if variant == 'numba' else f'not-applicable ({state} dir)'
            cold_out = raw_dir / f'cold-{variant}-{state}.json'
            run_child(f'cold-{variant}-{state}',
                      [sys.executable, bench, 'cold', '--variant', variant, '--jit-state', label,
                       '--jit-dir', str(jit_dir), '--n', str(cold_n), '--period', '10',
                       '--out', str(cold_out)],
                      evidence, cold_env, timeout, steps)
            cold_files.append(str(cold_out))

    warm_files = []
    for index in range(series):
        out = raw_dir / f'warm-series{index}.json'
        run_child(f'warm-series{index}',
                  [sys.executable, bench, 'warm', '--series-index', str(index), '--repeats',
                   str(repeats), '--profile-mode', args.profile_mode, '--out', str(out)],
                  evidence, base_env, timeout, steps)
        warm_files.append(str(out))

    public_files = []
    for index in range(series):
        out = raw_dir / f'public-series{index}.json'
        run_child(f'public-series{index}',
                  [sys.executable, bench, 'public', '--series-index', str(index), '--repeats',
                   str(public_repeats), '--profile-mode', args.profile_mode, '--out', str(out)],
                  evidence, base_env, timeout, steps)
        public_files.append(str(out))

    equivalence_status = 'missing'
    if equivalence_out.is_file():
        equivalence_status = read_json(equivalence_out).get('status')

    failures = [step['name'] for step in steps
                if step.get('exit') != 0
                or (step.get('raw') is not None and not Path(step['raw']).is_file())]
    child_problems = []
    for raw in [str(equivalence_out)] + cold_files + warm_files + public_files:
        if Path(raw).is_file():
            child = read_json(raw)
            key = 'cases_problems' if child['role'] == 'equivalence' else 'problems'
            if child.get(key):
                child_problems.append({'raw': raw, 'problems': child[key][:8]})

    report.update({'steps': steps, 'equivalence_file': str(equivalence_out),
                   'equivalence_status': equivalence_status, 'cold_files': cold_files,
                   'warm_files': warm_files, 'public_files': public_files,
                   'wall_s': round(time.time() - started, 1), 'git_after': git_state(),
                   'loadavg_after': list(os.getloadavg()), 'failed_steps': failures,
                   'child_problems': child_problems})
    summarize(report, raw_dir)
    report['exit'] = 0 if not failures and not child_problems and equivalence_status == 'pass' else 1

    suffix = 'full' if args.profile_mode == 'full' else 'small'
    report_path = evidence / f'report-{suffix}.json'
    write_json(report_path, report)
    write_summary_md(evidence / f'summary-{suffix}.md', report)
    write_replay(evidence / f'REPLAY-{suffix}.md', args)
    print(json.dumps({'report': str(report_path), 'exit': report['exit'], 'failed_steps': failures}))
    return report['exit']


def write_summary_md(path, report):
    lines = [f"# MOM kernel measurements ({report['mode']} mode)", '']
    if report['not_a_baseline']:
        lines += ['**SMALL PROFILE MODE: pipeline smoke only, NOT the real baseline.**', '']
    env = report['env']
    lines += [f"- git HEAD `{env['git']['head']}` branch `{env['git']['branch']}` "
              f"clean={env['git']['clean']}",
              f"- CPU: {env['cpu_model']}; Python {env['python']}, NumPy {env['numpy']}, "
              f"Numba {env['numba']}, llvmlite {env['llvmlite']}",
              f"- series={report['series']}, warm repeats={report['repeats']}, "
              f"public repeats={report['public_repeats']}",
              f"- loadavg before={report['env']['loadavg']} after={report['loadavg_after']}", '']

    lines += ['## Warm kernel medians (per-series medians, ns)', '',
              '| n | period | numba series medians | numpy series medians | pooled numba '
              '| pooled numpy | diff % | verdict |',
              '|---|--------|----------------------|----------------------|--------------'
              '|--------------|--------|---------|']
    for row in report['summary']['per_profile']:
        lines.append(f"| {row['n']} | {row['period']} "
                     f"| {[int(v) for v in row['series_medians_ns']['numba']]} "
                     f"| {[int(v) for v in row['series_medians_ns']['numpy']]} "
                     f"| {int(row['pooled_median_ns']['numba'])} "
                     f"| {int(row['pooled_median_ns']['numpy'])} "
                     f"| {row['diff_numpy_vs_numba_pct']:+.2f} | {row['verdict']} |")

    lines += ['', '## Cold: first calculation in a new process', '',
              '| variant | jit disk cache state | shipped import ms | first call ms '
              '| second call ms | jit files after |',
              '|---------|----------------------|-------------------|--------------'
              '|----------------|-----------------|']
    for raw in report['cold_files']:
        if Path(raw).is_file():
            child = read_json(raw)
            lines.append(f"| {child['variant']} | {child['jit_state']} "
                         f"| {child['shipped_module_import_ms_in_subprocess']:.1f} "
                         f"| {child['first_call_ms']:.3f} | {child['second_call_ms']:.3f} "
                         f"| {child['jit_after_call']['files']} |")

    public = {}
    for row in report['summary']['public_records']:
        public.setdefault((row['n'], row['period'], row['variant']), []).append(row['median_ns'])
    lines += ['', '## Public offline MOM medians across series (ns)', '',
              '| n | period | numba medians | numpy medians |', '|---|--------|'
              '---------------|---------------|']
    for n, period in sorted({(row['n'], row['period']) for row in report['summary']['public_records']}):
        lines.append(f"| {n} | {period} "
                     f"| {[int(v) for v in public.get((n, period, 'numba'), [])]} "
                     f"| {[int(v) for v in public.get((n, period, 'numpy'), [])]} |")

    lines += ['', '## Steps (genuine exit codes, timeouts preserved)', '']
    for step in report['steps']:
        lines.append(f"- `{step['name']}` exit={step.get('exit')} {step.get('duration_s')}s")
    if report.get('failed_steps'):
        lines += ['', f"FAILED STEPS: {report['failed_steps']}"]
    if report.get('child_problems'):
        lines += ['', f"CHILD PROBLEMS: {json.dumps(report['child_problems'])[:2000]}"]
    path.write_text('\n'.join(lines) + '\n')


def write_replay(path, args):
    bench = 'python benchmarks/momentum.py'
    suffix = 'full' if args.profile_mode == 'full' else 'small'
    optional = ''.join(f' --{name} {value}' for name, value in
                       (('series', args.series), ('repeats', args.repeats), ('timeout', args.timeout))
                       if value)
    lines = ['# Replay commands (run from the checkout root, venv bin first on PATH)', '', '```',
             'export VENV=/home/t3agent/.t3/projects/live_trading_indicators/.venv',
             'export PATH=$VENV/bin:$PATH',
             'export EVID=<external evidence dir>',
             f'{bench} run --evidence "$EVID" --profile-mode {args.profile_mode}{optional}',
             f'{bench} verify --report "$EVID/report-{suffix}.json" --out "$EVID/verify-receipt-{suffix}.json"',
             '```', '',
             'The parent `run` pins PYTHONPATH to this checkout, PYTHONDONTWRITEBYTECODE=1 and '
             'NUMBA_CACHE_DIR/MPLCONFIGDIR/XDG_CACHE_HOME/TMPDIR under $EVID for every child. '
             'The `verify` role is a separate process started after the parent has exited.']
    path.write_text('\n'.join(lines) + '\n')


# ------------------------------------------------------------------------------- verify

def verify_numbers(report, raw_dir):
    problems = []
    if report.get('schema') != SCHEMA:
        problems.append(f'schema={report.get("schema")!r} expected {SCHEMA!r}')

    equivalence_path = resolve_raw(report['equivalence_file'], raw_dir)
    if not equivalence_path.is_file():
        return [f'equivalence raw file missing: {report["equivalence_file"]}']
    equivalence = read_json(equivalence_path)
    if equivalence.get('status') != 'pass':
        problems.append('equivalence child did not pass')
    if equivalence.get('field_properties', {}).get('match') is not True:
        problems.append('synthetic field properties differ from the real offline OHLCV field')
    if equivalence.get('shipped_matches_arm') is not True:
        problems.append('shipped MOM kernel does not byte-match its benchmark arm')

    per_series, per_record = collect_medians(report, raw_dir)
    for profile, arms in per_record.items():
        if len(arms) == 2 and arms['numba']['digest'] != arms['numpy']['digest']:
            problems.append(f'warm {profile}: result digests differ between arms')
        for item in arms.values():
            if len(item['times_ns']) != report['repeats']:
                problems.append(f"warm {profile} {item['variant']}: stored {len(item['times_ns'])} "
                                f"timings, expected {report['repeats']}")

    for (n, period), medians in sorted(per_series.items()):
        if not (medians['numba'] and medians['numpy']):
            problems.append(f'profile n{n} p{period}: missing arm')

    stored_summary = {(row['n'], row['period']): row for row in report['summary']['per_profile']}
    for key, row in stored_summary.items():
        expected = pooled_verdict(per_series[key])
        for variant in VARIANTS:
            got, want = row['pooled_median_ns'][variant], expected['pooled_median_ns'][variant]
            if abs(got - want) > max(1.0, 1e-9 * max(want, 1.0)):
                problems.append(f'summary {key} {variant}: pooled median {got} != recomputed {want}')

    public_digests = {}
    for raw in report['public_files']:
        path = resolve_raw(raw, raw_dir)
        if not path.is_file():
            problems.append(f'public raw file missing: {raw}')
            continue
        record = read_json(path)
        for item in record['records']:
            if item['kernel_calls_expected'] != item['kernel_calls_actual']:
                problems.append(f"public {item['variant']}/n{item['n']}/p{item['period']}: "
                                f"kernel calls {item['kernel_calls_actual']} != "
                                f"{item['kernel_calls_expected']}")
            if item['mom_cache_absent_before'] != item['kernel_calls_expected']:
                problems.append(f"public {item['variant']}/n{item['n']}: MOM cache present "
                                f'before some measured calls')
            if item['mom_cache_present_after'] != item['kernel_calls_expected']:
                problems.append(f"public {item['variant']}/n{item['n']}: MOM result was not "
                                f'cached by some measured calls (calculation skipped?)')
            public_digests.setdefault((item['n'], item['period']), {})[item['variant']] = item['digest']
    for key, arms in public_digests.items():
        if len(arms) == 2 and arms['numba'] != arms['numpy']:
            problems.append(f'public n{key[0]} p{key[1]}: digests differ between arms')

    for raw in report['cold_files']:
        path = resolve_raw(raw, raw_dir)
        if not path.is_file():
            problems.append(f'cold raw file missing: {raw}')
            continue
        child = read_json(path)
        if child.get('problems'):
            problems.append(f"cold {child['variant']}/{child['jit_state']}: {child['problems']}")
    for raw in report['warm_files'] + report['public_files']:
        path = resolve_raw(raw, raw_dir)
        if path.is_file() and read_json(path).get('problems'):
            problems.append(f'{path.name} reports problems: {read_json(path)["problems"][:5]}')

    if report.get('failed_steps'):
        problems.append(f'parent recorded failed steps: {report["failed_steps"]}')
    return problems


def role_verify(args):
    report = read_json(args.report)
    raw_dir = Path(args.raw_dir) if args.raw_dir else Path(report['equivalence_file']).parent
    problems = verify_numbers(report, raw_dir)

    current_head = git('rev-parse', 'HEAD')
    if not args.allow_head_diff and report['git']['head'] != current_head:
        problems.append(f"recorded head {report['git']['head']} != current {current_head}")

    receipt = {'role': 'verify', 'schema': SCHEMA, 'report': str(args.report),
               'status': 'pass' if not problems else 'fail', 'problems': problems,
               'mode': report['mode'], 'not_a_baseline': report.get('not_a_baseline'),
               'recomputed_in_separate_process': True, 'git_now': git_state()}
    write_json(args.out, receipt)
    print(json.dumps({'status': receipt['status'], 'problems': problems[:10]}, indent=1))
    return 0 if not problems else 1


# --------------------------------------------------------------------------------- cli

def main(argv=None):
    parser = argparse.ArgumentParser(prog='benchmarks/momentum.py',
                                     description='MOM kernel comparison benchmark (TASK-037)')
    sub = parser.add_subparsers(dest='command', required=True)

    sub.add_parser('env')

    p = sub.add_parser('equivalence')
    p.add_argument('--profile-mode', choices=('small', 'full'), default='small')
    p.add_argument('--out', required=True)

    for name in ('warm', 'public'):
        p = sub.add_parser(name)
        p.add_argument('--series-index', type=int, required=True)
        p.add_argument('--repeats', type=int, required=True)
        p.add_argument('--profile-mode', choices=('small', 'full'), default='small')
        p.add_argument('--out', required=True)

    p = sub.add_parser('cold')
    p.add_argument('--variant', choices=VARIANTS, required=True)
    p.add_argument('--jit-state', required=True)
    p.add_argument('--jit-dir', required=True)
    p.add_argument('--n', type=int, required=True)
    p.add_argument('--period', type=int, required=True)
    p.add_argument('--out', required=True)

    p = sub.add_parser('run')
    p.add_argument('--evidence', required=True)
    p.add_argument('--profile-mode', choices=('small', 'full'), required=True)
    p.add_argument('--series', type=int)
    p.add_argument('--repeats', type=int)
    p.add_argument('--timeout', type=int)

    p = sub.add_parser('verify')
    p.add_argument('--report', required=True)
    p.add_argument('--raw-dir')
    p.add_argument('--out', required=True)
    p.add_argument('--allow-head-diff', action='store_true')

    args = parser.parse_args(argv)
    handlers = {'env': role_env, 'equivalence': role_equivalence, 'warm': role_warm,
                'cold': role_cold, 'public': role_public, 'run': role_run, 'verify': role_verify}
    return handlers[args.command](args)


if __name__ == '__main__':
    sys.exit(main())
