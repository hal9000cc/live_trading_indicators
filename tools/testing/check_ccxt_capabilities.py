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
merge of the measured fields; the script never applies or executes it.
"""

import argparse
import json
import math
import sys
from tempfile import NamedTemporaryFile
from pathlib import Path
from urllib.parse import urlsplit

import ccxt
from requests.exceptions import RequestException

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

from live_trading_indicators.datasources import ccxt_capabilities  # noqa: E402

HISTORY_CAPABILITIES = ccxt_capabilities.HISTORY_CAPABILITIES

WINDOW_START = 1_640_995_200_000  # 2022-01-01T00:00 UTC
WINDOW_END = 1_704_067_200_000  # 2024-01-01T00:00 UTC
DEFAULT_TIMEFRAME = '1h'
DEFAULT_TIMEFRAME_MS = 3_600_000

OK, PARTIAL, UNKNOWN = 'ok', 'partial', 'unknown'
UNSUPPORTED, TIMEOUT, CONNECTION_ERROR, EXCHANGE_ERROR = ('unsupported', 'timeout',
                                                          'connection_error', 'exchange_error')
INSUFFICIENT_DATA = 'insufficient_data'
FAILURE_STATUSES = {UNSUPPORTED, TIMEOUT, CONNECTION_ERROR, EXCHANGE_ERROR}


class ProbeFailure(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class TapeClient:
    """A controlled candle transcript answering the checker's own probes."""

    def __init__(self, pair):
        self.answers = {}
        responses = pair.get('responses', [])
        if not isinstance(responses, list) or any(not isinstance(entry, dict) for entry in responses):
            raise ProbeFailure(UNKNOWN, 'tape responses must be a list of window records')
        for entry in responses:
            key = (entry.get('start'), entry.get('end'), entry.get('limit', 1))
            if any(type(value) is not int for value in key) or key[2] <= 0 or key[0] > key[1]:
                raise ProbeFailure(UNKNOWN, 'tape window requires integer start, end and positive limit')
        conflicts = set()
        for entry in responses:
            key = entry['start'], entry['end'], entry.get('limit', 1)
            previous = self.answers.setdefault(key, entry)
            if _answer_signature(previous) != _answer_signature(entry):
                conflicts.add(key)
        if conflicts:
            raise ProbeFailure(UNKNOWN, f'conflicting tape answers for window {min(conflicts)}')

    def fetch_ohlcv(self, timeframe_ms, start, end, limit):
        entry = self.answers.get((start, end, limit))
        if entry is None:
            return None  # no answer, never an invented one
        if 'error' in entry:
            kind = entry['error']
            if kind not in FAILURE_STATUSES:
                raise ProbeFailure(UNKNOWN, f'invalid tape error status: {kind}')
            raise ProbeFailure(kind, entry.get('message') or kind)
        return entry.get('rows')


def _failure(error):
    if isinstance(error, (ccxt.RequestTimeout, TimeoutError)):
        kind = TIMEOUT
    elif isinstance(error, ccxt.NotSupported):
        kind = UNSUPPORTED
    elif isinstance(error, (ccxt.NetworkError, RequestException, OSError)):
        kind = CONNECTION_ERROR
    else:
        kind = EXCHANGE_ERROR
    # CCXT and Requests may embed the URL, headers or a server body in messages.
    return ProbeFailure(kind, type(error).__name__)


class LiveClient:
    """Explicit live observations through the public CCXT boundary."""

    def __init__(self, exchange_id, market_type):
        self.exchange_id = exchange_id
        self.market_type = market_type
        self.client = None
        self.symbol = None
        self.domains = {}
        self.failed_domain = None

    def _observe_requests(self):
        session = self.client.session
        send = session.send

        def observe(request, **kwargs):
            domain = urlsplit(request.url).hostname
            if domain is not None:
                self.domains.setdefault(domain, None)
            self.failed_domain = None
            try:
                response = send(request, **kwargs)
            except (RequestException, OSError):
                # A nested send can already have identified a failed redirect target.
                if self.failed_domain is None:
                    self.failed_domain = domain
                raise
            if response.status_code >= 400 and response.request is not None:
                self.failed_domain = urlsplit(response.request.url).hostname
            return response

        session.send = observe

    def _open(self):
        exchange_class = getattr(ccxt, self.exchange_id, None)
        if exchange_class is None:
            raise ProbeFailure(UNSUPPORTED, f'unknown CCXT exchange {self.exchange_id}')
        self.client = exchange_class()
        if not self.client.has.get('fetchOHLCV'):
            raise ProbeFailure(UNSUPPORTED, f'{self.exchange_id} has no fetchOHLCV')
        self._observe_requests()
        markets = self.client.load_markets()
        self.failed_domain = None
        symbols = sorted(symbol for symbol, market in markets.items()
                         if market.get('type') == self.market_type)
        if not symbols:
            raise ProbeFailure(UNSUPPORTED, f'no {self.market_type} market on {self.exchange_id}')
        self.symbol = 'BTC/USDT' if 'BTC/USDT' in symbols else symbols[0]

    def fetch_ohlcv(self, timeframe_ms, start, end, limit):
        self.failed_domain = None
        try:
            if self.client is None:
                self._open()
            return self.client.fetch_ohlcv(self.symbol, str_timeframe(timeframe_ms), start, limit,
                                          params={'until': end})
        except (ccxt.BaseError, RequestException, OSError) as error:
            raise _failure(error) from error

    def close(self):
        if self.client is not None:
            self.client.close()


def str_timeframe(timeframe_ms):
    return {60_000: '1m', 300_000: '5m', 900_000: '15m', 1_800_000: '30m',
            3_600_000: '1h', 14_400_000: '4h', 86_400_000: '1d'}.get(timeframe_ms, '1h')


def _candles(client, timeframe_ms, start, end):
    rows = client.fetch_ohlcv(timeframe_ms, start, end, 1)
    if not isinstance(rows, (list, tuple)) or len(rows) > 1:
        return None
    if not rows:
        return ()
    row = rows[0]
    if not isinstance(row, (list, tuple)) or len(row) < 6:
        return None
    try:
        if isinstance(row[0], bool):
            return None
        stamp = int(row[0])
        if float(row[0]) != stamp:
            return None
        opening, high, low, close, volume = values = [float(field) for field in row[1:6]]
    except (TypeError, ValueError, OverflowError):
        return None
    if (not start <= stamp <= end or stamp % timeframe_ms
            or not all(map(math.isfinite, values)) or low <= 0 or volume < 0
            or high < max(opening, close) or low > min(opening, close)):
        return None
    return (stamp,)


def measure_pair(pair):
    """Measure edge selection on short controls and reach on shifted wide windows."""
    step = pair.get('timeframe_ms', DEFAULT_TIMEFRAME_MS)
    if type(step) is not int:
        return None, None, UNKNOWN, 'control timeframe_ms must be an integer'
    start, end = WINDOW_START, WINDOW_END
    left = (start, start + step)
    right = (end - step, end)
    if step <= 0 or start % step or end % step or left[1] >= right[0]:
        return None, None, UNKNOWN, 'control windows do not fit this timeframe'
    client = pair['client']
    order = None

    def query(begin, cutoff):
        return _candles(client, step, begin, cutoff)

    try:
        pins = [query(stamp, stamp + step - 1) for stamp in (*left, *right)]
        if any(pin is None for pin in pins):
            return None, None, UNKNOWN, 'missing or invalid candle response in a control window'
        if any(not pin for pin in pins):
            return None, None, INSUFFICIENT_DATA, 'the short controls need two distinct candles at each end'

        picks = query(left[0], left[1] + step - 1), query(right[0], right[1] + step - 1)
        if picks == ((left[0],), (right[0],)):
            order = 'forward'
        elif picks == ((left[1],), (right[1],)):
            order = 'backward'
        else:
            return None, None, UNKNOWN, 'the short controls disagree or did not return valid candles'

        wide = query(start, end)
        from_left = query(start, end - 2 * step)
        from_right = query(start + 2 * step, end)
        left_pick = (left[0] if order == 'forward' else left[1],)
        right_pick = (right[0] if order == 'forward' else right[1],)
        expected = left_pick if order == 'forward' else right_pick

        # Removing the near cohort forces a limit=1 request to find the far
        # cohort across the gap. A point query at that far edge cannot do this.
        if (wide, from_left, from_right) == (expected, left_pick, right_pick):
            # The shifted cohort alone could be inside a cap just shorter
            # than the wide span. Test the same span with its only expected
            # winner at the exact far edge, then extend the near edge.
            span = end - start
            if order == 'forward':
                far = (start,)
                reaches = query(start - span, start), query(start - span - step, start)
            else:
                far = (end,)
                reaches = query(end, end + span), query(end, end + span + step)
            if reaches == (far, far):
                return True, order, OK, None

        # A stable interior selection excludes known candles on *both* sides,
        # regardless of direction. Require positive witnesses after shifting
        # each end and verify that the interior row is independently readable.
        if wide and wide == from_left == from_right and left[1] < wide[0] < right[0]:
            if query(wide[0], wide[0] + step - 1) == wide:
                return False, order, OK, None
        return None, order, PARTIAL, 'wide controls did not establish full or clipped coverage'
    except ProbeFailure as failure:
        return None, order, failure.kind, str(failure)


def compare(exchange_id, market_type, full_range, order, status):
    entry = HISTORY_CAPABILITIES.get((exchange_id, market_type))
    previous = None
    if entry is not None:
        previous = {'full_range': entry.full_range, 'order': entry.order.value}
    if status != OK or type(full_range) is not bool or order not in ('forward', 'backward'):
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
        if (row['comparison'] not in ('NEW', 'CHANGED') or row['status'] != OK
                or type(row['full_range']) is not bool or row['order'] not in ('forward', 'backward')):
            continue
        key = repr((row['exchange'], row['market']))
        order = {'forward': 'SelectionOrder.FORWARD', 'backward': 'SelectionOrder.BACKWARD'}[row['order']]
        lines.append(f"    {key}: HistoryCapabilities(full_range={row['full_range']!r}, order={order}),")
    if not lines:
        return None
    header = ('# After review, merge the values into the history fields in\n'
              '# src/live_trading_indicators/datasources/ccxt_capabilities.py.\n'
              '# Preserve all manual properties. The checker never applies this fragment.')
    return '\n'.join([header, *sorted(lines)]) + '\n'


def _tape_signature(value):
    return json.dumps(value, sort_keys=True)


def _answer_signature(answer):
    return _tape_signature({'limit': 1, **answer}) if isinstance(answer, dict) else _tape_signature(answer)


def _pair_signature(entry):
    responses = entry.get('responses', [])
    if isinstance(responses, list):
        responses = frozenset(_answer_signature(answer) for answer in responses)
    else:
        responses = _tape_signature(responses)
    settings = {'timeframe_ms': DEFAULT_TIMEFRAME_MS,
                **{key: value for key, value in entry.items() if key != 'responses'}}
    return _tape_signature(settings), responses


def load_tape(path, selected=()):
    document = json.loads(Path(path).read_text(encoding='utf-8'))
    groups = {}
    for entry in document.get('pairs', []):
        key = entry['exchange'], entry['market']
        groups.setdefault(key, []).append(entry)

    pairs = []
    for exchange, market in sorted(set(selected) or groups.keys()):
        pair = {'exchange': exchange, 'market': market, 'client': None}
        entries = groups.get((exchange, market), [])
        if not entries:
            pair['error'] = 'selected pair is missing from the tape'
        else:
            signatures = {_pair_signature(entry) for entry in entries}
            if len(signatures) != 1:
                pair['error'] = 'conflicting tape records for this pair'
            else:
                entry = entries[0]
                try:
                    pair['client'] = TapeClient(entry)
                    pair['timeframe_ms'] = entry.get('timeframe_ms', DEFAULT_TIMEFRAME_MS)
                except ProbeFailure as failure:
                    pair['error'] = str(failure)
        pairs.append(pair)
    return pairs


def select_default_pairs(selected):
    return sorted(set(selected) or HISTORY_CAPABILITIES.keys())


def run(pairs):
    results = []
    for pair in pairs:
        row = {'exchange': pair['exchange'], 'market': pair['market'],
               'full_range': None, 'order': None, 'status': UNKNOWN, 'error': None,
               'previous': None, 'comparison': 'UNVERIFIED', 'domains': [], 'failed_domain': None}
        live = isinstance(pair['client'], LiveClient)
        try:
            if 'error' in pair:
                raise ProbeFailure(UNKNOWN, pair['error'])
            full_range, order, status, error = measure_pair(pair)
            row.update({'full_range': full_range, 'order': order, 'status': status,
                        'error': error})
        except ProbeFailure as failure:
            row.update({'status': failure.kind, 'error': str(failure)})
        except Exception as failure:  # one broken pair never aborts the run
            detail = type(failure).__name__ if live else f'{type(failure).__name__}: {failure}'
            row.update(status=UNKNOWN, error=detail)
        finally:
            if live:
                client = pair['client']
                row['domains'] = list(client.domains)
                if row['status'] in FAILURE_STATUSES or row['error'] is not None:
                    row['failed_domain'] = client.failed_domain
                try:
                    client.close()
                except Exception as failure:
                    row.update(status=UNKNOWN, error=f'could not close CCXT client ({type(failure).__name__})')
        row['previous'], row['comparison'] = compare(row['exchange'], row['market'],
                                                     row['full_range'], row['order'], row['status'])
        results.append(row)
    return sorted(results, key=lambda row: (row['exchange'], row['market']))


def render_console(results, fragment, *, network=False):
    columns = ('exchange', 'market', 'full_range', 'order', 'status', 'comparison', 'error')
    width = {name: len(name) for name in columns}
    for row in results:
        for name in columns:
            width[name] = max(width[name], len(str(row[name])))
    scope = (f'CCXT {ccxt.__version__}. Observations apply to the tested instrument, timeframe and control '
             'windows, including wide windows of about two years. Review reach beyond those windows before '
             'updating the table.')
    print('  '.join(name.upper().ljust(width[name]) for name in columns))
    for row in results:
        print('  '.join(str(row[name]).ljust(width[name]) for name in columns))
    if network:
        domains = {}
        for row in results:
            attempted = ', '.join(row['domains']) or '(no requests attempted)'
            failed = f"; failed request host: {row['failed_domain']}" if row['failed_domain'] else ''
            print(f"{row['exchange']}:{row['market']} [{row['status']}] request hosts: {attempted}{failed}")
            domains.update(dict.fromkeys(row['domains']))
        print('Request hosts (all pairs): ' + (', '.join(domains) or '(none)'))
    print(scope)
    if fragment is None:
        print('HISTORY_CAPABILITIES: no changes proposed.')
    else:
        print('Proposed measured updates for HISTORY_CAPABILITIES:')
        print(fragment, end='')


def _check_json_target(path, parser):
    source = Path(ccxt_capabilities.__file__).resolve()
    if path.resolve() == source or (path.exists() and path.samefile(source)):
        parser.error('--json cannot write to the imported HISTORY_CAPABILITIES module or a file alias')


def _write_report(path, report, parser):
    payload = json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + '\n'
    # Replace the destination entry atomically, so a changed hardlink cannot
    # redirect a write into the imported module's inode.
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        _check_json_target(path, parser)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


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
    if any(len(pair) != 2 or not all(pair) for pair in selected):
        parser.error('--pair requires EXCHANGE:MARKET')
    if args.json is not None:
        _check_json_target(args.json, parser)
    if args.tape:
        pairs = load_tape(args.tape, selected)
    else:
        pairs = [{'exchange': exchange, 'market': market, 'timeframe_ms': DEFAULT_TIMEFRAME_MS,
                  'client': LiveClient(exchange, market)}
                 for exchange, market in select_default_pairs(selected)]

    results = run(pairs)
    fragment = build_fragment(results)
    render_console(results, fragment, network=args.network)

    report = {'ccxt_version': ccxt.__version__, 'results': results}
    if args.json is not None:
        _write_report(args.json, report, parser)
    return 0


if __name__ == '__main__':
    sys.exit(main())
