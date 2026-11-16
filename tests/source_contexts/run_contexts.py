"""Explicit CLI for the test-only historical/current source-context gate."""

import argparse
from pathlib import Path
import sys

if __package__:
    from .context import ContextError, run_contexts
else:
    from context import ContextError, run_contexts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-ref', required=True, help='Full existing local commit SHA or HEAD; no fetch')
    parser.add_argument('--report-dir', type=Path, help='External report parent; each invocation creates a fresh child')
    parser.add_argument('--reverse', action='store_true')
    args = parser.parse_args()
    try:
        report = run_contexts(Path(__file__).resolve().parents[2], args.runtime_ref,
                              report_dir=args.report_dir, reverse=args.reverse)
    except ContextError as exc:
        print(f'HARDFAIL: {exc}', file=sys.stderr)
        return 1
    print(f"Source/provenance gate: {report['summary']}; report: {report['identity']['report_dir']}/report.json")
    print('This gate does not establish current indicator correctness or full-project/default success.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
