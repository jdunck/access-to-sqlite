"""Generate SQLite DDL from a parsed Access schema and copy the data across."""

from __future__ import annotations

import csv
import io
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from .schema import MdbToolsError, Table

# Marker mdb-export writes for NULL, so NULL can be told apart from ''.
NULL_SENTINEL = "\x1b__access_to_sqlite_NULL__\x1b"
DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
BATCH_SIZE = 5000

csv.field_size_limit(sys.maxsize)

_INTEGER = {"boolean", "byte", "integer", "long integer"}
_REAL = {"single", "double"}
_NUMERIC = {"currency", "numeric"}
_DATETIME = {"datetime"}
_BLOB = {"ole", "binary"}


def sqlite_type(access_type: str) -> str:
    t = access_type.lower()
    if t in _INTEGER:
        return "INTEGER"
    if t in _REAL:
        return "REAL"
    if t in _NUMERIC:
        return "NUMERIC"
    if t in _DATETIME:
        return "DATETIME"  # stored as ISO-8601 text
    if t in _BLOB:
        return "BLOB"
    return "TEXT"  # Text, Memo/Hyperlink, Replication ID, anything unknown


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


_NUMBER = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def translate_default(expr: str | None, access_type: str) -> str | None:
    """Translate an Access default expression to SQLite, or None if we can't."""
    if expr is None:
        return None
    e = expr.strip()
    if e.startswith("="):
        e = e[1:].strip()
    low = e.lower()
    if _NUMBER.match(e):
        return e
    if low in ("yes", "true", "on"):
        return "1"
    if low in ("no", "false", "off"):
        return "0"
    if low in ("now()", "now"):
        return "CURRENT_TIMESTAMP"
    if low in ("date()", "date"):
        return "CURRENT_DATE"
    if low in ("time()", "time"):
        return "CURRENT_TIME"
    if len(e) >= 2 and e[0] == e[-1] and e[0] in "\"'":
        inner = e[1:-1]
        if e[0] == '"':
            inner = inner.replace('""', '"')
        return "'" + inner.replace("'", "''") + "'"
    return None


class ConversionError(MdbToolsError):
    pass


@dataclass
class Options:
    indexes: bool = True
    foreign_keys: bool = True
    defaults: bool = True


@dataclass
class Report:
    rows: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def build_ddl(tables: dict[str, Table], opts: Options, warnings: list[str] | None = None) -> list[str]:
    """Return SQLite statements creating the given tables (and indexes)."""
    warn = warnings.append if warnings is not None else (lambda _m: None)
    stmts: list[str] = []
    used_index_names: set[str] = set()
    for t in tables.values():
        lines = []
        rowid_pk = (
            len(t.primary_key) == 1
            and (pkcol := t.column(t.primary_key[0])) is not None
            and sqlite_type(pkcol.access_type) == "INTEGER"
        )
        for c in t.columns:
            parts = [quote(c.name), sqlite_type(c.access_type)]
            if rowid_pk and c.name == t.primary_key[0]:
                parts.append("PRIMARY KEY")
            elif c.not_null:
                parts.append("NOT NULL")
            if opts.defaults and c.default is not None:
                d = translate_default(c.default, c.access_type)
                if d is None:
                    warn(f"{t.name}.{c.name}: dropped untranslatable default {c.default!r}")
                else:
                    parts.append(f"DEFAULT {d}")
            lines.append("    " + " ".join(parts))
        if t.primary_key and not rowid_pk:
            lines.append(f"    PRIMARY KEY ({', '.join(map(quote, t.primary_key))})")
        if opts.foreign_keys:
            for fk in t.foreign_keys:
                if fk.ref_table not in tables:
                    warn(f"{t.name}: skipped foreign key to excluded table {fk.ref_table!r}")
                    continue
                clause = (
                    f"    FOREIGN KEY ({', '.join(map(quote, fk.columns))}) "
                    f"REFERENCES {quote(fk.ref_table)} ({', '.join(map(quote, fk.ref_columns))})"
                )
                if fk.on_update:
                    clause += f" ON UPDATE {fk.on_update}"
                if fk.on_delete:
                    clause += f" ON DELETE {fk.on_delete}"
                lines.append(clause)
        stmts.append(f"CREATE TABLE {quote(t.name)} (\n" + ",\n".join(lines) + "\n)")

        if opts.indexes:
            seen: set[tuple[str, ...]] = set()
            for idx in t.indexes:
                key = tuple(idx.columns)
                if key in seen or list(key) == t.primary_key:
                    continue
                seen.add(key)
                base = re.sub(r"\W+", "_", f"{t.name}_{'_'.join(idx.columns)}_idx")
                name, n = base, 2
                while name.lower() in used_index_names:
                    name, n = f"{base}{n}", n + 1
                used_index_names.add(name.lower())
                stmts.append(
                    f"CREATE {'UNIQUE ' if idx.unique else ''}INDEX {quote(name)} "
                    f"ON {quote(t.name)} ({', '.join(map(quote, idx.columns))})"
                )
    return stmts


def _converter(access_type: str) -> Callable[[str], Any]:
    st = sqlite_type(access_type)
    if st == "INTEGER":
        return int
    if st == "REAL":
        return float
    if st == "BLOB":
        return bytes.fromhex
    # NUMERIC: pass the exact decimal text and let SQLite's affinity store it.
    return str


def export_rows(mdb_path: str, table: Table, warnings: list[str]) -> Iterable[tuple]:
    """Yield converted rows of `table`, streamed from mdb-export."""
    with tempfile.TemporaryFile() as errf:
        proc = subprocess.Popen(
            ["mdb-export", "-0", NULL_SENTINEL, "-D", DATETIME_FORMAT,
             "-T", DATETIME_FORMAT, "-b", "hex", mdb_path, table.name],
            stdout=subprocess.PIPE, stderr=errf,
        )
        assert proc.stdout is not None
        text = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace", newline="")
        try:
            reader = csv.reader(text)
            header = next(reader, None)
            if header is None:
                header = []
            cols = [table.column(h) for h in header]
            if any(c is None for c in cols):
                raise MdbToolsError(f"{table.name}: export header {header} does not match schema")
            convs = [_converter(c.access_type) for c in cols]  # type: ignore[union-attr]
            # mdbtools reports zero-length text as NULL. Access forbids NULL in a
            # required (NOT NULL) column, so there a NULL must really be ''.
            nulls = [
                "" if c.not_null and sqlite_type(c.access_type) == "TEXT" else None  # type: ignore[union-attr]
                for c in cols
            ]
            bad = 0
            for rec in reader:
                row = []
                for i, v in enumerate(rec):
                    if v == NULL_SENTINEL:
                        row.append(nulls[i])
                        continue
                    try:
                        row.append(convs[i](v))
                    except ValueError:
                        bad += 1
                        row.append(v)  # keep raw text rather than lose data
                yield tuple(row)
            if bad:
                warnings.append(f"{table.name}: {bad} value(s) stored as raw text (type conversion failed)")
        finally:
            text.close()
            rc = proc.wait()
        if rc != 0:
            errf.seek(0)
            err = errf.read().decode("utf-8", "replace").strip()
            raise MdbToolsError(f"mdb-export failed on {table.name!r} (exit {rc}): {err}")


def convert(
    mdb_path: str,
    out_path: str,
    tables: dict[str, Table],
    opts: Options,
    schema_only: bool = False,
    progress: Callable[[str], None] | None = None,
) -> Report:
    """Write `tables` from `mdb_path` into a new SQLite database at `out_path`.

    The database is built in a temp file next to `out_path` and moved into
    place only on success, so a failed run never leaves a partial file.
    """
    report = Report()
    say = progress or (lambda _m: None)
    out_dir = os.path.dirname(os.path.abspath(out_path))
    fd, tmp = tempfile.mkstemp(prefix=".access-to-sqlite-", suffix=".tmp", dir=out_dir)
    os.close(fd)
    try:
        conn = sqlite3.connect(tmp)
        try:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            # Tables, without indexes first: loading is faster without them.
            ddl = build_ddl(tables, opts, report.warnings)
            index_ddl = [s for s in ddl if not s.startswith("CREATE TABLE")]
            with conn:
                for s in ddl:
                    if s.startswith("CREATE TABLE"):
                        conn.execute(s)
            if not schema_only:
                for t in tables.values():
                    sql = (
                        f"INSERT INTO {quote(t.name)} "
                        f"({', '.join(quote(c.name) for c in t.columns)}) "
                        f"VALUES ({', '.join('?' for _ in t.columns)})"
                    )
                    count = 0
                    batch: list[tuple] = []
                    try:
                        with conn:
                            for row in export_rows(mdb_path, t, report.warnings):
                                batch.append(row)
                                if len(batch) >= BATCH_SIZE:
                                    conn.executemany(sql, batch)
                                    count += len(batch)
                                    batch.clear()
                            if batch:
                                conn.executemany(sql, batch)
                                count += len(batch)
                    except sqlite3.IntegrityError as e:
                        raise ConversionError(
                            f"table {t.name!r}: {e}. The source data breaks a constraint "
                            "declared in the Access schema; retry with --exclude "
                            f"{t.name!r} to skip this table."
                        ) from None
                    report.rows[t.name] = count
                    say(f"  {t.name}: {count} rows")
            with conn:
                for s in index_ddl:
                    try:
                        conn.execute(s)
                    except sqlite3.IntegrityError as e:
                        report.warnings.append(f"skipped index ({e}): {s}")
            if opts.foreign_keys and not schema_only:
                bad = conn.execute("PRAGMA foreign_key_check").fetchall()
                if bad:
                    report.warnings.append(
                        f"{len(bad)} row(s) violate foreign keys "
                        "(run `PRAGMA foreign_key_check` on the output for details)"
                    )
        finally:
            conn.close()
        os.replace(tmp, out_path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return report
