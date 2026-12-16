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
import tempfile
from pathlib import Path

import ccxt
import pytest

from live_trading_indicators.datasources.ccxt_capabilities import HISTORY_CAPABILITIES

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


def forward_pair(exchange, market):
    # The limit=1 page anchors at the left edge and the opposite extreme is
    # also reachable: full range, forward order.
    return {'exchange': exchange, 'market': market, 'responses': [
        answers(START, END, rows=[row(START)]),
        answers(START, START + TF - 1, rows=[row(START)]),
        answers(END, END + TF - 1, rows=[row(END)]),
    ]}


def backward_pair(exchange, market, *, left_rows):
    # The page anchors at the right edge; the left extreme decides coverage.
    return {'exchange': exchange, 'market': market, 'responses': [
        answers(START, END, rows=[row(END)]),
        answers(START, START + TF - 1, rows=left_rows),
        answers(END, END + TF - 1, rows=[row(END)]),
    ]}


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


def test_report_matches_ccxt_and_covers_every_comparison(tmp_path, capsys):
    pairs = [
        backward_pair('bybit', 'spot', left_rows=[row(START)]),   # matches the table
        forward_pair('kucoin', 'spot'),                           # proven, not declared
        backward_pair('binance', 'spot', left_rows=[row(START)]),  # contradicts the table
        {'exchange': 'okx', 'market': 'spot', 'responses': [       # order seen, coverage open
            answers(START, END, rows=[row(START)]),
            answers(START, START + TF - 1, rows=[row(START)]),
        ]},
        {'exchange': 'gate', 'market': 'spot', 'responses': [
            answers(START, END, error='timeout', message='controlled offline')]},
        {'exchange': 'bitget', 'market': 'spot', 'responses': [
            answers(START, END, rows=[]),
            answers(START, START + TF - 1, rows=[]),
            answers(END, END + TF - 1, rows=[])]},
        backward_pair('huobi', 'spot', left_rows=[]),              # proven full_range False
    ]
    code, report = run_checker(tmp_path, pairs)
    console = capsys.readouterr().out

    assert code == 0
    assert report['ccxt_version'] == ccxt.__version__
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
    assert 'UNCHANGED' in console and 'NEW' in console and 'UNVERIFIED' in console


def test_unanswered_probes_never_propose_table_code(tmp_path, capsys):
    pairs = [
        {'exchange': 'netcoins', 'market': 'spot', 'responses': []},
        backward_pair('provenplace', 'spot', left_rows=[row(START)]),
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
    pairs = [forward_pair('kucoin', 'spot'),
             backward_pair('binance', 'spot', left_rows=[row(START)]),
             backward_pair('huobi', 'spot', left_rows=[]),
             backward_pair('bybit', 'spot', left_rows=[row(START)])]
    run_checker(tmp_path, pairs)
    report = json.loads((tmp_path / 'report.json').read_text(encoding='utf-8'))
    first = checker.build_fragment(report['results'])
    run_checker(tmp_path, pairs)
    report = json.loads((tmp_path / 'report.json').read_text(encoding='utf-8'))
    second = checker.build_fragment(report['results'])
    capsys.readouterr()

    assert first == second
    entries = [line for line in first.splitlines() if not line.startswith('#')]
    tree = ast.parse('HISTORY_CAPABILITIES = {\n' + '\n'.join(entries) + '\n}')
    assigned = tree.body[0]
    assert isinstance(assigned, ast.Assign) and len(assigned.value.keys) == 3
    for key, value in zip(assigned.value.keys, assigned.value.values):
        exchange, market = ast.literal_eval(key)
        fields = {keyword.arg: keyword.value for keyword in value.keywords}
        assert isinstance(fields['full_range'], ast.Constant)
        assert (isinstance(fields['order'].value, ast.Name)
                and fields['order'].attr in ('FORWARD', 'BACKWARD'))
        assert fields['order'].value.id == 'SelectionOrder'
        # Only proven NEW/CHANGED rows may appear; the UNCHANGED bybit not.
        assert (exchange, market) in {('kucoin', 'spot'), ('binance', 'spot'),
                                      ('huobi', 'spot')}


def test_the_checker_never_touches_the_table(tmp_path, capsys):
    before = dict(HISTORY_CAPABILITIES)
    run_checker(tmp_path, [forward_pair('binance', 'spot')])
    capsys.readouterr()
    assert HISTORY_CAPABILITIES == before


def test_module_source_bytes_are_stable_across_a_run(tmp_path, capsys):
    module_path = (REPO_ROOT / 'src' / 'live_trading_indicators' / 'datasources' /
                   'ccxt_capabilities.py')
    before = module_path.read_bytes()
    run_checker(tmp_path, [forward_pair('kucoin', 'spot'),
                           backward_pair('bybit', 'spot', left_rows=[row(START)])])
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
    assert any('neither surveyed extreme' in note for note in entry['notes']), entry['notes']


def test_help_runs_without_any_mode_target(capsys):
    with pytest.raises(SystemExit) as exit_info:
        checker.main(['--help'])
    assert exit_info.value.code == 0
    usage = capsys.readouterr().out
    assert '--tape' in usage and '--network' in usage and '--json' in usage


def test_pattern_guards_only_the_expected_spellings():
    # The tape loader must reject structurally broken transcripts loudly and
    # never invent a client or answers for them.
    for broken in [{'market': 'spot'}, {'exchange': 'x'},
                   {'exchange': 'x', 'market': 'spot', 'responses': [{'start': 0}]}]:
        document = {'pairs': [broken]}
        handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
        try:
            handle.write(json.dumps(document))
            handle.close()
            with pytest.raises((KeyError, TypeError, ValueError)):
                checker.load_tape(Path(handle.name))
        finally:
            Path(handle.name).unlink(missing_ok=True)
