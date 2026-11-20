"""Block obsolete reference runtimes before collecting indicator modules."""
import importlib
from importlib.abc import MetaPathFinder
import sys

import pytest

FORBIDDEN = {'stock_indicators', 'pythonnet', 'clr', 'clr_loader', 'System'}


class _NoExternalReference(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in FORBIDDEN:
            raise ImportError(f'TASK-003 forbids reference runtime: {fullname}')


_blocker = _NoExternalReference()
assert not FORBIDDEN.intersection(sys.modules), 'Reference runtime imported before collection'
sys.meta_path.insert(0, _blocker)


def pytest_unconfigure(config):
    if _blocker in sys.meta_path:
        sys.meta_path.remove(_blocker)


@pytest.fixture
def reference():
    # Lazy import deliberately keeps the complete matrix collectible before the
    # independently owned helper is integrated. Missing helper is a test error.
    return importlib.import_module('support.reference')
