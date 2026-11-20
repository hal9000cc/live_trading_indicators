"""Small real E2E profile before expanding the archive matrix."""
from dataclasses import replace
from types import MappingProxyType

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from support.reference import load_case, assert_case

RSI_CASE = 'legacy-5b4ed1ebd56b93b7-2ac29e85aabd'


def calculate_rsi(case):
    frame = pd.DataFrame({k: v.copy() for k, v in case.inputs.items()})
    frame['time'] = pd.to_datetime(frame.time, unit=case.dataset['time_unit'])
    pool = lti.Indicators(frame, symbol=case.dataset['symbol'])
    return pool.RSI(**case.metadata['parameters'])


def test_rsi_archive():
    case = load_case(RSI_CASE)
    assert_case(calculate_rsi(case), case)


def test_rsi_expected_mutation_is_diagnosed():
    case = load_case(RSI_CASE)
    actual = calculate_rsi(case)
    expected = {name: value.copy() for name, value in case.expected.items()}
    index = int(np.flatnonzero(np.isfinite(expected['rsi']))[-1])
    expected['rsi'][index] += 1.0
    changed = replace(case, expected=MappingProxyType(expected))
    with pytest.raises(AssertionError) as caught:
        assert_case(actual, changed)
    message = str(caught.value)
    for detail in (RSI_CASE, 'field=rsi', f'index={index}', 'time=', 'actual=', 'expected=', 'max_delta=1.0'):
        assert detail in message, message
    print(message)
    assert_case(actual, case)
