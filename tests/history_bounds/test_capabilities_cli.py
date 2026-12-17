"""The capabilities checker CLI against the real table and controlled tapes.

One run mixes proven, contradictory, partial, failing and absent rows: NEW,
CHANGED, UNCHANGED and UNVERIFIED must stay distinct, one broken pair never
aborts the others, unanswered probes never become confirmations, ``false``
stays different from ``null``, the module table is never edited, the JSON
report is strict and the manual-merge fragment comes only from fully proven
``NEW``/``CHANGED`` rows and repeats byte for byte.
"""

import ast
import importlib.util
import json
from pathlib import Path

import ccxt
import pytest

from live_trading_indicators.datasources.ccxt_capabilities import (
    HISTORY_CAPABILITIES, HistoryCapabilities, SelectionOrder, market_properties,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRY = REPO_ROOT / 'tools' / 'testing' / 'check_ccxt_capabilities.py'


def load_checker():
    spec = importlib.util.spec_from_file_location('check_ccxt_capabilities', ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = load_checker()

START = checker.WINDOW_START
END = checker.WINDOW_END
TF = checker.DEFAULT_TIMEFRAME_MS


def row(start):
    return [str(start), '100', '104', '98', '102', '7']


def answers(start, end, **overrides):
    entry = {'start': start, 'end': end, 'limit': 1}
    entry.update(overrides)
    return entry


def write_tape(tmp_path, pairs):
    tape = tmp_path / 'observations.json'
    tape.write_text(json.dumps({'pairs': pairs}), encoding='utf-8')
    return tape


def run_checker(tmp_path, pairs):
    report = tmp_path / 'report.json'
    code = checker.main(['--tape', str(write_tape(tmp_path, pairs)), '--json', str(report)])
    return code, json.loads(report.read_text(encoding='utf-8'))


def results_by_key(report):
    return {(entry['exchange'], entry['market']): entry for entry in report['results']}


def test_report_matches_ccxt_and_covers_every_comparison(tmp_path, capsys, monkeypatch):
    partial = sparse_pair('okx', 'forward', clip='near')
    timeout = sparse_pair('gate', 'backward')
    last_probe = next(entry for entry in timeout['responses']
                      if entry['start'] == END and entry['end'] == 2 * END - START + TF)
    last_probe.update(error='timeout', message='controlled offline')
    pairs = [
        sparse_pair('bybit', 'backward'),
        sparse_pair('kucoin', 'forward'),
        sparse_pair('binance', 'backward'),
        partial,
        timeout,
        sparse_pair('huobi', 'backward', clip='interior'),
        {'exchange': 'bitget', 'market': 'spot', 'responses': [
            answers(label, label + TF - 1, rows=[])
            for label in (START, START + TF, END - TF, END)]},
        {'exchange': 'unsupported', 'market': 'spot', 'responses': [
            answers(START, START + TF - 1, error='unsupported')]},
        {'exchange': 'disconnected', 'market': 'spot', 'responses': [
            answers(START, START + TF - 1, error='connection_error')]},
        {'exchange': 'exchange-fail', 'market': 'spot', 'responses': [
            answers(START, START + TF - 1, error='exchange_error')]},
        {'exchange': 'missing', 'market': 'spot', 'responses': []},
    ]
    code, report = run_checker(tmp_path, pairs)
    console = capsys.readouterr().out

    assert code == 0
    assert report['ccxt_version'] == ccxt.__version__
    assert f'CCXT {ccxt.__version__}. Observations apply' in console
    got = results_by_key(report)
    assert got[('bybit', 'spot')]['comparison'] == 'UNCHANGED'
    assert got[('bybit', 'spot')]['status'] == 'ok'
    assert got[('bybit', 'spot')]['previous'] == {'full_range': True, 'order': 'backward'}
    assert got[('kucoin', 'spot')]['comparison'] == 'NEW'
    assert got[('kucoin', 'spot')]['previous'] is None
    assert got[('kucoin', 'spot')]['full_range'] is True
    assert got[('kucoin', 'spot')]['order'] == 'forward'
    assert got[('binance', 'spot')]['comparison'] == 'CHANGED'
    assert got[('binance', 'spot')]['order'] == 'backward'
    assert got[('binance', 'spot')]['previous'] == {'full_range': True, 'order': 'forward'}
    assert got[('okx', 'spot')]['comparison'] == 'UNVERIFIED'
    assert got[('okx', 'spot')]['status'] == 'partial'
    assert got[('gate', 'spot')]['comparison'] == 'UNVERIFIED'
    assert got[('gate', 'spot')]['status'] == 'timeout'
    assert 'controlled offline' in got[('gate', 'spot')]['error']
    assert got[('gate', 'spot')]['order'] == 'backward'
    assert got[('gate', 'spot')]['full_range'] is None
    assert got[('bitget', 'spot')]['status'] == 'insufficient_data'
    assert got[('bitget', 'spot')]['comparison'] == 'UNVERIFIED'
    # false stays distinct from null: the proven uncovered backward route.
    huobi = got[('huobi', 'spot')]
    assert huobi['status'] == 'ok' and huobi['full_range'] is False
    assert huobi['order'] == 'backward' and huobi['comparison'] == 'NEW'
    # One failing pair never hides the other rows, and the console agrees.
    assert len(report['results']) == len(pairs)
    for key, entry in got.items():
        assert entry['exchange'] == key[0] and entry['market'] == key[1]
        assert entry['domains'] == [] and entry['failed_domain'] is None
    assert {entry['status'] for entry in got.values()} == {
        'ok', 'partial', 'unknown', 'insufficient_data', 'unsupported',
        'timeout', 'connection_error', 'exchange_error',
    }
    for line, entry in zip(console.splitlines()[1:1 + len(pairs)], report['results'], strict=True):
        columns = ('exchange', 'market', 'full_range', 'order', 'status', 'comparison', 'error')
        assert line.strip().split(maxsplit=6) == [str(entry[name]) for name in columns]
        if entry['status'] != 'ok':
            assert entry['error'] and entry['comparison'] == 'UNVERIFIED'
    fragment = checker.build_fragment(report['results'])
    assert console.endswith(fragment)
    assert 'gate' not in fragment and 'okx' not in fragment

    for key, order in ((('kucoin', 'spot'), SelectionOrder.FORWARD),
                       (('binance', 'spot'), SelectionOrder.BACKWARD)):
        rules = market_properties(key).selectors
        assert rules.check_route is not None
        new_history = HistoryCapabilities(full_range=True, order=order)
        monkeypatch.setitem(HISTORY_CAPABILITIES, key, new_history)
        assert market_properties(key).history is new_history
        assert market_properties(key).selectors is rules


def test_unanswered_probes_never_propose_table_code(tmp_path, capsys):
    pairs = [
        {'exchange': 'netcoins', 'market': 'spot', 'responses': []},
        sparse_pair('provenplace', 'backward'),
    ]
    _code, report = run_checker(tmp_path, pairs)
    capsys.readouterr()
    got = results_by_key(report)
    assert got[('netcoins', 'spot')]['status'] == 'unknown'
    assert got[('netcoins', 'spot')]['full_range'] is None
    assert got[('netcoins', 'spot')]['order'] is None
    assert got[('provenplace', 'spot')]['comparison'] == 'NEW'

    _code, report = run_checker(tmp_path, pairs)
    fragment = checker.build_fragment(report['results'])
    assert "'provenplace', 'spot'" in fragment
    assert 'netcoins' not in fragment


def test_fragment_is_valid_python_and_deterministic(tmp_path, capsys):
    pairs = [sparse_pair("ku'coin", 'forward'),
             sparse_pair('binance', 'backward'),
             sparse_pair('huobi', 'backward', clip='interior'),
             sparse_pair('bybit', 'backward')]
    run_checker(tmp_path, pairs)
    report = json.loads((tmp_path / 'report.json').read_text(encoding='utf-8'))
    first = checker.build_fragment(report['results'])
    before = (tmp_path / 'report.json').read_bytes()
    first_console = capsys.readouterr().out
    run_checker(tmp_path, list(reversed(pairs)))
    after = (tmp_path / 'report.json').read_bytes()
    assert before == after
    assert capsys.readouterr().out == first_console

    def reject_constant(value):
        pytest.fail(f'non-JSON constant: {value}')

    report = json.loads(after, parse_constant=reject_constant)
    second = checker.build_fragment(report['results'])
    capsys.readouterr()

    assert first == second
    entries = [line for line in first.splitlines() if not line.startswith('#')]
    tree = ast.parse('HISTORY_CAPABILITIES = {\n' + '\n'.join(entries) + '\n}')
    assigned = tree.body[0]
    assert isinstance(assigned, ast.Assign) and len(assigned.value.keys) == 3
    keys = set()
    for key, value in zip(assigned.value.keys, assigned.value.values, strict=True):
        keys.add(ast.literal_eval(key))
        assert value.func.id == 'HistoryCapabilities'
        fields = {keyword.arg: keyword.value for keyword in value.keywords}
        assert isinstance(fields['full_range'], ast.Constant)
        assert (isinstance(fields['order'].value, ast.Name)
                and fields['order'].attr in ('FORWARD', 'BACKWARD'))
        assert fields['order'].value.id == 'SelectionOrder'
        # Only proven NEW/CHANGED rows may appear; the UNCHANGED bybit not.
    assert keys == {("ku'coin", 'spot'), ('binance', 'spot'), ('huobi', 'spot')}


def test_the_checker_never_touches_the_table(tmp_path, capsys):
    before = dict(HISTORY_CAPABILITIES)
    _, report = run_checker(tmp_path, [sparse_pair('binance', 'forward')])
    assert 'no changes proposed' in capsys.readouterr().out
    assert checker.build_fragment(report['results']) is None
    assert HISTORY_CAPABILITIES == before


def test_module_source_bytes_are_stable_across_a_run(tmp_path, capsys):
    module_path = (REPO_ROOT / 'src' / 'live_trading_indicators' / 'datasources' /
                   'ccxt_capabilities.py')
    before = module_path.read_bytes()
    run_checker(tmp_path, [sparse_pair('kucoin', 'forward'),
                           sparse_pair('bybit', 'backward')])
    capsys.readouterr()
    assert module_path.read_bytes() == before


def test_exactly_one_mode_is_required(tmp_path, capsys):
    with pytest.raises(SystemExit) as without:
        checker.main([])
    assert without.value.code != 0
    tape = write_tape(tmp_path, [])
    with pytest.raises(SystemExit) as both:
        checker.main(['--tape', str(tape), '--network'])
    assert both.value.code != 0
    capsys.readouterr()


def test_tape_entries_answer_only_their_own_window(tmp_path, capsys):
    # A transcript row answers the exact (start, end, limit) query it names.
    # A near miss is not guessed around: with the left extreme held under a
    # different limit the forward anchor never forms and nothing is confirmed.
    pairs = [{'exchange': 'puzzler', 'market': 'spot', 'responses': [
        answers(START, END, rows=[row(START)]),
        answers(START, START + TF - 1, limit=2, rows=[row(START)]),
    ]}]
    _code, report = run_checker(tmp_path, pairs)
    capsys.readouterr()
    entry = results_by_key(report)[('puzzler', 'spot')]
    assert entry['status'] == 'unknown'
    assert entry['order'] is None
    assert entry['full_range'] is None
    assert 'missing or invalid' in entry['error'], entry


def test_help_runs_without_any_mode_target(capsys):
    with pytest.raises(SystemExit) as exit_info:
        checker.main(['--help'])
    assert exit_info.value.code == 0
    usage = capsys.readouterr().out
    assert '--tape' in usage and '--network' in usage and '--json' in usage


def test_tape_requires_pair_identity_and_reports_incomplete_windows(tmp_path):
    for broken in [{'market': 'spot'}, {'exchange': 'x'}]:
        with pytest.raises(KeyError):
            checker.load_tape(write_tape(tmp_path, [broken]))

    incomplete = {'exchange': 'x', 'market': 'spot', 'responses': [{'start': 0}]}
    code, report = run_checker(tmp_path, [incomplete, sparse_pair('other', 'forward')])
    assert code == 0
    rows = results_by_key(report)
    assert rows['x', 'spot']['comparison'] == 'UNVERIFIED'
    assert 'integer' in rows['x', 'spot']['error']
    assert rows['other', 'spot']['comparison'] == 'NEW'


def sparse_pair(exchange, order, *, clip=None):
    openings = [START, START + TF, END - TF, END]
    middle = (START + END) // (2 * TF) * TF
    if clip == 'interior':
        openings.append(middle)
    response = []
    windows = [(label, label + TF - 1) for label in openings[:4]]
    windows += [(START, START + 2 * TF - 1), (END - TF, END + TF - 1)]
    windows += [(START, END), (START + 2 * TF, END), (START, END - 2 * TF)]
    span = END - START
    windows += [(START - span, START), (START - span - TF, START),
                (END, END + span), (END, END + span + TF)]
    for start, end in windows:
        visible = [label for label in openings if start <= label <= end]
        if end - start > 10 * TF:
            if clip == 'near':
                visible = [label for label in visible if
                           (label < start + 10 * TF if order == 'forward' else label > end - 10 * TF)]
            elif clip == 'almost-wide':
                visible = [label for label in visible if
                           (label < start + span if order == 'forward' else label > end - span)]
            elif clip == 'interior':
                visible = [label for label in visible if label == middle]
        visible.sort(reverse=order == 'backward')
        response.append(answers(start, end, rows=[row(label) for label in visible[:1]]))
    if clip == 'interior':
        response.append(answers(middle, middle + TF - 1, rows=[row(middle)]))
    return {'exchange': exchange, 'market': 'spot', 'responses': response}


@pytest.mark.parametrize('order', ['forward', 'backward'])
def test_exact_extremes_cannot_distinguish_full_and_clipped_windows(tmp_path, capsys, order):
    full = sparse_pair('full', order)
    clipped = sparse_pair('clipped', order, clip='near')
    witnesses = [(START, END), (START, START + TF - 1), (END, END + TF - 1)]
    for start, end in witnesses:
        def reply(pair):
            return next(entry['rows'] for entry in pair['responses']
                        if (entry['start'], entry['end']) == (start, end))
        assert reply(full) == reply(clipped)

    almost_wide = sparse_pair('almost-wide', order, clip='almost-wide')
    _, report = run_checker(tmp_path, [full, clipped, almost_wide])
    capsys.readouterr()
    got = results_by_key(report)
    assert (got['full', 'spot']['full_range'], got['full', 'spot']['order'],
            got['full', 'spot']['comparison']) == (True, order, 'NEW')
    assert (got['clipped', 'spot']['full_range'], got['clipped', 'spot']['order'],
            got['clipped', 'spot']['status']) == (None, order, 'partial')
    assert got['clipped', 'spot']['comparison'] == 'UNVERIFIED'
    assert (got['almost-wide', 'spot']['full_range'], got['almost-wide', 'spot']['order'],
            got['almost-wide', 'spot']['status']) == (None, order, 'partial')


def test_one_candle_cannot_confirm_either_axis(tmp_path, capsys):
    pair = {'exchange': 'one', 'market': 'spot', 'responses': [
        answers(START, END, rows=[row(START)]),
        answers(START, START + TF - 1, rows=[row(START)]),
        answers(END, END + TF - 1, rows=[]),
    ]}
    _, report = run_checker(tmp_path, [pair])
    capsys.readouterr()
    entry, = report['results']
    assert entry['full_range'] is None and entry['order'] is None, entry
    assert entry['comparison'] == 'UNVERIFIED'
    assert checker.build_fragment(report['results']) is None


@pytest.mark.parametrize('bad_wide', [
    None,
    [],
    [[START, 1, 'nan', 1, 1, 0]],
    [row(START), row(START)],
    [row(START), row(END)],
    [row(END + TF)],                         # out of window
    [row(END)],                              # contradicts both short controls
])
def test_bad_wide_page_preserves_only_independent_order(tmp_path, capsys, bad_wide):
    pair = sparse_pair('broken', 'forward')
    wide = next(entry for entry in pair['responses'] if (entry['start'], entry['end']) == (START, END))
    wide['rows'] = bad_wide
    _, report = run_checker(tmp_path, [pair])
    capsys.readouterr()
    entry, = report['results']
    assert (entry['full_range'], entry['order'], entry['status']) == (None, 'forward', 'partial')
    assert entry['comparison'] == 'UNVERIFIED'
    assert checker.build_fragment(report['results']) is None


@pytest.mark.parametrize('fault,message', [
    ('pair', 'conflicting tape records'), ('window', 'conflicting tape answers'),
    ('fractional', 'integer'), ('boolean', 'integer'), ('missing', 'missing'),
])
def test_bad_tape_key_is_unverified_and_does_not_block_other_pairs(tmp_path, capsys, fault, message):
    entry = sparse_pair('binance', 'backward')
    pairs = [entry, sparse_pair('other', 'forward')]
    if fault == 'pair':
        pairs.append(sparse_pair('binance', 'forward'))
    elif fault == 'window':
        entry['responses'].append(answers(START, END, rows=[row(START)]))
    elif fault == 'fractional':
        entry['responses'][0]['start'] += 0.5
    elif fault == 'boolean':
        entry['responses'][0]['limit'] = True
    else:
        pairs.remove(entry)

    report = tmp_path / 'report.json'

    def replay(items):
        assert checker.main(['--tape', str(write_tape(tmp_path, items)), '--json', str(report),
                             '--pair', 'binance:spot', '--pair', 'other:spot', '--pair', 'binance:spot']) == 0
        return report.read_bytes(), capsys.readouterr().out

    before = replay(pairs)
    entry['responses'].reverse()
    assert replay(pairs[::-1]) == before
    rows = json.loads(before[0])['results']
    assert [row['exchange'] for row in rows] == ['binance', 'other']
    unverified, _ = rows
    assert (unverified['status'], unverified['comparison']) == ('unknown', 'UNVERIFIED')
    assert unverified['full_range'] is None and unverified['order'] is None
    assert unverified['previous'] == {'full_range': True, 'order': 'forward'}
    assert message in unverified['error']
    fragment = checker.build_fragment(rows)
    keys = ast.parse('table = {\n' + fragment + '}').body[0].value.keys
    assert [ast.literal_eval(node) for node in keys] == [('other', 'spot')]


@pytest.mark.parametrize('alias', ['resolved', 'symlink', 'hardlink'])
def test_json_output_cannot_overwrite_the_imported_table(tmp_path, monkeypatch, capsys, alias):
    import os
    import sys

    from live_trading_indicators import datasources

    authority = datasources.ccxt_capabilities
    original = Path(authority.__file__).read_bytes()
    source = tmp_path / 'ccxt_capabilities.py'
    source.write_bytes(original)
    spec = importlib.util.spec_from_file_location(authority.__name__, source)
    private = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, private)
    monkeypatch.setattr(datasources, 'ccxt_capabilities', private)
    spec.loader.exec_module(private)
    local_checker = load_checker()
    target = tmp_path / 'report.json'
    if alias == 'symlink':
        try:
            target.symlink_to(source)
        except OSError as error:
            pytest.skip(f'symlink unavailable: {error}')
    elif alias == 'hardlink':
        os.link(source, target)
    else:
        target = tmp_path / '..' / tmp_path.name / source.name
    tape = write_tape(tmp_path, [sparse_pair('other', 'forward')])
    with pytest.raises(SystemExit) as failed:
        local_checker.main(['--tape', str(tape), '--json', str(target)])
    assert failed.value.code == 2
    assert 'imported HISTORY_CAPABILITIES module' in capsys.readouterr().err
    assert source.read_bytes() == target.read_bytes() == original
    assert Path(authority.__file__).read_bytes() == original


def test_network_cli_reports_only_attempted_hosts(tmp_path, monkeypatch, capsys):
    from urllib.parse import parse_qs, urlsplit

    from requests import Response
    from requests.adapters import BaseAdapter
    from requests.exceptions import ConnectionError, ReadTimeout

    attempts = []
    closed = set()
    probe_windows = []
    catalogue = {'symbols': [{'symbol': 'BTCUSDT', 'baseAsset': 'BTC', 'quoteAsset': 'USDT', 'status': 'TRADING'}]}
    answers_by_window = {(entry['start'], entry['end'], entry['limit']): entry['rows']
                         for entry in sparse_pair('binanceus', 'forward')['responses']}
    sensitive = 'https://user:password@do-not-print.test/private?key=query-secret header-secret'

    class Tape(BaseAdapter):
        def __init__(self, mode):
            self.mode = mode

        def send(self, request, **kwargs):
            url = urlsplit(request.url)
            assert request.headers['X-Test-Key'] == 'header-secret'
            attempts.append((self.mode, url.hostname, url.path))
            if self.mode == 'dns':
                raise ConnectionError(f'Name resolution failed: {sensitive}')
            if url.hostname == 'candles.region.example.test':
                raise ReadTimeout(sensitive)

            response = Response()
            response.request = request
            response.url = request.url
            response.status_code = 200
            response.headers['Content-Type'] = 'application/json'
            if url.path.endswith('/exchangeInfo'):
                payload = catalogue
            elif url.path == '/v5/market/instruments-info':
                assert parse_qs(url.query) == {'category': ['spot']}
                payload = {'retCode': 0, 'retMsg': 'OK', 'result': {'category': 'spot', 'list': [
                    {'symbol': 'BTCUSDT', 'baseCoin': 'BTC', 'quoteCoin': 'USDT', 'status': 'Trading'}]}}
            elif self.mode == 'timeout':
                assert url.path == '/v5/market/kline'
                response.status_code = 302
                response.headers['Location'] = 'https://candles.region.example.test/private?key=query-secret'
                payload = {}
            else:
                assert url.path.endswith('/klines')
                params = parse_qs(url.query)
                assert params['symbol'] == ['BTCUSDT'] and params['interval'] == ['1h']
                key = tuple(int(params[name][0]) for name in ('startTime', 'endTime', 'limit'))
                probe_windows.append(key)
                payload = answers_by_window[key]
            response._content = json.dumps(payload).encode('utf-8')
            return response

        def close(self):
            closed.add(self.mode)

    def factory(exchange_class, mode, host, api_path='/api/v3'):
        def open_exchange():
            exchange = exchange_class({
                'enableRateLimit': False,
                'headers': {'X-Test-Key': 'header-secret'},
                'options': {'fetchMarkets': {'types': ['spot']}},
            })
            exchange.urls['api']['public'] = f'https://{host}{api_path}'
            exchange.session.mount('https://', Tape(mode))
            return exchange

        return open_exchange

    binance = ccxt.binance
    monkeypatch.setattr(ccxt, 'binance', factory(binance, 'dns', 'catalog.dns.example.test'))
    monkeypatch.setattr(ccxt, 'binanceus', factory(ccxt.binanceus, 'ok', 'shared.catalog.example.test'))
    monkeypatch.setattr(ccxt, 'bybit', factory(ccxt.bybit, 'timeout', 'shared.catalog.example.test', ''))
    path = tmp_path / 'network.json'
    before = dict(HISTORY_CAPABILITIES)
    assert checker.main(['--network', '--json', str(path), '--pair', 'binance:spot', '--pair', 'binanceus:spot',
                         '--pair', 'bybit:spot', '--pair', 'no_such_ccxt:spot']) == 0
    captured = capsys.readouterr()
    raw = path.read_text(encoding='utf-8')
    results = results_by_key(json.loads(raw))
    assert [(r['status'], r['comparison'], r['domains'], r['failed_domain']) for r in results.values()] == [
        ('connection_error', 'UNVERIFIED', ['catalog.dns.example.test'], 'catalog.dns.example.test'),
        ('ok', 'NEW', ['shared.catalog.example.test'], None),
        ('timeout', 'UNVERIFIED', ['shared.catalog.example.test', 'candles.region.example.test'],
         'candles.region.example.test'),
        ('unsupported', 'UNVERIFIED', [], None),
    ]
    assert results['binance', 'spot']['previous'] == {'full_range': True, 'order': 'forward'}
    assert results['bybit', 'spot']['previous'] == {'full_range': True, 'order': 'backward'}
    assert closed == {'dns', 'ok', 'timeout'}
    assert attempts[:2] == [('dns', 'catalog.dns.example.test', '/api/v3/exchangeInfo'),
                            ('ok', 'shared.catalog.example.test', '/api/v3/exchangeInfo')]
    # Four pins, two order controls, three wide windows and two far-edge controls.
    assert attempts[2:-3] == [('ok', 'shared.catalog.example.test', '/api/v3/klines')] * 11
    expected = list(answers_by_window)[:11]
    expected[7], expected[8] = expected[8], expected[7]
    assert probe_windows == expected
    assert attempts[-3:] == [('timeout', 'shared.catalog.example.test', '/v5/market/instruments-info'),
                             ('timeout', 'shared.catalog.example.test', '/v5/market/kline'),
                             ('timeout', 'candles.region.example.test', '/private')]

    assert ('binance:spot [connection_error] request hosts: catalog.dns.example.test; '
            'failed request host: catalog.dns.example.test') in captured.out
    assert ('bybit:spot [timeout] request hosts: shared.catalog.example.test, candles.region.example.test; '
            'failed request host: candles.region.example.test') in captured.out
    assert 'no_such_ccxt:spot [unsupported] request hosts: (no requests attempted)' in captured.out
    assert ('Request hosts (all pairs): catalog.dns.example.test, shared.catalog.example.test, '
            'candles.region.example.test') in captured.out
    fragment = checker.build_fragment(list(results.values()))
    assert "('binanceus', 'spot'): HistoryCapabilities(full_range=True, order=SelectionOrder.FORWARD)" in fragment
    assert "('binance', 'spot')" not in fragment and "('bybit', 'spot')" not in fragment
    for secret in ('https://', '/private', 'query-secret', 'header-secret', 'user:password', 'X-Test-Key'):
        assert secret not in captured.out + captured.err + raw
    assert dict(HISTORY_CAPABILITIES) == before

    print(captured.out, end='')
    print(raw, end='')
    print('Transport attempt counts:', {mode: sum(a[0] == mode for a in attempts)
                                        for mode in ('dns', 'ok', 'timeout')})
