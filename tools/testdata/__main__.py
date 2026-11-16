"""Run with python -m tools.testdata. Only acquire may access the network."""

import argparse
from pathlib import Path

from .inventory import inventory
from .prepare import fetch_inputs, import_corpus
from .schema import CorpusError, read_json, validate_corpus, write_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    scan = commands.add_parser('inventory', help='read trusted local archives and statically parse source tests')
    scan.add_argument('--archive', required=True, type=Path)
    scan.add_argument('--source-root', type=Path, default=Path.cwd())
    scan.add_argument('--output', required=True, type=Path)
    fetch = commands.add_parser('acquire', help='EXPLICIT NETWORK: reconstruct inputs using pinned LTI')
    fetch.add_argument('--inventory', required=True, type=Path)
    fetch.add_argument('--source-root', type=Path, default=Path.cwd())
    fetch.add_argument('--cache', required=True, type=Path)
    fetch.add_argument('--output', required=True, type=Path)
    fetch.add_argument('--resume', action='store_true', help='retry unresolved requests in existing output')
    fetch.add_argument('--only', action='append', help='exact legacy filename; repeat for selected requests')
    migrate = commands.add_parser('import', help='offline one-time import of trusted local legacy results')
    migrate.add_argument('--inventory', required=True, type=Path)
    migrate.add_argument('--archive', required=True, type=Path)
    migrate.add_argument('--inputs-index', required=True, type=Path)
    migrate.add_argument('--output', required=True, type=Path)
    migrate.add_argument('--report', required=True, type=Path)
    check = commands.add_parser('validate', help='offline strict validation of a complete corpus')
    check.add_argument('manifest', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'inventory':
            result = inventory(args.archive, args.source_root)
            write_json(args.output, result)
            print(f'{len(result["tests"])} test definitions; {len(result["files"])} archive files')
        elif args.command == 'acquire':
            result = fetch_inputs(read_json(args.inventory), args.output, args.cache, args.source_root,
                                  args.only, args.resume)
            print(f'{len(result["datasets"])} inputs; {len(result["unresolved"])} unresolved')
            return 2 if result['unresolved'] else 0
        elif args.command == 'import':
            result = import_corpus(read_json(args.inventory), args.archive, args.inputs_index, args.output, args.report)
            print(f'{len(result["imported"])} pairs; {len(result["unresolved"])} unresolved')
            return 2 if result['unresolved'] else 0
        else:
            print(validate_corpus(args.manifest))
    except (CorpusError, OSError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
