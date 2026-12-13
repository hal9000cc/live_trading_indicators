"""TASK-030 independent regressions for two exception constructors.

These assertions are derived from the approved contract
(docs/tasks/external-review-nov21.md, TASK-030) and its acceptance criteria,
not from the implementation. They cover the public ``Indicators`` API and the
exception classes directly:

* ``LTIExceptionTimeBeginLaterTimeEnd(time_begin, time_end)`` keeps the two
  source objects in the same-named fields, exposes ``e.args ==
  (time_begin, time_end)`` with the original types and order, and its
  ``str(e)`` states in English that the period begins after it ends while
  showing both actual boundaries in the correct order.
* ``LTIExceptionTooLittleData(reason)`` keeps ``reason`` in ``e.reason``,
  sets ``e.args == (reason,)`` and renders exactly
  ``'Too little data: {reason}'`` with the full source text.

Both classes and their catch hierarchy stay intact. Positive controls prove the
public calls really run, so a spurious exception can never pass.
"""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import (
    LTIException,
    LTIExceptionBadParameterValue,
    LTIExceptionTimeBeginLaterTimeEnd,
    LTIExceptionTooLittleData,
)


# --------------------------------------------------------------------------
# Direct constructors: field, args, identity and str contract
# --------------------------------------------------------------------------

@pytest.mark.parametrize('time_begin,time_end', [
    ('2025-01-03', '2025-01-02'),
    (20250103, 20250102),
    (np.datetime64('2025-01-03'), np.datetime64('2025-01-02')),
    (dt.date(2025, 1, 3), dt.date(2025, 1, 2)),
    ('sentinel-begin', 'sentinel-end'),
], ids=['str-date', 'int', 'numpy-datetime64', 'date-object', 'opaque-strings'])
def test_time_begin_later_time_end_keeps_original_objects(time_begin, time_end):
    """Both source objects are stored in the same-named fields, by identity,
    in the original types and order, and reused verbatim as ``e.args``."""
    error = LTIExceptionTimeBeginLaterTimeEnd(time_begin, time_end)

    assert error.time_begin is time_begin
    assert error.time_end is time_end

    assert isinstance(error.time_begin, type(time_begin))
    assert isinstance(error.time_end, type(time_end))

    # The original pair is preserved untouched: same objects, same order.
    assert error.args == (time_begin, time_end)
    assert error.args[0] is time_begin
    assert error.args[1] is time_end


def test_time_begin_later_time_end_str_reports_relation_and_both_bounds():
    """``str(e)`` explicitly tells (in English) that the begin is later than the
    end, shows both actual boundary values, and presents them in the correct
    order (begin before end)."""
    begin, end = np.datetime64('2025-01-03'), np.datetime64('2025-01-02')
    text = str(LTIExceptionTimeBeginLaterTimeEnd(begin, end))

    # Both actual boundaries appear, with the begin positioned before the end.
    assert '2025-01-03' in text, text
    assert '2025-01-02' in text, text
    assert text.index('2025-01-03') < text.index('2025-01-02'), text

    # The relation is stated explicitly, not merely implied by the ordering.
    lowered = text.lower()
    assert any(word in lowered for word in ('later', 'after', 'greater', 'exceed')) \
        or '>' in text, text
    # Both compared quantities are named (begin/start and end/stop).
    assert any(word in lowered for word in ('begin', 'start')), text
    assert any(word in lowered for word in ('end', 'stop')), text


def test_time_begin_later_time_end_catch_hierarchy_unchanged():
    """Class identity and the existing catch hierarchy are preserved."""
    assert issubclass(LTIExceptionTimeBeginLaterTimeEnd, LTIException)
    assert LTIExceptionTimeBeginLaterTimeEnd.__mro__[:3] == (
        LTIExceptionTimeBeginLaterTimeEnd, LTIException, Exception)

    error = LTIExceptionTimeBeginLaterTimeEnd('a', 'b')
    assert type(error) is LTIExceptionTimeBeginLaterTimeEnd

    # Catchable through the existing base class and through its own class.
    try:
        raise error
    except LTIException as caught:
        assert caught is error
    try:
        raise LTIExceptionTimeBeginLaterTimeEnd('a', 'b')
    except LTIExceptionTimeBeginLaterTimeEnd as caught:
        assert caught.args == ('a', 'b')


@pytest.mark.parametrize('reason', [
    'data length 3 < 5',
    'timeframe_low 1d, timeframe 2h',
    "need >= 10; got 3 < {period} 100% done",
    '',
], ids=['period', 'timeframe', 'special-text', 'empty'])
def test_too_little_data_keeps_reason_and_exact_str(reason):
    """The source reason is preserved verbatim in ``e.reason`` and as the only
    ``e.args`` element; ``str(e)`` is exactly ``'Too little data: {reason}'``
    with the complete original text (no truncation or reformatting)."""
    error = LTIExceptionTooLittleData(reason)

    assert error.reason == reason
    assert error.reason is reason

    assert error.args == (reason,)
    assert error.args[0] is reason

    assert str(error) == f'Too little data: {reason}'


def test_too_little_data_catch_hierarchy_unchanged():
    """Class identity and the existing catch hierarchy are preserved."""
    assert issubclass(LTIExceptionTooLittleData, LTIException)
    assert LTIExceptionTooLittleData.__mro__[:3] == (
        LTIExceptionTooLittleData, LTIException, Exception)

    error = LTIExceptionTooLittleData('reason')
    assert type(error) is LTIExceptionTooLittleData

    try:
        raise error
    except LTIException as caught:
        assert caught is error
    try:
        raise LTIExceptionTooLittleData('boom')
    except LTIExceptionTooLittleData as caught:
        assert caught.args == ('boom',)


# --------------------------------------------------------------------------
# Public API: offline three-bar VWMA(period=5) -> TooLittleData
# --------------------------------------------------------------------------

def _offline_bars(close):
    return pd.DataFrame({
        'time': pd.date_range('2022-07-01', periods=len(close), freq='1h'),
        'open': close, 'high': [8.] * len(close), 'low': [0.] * len(close),
        'close': close, 'volume': [1., 2., 3.][:len(close)],
    })


def test_public_vwma_three_bars_raises_too_little_data():
    """VWMA(period=5) over three offline candles raises the exact class with the
    exact reason, args and full message text."""
    pool = lti.Indicators(_offline_bars([2., 4., 6.]))
    with pytest.raises(LTIExceptionTooLittleData) as info:
        pool.VWMA(period=5)

    error = info.value
    assert type(error) is LTIExceptionTooLittleData
    assert error.reason == 'data length 3 < 5'
    assert error.args == ('data length 3 < 5',)
    assert str(error) == 'Too little data: data length 3 < 5'


def test_public_vwma_three_bars_positive_control():
    """Control: the same three-bar pool really computes VWMA when the period
    fits, so the exception above is caused by insufficient data only."""
    result = lti.Indicators(_offline_bars([2., 4., 6.])).VWMA(period=3)
    values = result.vwma
    assert len(values) == 3
    assert np.isfinite(values[-1])


def test_public_macd_reports_reversed_periods_even_with_too_little_data():
    pool = lti.Indicators(_offline_bars([2., 4., 6.]))
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.MACD(period_short=12, period_long=10, period_signal=9)

    message = str(error.value)
    for fragment in ('MACD', 'period_short < period_long', 'period_short=12', 'period_long=10'):
        assert fragment in message


# --------------------------------------------------------------------------
# Public API: managed local source, begin 2025-01-03 > end 2025-01-02
# --------------------------------------------------------------------------

def _daily_rows():
    days = np.arange('2025-01-01', '2025-01-06', dtype='datetime64[D]') \
        .astype('datetime64[ms]').astype('int64')
    return [[int(day), 100.0 + i, 105.0 + i, 95.0 + i, 102.0 + i, 3.0]
            for i, day in enumerate(days)]


@pytest.fixture
def managed_pool(monkeypatch, clear_data):
    """Install the standard string ``LocalSource`` and build real pools; every
    opened SQLite cache is closed on teardown."""
    from support.source import LocalSource, SOURCE_ID

    source = LocalSource([{('coin', '1d'): _daily_rows()}])
    source.install(monkeypatch)
    source.requests.clear()

    opened = []

    def make(*args, **kwargs):
        pool = lti.Indicators(SOURCE_ID, *args,
                              **{**clear_data, 'print_log': False, **kwargs})
        opened.append(pool)
        return pool

    make.source = source
    yield make

    for pool in opened:
        try:
            pool.source_data.sql_bars_cache.sl3base.close()
        except Exception:  # pragma: no cover - best-effort teardown
            pass


def test_public_managed_source_reversed_period(managed_pool):
    """A public ``Indicators`` request on a managed local source with begin
    2025-01-03 after end 2025-01-02 raises the exact class and reports both
    transformed boundaries, the args pair and a readable relation."""
    pool = managed_pool('2025-01-01', '2025-01-05')
    managed_pool.source.requests.clear()

    with pytest.raises(LTIExceptionTimeBeginLaterTimeEnd) as info:
        pool.OHLCV('coin', '1d', '2025-01-03', '2025-01-02')

    # The range check fails before the source is ever consulted.
    assert managed_pool.source.requests == []

    error = info.value
    assert type(error) is LTIExceptionTimeBeginLaterTimeEnd

    # Both boundaries are stored, in transformed datetime64 form, in order.
    assert isinstance(error.time_begin, np.datetime64)
    assert isinstance(error.time_end, np.datetime64)
    assert error.time_begin.astype('datetime64[D]') == np.datetime64('2025-01-03')
    assert error.time_end.astype('datetime64[D]') == np.datetime64('2025-01-02')
    assert error.time_begin > error.time_end

    # e.args is the (begin, end) pair, matching the fields.
    assert error.args == (error.time_begin, error.time_end)
    assert error.args[0] is error.time_begin
    assert error.args[1] is error.time_end

    # str(e) is a readable English statement of the date relation, showing both
    # boundaries with the begin before the end.
    text = str(error)
    assert '2025-01-03' in text, text
    assert '2025-01-02' in text, text
    assert text.index('2025-01-03') < text.index('2025-01-02'), text
    lowered = text.lower()
    assert any(word in lowered for word in ('later', 'after', 'greater', 'exceed')) \
        or '>' in text, text


def test_public_managed_source_forward_period_control(managed_pool):
    """Control: the same managed source returns candles for a correctly ordered
    period, so the reversed-period exception is specific to the range check."""
    pool = managed_pool('2025-01-01', '2025-01-05')

    candles = pool.OHLCV('coin', '1d', '2025-01-02', '2025-01-04')

    assert len(candles) > 0
    assert np.isfinite(candles.close).all()
    assert managed_pool.source.requests  # the source really served this request
