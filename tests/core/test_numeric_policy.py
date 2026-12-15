"""TASK-033 independent regressions: caller NumPy error policy and RSI zero division.

Every expectation here is taken from the approved TASK-033 contract and the external
review section, never from the coder's implementation:

* ADL, CCI and BollingerBands must confine the handling of the expected numeric
  conditions to the concrete operations with a local ``np.errstate``. After a
  successful calculation and after a forced exception, all four ``np.geterr()``
  settings of the caller match the original ones, and the numeric results and the
  NaN masks of these indicators are preserved.
* RSI must perform the vector division only where the denominator is non-zero,
  write 100 where it is zero, keep the warm-up NaNs and the previous result on a
  changing close, and answer 14 NaN + 36 x 100 on 50 flat candles in both the
  warn and the raise mode without RuntimeWarning and FloatingPointError.

The forced exception is injected on the executed hazard-division line of the
target indicator module (division by a runtime denominator, never by a literal),
so it really passes through the division region and the caller's error state on
both the baseline and the fixed product. Value oracles below are scalar Python
implementations of the fixed formulas, independent of production code; the few
positions where the accepted (previous) behaviour was already shaped by float
rounding are locked as preservation constants with a comment, because the
contract demands that the previous numeric results do not move.
"""
import contextlib
import dis
import importlib
import math
import statistics
import sys
import warnings

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti

LEAK_KEYS = ('divide', 'over', 'under', 'invalid')

# Distinct modes: a drift of any single setting is visible against the caller's own
# value, and a leak to 'ignore' is additionally visible under both uniform policies.
POLICY_DISTINCT = {'divide': 'ignore', 'over': 'raise', 'under': 'warn', 'invalid': 'raise'}
POLICY_WARN = dict.fromkeys(LEAK_KEYS, 'warn')
POLICY_RAISE = dict.fromkeys(LEAK_KEYS, 'raise')
POLICIES = [pytest.param(POLICY_DISTINCT, id='distinct'),
            pytest.param(POLICY_WARN, id='warn-all'),
            pytest.param(POLICY_RAISE, id='raise-all')]

CONSTANT_LOADS = frozenset({'LOAD_CONST', 'LOAD_SMALL_INT', 'LOAD_INT', 'LOAD_FLOAT'})
DIVIDE_NAME_LOADS = frozenset({'LOAD_ATTR', 'LOAD_METHOD'})
DIVIDE_NAMES = frozenset({'divide', 'true_divide'})

FLAT_CLOSE = 100.0
FLAT_ROWS = 50
RSI_PERIOD = 14
CCI_PERIOD = 14
BANDS_PERIOD = 20

# The previous accepted flat-window CCI answers 1.0 / 0.015 from index 13 on: the
# shared convolution average of a constant window misses the constant by its own
# rounding, so the deviation and its mean absolute deviation are the same value
# and the division answers exactly 1.0 before the 0.015 factor. The contract
# requires the previous numeric results to survive, so this constant is locked as
# it is; the warm-up positions (zero MAD) stay exactly 0.0.
FLAT_CCI_WINDOW_VALUE = 1.0 / 0.015


def flat_frame(rows=FLAT_ROWS, value=FLAT_CLOSE, volume=5.0):
    """50 candles with constant close (the canonical flat acceptance row)."""
    k = np.arange(rows)
    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + k * np.timedelta64(60, 'm'),
        'open': value, 'high': value, 'low': value, 'close': value, 'volume': volume,
    })


def varying_frame(rows=40):
    """Deterministic changing prices: close jumps by integer steps, every bar moves."""
    k = np.arange(rows)
    close = 100.25 + ((k * 7919) % 61)
    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + k * np.timedelta64(60, 'm'),
        'open': close + (k % 3) - 1, 'high': close + 2.0, 'low': close - 2.0,
        'close': close, 'volume': 10.0 + k % 7,
    })


def rising_after_flat_frame(rows=50, flat_until=20):
    """Flat close while the Wilder seed is still all-zero, then a mixed close.

    Bars 14..19 have an exactly zero gain+loss sum (zero denominator -> 100), and
    from the first moved bar on the answer must come from the ordinary formula, so
    at least one tail position is strictly below 100.
    """
    k = np.arange(rows)
    close = np.where(k < flat_until, 120.0, 120.0 + 2.5 * (k - flat_until) % 10.0)
    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + k * np.timedelta64(60, 'm'),
        'open': close, 'high': close + 2.0, 'low': close - 2.0, 'close': close, 'volume': 5.0,
    })


def indicator_module(name):
    return importlib.import_module(f'live_trading_indicators.indicators_set.{name}')


@pytest.fixture(autouse=True)
def restore_numpy_policy():
    """No scenario may hand a moved float-error policy to the next test."""
    saved = np.geterr()
    yield
    np.seterr(**saved)


# ------------------------------------------------------------- independent oracles


def wilder_rsi_oracle(closes, period=RSI_PERIOD):
    """Scalar Wilder RSI fixed by the contract.

    Smoothed changes are seeded with the mean of the first `period` price changes
    and then recurse as f = value / period + f * (period - 1) / period; the answer
    is 100 * gain / (gain + loss), and 100 where both averages are exactly zero.
    The tolerance below covers only the correctly rounded arithmetic order: the
    recursion is a contraction (factor (period - 1) / period), so rounding noise
    cannot accumulate beyond a few ulps.
    """
    closes = [float(value) for value in closes]
    out = [math.nan] * len(closes)
    if len(closes) <= period:
        return out
    gains, losses = [], []
    for previous, current in zip(closes, closes[1:]):
        change = current - previous
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    gain = sum(gains[:period]) / period
    loss = sum(losses[:period]) / period
    for index in range(period, len(closes)):
        divider = gain + loss
        out[index] = 100.0 if divider == 0.0 else gain / divider * 100.0
        if index + 1 < len(closes):
            gain = gains[index] / period + gain * (period - 1) / period
            loss = losses[index] / period + loss * (period - 1) / period
    return out


def adl_oracle(high, low, close, volume):
    """Scalar accumulation/distribution line: CLV 0 on a zero bar range.

    The operation order mirrors the fixed definition ((c - l) - (h - c)) / (h - l)
    and a running sum, so a correctly rounded implementation answers bit for bit;
    the tolerance still allows reassociation of the accumulation.
    """
    out = []
    total = 0.0
    for h, l, c, v in zip(high, low, close, volume):
        span = h - l
        clv = 0.0 if span == 0.0 else ((c - l) - (h - c)) / span
        total = total + clv * v
        out.append(total)
    return out


def cci_oracle(high, low, close, period=CCI_PERIOD):
    """Scalar commodity channel index over the shared mean-abs-deviation formula.

    Valid for frames whose every full window is non-constant: positions before the
    first full window have a zero MAD and are masked to 0.0, exactly like a zero
    MAD in the body. Flat-window positions are covered by the preservation lock
    (FLAT_CCI_WINDOW_VALUE) instead of this oracle.
    """
    typical = [(h + l + c) / 3.0 for h, l, c in zip(high, low, close)]
    out = []
    for index in range(len(typical)):
        if index < period - 1:
            out.append(0.0)
            continue
        window = typical[index - period + 1: index + 1]
        sma = sum(window) / period
        mad = sum(abs(value - sma) for value in window) / period
        out.append(0.0 if mad == 0.0 else (typical[index] - sma) / mad / 0.015)
    return out


def bands_oracle(closes, period=BANDS_PERIOD, deviation=2.0):
    """Scalar Bollinger bands: population standard deviation over each full window.

    A zero standard deviation masks the z-score to 0.0; positions with an
    incomplete window are NaN in all four outputs. The population standard
    deviation is taken from the statistics library, an independent correctly
    rounded reference; the shared tolerance covers both summation orders.
    """
    mid, up, down, z = [], [], [], []
    for index in range(len(closes)):
        if index < period - 1:
            mid.append(math.nan)
            up.append(math.nan)
            down.append(math.nan)
            z.append(math.nan)
            continue
        window = [float(value) for value in closes[index - period + 1: index + 1]]
        center = sum(window) / period
        spread = statistics.pstdev(window)
        mid.append(center)
        up.append(center + deviation * spread)
        down.append(center - deviation * spread)
        z.append(0.0 if spread == 0.0 else (float(closes[index]) - center) / spread)
    return mid, up, down, z


def assert_series(actual, expected, label, rtol=1e-10, atol=1e-8):
    actual = np.asarray(actual, dtype=np.float64)
    expected = np.asarray(expected, dtype=np.float64)
    np.testing.assert_array_equal(np.isnan(actual), np.isnan(expected),
                                  err_msg=f'{label}: NaN positions moved')
    np.testing.assert_allclose(actual, expected, rtol=rtol, atol=atol, equal_nan=True,
                               err_msg=f'{label}: values moved')


# ------------------------------------------------------------- forced-exception machinery


class BoomAtDivision(Exception):
    """Raised by the tracer while the target division statement is executing."""


class DivisionAnchor:
    """Line numbers of divisions by a runtime denominator inside one module.

    The hazard region of TASK-033 is the division whose denominator can be zero:
    a division operator or a NumPy divide call whose divisor is loaded from a
    runtime value. Divisions by literals ((h + l + c) / 3, / 0.015) are not part
    of the hazard and must never host the forced exception.
    """

    def __init__(self, module):
        self.file = module.__file__
        self.label = module.__name__
        self.lines = self._for_module(module)

    @staticmethod
    def _own(code):
        return code is not None and isinstance(code, type(DivisionAnchor.__init__.__code__))

    @classmethod
    def _codes(cls, code):
        yield code
        for constant in code.co_consts:
            if cls._own(constant):
                yield from cls._codes(constant)

    @classmethod
    def _hazard_lines(cls, code):
        lines = set()
        for nested in cls._codes(code):
            instructions = list(dis.get_instructions(nested))
            for position, instruction in enumerate(instructions):
                lineno = instruction.positions.lineno if instruction.positions else None
                if lineno is None:
                    continue
                binary_division = (instruction.opname == 'BINARY_TRUE_DIVIDE'
                                   or (instruction.opname == 'BINARY_OP' and instruction.argrepr == '/'))
                if binary_division:
                    previous = instructions[position - 1] if position else None
                    divides_by_literal = (previous is not None
                                          and previous.opname in CONSTANT_LOADS
                                          and isinstance(previous.argval, (int, float))
                                          and not isinstance(previous.argval, bool))
                    if not divides_by_literal:
                        lines.add(lineno)
                elif (instruction.opname in DIVIDE_NAME_LOADS
                      and instruction.argrepr in DIVIDE_NAMES):
                    # Accessing .divide / .true_divide is always the runtime
                    # division itself (np.errstate keywords load a string constant).
                    lines.add(lineno)
        return lines

    @classmethod
    def _for_module(cls, module):
        lines = set()
        for value in vars(module).values():
            code = getattr(value, '__code__', None)
            if code is not None and code.co_filename == module.__file__:
                lines |= cls._hazard_lines(code)
        return lines


def _own_probe_anchor(lines):
    anchor = DivisionAnchor.__new__(DivisionAnchor)
    anchor.file = __file__
    anchor.label = 'own probe'
    anchor.lines = set(lines)
    return anchor


@contextlib.contextmanager
def boom_at_division(anchor):
    """Force an exception on the first executed hazard-division line of `anchor`.

    The tracer filters frames by the target file and by the collected division
    lines, raises when such a line is about to execute (that is, after the module
    has entered its numeric region and its local errstate, if any) and lets the
    exception unwind through everything back to this test.
    """
    assert anchor.lines, f'no runtime-denominator division found in {anchor.label}'
    fired = []

    def local(frame, event, arg):
        if event == 'line' and frame.f_code.co_filename == anchor.file and frame.f_lineno in anchor.lines:
            fired.append(frame.f_lineno)
            raise BoomAtDivision(f'{anchor.label}:{frame.f_lineno}')
        return local

    def global_tracer(frame, event, arg):
        if event == 'call' and frame.f_code.co_filename == anchor.file:
            return local
        return None

    previous = sys.gettrace()
    sys.settrace(global_tracer)
    try:
        yield fired
    finally:
        sys.settrace(previous)


def runtime_warnings(records, since=0):
    return [record for record in records[since:] if issubclass(record.category, RuntimeWarning)]


# ----------------------------------------------------- anchors for the forced-exception machinery


def _constant_division_probe(values, shift):
    return (values + shift) / 3


def _runtime_division_probe(values, denominator):
    return values / denominator


def test_division_anchor_skips_literal_and_flags_runtime_denominator():
    assert DivisionAnchor._hazard_lines(_constant_division_probe.__code__) == set(), \
        'a division by the literal 3 was treated as the hazard region'
    hazard = DivisionAnchor._hazard_lines(_runtime_division_probe.__code__)
    assert hazard, 'a division by a runtime denominator was not recognized'
    with boom_at_division(_own_probe_anchor(hazard)) as fired:
        with pytest.raises(BoomAtDivision):
            _runtime_division_probe(np.ones(3), np.zeros(3))
    assert fired and fired[0] in hazard, fired


@pytest.mark.parametrize('name', ['ADL', 'CCI', 'BollingerBands', 'RSI'])
def test_indicator_module_exposes_a_runtime_denominator_division(name):
    """Every affected module must keep a runtime-denominator division (the anchor
    for the forced-exception scenarios is therefore never vacuous)."""
    anchor = DivisionAnchor(indicator_module(name))
    assert anchor.lines, f'{name}: the anchor found no runtime-denominator division line'


# ------------------------------------------------------ the flat RSI public acceptance


def test_flat_rsi_warn_mode_answers_100_and_records_no_runtime_warning():
    """50 constant closes under the caller's warn mode: 14 NaN + 36 x 100.

    The warning capture is proven live with a control signal recorded in the same
    capture block, so an empty result is a real absence, not a hidden defect.
    """
    pool = lti.Indicators(flat_frame())
    with np.errstate(**POLICY_WARN), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        warnings.warn('capture control', RuntimeWarning)
        assert len(runtime_warnings(caught)) == 1, 'the warning capture itself is dead'
        before = np.geterr()
        values = np.asarray(pool.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)
        assert np.geterr() == before, 'RSI moved the caller float policy'
        defect = runtime_warnings(caught, since=1)
    assert not defect, f'flat RSI emitted {[str(w.message) for w in defect]}'
    assert len(values) == FLAT_ROWS
    assert np.isnan(values[:RSI_PERIOD]).all(), 'the warm-up NaNs of flat RSI moved'
    assert (values[RSI_PERIOD:] == 100.0).all(), \
        'flat RSI must answer exactly 100 after the warm-up'


def test_flat_rsi_raise_mode_answers_100_without_floating_point_error():
    """The same row under a raising caller: the division must simply not be attempted."""
    pool = lti.Indicators(flat_frame())
    with np.errstate(**POLICY_RAISE):
        before = np.geterr()
        values = np.asarray(pool.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)
        assert np.geterr() == before, 'RSI moved the caller float policy'
    assert len(values) == FLAT_ROWS
    assert np.isnan(values[:RSI_PERIOD]).all()
    assert (values[RSI_PERIOD:] == 100.0).all()


def test_flat_rsi_warn_and_raise_modes_answer_the_same_values():
    pool_warn = lti.Indicators(flat_frame())
    pool_raise = lti.Indicators(flat_frame())
    with np.errstate(**POLICY_WARN), warnings.catch_warnings():
        warnings.simplefilter('ignore')
        warn_values = np.asarray(pool_warn.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)
    with np.errstate(**POLICY_RAISE):
        raise_values = np.asarray(pool_raise.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)
    np.testing.assert_array_equal(np.isnan(warn_values), np.isnan(raise_values))
    np.testing.assert_array_equal(warn_values, raise_values)


def test_rsi_flat_then_moving_close_never_attempts_a_zero_division():
    """Flat seed positions answer 100 while later bars move by the old formula."""
    frame = rising_after_flat_frame()
    pool = lti.Indicators(frame)
    with np.errstate(**POLICY_RAISE):
        values = np.asarray(pool.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)
    assert_series(values, wilder_rsi_oracle(frame['close']), 'flat-then-moving RSI')
    assert np.isnan(values[:RSI_PERIOD]).all()
    assert (values[RSI_PERIOD:20] == 100.0).all(), \
        'the zero-denominator seed positions must stay exactly 100'
    assert (values[20:] < 100.0).any(), \
        'the moving section must answer from the formula, not from the zero mask'


def test_rsi_sma_mixed_denominators_preserve_exact_values_and_axis():
    close = [10, 10, 10, 11, 9, 9, 9, 10]
    frame = flat_frame(rows=len(close), value=close)
    pool = lti.Indicators(frame)
    with np.errstate(**POLICY_RAISE):
        before = np.geterr()
        result = pool.RSI(period=2, ma_type='sma')
        assert np.geterr() == before

    # Changes +1 and -2 give mean gain 0.5 and total mean change magnitude 1.5.
    expected = [np.nan, np.nan, 100.0, 100.0, (1.0 / 3.0) * 100.0, 0.0, 100.0, 100.0]
    assert result.rsi.dtype == np.dtype(np.float64)
    np.testing.assert_array_equal(result.time, frame['time'].to_numpy())
    np.testing.assert_array_equal(result.rsi, expected)


def test_rsi_sma_preserves_underflow_policy_for_nonzero_denominator():
    close = [1e200, 1e-200, 2e-200]
    frame = flat_frame(rows=len(close), value=close)
    warn_pool = lti.Indicators(frame)
    raise_pool = lti.Indicators(frame)

    # The last quotient is about 1e-400, below the float64 range.
    with np.errstate(**POLICY_WARN):
        before = np.geterr()
        with pytest.warns(RuntimeWarning, match='underflow encountered in divide') as caught:
            result = warn_pool.RSI(period=2, ma_type='sma')
        assert np.geterr() == before
    # Newer NumPy runtimes also raise unrelated DeprecationWarnings in the same
    # capture: the policy check owns the RuntimeWarning count only, and the other
    # warnings stay recorded, uncounted and visible, never filtered out.
    assert len(runtime_warnings(caught)) == 1
    np.testing.assert_array_equal(result.rsi, [np.nan, np.nan, 0.0])

    with np.errstate(**POLICY_RAISE):
        before = np.geterr()
        with pytest.raises(FloatingPointError, match='underflow encountered in divide'):
            raise_pool.RSI(period=2, ma_type='sma')
        assert np.geterr() == before


# ------------------------------------------------------- the varying-close numeric locks


def test_rsi_varying_close_matches_the_independent_wilder_oracle():
    """The previous calculation on a changing close is preserved in both modes."""
    frame = varying_frame()
    expected = wilder_rsi_oracle(frame['close'])
    for policy in (POLICY_WARN, POLICY_RAISE):
        pool = lti.Indicators(frame)
        with np.errstate(**policy):
            before = np.geterr()
            values = np.asarray(pool.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)
            assert np.geterr() == before, 'RSI moved the caller float policy'
        assert_series(values, expected, f'varying RSI under {sorted(policy.items())}')
        assert np.isnan(values[:RSI_PERIOD]).all()
        assert np.isfinite(values[RSI_PERIOD:]).all()


@pytest.mark.parametrize('frame_kind', ['varying', 'flat'])
@pytest.mark.parametrize('policy', POLICIES)
def test_adl_success_keeps_the_caller_policy_and_the_oracle_numbers(frame_kind, policy):
    frame = varying_frame() if frame_kind == 'varying' else flat_frame()
    pool = lti.Indicators(frame)
    with np.errstate(**policy):
        before = np.geterr()
        values = np.asarray(pool.ADL().adl, dtype=np.float64)
        assert np.geterr() == before, \
            f'ADL moved the caller float policy under {sorted(policy.items())}: {np.geterr()}'
    assert_series(values, adl_oracle(frame['high'], frame['low'], frame['close'],
                                     frame['volume']), 'ADL')
    if frame_kind == 'flat':
        assert (values == 0.0).all(), 'a zero bar range must keep CLV masked to zero'


@pytest.mark.parametrize('frame_kind', ['varying', 'flat'])
@pytest.mark.parametrize('policy', POLICIES)
def test_cci_success_keeps_the_caller_policy_and_the_oracle_numbers(frame_kind, policy):
    frame = varying_frame() if frame_kind == 'varying' else flat_frame()
    pool = lti.Indicators(frame)
    with np.errstate(**policy):
        before = np.geterr()
        values = np.asarray(pool.CCI(period=CCI_PERIOD).cci, dtype=np.float64)
        assert np.geterr() == before, \
            f'CCI moved the caller float policy under {sorted(policy.items())}: {np.geterr()}'
    if frame_kind == 'varying':
        assert_series(values, cci_oracle(frame['high'], frame['low'], frame['close']), 'CCI')
        assert np.isfinite(values).all(), 'CCI warm-up positions are zero, not NaN'
    else:
        assert (values[:CCI_PERIOD - 1] == 0.0).all(), 'the zero-MAD warm-up mask must stay 0'
        assert_series(values[CCI_PERIOD - 1:],
                      np.full(len(values) - CCI_PERIOD + 1, FLAT_CCI_WINDOW_VALUE),
                      'flat CCI window positions')


@pytest.mark.parametrize('frame_kind', ['varying', 'flat'])
@pytest.mark.parametrize('policy', POLICIES)
def test_bollinger_bands_success_keeps_the_caller_policy_and_the_oracle_numbers(frame_kind,
                                                                                policy):
    frame = varying_frame() if frame_kind == 'varying' else flat_frame()
    pool = lti.Indicators(frame)
    with np.errstate(**policy):
        before = np.geterr()
        out = pool.BollingerBands()
        assert np.geterr() == before, \
            (f'BollingerBands moved the caller float policy under '
             f'{sorted(policy.items())}: {np.geterr()}')
    mid, up, down, z = bands_oracle(frame['close'])
    assert_series(np.asarray(out.mid_line, dtype=np.float64), mid, 'BollingerBands mid')
    assert_series(np.asarray(out.up_line, dtype=np.float64), up, 'BollingerBands up')
    assert_series(np.asarray(out.down_line, dtype=np.float64), down, 'BollingerBands down')
    assert_series(np.asarray(out.z_score, dtype=np.float64), z, 'BollingerBands z')
    if frame_kind == 'flat':
        assert np.isnan(out.z_score[:BANDS_PERIOD - 1]).all()
        assert (out.z_score[BANDS_PERIOD - 1:] == 0.0).all(), \
            'a zero standard deviation must mask to 0'


@pytest.mark.parametrize('policy', POLICIES)
def test_rsi_success_keeps_the_caller_policy(policy):
    for frame in (varying_frame(), flat_frame()):
        pool = lti.Indicators(frame)
        with np.errstate(**policy):
            before = np.geterr()
            pool.RSI(period=RSI_PERIOD)
            assert np.geterr() == before, \
                f'RSI moved the caller float policy under {sorted(policy.items())}: ' \
                f'{np.geterr()}'


# ------------------------------------------------------------ forced exception tests


def _forced_exception_keeps_policy(name, call, policy):
    pool = lti.Indicators(varying_frame())
    anchor = DivisionAnchor(indicator_module(name))
    with np.errstate(**policy):
        before = np.geterr()
        with boom_at_division(anchor) as fired:
            with pytest.raises(BoomAtDivision):
                call(pool)
        assert fired, f'the forced exception never reached the {name} division line'
        assert np.geterr() == before, \
            (f'the {name} exception path left a float policy behind under '
             f'{sorted(policy.items())}: {np.geterr()}')


def test_adl_forced_exception_inside_its_division_keeps_the_caller_policy():
    for policy in (POLICY_DISTINCT, POLICY_RAISE):
        _forced_exception_keeps_policy('ADL', lambda pool: pool.ADL(), policy)


def test_cci_forced_exception_inside_its_division_keeps_the_caller_policy():
    for policy in (POLICY_DISTINCT, POLICY_RAISE):
        _forced_exception_keeps_policy('CCI', lambda pool: pool.CCI(period=CCI_PERIOD), policy)


def test_bollinger_bands_forced_exception_inside_its_division_keeps_the_caller_policy():
    for policy in (POLICY_DISTINCT, POLICY_RAISE):
        _forced_exception_keeps_policy('BollingerBands', lambda pool: pool.BollingerBands(),
                                       policy)


def test_rsi_forced_exception_inside_its_division_keeps_the_caller_policy():
    for policy in (POLICY_DISTINCT, POLICY_RAISE):
        _forced_exception_keeps_policy('RSI', lambda pool: pool.RSI(period=RSI_PERIOD), policy)


# ---------------------------------------------------------------- consumer scenarios


@pytest.mark.parametrize('mode', ['warn', 'raise'])
def test_adl_cci_bands_before_rsi_keep_the_application_mode_in_one_process(mode):
    """The canonical single-process order: earlier indicators must not move the mode
    that RSI (and the application) still runs under."""
    policy = dict.fromkeys(LEAK_KEYS, mode)
    pool = lti.Indicators(flat_frame())
    with np.errstate(**policy), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        before = np.geterr()
        pool.ADL()
        assert np.geterr() == before, f'ADL moved the {mode} application mode'
        pool.CCI(period=CCI_PERIOD)
        assert np.geterr() == before, f'CCI moved the {mode} application mode'
        pool.BollingerBands()
        assert np.geterr() == before, f'BollingerBands moved the {mode} application mode'
        values = np.asarray(pool.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)
        assert np.geterr() == before, 'RSI moved the application mode'
        defect = runtime_warnings(caught)
    assert not defect, f'the indicator chain emitted {[str(w.message) for w in defect]}'
    assert np.isnan(values[:RSI_PERIOD]).all()
    assert (values[RSI_PERIOD:] == 100.0).all()


def test_stochrsi_flat_closes_keep_the_policy_and_stay_warning_free():
    """StochRSI reuses the stock RSI: the flat-window defect must not reach it either."""
    frame = flat_frame(rows=40)
    pool = lti.Indicators(frame)
    with np.errstate(**POLICY_WARN), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        warnings.warn('capture control', RuntimeWarning)
        assert len(runtime_warnings(caught)) == 1, 'the warning capture itself is dead'
        before = np.geterr()
        out = pool.StochRSI()
        assert np.geterr() == before, 'StochRSI moved the caller float policy'
        defect = runtime_warnings(caught, since=1)
    assert not defect, \
        f'StochRSI re-exposed the flat RSI 0/0: {[str(w.message) for w in defect]}'
    values = np.asarray(out.value_k, dtype=np.float64)
    assert len(values) == len(frame)
    assert np.isnan(values).all(), \
        'a flat RSI range has no width, so every stoch position must stay NaN'


def test_bbtrend_flat_window_keeps_the_caller_policy_and_its_numbers():
    """BBTrend embeds two BollingerBands; its accepted promise must not regress."""
    frame = flat_frame(rows=30)
    pool = lti.Indicators(frame)
    with np.errstate(**POLICY_RAISE):
        before = np.geterr()
        first = pool.BBTrend(period_short=2, period_long=5, deviation=2.0)
        second = pool.BBTrend(period_short=2, period_long=5, deviation=2.0)
        assert np.geterr() == before, 'BBTrend moved the caller float policy'
    np.testing.assert_array_equal(np.asarray(first.bbtrend, dtype=np.float64),
                                  np.asarray(second.bbtrend, dtype=np.float64))


def test_warm_rsi_cache_replays_without_recalculation_or_policy_change(monkeypatch):
    """A cached answer must not recompute under a strict caller and must not touch policy."""
    pool = lti.Indicators(flat_frame())
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        warm = np.asarray(pool.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)

    calls = []

    def recalculated(*args, **kwargs):
        calls.append(1)
        raise AssertionError('the cached RSI call recalculated the series')

    monkeypatch.setattr(indicator_module('RSI'), 'rsi_calculate', recalculated)
    with np.errstate(**POLICY_RAISE):
        before = np.geterr()
        with warnings.catch_warnings():
            warnings.simplefilter('error', RuntimeWarning)
            replay = np.asarray(pool.RSI(period=RSI_PERIOD).rsi, dtype=np.float64)
        assert np.geterr() == before, 'the cached RSI replay moved the float policy'
    assert calls == [], 'the cached RSI replay recalculated the series'
    np.testing.assert_array_equal(replay, warm)
    assert np.isnan(warm[:RSI_PERIOD]).all()
    assert (warm[RSI_PERIOD:] == 100.0).all()

    # Positive control: the sentinel really is on the calculation path of a cold pool.
    cold = lti.Indicators(flat_frame())
    with pytest.raises(AssertionError, match='recalculated'):
        cold.RSI(period=RSI_PERIOD)


# ------------------------------------------------------------ control (mutation) tests


def policy_drift(caller, observed):
    return {key: (caller[key], observed[key]) for key in LEAK_KEYS if observed[key] != caller[key]}


@pytest.mark.parametrize('key', LEAK_KEYS)
def test_policy_check_flags_a_leak_of_every_single_setting(key):
    """The equality check used above detects a global change of each of the four settings."""
    outer = np.geterr()
    with np.errstate(**POLICY_RAISE):
        before = np.geterr()
        np.seterr(**{key: 'ignore'})  # the forbidden global pattern
        drift = policy_drift(before, np.geterr())
    assert drift == {key: ('raise', 'ignore')}, drift
    assert np.geterr() == outer, 'the errstate context did not restore after the control'


def test_context_manager_restores_the_policy_when_its_body_raises():
    """The restoration pattern demanded by the contract survives an exception exit."""
    with np.errstate(**POLICY_RAISE):
        before = np.geterr()
        with pytest.raises(RuntimeError):
            with np.errstate(divide='ignore', invalid='ignore'):
                raise RuntimeError('forced inside the context')
        assert np.geterr() == before


def test_eager_np_where_control_still_trips_the_strict_caller():
    """The forbidden shape: np.where evaluates the dangerous division eagerly."""
    numerator = np.zeros(4)
    denominator = np.zeros(4)
    with np.errstate(**POLICY_RAISE):
        with pytest.raises(FloatingPointError):
            np.where(denominator == 0, 100.0, numerator / denominator)


def test_unsafe_zero_division_control_and_the_masked_division_are_distinguishable():
    """A naive 0/0 is a visible defect; the contract's masked division is provably clean."""
    numerator = np.zeros(4)
    denominator = np.zeros(4)
    with np.errstate(**POLICY_WARN), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        numerator / denominator
        assert runtime_warnings(caught), 'the unsafe 0/0 division hid from the capture'
    with np.errstate(**POLICY_RAISE):
        with pytest.raises(FloatingPointError):
            numerator / denominator
    with np.errstate(**POLICY_RAISE), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        answers = np.divide(numerator, denominator, out=np.full(4, 100.0),
                            where=denominator != 0)
        assert policy_drift(POLICY_RAISE, np.geterr()) == {}
    assert (answers == 100.0).all()
    assert not runtime_warnings(caught), 'the masked division must not emit warnings'
