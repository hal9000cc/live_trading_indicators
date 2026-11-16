"""Independent examples of the agreed JUnit wire format (no exchange access)."""

import importlib
from pathlib import Path
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from tools.testing.check_network_report import NetworkReportError, validate_report


SOURCES = ('binance_spot', 'binance_usdm', 'binance_coinm', 'ccxt_binance',
           'ccxt_binanceusdm', 'ccxt_binancecoinm', 'ccxt_bybit', 'ccxt_bitget')
SHA = 'a' * 40
OTHER_SHA = 'b' * 40


def report(root_tag='testsuites'):
    root = ET.Element(root_tag)
    suite = ET.SubElement(root, 'testsuite') if root_tag == 'testsuites' else root
    # Counters intentionally lie: only actual testcase outcomes are evidence.
    suite.attrib.update(tests='999', failures='888', errors='777', skipped='666')
    for source in SOURCES:
        case = ET.SubElement(suite, 'testcase', name='opaque_case',
                             classname='tests.network.test_smoke',
                             file='tests/network/test_smoke.py')
        props = ET.SubElement(case, 'properties')
        ET.SubElement(props, 'property', name='lti_source', value=source)
        ET.SubElement(props, 'property', name='lti_commit', value=SHA)
    return root


def serialize(root):
    return ET.tostring(root, encoding='unicode')


def cases(root):
    return list(root.iter('testcase'))


def prop(case, name):
    return next(p for p in case.find('properties') if p.get('name') == name)


@pytest.mark.parametrize('root_tag', ['testsuite', 'testsuites'])
@pytest.mark.parametrize('as_bytes', [False, True])
def test_all_eight_successes(root_tag, as_bytes):
    xml = serialize(report(root_tag))
    assert validate_report(xml.encode() if as_bytes else xml, SHA) == dict.fromkeys(SOURCES, 1)


@pytest.mark.parametrize('remove', ['file', 'classname'])
def test_either_network_origin_is_sufficient(remove):
    root = report()
    for case in cases(root):
        del case.attrib[remove]
    assert validate_report(serialize(root), SHA) == dict.fromkeys(SOURCES, 1)


def test_success_counts_use_cases_not_names_or_counters():
    root = report()
    suite = root.find('testsuite')
    suite.append(ET.fromstring(ET.tostring(cases(root)[0])))
    expected = dict.fromkeys(SOURCES, 1)
    expected[SOURCES[0]] = 2
    assert validate_report(serialize(root), SHA) == expected


@pytest.mark.parametrize('source', SOURCES)
def test_every_source_is_mandatory(source):
    root = report()
    case = next(c for c in cases(root) if prop(c, 'lti_source').get('value') == source)
    root.find('testsuite').remove(case)
    with pytest.raises(NetworkReportError):
        validate_report(serialize(root), SHA)


@pytest.mark.parametrize('xml', [
    '', '<', '<testsuites>', '<testsuite><testcase></testsuite>',
    '<report/>', '<testcase/>', '<testsuites/>',
    '<testsuite tests="8" failures="0" errors="0" skipped="0"/>',
    '<testsuites><testsuite tests="8"/></testsuites>',
])
def test_malformed_unknown_root_or_zero_cases(xml):
    with pytest.raises(NetworkReportError):
        validate_report(xml, SHA)


@pytest.mark.parametrize('metadata', ['lti_source', 'lti_commit'])
@pytest.mark.parametrize('change', ['missing', 'empty', 'unknown', 'conflicting_duplicate'])
def test_invalid_case_metadata(metadata, change):
    root = report()
    case = cases(root)[0]
    properties = case.find('properties')
    target = prop(case, metadata)
    if change == 'missing':
        properties.remove(target)
    elif change == 'empty':
        target.set('value', '')
    elif change == 'unknown':
        target.set('value', 'unknown_source' if metadata == 'lti_source' else OTHER_SHA)
    else:
        ET.SubElement(properties, 'property', name=metadata,
                      value=SOURCES[1] if metadata == 'lti_source' else OTHER_SHA)
    with pytest.raises(NetworkReportError):
        validate_report(serialize(root), SHA)


@pytest.mark.parametrize('outcome', ['skipped', 'failure', 'error'])
@pytest.mark.parametrize('extra_success', [False, True])
def test_any_non_success_blocks_even_with_another_success(outcome, extra_success):
    root = report()
    case = cases(root)[0]
    if extra_success:
        root.find('testsuite').append(ET.fromstring(ET.tostring(case)))
    ET.SubElement(case, outcome, message='intentional negative fixture')
    with pytest.raises(NetworkReportError):
        validate_report(serialize(root), SHA)


@pytest.mark.parametrize('metadata', ['lti_source', 'lti_commit'])
def test_suite_metadata_cannot_replace_per_case_properties(metadata):
    root = report()
    suite = root.find('testsuite')
    suite_properties = ET.SubElement(suite, 'properties')
    for case in cases(root):
        target = prop(case, metadata)
        suite_properties.append(ET.fromstring(ET.tostring(target)))
        case.find('properties').remove(target)
    with pytest.raises(NetworkReportError):
        validate_report(serialize(root), SHA)


@pytest.mark.parametrize('attributes', [
    {'classname': 'tests.adapters.test_adapter'},
    {'file': 'tests/adapters/test_adapter.py'},
    {'classname': 'tests.networking.test_smoke'},
    {'file': 'tests/networking/test_smoke.py'},
    {'classname': 'tests.network.test_smoke', 'file': 'tests/adapters/test_smoke.py'},
    {'classname': 'tests.adapters.test_smoke', 'file': 'tests/network/test_smoke.py'},
    {},
])
def test_foreign_case_or_conflicting_origin_is_rejected(attributes):
    root = report()
    case = cases(root)[0]
    case.attrib.clear()
    case.attrib.update(name='binance_spot_network_success', **attributes)
    with pytest.raises(NetworkReportError):
        validate_report(serialize(root), SHA)


def test_extra_foreign_case_is_rejected():
    root = report()
    ET.SubElement(root.find('testsuite'), 'testcase', name='ordinary_offline_case',
                  classname='tests.adapters.test_adapter')
    with pytest.raises(NetworkReportError):
        validate_report(serialize(root), SHA)


def test_test_name_is_not_source_metadata():
    root = report()
    for case, source in zip(cases(root), SOURCES):
        case.set('name', f'test_network[{source}]')
        case.find('properties').remove(prop(case, 'lti_source'))
    with pytest.raises(NetworkReportError):
        validate_report(serialize(root), SHA)


@pytest.mark.parametrize('sha', ['', 'a' * 7, 'z' * 40, OTHER_SHA])
def test_expected_commit_must_match_full_sha(sha):
    with pytest.raises(NetworkReportError):
        validate_report(serialize(report()), sha)


def test_actual_commit_must_be_full_sha():
    root = report()
    prop(cases(root)[0], 'lti_commit').set('value', SHA[:7])
    with pytest.raises(NetworkReportError):
        validate_report(serialize(root), SHA)


@pytest.mark.parametrize('mode, expected_exit', [
    ('valid', 0), ('missing-source', 1), ('malformed', 1), ('missing-file', 1),
    ('missing-argument', 2), ('bad-sha', 2),
])
def test_cli_exit_codes(tmp_path, mode, expected_exit):
    module = importlib.import_module('tools.testing.check_network_report')
    path = tmp_path / 'report.xml'
    root = report()
    if mode == 'missing-source':
        root.find('testsuite').remove(cases(root)[0])
    if mode != 'missing-file':
        path.write_text('<' if mode == 'malformed' else serialize(root))
    command = [sys.executable, module.__file__, str(path)]
    if mode != 'missing-argument':
        command += ['--expected-commit', 'bad' if mode == 'bad-sha' else SHA]
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert result.returncode == expected_exit, result.stdout + result.stderr


def test_import_performs_no_io_or_cli_processing():
    code = '''
import argparse, pathlib, socket, subprocess, sys, xml.etree.ElementTree
from unittest.mock import patch
sys.argv = ['check_network_report.py', '/does-not-exist', '--expected-commit', 'bad']
def forbidden(*args, **kwargs):
    raise AssertionError('I/O during import')
with patch('builtins.open', forbidden), patch.object(pathlib.Path, 'open', forbidden), \\
     patch.object(subprocess, 'run', forbidden), patch.object(socket, 'create_connection', forbidden):
    import tools.testing.check_network_report
'''
    result = subprocess.run([sys.executable, '-c', code], env=os.environ.copy(),
                            cwd=Path(__file__).resolve().parents[2],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ''
    assert result.stderr == ''
