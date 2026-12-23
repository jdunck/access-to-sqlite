# access-to-sqlite

Convert a Microsoft Access database (`.mdb`, `.accdb`, or a `.zip` containing
one) to SQLite, keeping column types, primary keys, indexes, foreign keys and
defaults.

## Requirements

- [mdbtools](https://github.com/mdbtools/mdbtools): `brew install mdbtools` / `apt install mdbtools`
- Python 3.10+ (no Python dependencies)

## Install

```sh
uv tool install .            # puts access-to-sqlite on your PATH
uv run access-to-sqlite ...  # or run from the repo
```

## Usage

```sh
access-to-sqlite Northwind.mdb                  # -> Northwind.sqlite
access-to-sqlite db.accdb out.sqlite --force    # overwrite existing output
access-to-sqlite db.mdb --list                  # list tables
access-to-sqlite db.mdb --print-schema          # print the SQLite DDL, write nothing
access-to-sqlite db.mdb -t Orders -t Customers  # only these tables
access-to-sqlite db.mdb -x "Big Log Table"      # all tables except this one
access-to-sqlite backup.zip                     # convert the Access file inside
access-to-sqlite backup.zip -m Sales.mdb        # pick one if the zip holds several
```

Other flags: `--schema-only`, `--no-indexes`, `--no-foreign-keys`,
`--no-defaults`, `-q`. See `access-to-sqlite -h`.

- Output is written to a temp file and moved into place only on success.
- A zip is extracted to a temp directory and deleted afterwards. The default
  output is named after the file inside and placed next to the zip.

## Type mapping

| Access                      | SQLite     | Notes |
|-----------------------------|------------|-------|
| Byte, Integer, Long Integer | `INTEGER`  | A single-column integer primary key becomes `INTEGER PRIMARY KEY` |
| Yes/No                      | `INTEGER`  | 0 / 1 |
| Single, Double              | `REAL`     | |
| Currency, Decimal           | `NUMERIC`  | SQLite stores these as integer or float, so very precise values can lose digits |
| Date/Time                   | `DATETIME` | Text: `YYYY-MM-DD HH:MM:SS` |
| Text, Memo, Hyperlink, GUID | `TEXT`     | |
| OLE Object, Binary          | `BLOB`     | Raw bytes, including OLE headers |

Defaults with a SQLite equivalent (numbers, strings, `Yes`/`No`, `Now()`,
`Date()`) are kept; others are dropped with a warning.

## Empty text vs. NULL

mdbtools reports zero-length text as NULL. In required (`NOT NULL`) text
columns this tool stores `''` instead, since Access can't hold NULL there. In
optional columns, empty text and NULL can't be told apart, and both become NULL.

## Limitations

- Only tables are converted: no queries, forms, reports, macros or VBA.
- Validation rules aren't carried over.
- Attachment and multi-value fields depend on mdbtools and may not export.
- For old Jet 3 files with a non-Latin-1 codepage, set `MDB_JET3_CHARSET`
  (e.g. `cp1251`).

## Development

```sh
uv run pytest
```

The end-to-end tests need mdbtools and `tests/data/nwind.mdb` (from
[mdbtools/mdbtestdata](https://github.com/mdbtools/mdbtestdata/tree/master/data)),
and are skipped without them.
