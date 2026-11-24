"""Independent pure-Python reference implementation of the agreed TASK-053 rules.

Derived only from the approved specification (TASK-053.json and
docs/tasks/range-bars.md): four-point candle traversal, one-step strict-boundary
transition, V/4 volume credited after price, and the time/available_at semantics.
It is an oracle for tests, not product code: scalar loops, no numpy kernels.
"""

import math


def point_path(open_, high, low, close):
    """Open -> nearest extremum -> second extremum -> close; on equality low first."""
    if abs(high - open_) < abs(open_ - low):
        first, second = high, low
    else:
        first, second = low, high
    return [open_, first, second, close]


class RefBar:
    __slots__ = ('open', 'high', 'low', 'close', 'volume', 'time', 'available_at')

    def __init__(self, price, source_open_time):
        self.open = self.high = self.low = self.close = price
        self.volume = 0.0
        self.time = source_open_time
        self.available_at = None

    def as_tuple(self):
        return (self.time, self.open, self.high, self.low, self.close, self.volume,
                self.available_at)

    def __repr__(self):
        return (f'RefBar(time={self.time}, o={self.open}, h={self.high}, l={self.low}, '
                f'c={self.close}, v={self.volume}, avail={self.available_at})')


class RangeOracle:
    """Closed-loop state machine; feed candles in order, inspect bars after each close."""

    def __init__(self, range_size):
        if not (isinstance(range_size, (int, float)) and math.isfinite(range_size)
                and range_size > 0):
            raise ValueError(f'range_size must be a positive finite number, got {range_size!r}')
        self.range_size = float(range_size)
        self.closed = []
        self.current = None

    def feed_candle(self, source_open_time, source_close_time, o, h, l, c, v):
        share = v / 4.0
        for price in point_path(o, h, l, c):
            self._feed_point(price, source_open_time, source_close_time, share)

    def _feed_point(self, p, source_open_time, source_close_time, share):
        if self.current is None:
            self.current = RefBar(p, source_open_time)
        else:
            low, high = self.current.low, self.current.high
            if p > low + self.range_size:
                self._close_current(low + self.range_size, source_close_time, up=True)
                self.current = RefBar(p, source_open_time)
            elif p < high - self.range_size:
                self._close_current(high - self.range_size, source_close_time, up=False)
                self.current = RefBar(p, source_open_time)
            else:
                self.current.high = max(high, p)
                self.current.low = min(low, p)
                self.current.close = p
        # The volume share follows the price: on a jump it belongs to the new bar.
        self.current.volume += share
        # While current, availability is the close of the last accounted source candle.
        self.current.available_at = source_close_time

    def _close_current(self, close_price, source_close_time, up):
        # The completed bar occupies exactly the agreed range [L, L + R] upward or
        # [H - R, H] downward; the boundary price is its computed close and bound.
        bar = self.current
        bar.close = close_price
        if up:
            bar.high = max(bar.high, close_price)
        else:
            bar.low = min(bar.low, close_price)
        bar.available_at = source_close_time
        self.closed.append(bar)


def build_timed(candles, range_size, step):
    """candles: (open_time, o, h, l, c, v); step: timedelta between open and close."""
    oracle = RangeOracle(range_size)
    for open_time, o, h, l, c, v in candles:
        oracle.feed_candle(open_time, open_time + step, o, h, l, c, v)
    return oracle


def closed_rows(oracle):
    return [bar.as_tuple() for bar in oracle.closed]


def live_rows(oracle, with_incomplete):
    """Delivery view at the current clock: closed rows plus optional current row.

    The current row keeps its open time; its availability is the close time of the
    last accounted source candle, tracked by the caller through feed_candle calls.
    """
    rows = [bar.as_tuple() for bar in oracle.closed]
    if with_incomplete and oracle.current is not None:
        bar = oracle.current
        rows.append((bar.time, bar.open, bar.high, bar.low, bar.close, bar.volume,
                     bar.available_at))
    return rows


def filter_window(rows, time_begin=None, time_end=None):
    """Completed-bar window selection by available_at (inclusive bounds)."""
    out = []
    for row in rows:
        available = row[6]
        if time_begin is not None and available < time_begin:
            continue
        if time_end is not None and available > time_end:
            continue
        out.append(row)
    return out


def sma(closes, period):
    """Trailing mean over `period` consecutive rows; NaN during warmup."""
    closes = list(closes)
    out = [float('nan')] * len(closes)
    for i in range(period - 1, len(closes)):
        out[i] = sum(closes[i - period + 1:i + 1]) / period
    return out


def volume_total(oracle):
    total = sum(bar.volume for bar in oracle.closed)
    if oracle.current is not None:
        total += oracle.current.volume
    return total
