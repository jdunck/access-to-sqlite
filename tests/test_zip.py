import shutil
import sqlite3
import zipfile
from pathlib import Path

import pytest

from access_to_sqlite.archive import ArchiveError, extracted, is_zip
from access_to_sqlite.cli import main

NWIND = Path(__file__).parent / "data" / "nwind.mdb"
needs_nwind = pytest.mark.skipif(
    not NWIND.exists() or not shutil.which("mdb-export"),
    reason="needs mdbtools and tests/data/nwind.mdb",
)


def make_zip(path, members):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def test_picks_single_access_file_and_ignores_junk(tmp_path):
    z = make_zip(tmp_path / "a.zip", {
        "readme.txt": "hi", "__MACOSX/sub/._db.mdb": "x", "sub/DB.MDB": b"payload"})
    assert is_zip(str(z))
    with extracted(str(z)) as (path, member):
        assert member == "sub/DB.MDB"
        assert Path(path).read_bytes() == b"payload"
        tmpdir = Path(path).parent
    assert not tmpdir.exists()  # cleaned up


def test_several_access_files_need_member(tmp_path):
    z = make_zip(tmp_path / "a.zip", {"x/one.mdb": b"1", "two.accdb": b"2"})
    with pytest.raises(ArchiveError, match="--member"):
        with extracted(str(z)):
            pass
    with extracted(str(z), "one.mdb") as (path, member):  # bare name is enough
        assert member == "x/one.mdb" and Path(path).read_bytes() == b"1"
    with pytest.raises(ArchiveError, match="not found"):
        with extracted(str(z), "three.mdb"):
            pass


def test_no_access_file(tmp_path):
    z = make_zip(tmp_path / "a.zip", {"notes.txt": "x"})
    with pytest.raises(ArchiveError, match="no .mdb or .accdb"):
        with extracted(str(z)):
            pass


def test_path_traversal_member_stays_in_tempdir(tmp_path):
    z = make_zip(tmp_path / "a.zip", {"../../evil.mdb": b"x"})
    with extracted(str(z)) as (path, _):
        assert Path(path).name == "db.mdb"
    assert not (tmp_path.parent / "evil.mdb").exists()


@needs_nwind
def test_convert_from_zip(tmp_path):
    z = tmp_path / "backup.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(NWIND, "data/Northwind.mdb")
    assert main([str(z), "-q"]) == 0
    out = tmp_path / "Northwind.sqlite"  # named after the member, next to the zip
    db = sqlite3.connect(out)
    assert db.execute("SELECT count(*) FROM Orders").fetchone()[0] == 830


def test_member_without_zip_is_an_error(tmp_path):
    f = tmp_path / "x.mdb"
    f.write_bytes(b"x")
    assert main([str(f), "--member", "y.mdb", "-q"]) == 2
