"""Unpack an Access database from a .zip archive."""

from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager

ACCESS_EXTENSIONS = (".mdb", ".accdb")


class ArchiveError(Exception):
    pass


def is_zip(path: str) -> bool:
    # An Access file can contain zip bytes inside an OLE field, so trust its extension.
    if path.lower().endswith(ACCESS_EXTENSIONS):
        return False
    return zipfile.is_zipfile(path)


def access_members(zf: zipfile.ZipFile) -> list[str]:
    return [
        info.filename for info in zf.infolist()
        if not info.is_dir()
        and info.filename.lower().endswith(ACCESS_EXTENSIONS)
        and not info.filename.startswith("__MACOSX/")
        and not os.path.basename(info.filename).startswith("._")
    ]


@contextmanager
def extracted(zip_path: str, member: str | None = None) -> Iterator[tuple[str, str]]:
    """Extract one Access file from `zip_path` into a temp dir.

    Yields (path to extracted file, member name). The temp dir is removed on exit.
    """
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as e:
        raise ArchiveError(f"{zip_path}: not a valid zip file ({e})") from None
    with zf:
        candidates = access_members(zf)
        if member is None:
            if not candidates:
                raise ArchiveError(f"{zip_path}: no .mdb or .accdb file inside")
            if len(candidates) > 1:
                raise ArchiveError(
                    f"{zip_path} contains several Access files; choose one with --member:\n  "
                    + "\n  ".join(candidates)
                )
            member = candidates[0]
        else:
            # Accept a full path inside the zip, or just the file name if it's unique.
            matches = [c for c in candidates if c == member] or [
                c for c in candidates if os.path.basename(c).lower() == member.lower()
            ]
            if len(matches) != 1:
                found = "\n  ".join(candidates) or "(none)"
                what = "is ambiguous" if matches else "not found"
                raise ArchiveError(f"--member {member!r} {what} in {zip_path}. Access files:\n  {found}")
            member = matches[0]

        tmpdir = tempfile.mkdtemp(prefix="access-to-sqlite-")
        try:
            # Write to a name we control, never the member's path, so a crafted
            # archive can't write outside tmpdir.
            dest = os.path.join(tmpdir, "db" + os.path.splitext(member)[1].lower())
            try:
                with zf.open(member) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
            except RuntimeError as e:  # encrypted member
                raise ArchiveError(f"{zip_path}: can't extract {member}: {e}") from None
            except (zipfile.BadZipFile, NotImplementedError, OSError) as e:
                raise ArchiveError(f"{zip_path}: can't extract {member}: {e}") from None
            yield dest, member
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
