"""Independent TASK-029 attribute lookup protocol checks written from the approved contract only.

Contract: docs/tasks/external-review-nov21.md, approved section «TASK-029. Протокол поиска
атрибутов Indicators» (canonical TASK-029.json, SHA-256
37a32e48754d6691fbc859024784c6f1cb9889faa0d7e93555278f8178dac414), base
e83981a5f6208202acf0b1045f9f20247c8ecbc6.  Every expectation below is a literal reading of that
specification; nothing here was derived by reading how production resolves an attribute.

Locked expectations:

* `ind.RSII` (a typo of a real indicator name) raises ONE exception that is catchable BOTH as
  `AttributeError` and as `LTIExceptionIndicatorNotFound`, and it keeps `indicator_name`.
* `ind.get_indicator('RSII')` keeps the domain error `LTIExceptionIndicatorNotFound`.
* `ind.RSI` and `ind.get_indicator('RSI')` hand out a working proxy: calling it computes a real
  series.  `hasattr` is True for the known name and False for the typo, and `getattr` with a
  unique default object returns exactly that object.
* A regular lookup of a missing Python service method (`__deepcopy__`, `__copy__`,
  `__setstate__`) ends with `AttributeError` WITHOUT trying to import an indicator of that name.
  Attempts are observed by a private `sys.meta_path` recorder whose sensitivity is proven by
  test_import_recorder_observes_a_real_indicator_import, so the negative checks cannot pass by
  accident.  `copy.deepcopy` and `copy.copy` perform exactly that lookup; a controlled object
  whose state is trivially copyable is used, because copying an open SQLite connection is
  explicitly not an acceptance criterion.
* When an indicator FILE exists but its own import fails, the original `ModuleNotFoundError`
  reaches the caller with its original type and with `name` equal to the missing dependency, for
  the custom package and for the built-in package alike, and it stays visible through `hasattr`,
  `getattr(..., default)` and `get_indicator`.  A dependency whose last dotted segment equals the
  indicator name must not be mistaken for "the indicator module is absent".
* A built-in indicator is still found when the same-named custom indicator is missing, including
  the case where the whole custom package is missing, and a present custom module still wins over
  the built-in module of the same name.

Out of scope on purpose: the `Indicators` constructor arguments `time_begin`, `time_end` and
`with_incomplete_bar` and the offline column validation belong to TASK-028, which is not accepted
yet, so only a plain correct DataFrame without constructor date arguments is used here.

On the base commit the attribute protocol is not implemented yet.  The RED set is the dual catch,
`hasattr` for the typo, the identical default, the service-method lookup (both copy paths, on the
controlled object and on a real pool) and the custom-side inner-import error (including the
equal-leaf case).  The shared happy path, the domain error of `get_indicator`, the built-in
inner-import re-raise and the custom/built-in precedence stay GREEN.  That split is recorded in
TASK-029-independent-tests-20261122.
"""
import copy
import importlib
import sys

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIException, LTIExceptionIndicatorNotFound
from live_trading_indicators.indicators_set import IndicatorsMode

UNKNOWN = 'RSII'                                  # the typo named by the contract
KNOWN = 'RSI'                                     # a real built-in indicator
BARS = 48

PROBE = 'Lti029Probe'                             # unique prefix of every probe module
CUSTOM_PACKAGE = 'lti029_custom_pkg'              # temp real custom indicator package
SHADOW_PACKAGE = 'lti029_shadow_pkg'              # custom module shadowing a built-in name
DEPENDENCY_PACKAGE = 'lti029_dep_pkg'             # package that exists, submodules do not
MISSING_TOP_DEPENDENCY = 'lti029_absent_dep'      # never created anywhere
MISSING_SUB_DEPENDENCY = f'{DEPENDENCY_PACKAGE}.absent_sub'

CUSTOM_PREFIX = f'{CUSTOM_PACKAGE}.'              # the documented custom_indicators form
SERVICE_METHODS = ('__deepcopy__', '__copy__', '__setstate__')

# A real, self-contained indicator module.  The expected field is the literal close*3+7 written
# here by the test, never a value read back out of production code.
PROBE_OK_MODULE = '''"""TASK-029 probe indicator: probe = close * 3 + 7."""
from live_trading_indicators import IndicatorData


def get_indicator_out(indicators, symbol, timeframe, out_for_grow):
    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    return IndicatorData({
        'indicators': indicators, 'parameters': {}, 'name': 'lti029probe',
        'symbol': symbol, 'timeframe': timeframe, 'time': ohlcv.time,
        'probe': ohlcv.close * 3.0 + 7.0, 'allowed_nan': False,
    })
'''


def frame(rows=BARS, rising=True):
    """Deterministic valid OHLCV with strictly monotonic closes.

    A strictly increasing close series fixes RSI at exactly 100.0 on every row after warmup by
    the contract math itself: every difference is a gain, the loss average is exactly 0 and
    gain/(gain+loss) is exactly 1.0 for any smoothing window.  No production constant is needed.
    """
    i = np.arange(rows)
    opening = (100.0 + i) if rising else (500.0 - i)
    closing = opening + (0.5 if rising else -0.5)
    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + i * np.timedelta64(1, 'h'),
        'open': opening,
        'high': np.maximum(opening, closing) + 1.0,
        'low': np.minimum(opening, closing) - 1.0,
        'close': closing,
        'volume': 10.0 + i % 7,
    })


class ImportAttemptRecorder:
    """Records every import the interpreter attempts; never blocks, caches or answers a lookup."""

    def __init__(self):
        self.attempts = []

    def find_spec(self, fullname, path=None, target=None):
        self.attempts.append(fullname)
        return None

    def attempts_for(self, leaf):
        """Attempts whose final dotted segment is `leaf`, e.g. `__deepcopy__`."""
        return [name for name in self.attempts if name.rsplit('.', 1)[-1] == leaf]


class ControlledPool(lti.Indicators):
    """Production attribute lookup over a state `copy` can duplicate without any database.

    Only `__init__` is replaced: `__getattr__` and `get_indicator` are the inherited production
    code, and the object owns no SQLite connection, which the contract accepts as sufficient.
    """

    def __init__(self, custom_indicators=None):
        self.config = {}
        self.indicators = {}
        self.cache = {}
        self._live_days = {}
        self.indicators_mode = IndicatorsMode.offline
        self.custom_indicators = custom_indicators
        self.source_data = None
        self.offline_timeframe = None
        self.offline_symbol = None
        self.time_begin = None
        self.time_end = None
        self.datasource_id = None
        self.datasource_name = None


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


# ------------------------------------------------- shared oracles (also reused by scratch mutations)

def assert_dual_catch(obj, name=UNKNOWN):
    """Spec §1: one exception, catchable as AttributeError AND as the domain error."""
    with pytest.raises(AttributeError) as attribute_error:
        getattr(obj, name)
    caught = attribute_error.value
    assert isinstance(caught, LTIExceptionIndicatorNotFound), \
        f'{type(caught).__name__}: the typo must also stay a domain error'
    assert caught.indicator_name == name, f'indicator_name={caught.indicator_name!r}'

    with pytest.raises(LTIExceptionIndicatorNotFound) as domain_error:
        getattr(obj, name)
    assert isinstance(domain_error.value, LTIException), 'domain errors stay LTI exceptions'
    assert domain_error.value.indicator_name == name


def assert_domain_error(obj, name=UNKNOWN):
    """Spec §1: an explicit request by name keeps the domain error and the requested name."""
    with pytest.raises(LTIExceptionIndicatorNotFound) as caught:
        obj.get_indicator(name)
    assert isinstance(caught.value, LTIException)
    assert not isinstance(caught.value, ModuleNotFoundError), \
        'a missing indicator is reported as a domain error, not as a raw import failure'
    assert caught.value.indicator_name == name


def assert_hasattr(obj, name, expected):
    assert hasattr(obj, name) is expected, f'hasattr({name}) must be {expected}'


def assert_getattr_returns_the_same_default(obj, name=UNKNOWN):
    default = object()
    assert getattr(obj, name, default) is default, 'the caller default object must be returned'


def assert_service_lookup_needs_no_import(obj, recorder, leaves=SERVICE_METHODS):
    """Spec §2: a missing service method is a plain AttributeError, with no import attempted."""
    for leaf in leaves:
        assert hasattr(obj, leaf) is False, f'hasattr({leaf}) must be False'
        assert getattr(obj, leaf, None) is None, f'getattr({leaf}, None) must be None'
        assert recorder.attempts_for(leaf) == [], f'{leaf} was looked up as an indicator'


def assert_copy_uses_service_lookup(obj, recorder, copier=copy.deepcopy):
    """`copy` performs exactly that service-method lookup on the same object."""
    copied = copier(obj)
    assert copied is not obj
    assert type(copied) is type(obj)
    for leaf in SERVICE_METHODS:
        assert recorder.attempts_for(leaf) == [], \
            f'{copier.__name__} imported {leaf} as an indicator'


def assert_copy_does_not_leak_domain_error(obj, recorder, copier=copy.deepcopy):
    """Copying a live pool may fail for its own reasons; leaking the indicator error may not."""
    try:
        copier(obj)
    except LTIExceptionIndicatorNotFound as error:
        pytest.fail(f'{copier.__name__} leaked {type(error).__name__}'
                    f'({error.indicator_name!r}) from the service-method lookup')
    except Exception:
        pass  # copyability of a loaded data source is outside the TASK-029 criteria
    for leaf in SERVICE_METHODS:
        assert recorder.attempts_for(leaf) == [], \
            f'{copier.__name__} imported {leaf} as an indicator'


def assert_original_dependency_error(access, dependency_name):
    """Spec §3: an existing indicator file reports its own dependency, with the original type."""
    with pytest.raises(ModuleNotFoundError) as caught:
        access()
    error = caught.value
    assert error.name == dependency_name, f'name={error.name!r} instead of {dependency_name!r}'
    assert not isinstance(error, LTIExceptionIndicatorNotFound), \
        'an inner dependency failure must not be reported as "indicator not found"'
    assert not isinstance(error, LTIException), 'the original ModuleNotFoundError must survive'
    assert not isinstance(error, AttributeError), 'an inner failure is not a missing attribute'


def assert_inner_error_visible_everywhere(obj, name, dependency_name):
    """hasattr, getattr with a default and get_indicator must all let the original error through."""
    assert_original_dependency_error(lambda: hasattr(obj, name), dependency_name)
    assert_original_dependency_error(lambda: getattr(obj, name, object()), dependency_name)
    assert_original_dependency_error(lambda: obj.get_indicator(name), dependency_name)


def assert_warmup_then_constant(values, expected_value, warmup_bound):
    """Independent RSI property: a NaN warmup block, then the value the contract math forces."""
    values = np.asarray(values, dtype=np.float64)
    finite = np.flatnonzero(~np.isnan(values))
    assert finite.size, 'no finite row at all: the series was never computed'
    assert finite[0] <= warmup_bound, f'warmup longer than {warmup_bound} rows'
    assert np.all(finite == np.arange(finite[0], values.size)), 'NaN rows are not a warmup block'
    assert np.all(values[finite] == expected_value), 'constant region differs from the contract math'


def assert_known_series_works(pool, rows=BARS):
    """Spec §1 for the known name: both spellings hand out a proxy that computes a real series."""
    via_attribute = pool.RSI(period=14)
    via_get_indicator = pool.get_indicator(KNOWN)(period=14)
    assert len(via_attribute) == rows
    assert 'rsi' in via_attribute.data_keys()
    values = np.asarray(via_attribute.rsi, dtype=np.float64)
    assert values.shape == (rows,)
    assert np.all(np.isnan(values) | ((values >= 0.0) & (values <= 100.0)))
    assert_warmup_then_constant(values, 100.0, 2 * 14)
    np.testing.assert_array_equal(np.asarray(via_get_indicator.rsi, dtype=np.float64), values)


# ---------------------------------------------------------------- fixtures

@pytest.fixture
def recorder():
    """Records import attempts for the duration of one test.

    First meta_path entry on purpose: a recorder appended to sys.meta_path would never be asked
    about modules PathFinder resolves, so every negative check below would pass vacuously.  The
    recorder still answers None, so the real finders keep working unchanged.
    """
    probe = ImportAttemptRecorder()
    sys.meta_path.insert(0, probe)
    try:
        yield probe
    finally:
        sys.meta_path.remove(probe)


@pytest.fixture(autouse=True)
def forget_probe_modules():
    """Probe modules are process-global; drop them so one test cannot hide another import."""
    yield
    for name in tuple(sys.modules):
        if PROBE in name or name.startswith('lti029_'):
            sys.modules.pop(name, None)


@pytest.fixture
def pool():
    """Public offline pool: a plain correct DataFrame, no constructor date arguments."""
    return lti.Indicators(frame())


@pytest.fixture
def dependency_package(tmp_path, monkeypatch):
    """A package that exists on disk but has none of the imported submodules."""
    root = tmp_path / 'deps'
    _write(root / DEPENDENCY_PACKAGE / '__init__.py', '"""Present package, no submodules."""\n')
    monkeypatch.syspath_prepend(str(root))
    importlib.invalidate_caches()
    return root


@pytest.fixture
def custom_package(tmp_path, monkeypatch, dependency_package):
    """Real custom indicator package in tmp_path (never in Git), returned as config prefix."""
    root = tmp_path / 'site-packages'
    _write(root / CUSTOM_PACKAGE / '__init__.py', '"""TASK-029 custom indicator package."""\n')
    _write(root / CUSTOM_PACKAGE / f'{PROBE}Ok.py', PROBE_OK_MODULE)
    _write(root / CUSTOM_PACKAGE / f'{PROBE}TopDep.py', f'import {MISSING_TOP_DEPENDENCY}\n')
    _write(root / CUSTOM_PACKAGE / f'{PROBE}SubDep.py', f'import {MISSING_SUB_DEPENDENCY}\n')
    _write(root / CUSTOM_PACKAGE / f'{PROBE}EqualLeaf.py',
           f'import {DEPENDENCY_PACKAGE}.{PROBE}EqualLeaf\n')
    monkeypatch.syspath_prepend(str(root))
    importlib.invalidate_caches()
    return CUSTOM_PREFIX


@pytest.fixture
def custom_pool(custom_package):
    return lti.Indicators(frame(), custom_indicators=custom_package)


@pytest.fixture
def shadow_pool(tmp_path, monkeypatch, dependency_package):
    """Custom package that ships its own module under the built-in name RSI."""
    root = tmp_path / 'shadow-site'
    _write(root / SHADOW_PACKAGE / '__init__.py', '"""TASK-029 shadowing custom package."""\n')
    _write(root / SHADOW_PACKAGE / f'{KNOWN}.py', PROBE_OK_MODULE)
    monkeypatch.syspath_prepend(str(root))
    importlib.invalidate_caches()
    return lti.Indicators(frame(), custom_indicators=f'{SHADOW_PACKAGE}.')


@pytest.fixture
def builtin_probe_pool(tmp_path, monkeypatch, dependency_package):
    """Existing files behind the built-in lookup path, without touching the checkout.

    The built-in branch resolves `.NAME` against `indicators_set.__path__`; a second search
    directory in tmp_path keeps that branch real (a genuine file import through the built-in code
    path) while the repository stays byte-identical.
    """
    directory = tmp_path / 'builtin_probes'
    _write(directory / f'{PROBE}BuiltinOk.py', PROBE_OK_MODULE)
    _write(directory / f'{PROBE}BuiltinBroken.py', f'import {MISSING_TOP_DEPENDENCY}\n')
    _write(directory / f'{PROBE}BuiltinEqualLeaf.py',
           f'import {DEPENDENCY_PACKAGE}.{PROBE}BuiltinEqualLeaf\n')
    package = importlib.import_module('live_trading_indicators.indicators_set')
    monkeypatch.setattr(package, '__path__', [*list(package.__path__), str(directory)])
    importlib.invalidate_caches()
    return lti.Indicators(frame())


@pytest.fixture
def controlled_pool(custom_package):
    return ControlledPool(custom_indicators=custom_package)


# ---------------------------------------------------------------- A: ordinary attributes (spec §1)

def test_known_indicator_attribute_proxies_a_working_series(pool):
    assert_known_series_works(pool)


def test_hasattr_known_indicator_is_true(pool):
    assert_hasattr(pool, KNOWN, True)


def test_hasattr_typo_is_false(pool):
    assert_hasattr(pool, UNKNOWN, False)


def test_getattr_typo_returns_the_callers_own_default_object(pool):
    assert_getattr_returns_the_same_default(pool)


def test_typo_attribute_is_caught_as_attribute_error(pool):
    with pytest.raises(AttributeError):
        pool.RSII


def test_typo_attribute_is_caught_as_domain_error(pool):
    with pytest.raises(LTIExceptionIndicatorNotFound) as caught:
        pool.RSII
    assert caught.value.indicator_name == UNKNOWN


def test_typo_attribute_is_one_exception_of_both_classes(pool):
    assert_dual_catch(pool)


def test_explicit_get_indicator_typo_keeps_domain_error(pool):
    assert_domain_error(pool)


def test_typo_lookup_stays_the_same_on_repeats(pool):
    with pytest.raises(Exception) as first_error:
        pool.RSII
    with pytest.raises(Exception) as second_error:
        pool.RSII
    first, second = first_error.value, second_error.value
    assert isinstance(first, LTIExceptionIndicatorNotFound), type(first).__name__
    assert type(first) is type(second), 'repeated lookups must not change the error class'
    assert first.indicator_name == second.indicator_name == UNKNOWN


# ---------------------------------------------------------------- B: Python service lookup (spec §2)

def test_import_recorder_observes_a_real_indicator_import(builtin_probe_pool, recorder):
    """Positive control of the recorder: without it every negative check below is vacuous."""
    leaf = f'{PROBE}BuiltinOk'
    assert recorder.attempts_for(leaf) == []
    builtin_probe_pool.get_indicator(leaf)
    assert f'live_trading_indicators.indicators_set.{leaf}' in recorder.attempts


def test_missing_service_methods_are_plain_attribute_errors(pool, recorder):
    assert_service_lookup_needs_no_import(pool, recorder)


def test_deepcopy_controlled_object_never_imports_the_service_method(controlled_pool, recorder):
    assert_copy_uses_service_lookup(controlled_pool, recorder, copy.deepcopy)


def test_copy_controlled_object_never_imports_the_service_method(controlled_pool, recorder):
    assert_copy_uses_service_lookup(controlled_pool, recorder, copy.copy)


def test_deepcopy_controlled_object_still_resolves_indicators(controlled_pool):
    """The copy must keep working lookups: the custom prefix still falls back to built-ins."""
    copied = copy.deepcopy(controlled_pool)
    assert copied.custom_indicators == CUSTOM_PREFIX
    assert_hasattr(copied, KNOWN, True)
    assert_hasattr(copied, UNKNOWN, False)


def test_deepcopy_offline_pool_does_not_leak_the_domain_error(pool, recorder):
    assert_copy_does_not_leak_domain_error(pool, recorder, copy.deepcopy)


# ---------------------------------------------------------------- C: module load errors (spec §3)

def test_custom_indicator_loads_and_computes_its_own_series(custom_pool):
    out = getattr(custom_pool, f'{PROBE}Ok')()
    assert 'probe' in out.data_keys()
    closes = frame().close.to_numpy(dtype=np.float64)
    np.testing.assert_array_equal(np.asarray(out.probe, dtype=np.float64), closes * 3.0 + 7.0)
    np.testing.assert_array_equal(np.asarray(out.time),
                                  frame().time.to_numpy(dtype='datetime64[ms]'))
    assert out.probe.dtype == np.dtype('float64')


def test_custom_module_still_shadows_the_builtin_of_the_same_name(shadow_pool):
    out = shadow_pool.RSI()
    assert 'probe' in out.data_keys(), 'the custom module of the same name must win'
    assert 'rsi' not in out.data_keys(), 'the built-in RSI must not answer for a present custom module'
    np.testing.assert_array_equal(np.asarray(out.probe, dtype=np.float64),
                                  frame().close.to_numpy(dtype=np.float64) * 3.0 + 7.0)


def test_builtin_is_found_when_same_named_custom_module_is_missing(custom_pool):
    assert_known_series_works(custom_pool)


def test_builtin_is_found_when_the_custom_package_is_missing():
    pool = lti.Indicators(frame(), custom_indicators='lti029_absent_pkg.')
    assert_known_series_works(pool)


def test_absent_module_under_a_custom_prefix_is_a_domain_error(custom_pool):
    assert_domain_error(custom_pool, f'{PROBE}Absent')


def test_custom_module_with_missing_top_dependency_reports_that_dependency(custom_pool):
    assert_original_dependency_error(lambda: custom_pool.get_indicator(f'{PROBE}TopDep'),
                                     MISSING_TOP_DEPENDENCY)


def test_custom_inner_error_is_visible_through_hasattr_and_default(custom_pool):
    assert_inner_error_visible_everywhere(custom_pool, f'{PROBE}TopDep', MISSING_TOP_DEPENDENCY)


def test_custom_module_with_missing_submodule_reports_the_full_dotted_name(custom_pool):
    assert_original_dependency_error(lambda: custom_pool.get_indicator(f'{PROBE}SubDep'),
                                     MISSING_SUB_DEPENDENCY)


def test_custom_dependency_sharing_the_indicator_name_is_not_reported_as_missing(custom_pool):
    name = f'{PROBE}EqualLeaf'
    assert_original_dependency_error(lambda: custom_pool.get_indicator(name),
                                     f'{DEPENDENCY_PACKAGE}.{name}')


def test_builtin_probe_module_loads_through_the_builtin_path(builtin_probe_pool):
    out = getattr(builtin_probe_pool, f'{PROBE}BuiltinOk')()
    np.testing.assert_array_equal(np.asarray(out.probe, dtype=np.float64),
                                  frame().close.to_numpy(dtype=np.float64) * 3.0 + 7.0)


def test_builtin_module_with_inner_error_keeps_the_original_error(builtin_probe_pool):
    assert_inner_error_visible_everywhere(builtin_probe_pool, f'{PROBE}BuiltinBroken',
                                          MISSING_TOP_DEPENDENCY)


def test_builtin_dependency_sharing_the_indicator_name_is_not_reported_as_missing(
        builtin_probe_pool):
    name = f'{PROBE}BuiltinEqualLeaf'
    assert_original_dependency_error(lambda: builtin_probe_pool.get_indicator(name),
                                     f'{DEPENDENCY_PACKAGE}.{name}')


def test_builtin_absent_module_is_a_domain_error_with_the_requested_name(builtin_probe_pool):
    assert_domain_error(builtin_probe_pool, f'{PROBE}BuiltinAbsent')
