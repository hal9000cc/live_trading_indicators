"""Synthetic disposable repositories that exercise the context runner end to end.

Everything committed here is explicit bytes generated below, so the repositories
need no private or historical Git objects. The layout mirrors the inputs the
runner inspects (source files, preparation package, bootstrap, corpus and the
six runner code files) with the smallest content that stays meaningful.
"""

import hashlib
import json
from pathlib import Path

from tests.support.git_fixtures import add_commit, create_repo

RUNNER_DIR = Path(__file__).resolve().parent
RUNNER_CODE_FILES = ('context.py', 'run_contexts.py', 'producer_nodes.json',
                     'current_cases.py', 'conftest.py', '__init__.py')
NODE_COUNTS = {'test_acquisition.py': 11, 'test_import.py': 28, 'test_inventory.py': 7,
               'test_offline.py': 4, 'test_processing.py': 32, 'test_schema.py': 58}
SOURCE_LTI = 'src/live_trading_indicators/__init__.py'
SOURCE_CONFIG = 'src/live_trading_indicators/config.py'
SOURCE_PREPARE = 'tools/testdata/prepare.py'


def synthetic_nodes():
    """Return the deterministic 140 node IDs the synthetic corpus collects."""
    nodes = []
    for name, count in sorted(NODE_COUNTS.items()):
        for index in range(count):
            nodes.append(f'tests/testdata/{name}::test_node_{index:03d}')
    assert len(nodes) == len(set(nodes)) == 140
    return nodes


def _source_files(version):
    marker = f'fixture-source-{version}'
    return {
        SOURCE_LTI: f'''"""Synthetic fixture package; only import identity matters here."""

MARKER = '{marker}'
''',
        SOURCE_CONFIG: f'''"""Synthetic fixture configuration module."""

def get_home_folder():
    return '/fixture-unused-home'
''',
    }


def _testdata_files():
    files = {}
    for name, count in sorted(NODE_COUNTS.items()):
        body = '\n'.join(f'def test_node_{index:03d}():\n'
                         "    assert live_trading_indicators.MARKER and PREPARE_PIN == '0' * 40"
                         for index in range(count))
        header = ('"""Synthetic corpus nodes for a disposable fixture; trivially true checks."""')
        files['tests/testdata/' + name] = f'''{header}
import live_trading_indicators
import live_trading_indicators.config
from tools.testdata.prepare import PINNED_PROCESSING_COMMIT as PREPARE_PIN

{body}
'''
    return files


def _bootstrap_files():
    return {
        'pytest.ini': '[pytest]\nminversion = 7.0\n',
        'tools/__init__.py': '',
        'tools/testdata/__init__.py': '"""Synthetic preparation package (import identity only)."""\n',
        SOURCE_PREPARE: '''"""Synthetic preparation module pinned to a non-existent commit on purpose."""

PINNED_PROCESSING_COMMIT = '0' * 40
''',
        'tests/support/__init__.py': '',
        'tests/support/network.py': '''class NetworkGuard:
    def install(self):
        pass

    def restore(self):
        pass
''',
        'tests/support/environment.py': '''class TestEnvironment:
    def close(self):
        pass
''',
        'tests/conftest.py': '''"""Fixture bootstrap mirroring the accepted root layout."""
from support.environment import TestEnvironment
from support.network import NetworkGuard

_network = NetworkGuard()
_environment = TestEnvironment()
''',
    }


def _runtime_current_cases():
    return '''"""Synthetic runtime probe payload executed in the second context."""
import live_trading_indicators
import live_trading_indicators.config
import tools.testdata.prepare


def test_runtime_package_marker():
    assert live_trading_indicators.MARKER.startswith('fixture-source-')


def test_runtime_configuration_module():
    assert live_trading_indicators.config.get_home_folder() == '/fixture-unused-home'


def test_runtime_preparation_module():
    assert tools.testdata.prepare.PINNED_PROCESSING_COMMIT == '0' * 40
'''


def runner_files(producer_nodes_json):
    """The six runner code files as committed by this checkout plus the synthetic baseline."""
    files = {f'tests/source_contexts/{name}': (RUNNER_DIR / name).read_bytes()
             for name in ('context.py', 'run_contexts.py')}
    files['tests/source_contexts/producer_nodes.json'] = producer_nodes_json
    files['tests/source_contexts/current_cases.py'] = _runtime_current_cases()
    files['tests/source_contexts/conftest.py'] = (RUNNER_DIR / 'conftest.py').read_bytes()
    files['tests/source_contexts/__init__.py'] = ''
    return files


def build_fixture_repo(path):
    """Create a self-contained runner repository from explicit bytes; return input identities.

    The first commit serves simultaneously as the producer, processing and legacy
    pin; the second commit changes only ``src`` so the runtime context is foreign.
    """
    nodes = synthetic_nodes()
    baseline = (json.dumps(nodes, indent=2) + '\n').encode()
    files = {}
    files.update(_source_files('v1'))
    files.update(_testdata_files())
    files.update(_bootstrap_files())
    files.update(runner_files(baseline))
    pins = create_repo(path, files, message='synthetic fixture baseline')
    runtime = add_commit(path, _source_files('v2'), message='synthetic fixture source change')
    return {'pins': {'producer': pins, 'processing': pins, 'legacy': pins}, 'runtime': runtime,
            'nodes': nodes, 'baseline_sha256': hashlib.sha256(baseline).hexdigest()}
