"""Verify the declared HISTORY_CAPABILITIES table against observed CCXT behaviour.

The table in ``src/live_trading_indicators/datasources/ccxt_capabilities.py``
is a maintained declaration. Run this checker when preparing a release or when
CCXT is updated. It measures two independent characteristics per
(exchange_id, market_type) pair and never edits the module:

* ``full_range`` - whether a ``limit=1`` request surveys the whole requested
  period instead of a truncated window;
* ``order`` - which edge of the requested period a limited page answers
  before CCXT normalizes the row order (``forward`` or ``backward``).

Measurement never consults the current table: the reference values are only
compared afterwards (``NEW``/``CHANGED``/``UNCHANGED``), and any measurement
that is not fully ``ok`` stays ``UNVERIFIED``. One failing pair never aborts
the remaining pairs, partial observations are reported, and ``false`` stays
distinct from ``null``.

Modes::

    python tools/testing/check_ccxt_capabilities.py --tape observations.json
    python tools/testing/check_ccxt_capabilities.py --network --pair kucoin:spot

``--tape`` replays a controlled local transcript of candle answers and runs
without any network access. ``--network`` is the explicit live mode and is
never enabled implicitly. For every tape pair the transcript supplies candle
rows for the exact probe windows below; queries the transcript cannot answer
stay undetermined instead of being guessed.

Output is a console summary plus a strict JSON report (``--json PATH``) with
``ccxt_version`` and per-pair ``results`` entries. Fully proven ``NEW`` and
``CHANGED`` pairs also produce a deterministic Python fragment for a manual
merge into the dictionary; the script never applies or executes it.
"""

import argparse
import json
import sys
from pathlib import Path

import ccxt

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

from live_trading_indicators.datasources.ccxt_capabilities import (  # noqa: E402
    HISTORY_CAPABILITIES, HistoryCapabilities, SelectionOrder)

# The three control intervals. Both extremes are surveyed on their own so one
# served candle never decides both characteristics; the wide interval decides
# the anchor together with the extremes it must agree with.
WINDOW_START = 1_577_836_800_000  # 2020-01-01T00:00 UTC
WINDOW_END = 1_704_067_200_000  # 2024-01-01T00:00 UTC
DEFAULT_TIMEFRAME = '1h'
DEFAULT_TIMEFRAME_MS = 3_600_000

OK, PARTIAL, UNKNOWN = 'ok', 'partial', 'unknown'
UNSUPPORTED, TIMEOUT, CONNECTION_ERROR, EXCHANGE_ERROR = ('unsupported', 'timeout',
                                                          'connection_error', 'exchange_error')
INSUFFICIENT_DATA = 'insufficient_data'


class ProbeFailure(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class TapeClient:
    """A controlled candle transcript answering the checker's own probes."""

    def __init__(self, pair):
        self.answers = {}
        for entry in pair.get('responses', []):
            key = (int(entry['start']), int(entry['end']), int(entry.get('limit', 1)))
            self.answers[key] = entry

    def fetch_ohlcv(self, timeframe_ms, start, end, limit):
        entry = self.answers.get((start, end, limit))
        if entry is None:
            return None  # no answer, never an invented one
        if 'error' in entry:
            raise ProbeFailure(entry['error'], entry.get('message', entry['error']))
        rows = entry.get('rows')
        if rows is None:
            return None  # an absent list is not a correct empty list
        try:
            return [[float(field) for field in row[:6]] for row in rows]
        except (TypeError, ValueError):
            return None  # a malformed transcript answers nothing


class LiveClient:
    """Explicit live observations through the public CCXT boundary."""

    def __init__(self, exchange_id, market_type):
        client = getattr(ccxt, exchange_id)()
        client.load_markets()
        self.symbol = None
        for symbol, market in client.markets.items():
            if market.get('type') == market_type:
                self.symbol = symbol
                break
        if self.symbol is None:
            raise ProbeFailure(UNSUPPORTED, f'no {market_type} market on {exchange_id}')
        if not getattr(client.has, 'fetchOHLCV', False):
            raise ProbeFailure(UNSUPPORTED, f'{exchange_id} has no fetchOHLCV')
        self.client = client

    def fetch_ohlcv(self, timeframe_ms, start, end, limit):
        try:
            return self.client.fetch_ohlcv(self.symbol, str_timeframe(timeframe_ms), start, limit,
                                           params={'until': end})
        except ccxt.Timeout as error:
            raise ProbeFailure(TIMEOUT, str(error)) from error
        except ccxt.NetworkError as error:
            raise ProbeFailure(CONNECTION_ERROR, str(error)) from error
        except ccxt.ExchangeError as error:
            raise ProbeFailure(EXCHANGE_ERROR, str(error)) from error


def str_timeframe(timeframe_ms):
    return {60_000: '1m', 300_000: '5m', 900_000: '15m', 1_800_000: '30m',
            3_600_000: '1h', 14_400_000: '4h', 86_400_000: '1d'}.get(timeframe_ms, '1h')


def _candles(client, timeframe_ms, start, end):
    rows = client.fetch_ohlcv(timeframe_ms, start, end, 1)
    if rows is None:
        return None
    openings = []
    for row in rows:
        try:
            stamp = int(row[0])
            prices = [float(field) for field in row[1:5]]
        except (TypeError, ValueError, IndexError):
            continue
        if start <= stamp <= end and all(price > 0 for price in prices):
            openings.append(stamp)
    return sorted(openings)


def measure_pair(pair):
    """Derive (full_range, order, status, error, notes) without consulting the table.

    The wide page is the anchor candidate; the two extreme windows show which
    openings the route can actually reach. One served candle or one empty
    answer never decides both characteristics, and contradictory or missing
    data stays undetermined instead of becoming a confirmation.
    """
    timeframe_ms = int(pair.get('timeframe_ms', DEFAULT_TIMEFRAME_MS))
    client = pair['client']
    notes = []

    try:
        wide = _candles(client, timeframe_ms, WINDOW_START, WINDOW_END)
    except ProbeFailure as failure:
        return None, None, failure.kind, str(failure), notes
    if wide is None:
        notes.append('the wide page was not answered')

    extremes = {}
    for name, start in (('left', WINDOW_START), ('right', WINDOW_END)):
        try:
            extremes[name] = _candles(client, timeframe_ms, start, start + timeframe_ms - 1)
        except ProbeFailure as failure:
            extremes[name] = None
            notes.append(f'the {name} extreme was not answered: {failure}')
    left, right = extremes['left'], extremes['right']

    if wide == [] and left == [] and right == []:
        return None, None, INSUFFICIENT_DATA, 'no control candles at either surveyed extreme', notes

    order = None
    anchors = []
    if wide and left and WINDOW_START in wide:
        anchors.append('forward')
    if wide and right and WINDOW_END in wide:
        anchors.append('backward')
    if len(anchors) == 1:
        order = anchors[0]
    elif anchors:
        notes.append('the wide page answered both extremes at once, the anchor stays ambiguous')
    elif wide:
        notes.append('the wide page answered neither surveyed extreme')

    full_range = None
    if order == 'forward' and right is not None:
        # Reaching the opposite extreme proves the survey covered the period;
        # a correct empty answer there proves it did not.
        full_range = bool(right)
    elif order == 'backward' and left is not None:
        full_range = bool(left)

    if (order is not None) == (full_range is not None):
        status = OK if order is not None else UNKNOWN
    else:
        status = PARTIAL
    return full_range, order, status, None, notes


def compare(exchange_id, market_type, full_range, order, status):
    entry = HISTORY_CAPABILITIES.get((exchange_id, market_type))
    previous = None
    if entry is not None:
        previous = {'full_range': entry.full_range, 'order': entry.order.value}
    if status != OK:
        return previous, 'UNVERIFIED'
    if previous is None:
        return None, 'NEW'
    if previous == {'full_range': full_range, 'order': order}:
        return previous, 'UNCHANGED'
    return previous, 'CHANGED'


def build_fragment(results):
    """A deterministic manual-merge fragment from fully proven NEW/CHANGED rows."""
    lines = []
    for row in results:
        if row['comparison'] not in ('NEW', 'CHANGED'):
            continue
        key = repr((row['exchange'], row['market']))
        order = {'forward': 'SelectionOrder.FORWARD', 'backward': 'SelectionOrder.BACKWARD'}[row['order']]
        lines.append(f"    {key}: HistoryCapabilities(full_range={row['full_range']!r}, order={order}),")
    if not lines:
        return None
    header = ('# Merge into HISTORY_CAPABILITIES in\n'
              '# src/live_trading_indicators/datasources/ccxt_capabilities.py after a manual review.\n'
              '# The checker never applies this fragment itself.')
    return '\n'.join([header, *sorted(lines)]) + '\n'


def load_tape(path):
    document = json.loads(Path(path).read_text(encoding='utf-8'))
    pairs = []
    for entry in document.get('pairs', []):
        pairs.append({'exchange': entry['exchange'], 'market': entry['market'],
                      'timeframe_ms': entry.get('timeframe_ms', DEFAULT_TIMEFRAME_MS),
                      'client': TapeClient(entry)})
    return pairs


def select_default_pairs(selected):
    if selected:
        return selected
    return sorted((exchange, market) for exchange, market in HISTORY_CAPABILITIES)


def run(pairs):
    results = []
    for pair in pairs:
        row = {'exchange': pair['exchange'], 'market': pair['market'],
               'full_range': None, 'order': None, 'status': UNKNOWN, 'error': None,
               'previous': None, 'comparison': 'UNVERIFIED', 'notes': []}
        try:
            full_range, order, status, error, notes = measure_pair(pair)
            row.update({'full_range': full_range, 'order': order, 'status': status,
                        'error': error, 'notes': notes})
        except ProbeFailure as failure:
            row.update({'status': failure.kind, 'error': str(failure)})
        except Exception as failure:  # one broken pair never aborts the run
            row.update({'status': UNKNOWN, 'error': f'{type(failure).__name__}: {failure}'})
        row['previous'], row['comparison'] = compare(row['exchange'], row['market'],
                                                     row['full_range'], row['order'], row['status'])
        results.append(row)
    return sorted(results, key=lambda row: (row['exchange'], row['market']))


def render_console(results, fragment):
    columns = ('exchange', 'market', 'full_range', 'order', 'status', 'comparison', 'error')
    width = {name: len(name) for name in columns}
    for row in results:
        for name in columns:
            width[name] = max(width[name], len(str(row[name])))
    print('  '.join(name.upper().ljust(width[name]) for name in columns))
    for row in results:
        print('  '.join(str(row[name]).ljust(width[name]) for name in columns))
    for row in results:
        for note in row['notes']:
            print(f"note {row['exchange']} {row['market']}: {note}")
    if fragment is None:
        print('HISTORY_CAPABILITIES: no changes proposed.')
    else:
        print('Proposed manual merge into HISTORY_CAPABILITIES:')
        print(fragment, end='')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Check CCXT history capabilities.')
    parser.add_argument('--tape', type=Path, help='controlled local transcript (no network)')
    parser.add_argument('--network', action='store_true',
                        help='explicitly enable live CCXT observations')
    parser.add_argument('--pair', action='append', default=[], metavar='EXCHANGE:MARKET',
                        help='pair to measure, repeatable; defaults to the table keys')
    parser.add_argument('--json', type=Path, metavar='PATH', help='write the strict JSON report')
    args = parser.parse_args(argv)

    if bool(args.tape) == args.network:
        parser.error('exactly one of --tape or --network is required')

    selected = [tuple(item.split(':', 1)) for item in args.pair]
    if args.tape:
        pairs = load_tape(args.tape)
    else:
        pairs = [{'exchange': exchange, 'market': market, 'timeframe_ms': DEFAULT_TIMEFRAME_MS,
                  'client': LiveClient(exchange, market)}
                 for exchange, market in select_default_pairs(selected)]

    results = run(pairs)
    fragment = build_fragment(results)
    render_console(results, fragment)

    report = {'ccxt_version': ccxt.__version__,
              'results': [{key: value for key, value in row.items() if key != 'fragment'}
                          for row in results]}
    if args.json is not None:
        args.json.write_text(json.dumps(report, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
