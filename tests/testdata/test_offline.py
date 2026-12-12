import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from tools.testdata.schema import validate_corpus
from .helpers import digest

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / 'tests/data/reference'

# Runs before any project/test/tool import in the fresh interpreter.
GUARD = r'''
import os
import sys
from pathlib import Path
forbidden = str(Path.home() / '.lti')
def check(path):
    if isinstance(path, (str, bytes, os.PathLike)):
        value = os.path.abspath(os.fsdecode(path))
        if value == forbidden or value.startswith(forbidden + os.sep):
            raise AssertionError('user cache access: ' + value)
def audit(event, args):
    if event in ('socket.__new__', 'socket.connect', 'socket.getaddrinfo', 'socket.bind'):
        raise AssertionError('network during import/collection: ' + event)
    if event == 'open' or event.startswith(('os.', 'pathlib.')):
        for arg in args:
            check(arg)
sys.addaudithook(audit)
for name in ('stat', 'lstat', 'access'):
    original = getattr(os, name)
    def wrapped(path, *args, _original=original, **kwargs):
        check(path)
        return _original(path, *args, **kwargs)
    setattr(os, name, wrapped)
'''


def child_environment():
    env = dict(os.environ)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PYTHONPATH'] = os.pathsep.join(str(p) for p in sys.path if p)
    return env


def test_import_tools_is_inert_in_fresh_process():
    code = GUARD + '''
import tools.testdata.inventory
import tools.testdata.legacy
import tools.testdata.prepare
import tools.testdata.schema
assert 'live_trading_indicators' not in sys.modules
print('inert import verified')
'''
    result = subprocess.run([sys.executable, '-B', '-c', code], env=child_environment(),
                            cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'inert import verified' in result.stdout


def test_collection_is_offline_before_root_conftest(tmp_path):
    guard = tmp_path / 'guard'
    guard.mkdir()
    (guard / 'sitecustomize.py').write_text(GUARD)
    env = child_environment()
    env['PYTHONPATH'] = str(guard) + os.pathsep + env['PYTHONPATH']
    result = subprocess.run([sys.executable, '-B', '-m', 'pytest', 'tests/testdata',
                             '--collect-only', '-q'], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'tests collected' in result.stdout
    assert 'Error in sitecustomize' not in result.stderr


@pytest.mark.parametrize('reference', [REFERENCE, REFERENCE / 'current-processing'],
                         ids=['legacy', 'current-processing'])
def test_versioned_corpus_validates_offline_and_is_not_mutated(reference):
    before = {str(p.relative_to(reference)): (digest(p), p.stat().st_mtime_ns)
              for p in reference.rglob('*') if p.is_file()}
    report = json.loads((reference / 'preparation-report.json').read_text())
    result = validate_corpus(reference / 'manifest.json')
    assert result == {'datasets': report['verified_input_datasets'], 'cases': report['verified_complete_pairs']}
    assert report['verified_expected'] == report['archive_expected'] == 362
    assert report['archive_files'] == report['archive_expected'] + report['archive_zip']
    assert report['complete'] is (result['cases'] == report['archive_expected']
                                  and not report['unresolved'])
    assert report['blocking_incomplete_pairs'] is bool(report['unresolved'])
    assert result['cases'] + report['unresolved_count'] == report['archive_expected']
    assert len(report['unresolved']) == report['unresolved_count']
    manifest = json.loads((reference / 'manifest.json').read_text())
    covered = {c['legacy_filename'] for c in manifest['cases']}
    unresolved = {u['legacy_filename'] for u in report['unresolved']}
    expected_names = {e['legacy_filename'] for e in report['expected_files']}
    assert not covered & unresolved and covered | unresolved == expected_names
    assert len(expected_names) == 362
    assert len({name.split('-')[0] for name in expected_names}) == report['families'] == 25
    expected_paths = {p.relative_to(reference).as_posix()
                      for p in (reference / 'expected').rglob('*.npz') if p.parent.name == 'expected'}
    assert expected_paths == {e['expected_path'] for e in report['expected_files']}
    for entry in report['expected_files']:
        path = reference / entry['expected_path']
        assert digest(path) == entry['expected_sha256']
        with np.load(path, allow_pickle=False) as saved:
            assert set(saved.files) == {o['name'] for o in entry['outputs']}
            for output in entry['outputs']:
                data = saved[output['name']]
                assert data.shape == (entry['rows'],) and data.dtype == np.dtype(output['dtype'])
                if output['kind'] == 'nullable_bool':
                    assert np.all(np.isnan(data) | (data == 0) | (data == 1))
                elif output['kind'] == 'category':
                    assert np.all(np.isin(data, [-1, 0, 1]))
    assert before == {str(p.relative_to(reference)): (digest(p), p.stat().st_mtime_ns)
                      for p in reference.rglob('*') if p.is_file()}
