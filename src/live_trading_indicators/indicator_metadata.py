"""Catalog of the built-in indicator settings, constraints and potential outputs.

Signatures provide the parameter order and the exact defaults, drawing declarations provide the outputs,
their units and their axis count, and this module adds only the constraints the public entries really
apply. Descriptions come from the module docstring. The keyword `include_descriptions` of `metadata`
appends the static English parameter hints of `indicator_descriptions`; plain calls never carry them.
The keyword `include_suggestions` appends the four form start values of `_PARAMETER_SUGGESTIONS`;
plain calls never carry them either, and both keywords work together.
Nothing here reads quotes or a configuration.
"""

from copy import deepcopy
import importlib
import inspect

from . import indicators_set
from .drawing_metadata import OHLCV_DRAWING, OHLCV_OUTPUTS
from .indicator_descriptions import PARAMETER_DESCRIPTIONS
from .move_average import MA_Type
from .timeframe import Timeframe

SCHEMA_VERSION = 1

_REQUIRED = inspect.Parameter.empty

# Arguments of the pool protocol. The window arrives either as the growth buffer or as its two bounds,
# depending on the indicator, and a source indicator ignores every remaining keyword.
_PROTOCOL_HEAD = ('indicators', 'symbol', 'timeframe')
_PROTOCOL_WINDOW = ('out_for_grow', 'time_begin', 'time_end')

# The reserved name of the call timeframe: a context value the client already holds, never a setting.
CALL_TIMEFRAME = 'timeframe'

MA_TYPE_NAMES = tuple(member.name for member in MA_Type)
VALUE_FIELDS = tuple(OHLCV_OUTPUTS)
TIMEFRAME_NAMES = tuple(member.name[1:] for member in Timeframe)
TIMEFRAME_NAMES_INTRADAY = tuple(member.name[1:] for member in Timeframe if not member.is_calendar)
ZIGZAG_TYPES = ('high_low', 'open', 'high', 'low', 'close')

_SPEC_KEYS = ('type', 'nullable', 'default', 'enum', 'minimum', 'exclusive_minimum',
              'null_means', 'when', 'relations')

_RELATION_ARITY = {'lt': 2, 'lte': 2, 'gt': 2, 'divides': 2, 'nests': 2, 'two_bins_min': 3}

_WHEN_OPERATIONS = ('is_null', 'not_null', 'gt')

_ORDERED_RELATIONS = {'lt': lambda left, right: left < right,
                      'lte': lambda left, right: left <= right,
                      'gt': lambda left, right: left > right}

# The only start values a settings form may pre-fill, offered through `include_suggestions`: the
# classic RSI window and the classic MACD triple. Every other setting keeps requiring an explicit
# value, because a suggestion is a form hint and never a call default.
_PARAMETER_SUGGESTIONS = {
    'RSI': {'period': 14},
    'MACD': {'period_short': 12, 'period_long': 26, 'period_signal': 9},
}


def _integer(**constraint):
    return {'type': 'integer', **constraint}


def _number(**constraint):
    return {'type': 'number', **constraint}


def _boolean(**constraint):
    return {'type': 'boolean', **constraint}


def _choice(names, **constraint):
    return {'type': 'string', 'enum': list(names), **constraint}


def _timeframe_choice(names, **constraint):
    return {'type': 'timeframe', 'enum': list(names), **constraint}


def _when(parameter, op, value=None):
    if op == 'gt':
        return {'parameter': parameter, 'op': op, 'value': value}
    return {'parameter': parameter, 'op': op}


def _relation(*names, op):
    return [{'parameters': list(names), 'op': op}]


_LOWER_TIMEFRAME_RULES = {
    'timeframe_low': _timeframe_choice(
        TIMEFRAME_NAMES_INTRADAY,
        relations=_relation('timeframe_low', CALL_TIMEFRAME, op='divides')),
    'bars_on_bins': _integer(
        minimum=1,
        relations=_relation('bars_on_bins', 'timeframe_low', CALL_TIMEFRAME, op='two_bins_min')),
}

# Only the rules a public entry enforces or declares: a bound is written where the check raises
# LTIExceptionBadParameterValue, an enum where the accepted literals are enumerated in the code.
_PARAMETER_RULES = {
    'AC': {
        'period_fast': _integer(minimum=1, relations=_relation('period_fast', 'period_slow', op='lt')),
        'period_slow': _integer(minimum=1),
        'period_signal': _integer(minimum=1),
    },
    'ADL': {
        'ma_period': _integer(nullable=True, minimum=1),
        'ma_type': _choice(MA_TYPE_NAMES, when=_when('ma_period', 'not_null')),
    },
    'ADX': {
        'period': _integer(minimum=1),
        'smooth': _integer(nullable=True, minimum=1, null_means={'parameter': 'period'}),
        'ma_type': _choice(MA_TYPE_NAMES),
    },
    'ATR': {'smooth': _integer(minimum=1), 'ma_type': _choice(MA_TYPE_NAMES)},
    'Aroon': {'period': _integer(minimum=1)},
    'Awesome': {
        'period_fast': _integer(minimum=1, relations=_relation('period_fast', 'period_slow', op='lt')),
        'period_slow': _integer(minimum=1),
        'ma_type_fast': _choice(MA_TYPE_NAMES),
        'ma_type_slow': _choice(MA_TYPE_NAMES),
        'normalized': _boolean(),
    },
    'BBTrend': {
        'period_short': _integer(minimum=1),
        'period_long': _integer(minimum=1),
        'deviation': _number(minimum=0.001),
        'value': _choice(VALUE_FIELDS),
    },
    'BBW': {
        'period': _integer(minimum=1),
        'deviation': _number(),
        'ma_type': _choice(MA_TYPE_NAMES),
        'value': _choice(VALUE_FIELDS),
        'highest_expansion_length': _integer(minimum=0),
        'lowest_contraction_length': _integer(minimum=0),
    },
    'BollingerBands': {
        'period': _integer(minimum=1),
        'deviation': _number(),
        'ma_type': _choice(MA_TYPE_NAMES),
        'value': _choice(VALUE_FIELDS),
        'deviation_up': _number(nullable=True, exclusive_minimum=0, null_means={'parameter': 'deviation'}),
        'deviation_down': _number(nullable=True, exclusive_minimum=0, null_means={'parameter': 'deviation'}),
    },
    'CCI': {'period': _integer(minimum=1)},
    'CHOP': {'period': _integer(minimum=2), 'offset': _integer()},
    'CMF': {'period': _integer(minimum=1)},
    'Chandelier': {'period': _integer(minimum=1), 'multiplier': _number(), 'use_close': _boolean()},
    'DonchianChannels': {'period': _integer(minimum=1), 'offset': _integer()},
    'EMA': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS)},
    'FibonacciRetracement': {
        'deviation': _number(minimum=0),
        'pivot_legs': _integer(minimum=2),
        'reverse': _boolean(),
    },
    'HV': {
        'period': _integer(minimum=1),
        'bars_per_year': _number(nullable=True, exclusive_minimum=0,
                                 null_means={'parameter': CALL_TIMEFRAME}),
    },
    'Ichimoku': {
        'period_short': _integer(minimum=1),
        'period_mid': _integer(minimum=1),
        'period_long': _integer(minimum=1),
        'offset_senkou': _integer(),
        'offset_chikou': _integer(),
    },
    'Keltner': {
        'period': _integer(minimum=1),
        'multiplier': _number(),
        'period_atr': _integer(minimum=1),
        'ma_type': _choice(MA_TYPE_NAMES),
        'ma_type_atr': _choice(MA_TYPE_NAMES),
    },
    'MA': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS), 'ma_type': _choice(MA_TYPE_NAMES)},
    'MACD': {
        'period_short': _integer(minimum=1, relations=_relation('period_short', 'period_long', op='lt')),
        'period_long': _integer(minimum=1),
        'period_signal': _integer(minimum=1),
        'ma_type': _choice(MA_TYPE_NAMES),
        'ma_type_signal': _choice(MA_TYPE_NAMES),
        'value': _choice(VALUE_FIELDS),
    },
    'MFI': {'period': _integer(minimum=1)},
    'MOM': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS)},
    'OBV': {},
    'OHLCV': {},
    'OHLCVM': _LOWER_TIMEFRAME_RULES,
    'PPO': {
        'period_short': _integer(minimum=1),
        'period_long': _integer(minimum=1, relations=_relation('period_long', 'period_short', op='gt')),
        'period_signal': _integer(minimum=0),
        'ma_type': _choice(MA_TYPE_NAMES),
        'ma_type_signal': _choice(MA_TYPE_NAMES, when=_when('period_signal', 'gt', 0)),
        'value': _choice(VALUE_FIELDS),
    },
    'ParabolicSAR': {
        'start': _number(relations=_relation('start', 'maximum', op='lte')),
        'maximum': _number(),
        'increment': _number(),
    },
    'PivotPoints': {
        'pivot_timeframe': _timeframe_choice(
            TIMEFRAME_NAMES, relations=_relation('pivot_timeframe', CALL_TIMEFRAME, op='nests')),
    },
    'ROC': {
        'period': _integer(minimum=1),
        'ma_period': _integer(minimum=1),
        'ma_type': _choice(MA_TYPE_NAMES),
        'value': _choice(VALUE_FIELDS),
    },
    'RSI': {'period': _integer(minimum=1), 'ma_type': _choice(MA_TYPE_NAMES), 'value': _choice(VALUE_FIELDS)},
    'SMA': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS)},
    'StdDev': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS), 'ddof': _integer(enum=[0, 1])},
    'StochRSI': {
        'period_rsi': _integer(minimum=1),
        'period_stoch': _integer(minimum=1),
        'smooth_k': _integer(minimum=1),
        'smooth_d': _integer(minimum=0),
        'value': _choice(VALUE_FIELDS),
    },
    'Stochastic': {
        'period': _integer(minimum=1),
        'period_d': _integer(minimum=1),
        'smooth': _integer(minimum=1),
        'ma_type': _choice(MA_TYPE_NAMES),
    },
    'Supertrend': {'period': _integer(minimum=1), 'multiplier': _number(), 'ma_type': _choice(MA_TYPE_NAMES)},
    'TEMA': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS)},
    'TRIX': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS)},
    'UO': {
        'period_fast': _integer(minimum=1),
        'period_mid': _integer(minimum=1),
        'period_slow': _integer(minimum=1),
    },
    'VWAP': {},
    'VWMA': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS)},
    'VolumeClusters': _LOWER_TIMEFRAME_RULES,
    'VolumeOsc': {
        'period_short': _integer(minimum=1, relations=_relation('period_short', 'period_long', op='lt')),
        'period_long': _integer(minimum=1),
        'ma_type': _choice(MA_TYPE_NAMES),
    },
    'WMA': {'period': _integer(minimum=1), 'value': _choice(VALUE_FIELDS)},
    'WilliamsR': {'period': _integer(minimum=1)},
    'ZigZag': {
        'delta': _number(),
        'depth': _integer(when=_when('pivot_legs', 'is_null')),
        'type': _choice(ZIGZAG_TYPES),
        'end_points': _boolean(when=_when('pivot_legs', 'is_null')),
        'pivot_legs': _integer(nullable=True, minimum=2),
    },
}

# A conditional potential output of an indicator whose own declaration always lists every series.
_OUTPUT_RULES = {
    'ADL': {'adl_smooth': _when('ma_period', 'not_null')},
    'BBW': {
        'highest_expansion': _when('highest_expansion_length', 'gt', 0),
        'lowest_contraction': _when('lowest_contraction_length', 'gt', 0),
    },
    'PPO': {'signal': _when('period_signal', 'gt', 0), 'hist': _when('period_signal', 'gt', 0)},
    'StochRSI': {'value_d': _when('smooth_d', 'gt', 0)},
}

# An indicator can keep a second declaration whose extra fields appear only while a parameter holds a
# value. ZigZag confirms its price rows in the pivot_legs mode and ignores depth and end_points there.
_CONDITIONAL_OUTPUTS = {'ZigZag': {'attribute': 'DRAWING_PIVOT_LEGS', 'when': _when('pivot_legs', 'not_null')}}

_DEFAULT_TYPES = {
    'boolean': (bool,),
    'integer': (int,),
    'number': (int, float),
    'string': (str,),
    'timeframe': (str,),
}


def _indicator_module(name):
    return importlib.import_module(f'.{name}', indicators_set.__name__)


def _settings(name, module):
    # The public entry can wrap the calculation behind __wrapped__; the calculation signature is the
    # documented call form, so the wrapper protocol arguments never reach the catalog.
    function = getattr(module, 'get_indicator_out', None)
    while hasattr(function, '__wrapped__'):
        function = function.__wrapped__
    if function is None:
        raise AssertionError(f'{name}: the indicator module has no get_indicator_out')

    parameters = list(inspect.signature(function).parameters.values())
    if [parameter.name for parameter in parameters[:3]] != list(_PROTOCOL_HEAD):
        raise AssertionError(f'{name}: unexpected protocol arguments {parameters[:3]}')

    settings = parameters[3:]
    if settings and settings[0].name == _PROTOCOL_WINDOW[0]:
        settings = settings[1:]
    elif [parameter.name for parameter in settings[:2]] == list(_PROTOCOL_WINDOW[1:]):
        settings = settings[2:]
    else:
        raise AssertionError(f'{name}: neither a growth buffer nor time bounds follow the protocol head')

    return [parameter for parameter in settings if parameter.kind is not inspect.Parameter.VAR_KEYWORD]


def _signature(name, settings):
    parts = []
    for parameter in settings:
        if parameter.default is _REQUIRED:
            parts.append(parameter.name)
        else:
            parts.append(f'{parameter.name}={parameter.default!r}')

    return f'{name}({", ".join(parts)})'


def _summary(module):
    # The first docstring line is the signature; the prose runs until a blank line or the
    # per-parameter section. A decimal point never ends a sentence, only a dot before a space does.
    lines = (module.__doc__ or '').strip().splitlines()
    prose = []
    for line in lines[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith('Parameters:'):
            break
        prose.append(stripped)

    text = ' '.join(prose)
    for index in range(len(text)):
        if text[index] == '.' and (index + 1 == len(text) or text[index + 1] == ' '):
            return text[: index + 1]

    return text


def _known_references(name, spec, settings):
    names = {parameter.name for parameter in settings} | {CALL_TIMEFRAME}

    condition = spec.get('when')
    if condition is not None:
        expected = {'parameter', 'op', 'value'} if condition.get('op') == 'gt' else {'parameter', 'op'}
        if set(condition) != expected or condition['parameter'] not in names or condition['op'] not in _WHEN_OPERATIONS:
            raise AssertionError(f'{name}: bad when {condition}')

    substitution = spec.get('null_means')
    if substitution is not None:
        if set(substitution) != {'parameter'} or substitution['parameter'] not in names:
            raise AssertionError(f'{name}: bad null_means {substitution}')

    for relation in spec.get('relations', ()):
        operands = relation['parameters']
        if relation['op'] not in _RELATION_ARITY or len(operands) != _RELATION_ARITY[relation['op']]:
            raise AssertionError(f'{name}: bad relation {relation}')
        if not set(operands) <= names:
            raise AssertionError(f'{name}: relation {relation} names an unknown parameter')


def _parameter_specs(name, settings):
    rules = _PARAMETER_RULES.get(name)
    if rules is None:
        raise AssertionError(f'{name}: the catalog has no parameter rules')

    declared = set(rules)
    actual = {parameter.name for parameter in settings}
    if declared != actual:
        raise AssertionError(f'{name}: rules {sorted(declared)} diverged from {sorted(actual)}')

    specs = {}
    for parameter in settings:
        rule = deepcopy(rules[parameter.name])
        if 'default' in rule:
            raise AssertionError(f'{name}.{parameter.name}: a default must come from the signature')

        unknown = set(rule) - set(_SPEC_KEYS)
        if unknown:
            raise AssertionError(f'{name}.{parameter.name}: unknown spec keys {sorted(unknown)}')

        default = parameter.default
        if default is _REQUIRED:
            if rule.get('nullable'):
                raise AssertionError(f'{name}.{parameter.name}: a required parameter cannot be nullable')
        elif default is None:
            if not rule.get('nullable'):
                raise AssertionError(f'{name}.{parameter.name}: a None default needs nullable')
            rule['default'] = None
        else:
            if not isinstance(default, _DEFAULT_TYPES[rule['type']]) or (
                    rule['type'] != 'boolean' and isinstance(default, bool)):
                raise AssertionError(f'{name}.{parameter.name}: default {default!r} is not '
                                     f'a {rule["type"]}')
            rule['default'] = default

        _known_references(name, rule, settings)
        specs[parameter.name] = {key: rule[key] for key in _SPEC_KEYS if key in rule}

    return specs


def _declarations(name, module):
    drawing = getattr(module, 'DRAWING', None)
    if drawing is None:
        if name != 'OHLCV':
            raise AssertionError(f'{name}: the module declares no drawing')
        drawing = OHLCV_DRAWING

    declarations = [(drawing, None)]

    conditional = _CONDITIONAL_OUTPUTS.get(name)
    if conditional is not None:
        declarations.append((getattr(module, conditional['attribute']), conditional['when']))

    return declarations


def _output_series(name, module, settings):
    parameter_names = {parameter.name for parameter in settings} | {CALL_TIMEFRAME}
    extra_rules = _OUTPUT_RULES.get(name, {})

    series = []
    declared = set()
    for drawing, condition in _declarations(name, module):
        ranks = drawing.field_ranks()
        for series_name, output in drawing.declared_outputs().items():
            if series_name in declared:
                continue
            declared.add(series_name)

            entry = output.legacy(series_name)
            entry['rank'] = ranks.get(series_name, 1)
            if output.unit is not None:
                entry['unit'] = output.unit
            if output.source_parameter is not None:
                entry['source_parameter'] = output.source_parameter

            when = extra_rules.get(series_name, condition)
            if when is not None:
                if when['parameter'] not in parameter_names:
                    raise AssertionError(f'{name}.{series_name}: when names an unknown parameter')
                entry['when'] = deepcopy(when)

            series.append(entry)

    if not series:
        raise AssertionError(f'{name}: the catalog record has no output series')

    return series


def _record(name):
    module = _indicator_module(name)
    settings = _settings(name, module)

    return {
        'schema_version': SCHEMA_VERSION,
        'name': name,
        'signature': _signature(name, settings),
        'description': _summary(module),
        'parameters': [parameter.name for parameter in settings],
        'parameter_specs': _parameter_specs(name, settings),
        'output_series': _output_series(name, module, settings),
    }


_catalog = None
_catalog_with_suggestions = None
_catalog_with_descriptions = None
_catalog_with_descriptions_and_suggestions = None


def _get_catalog():
    global _catalog

    if _catalog is None:
        _catalog = {name: _record(name) for name in indicators_set.indicators_list()}

    return _catalog


def _check_suggestion(name, parameter, value, specs):
    spec = specs.get(parameter)
    if spec is None:
        raise AssertionError(f'{name}.{parameter}: the catalog has no such setting')

    if type(value) is not int:
        raise AssertionError(f'{name}.{parameter}: a suggestion must be an int, '
                             f'got {type(value).__name__}')

    if spec['type'] != 'integer':
        raise AssertionError(f"{name}.{parameter}: only an integer setting may suggest a window, "
                             f'this one is {spec["type"]}')

    if 'default' in spec:
        raise AssertionError(f'{name}.{parameter}: a setting with a default may not also suggest '
                             f'{value!r} against default {spec["default"]!r}')

    if 'enum' in spec and value not in spec['enum']:
        raise AssertionError(f'{name}.{parameter}: {value!r} is not one of {spec["enum"]}')

    minimum = spec.get('minimum')
    if minimum is not None and value < minimum:
        raise AssertionError(f'{name}.{parameter}: {value!r} is below the minimum {minimum}')

    exclusive = spec.get('exclusive_minimum')
    if exclusive is not None and value <= exclusive:
        raise AssertionError(f'{name}.{parameter}: {value!r} is not above {exclusive}')


def _check_suggestion_relations(name, parameter, spec, resolved):
    # The order relations are the ones the catalog alone can decide; a timeframe relation waits for
    # the call, so a relation whose operands are not all resolved is left to the public entry.
    for relation in spec.get('relations', ()):
        test = _ORDERED_RELATIONS.get(relation['op'])
        if test is None or not all(operand in resolved for operand in relation['parameters']):
            continue

        operands = [resolved[operand] for operand in relation['parameters']]
        if not test(*operands):
            raise AssertionError(f'{name}.{parameter}: {relation["parameters"]} = {operands} '
                                 f'breaks the declared {relation["op"]}')


def _suggested_record(record):
    suggested = deepcopy(record)
    specs = suggested['parameter_specs']
    wanted = _PARAMETER_SUGGESTIONS.get(record['name'], {})

    for parameter, value in wanted.items():
        _check_suggestion(record['name'], parameter, value, specs)

    resolved = {parameter: spec['default'] for parameter, spec in specs.items() if 'default' in spec}
    resolved.update(wanted)

    for parameter, value in wanted.items():
        _check_suggestion_relations(record['name'], parameter, specs[parameter], resolved)
        specs[parameter]['suggested'] = value

    return suggested


def _described_record(record):
    described = deepcopy(record)

    hints = PARAMETER_DESCRIPTIONS.get(record['name'])
    if hints is None:
        raise AssertionError(f"{record['name']}: the hints table has no entry")

    specs = described['parameter_specs']
    if set(hints) != set(specs):
        raise AssertionError(f"{record['name']}: hints {sorted(set(hints) ^ set(specs))} "
                             f'diverged from the settings')

    for parameter, spec in specs.items():
        if 'description' in spec:
            raise AssertionError(f"{record['name']}.{parameter}: schema v1 already carries a description")

        text = hints[parameter]
        if not isinstance(text, str) or not text.strip() or text != text.strip() or '\n' in text:
            raise AssertionError(f'{record["name"]}.{parameter}: a hint must be one non-blank stripped line')
        spec['description'] = text

    return described


def _get_suggested_catalog():
    global _catalog_with_suggestions

    if _catalog_with_suggestions is None:
        _catalog_with_suggestions = {name: _suggested_record(record)
                                     for name, record in _get_catalog().items()}

    return _catalog_with_suggestions


def _get_described_catalog():
    global _catalog_with_descriptions

    if _catalog_with_descriptions is None:
        _catalog_with_descriptions = {name: _described_record(record)
                                      for name, record in _get_catalog().items()}

    return _catalog_with_descriptions


def _get_described_suggested_catalog():
    global _catalog_with_descriptions_and_suggestions

    if _catalog_with_descriptions_and_suggestions is None:
        _catalog_with_descriptions_and_suggestions = {name: _described_record(record)
                                                      for name, record in _get_suggested_catalog().items()}

    return _catalog_with_descriptions_and_suggestions


_NOT_SET = object()


def metadata(name=_NOT_SET, *, include_descriptions=False, include_suggestions=False):
    """Describe every built-in indicator, or one of them by its exact name.

    The catalog is built on the first call and cached in memory; every answer is an independent
    copy, so a client may change what it received. No indicator pool, quote, calculation,
    configuration or network access is involved. An unknown name raises KeyError and any
    non-string name, `None` included, raises TypeError.

    Pass `include_descriptions=True` to add one static English hint under
    `parameter_specs[<name>]['description']` of every setting, in the full catalog and in a
    single record alike. The key is appended last, so dropping it returns exactly the ordinary
    schema v1 record; calls without the argument never carry hints. A value that is not a bool
    raises TypeError.

    Pass `include_suggestions=True` to add the form start value under
    `parameter_specs[<name>]['suggested']` of the four settings that have one: `RSI.period` is
    `14` and `MACD.period_short`, `period_long` and `period_signal` are `12`, `26` and `9`.
    Every other setting carries no suggestion, and a setting never carries both `default` and
    `suggested`, so a form reads `default` first by key presence and only then falls back to
    `suggested` or to explicit user input. A suggestion is a form hint: it never becomes a call
    default and the calculation, the required arguments and the `when` and `null_means`
    resolution ignore it. The two keywords combine freely.
    """
    if not isinstance(include_descriptions, bool):
        raise TypeError(f'include_descriptions must be a bool, got {type(include_descriptions).__name__}')

    if not isinstance(include_suggestions, bool):
        raise TypeError(f'include_suggestions must be a bool, got {type(include_suggestions).__name__}')

    if include_suggestions:
        catalog = _get_described_suggested_catalog() if include_descriptions else _get_suggested_catalog()
    else:
        catalog = _get_described_catalog() if include_descriptions else _get_catalog()

    if name is _NOT_SET:
        return deepcopy(catalog)

    if not isinstance(name, str):
        raise TypeError(f'Indicator name must be a string, got {type(name).__name__}')

    if name not in catalog:
        raise KeyError(name)

    return deepcopy(catalog[name])
