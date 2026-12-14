"""TASK-102: `lti.metadata(include_descriptions=True)` must attach English hints without touching v1.

Expectations come from the approved TASK-102 contract, never from the implementation. A plain
call keeps the exact schema v1 bytes agreed with pyita: dropping only the new hints from an
extended answer must restore the ordinary catalog key by key, in the same order and types. The
hints are reference text: they never take part in validation or calculation, so every semantic
claim checked here is re-read against a real small public call or against the machine fields.
"""
import inspect
import json
import os
from contextlib import closing
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti

RECORD_KEYS = ('schema_version', 'name', 'signature', 'description', 'parameters',
               'parameter_specs', 'output_series')

# The reader contract of schema v1: a plain record publishes exactly these spec keys. This
# check stays strict for ordinary answers; the hint lives only in the opt-in mode.
SPEC_KEYS_V1 = frozenset(('type', 'nullable', 'default', 'enum', 'minimum', 'exclusive_minimum',
                          'null_means', 'when', 'relations'))

NO_SETTINGS = ('OBV', 'OHLCV', 'VWAP')


def plain():
    return lti.metadata()


def described():
    return lti.metadata(include_descriptions=True)


def strip_hints(record):
    result = json.loads(json.dumps(record))
    for spec in result['parameter_specs'].values():
        spec.pop('description')

    return result


def closes_frame(closes):
    values = np.asarray(closes, dtype=float)
    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms')
                + np.arange(len(values)) * np.timedelta64(60, 'm'),
        'open': values, 'high': values + 1.0, 'low': values - 1.0, 'close': values,
        'volume': np.ones(len(values)),
    })


def closes_pool(closes):
    return lti.Indicators(closes_frame(closes), print_log=False)


# ------------------------------------------------------------------ the keyword itself

def test_include_descriptions_is_a_keyword_only_bool_off_by_default():
    parameters = inspect.signature(lti.metadata).parameters

    # TASK-106 added a second keyword-only flag; the description keyword keeps its own contract.
    assert list(parameters) == ['name', 'include_descriptions', 'include_suggestions']
    keyword = parameters['include_descriptions']
    assert keyword.kind is inspect.Parameter.KEYWORD_ONLY
    assert keyword.default is False

    with pytest.raises(TypeError):
        lti.metadata('ADL', True)


@pytest.mark.parametrize('rejected', [1, 0, 1.0, None, 'True', '', ('yes',), {'on': 1}])
def test_a_non_bool_request_is_a_type_error(rejected):
    with pytest.raises(TypeError):
        lti.metadata(include_descriptions=rejected)


# ------------------------------------------------------------- plain output stays v1

def test_without_the_flag_and_with_false_the_answer_is_identical():
    without, with_false = lti.metadata(), lti.metadata(include_descriptions=False)

    assert json.dumps(without) == json.dumps(with_false)
    for name in lti.indicators_list():
        assert json.dumps(lti.metadata(name)) == json.dumps(lti.metadata(name, include_descriptions=False))

    for record in without.values():
        for spec in record['parameter_specs'].values():
            assert 'description' not in spec, spec


def test_the_plain_reader_still_sees_only_the_v1_spec_keys():
    for name, record in plain().items():
        for argument, spec in record['parameter_specs'].items():
            assert set(spec) <= SPEC_KEYS_V1, (name, argument, spec)


def test_dropping_only_the_hints_restores_the_ordinary_catalog():
    assert json.dumps({name: strip_hints(record) for name, record in described().items()}) \
        == json.dumps(plain())


def test_every_setting_gets_one_english_hint_after_the_machine_fields():
    records, base = described(), plain()

    assert list(records) == lti.indicators_list()
    assert len(records) == 46
    total = sum(len(record['parameter_specs']) for record in records.values())
    assert total == 128

    for name, record in records.items():
        assert list(record) == list(RECORD_KEYS), name
        assert record['description'] == base[name]['description'], name

        for argument, spec in record['parameter_specs'].items():
            text = spec['description']
            assert isinstance(text, str) and text, (name, argument)
            assert text == text.strip() and '\n' not in text, (name, argument)
            assert text.isascii(), (name, argument)
            assert list(spec)[-1] == 'description', (name, argument)
            assert list(spec)[:-1] == list(base[name]['parameter_specs'][argument]), (name, argument)


def test_the_hint_is_the_only_added_key_in_every_mode():
    base, extended = plain(), described()

    for name in lti.indicators_list():
        assert set(extended[name]) == set(base[name]), name
        assert list(extended[name]['parameter_specs']) == list(base[name]['parameter_specs']), name
        for argument, spec in extended[name]['parameter_specs'].items():
            assert set(spec) == set(base[name]['parameter_specs'][argument]) | {'description'}, (name, argument)


@pytest.mark.parametrize('name', NO_SETTINGS)
def test_records_without_settings_keep_an_empty_form_in_both_modes(name):
    assert described()[name]['parameter_specs'] == {}
    assert json.dumps(described()[name]['parameter_specs']) == '{}'


@pytest.mark.parametrize('name', lti.indicators_list())
def test_both_record_selection_forms_agree_in_each_mode(name):
    assert lti.metadata(name) == plain()[name]
    assert lti.metadata(name, include_descriptions=True) == described()[name]
    assert lti.metadata(name, include_descriptions=False) == plain()[name]


# --------------------------------------------------------------------- caches and copies

@pytest.mark.parametrize('sequence', [
    [True, False, True], [False, True, False], [True, True, False],
    [False, False, True], [True, False, False, True], [False, True, True, False],
])
def test_both_read_orders_keep_both_caches_intact(sequence):
    baseline_plain = json.dumps(plain())
    baseline_described = json.dumps(described())

    for want_hints in sequence:
        answer = lti.metadata(include_descriptions=want_hints)
        answer['ADL']['parameters'].append('injected')
        answer['ADL']['parameter_specs']['ma_period']['description'] = 'injected'
        answer['ADL']['parameter_specs'].pop('ma_type', None)
        answer['ZigZag']['parameter_specs']['delta'].pop('description', None)
        del answer['OBV']

        assert json.dumps(plain()) == baseline_plain
        assert json.dumps(described()) == baseline_described


def test_mutating_a_nested_hint_list_never_reaches_the_other_mode():
    extended = lti.metadata(include_descriptions=True)
    extended['MA']['parameter_specs']['ma_type']['enum'].append('injected')
    extended['MA']['parameter_specs']['ma_type']['description'] = 'rewritten'

    ordinary = lti.metadata()
    assert 'injected' not in ordinary['MA']['parameter_specs']['ma_type']['enum']
    assert 'description' not in ordinary['MA']['parameter_specs']['ma_type']

    stale_plain = lti.metadata()
    stale_plain['PPO']['parameter_specs']['period_signal']['description'] = 'injected hint'
    fresh = lti.metadata(include_descriptions=True)
    assert fresh['PPO']['parameter_specs']['period_signal']['description'] \
        != 'injected hint'

    again = lti.metadata()
    assert 'description' not in again['PPO']['parameter_specs']['period_signal']


def test_each_extended_answer_is_a_fresh_copy():
    first, second = lti.metadata(include_descriptions=True), lti.metadata(include_descriptions=True)

    assert first is not second
    assert first['ADL'] is not second['ADL']
    assert (first['ZigZag']['parameter_specs']['delta']
            is not second['ZigZag']['parameter_specs']['delta'])
    assert (first['OHLCVM']['parameter_specs']['bars_on_bins']['relations']
            is not second['OHLCVM']['parameter_specs']['bars_on_bins']['relations'])


# ------------------------------------------------------------------------- strict JSON

@pytest.mark.parametrize('want_hints', [False, True])
def test_both_modes_serialize_with_strict_json(want_hints):
    records = lti.metadata(include_descriptions=want_hints)

    assert json.dumps(records, allow_nan=False)
    assert json.loads(json.dumps(records, allow_nan=False)) == records
    for name in lti.indicators_list():
        single = lti.metadata(name, include_descriptions=want_hints)
        assert json.loads(json.dumps(single, allow_nan=False)) == single


# --------------------------------------------------------------- hints stay advisory

def test_no_hint_text_leaks_into_the_plain_catalog():
    ordinary = json.dumps(plain())

    for record in described().values():
        for spec in record['parameter_specs'].values():
            assert spec['description'] not in ordinary


def test_machine_fields_are_equal_in_both_modes_and_keep_deciding():
    # A strict reader that walks only the v1 machine keys resolves the same data in both
    # modes: nothing in the answer forces it to look at a hint.
    base, extended = plain(), described()

    for name in lti.indicators_list():
        assert json.dumps(strip_hints(extended[name])) == json.dumps(base[name]), name
        for argument, spec in base[name]['parameter_specs'].items():
            if 'when' in spec:
                assert extended[name]['parameter_specs'][argument]['when'] == spec['when']


# ------------------------------------------------------- semantic claims against calls

def zigzag_closes(n_bars, with_shallow_valley=False):
    closes = [90.0 + index for index in range(10)] + [120.0]
    closes += [104.0 - index for index in range(max(n_bars - len(closes), 0))]
    frame = closes[:n_bars]
    if with_shallow_valley:
        frame = [90.0 + index for index in range(10)] + [100.0, 99.5, 99.0, 99.5] + [101.0] * 6
        assert len(frame) == 20

    return frame


def test_the_pivot_legs_hint_matches_the_confirmation_window_of_real_calls():
    text = described()['ZigZag']['parameter_specs']['pivot_legs']['description']
    assert 'pivot_legs // 2' in text and 'five bars' in text

    closes = zigzag_closes(20)

    for legs, k, absent_at, present_at in [(10, 5, 15, 16), (4, 2, 12, 13)]:
        short = closes_pool(closes[:absent_at]).ZigZag(type='close', pivot_legs=legs)
        assert not np.isfinite(short.pivot_highs).any(), (legs, absent_at)

        # The corner at bar 10 needs k closed bars on its right before it can appear, which is
        # exactly the five-bar side window of pivot_legs=10 that the hint promises.
        shown = closes_pool(closes[:present_at]).ZigZag(type='close', pivot_legs=legs)
        assert np.isfinite(shown.pivot_highs).sum() == 1, (legs, present_at)
        assert shown.pivot_highs[10] == 120.0, (legs, present_at)


def test_the_delta_hint_is_a_price_fraction_on_real_moves():
    text = described()['ZigZag']['parameter_specs']['delta']['description']
    assert 'fraction' in text and '0.02 means 2%' in text

    closes = [90.0 + index for index in range(10)] + [100.0, 99.5, 99.0, 99.5] + [101.0] * 6
    pool = closes_pool(closes)

    strict = pool.ZigZag(type='close', delta=0.02, pivot_legs=4)
    # 99 against the last pivot 100 is a 1% move, below the 2% the hint promises for 0.02.
    assert not np.isfinite(strict.pivot_lows).any()

    lenient = pool.ZigZag(type='close', delta=0.005, pivot_legs=4)
    assert lenient.pivot_lows[12] == 99.0


def test_the_bars_on_bins_hint_counts_the_intervals_of_the_real_grid():
    for name in ('OHLCVM', 'VolumeClusters'):
        text = described()[name]['parameter_specs']['bars_on_bins']['description']
        assert '60 // 5 = 12' in text and 'at least 1' in text

    hour = lti.Timeframe.cast('1h')
    minute = lti.Timeframe.cast('1m')
    start = np.datetime64('2024-01-01T00:00', 'ms')
    bars_per_hour = (hour.next_bar_time(start) - start) / (minute.next_bar_time(start) - start)
    assert int(bars_per_hour) == 60
    assert 60 // 5 == 12


def test_the_off_switches_described_for_zero_and_none_are_the_public_behavior():
    pool = lti.Indicators(default_frame(), print_log=False)

    hints = described()
    assert '0 turns signal and hist off' in hints['PPO']['parameter_specs']['period_signal']['description']
    assert '0 leaves value_d out' in hints['StochRSI']['parameter_specs']['smooth_d']['description']
    assert 'None keeps only the raw line' in hints['ADL']['parameter_specs']['ma_period']['description']

    assert set(pool.PPO(period_signal=0).series_names()) == {'ppo'}
    assert set(pool.PPO(period_signal=9).series_names()) == {'ppo', 'signal', 'hist'}
    assert set(pool.StochRSI(smooth_d=0).series_names()) == {'value_k'}
    assert set(pool.StochRSI(smooth_d=3).series_names()) == {'value_k', 'value_d'}
    assert pool.ADL(ma_period=None).series_names() == ['adl']
    assert set(pool.ADL(ma_period=14).series_names()) == {'adl', 'adl_smooth'}


def test_the_signed_offset_hints_follow_the_public_shift():
    pool = lti.Indicators(default_frame(), print_log=False)

    chop_hint = described()['CHOP']['parameter_specs']['offset']['description']
    donchian_hint = described()['DonchianChannels']['parameter_specs']['offset']['description']
    assert 'i - offset' in chop_hint and 'negative' in chop_hint
    assert 'i - offset' in donchian_hint and 'previous' in donchian_hint

    base = pool.CHOP(period=14, offset=0).chop
    shifted = pool.CHOP(period=14, offset=-2).chop
    np.testing.assert_array_equal(shifted[:-2], base[2:])
    assert np.isnan(shifted[-2:]).all()

    channel = pool.DonchianChannels(period=14, offset=0)
    moved = pool.DonchianChannels(period=14, offset=1)
    for field in channel.series_names():
        np.testing.assert_array_equal(moved.data[field][1:], channel.data[field][:-1])
        assert np.isnan(moved.data[field][0])


def test_the_minimum_one_hint_matches_the_refused_and_the_smallest_call():
    pool = lti.Indicators(default_frame(), print_log=False)
    hint = described()['SMA']['parameter_specs']['period']['description']
    assert 'at least 1' in hint

    with pytest.raises(lti.LTIExceptionBadParameterValue) as error:
        pool.SMA(period=0)
    assert 'period' in str(error.value)

    quotes = pool.OHLCV()
    one = pool.SMA(period=1)
    np.testing.assert_array_equal(one.sma, quotes.close)


def default_frame(rows=96):
    i = np.arange(rows)
    opening = 100.0 + i % 16
    closing = opening + np.where(i % 2, 0.5, -0.5)
    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + i * np.timedelta64(60, 'm'),
        'open': opening, 'high': np.maximum(opening, closing) + 2,
        'low': np.minimum(opening, closing) - 2, 'close': closing,
        'volume': 10.0 + i % 7,
    })


def test_pivot_hint_puts_call_bars_inside_the_previous_pivot_period():
    hint = described()['PivotPoints']['parameter_specs']['pivot_timeframe']['description']
    assert 'previous closed candle' in hint
    assert 'call bars must fit inside each pivot period' in hint
    assert 'equal timeframes are allowed' in hint
    pool = lti.Indicators(default_frame(), print_log=False)
    for timeframe in ('1h', '1d'):
        assert np.isfinite(pool.PivotPoints(pivot_timeframe=timeframe).p).any()
    with pytest.raises(lti.LTIExceptionBadParameterValue):
        pool.PivotPoints(pivot_timeframe='5m')


@pytest.mark.parametrize('name,unit', [
    ('BBTrend', 'percent'), ('BBW', 'percent'), ('PPO', 'percent'), ('TRIX', 'percent'),
    ('RSI', 'index'), ('StochRSI', 'index'),
])
def test_selecting_volume_does_not_change_percent_or_index_units(name, unit):
    record = lti.metadata(name, include_descriptions=True)
    assert 'may declare unit or source_parameter' in record['parameter_specs']['value']['description']
    assert all(field['unit'] == unit for field in record['output_series'])
    frame = default_frame(192)
    scaled = frame.copy()
    scaled['volume'] *= 10
    settings = {'period': 14} if name in ('TRIX', 'RSI') else {}
    left = getattr(lti.Indicators(frame, print_log=False), name)(value='volume', **settings)
    right = getattr(lti.Indicators(scaled, print_log=False), name)(value='volume', **settings)
    for field in left.series_names():
        assert np.isfinite(left.data[field]).any()
        np.testing.assert_allclose(left.data[field], right.data[field], rtol=1e-10, atol=1e-10)


def test_bollinger_value_hint_does_not_assign_input_units_to_z_score():
    record = lti.metadata('BollingerBands', include_descriptions=True)
    fields = {field['name']: field for field in record['output_series']}
    assert fields['mid_line']['source_parameter'] == 'value'
    assert fields['z_score']['unit'] == 'index'
    assert 'may declare unit or source_parameter' in record['parameter_specs']['value']['description']
    frame = default_frame()
    scaled = frame.copy()
    scaled['volume'] *= 10
    left = lti.Indicators(frame, print_log=False).BollingerBands(value='volume')
    right = lti.Indicators(scaled, print_log=False).BollingerBands(value='volume')
    np.testing.assert_allclose(right.mid_line, 10 * left.mid_line, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(right.z_score, left.z_score, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize('name,fields,scale,settings', [
    ('MACD', ('macd', 'signal', 'hist'), 10, {'period_short': 6, 'period_long': 18, 'period_signal': 5}),
    ('ROC', ('roc', 'smooth_roc'), 1, {'period': 3, 'ma_period': 2}),
])
def test_absent_output_unit_declarations_remain_unspecified(name, fields, scale, settings):
    record = lti.metadata(name, include_descriptions=True)
    hint = record['parameter_specs']['value']['description']
    assert 'if both are absent, it does not specify the unit' in hint
    assert 'Do not infer the result unit from the input field alone' in hint
    assert record['output_series'] == lti.metadata(name)['output_series']
    assert tuple(field['name'] for field in record['output_series']) == fields
    # A form leaves these labels unspecified rather than inventing a unit from value='volume'.
    for field in record['output_series']:
        assert 'unit' not in field and 'source_parameter' not in field
        assert field.get('unit', field.get('source_parameter')) is None
    frame = default_frame(192)
    scaled = frame.copy()
    scaled['volume'] *= 10
    left = getattr(lti.Indicators(frame, print_log=False), name)(value='volume', **settings)
    right = getattr(lti.Indicators(scaled, print_log=False), name)(value='volume', **settings)
    # Missing declarations mean neither an input unit nor dimensionlessness: MACD scales, ROC does not.
    for field in fields:
        values = left.data[field]
        assert np.any(np.isfinite(values) & (values != 0))
        np.testing.assert_allclose(right.data[field], scale * values, rtol=1e-10, atol=1e-10)


def test_calendar_bin_hint_uses_the_shortest_complete_period(monkeypatch, lti_environment):
    from support.source import LocalSource
    from core.test_indicator_bounds import daily_rows, SYMBOL

    source = LocalSource([{(SYMBOL, '1d'): daily_rows(60)}], history_start='2024-02-01')
    pool = lti.Indicators(source.install(monkeypatch), '2024-02-01', '2024-03-31',
                          quotation_database=str(lti_environment.work / 'hints-calendar.sqlite'),
                          print_log=False)
    with closing(pool.source_data.sql_bars_cache.sl3base):
        result = pool.VolumeClusters(SYMBOL, '1M', timeframe_low='1d', bars_on_bins=5)
        peak = pool.OHLCVM(SYMBOL, '1M', timeframe_low='1d', bars_on_bins=5)
        # February and March contain 29 and 31 daily bars, but both rows share five bins.
        assert result.clusters_volume.shape == (2, min(29, 31) // 5)
        assert result.clusters_price.shape == (2, 6)
        np.testing.assert_array_equal(peak.mv_price, result.mv_price)
    for name in ('OHLCVM', 'VolumeClusters'):
        specs = described()[name]['parameter_specs']
        assert 'Fixed-duration' in specs['timeframe_low']['description']
        assert '1d' in specs['timeframe_low']['enum']
        assert 'minimum lower-bar count' in specs['bars_on_bins']['description']


def test_zigzag_hints_do_not_promise_spacing_or_confirmation_by_threshold_alone():
    specs = described()['ZigZag']['parameter_specs']
    assert 'does not guarantee spacing' in specs['depth']['description']
    classic = closes_pool([100, 110] * 6).ZigZag(type='close', depth=5)
    highs = np.flatnonzero(classic.pivot_types == 1)
    assert (np.diff(highs) < 5).any()
    assert 'threshold alone does not confirm' in specs['delta']['description']
    prefix = [95, 96, 97, 98, 99, 100, 99.9, 99.8, 99.6, 99.5]
    falling = closes_pool(prefix + [98, 97, 96, 95, 94, 93]).ZigZag(type='close', pivot_legs=10, delta=.02)
    rising = closes_pool(prefix + [98, 99, 100, 101, 102, 103]).ZigZag(type='close', pivot_legs=10, delta=.02)
    assert np.isnan(falling.pivot_lows[10])
    assert rising.pivot_lows[10] == 98


def test_uo_window_names_are_weights_not_order_constraints():
    specs = described()['UO']['parameter_specs']
    pool = lti.Indicators(default_frame(), print_log=False)
    for key, weight in [('period_fast', 4), ('period_mid', 2), ('period_slow', 1)]:
        assert f'weight {weight}' in specs[key]['description']
        assert 'any order or be equal' in specs[key]['description']
    assert np.isfinite(pool.UO(period_fast=28, period_mid=14, period_slow=7).uo).any()
    assert np.isfinite(pool.UO(period_fast=7, period_mid=7, period_slow=7).uo).any()


def test_aroon_and_ac_hints_name_the_actual_price_windows():
    assert 'period + 1 bars' in described()['Aroon']['parameter_specs']['period']['description']
    # The oldest of three bars wins for period=2, not the newest of the last two.
    assert closes_pool([110, 101, 102]).Aroon(period=2).up[2] == 0
    ac = described()['AC']['parameter_specs']
    assert all('median price' in ac[key]['description'] for key in ('period_fast', 'period_slow'))
    pool = lti.Indicators(default_frame(), print_log=False)
    quotes = pool.OHLCV()
    median = (quotes.high + quotes.low) / 2
    fast = np.full(len(median), np.nan)
    slow = fast.copy()
    fast[1:] = np.convolve(median, np.ones(2) / 2, mode='valid')
    slow[3:] = np.convolve(median, np.ones(4) / 4, mode='valid')
    awesome = fast - slow
    signal = np.full(len(median), np.nan)
    signal[1:] = (awesome[:-1] + awesome[1:]) / 2
    np.testing.assert_allclose(pool.AC(period_fast=2, period_slow=4, period_signal=2).ac,
                               awesome - signal, rtol=1e-12, atol=1e-12)


# ------------------------------------------------------------------ lazy and offline

def test_reading_or_first_building_the_extended_catalog_touches_no_io(tmp_path):
    package = Path(lti.__file__).parent
    script = '\n'.join((
        'import json, socket, sqlite3, sys',
        '',
        'def deny(*args, **kwargs):',
        "    raise AssertionError('the extended catalog must stay offline')",
        '',
        'import live_trading_indicators as lti',
        f"assert lti.__file__ == {str(package / '__init__.py')!r}, lti.__file__",
        'socket.socket = socket.create_connection = socket.getaddrinfo = deny',
        'sqlite3.connect = deny',
        'lti.Indicators = deny',
        '',
        'records = lti.metadata(include_descriptions=True)',
        "assert len(records) == len(lti.indicators_list()) == 46, len(records)",
        "assert records['ADL'] == lti.metadata('ADL', include_descriptions=True)",
        "assert all('description' in spec for record in records.values()",
        "               for spec in record['parameter_specs'].values())",
        'assert json.dumps(records, allow_nan=False)',
        "assert all('description' not in spec for record in lti.metadata().values()",
        "               for spec in record['parameter_specs'].values())",
        "print('HINTS-OK')",
    ))

    environment = dict(os.environ, HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path / 'cache'),
                       XDG_DATA_HOME=str(tmp_path / 'data'), PYTHONDONTWRITEBYTECODE='1',
                       PYTHONPATH=str(package.parent))
    environment.pop('PYTEST_DISABLE_PLUGIN_AUTOLOAD', None)

    def listing():
        return sorted(path.relative_to(package).as_posix() for path in package.rglob('*'))

    before = listing()
    result = subprocess.run([sys.executable, '-c', script], env=environment, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert 'HINTS-OK' in result.stdout
    assert listing() == before, 'building the extended catalog wrote into the package'
    assert not (tmp_path / '.lti').exists(), 'building the extended catalog created a configuration'


# ------------------------------------------------------------------------ the README

def readme_text():
    return (Path(lti.__file__).resolve().parents[2] / 'README.md').read_text(encoding='utf-8')


def test_the_readme_documents_the_opt_in_and_the_fallback():
    text = readme_text()

    assert 'include_descriptions=True' in text
    assert "spec.get('description'" in text, 'the README must show the fallback for catalogs without hints'

    hint = lti.metadata('ZigZag', include_descriptions=True)['parameter_specs']['delta']['description']
    assert hint in text, 'the README must quote the real hint text, not a copy of it'
