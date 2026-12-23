from access_to_sqlite.convert import Options, build_ddl, translate_default
from access_to_sqlite.schema import apply_postgres_ddl, parse_access_ddl

ACCESS_DDL = """\
-- comment
CREATE TABLE [Order Details]
 (
\t[OrderID]\t\t\tLong Integer, 
\t[UnitPrice]\t\t\tCurrency NOT NULL DEFAULT 0, 
\t[Note]\t\t\tText (50) DEFAULT "a, b", 
\t[Shipped]\t\t\tBoolean NOT NULL DEFAULT =No
);

CREATE TABLE [Orders]
 (
\t[OrderID]\t\t\tLong Integer, 
\t[Photo]\t\t\tOLE (255)
);
"""

PG_DDL = """\
CREATE INDEX "order details_orderid_idx" ON "order details" ("orderid");
CREATE UNIQUE INDEX "order details_note_idx" ON "order details" ("note");
ALTER TABLE "order details" ADD CONSTRAINT "order details_pkey" PRIMARY KEY ("orderid", "unitprice");
ALTER TABLE "orders" ADD CONSTRAINT "orders_pkey" PRIMARY KEY ("orderid");
ALTER TABLE "Order Details" ADD CONSTRAINT "fk" FOREIGN KEY ("orderid") REFERENCES "Orders"("orderid") ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
"""


def parsed():
    tables = parse_access_ddl(ACCESS_DDL)
    apply_postgres_ddl(tables, PG_DDL)
    return tables


def test_parse_columns():
    t = parsed()["Order Details"]
    assert [c.name for c in t.columns] == ["OrderID", "UnitPrice", "Note", "Shipped"]
    note = t.column("note")
    assert (note.access_type, note.size, note.default) == ("Text", "50", '"a, b"')
    shipped = t.column("Shipped")
    assert shipped.not_null and shipped.default == "=No"


def test_keys_restore_real_case():
    tables = parsed()
    od = tables["Order Details"]
    assert od.primary_key == ["OrderID", "UnitPrice"]
    assert [(i.columns, i.unique) for i in od.indexes] == [(["OrderID"], False), (["Note"], True)]
    fk = od.foreign_keys[0]
    assert (fk.columns, fk.ref_table, fk.ref_columns, fk.on_delete) == (
        ["OrderID"], "Orders", ["OrderID"], "CASCADE")


def test_translate_default():
    assert translate_default("=No", "Boolean") == "0"
    assert translate_default("Yes", "Boolean") == "1"
    assert translate_default("-1.5", "Double") == "-1.5"
    assert translate_default('"it\'s ""x"""', "Text") == "'it''s \"x\"'"
    assert translate_default("Now()", "DateTime") == "CURRENT_TIMESTAMP"
    assert translate_default("DateAdd('d', 1, Date())", "DateTime") is None


def test_build_ddl():
    ddl = build_ddl(parsed(), Options())
    orders = next(s for s in ddl if s.startswith('CREATE TABLE "Orders"'))
    assert '"OrderID" INTEGER PRIMARY KEY' in orders
    assert '"Photo" BLOB' in orders
    od = next(s for s in ddl if s.startswith('CREATE TABLE "Order Details"'))
    assert 'PRIMARY KEY ("OrderID", "UnitPrice")' in od
    assert '"Shipped" INTEGER NOT NULL DEFAULT 0' in od
    assert 'REFERENCES "Orders" ("OrderID") ON DELETE CASCADE' in od
    assert any(s.startswith("CREATE UNIQUE INDEX") for s in ddl)


def test_fk_to_excluded_table_is_dropped():
    tables = parsed()
    del tables["Orders"]
    warnings = []
    ddl = build_ddl(tables, Options(), warnings)
    assert "REFERENCES" not in ddl[0]
    assert warnings
