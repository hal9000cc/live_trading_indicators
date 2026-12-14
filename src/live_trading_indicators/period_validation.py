"""The shared lower bound for the bar-count windows the indicator modules declare.

A built-in indicator marks its strictly positive windows in POSITIVE_WINDOW_SETTINGS; the name alone never
decides: the same word carries a different meaning across entries, and only the module knows which
of its settings count bars. A pool checks exactly the declared names among the keyword arguments a
public call supplied, before the cache, the quotes and any nested calculation are reached, and the
value keeps its original type on every accepted call.
"""

import numpy as np

from .exceptions import LTIExceptionBadParameterValue

# A window that counts bars has to cover at least one bar.
POSITIVE_WINDOW_BOUND = 1


def is_bar_count(value):
    # The same domain the published bounds describe: Python integers and NumPy signed and
    # unsigned integers. Booleans follow the integer rule; nothing else is converted.
    return (isinstance(value, int)
            or isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'))


def check_positive_window(name, value):
    # None is not a bar count: an entry that documents None as "no smoothing" stays untouched.
    if is_bar_count(value) and value < POSITIVE_WINDOW_BOUND:
        raise LTIExceptionBadParameterValue(
            f'{name} must be an integer of at least {POSITIVE_WINDOW_BOUND}')


def check_declared_windows(indicator_module, indicator_kwargs):
    # A custom module can inherit this attribute through `from ...MA import *` or define its
    # own namesake. Only the selected built-in module owns the built-in parameter policy.
    if getattr(indicator_module, '__package__', None) != f'{__package__}.indicators_set':
        return

    # The pool protocol always carries the client settings as keyword arguments, so an omitted
    # setting keeps its signature default and no declared name is silently invented here.
    for name in getattr(indicator_module, 'POSITIVE_WINDOW_SETTINGS', ()):
        if name in indicator_kwargs:
            check_positive_window(name, indicator_kwargs[name])
