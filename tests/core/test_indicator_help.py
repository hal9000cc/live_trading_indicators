"""TASK-035: `lti.help()` and the README catalog must agree with the real signatures.

Expectations come from the approved TASK-035 contract and the user decision of
2026-11-22, never from any implementation. The formulas and the factual defaults stay
as they are: Awesome `ma_type_fast='sma'`, OHLCVM and VolumeClusters `bars_on_bins=5`,
VolumeOsc `period_short=5` before `period_long=10`, Supertrend default 3. The approved
incompatible rename replaces the Supertrend keyword `multipler` with `multiplier` and
the series `sumpertrend_mid` with `supertrend_mid`; the old keyword is unknown and no
old name may remain in the help catalog, in the README or in the real signature.
"""
import ast
import importlib
import inspect
from pathlib import Path

import live_trading_indicators as lti
import pytest
from live_trading_indicators.move_average import MA_Type

ROOT = Path(__file__).resolve().parents[2]
AFFECTED = ('Awesome', 'OHLCVM', 'VolumeClusters', 'VolumeOsc', 'Supertrend')
LEGACY_SUPER_TREND_NAMES = ('multipler', 'sumpertrend_mid')

# The complete set of ma_type names the shared dispatcher accepts; every help surface
# that lists them must stay current with MA_Type.
MA_TYPE_NAMES = ('ema', 'sma', 'mma', 'ema0', 'mma0', 'wma', 'emaw', 'mmaw')

# The factual parameter catalog the contract keeps (names, order and exact default
# literals), with the one approved rename applied to Supertrend.
ACTUAL_PARAMETERS = {
    'Awesome': (('period_fast', 5), ('period_slow', 34), ('ma_type_fast', 'sma'),
                ('ma_type_slow', 'sma'), ('normalized', False)),
    'OHLCVM': (('timeframe_low', '1m'), ('bars_on_bins', 5)),
    'VolumeClusters': (('timeframe_low', '1m'), ('bars_on_bins', 5)),
    'VolumeOsc': (('period_short', 5), ('period_long', 10), ('ma_type', 'ema')),
    'Supertrend': (('period', 10), ('multiplier', 3), ('ma_type', 'mma')),
}


def typed(items):
    # A default of 3 and a default of 3.0 are different facts; keep the exact type.
    return [(name, type(value).__name__, value) for name, value in items]


def public_signature(name):
    module = importlib.import_module(f'live_trading_indicators.indicators_set.{name}')
    parameters = list(inspect.signature(module.get_indicator_out).parameters.values())[4:]
    assert all(parameter.default is not inspect.Parameter.empty for parameter in parameters)
    return [(parameter.name, parameter.default) for parameter in parameters]


def parse_signature(text):
    # "Name(a=1, b='x')" -> [('a', 1), ('b', 'x')] with the exact literal types.
    head, _, tail = text.strip().partition('(')
    assert tail.endswith(')'), text
    tree = ast.parse(f'def _probe({tail[:-1]}): pass')
    arguments = tree.body[0].args
    defaults = [ast.literal_eval(node) for node in arguments.defaults]
    names = [argument.arg for argument in arguments.args]
    assert len(names) == len(defaults), text
    return head, list(zip(names, defaults))


def signature_from_line(line, name):
    start = line.index(f'{name}(')
    end = line.index(')', start) + 1
    head, parameters = parse_signature(line[start:end])
    assert head == name
    return parameters


def help_line_catalog(mode):
    # Every '- Name(...)' signature line of one public help mode, keyed by indicator.
    catalog = {}
    for line in str(lti.help(mode)).splitlines():
        if not line.startswith('- ') or '(' not in line:
            continue
        name = line[2:].split('(', 1)[0]
        if name in AFFECTED:
            assert name not in catalog, f'duplicate catalog entry for {name} in mode {mode}'
            catalog[name] = signature_from_line(line, name)
    return catalog


def readme_catalog():
    catalog = {}
    for line in (ROOT / 'README.md').read_text(encoding='utf-8').splitlines():
        if not line.startswith('- ') or '(' not in line:
            continue
        name = line[2:].split('(', 1)[0]
        if name in AFFECTED:
            assert name not in catalog, f'duplicate README catalog entry for {name}'
            catalog[name] = signature_from_line(line, name)
    return catalog


@pytest.mark.parametrize('name', AFFECTED)
def test_actual_signature_keeps_the_approved_parameters_and_defaults(name):
    assert typed(public_signature(name)) == typed(ACTUAL_PARAMETERS[name]), \
        f'{name}: the real signature diverged from the approved factual catalog'


def test_supertrend_signature_has_only_the_new_keyword():
    names = [name for name, _ in public_signature('Supertrend')]
    assert names == ['period', 'multiplier', 'ma_type']
    assert all(old not in names for old in LEGACY_SUPER_TREND_NAMES)
    default = dict(public_signature('Supertrend'))['multiplier']
    assert type(default) is int and default == 3, 'the approved default 3 must stay literal 3'


@pytest.mark.parametrize('mode', (0, 1, 2))
@pytest.mark.parametrize('name', AFFECTED)
def test_help_catalog_signature_matches_the_real_signature(mode, name):
    documented = help_line_catalog(mode)
    assert documented.keys() >= set(AFFECTED), f'{name} missing from lti.help(mode={mode})'
    assert typed(documented[name]) == typed(public_signature(name)), \
        f'{name}: lti.help(mode={mode}) diverges from the real signature'


@pytest.mark.parametrize('name', AFFECTED)
def test_readme_catalog_signature_matches_the_real_signature(name):
    documented = readme_catalog()
    assert documented.keys() >= set(AFFECTED), f'{name} missing from the README catalog'
    assert typed(documented[name]) == typed(public_signature(name)), \
        f'{name}: README diverges from the real signature'


@pytest.mark.parametrize('mode', (0, 1, 2))
def test_help_text_carries_no_retired_supertrend_names(mode):
    text = str(lti.help(mode))
    for retired in LEGACY_SUPER_TREND_NAMES:
        assert retired not in text, f'lti.help(mode={mode}) still mentions {retired!r}'


def test_readme_catalog_entries_have_no_retired_supertrend_names():
    # The catalog is the synchronized surface: its five entry lines must be free of the
    # retired names. A migration example elsewhere in the README may name what changed.
    for line in (ROOT / 'README.md').read_text(encoding='utf-8').splitlines():
        if not line.startswith('- ') or '(' not in line:
            continue
        if line[2:].split('(', 1)[0] not in AFFECTED:
            continue
        for retired in LEGACY_SUPER_TREND_NAMES:
            assert retired not in line, f'README catalog entry still mentions {retired!r}: {line}'


def test_readme_documents_the_migration_for_callers_and_metadata_consumers():
    text = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert 'multiplier=' in text, \
        'the README must show calling code updated to the new multiplier keyword'
    assert 'supertrend_mid' in text, \
        'the README must show the renamed series to metadata consumers'


def test_volume_osc_catalog_orders_short_before_long_everywhere():
    expected = [('period_short', 'int', 5), ('period_long', 'int', 10), ('ma_type', 'str', 'ema')]
    assert typed(public_signature('VolumeOsc')) == expected
    for mode in (0, 1, 2):
        assert typed(help_line_catalog(mode)['VolumeOsc']) == expected, f'help mode {mode}'
    assert typed(readme_catalog()['VolumeOsc']) == expected


# ----------------------------------------------------------- CCI default period regression

CCI_PARAMETERS = (('period', 20),)


def cci_entry_lines(text):
    return [line for line in text.splitlines() if line.startswith('- CCI(')]


def test_cci_actual_signature_defaults_the_period_to_twenty():
    assert typed(public_signature('CCI')) == typed(CCI_PARAMETERS), \
        'CCI: the real signature diverged from the approved default period 20'


@pytest.mark.parametrize('mode', (0, 1, 2))
def test_help_catalog_shows_cci_period_default(mode):
    entries = cci_entry_lines(str(lti.help(mode)))
    assert len(entries) == 1, f'expected one CCI entry in lti.help(mode={mode}): {entries}'
    assert typed(signature_from_line(entries[0], 'CCI')) == typed(CCI_PARAMETERS), \
        f'CCI: lti.help(mode={mode}) diverges from the real signature'


def test_readme_catalog_shows_cci_period_default():
    entries = cci_entry_lines((ROOT / 'README.md').read_text(encoding='utf-8'))
    assert len(entries) == 1, f'expected one CCI entry in the README catalog: {entries}'
    assert typed(signature_from_line(entries[0], 'CCI')) == typed(CCI_PARAMETERS), \
        'CCI: README diverges from the real signature'


# ----------------------------------------------------------- BollingerBands signature sync
#
# The band multipliers became independent: the two new optional parameters must sit after the
# historical ones, with the exact None defaults, in the real signature, in every help mode and
# in the README catalog alike, so that every catalog surface describes one call form.

BOLLINGER_BANDS_PARAMETERS = (('period', 20), ('deviation', 2), ('ma_type', 'sma'),
                              ('value', 'close'), ('deviation_up', None), ('deviation_down', None))


def catalog_line_signature(name, lines):
    for line in lines:
        if not line.startswith('- ') or '(' not in line:
            continue
        if line[2:].split('(', 1)[0] == name:
            return signature_from_line(line, name)
    return None


def test_bollinger_bands_signature_appends_both_band_sides():
    assert typed(public_signature('BollingerBands')) == typed(BOLLINGER_BANDS_PARAMETERS), \
        'BollingerBands: the real signature diverged from the approved parameter order'


@pytest.mark.parametrize('mode', (0, 1, 2))
def test_bollinger_bands_help_signature_matches_the_real_signature(mode):
    documented = catalog_line_signature('BollingerBands', str(lti.help(mode)).splitlines())
    assert documented is not None, f'BollingerBands missing from lti.help(mode={mode})'
    assert typed(documented) == typed(public_signature('BollingerBands')), \
        f'BollingerBands: lti.help(mode={mode}) diverges from the real signature'


def test_bollinger_bands_readme_signature_matches_the_real_signature():
    readme_lines = (ROOT / 'README.md').read_text(encoding='utf-8').splitlines()
    documented = catalog_line_signature('BollingerBands', readme_lines)
    assert documented is not None, 'BollingerBands missing from the README catalog'
    assert typed(documented) == typed(public_signature('BollingerBands')), \
        'BollingerBands: README diverges from the real signature'


# ----------------------------------------------------------------- moving-average names

def catalog_entry(text, name):
    lines = text.splitlines()
    start = [i for i, line in enumerate(lines) if line.startswith(f'- {name}(')]
    assert start, f'{name} missing from the catalog text'
    entry = [lines[start[0]]]
    for line in lines[start[0] + 1:]:
        if line.startswith('- ') and '(' in line:
            break
        entry.append(line)
    return '\n'.join(entry)


def test_moving_average_names_round_trip_through_the_dispatcher():
    assert tuple(member.name for member in MA_Type) == MA_TYPE_NAMES
    for name in MA_TYPE_NAMES:
        assert MA_Type.cast(name).name == name


@pytest.mark.parametrize('mode', (0, 1))
@pytest.mark.parametrize('name', ('MA', 'ADL'))
def test_help_parameter_lines_enumerate_every_moving_average_type(mode, name):
    entry = catalog_entry(str(lti.help(mode)), name)
    for ma_name in MA_TYPE_NAMES:
        assert f"'{ma_name}'" in entry, f'lti.help(mode={mode}) entry for {name} omits {ma_name!r}'


@pytest.mark.parametrize('mode', (1, 2))
def test_help_ma_headline_lists_every_moving_average_type(mode):
    headline = catalog_entry(str(lti.help(mode)), 'MA').splitlines()[0]
    for ma_name in MA_TYPE_NAMES:
        assert f"'{ma_name}'" in headline, f'lti.help(mode={mode}) MA headline omits {ma_name!r}'


def test_readme_ma_catalog_entry_lists_every_moving_average_type():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    entry = catalog_entry(readme, 'MA')
    for ma_name in MA_TYPE_NAMES:
        assert f"'{ma_name}'" in entry, f'README catalog entry for MA omits {ma_name!r}'


def test_readme_types_of_move_average_defines_every_name():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    parts = readme.split('### Types of move average', 1)
    assert len(parts) == 2, 'the README must keep the Types of move average section'
    body = parts[1].split('\n## ', 1)[0]
    for ma_name in MA_TYPE_NAMES:
        assert f"- '{ma_name}' -" in body, f'Types of move average omits {ma_name!r}'


# ----------------------------------------------------- the whole catalog against every surface
#
# TASK-086 keeps three published descriptions of the same call form: the real signature, every
# lti.help(mode) headline and the README catalog line. The metadata catalog is the data view of that
# form, so all four are compared for all 46 built-in indicators, not only for the renamed ones.

INDICATOR_NAMES = frozenset(lti.indicators_list())


def help_signatures(text):
    catalog = {}
    for line in text.splitlines():
        if not line.startswith('- ') or '(' not in line:
            continue
        name = line[2:].split('(', 1)[0]
        if name in INDICATOR_NAMES:
            assert name not in catalog, f'duplicate catalog entry for {name}'
            start = line.index(f'{name}(')
            catalog[name] = line[start:line.index(')', start) + 1]
    return catalog


def test_indicators_list_is_the_catalog_key_order():
    records = lti.metadata()

    assert list(records) == lti.indicators_list()
    assert len(records) == 46


@pytest.mark.parametrize('mode', (0, 1, 2))
def test_every_help_mode_lists_the_whole_catalog_once(mode):
    assert set(help_signatures(str(lti.help(mode)))) == set(INDICATOR_NAMES)


@pytest.mark.parametrize('mode', (0, 1, 2))
def test_every_help_headline_is_the_catalog_record_signature(mode):
    records = lti.metadata()

    for name, headline in help_signatures(str(lti.help(mode))).items():
        assert headline == records[name]['signature'], f'{name}: lti.help(mode={mode}) diverges'


def test_readme_catalog_lists_the_whole_catalog_once():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')

    assert set(help_signatures(readme)) == set(INDICATOR_NAMES)


def test_readme_catalog_signatures_match_the_catalog_records():
    records = lti.metadata()
    documented = help_signatures((ROOT / 'README.md').read_text(encoding='utf-8'))

    for name, headline in documented.items():
        assert headline == records[name]['signature'], f'{name}: README diverges from the catalog'


def test_the_catalog_republishes_the_documented_required_and_empty_forms():
    records = lti.metadata()

    for name in ('OBV', 'OHLCV', 'VWAP'):
        assert records[name]['signature'] == f'{name}()'
    assert records['MA']['signature'] == "MA(period, value='close', ma_type='sma')"
    assert records['MACD']['signature'] == ('MACD(period_short, period_long, period_signal, '
                                            "ma_type='ema', ma_type_signal='sma', value='close')")
    assert records['Stochastic']['signature'] == "Stochastic(period=5, period_d=3, smooth=3, ma_type='sma')"
    assert records['CCI']['signature'] == 'CCI(period=20)'


# ------------------------------------------------------------- ZigZag short help sentence
#
# lti.help(mode=1) and lti.help(mode=2) print the signature line and the physical line that follows
# it, so the whole first sentence of a module docstring must fit on that line. The ZigZag summary
# used to break in the middle ("...all five type choices work with"), and the same stale wording
# reserved four price sources for the pivot_legs mode in the README.

ZIGZAG_RETIRED_LIMITS = ("use type='high_low' when", 'work only with', 'require pivot_legs')


def zigzag_entry(mode):
    entries = [line for line in str(lti.help(mode)).splitlines() if line.startswith('- ZigZag(')]
    assert len(entries) == 1, f'expected one ZigZag entry in lti.help(mode={mode}): {entries}'
    return entries[0]


def zigzag_docstring_lines():
    module = importlib.import_module('live_trading_indicators.indicators_set.ZigZag')

    return (module.__doc__ or '').strip().splitlines()


@pytest.mark.parametrize('mode', (1, 2))
def test_zigzag_short_help_ends_the_first_sentence(mode):
    headline = zigzag_entry(mode)
    signature = lti.metadata('ZigZag')['signature']
    prefix = f'- {signature} - '

    assert headline.startswith(prefix), f'lti.help(mode={mode}) diverges from the catalog record'
    short = headline[len(prefix):]
    assert short.endswith('.'), f'lti.help(mode={mode}) truncates the first sentence: {short!r}'
    assert short == lti.metadata('ZigZag')['description']


@pytest.mark.parametrize('mode', (1, 2))
def test_zigzag_first_sentence_is_physically_one_docstring_line(mode):
    lines = zigzag_docstring_lines()
    sentence = lines[1]

    assert sentence.endswith('.'), f'the first sentence does not end on its own line: {sentence!r}'
    assert sentence in zigzag_entry(mode), 'the short help does not carry the whole line'
    assert all(limit not in sentence for limit in ZIGZAG_RETIRED_LIMITS), sentence


def test_zigzag_help_lists_every_price_source_in_the_detailed_modes():
    for mode in (0, 1):
        entry = catalog_entry(str(lti.help(mode)), 'ZigZag')
        for price_type in ('high_low', 'open', 'high', 'low', 'close'):
            assert f"'{price_type}'" in entry, f'lti.help(mode={mode}) omits {price_type!r}'
        assert zigzag_docstring_lines()[0] == lti.metadata('ZigZag')['signature']


@pytest.mark.parametrize('mode', (0, 1, 2))
def test_no_help_mode_publishes_the_retired_zigzag_limitation(mode):
    text = str(lti.help(mode))
    for retired in ZIGZAG_RETIRED_LIMITS:
        assert retired not in text, f'lti.help(mode={mode}) still says {retired!r}'


def test_readme_zigzag_entry_carries_the_current_description():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    entries = [line for line in readme.splitlines() if line.startswith('- ZigZag(')]
    assert len(entries) == 1, f'expected one ZigZag catalog line in the README: {entries}'

    record = lti.metadata('ZigZag')
    assert entries[0] == f'- {record["signature"]} - {record["description"]}'

    for retired in ZIGZAG_RETIRED_LIMITS:
        assert retired not in readme, f'the README still says {retired!r}'
