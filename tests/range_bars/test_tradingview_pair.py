"""TASK-053 paired TradingView reference (offline, from saved git blobs).

Provenance: byte-identical copies of docs/tasks/range-bars-minute.csv (blob
de32acc5193c7a6056d392b3964c57965af4995d, sha256
cd33956ab41c486a41ceb60f154dd3fe96af00279d1bf3a7ad1ae18b4ee9adea) and
docs/tasks/range-bars-100r.csv (blob 2bf23f923b88587ab680728e2d4adbede104a93e,
sha256 8dd4b9ded713ade9a41f22c87a5d637db8f5f0011885ad9bd9a4c0061754ad09) at git
object 8fb493f0734075754eab7a8c24a1dee34d93fdaf. TradingView comparisons stay
inside each chart (bar_index order, open time); unknown fields stay unknown (the
Phantom bars switch is not recorded in the logs). Exact LTI expectations live in
the small-example modules; here the public LTI run on the same minutes is checked
only for spec invariants, never for equality with TradingView's 254 bars.
"""

import csv
import hashlib
from pathlib import Path

import numpy as np

from series_helpers import assert_axis

DATA = Path(__file__).resolve().parent / 'data'
MINUTE_CSV = DATA / 'range-bars-minute.csv'
RANGE_CSV = DATA / 'range-bars-100r.csv'

EXPECTED_SHA256 = {
    MINUTE_CSV: 'cd33956ab41c486a41ceb60f154dd3fe96af00279d1bf3a7ad1ae18b4ee9adea',
    RANGE_CSV: '8dd4b9ded713ade9a41f22c87a5d637db8f5f0011885ad9bd9a4c0061754ad09',
}

TICK = 0.01
RANGE_SIZE = 100 * TICK  # declared_range_ticks=100 at tick 0.01 -> R = 1.0 USDT
MINUTE_0955 = 1795341300000.0  # 2026-11-22 09:55:00.000 UTC in ms


def parse_log(path):
    """Split a Pine Logs export into META, header, data rows, and END."""
    meta = None
    header = None
    rows = []
    end = None
    with path.open(newline='') as handle:
        reader = csv.reader(handle)
        next(reader)  # Date,Message
        for _, message in reader:
            parts = message.split(',')
            if parts[0] == 'META':
                meta = dict(field.split('=', 1) for field in parts[1:])
            elif parts[0] == 'role':
                header = parts
            elif parts[0] in ('PRE', 'BAR', 'POST'):
                values = dict(zip(header, parts))
                row = {'role': values['role'], 'bar_index': int(values['bar_index'])}
                for key in ('open_ms', 'close_ms', 'open', 'high', 'low', 'close',
                            'volume'):
                    row[key] = float(values[key])
                rows.append(row)
            elif parts[0] == 'END':
                end = dict(field.split('=', 1) for field in parts[1:])
    assert meta is not None and header is not None and end is not None
    return meta, rows, end


def bars(rows):
    return [row for row in rows if row['role'] == 'BAR']


def near(value, target, atol=0.005):
    return abs(value - target) <= atol


def test_provenance_digests_are_pinned():
    for path, digest in EXPECTED_SHA256.items():
        assert path.is_file(), path
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, path


def test_minute_csv_facts():
    meta, rows, end = parse_log(MINUTE_CSV)
    assert meta['symbol'] == 'BINANCE:BTCUSDT' and meta['kind'] == '1m'
    assert float(meta['mintick']) == TICK
    assert int(meta['start_ms']) == 1795340880000  # 2026-11-22 09:48 UTC
    assert int(meta['end_ms']) == 1795342680000  # 10:18 UTC, exclusive
    assert end == {'complete': 'true', 'bars': '30', 'pre': 'true', 'post': 'true',
                   'truncated': 'false'}
    data_bars = bars(rows)
    assert len(data_bars) == 30
    indexes = [row['bar_index'] for row in data_bars]
    assert indexes == list(range(min(indexes), min(indexes) + 30))
    opens = sorted(row['open_ms'] for row in data_bars)
    assert opens == sorted(opens)
    # All 30 consecutive minutes with 60 s spacing, right boundary excluded.
    for previous, following in zip(opens, opens[1:]):
        assert following - previous == 60000.0
    assert opens[0] == 1795340880000 and opens[-1] == 1795340880000 + 29 * 60000
    assert [row['role'] for row in rows].count('PRE') == 1
    assert [row['role'] for row in rows].count('POST') == 1
    # The widest candle opened at 09:56 UTC.
    widths = {row['open_ms']: row['high'] - row['low'] for row in data_bars}
    widest = max(widths, key=widths.get)
    assert (widest - MINUTE_0955) == 60000.0
    widest_row = next(row for row in data_bars if row['open_ms'] == widest)
    assert round(widest_row['low'], 2) == 60883.90
    assert round(widest_row['high'], 2) == 61365.24
    assert round(widest_row['high'] - widest_row['low'], 2) == 481.34


def test_range100r_csv_facts():
    meta, rows, end = parse_log(RANGE_CSV)
    assert meta['symbol'] == 'BINANCE:BTCUSDT' and meta['kind'] == 'range'
    assert float(meta['mintick']) == TICK
    assert int(meta['declared_range_ticks']) == 100
    assert int(meta['start_ms']) == 1795341300000 and int(meta['end_ms']) == 1795341480000
    assert end == {'complete': 'true', 'bars': '254', 'pre': 'true', 'post': 'true',
                   'truncated': 'false'}
    data_bars = bars(rows)
    assert len(data_bars) == 254
    assert [row['bar_index'] for row in data_bars] == list(range(31342, 31596))
    pre = [row for row in rows if row['role'] == 'PRE']
    post = [row for row in rows if row['role'] == 'POST']
    assert [row['bar_index'] for row in pre] == [31341]
    assert [row['bar_index'] for row in post] == [31596]
    # Every bar: width 1 USDT after rounding prices to the 0.01 tick.
    for row in data_bars:
        width = round(row['high'], 2) - round(row['low'], 2)
        assert round(width, 2) == round(RANGE_SIZE, 2), row['bar_index']
    # Range window lies inside the minute export window.
    minute_meta, _, _ = parse_log(MINUTE_CSV)
    assert int(meta['start_ms']) >= int(minute_meta['start_ms'])
    assert int(meta['end_ms']) <= int(minute_meta['end_ms'])


def test_range100r_per_minute_facts():
    _, rows, _ = parse_log(RANGE_CSV)
    data_bars = bars(rows)
    minute_of = lambda row: int((row['open_ms'] - MINUTE_0955) // 60000)
    per_minute = {m: [row for row in data_bars if minute_of(row) == m] for m in (0, 1, 2)}
    assert [len(per_minute[m]) for m in (0, 1, 2)] == [66, 99, 89]
    # close_ms stays inside the same minute as open_ms for every bar.
    for row in data_bars:
        assert minute_of_row_close(row) == minute_of(row)
    # Rounded sums recorded in the spec (seven decimals after summation).
    sums = [round(sum(row['volume'] for row in per_minute[m]), 7) for m in (0, 1, 2)]
    assert sums[0] == pytest_approx(76.6638775)
    assert sums[1] == pytest_approx(350.1384750)
    assert sums[2] == pytest_approx(77.4588800)
    # Minute candle volumes from the paired minute file differ from these sums
    # (reason not established by the data): record the documented values.
    minute_meta, minute_rows, _ = parse_log(MINUTE_CSV)
    minute_by_open = {row['open_ms']: row for row in bars(minute_rows)}
    minute_volume_sums = [round(minute_by_open[MINUTE_0955 + m * 60000.0]['volume'], 5)
                          for m in (0, 1, 2)]
    assert minute_volume_sums == [76.90822, 349.95837, 77.64197]
    assert sums != minute_volume_sums


def minute_of_row_close(row):
    return int((row['close_ms'] - MINUTE_0955) // 60000)


def pytest_approx(value):
    import pytest

    return pytest.approx(value, abs=1e-9)


def test_range100r_adjacency_invariants():
    _, rows, _ = parse_log(RANGE_CSV)
    data_bars = bars(rows)
    pairs = list(zip(data_bars, data_bars[1:]))
    assert len(pairs) == 253
    distances = []
    inside_minute = 0
    inside_second = 0
    for previous, following in pairs:
        high, low, close = round(previous['high'], 2), round(previous['low'], 2), \
            round(previous['close'], 2)
        open_next = round(following['open'], 2)
        if close >= (high + low) / 2:
            # Exited upward: the next bar opened above the high.
            assert open_next > high, previous['bar_index']
            distances.append((open_next - high) / TICK)
        else:
            assert open_next < low, previous['bar_index']
            distances.append((low - open_next) / TICK)
        if minute_close_side(previous, following):
            inside_minute += 1
        if int(previous['open_ms'] // 1000) == int(following['open_ms'] // 1000):
            inside_second += 1
    assert inside_minute == 251
    assert inside_second == 100
    tick_distances = [round(distance) for distance in distances]
    assert all(distance > 0 for distance in distances)
    assert 6 <= min(tick_distances) and max(tick_distances) <= 16818


def minute_close_side(previous, following):
    return int((previous['close_ms'] - MINUTE_0955) // 60000) == \
        int((following['open_ms'] - MINUTE_0955) // 60000)


def test_range100r_recorded_examples():
    _, rows, _ = parse_log(RANGE_CSV)
    by_index = {row['bar_index']: row for row in bars(rows)}
    first, second = by_index[31420], by_index[31421]
    assert (first['open_ms'], first['close_ms']) == (1795341371000.0, 1795341371000.999)
    assert round(first['low'], 2) == 61113.54 and round(first['high'], 2) == 61114.54
    assert round(first['close'], 2) == 61113.54
    assert second['open_ms'] == 1795341371001.0
    assert round(second['open'], 2) == 61094.54
    assert round((first['close'] - second['open']) / TICK) == 1900
    # Jump between neighboring bars at 09:56:11: open 61114.54 vs previous close
    # 60946.36 -> 168.18 USDT. Neighbor = bar_index - 1 (indices are continuous).
    all_bars = sorted(by_index.values(), key=lambda r: r['bar_index'])
    jump_bars = [row for row in all_bars
                 if int(row['open_ms']) % 60000 == 11000
                 and (int(row['open_ms']) - int(MINUTE_0955)) // 60000 == 1
                 and round(row['open'], 2) == 61114.54]
    assert len(jump_bars) == 1
    assert jump_bars[0]['bar_index'] - 1 in by_index
    previous_close = round(by_index[jump_bars[0]['bar_index'] - 1]['close'], 2)
    assert previous_close == 60946.36
    assert round(jump_bars[0]['open'] - previous_close, 2) == 168.18


def test_minute_0956_reversals_and_extremes():
    _, rows, _ = parse_log(RANGE_CSV)
    bars_0956 = sorted((row for row in bars(rows)
                        if int((row['open_ms'] - MINUTE_0955) // 60000) == 1),
                       key=lambda row: row['bar_index'])
    assert len(bars_0956) == 99
    closes = [round(row['close'], 2) for row in bars_0956]
    deltas = [b - a for a, b in zip(closes, closes[1:]) if b != a]
    reversals = sum(1 for a, b in zip(deltas, deltas[1:]) if a * b < 0)
    assert reversals == 70
    # Minute extremes: low first visible in the bar opening 09:56:02 and high in
    # the bar opening 09:56:16 (recorded in the spec).
    minute_meta, minute_rows, _ = parse_log(MINUTE_CSV)
    candle_0956 = next(row for row in bars(minute_rows)
                       if row['open_ms'] == MINUTE_0955 + 60000.0)
    first_low = next(row for row in bars_0956
                     if round(row['low'], 2) == round(candle_0956['low'], 2))
    first_high = next(row for row in bars_0956
                      if round(row['high'], 2) == round(candle_0956['high'], 2))
    assert round(first_low['open_ms'] - (MINUTE_0955 + 60000.0)) == 2000
    assert round(first_high['open_ms'] - (MINUTE_0955 + 60000.0)) == 16000


def test_minute_0955_traversal_discriminator_facts():
    # Distances from the 09:55 minute open: to high 75.84, to low 96.97 USDT,
    # so the nearest-extremum rule would visit high first; the chart shows the
    # minute low first (09:55:16) and the high later (09:55:47). The recorded
    # LTI rule is checked on small examples, not by assuming TradingView order.
    minute_meta, minute_rows, _ = parse_log(MINUTE_CSV)
    candle = next(row for row in bars(minute_rows) if row['open_ms'] == MINUTE_0955)
    assert round(candle['open'], 2) == 60838.42
    assert round(candle['high'] - candle['open'], 2) == 75.84
    assert round(candle['open'] - candle['low'], 2) == 96.97
    assert abs(candle['high'] - candle['open']) < abs(candle['open'] - candle['low'])
    _, range_rows, _ = parse_log(RANGE_CSV)
    bars_0955 = sorted((row for row in bars(range_rows)
                        if int((row['open_ms'] - MINUTE_0955) // 60000) == 0),
                       key=lambda row: row['bar_index'])
    first_low = next(row for row in bars_0955
                     if round(row['low'], 2) == round(candle['low'], 2))
    first_high = next(row for row in bars_0955
                      if round(row['high'], 2) == round(candle['high'], 2))
    assert round(first_low['open_ms'] - MINUTE_0955) == 16000
    assert round(first_high['open_ms'] - MINUTE_0955) == 47000


def test_phantom_switch_stays_unknown():
    # Neither log records the Phantom bars switch: it remains unknown and no
    # test may promise equality with or against it.
    for path in (MINUTE_CSV, RANGE_CSV):
        assert 'phantom' not in path.read_text().lower()


def test_lti_on_same_minutes_keeps_spec_invariants(clock, local_source, pools):
    # Public LTI run over the same 1m candles with R = 100R * tick = 1.0. Only
    # agreed invariants are asserted: exact width, strict exit-side openings,
    # and total volume conservation. Equality with TradingView's 254 bars is
    # NOT promised (the OHLCV walk cannot reproduce all intraminute trades).
    _, minute_rows, _ = parse_log(MINUTE_CSV)
    symbol = 'btcusdt'
    source_rows = [(row['open_ms'], row['open'], row['high'], row['low'], row['close'],
                    row['volume']) for row in bars(minute_rows)]
    source_rows = [(np.datetime64(int(t), 'ms'), o, h, l, c, v)
                   for t, o, h, l, c, v in source_rows]
    local_source([{(symbol, '1m'): source_rows}])
    clock.set('2026-11-22T09:58:00')
    pool = pools('2026-11-22T09:48', None, with_incomplete_bar=True)
    series = pool.range_bars(symbol, range_size=RANGE_SIZE)
    bars_out = series.OHLCV()
    assert_axis(bars_out)
    assert len(bars_out) > 0
    width = np.asarray(bars_out.high) - np.asarray(bars_out.low)
    # Completed bars have width exactly R; the appended live current row is the
    # only possible narrower row (always the last one).
    completed_width = width[:-1] if len(bars_out) > 1 else width
    assert np.allclose(completed_width, RANGE_SIZE, rtol=0, atol=1e-6)
    # Strict exit side: the next bar opens strictly outside the previous bar on
    # the side of its close (same structural fact measured across the 253 TV
    # pairs, here as a rule of the agreed algorithm).
    for i in range(len(bars_out) - 2):
        close, high, low = float(bars_out.close[i]), float(bars_out.high[i]), \
            float(bars_out.low[i])
        following_open = float(bars_out.open[i + 1])
        if abs(close - high) < 1e-9:
            assert following_open > close + 1e-9, f'row {i}: next open not above high'
        elif abs(close - low) < 1e-9:
            assert following_open < close - 1e-9, f'row {i}: next open not below low'
    # Volume conservation for consumed candles 09:48..09:57 (closed at clock).
    consumed = [row for row in source_rows
                if row[0] <= np.datetime64('2026-11-22T09:57:00', 'ms')]
    total_in = float(np.sum([row[5] for row in consumed]))
    total_out = float(np.sum(np.asarray(bars_out.volume)))
    assert total_out == approx_total(total_in, atol=1e-4)
    # No future leak: every availability stamp is a closed source candle close.
    assert np.all(np.asarray(bars_out.available_at)
                  <= np.datetime64('2026-11-22T09:58:00', 'ms'))


def approx_total(value, atol):
    class ApproxTotal:
        def __eq__(self, other):
            return abs(other - value) <= atol

    return ApproxTotal()
