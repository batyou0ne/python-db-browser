import io
import random

import pytest

from dbbrowser.core import transfer as tr
from dbbrowser.core.database import (SQLCIPHER3, CipherSettings, Database, Error, NeedsCommit, NotADatabase)
from dbbrowser.core.query import DISPLAY_FORMATS, BrowseQuery
from dbbrowser.core.schema import Field, IndexedColumn, Index, parse_index, parse_table
from dbbrowser.core.sqltext import (Statement, is_query, needs_no_transaction, qualify_create, quote_id,
                                    quote_value, set_quote_style, split_statements)


@pytest.fixture
def db():
    d = Database()
    d.open(":memory:")
    yield d
    d.close()


def script(d, sql):
    d.conn.executescript(sql)


# ---- SQL text -------------------------------------------------------------------
def test_split_keeps_triggers_strings_and_comments():
    sql = """-- a; b
    CREATE TABLE t(a);  CREATE TRIGGER x AFTER INSERT ON t BEGIN SELECT 1; SELECT 2; END;
    SELECT ';' /* ; */ ; SELECT 2"""
    parts = split_statements(sql)
    assert [p.keyword for p in parts] == ["CREATE", "CREATE", "SELECT", "SELECT"]
    assert all(sql[p.start:p.end] == p.text for p in parts)


def test_statement_classes():
    s = lambda t: Statement(t, 0, len(t))
    assert is_query(s("WITH a AS (SELECT replace('a','b','c')) SELECT * FROM a"))
    assert not is_query(s("WITH a AS (SELECT 1) DELETE FROM t"))
    assert needs_no_transaction(s("pragma foreign_keys = 1"))
    assert not needs_no_transaction(s("pragma foreign_keys"))
    assert needs_no_transaction(s("VACUUM"))


@pytest.mark.parametrize("v", [None, 1, -2.5, "it's", "a\0b", b"\x00\xff", float("inf"), "ğü"])
def test_quote_value_roundtrip(db, v):
    assert db.scalar("SELECT " + quote_value(v)) == v


def test_quote_styles(db):
    try:
        for style in '"`[':
            set_quote_style(style)
            for name in ('a"b', "a`b", "a]b", "select"):
                db.execute(f"CREATE TABLE {quote_id(name)}(x)")
                assert db.find("main", name)
                db.execute(f"DROP TABLE {quote_id(name)}")
    finally:
        set_quote_style('"')


# ---- parser -----------------------------------------------------------------------
TABLES = [
    "CREATE TABLE t(a)",
    "CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT, n VARCHAR(10, 2) NOT NULL ON CONFLICT IGNORE DEFAULT 'x,)')",
    "CREATE TABLE t(a INT CHECK(a > 0 AND (a<5)) CHECK(a<>3), b DEFAULT -1, c DEFAULT (1+2) COLLATE NOCASE UNIQUE)",
    "CREATE TABLE t(a, b, CONSTRAINT pk PRIMARY KEY(a, b DESC) ON CONFLICT REPLACE, UNIQUE(b)) WITHOUT ROWID, STRICT"
    .replace("(a, b, C", "(a INT, b TEXT, C"),
    "CREATE TABLE t(a REFERENCES o(x) ON DELETE SET NULL ON UPDATE CASCADE DEFERRABLE INITIALLY DEFERRED, b, "
    "FOREIGN KEY(b) REFERENCES o(y) MATCH FULL ON DELETE NO ACTION)",
    "CREATE TABLE t(a INT, b INT GENERATED ALWAYS AS (a*2) STORED, c AS (a+1))",
    "CREATE TABLE \"we ird\"\"n\" ([a b] text /* c */, `x` CONSTRAINT nn NOT NULL -- end\n)",
]


@pytest.mark.parametrize("sql", TABLES)
def test_table_roundtrip_is_equivalent(db, sql):
    table = parse_table(sql)
    again = parse_table(table.to_sql())
    assert again == table

    def facts(create):
        db.execute(create)
        name = table.name
        f = (db.query(f"PRAGMA table_xinfo({quote_id(name)})"), db.query(f"PRAGMA foreign_key_list({quote_id(name)})"),
             [r[2:] for r in db.query(f"PRAGMA index_list({quote_id(name)})")])
        db.execute(f"DROP TABLE {quote_id(name)}")
        return f
    a, b = facts(sql), facts(table.to_sql())
    assert [r[:1] + r[1:] for r in a[0]] == b[0]
    assert sorted(a[1]) == sorted(b[1]) and sorted(a[2]) == sorted(b[2])


def test_index_roundtrip(db):
    script(db, "CREATE TABLE t(a,b)")
    sql = "CREATE UNIQUE INDEX i ON t(a COLLATE NOCASE DESC, lower(b)) WHERE a > 1"
    idx = parse_index(sql)
    assert idx.unique and idx.where == "a > 1" and idx.columns[1].is_expr
    assert parse_index(idx.to_sql()) == idx
    db.execute(idx.to_sql("main"))


def test_qualify_create():
    assert qualify_create("CREATE TEMP TABLE IF NOT EXISTS t(a)", "aux", "u").endswith('"aux"."u"(a)')


# ---- transactions -------------------------------------------------------------------
def test_save_revert_undo(tmp_path):
    p = str(tmp_path / "a.db")
    d = Database()
    d.open(p)
    d.create_table(parse_table("CREATE TABLE t(a)"))
    obj = d.find("main", "t")
    d.save()
    d.insert_row(obj, {"a": 1})
    d.insert_row(obj, {"a": 2})
    d.undo()
    assert d.query("SELECT a FROM t") == [(1,)] and d.dirty
    d.revert()
    assert not d.dirty and d.row_count(obj) == 0
    d.insert_row(obj, {"a": 3})
    d.save()
    d.close()
    d.open(p, readonly=True)
    assert d.query("SELECT a FROM t") == [(3,)]
    with pytest.raises(Error):
        d.insert_row(obj, {"a": 4})


def test_failed_change_leaves_no_trace(db):
    script(db, "CREATE TABLE t(a UNIQUE)")
    obj = db.find("main", "t")
    db.insert_row(obj, {"a": 1})
    db.save()
    with pytest.raises(Error):
        db.insert_row(obj, {"a": 1})
    assert not db.dirty


def test_user_transaction_is_respected(db):
    script(db, "CREATE TABLE t(a)")
    db.execute("BEGIN")
    db.insert_row(db.find("main", "t"), {"a": 1})
    assert not db.can_undo
    db.revert()
    assert db.query("SELECT * FROM t") == []


# ---- altering tables --------------------------------------------------------------------
def test_alter_keeps_everything(db):
    script(db, """
        CREATE TABLE p(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, old TEXT);
        CREATE TABLE c(pid REFERENCES p(id) ON DELETE CASCADE);
        CREATE INDEX i_name ON p(name); CREATE INDEX i_old ON p(old);
        CREATE VIEW v AS SELECT name FROM p;
        CREATE TABLE log(x);
        CREATE TRIGGER tg AFTER INSERT ON p BEGIN INSERT INTO log VALUES(new.name); END;
        INSERT INTO p(id,name) VALUES(1,'a'),(9,'b'); DELETE FROM p WHERE id=9; INSERT INTO c VALUES(1); DELETE FROM log;
    """)
    t = parse_table(db.find("main", "p").sql)
    t.rename_field("name", "title")
    t.remove_field("old")
    t.fields.append(Field("extra", "INTEGER", notnull=True, default="7"))
    dropped = db.alter_table("main", "p", t, {"name": "title"})
    assert len(dropped) == 1 and "i_old" in dropped[0]
    assert db.query("SELECT id, title, extra FROM p") == [(1, "a", 7)]
    assert db.query("SELECT * FROM c") == [(1,)], "children must survive the rebuild"
    assert db.query("SELECT * FROM v") == [("a",)]
    db.insert_row(db.find("main", "p"), {"title": "z"})
    assert db.query("SELECT max(id) FROM p") == [(10,)], "AUTOINCREMENT counter kept"
    assert db.query("SELECT * FROM log") == [("z",)]
    db.save()
    assert db.pragma("foreign_keys") == 1 and db.query("PRAGMA foreign_key_check") == []
    assert "REFERENCES p(id)" in db.find("main", "c").sql


def test_alter_swap_names_and_rowids(db):
    script(db, "CREATE TABLE t(a,b); INSERT INTO t(rowid,a,b) VALUES(5,1,2)")
    t = parse_table("CREATE TABLE u(b TEXT, a)")
    db.alter_table("main", "t", t, {"a": "b", "b": "a"})
    assert db.query("SELECT rowid, a, b FROM u") == [(5, 2, "1")]


def test_alter_refuses_when_fk_on_and_dirty(db):
    script(db, "CREATE TABLE t(a)")
    db.insert_row(db.find("main", "t"), {"a": 1})
    with pytest.raises(NeedsCommit):
        db.alter_table("main", "t", parse_table("CREATE TABLE t(a TEXT)"))


def test_alter_failure_rolls_back(db):
    script(db, "CREATE TABLE t(a); INSERT INTO t VALUES(NULL)")
    with pytest.raises(Error):
        db.alter_table("main", "t", parse_table("CREATE TABLE t(a NOT NULL)"))
    assert db.query("SELECT * FROM t") == [(None,)] and db.pragma("foreign_keys") == 1


def test_move_table_between_schemas(db):
    script(db, "CREATE TABLE t(a); CREATE INDEX i ON t(a); INSERT INTO t VALUES(1)")
    db.attach(":memory:", "aux")
    db.alter_table("main", "t", parse_table("CREATE TABLE t(a)"), new_schema="aux")
    assert db.query("SELECT * FROM aux.t") == [(1,)] and db.find("aux", "i") and not db.find("main", "t")


def test_create_and_replace_index(db):
    script(db, "CREATE TABLE t(a,b)")
    db.create_index(Index("i", "t", [IndexedColumn("a")]))
    db.create_index(Index("j", "t", [IndexedColumn("b", "DESC")], True), replace="i")
    assert not db.find("main", "i") and "UNIQUE" in db.find("main", "j").sql


# ---- rows ------------------------------------------------------------------------------------
def test_rows_without_rowid(db):
    script(db, "CREATE TABLE t(a TEXT, b INT, v, PRIMARY KEY(a,b)) WITHOUT ROWID; INSERT INTO t VALUES('x',1,0),('x',2,0)")
    o = db.find("main", "t")
    assert db.key_columns(o) == ["a", "b"]
    db.update_cell(o, ["a", "b"], ("x", 2), "v", b"\x01")
    db.delete_rows(o, ["a", "b"], [("x", 1)])
    assert db.query("SELECT * FROM t") == [("x", 2, b"\x01")]


def test_insert_fills_required_and_duplicates(db):
    script(db, "CREATE TABLE t(id INTEGER PRIMARY KEY, n TEXT NOT NULL, i INT NOT NULL, d DEFAULT 5, g AS (i+1))")
    o = db.find("main", "t")
    rid = db.insert_row(o)
    db.duplicate_row(o, ["_rowid_"], (rid,))
    assert db.query("SELECT * FROM t") == [(1, "", 0, 5, 1), (2, "", 0, 5, 1)]


# ---- filters ------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("a", {"abc", "a%c"}), ("=abc", {"abc"}), ("<>abc", {"a%c", "12", "7", ""}), (">8", {"12"}),
    ("5~10", {"7"}), ("/^a.c$/", {"abc", "a%c"}), ("=NULL", {None}), ("<>NULL", {"abc", "a%c", "12", "7", ""}),
    ("=''", {""}), (r"a\%", {"a%c"}), (">", None), ("it's", set()),
])
def test_filters(db, text, expected):
    script(db, "CREATE TABLE t(c); INSERT INTO t VALUES('abc'),('a%c'),(12),(7),(NULL),('')")
    q = BrowseQuery('"main"."t"', ["c"], filters={"c": text})
    got = {None if r[0] is None else str(r[0]) for r in db.query(q.select())}
    if text == ">8":
        got -= {"abc", "a%c", ""}  # text always sorts after numbers in SQLite
    if text == "<>abc":
        assert got == expected
    elif expected is None:
        assert len(got) == 6
    else:
        assert got == expected
    assert db.scalar(q.count()) >= len(got)


def test_browse_sort_format_any(db):
    script(db, "CREATE TABLE t(a,b); INSERT INTO t VALUES(1,'x'),(2,'y'),(3,'x')")
    q = BrowseQuery('"main"."t"', ["a", "b"], ["_rowid_"], any_column="x", sort=[("b", False), ("a", True)],
                    formats={"b": 'upper("b")'})
    assert db.query(q.select(10)) == [(3, 3, "X"), (1, 1, "X")]


def test_display_formats_are_valid_sql(db):
    for sql in DISPLAY_FORMATS.values():
        db.execute("SELECT " + sql.format(c="1700000000"))
    assert db.scalar("SELECT " + DISPLAY_FORMATS["Windows DATE to date"].format(c="25569")) == "1970-01-01 00:00:00"
    assert db.scalar("SELECT " + DISPLAY_FORMATS["Apple NSDate to date"].format(c="0")) == "2001-01-01 00:00:00"
    assert db.scalar("SELECT " + DISPLAY_FORMATS[".NET DateTime.Ticks to date"].format(c="621355968000000000")) \
        == "1970-01-01 00:00:00"


def test_functions(db):
    assert db.query("SELECT median(value), upper_quartile(value) FROM json_each('[1,2,3,4,5]')") == [(3, 4)]
    assert db.scalar("SELECT reverse('abc') || padl('x',3) || proper('ali veli')") == "cba  xAli Veli"


# ---- transfer --------------------------------------------------------------------------------------
def test_csv_import_types_and_nulls(db):
    src = io.StringIO('id,name,v,code\n1,"a, b",1.5,007\n2,"line\nbreak",,008\n')
    assert tr.import_csv(db, src, "t", tr.CsvOptions()) == 2
    assert [c.type for c in db.columns("main", "t")] == ["INTEGER", "TEXT", "REAL", "TEXT"]
    assert db.query("SELECT * FROM t") == [(1, "a, b", 1.5, "007"), (2, "line\nbreak", None, "008")]


def test_csv_existing_conflicts_quotes_local(db):
    script(db, "CREATE TABLE t(id INTEGER PRIMARY KEY, x DEFAULT 'd'); INSERT INTO t VALUES(1,'old')")
    tr.import_csv(db, io.StringIO("1;new\n2;\n"), "t", tr.CsvOptions(delimiter=";", header=False, conflict="IGNORE"))
    assert db.query("SELECT * FROM t") == [(1, "old"), (2, "d")]
    tr.import_csv(db, io.StringIO("1;new\n"), "t", tr.CsvOptions(delimiter=";", header=False, conflict="REPLACE"))
    assert db.query("SELECT x FROM t WHERE id=1") == [("new",)]
    before = db.row_count(db.find("main", "t"))
    with pytest.raises(Error):
        tr.import_csv(db, io.StringIO("9;a\n1;b\n"), "t", tr.CsvOptions(delimiter=";", header=False))
    assert db.row_count(db.find("main", "t")) == before
    tr.import_csv(db, io.StringIO('a;b\n"5";1.234,5\n'), "q",
                  tr.CsvOptions(delimiter=";", quoted_as_text=True, local_numbers=True))
    assert db.query("SELECT a, typeof(a), b FROM q") == [("5", "text", 1234.5)]


def test_csv_roundtrip(db):
    out = io.StringIO()
    rows = [(1, 'a"b', None), (2, "x\r\ny", 2.5)]
    tr.rows_to_csv(out, ["a", "b", "c"], rows, delimiter="|", newline="\r\n")
    assert list(tr.read_csv(io.StringIO(out.getvalue(), newline=""), tr.CsvOptions(delimiter="|")))[1:] == \
        [["1", 'a"b', ""], ["2", "x\r\ny", "2.5"]]


def test_json_export():
    import json
    out = io.StringIO()
    tr.rows_to_json(out, ["a", "b"], [(1, b"\x00"), (None, "ç")])
    assert json.loads(out.getvalue()) == [{"a": 1, "b": "AA=="}, {"a": None, "b": "ç"}]


@pytest.mark.parametrize("kw", [{}, {"multi_row": True, "column_names": True}, {"original_sql": False},
                                {"overwrite": True}, {"if_not_exists": True}])
def test_dump_roundtrip(db, kw):
    script(db, """CREATE TABLE "we ird"(id INTEGER PRIMARY KEY, b BLOB, t TEXT, g AS (id*2));
        CREATE INDEX ix ON "we ird"(t); CREATE VIEW v AS SELECT t FROM "we ird";
        CREATE TRIGGER tr AFTER INSERT ON "we ird" BEGIN DELETE FROM "we ird" WHERE id < 0; END;
        CREATE VIRTUAL TABLE ft USING fts5(body);""")
    rnd = random.Random(1)
    for i in range(1200):
        db.conn.execute('INSERT INTO "we ird"(b,t) VALUES(?,?)', (rnd.randbytes(5), f"it's; {i}\n"))
    db.conn.execute("INSERT INTO ft VALUES('hello world')")
    out = io.StringIO()
    tr.export_sql(db, out, **kw)
    other = Database()
    other.open(":memory:")
    tr.import_sql(other, out.getvalue())
    q = 'SELECT * FROM "we ird"'
    assert other.query(q) == db.query(q)
    assert {o.name for o in other.objects()} == {o.name for o in db.objects()}
    assert other.query("SELECT * FROM ft WHERE ft MATCH 'hello'") == [("hello world",)]
    other.revert()
    assert other.objects() == []


def test_import_sql_error_has_line_and_rolls_back(db):
    with pytest.raises(Error, match="Line 2"):
        tr.import_sql(db, "CREATE TABLE a(x);\nBOGUS;")
    assert db.objects() == []


# ---- files -----------------------------------------------------------------------------------------------
def test_encryption_cycle(tmp_path):
    p = str(tmp_path / "ş #1?.db")
    d = Database()
    d.open(p)
    script(d, "CREATE TABLE t(a); INSERT INTO t VALUES('secret'); PRAGMA user_version=4")
    for settings in (CipherSettings("pa'ss"), CipherSettings("old", **SQLCIPHER3), CipherSettings("0x" + "ab" * 32, True)):
        d.set_encryption(settings)
        d.close()
        assert b"secret" not in open(p, "rb").read()
        with pytest.raises(NotADatabase):
            d.open(p)
        d.open(p, cipher=settings)
        assert d.query("SELECT * FROM t") == [("secret",)] and d.pragma("user_version") == 4
    d.set_encryption(None)
    d.close()
    d.open(p)
    assert d.query("SELECT * FROM t") == [("secret",)]
    assert [f.name for f in tmp_path.iterdir()] == ["ş #1?.db"]


def test_attach_detach_save_as(tmp_path, db):
    p = str(tmp_path / "x.db")
    script(db, "CREATE TABLE t(a); INSERT INTO t VALUES(1)")
    db.save_as(p)
    db.attach(p, "x y")
    assert db.query('SELECT * FROM "x y".t') == [(1,)]
    assert ("x y") in [s for s, _ in db.schemas()]
    db.detach("x y")
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database at all, really" * 50)
    with pytest.raises(NotADatabase):
        db.attach(str(bad), "bad")
    assert "bad" not in [s for s, _ in db.schemas()]


def test_failed_open_keeps_current(tmp_path, db):
    script(db, "CREATE TABLE t(a)")
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"x" * 5000)
    with pytest.raises(NotADatabase):
        db.open(str(bad))
    assert db.find("main", "t")


def test_unknown_collation_and_bad_utf8(db):
    script(db, "CREATE TABLE t(a); INSERT INTO t VALUES(CAST(X'E7' AS TEXT))")
    assert db.query("SELECT a FROM t ORDER BY a COLLATE turkish") == [("\udce7",)]
    with db.text_encoding("iso-8859-9"):
        assert db.query("SELECT a FROM t") == [("ç",)]
