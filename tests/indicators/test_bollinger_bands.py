"""BollingerBands checks written from the public API contract.

The upper and the lower band multipliers are set independently by ``deviation_up`` and
``deviation_down``, appended after the historical parameters, and each omitted (None) side
inherits the general ``deviation``. Symmetric calls keep their historical values, positional
calls, warm-up, NaN windows, ``mid_line``, ``z_score``, units and the dependent BBW and
BBTrend flows unchanged.

Every expected number comes from an independent pure-Python scalar oracle (population standard
deviation with math.fsum over consecutive-bar windows, the documented legacy rule: a NaN inside
a window poisons it) or from the exact acceptance constants; no indicator internals produce an
expectation. All data are local, tiny and offline, with no exchange and no network.
"""
import importlib
import inspect
import math

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue

MINUTE = np.timedelta64(1, 'm')
ATOL = 1e-9
ROWS = ('mid_line', 'up_line', 'down_line', 'z_score')


def frame_from(closes, volumes=None):
    closes = np.asarray(closes, dtype=np.float64)
    length = closes.size
    if volumes is None:
        volumes = np.arange(1.0, length + 1.0)
    return pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=length, freq=pd.to_timedelta(MINUTE)),
        'open': closes - 0.5, 'high': closes + 1.0, 'low': closes - 1.0, 'close': closes,
        'volume': np.asarray(volumes, dtype=np.float64),
    })


def irregular_closes(count):
    # Five distinct digits per bar: nonzero window variance on every full window, so a side
    # multiplier cannot hide behind a zero standard deviation.
    return [100.0 + ((index * 7) % 23) + 0.125 * (index % 9) for index in range(count)]


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def bands_oracle(source, period, deviation, deviation_up=None, deviation_down=None):
    """Independent scalar reference for all four rows: SMA over consecutive bars (a NaN inside
    the window poisons it), population standard deviation, per-side multipliers with None
    inheritance, and z = (source - mid) / std with the zero-std bars set to 0."""
    values = [float(x) for x in source]
    up_multiplier = deviation if deviation_up is None else deviation_up
    down_multiplier = deviation if deviation_down is None else deviation_down
    mid, up, down, z = [], [], [], []
    for index in range(len(values)):
        window = values[index - period + 1:index + 1]
        if index < period - 1 or any(math.isnan(value) for value in window):
            mid.append(math.nan)
            up.append(math.nan)
            down.append(math.nan)
            z.append(math.nan)
            continue
        mean = math.fsum(window) / period
        variance = math.fsum((value - mean) ** 2 for value in window) / period
        std = math.sqrt(variance)
        mid.append(mean)
        up.append(mean + std * up_multiplier)
        down.append(mean - std * down_multiplier)
        z.append(0.0 if std == 0.0 else (values[index] - mean) / std)
    return mid, up, down, z


def assert_row(actual, expected, label):
    actual = np.asarray(actual)
    expected = np.asarray(expected, dtype=np.float64)
    assert actual.dtype == np.dtype('float64'), f'{label}: dtype={actual.dtype}'
    assert actual.shape == expected.shape, f'{label}: shape={actual.shape} != {expected.shape}'
    assert np.array_equal(np.isnan(actual), np.isnan(expected)), f'{label}: NaN mask differs'
    both = ~np.isnan(expected)
    if both.any():
        delta = float(np.abs(actual[both] - expected[both]).max())
        assert delta <= ATOL, f'{label}: max delta={delta!r} exceeds atol={ATOL!r}'


def assert_matches_oracle(result, source, **kwargs):
    expected = bands_oracle(source, **kwargs)
    for name, values in zip(ROWS, expected):
        assert_row(getattr(result, name), values, name)


def assert_same_rows(left, right, names=ROWS):
    for name in names:
        left_row = np.asarray(getattr(left, name), dtype=np.float64)
        right_row = np.asarray(getattr(right, name), dtype=np.float64)
        assert np.array_equal(left_row, right_row, equal_nan=True), f'{name}: rows diverged'


# ------------------------------------------------------------------ acceptance constants

def test_acceptance_last_bar_with_both_sides_given():
    """Closes 1, 3, 5 with period 2: on the last bar mid is 4 and sigma is 1; deviation_up=3
    and deviation_down=1 give the bands 7 and 3."""
    pool = offline_pool(frame_from([1., 3., 5.]))
    out = pool.BollingerBands(period=2, deviation_up=3, deviation_down=1)
    assert out.mid_line[2] == 4.0
    assert out.up_line[2] == 7.0
    assert out.down_line[2] == 3.0
    # sigma itself stays the population standard deviation: (5 - 4) / 1 = 1.
    assert out.z_score[2] == 1.0
    assert_matches_oracle(out, [1., 3., 5.], period=2, deviation=2, deviation_up=3,
                          deviation_down=1)


def test_acceptance_one_side_over_general_deviation_two():
    """Only deviation_up=3 with the general deviation=2: the upper band is 4 + 3*1 = 7 and the
    lower band keeps the inherited multiplier, 4 - 2*1 = 2."""
    pool = offline_pool(frame_from([1., 3., 5.]))
    out = pool.BollingerBands(period=2, deviation=2, deviation_up=3)
    assert out.up_line[2] == 7.0
    assert out.down_line[2] == 2.0
    assert_matches_oracle(out, [1., 3., 5.], period=2, deviation=2, deviation_up=3)


def test_only_lower_side_given():
    pool = offline_pool(frame_from([1., 3., 5.]))
    out = pool.BollingerBands(period=2, deviation=2, deviation_down=1)
    assert out.up_line[2] == 6.0
    assert out.down_line[2] == 3.0


def test_general_deviation_alone_stays_symmetric():
    pool = offline_pool(frame_from([1., 3., 5.]))
    out = pool.BollingerBands(period=2, deviation=2)
    assert out.up_line[2] == 6.0
    assert out.down_line[2] == 2.0


# ------------------------------------------------------------------ inheritance semantics

def test_symmetric_call_is_bit_identical_to_the_general_multiplier():
    """deviation_up/down equal to the general deviation, left as None, or not passed at all
    answer with the very same bits; none of them is the oracle's coincidence."""
    closes = irregular_closes(60)
    pool = offline_pool(frame_from(closes))
    plain = pool.BollingerBands(period=5, deviation=2.25)
    explicit_none = pool.BollingerBands(period=5, deviation=2.25, deviation_up=None,
                                        deviation_down=None)
    explicit_equal = pool.BollingerBands(period=5, deviation=2.25, deviation_up=2.25,
                                         deviation_down=2.25)
    assert_same_rows(plain, explicit_none)
    assert_same_rows(plain, explicit_equal)
    assert_matches_oracle(plain, closes, period=5, deviation=2.25)


def test_each_side_inherits_independently():
    """deviation=3 with deviation_up=1.5 only: the upper band uses 1.5, the lower band keeps 3,
    and the upper band is not the symmetric answer."""
    closes = irregular_closes(40)
    pool = offline_pool(frame_from(closes))
    asymmetric = pool.BollingerBands(period=4, deviation=3, deviation_up=1.5)
    symmetric = pool.BollingerBands(period=4, deviation=3)
    narrow_up = pool.BollingerBands(period=4, deviation=1.5)
    assert_matches_oracle(asymmetric, closes, period=4, deviation=3, deviation_up=1.5)
    assert_same_rows(asymmetric, narrow_up, names=('up_line',))
    for name in ROWS:
        left = np.asarray(getattr(asymmetric, name), dtype=np.float64)
        right = np.asarray(getattr(symmetric, name), dtype=np.float64)
        if name == 'up_line':
            assert not np.array_equal(left, right, equal_nan=True), \
                'deviation_up=1.5 reproduced the symmetric upper band'
        else:
            assert np.array_equal(left, right, equal_nan=True), f'{name} moved with deviation_up'


def test_lower_side_independent_of_upper():
    closes = irregular_closes(40)
    pool = offline_pool(frame_from(closes))
    asymmetric = pool.BollingerBands(period=4, deviation=3, deviation_down=0.5)
    symmetric = pool.BollingerBands(period=4, deviation=3)
    assert_matches_oracle(asymmetric, closes, period=4, deviation=3, deviation_down=0.5)
    assert_same_rows(asymmetric, symmetric, names=('mid_line', 'up_line', 'z_score'))
    down = np.asarray(asymmetric.down_line, dtype=np.float64)
    symmetric_down = np.asarray(symmetric.down_line, dtype=np.float64)
    assert not np.array_equal(down, symmetric_down, equal_nan=True)


def test_mid_line_and_z_score_ignore_the_side_multipliers():
    closes = irregular_closes(45)
    pool = offline_pool(frame_from(closes))
    base = pool.BollingerBands(period=3, deviation=2)
    for kwargs in ({'deviation_up': 3.0}, {'deviation_down': 0.25},
                   {'deviation_up': 4.0, 'deviation_down': 0.75}):
        variant = pool.BollingerBands(period=3, deviation=2, **kwargs)
        assert_same_rows(base, variant, names=('mid_line', 'z_score'))


# ------------------------------------------------------------------ warm-up, NaN, constant

def test_warmup_and_nan_poisoning_with_asymmetric_sides():
    """The historical window rule is unchanged under independent sides: the first period-1 bars
    are NaN and a NaN source bar poisons every window that contains it, on all four rows."""
    closes = [10., math.nan, 12., 14., math.nan, 18.]
    pool = offline_pool(frame_from(closes), restore_empty_bars=False)
    out = pool.BollingerBands(period=3, deviation_up=1, deviation_down=2)
    assert math.isnan(out.up_line[0]) and math.isnan(out.up_line[1]), 'warm-up must stay NaN'
    assert_matches_oracle(out, closes, period=3, deviation=2, deviation_up=1, deviation_down=2)


def test_constant_series_bands_meet_the_middle_line():
    """A constant source has sigma 0: both bands coincide with mid_line whatever multipliers
    are set, and z_score is the defined 0 on every defined bar."""
    closes = [7.5] * 6
    pool = offline_pool(frame_from(closes))
    out = pool.BollingerBands(period=3, deviation_up=4, deviation_down=0.5)
    defined = ~np.isnan(out.mid_line)
    assert np.array_equal(defined, np.array([False, False, True, True, True, True]))
    up = np.asarray(out.up_line)
    down = np.asarray(out.down_line)
    mid = np.asarray(out.mid_line)
    np.testing.assert_array_equal(up[defined], mid[defined])
    np.testing.assert_array_equal(down[defined], mid[defined])
    np.testing.assert_array_equal(np.asarray(out.z_score)[defined], np.zeros(int(defined.sum())))
    assert_matches_oracle(out, closes, period=3, deviation=2, deviation_up=4, deviation_down=0.5)


def test_zero_general_deviation_with_none_sides_is_untouched():
    """The shared deviation=0 (the flat-band case BBW exercises) is not validated by the new
    side checks and keeps its historical meaning when both sides inherit it."""
    closes = irregular_closes(30)
    pool = offline_pool(frame_from(closes))
    out = pool.BollingerBands(period=5, deviation=0)
    assert_matches_oracle(out, closes, period=5, deviation=0)


# ------------------------------------------------------------------ rejections

INVALID_MULTIPLIERS = (0, 0.0, np.float64(0), np.int64(0), -1, -2.5, np.int64(-1),
                       math.nan, np.nan, math.inf, -math.inf, np.float64('inf'),
                       True, False, np.bool_(True), '2', (2.0,), complex(2.0, 0.0), 10 ** 400)


@pytest.mark.parametrize('side', ('deviation_up', 'deviation_down'))
@pytest.mark.parametrize('bad_value', INVALID_MULTIPLIERS, ids=repr)
def test_non_positive_or_non_real_side_multiplier_is_rejected_by_name(side, bad_value):
    pool = offline_pool(frame_from(irregular_closes(12)))
    with pytest.raises(LTIExceptionBadParameterValue) as info:
        pool.BollingerBands(period=2, **{side: bad_value})
    message = str(info.value)
    assert side in message, f'{side}: the error is not attributed to the argument: {message!r}'
    other = 'deviation_down' if side == 'deviation_up' else 'deviation_up'
    assert other not in message, f'the error names {other}, not {side}: {message!r}'


def test_rejected_call_leaves_the_pool_cache_usable():
    """A failed side never enters the calculation and never touches an existing cache entry:
    the previous answer and every later valid variant stay exactly right."""
    closes = irregular_closes(30)
    pool = offline_pool(frame_from(closes))
    before = pool.BollingerBands(period=5, deviation=2)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.BollingerBands(period=5, deviation=2, deviation_up=0)
    again = pool.BollingerBands(period=5, deviation=2)
    assert_same_rows(before, again)
    later = pool.BollingerBands(period=5, deviation=2, deviation_up=2.5)
    assert_matches_oracle(later, closes, period=5, deviation=2, deviation_up=2.5)


# ------------------------------------------------------------------ one pool, many variants

def test_one_pool_serves_every_variant_of_the_sides():
    """Repeated calls with different settings share one pool cache: every variant answers its
    own numbers on every fetch, the inheritance equalities hold across entries and the variants
    stay distinguishable from each other."""
    closes = irregular_closes(50)
    pool = offline_pool(frame_from(closes))
    variants = {
        'general2': {},
        'up3': {'deviation_up': 3},
        'down3': {'deviation_down': 3},
        'up3down1': {'deviation_up': 3, 'deviation_down': 1},
        'general4': {'deviation': 4},
    }
    for kwargs in variants.values():
        pool.BollingerBands(**{'period': 2, 'deviation': 2, **kwargs})  # warm the cache in one order
    answers = {}
    for name, kwargs in variants.items():
        params = {'period': 2, 'deviation': 2, **kwargs}
        first = pool.BollingerBands(**params)
        second = pool.BollingerBands(**params)  # the cached fetch after the other variants
        assert_same_rows(first, second)  # a refetch after the other variants must not drift
        assert_matches_oracle(first, closes, **params)
        answers[name] = first
    assert_same_rows(answers['up3down1'], answers['up3'], names=('up_line',))
    assert_same_rows(answers['up3'], answers['general2'], names=('down_line', 'mid_line',
                                                                 'z_score'))
    assert_same_rows(answers['down3'], answers['general2'], names=('up_line',))
    down_asymmetric = np.asarray(answers['up3down1'].down_line, dtype=np.float64)
    down_general = np.asarray(answers['general2'].down_line, dtype=np.float64)
    assert not np.array_equal(down_asymmetric, down_general, equal_nan=True), \
        'deviation_down=1 reproduced the inherited multiplier'
    for other in ('up3', 'up3down1'):
        down = np.asarray(answers[other].down_line, dtype=np.float64)
        general4_down = np.asarray(answers['general4'].down_line, dtype=np.float64)
        assert not np.array_equal(down, general4_down, equal_nan=True)
    assert_same_rows(answers['general4'], answers['general2'], names=('mid_line', 'z_score'))


def test_parameters_record_the_call_variant():
    """The result parameters keep all six call arguments: the four historical ones unchanged
    and each given side as passed, while None stays None as the documented inheritance."""
    pool = offline_pool(frame_from(irregular_closes(20)))
    default = pool.BollingerBands(period=2, deviation=2)
    assert dict(default.parameters) == {'period': 2, 'deviation': 2, 'ma_type': 'sma',
                                        'value': 'close', 'deviation_up': None,
                                        'deviation_down': None}
    asymmetric = pool.BollingerBands(period=2, deviation=2, deviation_up=3, deviation_down=1)
    assert dict(asymmetric.parameters) == {'period': 2, 'deviation': 2, 'ma_type': 'sma',
                                           'value': 'close', 'deviation_up': 3,
                                           'deviation_down': 1}
    one_side = pool.BollingerBands(period=2, deviation=2, deviation_down=1)
    assert dict(one_side.parameters) == {'period': 2, 'deviation': 2, 'ma_type': 'sma',
                                         'value': 'close', 'deviation_up': None,
                                         'deviation_down': 1}


# ------------------------------------------------------------------ call compatibility

def test_signature_appends_the_new_options_last():
    module = importlib.import_module('live_trading_indicators.indicators_set.BollingerBands')
    parameters = list(inspect.signature(module.get_indicator_out).parameters.values())
    assert [parameter.name for parameter in parameters] == \
        ['indicators', 'symbol', 'timeframe', 'out_for_grow', 'period', 'deviation', 'ma_type',
         'value', 'deviation_up', 'deviation_down']
    assert [parameter.default for parameter in parameters[4:]] == [20, 2, 'sma', 'close', None,
                                                                   None]


def test_direct_positional_calls_keep_the_historical_order():
    """The historical positional order survives: the old eight positional arguments compute the
    symmetric bands and the two new ones can be passed positionally behind them."""
    module = importlib.import_module('live_trading_indicators.indicators_set.BollingerBands')
    pool = offline_pool(frame_from([1., 3., 5.]))
    legacy = module.get_indicator_out(pool, None, pool.offline_timeframe, None, 2, 2, 'sma',
                                      'close')
    assert legacy.up_line[2] == 6.0 and legacy.down_line[2] == 2.0
    sides = module.get_indicator_out(pool, None, pool.offline_timeframe, None, 2, 2, 'sma',
                                     'close', 3, 1)
    assert sides.up_line[2] == 7.0 and sides.down_line[2] == 3.0
    assert_same_rows(legacy, pool.BollingerBands(period=2, deviation=2))


def test_asymmetric_sides_on_the_volume_field():
    volumes = [2., 6., 6., 2., 10.]
    frame = frame_from([100.] * len(volumes), volumes=volumes)
    pool = offline_pool(frame)
    out = pool.BollingerBands(period=2, deviation=2, deviation_up=1, deviation_down=3,
                              value='volume')
    assert_matches_oracle(out, volumes, period=2, deviation=2, deviation_up=1,
                          deviation_down=3)
    parameters = dict(out.parameters)
    assert parameters['value'] == 'volume'


def test_ema_middle_line_splits_by_side_over_the_same_sigma():
    """ma_type moves the middle line, not the standard deviation: each side's distance from
    mid is its own multiplier times the same population sigma of the source window."""
    closes = irregular_closes(40)
    pool = offline_pool(frame_from(closes))
    out = pool.BollingerBands(period=4, deviation=2, deviation_up=1.5, deviation_down=2.5,
                              ma_type='ema')
    assert dict(out.parameters)['ma_type'] == 'ema'
    sigma = np.array([math.sqrt(math.fsum((x - math.fsum(closes[i - 3:i + 1]) / 4) ** 2
                                          for x in closes[i - 3:i + 1]) / 4)
                      if i >= 3 else math.nan for i in range(len(closes))], dtype=np.float64)
    defined = ~np.isnan(sigma)
    up_gap = (np.asarray(out.up_line)[defined] - np.asarray(out.mid_line)[defined]) / 1.5
    down_gap = (np.asarray(out.mid_line)[defined] - np.asarray(out.down_line)[defined]) / 2.5
    np.testing.assert_allclose(up_gap, sigma[defined], atol=1e-9)
    np.testing.assert_allclose(down_gap, sigma[defined], atol=1e-9)


def test_asymmetric_call_preserves_the_numpy_error_policy():
    """The z-score division stays locally suppressed: a constant tape (sigma 0) with strict
    caller settings computes and leaves np.geterr() exactly as it was."""
    pool = offline_pool(frame_from([7.5] * 8))
    strict = {'divide': 'raise', 'invalid': 'raise', 'over': 'raise', 'under': 'raise'}
    baseline = np.geterr()
    try:
        np.seterr(**strict)
        out = pool.BollingerBands(period=3, deviation=2, deviation_up=3, deviation_down=1)
        polluted = np.geterr()
    finally:
        np.seterr(**baseline)
    assert polluted == strict
    np.testing.assert_array_equal(np.asarray(out.z_score)[2:], np.zeros(6))


# ------------------------------------------------------------------ rejection before the cache
#
# The pool keys raw keyword arguments, so on a warmed key True, np.bool_(True) and 1+0j equal
# 1; a list or ndarray used to crash as an unhashable TypeError inside the cache lookup, and a
# np.timedelta64 passes the np.integer instance guard in this NumPy. Every one of them must
# still fail as LTIExceptionBadParameterValue naming its own side, on a cold pool and after a
# valid 1 warmed the key, and the later valid fetch must repeat the original answer.

class UnhashableFactor(int):
    __hash__ = None


CACHE_COLLIDING_INVALID = (True, np.bool_(True), complex(1.0, 0.0),
                           [1], np.array([1.0]),
                           np.timedelta64(-1, 'D'), np.timedelta64(1, 'ns'), UnhashableFactor(1))


def assert_named_side(message, side):
    other = 'deviation_down' if side == 'deviation_up' else 'deviation_up'
    assert side in message, f'{side}: the error is not attributed to the argument: {message!r}'
    assert other not in message, f'the error names {other}, not {side}: {message!r}'


@pytest.mark.parametrize('side', ('deviation_up', 'deviation_down'))
@pytest.mark.parametrize('bad_value', CACHE_COLLIDING_INVALID, ids=repr)
def test_colliding_unhashable_and_duration_sides_are_rejected_on_a_cold_pool(side, bad_value):
    pool = offline_pool(frame_from([1., 3., 5.]))
    with pytest.raises(LTIExceptionBadParameterValue) as info:
        pool.BollingerBands(period=2, **{side: bad_value})
    assert_named_side(str(info.value), side)


@pytest.mark.parametrize('side', ('deviation_up', 'deviation_down'))
def test_warm_key_still_rejects_every_colliding_value_and_serves_the_original_answer(side):
    """The chain 1 -> invalid -> 1 on one pool: every value of the matrix above is refused by
    its own name although the key is warm, and the final 1 repeats the very same rows, bands
    and all six parameters, the other side staying None."""
    pool = offline_pool(frame_from([1., 3., 5.]))
    kwargs = {'period': 2, side: 1}
    warmed = pool.BollingerBands(**kwargs)
    up, down = (5.0, 2.0) if side == 'deviation_up' else (6.0, 3.0)
    assert warmed.up_line[2] == up and warmed.down_line[2] == down
    for bad_value in CACHE_COLLIDING_INVALID:
        with pytest.raises(LTIExceptionBadParameterValue) as info:
            pool.BollingerBands(period=2, **{side: bad_value})
        assert_named_side(str(info.value), side)
    again = pool.BollingerBands(**kwargs)
    assert again.up_line[2] == up and again.down_line[2] == down
    assert_same_rows(warmed, again)
    assert dict(again.parameters) == {
        'period': 2, 'deviation': 2, 'ma_type': 'sma', 'value': 'close',
        'deviation_up': 1 if side == 'deviation_up' else None,
        'deviation_down': 1 if side == 'deviation_down' else None}


# ------------------------------------------------------------------ both call protocols

@pytest.mark.parametrize('side', ('deviation_up', 'deviation_down'))
def test_unhashable_number_is_rejected_before_cache_and_on_direct_entry(side, monkeypatch):
    module = importlib.import_module('live_trading_indicators.indicators_set.BollingerBands')
    pool = offline_pool(frame_from([1., 3., 5.]))

    def unexpected_cache(*args, **kwargs):
        pytest.fail('an unhashable multiplier reached the cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache)
    kwargs = {'period': 2, side: UnhashableFactor(1)}
    with pytest.raises(LTIExceptionBadParameterValue) as info:
        pool.BollingerBands(**kwargs)
    assert_named_side(str(info.value), side)

    with pytest.raises(LTIExceptionBadParameterValue) as info:
        module.get_indicator_out(pool, None, pool.offline_timeframe, None, **kwargs)
    assert_named_side(str(info.value), side)


def test_direct_short_tail_keeps_period_position_and_named_side():
    """A direct (None, 2) tail is out_for_grow and period, never a window: the positional 2 is
    a number, so the historical direct binding serves deviation_up=3 over the full history."""
    module = importlib.import_module('live_trading_indicators.indicators_set.BollingerBands')
    pool = offline_pool(frame_from([1., 3., 5.]))
    out = module.get_indicator_out(pool, None, pool.offline_timeframe, None, 2, deviation_up=3)
    assert out.up_line[2] == 7.0 and out.down_line[2] == 2.0


def test_direct_positional_invalid_side_is_rejected_by_name():
    module = importlib.import_module('live_trading_indicators.indicators_set.BollingerBands')
    pool = offline_pool(frame_from([1., 3., 5.]))
    with pytest.raises(LTIExceptionBadParameterValue) as info:
        module.get_indicator_out(pool, None, pool.offline_timeframe, None, 2, 2, 'sma', 'close',
                                 True, 1)
    assert_named_side(str(info.value), 'deviation_up')


def test_window_call_shares_one_cached_full_result_without_recalculation(monkeypatch):
    """The proxy keeps exactly one cached full result per key: a counting wrapper around the
    real calc_std_deviations (values untouched) shows the same key and an inner window never
    recompute, while the window rows equal the matching slice of the full result."""
    closes = irregular_closes(30)
    pool = offline_pool(frame_from(closes))
    module = importlib.import_module('live_trading_indicators.indicators_set.BollingerBands')
    real = module.calc_std_deviations
    calls = []

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, 'calc_std_deviations', counting)
    full = pool.BollingerBands(period=4, deviation_up=2.5)
    assert len(calls) == 1, 'the first request must compute the full result exactly once'
    repeat = pool.BollingerBands(period=4, deviation_up=2.5)
    assert len(calls) == 1, 'the same key recomputed the bands instead of reusing the cache'
    assert_same_rows(repeat, full)
    window = pool.BollingerBands(full.time[8], full.time[-1], period=4, deviation_up=2.5)
    assert len(calls) == 1, 'the inner window recomputed the bands instead of slicing the cache'
    assert np.array_equal(np.asarray(window.time), np.asarray(full.time)[8:])
    for name in ROWS:
        assert np.array_equal(np.asarray(getattr(window, name), dtype=np.float64),
                              np.asarray(getattr(full, name), dtype=np.float64)[8:],
                              equal_nan=True), name


# ------------------------------------------------------------------ range bars and live grow

def range_row_frame():
    """Wide minute swings: several 1.0 range rows complete inside one candle."""
    rows = []
    first = np.datetime64('2024-03-01T09:00', 'ms')
    for index in range(40):
        base = 100.0 + (index % 4) * 0.3
        up, down = (2.6, -1.7) if index % 2 == 0 else (1.7, -2.6)
        rows.append((first + index * MINUTE, base, base + up, base + down, base - 1.5, 4.0))
    return pd.DataFrame({
        'time': np.asarray([row[0] for row in rows], dtype='datetime64[ms]'),
        'open': np.asarray([row[1] for row in rows], dtype='float64'),
        'high': np.asarray([row[2] for row in rows], dtype='float64'),
        'low': np.asarray([row[3] for row in rows], dtype='float64'),
        'close': np.asarray([row[4] for row in rows], dtype='float64'),
        'volume': np.asarray([row[5] for row in rows], dtype='float64'),
    })


def test_range_bars_full_history_window_and_warm_key_rejection():
    """On a local offline Range Bars series the plain call is the full (None, None) window over
    every delivered row; after a warm deviation_up=1 the hash-equal True is still refused by
    name and the later valid fetch repeats the warmed rows."""
    pool = offline_pool(range_row_frame())
    series = pool.range_bars('bb/range', range_size=1.0)
    bars = series.OHLCV()
    assert len(bars) >= 8, 'the swings must build enough range rows'
    kwargs = {'period': 2, 'deviation': 2, 'deviation_up': 1}
    full = series.BollingerBands(**kwargs)
    assert len(full) == len(bars), 'the plain call must cover the full range history'
    assert_matches_oracle(full, np.asarray(bars.close, dtype=np.float64), period=2,
                          deviation=2, deviation_up=1)
    with pytest.raises(LTIExceptionBadParameterValue) as info:
        series.BollingerBands(period=2, deviation=2, deviation_up=True)
    assert_named_side(str(info.value), 'deviation_up')
    again = series.BollingerBands(**kwargs)
    assert_same_rows(full, again)


def test_live_grow_repeats_the_warm_answer_and_extends_it_after_a_new_bar(monkeypatch,
                                                                          lti_environment):
    """A real live pool on LocalSource and Clock, not an offline slice grown: two reads of one
    key answer the same bars, then the source adds a bar behind the advanced clock and the
    next fetch carries the new time with the bands recomputed around the new last bar."""
    from support.clock import Clock
    from support.source import LocalSource
    clock = Clock('2025-01-01T00:01:30')
    clock.install(monkeypatch)
    start = np.datetime64('2025-01-01', 'ms')
    key = ('bb/live', '1m')
    first = [(start, 1., 1., 1., 1., 5.), (start + MINUTE, 3., 3., 3., 3., 5.)]
    second = first + [(start + 2 * MINUTE, 5., 5., 5., 5., 5.)]
    source = LocalSource([{key: first}, {key: second}], history_start=start)
    pool = lti.Indicators(source.install(monkeypatch), start, with_incomplete_bar=True,
                          print_log=False)
    try:
        kwargs = {'period': 2, 'deviation': 2, 'deviation_up': 1}
        read_one = pool.BollingerBands(key[0], key[1], **kwargs)
        assert len(read_one) == 2
        assert read_one.mid_line[1] == 2.0
        assert read_one.up_line[1] == 3.0 and read_one.down_line[1] == 0.0
        read_two = pool.BollingerBands(key[0], key[1], **kwargs)
        assert len(read_two) == 2
        assert_same_rows(read_one, read_two)
        source.select(1)
        clock.set('2025-01-01T00:02:30')
        grown = pool.BollingerBands(key[0], key[1], **kwargs)
        assert len(grown) == 3, 'the new bar never reached the live result'
        assert np.array_equal(np.asarray(grown.time),
                              np.array([row[0] for row in second], dtype='datetime64[ms]'))
        assert grown.mid_line[2] == 4.0
        assert grown.up_line[2] == 5.0 and grown.down_line[2] == 2.0
        with pytest.raises(LTIExceptionBadParameterValue) as info:
            pool.BollingerBands(key[0], key[1], period=2, deviation=2, deviation_up=True)
        assert_named_side(str(info.value), 'deviation_up')
        again = pool.BollingerBands(key[0], key[1], **kwargs)
        assert_same_rows(grown, again)
        assert dict(again.parameters) == {'period': 2, 'deviation': 2, 'ma_type': 'sma',
                                          'value': 'close', 'deviation_up': 1,
                                          'deviation_down': None}
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()
