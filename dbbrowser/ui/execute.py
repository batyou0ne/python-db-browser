"""SQL editor tabs with background execution."""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

from PyQt6.QtCore import QSize, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (QInputDialog, QMenu, QPlainTextEdit, QSplitter, QTabWidget, QToolBar, QToolButton,
                             QVBoxLayout, QWidget)

from ..core.database import Error
from ..core.sqltext import TRANSACTION_WORDS, Statement, is_query, needs_no_transaction, split_statements, tokenize
from . import common
from .browse import Grid, copy_selection, selection_summary
from .common import action
from .editors import SqlEditor, mono_font
from .findbar import FindBar
from .i18n import T
from .models import RowsModel


@dataclass
class Result:
    headers: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    total: int = 0
    sql: str = ""               # set when more rows can be fetched later
    params: object = ()
    messages: list = field(default_factory=list)
    error: str = ""
    error_at: Statement | None = None
    has_rows: bool = False


def bare(sql: str) -> str:
    """A statement without its trailing semicolon and comments, ready for wrapping."""
    toks = tokenize(sql)
    while toks and toks[-1].text == ";":
        toks.pop()
    return sql[toks[0].start:toks[-1].end] if toks else ""


class Runner(QThread):
    """Runs statements one after another; the UI leaves the connection alone meanwhile."""

    def __init__(self, db, statements, params, chunk, parent=None):
        super().__init__(parent)
        self.db, self.statements, self.params, self.chunk = db, statements, params, chunk
        self.result = Result()
        self.stopped = False

    def stop(self):
        self.stopped = True
        self.db.interrupt()

    def run(self):
        opened = False
        for s in self.statements:
            if self.stopped:
                self.result.error, self.result.error_at = "interrupted", s
                return
            began = time.perf_counter()
            try:
                kw = s.keyword
                writes = not is_query(s) and kw not in ("EXPLAIN", "PRAGMA", "SELECT")
                if needs_no_transaction(s) and self.db.dirty and self.db.can_undo:
                    self.db.save()
                    opened = False
                elif writes and kw not in TRANSACTION_WORDS and kw not in ("ATTACH", "DETACH", "VACUUM") and not opened:
                    self.db.begin_change()
                    opened = True
                needed = {t.text for t in tokenize(s.text) if t.kind == "param"}
                params = {k[1:]: v for k, v in self.params.items() if k in needed and k[0] != "?"}
                if any(n[0] == "?" for n in needed):
                    params = [self.params[k] for k in self.params if k.startswith(f"?@{s.start}:")]
                changes = self.db.conn.total_changes
                cur = self.db.execute(s.text, params, source="user")
                if cur.description:
                    r = self.result
                    r.headers = [d[0] for d in cur.description]
                    r.rows, r.has_rows, r.sql = cur.fetchmany(self.chunk), True, ""
                    r.total = len(r.rows)
                    if r.total == self.chunk:
                        if is_query(s):
                            cur.close()
                            r.sql, r.params = bare(s.text), params
                            r.total = self.db.conn.execute(f"SELECT count(*) FROM ({r.sql}\n)", params).fetchone()[0]
                        else:
                            r.rows += cur.fetchall()
                            r.total = len(r.rows)
                    cur.close()
                    what = T("%1 rows returned", r.total)
                else:
                    what = T("query executed successfully")
                    changed = self.db.conn.total_changes - changes
                    if changed:
                        what += ", " + T("%1 rows affected", changed)
                self.db.sync_transaction_state()
                opened = opened and self.db.can_undo
                ms = (time.perf_counter() - began) * 1000
                self.result.messages.append((s, f"{what} ({ms:.0f} ms)"))
            except (Error, ValueError, IndexError, OverflowError) as e:
                self.result.error, self.result.error_at = str(e), s
                return


class SqlTab(QWidget):
    modified = pyqtSignal()

    def __init__(self, panel, text="", path=""):
        super().__init__()
        self.panel, self.settings, self.db = panel, panel.settings, panel.db
        self.path = path
        self.result = Result()
        self.editor = SqlEditor(self.settings)
        self.editor.setText(text)
        self.editor.setModified(False)
        self.editor.modificationChanged.connect(lambda _: panel.update_titles())
        self.editor.textChanged.connect(self.modified)
        self.editor.textChanged.connect(lambda: self.editor.clear_marks(self.editor.ERROR))
        self.find_bar = FindBar(T("Whole words"))
        self.find_bar.find.connect(self.find_next)
        self.find_bar.replace.connect(self.replace_one)
        self.find_bar.replace_all.connect(self.replace_all)
        self.find_bar.closed.connect(self.editor.setFocus)
        top = QWidget()
        box = QVBoxLayout(top)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(self.editor, 1)
        box.addWidget(self.find_bar)
        self.model = RowsModel(self.settings, self)
        self.model.failed.connect(lambda m: self.messages.setPlainText(m))
        self.grid = Grid(filters=False)
        self.grid.setModel(self.model)
        self.grid.selectionModel().currentChanged.connect(lambda *_: panel.cell_changed.emit(self))
        self.grid.selectionModel().selectionChanged.connect(
            lambda *_: panel.summary.emit(selection_summary(self.grid, self.settings["browse/threshold"])))
        self.grid.customContextMenuRequested.connect(self._menu)
        ctx = Qt.ShortcutContext.WidgetShortcut
        for text_, slot, keys in ((T("Copy"), lambda: copy_selection(self.grid), QKeySequence.StandardKey.Copy),
                                  (T("Copy with Headers"), lambda: copy_selection(self.grid, headers=True), "Ctrl+Shift+C"),
                                  (T("Copy as SQL"), lambda: copy_selection(self.grid, as_sql=True), "Ctrl+Alt+C"),
                                  (T("Print"), self.print, "Ctrl+P")):
            act = action(self.grid, text_, slot, keys)
            act.setShortcutContext(ctx)
            self.grid.addAction(act)
        self.messages = QPlainTextEdit(readOnly=True)
        self.splitter = QSplitter()
        for w in (top, self.grid, self.messages):
            self.splitter.addWidget(w)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.splitter)
        self.reload_settings()

    def reload_settings(self):
        self.editor.reload_settings()
        self.messages.setFont(mono_font(self.settings))
        horizontal = self.settings["sql/horizontal"]
        self.splitter.setOrientation(Qt.Orientation.Horizontal if horizontal else Qt.Orientation.Vertical)
        self.splitter.setSizes([300, 260, 110])
        size = self.settings["sql/results_font_size"]
        if size:
            f = self.grid.font()
            f.setPointSize(size)
            self.grid.setFont(f)

    def _menu(self, pos):
        menu = QMenu(self)
        menu.addActions(self.grid.actions())
        menu.exec(self.grid.viewport().mapToGlobal(pos))

    def print(self):
        common.print_html(self, common.html_table(self.model.headers, self.model.rows()))

    # ---- choosing what to run ----
    def statements(self, current_only=False) -> list[Statement]:
        text = self.editor.text()
        if self.editor.hasSelectedText() and not current_only:
            a = self.editor.SendScintilla(self.editor.SCI_GETSELECTIONSTART)
            start = len(text.encode("utf-8", "surrogatepass")[:a].decode("utf-8", "ignore"))
            return [Statement(s.text, s.start + start, s.end + start)
                    for s in split_statements(self.editor.selectedText())]
        all_ = split_statements(text)
        if not current_only:
            return all_
        pos = self.editor.cursor_offset()
        # The statement holding the cursor, else the last one that ends on the cursor line.
        hit = [s for s in all_ if s.start <= pos <= s.end]
        if not hit:
            line = text.count("\n", 0, pos)
            hit = [s for s in all_ if text.count("\n", 0, s.start) <= line <= text.count("\n", 0, s.end)]
        return hit[-1:]

    def ask_params(self, statements) -> dict | None:
        """Prompt for :name and ? placeholders. Numbers are bound as numbers."""
        names, out = [], {}
        for s in statements:
            if s.keyword == "CREATE":
                continue
            n = 0
            for t in tokenize(s.text):
                if t.kind == "param":
                    if t.text[0] == "?":
                        n += 1
                        names.append((f"?@{s.start}:{n}", f"?{n}"))
                    elif (t.text, t.text) not in names:
                        names.append((t.text, t.text))
        for key, label in names:
            value, ok = QInputDialog.getText(self, T("Query parameter"), T("Value for %1 (leave empty for NULL):", label))
            if not ok:
                return None
            try:
                out[key] = int(value)
            except ValueError:
                try:
                    out[key] = float(value)
                except ValueError:
                    out[key] = value or None
        return out

    def show_result(self, r: Result) -> None:
        self.result = r
        text = self.editor.text()
        if r.has_rows:
            fetch = None
            if r.sql:
                def fetch(limit, offset):
                    return self.db.conn.execute(f"SELECT * FROM ({r.sql}\n) LIMIT {limit} OFFSET {offset}", r.params).fetchall()
            self.model.set_rows(r.headers, r.rows, r.total, fetch, len(r.rows) if r.sql else None)
            for i in range(min(len(r.headers), 50)):
                self.grid.resizeColumnToContents(i)
                self.grid.setColumnWidth(i, min(max(self.grid.columnWidth(i), 70), 360))
        elif not r.error:
            self.model.set_rows([], [])
        line = lambda s: text.count("\n", 0, s.start) + 1
        out = []
        if r.error:
            s = r.error_at
            out += [T("Execution finished with errors."), T("Result: %1", r.error), T("At line %1:", line(s)), s.text.strip()[:1000]]
            if self.settings["sql/error_indicators"]:
                self._mark_error(r)
        else:
            out.append(T("Execution finished without errors."))
        if r.messages:
            out.append("")
            out += [f"{T('Line %1', line(s))}: {m}" for s, m in r.messages[-200:]]
        self.messages.setPlainText("\n".join(out))
        self.panel.cell_changed.emit(self)

    def _mark_error(self, r):
        start, end = r.error_at.start, r.error_at.end
        for prefix in ('near "', "no such column: ", "no such table: ", "no such function: "):
            if r.error.startswith(prefix):
                word = r.error[len(prefix):].split('"')[0].split(".")[-1]
                tok = next((t for t in tokenize(r.error_at.text) if t.text.strip('"`[]').lower() == word.lower()), None)
                if tok:
                    start, end = r.error_at.start + tok.start, r.error_at.start + tok.end
                break
        self.editor.mark(start, end, self.editor.ERROR)

    # ---- find and replace ----
    def find_next(self, backwards=False) -> bool:
        pattern = self.find_bar.pattern()
        if not pattern:
            return False
        text, ed = self.editor.text(), self.editor
        hits = [m.span() for m in pattern.finditer(text) if m.end() > m.start()]
        ed.clear_marks(ed.FOUND)
        for a, b in hits[:2000]:
            ed.mark(a, b, ed.FOUND)
        if not hits:
            self.find_bar.message.setText(T("Not found"))
            return False
        pos = ed.cursor_offset()
        if backwards:
            hit = next((h for h in reversed(hits) if h[1] < pos), hits[-1])
        else:
            hit = next((h for h in hits if h[0] >= pos), hits[0])
        ed.select_range(*hit)
        self.find_bar.message.setText(T("%1 of %2", hits.index(hit) + 1, len(hits)))
        return True

    def replace_one(self):
        pattern, ed = self.find_bar.pattern(), self.editor
        if pattern and ed.hasSelectedText() and pattern.fullmatch(ed.selectedText()):
            ed.replaceSelectedText(pattern.sub(self.find_bar.replacement(), ed.selectedText(), count=1))
        self.find_next()

    def replace_all(self):
        pattern = self.find_bar.pattern()
        if pattern:
            new, n = pattern.subn(self.find_bar.replacement(), self.editor.text())
            if n:
                self.editor.replace_range(0, len(self.editor.text()), new)
            self.find_bar.message.setText(T("%1 replaced", n))


class ExecutePanel(QWidget):
    cell_changed = pyqtSignal(object)
    summary = pyqtSignal(str)
    running = pyqtSignal(bool)
    finished = pyqtSignal()

    def __init__(self, main):
        super().__init__(main)
        self.main, self.db, self.settings = main, main.db, main.settings
        self.runner: Runner | None = None
        self.tabs = QTabWidget(movable=True, documentMode=True)
        self.tabs.setTabsClosable(self.settings["sql/close_buttons"])
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.tabBarDoubleClicked.connect(self.rename_tab)
        self.tabs.currentChanged.connect(lambda _: self.cell_changed.emit(self.current()) if self.current() else None)
        self.tabs.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self._tab_menu)
        a = lambda *args, **kw: action(self, *args, **kw)
        self.bar = bar = QToolBar(iconSize=QSize(18, 18))
        self.act_new = a(T("New tab"), lambda: self.add_tab(), "Ctrl+T", "tab-new")
        self.act_open = a(T("Open SQL file(s)"), self.open_files, "Ctrl+Shift+T", "sql-open")
        self.act_save = a(T("Save SQL file"), self.save_file, icon_name="save")
        save_menu = QMenu(self)
        save_menu.addAction(a(T("Save SQL file"), self.save_file))
        save_menu.addAction(a(T("Save SQL file as"), lambda: self.save_file(True)))
        self.act_save.setMenu(save_menu)
        self.act_print = a(T("Print"), self.print_sql, icon_name="print")
        self.act_run = a(T("Execute SQL"), self.run, ["Ctrl+Return", "Ctrl+R", "F5"], "run")
        self.act_line = a(T("Execute current line"), lambda: self.run(True), "Shift+F5", "run-line")
        self.act_stop = a(T("Stop SQL execution"), self.stop, icon_name="stop")
        self.act_stop.setEnabled(False)
        self.act_results = a(T("Save results"), icon_name="export")
        results = QMenu(self)
        results.addAction(a(T("Export to CSV"), lambda: self.export("csv")))
        results.addAction(a(T("Export to JSON"), lambda: self.export("json")))
        results.addAction(a(T("Save as view"), self.save_view))
        self.act_results.setMenu(results)
        self.act_find = a(T("Find text in SQL editor"), lambda: self.find(False), "Ctrl+F", "find")
        self.act_replace = a(T("Find or replace text in SQL editor"), lambda: self.find(True), "Ctrl+H")
        self.act_comment = a(T("Un/comment block of SQL code"), lambda: self.current().editor.toggle_comment(), "Ctrl+/", "comment")
        bar.addActions([self.act_new, self.act_open, self.act_save, self.act_print])
        bar.addSeparator()
        bar.addActions([self.act_run, self.act_line, self.act_stop])
        bar.addSeparator()
        bar.addActions([self.act_results, self.act_find, self.act_comment])
        bar.widgetForAction(self.act_results).setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        bar.widgetForAction(self.act_save).setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        for act in (*bar.actions(), self.act_replace):
            act.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.addAction(act)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(bar)
        box.addWidget(self.tabs)
        self.names: dict[SqlTab, str] = {}
        self.schema: dict = {}
        self.add_tab()

    # ---- tabs ----
    def current(self) -> SqlTab | None:
        return self.tabs.currentWidget()

    def all_tabs(self) -> list[SqlTab]:
        return [self.tabs.widget(i) for i in range(self.tabs.count())]

    def add_tab(self, text="", name="", path="") -> SqlTab:
        tab = SqlTab(self, text, path)
        used = set(self.names.values())
        n = 1
        while f"SQL {n}" in used:
            n += 1
        self.names[tab] = name or (os.path.basename(path) if path else f"SQL {n}")
        tab.editor.set_schema(self.schema)
        self.tabs.addTab(tab, self.names[tab])
        self.tabs.setCurrentWidget(tab)
        tab.modified.connect(self.main.project_modified)
        tab.editor.setFocus()
        return tab

    def update_titles(self):
        for i, t in enumerate(self.all_tabs()):
            self.tabs.setTabText(i, self.names[t] + ("*" if t.path and t.editor.isModified() else ""))
            self.tabs.setTabToolTip(i, t.path)

    def close_tab(self, i):
        tab = self.tabs.widget(i)
        if self.runner:
            return
        if tab.path and tab.editor.isModified():
            choice = common.ask_save(self, T("Save the changes made to the file %1?", tab.path))
            if choice == "cancel" or choice == "save" and not self.save_file(tab=tab):
                return
        self.tabs.removeTab(i)
        self.names.pop(tab)
        tab.deleteLater()
        if not self.tabs.count():
            self.add_tab()
        self.main.project_modified()

    def clear(self):
        for tab in self.all_tabs():
            self.tabs.removeTab(0)
            self.names.pop(tab)
            tab.deleteLater()

    def rename_tab(self, i):
        if i >= 0:
            tab = self.tabs.widget(i)
            name, ok = QInputDialog.getText(self, T("Rename Tab"), T("Name:"), text=self.names[tab])
            if ok and name.strip():
                self.names[tab] = name.strip()
                self.update_titles()
                self.main.project_modified()

    def duplicate_tab(self, i):
        tab = self.tabs.widget(i)
        self.add_tab(tab.editor.text(), self.names[tab] + " (2)")

    def _tab_menu(self, pos):
        i = self.tabs.tabBar().tabAt(pos)
        if i >= 0:
            menu = QMenu(self)
            menu.addAction(T("Rename Tab"), lambda: self.rename_tab(i))
            menu.addAction(T("Duplicate Tab"), lambda: self.duplicate_tab(i))
            menu.addAction(T("Close Tab"), lambda: self.close_tab(i))
            menu.exec(self.tabs.tabBar().mapToGlobal(pos))

    def set_schema(self, schema):
        self.schema = schema
        for t in self.all_tabs():
            t.editor.set_schema(schema)

    # ---- files ----
    def open_files(self):
        for path in common.open_file(self, self.settings, T("Open SQL file(s)"), T("SQL files") + " (*.sql *.txt);;" + T("All files") + " (*)", many=True):
            self.open_path(path)

    def open_path(self, path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
        except (OSError, UnicodeError) as e:
            common.show_error(self, e)
            return
        cur = self.current()
        if cur and not cur.path and not cur.editor.text().strip():
            self.tabs.removeTab(self.tabs.indexOf(cur))
            self.names.pop(cur)
            cur.deleteLater()
        self.add_tab(text, path=path)

    def save_file(self, ask=False, tab=None) -> bool:
        tab = tab or self.current()
        path = tab.path
        if ask or not path:
            path = common.save_file(self, self.settings, T("Save SQL file"), T("SQL files") + " (*.sql)", self.names[tab] + ("" if tab.path else ".sql"))
        if not path:
            return False
        try:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(tab.editor.text())
        except OSError as e:
            common.show_error(self, e)
            return False
        tab.path = path
        self.names[tab] = os.path.basename(path)
        tab.editor.setModified(False)
        self.update_titles()
        return True

    def print_sql(self):
        from html import escape
        common.print_html(self, f"<pre>{escape(self.current().editor.text())}</pre>")

    def find(self, with_replace):
        tab = self.current()
        text = tab.editor.selectedText()
        tab.find_bar.open(with_replace, text if "\n" not in text else "")

    # ---- execution ----
    def run(self, current_only=False) -> None:
        tab = self.current()
        if self.runner or not tab:
            return
        if not self.db.is_open:
            common.show_error(self, T("Open or create a database first."))
            return
        statements = tab.statements(current_only)
        if not statements:
            return
        if self.db.dirty and self.db.can_undo and any(needs_no_transaction(s) for s in statements):
            if not common.confirm(self, T("Some statements cannot run inside a transaction. Save the pending changes to the database first?"), T("Save")):
                return
        if self.db.can_undo and any(s.keyword in ("COMMIT", "END", "ROLLBACK") for s in statements):
            if not common.confirm(self, T("This script ends the current transaction. Changes made so far will be saved or lost accordingly. Continue?")):
                return
        params = tab.ask_params(statements)
        if params is None:
            return
        tab.editor.clear_marks(tab.editor.ERROR)
        tab.messages.setPlainText(T("Executing..."))
        self.runner = Runner(self.db, statements, params, self.settings["db/chunk"], self)
        self.runner.finished.connect(lambda: self._done(tab))
        self._set_running(True)
        self.runner.start()

    def _set_running(self, on):
        self.act_stop.setEnabled(on)
        for act in (self.act_run, self.act_line, self.act_results):
            act.setEnabled(not on)
        self.tabs.setEnabled(not on)
        self.running.emit(on)

    def _done(self, tab):
        runner, self.runner = self.runner, None
        self._set_running(False)
        tab.show_result(runner.result)
        runner.deleteLater()
        self.finished.emit()

    def stop(self):
        if self.runner:
            self.runner.stop()

    # ---- results ----
    def export(self, kind):
        tab = self.current()
        if tab.model.headers:
            self.main.export_rows(tab.model.headers, tab.model.rows(), kind, "result")

    def save_view(self):
        """Create a view from the last SELECT that produced the results."""
        tab = self.current()
        selects = [s for s, _ in tab.result.messages if is_query(s)]
        if selects:
            self.main.save_query_as(bare(selects[-1].text), "VIEW")
        else:
            common.show_error(self, T("Run a SELECT statement first."))

    def reload_settings(self):
        self.tabs.setTabsClosable(self.settings["sql/close_buttons"])
        for t in self.all_tabs():
            t.reload_settings()
