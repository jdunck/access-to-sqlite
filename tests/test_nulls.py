import os
import sqlite3
import stat

from access_to_sqlite.convert import NULL_SENTINEL, Options, convert
from access_to_sqlite.schema import Column, Table


def fake_mdb_export(tmp_path, monkeypatch, csv_body):
    """Put an `mdb-export` on PATH that prints `csv_body` with N meaning NULL."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    data = tmp_path / "out.csv"
    data.write_text(csv_body.replace("N", NULL_SENTINEL))
    script = bindir / "mdb-export"
    script.write_text(f"#!/bin/sh\ncat '{data}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


def test_null_in_required_text_column_becomes_empty_string(tmp_path, monkeypatch):
    # mdbtools reports zero-length text as NULL; in a NOT NULL column that must be ''.
    fake_mdb_export(tmp_path, monkeypatch, 'id,code,label\n1,"AL","x"\n2,N,N\n')
    t = Table("vs", [Column("id", "Long Integer"),
                     Column("code", "Text", "255", not_null=True),
                     Column("label", "Text", "255")])
    out = tmp_path / "o.sqlite"
    convert("ignored.mdb", str(out), {"vs": t}, Options())
    rows = sqlite3.connect(out).execute("SELECT id, code, label FROM vs ORDER BY id").fetchall()
    assert rows == [(1, "AL", "x"), (2, "", None)]
