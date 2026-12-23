"""Read an Access database's schema via mdbtools.

mdbtools can emit DDL for several backends, but none of them is complete on
its own:

* the ``access`` backend preserves real names and native Access column types,
  NOT NULL and defaults, but omits keys and indexes;
* the ``postgres`` backend includes primary keys, indexes and foreign keys,
  but lowercases most identifiers.

We parse both and merge them, mapping lowercased names back to the real ones
(Access identifiers are case-insensitive, so this is unambiguous).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field


class MdbToolsError(RuntimeError):
    pass


@dataclass
class Column:
    name: str
    access_type: str  # e.g. "Long Integer", "Text", "Currency"
    size: str | None = None  # e.g. "50" for Text (50), "18,4" for Numeric
    not_null: bool = False
    default: str | None = None  # raw Access default expression


@dataclass
class Index:
    columns: list[str]
    unique: bool = False


@dataclass
class ForeignKey:
    columns: list[str]
    ref_table: str
    ref_columns: list[str]
    on_update: str | None = None
    on_delete: str | None = None


@dataclass
class Table:
    name: str
    columns: list[Column] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    indexes: list[Index] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)

    def column(self, name: str) -> Column | None:
        lname = name.lower()
        for c in self.columns:
            if c.name.lower() == lname:
                return c
        return None


def require_mdbtools() -> None:
    missing = [t for t in ("mdb-schema", "mdb-tables", "mdb-export") if not shutil.which(t)]
    if missing:
        raise MdbToolsError(
            f"mdbtools not found (missing: {', '.join(missing)}). "
            "Install it with `brew install mdbtools` (macOS) or "
            "`apt install mdbtools` (Debian/Ubuntu)."
        )


def run_mdb(args: list[str]) -> str:
    proc = subprocess.run(args, capture_output=True)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise MdbToolsError(f"{args[0]} failed (exit {proc.returncode}): {err}")
    return proc.stdout.decode("utf-8", "replace")


def list_tables(path: str) -> list[str]:
    out = run_mdb(["mdb-tables", "-1", path])
    return [line for line in out.splitlines() if line.strip()]


def read_schema(path: str) -> dict[str, Table]:
    """Return {table name: Table} for all user tables, in database order."""
    access_ddl = run_mdb(
        ["mdb-schema", "--not-null", "--default-values", "--no-indexes",
         "--no-relations", "--no-comments", "--no-drop-table", path, "access"]
    )
    tables = parse_access_ddl(access_ddl)
    pg_ddl = run_mdb(
        ["mdb-schema", "--indexes", "--relations", "--no-comments",
         "--no-drop-table", path, "postgres"]
    )
    apply_postgres_ddl(tables, pg_ddl)
    return tables


# --- access backend -------------------------------------------------------

_CREATE_ACCESS = re.compile(r"^CREATE TABLE \[(.*)\]\s*$")
_COLUMN_ACCESS = re.compile(r"^\s+\[(.*?)\]\s+(.*?)\s*$")
_TYPE_SIZE = re.compile(r"^(.*?)\s*\(([\d,\s]+)\)$")


def parse_access_ddl(ddl: str) -> dict[str, Table]:
    tables: dict[str, Table] = {}
    current: Table | None = None
    for line in ddl.splitlines():
        if line.startswith("--"):
            continue
        m = _CREATE_ACCESS.match(line)
        if m:
            current = Table(m.group(1))
            tables[current.name] = current
            continue
        if current is None:
            continue
        if line.startswith(");"):
            current = None
            continue
        m = _COLUMN_ACCESS.match(line)
        if m:
            current.columns.append(_parse_access_column(m.group(1), m.group(2)))
    return tables


def _parse_access_column(name: str, spec: str) -> Column:
    if spec.endswith(","):
        spec = spec[:-1].rstrip()
    default = None
    idx = spec.find(" DEFAULT ")
    if idx != -1:
        default = spec[idx + len(" DEFAULT "):].strip()
        spec = spec[:idx].rstrip()
    not_null = spec.endswith(" NOT NULL")
    if not_null:
        spec = spec[: -len(" NOT NULL")].rstrip()
    size = None
    m = _TYPE_SIZE.match(spec)
    if m:
        spec, size = m.group(1).strip(), m.group(2).replace(" ", "")
    return Column(name=name, access_type=spec, size=size, not_null=not_null, default=default)


# --- postgres backend -----------------------------------------------------

_QID = r'"((?:[^"]|"")*)"'
_QID_RE = re.compile(_QID)
_INDEX_PG = re.compile(
    rf"^CREATE (UNIQUE )?INDEX {_QID} ON {_QID} \((.*)\);\s*$"
)
_PK_PG = re.compile(
    rf"^ALTER TABLE {_QID} ADD CONSTRAINT {_QID} PRIMARY KEY \((.*)\);\s*$"
)
_FK_PG = re.compile(
    rf"^ALTER TABLE {_QID} ADD CONSTRAINT {_QID} FOREIGN KEY \((.*?)\) "
    rf"REFERENCES {_QID}\s*\((.*?)\)(.*);\s*$"
)
_ACTION_RE = re.compile(r"ON (UPDATE|DELETE) (CASCADE|SET NULL|SET DEFAULT|RESTRICT|NO ACTION)")


def _unq(s: str) -> str:
    return s.replace('""', '"')


def _id_list(s: str) -> list[str]:
    return [_unq(m.group(1)) for m in _QID_RE.finditer(s)]


def apply_postgres_ddl(tables: dict[str, Table], ddl: str) -> None:
    by_lower = {name.lower(): t for name, t in tables.items()}

    def table(name: str) -> Table | None:
        return tables.get(name) or by_lower.get(name.lower())

    def real_cols(t: Table, names: list[str]) -> list[str] | None:
        cols = [t.column(n) for n in names]
        if any(c is None for c in cols):
            return None
        return [c.name for c in cols]  # type: ignore[union-attr]

    for line in ddl.splitlines():
        m = _INDEX_PG.match(line)
        if m:
            t = table(_unq(m.group(3)))
            cols = real_cols(t, _id_list(m.group(4))) if t else None
            if t and cols:
                t.indexes.append(Index(cols, unique=bool(m.group(1))))
            continue
        m = _PK_PG.match(line)
        if m:
            t = table(_unq(m.group(1)))
            cols = real_cols(t, _id_list(m.group(3))) if t else None
            if t and cols:
                t.primary_key = cols
            continue
        m = _FK_PG.match(line)
        if m:
            t = table(_unq(m.group(1)))
            rt = table(_unq(m.group(4)))
            if not (t and rt):
                continue
            cols = real_cols(t, _id_list(m.group(3)))
            rcols = real_cols(rt, _id_list(m.group(5)))
            if not (cols and rcols):
                continue
            actions = dict(_ACTION_RE.findall(m.group(6)))
            t.foreign_keys.append(
                ForeignKey(cols, rt.name, rcols,
                           on_update=actions.get("UPDATE"),
                           on_delete=actions.get("DELETE"))
            )
