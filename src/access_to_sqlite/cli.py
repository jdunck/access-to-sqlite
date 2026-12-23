from __future__ import annotations

import argparse
import os
import sys
import time

from .archive import ArchiveError, extracted, is_zip
from .convert import Options, build_ddl, convert
from .schema import MdbToolsError, read_schema, require_mdbtools


EXAMPLES = """\
examples:
  access-to-sqlite Northwind.mdb                  writes Northwind.sqlite
  access-to-sqlite db.accdb out.sqlite --force    overwrite out.sqlite
  access-to-sqlite db.mdb --list                  list tables
  access-to-sqlite db.mdb --print-schema          show SQLite DDL only
  access-to-sqlite db.mdb -t Orders -x Logs       pick / skip tables
  access-to-sqlite backup.zip                     convert the .mdb/.accdb inside
  access-to-sqlite backup.zip --member Sales.mdb  pick one if the zip has several
"""


class HelpOnErrorParser(argparse.ArgumentParser):
    """On a usage error, print the full help (not just the usage line)."""

    def error(self, message: str):
        self.print_help(sys.stderr)
        self.exit(2, f"\n{self.prog}: error: {message}\n")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = HelpOnErrorParser(
        prog="access-to-sqlite",
        description="Convert a Microsoft Access database (.mdb/.accdb, or a .zip containing one) to SQLite.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("input", help="Access database file (.mdb or .accdb), or a .zip containing one")
    p.add_argument("output", nargs="?",
                   help="SQLite file to create (default: input name with .sqlite)")
    p.add_argument("-m", "--member", metavar="NAME",
                   help="Access file to use when the input zip contains several")
    p.add_argument("-t", "--table", action="append", default=[], metavar="NAME",
                   help="only convert this table (repeatable)")
    p.add_argument("-x", "--exclude", action="append", default=[], metavar="NAME",
                   help="skip this table (repeatable)")
    p.add_argument("-f", "--force", action="store_true",
                   help="overwrite the output file if it exists")
    p.add_argument("--schema-only", action="store_true",
                   help="create tables and indexes but copy no rows")
    p.add_argument("--print-schema", action="store_true",
                   help="print the generated SQLite DDL and exit")
    p.add_argument("--list", action="store_true",
                   help="list the tables in the Access database and exit")
    p.add_argument("--no-indexes", action="store_true", help="don't create indexes")
    p.add_argument("--no-foreign-keys", action="store_true",
                   help="don't create foreign key constraints")
    p.add_argument("--no-defaults", action="store_true",
                   help="don't carry over column default values")
    p.add_argument("-q", "--quiet", action="store_true", help="only print errors")
    return p.parse_args(argv)


def select_tables(all_tables: dict, include: list[str], exclude: list[str]) -> dict:
    by_lower = {n.lower(): n for n in all_tables}
    unknown = [n for n in include + exclude if n.lower() not in by_lower]
    if unknown:
        raise SystemExit(
            f"error: no such table(s): {', '.join(unknown)}\n"
            f"available: {', '.join(all_tables)}"
        )
    keep = {by_lower[n.lower()] for n in include} if include else set(all_tables)
    keep -= {by_lower[n.lower()] for n in exclude}
    return {n: t for n, t in all_tables.items() if n in keep}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    log = (lambda _m: None) if args.quiet else (lambda m: print(m, file=sys.stderr))

    if not os.path.isfile(args.input):
        print(f"error: {args.input}: no such file", file=sys.stderr)
        return 2

    if not is_zip(args.input):
        if args.member:
            print("error: --member only applies to .zip input", file=sys.stderr)
            return 2
        default_output = os.path.splitext(args.input)[0] + ".sqlite"
        return run(args, args.input, args.input, default_output, log)

    try:
        with extracted(args.input, args.member) as (path, member):
            # Name the output after the database inside, next to the zip.
            stem = os.path.splitext(os.path.basename(member))[0]
            default_output = os.path.join(os.path.dirname(args.input), stem + ".sqlite")
            return run(args, path, f"{args.input}:{member}", default_output, log)
    except ArchiveError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def run(args: argparse.Namespace, access_path: str, display_name: str,
        default_output: str, log) -> int:
    try:
        require_mdbtools()
        tables = read_schema(access_path)
    except MdbToolsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if args.list:
        for name, t in tables.items():
            print(f"{name}\t{len(t.columns)} columns")
        return 0

    tables = select_tables(tables, args.table, args.exclude)
    if not tables:
        print("error: no tables selected", file=sys.stderr)
        return 2

    opts = Options(indexes=not args.no_indexes,
                   foreign_keys=not args.no_foreign_keys,
                   defaults=not args.no_defaults)

    if args.print_schema:
        for stmt in build_ddl(tables, opts):
            print(stmt + ";\n")
        return 0

    output = args.output or default_output
    if os.path.exists(output) and not args.force:
        print(f"error: {output} already exists (use --force to overwrite)", file=sys.stderr)
        return 2

    start = time.monotonic()
    log(f"Converting {display_name} -> {output}")
    try:
        report = convert(access_path, output, tables, opts,
                         schema_only=args.schema_only, progress=log)
    except MdbToolsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130

    for w in report.warnings:
        print(f"warning: {w}", file=sys.stderr)
    log(f"Done: {len(tables)} tables, {sum(report.rows.values())} rows "
        f"in {time.monotonic() - start:.1f}s")
    return 0
