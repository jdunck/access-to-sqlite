"""Converts a real Access file. Needs mdbtools and tests/data/nwind.mdb
(from https://github.com/mdbtools/mdbtestdata)."""

import shutil
import sqlite3
from pathlib import Path

import pytest

from access_to_sqlite.cli import main

NWIND = Path(__file__).parent / "data" / "nwind.mdb"

pytestmark = pytest.mark.skipif(
    not NWIND.exists() or not shutil.which("mdb-export"),
    reason="needs mdbtools and tests/data/nwind.mdb",
)


def test_convert_northwind(tmp_path):
    out = tmp_path / "nwind.sqlite"
    assert main([str(NWIND), str(out), "-q"]) == 0
    db = sqlite3.connect(out)
    counts = {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
              for t in ("Orders", "Order Details", "Employees", "Umsätze")}
    assert counts == {"Orders": 830, "Order Details": 2155, "Employees": 9, "Umsätze": 830}
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    # NULL stays NULL, not ''
    assert db.execute("SELECT count(*) FROM Orders WHERE ShipRegion IS NULL").fetchone()[0] == 507
    assert db.execute("SELECT count(*) FROM Orders WHERE ShipRegion = ''").fetchone()[0] == 0
    # types
    row = db.execute("SELECT typeof(OrderDate), OrderDate FROM Orders WHERE OrderID = 10330").fetchone()
    assert row == ("text", "1994-11-16 00:00:00")
    assert db.execute("SELECT typeof(Picture) FROM Categories LIMIT 1").fetchone()[0] == "blob"
    assert db.execute("SELECT Discontinued FROM Products WHERE ProductID = 5").fetchone()[0] == 1


def test_table_selection_and_no_overwrite(tmp_path):
    out = tmp_path / "x.sqlite"
    assert main([str(NWIND), str(out), "-q", "-t", "orders", "-t", "Customers"]) == 0
    db = sqlite3.connect(out)
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert names == {"Orders", "Customers"}
    db.close()
    assert main([str(NWIND), str(out), "-q"]) == 2  # exists, no --force
