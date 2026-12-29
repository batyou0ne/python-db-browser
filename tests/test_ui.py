import json
import os

import pytest
from PyQt6.QtCore import QEventLoop, QItemSelection, QItemSelectionModel, Qt, QTimer
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication, QInputDialog

from dbbrowser.core.schema import parse_table
from dbbrowser.ui import cellpane, common
from dbbrowser.ui.dialogs import (CipherDialog, CondFormatDialog, DisplayFormatDialog, EditIndexDialog, EditTableDialog,
                                  ExportDataDialog, ExportSqlDialog, ImportCsvDialog, InsertDialog)
from dbbrowser.ui.preferences import PreferencesDialog

FLAG = QItemSelectionModel.SelectionFlag


def browse(win, table):
    win.show_tab("browser")
    win.browser.select_table("main", table)
    QApplication.processEvents()
    return win.browser


def select(b, r1, c1, r2, c2):
    m = b.model
    b.grid.selectionModel().select(QItemSelection(m.index(r1, c1), m.index(r2, c2)), FLAG.ClearAndSelect)


def run(win, sql, current_only=False):
    win.show_tab("query")
    tab = win.sql.current()
    tab.editor.setText(sql)
    loop = QEventLoop()
    win.sql.finished.connect(loop.quit)
    win.sql.run(current_only)
    if win.sql.runner:
        QTimer.singleShot(15000, loop.quit)
        loop.exec()
    win.sql.finished.disconnect(loop.quit)
    assert win.sql.runner is None
    return tab


def col(b, name):
    return b.model.headers.index(name)


def column_values(b, name):
    return [r[col(b, name)] for r in b.model.rows()]


# ---- browsing ----------------------------------------------------------------------------
def test_edit_write_undo_revert(win):
    b = browse(win, "book")
    m = b.model
    assert m.setData(m.index(0, col(b, "title")), "Alef")
    assert win.db.query("SELECT title FROM book WHERE id=1") == [("Alef",)]
    assert win.a_write.isEnabled() and win.windowTitle().endswith("*")
    win.undo()
    assert column_values(b, "title")[0] == "Alpha" and not win.db.dirty
    m.setData(m.index(1, col(b, "id")), "20")  # editing the key moves the row
    assert column_values(b, "id") == [1, 3, 20]
    win.revert_changes()
    assert column_values(b, "id") == [1, 2, 3]
    assert not m.setData(m.index(0, col(b, "price")), "10.5"), "unchanged text is not a change"
    assert not m.setData(m.index(2, col(b, "price")), ""), "leaving NULL alone keeps NULL"


def test_constraint_error_is_shown(win, asked):
    b = browse(win, "book")
    b.model.setData(b.model.index(0, col(b, "author")), "99")
    assert "FOREIGN KEY" in asked[-1][1] and not win.db.dirty


def test_filter_sort_any(win):
    b = browse(win, "book")
    b.header.edits[col(b, "year")].textEdited.emit(">2000")
    b.header._flush()
    assert column_values(b, "title") == ["Beta", "Gamma"]
    b.sort_by("title")
    b.sort_by("title")
    assert column_values(b, "title") == ["Gamma", "Beta"]
    b.sort_by("title")
    assert b.state["sort"] == []
    b.clear_filters()
    b.any_filter.setText("alph")
    b._any_changed()
    assert column_values(b, "title") == ["Alpha"]


def test_records(win, monkeypatch):
    b = browse(win, "author")
    b.new_record()
    assert column_values(b, "name") == ["Ada", "Banu", ""]
    assert b.grid.currentIndex().row() == 2
    b.duplicate()
    assert b.model.total == 4
    select(b, 2, 0, 3, 1)
    b.delete_records()
    assert b.model.total == 2
    d = InsertDialog(b.obj, win.db.columns("main", "author"), win.db, win.settings)
    d.table.cellWidget(1, 2).setText("Can")
    d.table.cellWidget(1, 2).setModified(True)
    assert d.values() == {"name": "Can"}


def test_copy_paste(win, asked):
    b = browse(win, "book")
    select(b, 0, 1, 1, 2)
    b.act_copy_headers.trigger()
    assert QApplication.clipboard().text() == "title\tyear\nAlpha\t1999\nBeta\t2005"
    b.act_copy_sql.trigger()
    assert QApplication.clipboard().text().splitlines()[0] == 'INSERT INTO "book" ("title", "year") VALUES (\'Alpha\', 1999);'
    QApplication.clipboard().setText("X\t1\nY\t2")
    b.grid.setCurrentIndex(b.model.index(2, 1))
    b.paste()
    assert asked[-1][0] == "confirm"
    assert win.db.query("SELECT title, year FROM book WHERE id > 2") == [("X", 1), ("Y", 2)]
    select(b, 0, 2, 1, 2)
    b.set_null()
    assert column_values(b, "year")[:2] == [None, None]
    win.undo()
    assert column_values(b, "year")[:2] == [1999, 2005], "a multi-cell edit is one undo step"


def test_paste_into_sorted_column(win):
    b = browse(win, "book")
    b.sort_by("title")
    QApplication.clipboard().setText("z\ny\nx")
    b.grid.setCurrentIndex(b.model.index(0, 1))
    b.paste()
    assert win.db.query("SELECT title FROM book ORDER BY id") == [("z",), ("y",), ("x",)]


def test_find_replace(win):
    b = browse(win, "book")
    b.find_bar.text.setText("a$")
    b.find_bar.regex.setChecked(True)
    assert b.find_next() and b.model.value(b.grid.currentIndex().row(), b.grid.currentIndex().column()).endswith("a")
    b.find_bar.text.setText("^(.)(.*)$")
    b.find_bar.new_text.setText(r"\2\1")
    b.state["hidden"] = [h for h in b.model.headers if h != "title"]
    b.refresh()
    b.replace_all()
    assert win.db.query("SELECT title FROM book ORDER BY id") == [("lphaA",), ("etaB",), ("ammaG",)]


def test_formats(win):
    b = browse(win, "book")
    select(b, 0, 1, 2, 1)
    b.apply_format("bold", None)
    assert b.model.data(b.model.index(0, 1), Qt.ItemDataRole.FontRole).bold()
    select(b, 1, 2, 1, 2)
    b.apply_format("fg", "#ff0000")
    fg = lambda r: b.model.data(b.model.index(r, 2), Qt.ItemDataRole.ForegroundRole)
    assert fg(1).name() == "#ff0000" and fg(0) is None
    b.state["rules"]["year"] = [{"filter": ">=2005", "bg": "#00ff00"}]
    b._formats_changed()
    bg = lambda r: b.model.data(b.model.index(r, 2), Qt.ItemDataRole.BackgroundRole)
    assert bg(0) is None and bg(2).name() == "#00ff00"
    d = CondFormatDialog(b.model.headers, "year", [dict(r) for r in b.state["rules"]["year"]], b.state["rules"])
    d.add()
    assert len(d.result_rules()["year"]) == 2
    b.clear_format()


def test_display_format_and_edit(win):
    b = browse(win, "book")
    b.state["display"]["title"] = 'upper("title")'
    b.refresh()
    assert column_values(b, "title")[0] == "ALPHA"
    assert b.model.data(b.model.index(0, 1), Qt.ItemDataRole.EditRole) == "Alpha"
    b.model.setData(b.model.index(0, 1), "new")
    assert column_values(b, "title")[0] == "NEW" and win.db.scalar("SELECT title FROM book WHERE id=1") == "new"
    d = DisplayFormatDialog("title", "", win.db, '"book"')
    d.combo.setCurrentIndex(3)
    d.combo.activated.emit(3)
    assert d.expression().startswith("hex(")


def test_columns_hide_freeze_rowid_encoding(win):
    b = browse(win, "book")
    b.state.update(rowid=True, frozen=2)
    b.refresh()
    assert b.model.headers[0] == "_rowid_" and b.grid.frozen.isVisible()
    assert not b.grid.frozen.isColumnHidden(1) and b.grid.frozen.isColumnHidden(2)
    b.model.setData(b.model.index(0, 2), "yeni")
    assert win.db.scalar("SELECT title FROM book WHERE id=1") == "yeni"
    b.state.update(rowid=False, frozen=0, encoding="iso-8859-9")
    b.refresh()
    b.hide_columns(1)
    assert b.grid.isColumnHidden(1)
    b.state["hidden"] = []
    b.refresh()
    b.model.setData(b.model.index(0, 1), "ğş")
    assert win.db.query("SELECT hex(title), typeof(title) FROM book WHERE id=1") == [("F0FE", "text")]
    assert column_values(b, "title")[0] == "ğş"
    for i in range(3):
        b.column_menu(i)
        b.cell_menu(b.model.index(0, i))


def test_view_editing(win, asked, monkeypatch):
    b = browse(win, "recent")
    assert not b.model.is_writable(1) and not b.act_new.isEnabled()
    b.unlock_view("id")
    assert "INSTEAD OF" in asked[-1][1]
    win.db.conn.executescript("CREATE TRIGGER tg INSTEAD OF UPDATE ON recent BEGIN UPDATE book SET title=new.title WHERE id=old.id; END")
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: ("id", True))
    b.unlock_view("id")
    assert b.model.setData(b.model.index(0, 1), "via view")
    assert win.db.scalar("SELECT title FROM book WHERE id=2") == "via view"


def test_foreign_key_navigation(win):
    b = browse(win, "book")
    b.follow(b._foreign_target("author"), 2)
    assert b.obj.name == "author" and column_values(b, "name") == ["Banu"]


def test_large_table_pages(win):
    win.settings["db/chunk"] = 100
    win.db.conn.executescript("CREATE TABLE big(n); WITH RECURSIVE c(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM c WHERE i<30000) INSERT INTO big SELECT i FROM c")
    win.refresh_all()
    b = browse(win, "big")
    assert b.model.total == 30000
    b.go_to(29999)
    assert b.model.value(29999, 0) == 30000 and len(b.model.cache) <= 40
    assert "30000" in b.position.text()


# ---- SQL -------------------------------------------------------------------------------------
def test_run_statements_and_messages(win):
    tab = run(win, "CREATE TABLE z(a);\nINSERT INTO z VALUES(1),(2);\nSELECT a, a FROM z;")
    assert tab.model.headers == ["a", "a"] and list(tab.model.rows()) == [(1, 1), (2, 2)]
    text = tab.messages.toPlainText()
    assert "Line 2" in text and "2 rows affected" in text
    assert win.db.dirty and win.tree.db.find("main", "z")
    win.undo()
    assert not win.db.find("main", "z"), "one run is one undo step"


def test_error_is_located(win):
    tab = run(win, "SELECT 1;\nSELECT nope FROM book;")
    text = tab.messages.toPlainText()
    assert "no such column: nope" in text and "At line 2" in text


def test_current_statement_and_selection(win):
    tab = run(win, "SELECT 1 AS one;\nSELECT 2 AS two;")
    tab.editor.setCursorPosition(0, 3)
    assert [s.text for s in tab.statements(True)] == ["SELECT 1 AS one;"]
    tab.editor.setText("SELECT 'ğğ';\nSELECT 2;")
    tab.editor.setSelection(1, 0, 1, 9)
    s = tab.statements()
    assert [x.text for x in s] == ["SELECT 2;"] and s[0].start == 13


def test_paged_results(win):
    win.settings["db/chunk"] = 100
    tab = run(win, "WITH RECURSIVE c(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM c WHERE i<1000) SELECT i, i*2 AS d FROM c ORDER BY i DESC -- x")
    assert tab.model.total == 1000 and tab.model.value(999, 1) == 2


def test_stop_endless_query(win):
    QTimer.singleShot(300, win.sql.stop)
    tab = run(win, "WITH RECURSIVE c(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM c) SELECT count(*) FROM c")
    assert "interrupted" in tab.messages.toPlainText()
    assert win.pages["browser"].isEnabled() and win.db.scalar("SELECT 1") == 1


def test_vacuum_asks_to_save(win, asked):
    run(win, "INSERT INTO author(name) VALUES('x')")
    asked.answers.append(False)
    run(win, "VACUUM")
    assert win.db.dirty
    tab = run(win, "VACUUM")
    assert not win.db.dirty and "without errors" in tab.messages.toPlainText()
    tab = run(win, "BEGIN; INSERT INTO author(name) VALUES('y'); ROLLBACK;")
    assert "without errors" in tab.messages.toPlainText() and not win.db.dirty


def test_parameters(win, monkeypatch):
    values = iter(["5", "x", ""])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (next(values), True))
    tab = run(win, "SELECT :a + 1, :a, :b, :c")
    assert tab.model.row_values(0) == (6, 5, "x", None)
    values = iter(["1", "2"])
    tab = run(win, "SELECT ?; SELECT ?")
    assert tab.model.row_values(0) == (2,)


def test_completion(win):
    ed = win.sql.current().editor
    ed.setText("SELECT b. FROM book b")
    ed.setCursorPosition(0, 9)
    assert ed.completions()[1] == ["author", "cover", "id", "price", "title", "year"]
    ed.setText("SELECT * FROM boo")
    ed.setCursorPosition(0, 17)
    assert "book" in ed.completions()[1]
    ed.show_completions()


def test_comment_toggle_and_find(win):
    tab = win.sql.current()
    ed = tab.editor
    ed.setText("SELECT 1;\n  SELECT 2;\n")
    ed.setSelection(0, 0, 1, 5)
    ed.toggle_comment()
    assert ed.text() == "-- SELECT 1;\n--   SELECT 2;\n"
    ed.toggle_comment()
    assert ed.text() == "SELECT 1;\n  SELECT 2;\n"
    tab.find_bar.text.setText("select")
    tab.find_bar.new_text.setText("VALUES")
    ed.setCursorPosition(0, 0)
    assert tab.find_next() and tab.find_next() and ed.selectedText() == "SELECT"
    tab.replace_all()
    assert ed.text().count("VALUES") == 2


def test_drop_text(win):
    win.tree.select_object("main", "author")
    o = win.tree.current_object()
    assert win.tree.drop_text([o]) == 'SELECT "id", "name" FROM "author";\n'
    win.settings["schema/drop"] = "names"
    assert win.tree.drop_text([o, ("column", o, "id")]) == '"author", "id"'
    win.settings["schema/drop"] = "insert"
    assert "VALUES (?, ?)" in win.tree.drop_text([o])


# ---- schema dialogs ---------------------------------------------------------------------------------
def test_create_table_dialog(win, asked):
    d = EditTableDialog(win.db, win.settings)
    d.name.setText("made")
    d.add_field()
    d.add_field()
    d.fields.item(0, d.NAME).setText("id")
    d.fields.item(0, d.AI).setCheckState(Qt.CheckState.Checked)
    d.fields.item(1, d.NAME).setText("who")
    d.fields.cellWidget(1, d.TYPE).setCurrentText("TEXT")
    d.fields.item(1, d.NN).setCheckState(Qt.CheckState.Checked)
    d.fields.item(1, d.DEFAULT).setText("no one")
    d.fields.item(1, d.FK).setText('"author"("name")')
    d.add_constraint("CHECK")
    d.add_constraint("UNIQUE")
    d.move(-1)
    d.accept()
    assert not asked
    t = parse_table(win.db.find("main", "made").sql)
    assert t.primary_key.autoincrement and [f.name for f in t.fields] == ["who", "id"] or [f.name for f in t.fields] == ["id", "who"]
    who = next(f for f in t.fields if f.name == "who")
    assert who.notnull and who.default == "'no one'" and who.references and len(t.constraints) == 3


def test_modify_table_dialog(win, asked):
    o = win.db.find("main", "book")
    d = EditTableDialog(win.db, win.settings, o, parse_table(o.sql))
    d.fields.item(1, d.NAME).setText("heading")
    d.fields.selectRow(4)
    d.remove_field()
    d.accept()
    assert not asked
    assert win.db.query("SELECT heading FROM book WHERE id=2") == [("Beta",)]
    assert "heading" in win.db.find("main", "by_title").sql
    win.refresh_all()


def test_index_dialog(win):
    from dbbrowser.core.schema import parse_index
    o = win.db.find("main", "by_title")
    d = EditIndexDialog(win.db, win.settings, "main", parse_index(o.sql))
    d.name.setText("other")
    d.unique.setChecked(True)
    d.available.setCurrentRow(1)
    d.add()
    d.add_expression()
    d.where.setText("year > 0")
    d.move(-1)
    d.accept()
    assert win.db.find("main", "other") and not win.db.find("main", "by_title")


def test_delete_and_modify_objects(win):
    win.refresh_all()
    win.tree.select_object("main", "recent")
    win.modify_object()
    assert "CREATE VIEW recent" in win.sql.current().editor.text()
    win.delete_object()
    assert not win.db.find("main", "recent")
    win.undo()
    assert win.db.find("main", "recent")


# ---- import / export --------------------------------------------------------------------------------------
def test_csv_dialog(win, tmp_path, asked):
    files = []
    for n in "ab":
        p = tmp_path / f"{n}.csv"
        p.write_text("x;y\n1;İ\n2;ş\n", "utf-8")
        files.append(str(p))
    d = ImportCsvDialog(win.db, win.settings, files)
    assert d.sep.char() == ";" and d.preview.rowCount() == 2
    d.accept()
    assert d.count == 4 and win.db.query("SELECT * FROM b") == [(1, "İ"), (2, "ş")]
    latin = tmp_path / "l.csv"
    latin.write_bytes("a\n\xe7\n".encode("latin-1"))
    assert ImportCsvDialog(win.db, win.settings, [str(latin)]).encoding.currentText() == "iso-8859-1"
    d = ImportCsvDialog(win.db, win.settings, [], "p\tq\n1\t2\n")
    d.accept()
    assert win.db.query("SELECT * FROM clipboard") == [(1, 2)]


def test_exports(win, tmp_path, monkeypatch):
    b = browse(win, "book")
    b.state["filters"]["year"] = ">2000"
    b.refresh()
    monkeypatch.setattr(ExportDataDialog, "exec", lambda self: 1)
    out = str(tmp_path / "o.json")
    monkeypatch.setattr(common, "save_file", lambda *a, **k: out)
    b.export("json")
    assert [r["title"] for r in json.load(open(out))] == ["Beta", "Gamma"]
    out = str(tmp_path / "o.sql")
    monkeypatch.setattr(ExportSqlDialog, "exec", lambda self: 1)
    win.export_sql()
    assert "CREATE VIEW recent" in open(out).read()
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("copied", True))
    b.save_as("TABLE")
    assert win.db.scalar("SELECT count(*) FROM copied") == 2


# ---- cell pane --------------------------------------------------------------------------------------------------
def png():
    from PyQt6.QtCore import QBuffer
    im = QImage(4, 3, QImage.Format.Format_RGB32)
    im.fill(0xFF336699)  # a new QImage holds uninitialised memory
    buf = QBuffer()
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    im.save(buf, "PNG")
    return bytes(buf.data())


@pytest.mark.parametrize("value,mode", [("x", cellpane.TEXT), ('{"a":1}', cellpane.JSON), ("<a/>", cellpane.XML),
                                        ("{no", cellpane.TEXT), (b"\0\1", cellpane.BINARY), ("שלום", cellpane.RTL), (5, cellpane.TEXT)])
def test_detect(app, value, mode):
    assert cellpane.detect(value) == mode


def test_cell_pane_edits(win, asked, tmp_path):
    b = browse(win, "book")
    b.grid.setCurrentIndex(b.model.index(0, 1))
    c = win.cell
    assert c.text.toPlainText() == "Alpha" and not c.apply_button.isEnabled()
    c.text.setPlainText("One\nTwo")
    c.apply()
    assert win.db.scalar("SELECT title FROM book WHERE id=1") == "One\nTwo"
    c.mode.setCurrentIndex(cellpane.EVAL)
    c._mode_picked()
    c.expr.setText("6 * 7")
    c.apply()
    assert win.db.scalar("SELECT title FROM book WHERE id=1") == "42"
    f = tmp_path / "i.png"
    f.write_bytes(png())
    b.grid.setCurrentIndex(b.model.index(0, col(b, "cover")))
    c.load_file(str(f))
    assert win.db.scalar("SELECT cover FROM book") == png() and c.mode.currentIndex() == cellpane.IMAGE
    c.set_null()
    assert win.db.scalar("SELECT cover FROM book") is None
    c.open_link()
    assert asked[-1][0] == "error"


def test_json_format_and_validation(win, asked):
    got = []
    c = win.cell
    c.show_value('{"b":1,"a":2}', got.append, "")
    assert "\n" in c.code.text() and c.current_value() == '{"b":1,"a":2}'
    c.act_sort.setChecked(True)
    assert c.code.text().index('"a"') < c.code.text().index('"b"')
    c.code.setText("{bad")
    asked.answers.append(False)
    c.apply()
    assert not got


def test_hex_editor(win):
    from PyQt6.QtTest import QTest
    got = []
    win.cell.show_value(b"\x00\x01", got.append, "")
    h = win.cell.hex
    QTest.keyClicks(h, "ff")
    QTest.keyClick(h, Qt.Key.Key_End)
    h.cursor = 4
    QTest.keyClicks(h, "41")
    win.cell.apply()
    assert got == [b"\xff\x01\x41"]
    h.copy_hex_ascii()
    assert "ff 01 41" in QApplication.clipboard().text()


# ---- plot, pragmas, preferences, projects, files ----------------------------------------------------------------------
def test_plot(win, tmp_path):
    browse(win, "book")
    p = win.plot
    items = {it.text(0): it for it in p.items()}
    items["year"].setCheckState(p.X, Qt.CheckState.Checked)
    items["price"].setCheckState(p.Y1, Qt.CheckState.Checked)
    items["id"].setCheckState(p.Y2, Qt.CheckState.Checked)
    for i in range(p.line.count()):
        p.line.setCurrentIndex(i)
    for i in range(p.shape.count()):
        p.shape.setCurrentIndex(i)
    win.settings["plot/stacked"] = win.settings["plot/legend"] = True
    p.draw_all()
    items["title"].setCheckState(p.X, Qt.CheckState.Checked)
    assert items["year"].checkState(p.X) == Qt.CheckState.Unchecked
    for ext in ("png", "svg", "pdf"):
        f = tmp_path / f"p.{ext}"
        assert p.save_to(str(f)) and f.stat().st_size > 300
    run(win, "SELECT '2024-01-0' || value AS d, value AS v FROM json_each('[1,2,3]')")
    items = {it.text(0): it for it in p.items()}
    assert items["d"].text(4) == "Date/Time"
    items["d"].setCheckState(p.X, Qt.CheckState.Checked)
    items["v"].setCheckState(p.Y1, Qt.CheckState.Checked)


def test_pragmas(win, tmp_path):
    win.create_database(str(tmp_path / "p.db"))
    w = win.pragmas
    assert not w.save_button.isEnabled()
    w.widgets["user_version"].setValue(7)
    w.widgets["page_size"].setCurrentIndex(w.widgets["page_size"].findData("8192"))
    w.widgets["case_sensitive_like"].setChecked(True)
    w.save()
    w.widgets["journal_mode"].setCurrentIndex(w.widgets["journal_mode"].findData("wal"))
    w.save()
    assert (win.db.pragma("user_version"), win.db.pragma("page_size"), win.db.pragma("journal_mode")) == (7, 8192, "wal")
    assert win.db.scalar("SELECT 'a' LIKE 'A'") == 0 and not w.pending()


def test_preferences(win, tmp_path):
    before = {k: win.settings[k] for k in PreferencesDialog(win.settings).readers}
    d = PreferencesDialog(win.settings)
    d.accept()
    assert {k: win.settings[k] for k in before} == before, "opening and saving changes nothing"
    d = PreferencesDialog(win.settings)
    d.readers["browse/null_text"][1]("(nil)")
    d.readers["sql/quotes"][1](1)
    d.accept()
    win.apply_preferences()
    b = browse(win, "book")
    assert b.model.data(b.model.index(0, col(b, "cover"))) == "(nil)"
    d.readers["sql/quotes"][1](0)
    d.accept()
    win.apply_preferences()


def test_project_roundtrip(win, tmp_path, monkeypatch):
    dbfile, proj = str(tmp_path / "d.db"), str(tmp_path / "p.sqbpro")
    win.db.save_as(dbfile)
    win.open_path(dbfile)
    win.db.save_as(str(tmp_path / "other.db"))
    win.attach(str(tmp_path / "other.db"), "aux")
    b = browse(win, "book")
    b.set_filter("title", "a")
    win.sql.add_tab("SELECT 'ünlü' < 1;", "mine")
    win.show_tab("query")
    monkeypatch.setattr(common, "save_file", lambda *a, **k: proj)
    assert win.save_project() and not win.project_dirty
    win.sql.current().editor.setText("changed")
    assert win.project_dirty
    win.project_dirty = False
    assert win.close_project() and not win.db.is_open
    assert win.open_path(proj)
    assert win.sql.current().editor.text() == "SELECT 'ünlü' < 1;" and win.sql.names[win.sql.current()] == "mine"
    assert win.browser.obj.name == "book" and win.browser.state["filters"] == {"title": "a"}
    assert "aux" in [s for s, _ in win.db.schemas()] and win.tabs.currentWidget() is win.sql
    win.detach_current("aux")
    assert "aux" not in [s for s, _ in win.db.schemas()]


def test_encrypt_and_open(win, tmp_path, monkeypatch):
    p = str(tmp_path / "e.db")
    win.db.save_as(p)
    win.open_path(p)

    def fill(self):
        self.password.setText("pw")
        self.again.setText("pw")
        return 1
    monkeypatch.setattr(CipherDialog, "exec", fill)
    win.set_encryption()
    assert win.cipher_label.isVisible() and win.db.scalar("SELECT count(*) FROM book") == 3
    assert win.close_database() and win.open_path(p)
    win.close_database()
    monkeypatch.setattr(CipherDialog, "exec", lambda self: pytest.fail("asked although .db4s.env has it"))
    (tmp_path / ".db4s.env").write_text("e.db = pw\n")
    win.settings["db/search_env"] = True
    assert win.open_path(p)


def test_close_asks_and_cancel_keeps(win, asked):
    run(win, "INSERT INTO author(name) VALUES('x')")
    asked.answers.append("cancel")
    assert not win.close_database() and win.db.is_open
    asked.answers.append("discard")
    assert win.close_database()


def test_readonly_and_checks(win, tmp_path, asked):
    p = str(tmp_path / "r.db")
    win.db.save_as(p)
    win.open_path(p, readonly=True)
    b = browse(win, "book")
    assert not b.model.is_writable(1) and win.readonly_label.isVisible()
    tab = run(win, "DELETE FROM book")
    assert "readonly" in tab.messages.toPlainText()
    loop = QEventLoop()
    win.sql.finished.connect(loop.quit)
    win.run_check("integrity_check")
    loop.exec()
    assert win.sql.current().model.row_values(0) == ("ok",)


def test_extra_browser_layouts_help(win, asked):
    x = win.new_browser()
    b = browse(win, "book")
    x.select_table("main", "book")
    b.model.setData(b.model.index(0, 1), "sync")
    assert x.model.value(0, 1) == "sync"
    x.parentWidget().close()
    QApplication.processEvents()
    QApplication.sendPostedEvents(None, 52)
    assert not win.extra_browsers
    win.simplify_layout()
    win.restoreState(win.default_state)
    win.about()
    win._toggle_counts(True)
    win._fill_recent()


def test_cli_quit(tmp_path):
    from dbbrowser.__main__ import main
    s = tmp_path / "s.sql"
    s.write_text("CREATE TABLE t(a); INSERT INTO t VALUES(1);")
    p = str(tmp_path / "c.db")
    assert main(["-q", "-s", str(s), p]) == 0
    import sqlite3
    c = sqlite3.connect(p)
    assert c.execute("SELECT * FROM t").fetchall() == [(1,)]
    c.close()
    assert os.path.exists(p)


# ---- themes --------------------------------------------------------------------------------
def test_theme_switching(win):
    from dbbrowser.ui import theme

    def look():
        colour = win.a_write.icon().pixmap(24).toImage()
        drawn = {colour.pixelColor(x, y).name() for x in range(colour.width()) for y in range(colour.height())
                 if colour.pixelColor(x, y).alpha() == 255}
        return QApplication.palette().window().color().name(), bool(QApplication.instance().styleSheet()), theme.DEEP in drawn

    win.db.execute("INSERT INTO book(title) VALUES('x')")  # an enabled icon shows the theme colour
    win.update_actions()
    try:
        assert look() == (theme.OFF_WHITE, True, True)
        for choice in (theme.DARK, theme.LIGHT, theme.SYSTEM):
            win.settings["general/theme"] = choice
            win.apply_preferences()
            assert look()[1:] == (False, False) and look()[0] != theme.OFF_WHITE
    finally:
        win.settings["general/theme"] = theme.GREEN
        win.apply_preferences()
    assert look() == (theme.OFF_WHITE, True, True)
