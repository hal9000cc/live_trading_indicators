"""Explicit CLI for the maintenance-only historical/current source-context gate.

This command is never part of ordinary pytest collection or session hooks. All
inputs are declared by the caller: a full local runtime revision and, when the
frozen historical pins should be replaced, every replacement explicitly.
Nothing is fetched; missing objects fail with the offending SHA named.
"""

import argparse
from pathlib import Path
import re
import sys

if __package__:
    from .context import ContextError, run_contexts
else:
    from context import ContextError, run_contexts

PIN_NAMES = ('producer', 'processing', 'legacy')


def parse_pins(pairs):
    pins = {}
    for pair in pairs or ():
        name, separator, value = pair.partition('=')
        if not separator or name not in PIN_NAMES or not re.fullmatch('[0-9a-f]{40}', value):
            raise SystemExit(f'invalid --pin {pair!r}; expected {"|".join(PIN_NAMES)}=FULL_SHA')
        pins[name] = value
    return pins or None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-ref', required=True, help='Full existing local commit SHA or HEAD; no fetch')
    parser.add_argument('--report-dir', type=Path, help='External report parent; each invocation creates a fresh child')
    parser.add_argument('--reverse', action='store_true')
    parser.add_argument('--pin', action='append', metavar='NAME=FULL_SHA',
                        help='explicitly replace one declared historical pin; repeatable')
    args = parser.parse_args()
    try:
        report = run_contexts(Path(__file__).resolve().parents[2], args.runtime_ref,
                              report_dir=args.report_dir, reverse=args.reverse,
                              pins=parse_pins(args.pin))
    except ContextError as exc:
        print(f'HARDFAIL: {exc}', file=sys.stderr)
        return 1
    print(f"Source/provenance gate: {report['summary']}; report: {report['identity']['report_dir']}/report.json")
    print('This gate does not establish current indicator correctness or full-project/default success.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
