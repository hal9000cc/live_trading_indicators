"""Mandatory frozen archive cases, through the shared strict public-API runner."""
from pathlib import Path

import pytest

import live_trading_indicators as lti
from indicators import archive_partition as archive


@pytest.mark.parametrize('case_id', [case['id'] for case in archive.MANDATORY_CASES])
def test_archive_case(reference, case_id):
    archive.run_archive_case(reference, case_id)


def test_complete_default_matrix():
    assert len(archive.CASES) == 362
    assert len(archive.MANIFEST_DATA['datasets']) == 174
    assert len({c['indicator'] for c in archive.CASES}) == 25
    assert len({c['id'] for c in archive.CASES}) == len(archive.CASES)
    assert {c['dataset_id'] for c in archive.CASES} == {d['id'] for d in archive.MANIFEST_DATA['datasets']}


def test_actual_source_is_this_checkout():
    assert Path(lti.__file__).resolve() == archive.ROOT / 'src/live_trading_indicators/__init__.py'


@pytest.mark.parametrize('module', ['stock_indicators', 'pythonnet', 'clr', 'clr_loader', 'System'])
def test_obsolete_runtime_import_is_blocked(module):
    import importlib
    with pytest.raises(ImportError, match='TASK-003 forbids reference runtime'):
        importlib.import_module(module)
