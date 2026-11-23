"""Fixed live clusters with literal expectations independent of LTI."""
import datetime as dt
from importlib import import_module
import sys
from types import ModuleType, SimpleNamespace

import live_trading_indicators as lti
import numpy as np
import pytest

from .helpers import FIELDS, NativeSource, SOURCE_ID, SYMBOL, assert_fields


HOUR = np.datetime64('2024-01-10T08:00', 'ms')
MINUTE = np.timedelta64(1, 'm')
START = HOUR + 30 * MINUTE
CLOCKS = [
    pytest.param(31, '2024-01-10T09:30:20', id='31-minutes'),
    pytest.param(60, '2024-01-10T09:59:59', id='60-minutes'),
]

# The inputs below make the bin width exactly one. Points at the upper
# endpoint 112 or 212 belong to bin 11. The first 09:00 bar splits twelve
# units over three bins because its low, close and high are distinct.
CLOSED = (100., 112., 100., 112., 183.)
LIVE = {
    31: (202., 212., 200., 212., 108.),
    60: (202., 212., 200., 211., 282.),
}
CLOSED_HIST = (177., 0., 0., 0., 0., 0., 0., 0., 0., 0., 0., 6.)
LIVE_HIST = {
    31: (4., 0., 0., 0., 87., 0., 4., 0., 0., 0., 0., 13.),
    60: (4., 0., 0., 0., 87., 0., 4., 0., 0., 0., 0., 187.),
}


@pytest.fixture
def live_pool(monkeypatch, clear_data):
    pools = []

    def create(minutes, clock, *, incomplete=True, shifted=False):
        # The source also has a distinct future bar to expose a leaked 10:00.
        minute_rows = [
            *((100., 100., 100., 100., 3.),) * 59,
            (112., 112., 112., 112., 6.),
            (202., 212., 200., 206., 12.),
            *((204., 204., 204., 204., 3.),) * 29,
            (212., 212., 212., 212., 9.),
            *((211., 211., 211., 211., 6.),) * 29,
            (900., 900., 900., 900., 99.),
        ]
        # Keep just the snapshot's observed minutes plus a future sentinel.
        minute_index = np.r_[np.arange(60 + minutes), 120]
        if shifted:
            minute_index = minute_index[minute_index >= 30]
        raw = (HOUR + minute_index * MINUTE, *np.array(minute_rows)[minute_index].T)

        hourly_rows = [CLOSED, LIVE[minutes], (900., 900., 900., 900., 99.)]
        first_hour = int(shifted)
        hours = (HOUR + np.arange(first_hour, 3) * 60 * MINUTE,
                 *np.array(hourly_rows[first_hour:]).T)
        source = NativeSource(SimpleNamespace(
            raw=raw, expected=dict(zip(FIELDS, hours)), timeframe='1h', low='1m',
        ))
        source.history_start = START if shifted else HOUR
        snapshot = [(array, array.copy(), False) for array in (*raw, *hours)]
        for array, _, _ in snapshot:
            array.setflags(write=False)
        module = ModuleType(f'live_trading_indicators.datasources.{SOURCE_ID}')
        module.get_source = lambda config, datasource_id, exchange_params: source
        monkeypatch.setitem(sys.modules, module.__name__, module)

        class FrozenUtc(dt.datetime):
            # TASK-034 fixture-semantic adaptation: the frozen clock also answers the
            # aware explicit-UTC read now(tz) with the same physical instant; the naive
            # now() keeps this fixture's legacy utcnow semantics. No assertion, parameter
            # or bar-cutoff expectation of this file changes.
            @classmethod
            def utcnow(cls):
                return dt.datetime.fromisoformat(clock)

            @classmethod
            def now(cls, tz=None):
                instant = dt.datetime.fromisoformat(clock)
                return instant if tz is None else instant.replace(
                    tzinfo=dt.timezone.utc).astimezone(tz)

        for name in ('indicators_set', 'datasources'):
            monkeypatch.setattr(import_module(f'live_trading_indicators.{name}'),
                                'dt', SimpleNamespace(datetime=FrozenUtc))
        pool = lti.Indicators(SOURCE_ID, str(source.history_start),
                              with_incomplete_bar=incomplete, restore_empty_bars=True,
                              **{**clear_data, 'print_log': False})
        pools.append((pool, source, snapshot))
        assert pool.indicators_mode.name == 'live'
        return pool

    yield create
    for pool, source, snapshot in pools:
        try:
            source.assert_unchanged(snapshot)
        finally:
            pool.source_data.sql_bars_cache.sl3base.close()


def read_clusters(pool, start=START):
    return pool.VolumeClusters(SYMBOL, '1h', start, timeframe_low='1m', bars_on_bins=5)


def assert_hourly_output(out, *, closed=True, minutes=None):
    times, bars, hist, edges, peaks = [], [], [], [], []
    if closed:
        times.append(HOUR)
        bars.append(CLOSED)
        hist.append(CLOSED_HIST)
        edges.append(np.arange(100., 113.))
        peaks.append(100.5)
    if minutes is not None:
        times.append(HOUR + 60 * MINUTE)
        bars.append(LIVE[minutes])
        hist.append(LIVE_HIST[minutes])
        edges.append(np.arange(200., 213.))
        peaks.append({31: 204.5, 60: 211.5}[minutes])
    count = len(times)
    assert len(out) == count
    assert out.mv_price.shape == (count,)
    assert out.clusters_price.shape == (count, 13)
    assert out.clusters_volume.shape == (count, 12)
    assert_fields(out, dict(zip(FIELDS, (np.array(times), *np.array(bars).T))))
    np.testing.assert_array_equal(out.clusters_volume != 0, np.array(hist) != 0)
    assert_fields(out, {'clusters_price': np.array(edges), 'clusters_volume': np.array(hist),
                        'mv_price': np.array(peaks)})
    np.testing.assert_array_equal(out.clusters_volume.sum(axis=1), out.volume)


@pytest.mark.parametrize('minutes, clock', CLOCKS)
def test_live_hour_keeps_observed_minutes(live_pool, minutes, clock):
    out = read_clusters(live_pool(minutes, clock))
    assert_hourly_output(out, minutes=minutes)


@pytest.mark.parametrize('minutes, clock', CLOCKS)
def test_live_closed_only_preserves_closed_hour(live_pool, minutes, clock):
    out = read_clusters(live_pool(minutes, clock, incomplete=False))
    assert_hourly_output(out)


def test_live_hour_membership_uses_opening_time(live_pool):
    pool = live_pool(31, '2024-01-10T09:30:20', shifted=True)
    minutes = pool.OHLCV(SYMBOL, '1m')
    hours = pool.OHLCV(SYMBOL, '1h')
    np.testing.assert_array_equal(minutes.time, HOUR + np.arange(30, 91) * MINUTE)
    np.testing.assert_array_equal(hours.time, [HOUR + 60 * MINUTE])
    assert_hourly_output(read_clusters(pool, hours.time[0]), closed=False, minutes=31)
