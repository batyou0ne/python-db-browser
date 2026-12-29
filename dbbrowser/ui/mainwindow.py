"""The main window: menus, tabs, docks, and the database and project life cycle."""
from __future__ import annotations

import os
import re
from pathlib import Path

from PyQt6.QtCore import QByteArray, QFileSystemWatcher, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QDesktopServices
from PyQt6.QtWidgets import (QApplication, QComboBox, QDockWidget, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMainWindow,
                             QMenu, QPushButton, QTabWidget, QToolBar, QVBoxLayout, QWhatsThis, QWidget)

from .. import __version__
from ..core import transfer
from ..core.database import (HAS_CIPHER, SQLCIPHER4, CipherSettings, Database, Error, NeedsCommit, NotADatabase, OpenOptions,
                             driver)
from ..core.project import Project
from ..core.schema import ParseError, parse_index, parse_table
from ..core.sqltext import quote_id, set_quote_style
from . import common, theme
from .browse import TableBrowser
from .cellpane import CellPane
from .common import action
from .dialogs import (CipherDialog, EditIndexDialog, EditTableDialog, ExportDataDialog, ExportSqlDialog, ImportCsvDialog)
from .editors import SqlEditor
from .execute import ExecutePanel, SqlTab
from .i18n import T
from .plotpane import PlotPane
from .preferences import PreferencesDialog
from .structure import PragmaTab, SchemaTree

TABS = ("structure", "browser", "pragmas", "query")


def env_cipher(db_path: str) -> CipherSettings | None:
    """Look for a password in .db4s.env files next to the database or above it."""
    name = os.path.basename(db_path)
    for folder in Path(db_path).resolve().parents:
        file = folder / ".db4s.env"
        if not file.is_file():
            continue
        values = {}
        for line in file.read_text("utf-8", "replace").splitlines():
            key, sep, value = line.partition("=")
            if sep and not line.lstrip().startswith("#"):
                values[key.strip()] = value.strip().strip("\"'")
        if name in values:
            def number(key, default):
                v = values.get(f"{name}_{key}", "")
                return int(v) if v.isdigit() else default
            d = SQLCIPHER4
            return CipherSettings(
                values[name], values.get(f"{name}_keyFormat", "").lower() == "rawkey", number("pageSize", d["page_size"]),
                number("kdfIterations", d["kdf_iterations"]), values.get(f"{name}_hmacAlgorithm", d["hmac"]).upper(),
                values.get(f"{name}_kdfAlgorithm", d["kdf"]).upper(), number("plaintextHeaderSize", 0))
    return None


class MainWindow(QMainWindow):
    logged = pyqtSignal(str, str, str)

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        theme.apply(settings["general/theme"])  # before any icon is drawn
        self.db = Database()
        self.db.log_listeners.append(self.logged.emit)
        self.project_path = ""
        self.project_dirty = False
        self.loading_project = False
        self.extra_browsers: list[TableBrowser] = []
        self.watcher = QFileSystemWatcher(self)
        self.watcher.fileChanged.connect(self._file_changed)
        self._apply_quotes()
        self.setAcceptDrops(True)
        self.setDockNestingEnabled(True)
        self.resize(1320, 820)

        self.tree = SchemaTree(self)
        self.browser = TableBrowser(self)
        self.pragmas = PragmaTab(self)
        self.sql = ExecutePanel(self)
        self.tabs = QTabWidget(documentMode=True)
        structure = QWidget()
        box = QVBoxLayout(structure)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.structure_bar = QToolBar()
        self.structure_bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        box.addWidget(self.structure_bar)
        box.addWidget(self.tree)
        self.pages = dict(zip(TABS, (structure, self.browser, self.pragmas, self.sql)))
        for w, title in zip(self.pages.values(), (T("Database Structure"), T("Browse Data"), T("Edit Pragmas"), T("Execute SQL"))):
            self.tabs.addTab(w, title)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.setCentralWidget(self.tabs)
        self._build_docks()
        self._build_actions()
        self._build_status()

        for tree in (self.tree, self.schema_tree):
            tree.customContextMenuRequested.connect(lambda pos, t=tree: self._tree_menu(t, pos))
            tree.itemDoubleClicked.connect(lambda *_, t=tree: self._tree_double(t))
            tree.currentItemChanged.connect(lambda *_: self.update_actions())
        self._connect_browser(self.browser)
        self.sql.cell_changed.connect(self._sql_cell)
        self.sql.summary.connect(self.selection_label.setText)
        self.sql.running.connect(self._sql_running)
        self.sql.finished.connect(self._sql_finished)
        self.logged.connect(self._add_log)
        self.apply_preferences(first=True)
        self.setObjectName("main")
        if settings["general/geometry"]:
            self.restoreGeometry(QByteArray.fromHex(settings["general/geometry"].encode()))
        self.default_state = self.saveState()
        if settings["general/state"]:
            self.restoreState(QByteArray.fromHex(settings["general/state"].encode()))
        self.refresh_all()
        QTimer.singleShot(0, self.plot.apply_theme)  # once the chosen colour scheme is active

    # ================================================================ construction
    def _dock(self, title, widget, name, area=Qt.DockWidgetArea.RightDockWidgetArea) -> QDockWidget:
        d = QDockWidget(title, self)
        d.setObjectName(name)
        d.setWidget(widget)
        self.addDockWidget(area, d)
        return d

    def _build_docks(self):
        self.cell = CellPane(self)
        self.plot = PlotPane(self)
        self.plot.changed.connect(self.project_modified)
        self.schema_tree = SchemaTree(self)
        log = QWidget()
        v = QVBoxLayout(log)
        v.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.setContentsMargins(6, 4, 6, 0)
        self.log_source = QComboBox()
        for text, key in ((T("User"), "user"), (T("Application"), "app"), (T("Error Log"), "error")):
            self.log_source.addItem(text, key)
        clear = QPushButton(T("Clear"))
        row.addWidget(QLabel(T("Show SQL submitted by")))
        row.addWidget(self.log_source)
        row.addStretch()
        row.addWidget(clear)
        v.addLayout(row)
        self.logs = {k: SqlEditor(self.settings, read_only=True) for k in ("user", "app", "error")}
        for k, w in self.logs.items():
            v.addWidget(w, 1)
            w.setVisible(k == "user")
        self.log_source.currentIndexChanged.connect(
            lambda _: [w.setVisible(k == self.log_source.currentData()) for k, w in self.logs.items()])
        clear.clicked.connect(lambda: self._clear_log(self.log_source.currentData()))
        self.dock_cell = self._dock(T("Edit Database Cell"), self.cell, "dock_cell")
        self.dock_log = self._dock(T("SQL Log"), log, "dock_log")
        self.dock_plot = self._dock(T("Plot"), self.plot, "dock_plot")
        self.dock_schema = self._dock(T("DB Schema"), self.schema_tree, "dock_schema")
        self.tabifyDockWidget(self.dock_log, self.dock_plot)
        self.tabifyDockWidget(self.dock_plot, self.dock_schema)
        self.dock_log.raise_()
        self.resizeDocks([self.dock_cell], [430], Qt.Orientation.Horizontal)

    def _build_actions(self):
        a = lambda *args, **kw: action(self, *args, **kw)
        # File
        self.a_new = a(T("New Database..."), self.new_database, "Ctrl+N", "db-new")
        self.a_memory = a(T("New In-Memory Database"), self.new_memory)
        self.a_open = a(T("Open Database..."), self.open_dialog, "Ctrl+O", "db-open")
        self.a_open_ro = a(T("Open Database Read Only..."), lambda: self.open_dialog(True), "Ctrl+Shift+O")
        self.a_attach = a(T("Attach Database..."), self.attach_dialog, icon_name="attach")
        self.a_detach = a(T("Detach Database"), self.detach_current)
        self.a_close = a(T("Close Database"), self.close_database, "Ctrl+F4", "db-close")
        self.a_write = a(T("Write Changes"), self.write_changes, "Ctrl+S", "save")
        self.a_revert = a(T("Revert Changes"), self.revert_changes, icon_name="revert")
        self.a_undo = a(T("Undo"), self.undo, "Ctrl+Alt+Z", "undo", tip=T("Undo the last change made to the database"))
        self.a_save_as = a(T("Save Database As..."), self.save_database_as)
        self.a_import_sql = a(T("Database from SQL file..."), self.import_sql)
        self.a_import_csv = a(T("Table from CSV file..."), self.import_csv)
        self.a_import_clip = a(T("Table from CSV data in Clipboard..."), self.import_clipboard)
        self.a_export_sql = a(T("Database to SQL file..."), self.export_sql)
        self.a_export_csv = a(T("Table(s) as CSV file..."), lambda: self.export_tables("csv"))
        self.a_export_json = a(T("Table(s) to JSON..."), lambda: self.export_tables("json"))
        self.a_open_project = a(T("Open Project..."), self.open_project_dialog, icon_name="project")
        self.a_save_project = a(T("Save Project"), self.save_project, icon_name="save")
        self.a_save_project_as = a(T("Save Project As..."), lambda: self.save_project(True))
        self.a_close_project = a(T("Close Project"), self.close_project, "Ctrl+Shift+W")
        self.a_save_all = a(T("Save All"), self.save_all, "Ctrl+Shift+S")
        self.a_exit = a(T("Exit"), self.close, "Ctrl+Q")
        self.a_exit.setMenuRole(QAction.MenuRole.QuitRole)
        self.recent_menu = QMenu(T("Recent Files"), self)
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        bar = self.menuBar()
        m = bar.addMenu(T("File"))
        m.addActions([self.a_new, self.a_memory, self.a_open, self.a_open_ro, self.a_attach, self.a_detach, self.a_close])
        m.addSeparator()
        m.addActions([self.a_write, self.a_revert, self.a_undo, self.a_save_as])
        m.addSeparator()
        imp = m.addMenu(T("Import"))
        imp.addActions([self.a_import_sql, self.a_import_csv, self.a_import_clip])
        exp = m.addMenu(T("Export"))
        exp.addActions([self.a_export_sql, self.a_export_csv, self.a_export_json])
        m.addSeparator()
        m.addActions([self.a_open_project, self.a_save_project, self.a_save_project_as, self.a_close_project, self.a_save_all])
        m.addSeparator()
        m.addMenu(self.recent_menu)
        m.addAction(self.a_exit)
        # Edit
        self.a_create_table = a(T("Create Table..."), self.create_table, icon_name="table-add")
        self.a_create_index = a(T("Create Index..."), self.create_index, icon_name="index")
        self.a_modify = a(T("Modify Table..."), self.modify_object, icon_name="table-edit")
        self.a_delete = a(T("Delete Table..."), self.delete_object, icon_name="table-del")
        self.a_browse = a(T("Browse Table"), self.browse_object, icon_name="view")
        self.a_copy_create = a(T("Copy Create statement"), self.copy_create)
        self.a_export_one = a(T("Export as CSV file"), lambda: self.export_tables("csv"))
        self.a_refresh = a(T("Refresh"), self.refresh_all, icon_name="refresh")
        self.a_prefs = a(T("Preferences..."), self.preferences)
        self.a_prefs.setMenuRole(QAction.MenuRole.PreferencesRole)
        m = bar.addMenu(T("Edit"))
        m.addActions([self.a_create_table, self.a_modify, self.a_delete, self.a_create_index, self.a_browse, self.a_copy_create])
        m.addSeparator()
        m.addActions([self.a_refresh, self.a_prefs])
        self.structure_bar.addActions([self.a_create_table, self.a_create_index, self.a_modify, self.a_delete, self.a_refresh])
        # View
        m = bar.addMenu(T("View"))
        self.toolbars = []
        for title, name, acts in (
            (T("DB Toolbar"), "bar_db", (self.a_new, self.a_open, self.a_write, self.a_revert, self.a_undo)),
            (T("Project Toolbar"), "bar_project", (self.a_open_project, self.a_save_project)),
            (T("Extra DB Toolbar"), "bar_extra", (self.a_attach, self.a_close)),
        ):
            t = QToolBar(title, self)
            t.setObjectName(name)
            t.addActions(acts)
            self.addToolBar(t)
            self.toolbars.append(t)
        for i, name in enumerate(TABS):
            show = a(self.tabs.tabText(i), lambda on, i=i: self.tabs.setTabVisible(i, on), checkable=True)
            show.setChecked(True)
            m.addAction(show)
        m.addSeparator()
        m.addActions([d.toggleViewAction() for d in (self.dock_cell, self.dock_log, self.dock_plot, self.dock_schema)])
        m.addSeparator()
        m.addActions([t.toggleViewAction() for t in self.toolbars])
        m.addSeparator()
        m.addAction(a(T("New Data Browser"), self.new_browser))
        layout = m.addMenu(T("Window Layout"))
        layout.addAction(a(T("Reset Window Layout"), lambda: self.restoreState(self.default_state), "Alt+0"))
        layout.addAction(a(T("Simplify Window Layout"), self.simplify_layout, "Alt+Shift+0"))
        layout.addAction(a(T("Dock Windows at Bottom"), lambda: self.move_docks(Qt.DockWidgetArea.BottomDockWidgetArea)))
        layout.addAction(a(T("Dock Windows at Left Side"), lambda: self.move_docks(Qt.DockWidgetArea.LeftDockWidgetArea)))
        layout.addAction(a(T("Dock Windows at Top"), lambda: self.move_docks(Qt.DockWidgetArea.TopDockWidgetArea)))
        # Tools
        self.a_encrypt = a(T("Set Encryption..."), self.set_encryption, icon_name="lock")
        self.a_vacuum = a(T("Compact Database..."), self.compact)
        self.a_extension = a(T("Load Extension..."), self.load_extension)
        self.a_checks = [a(T("Integrity Check"), lambda: self.run_check("integrity_check")),
                         a(T("Quick Integrity Check"), lambda: self.run_check("quick_check")),
                         a(T("Foreign-Key Check"), lambda: self.run_check("foreign_key_check")),
                         a(T("Optimize"), lambda: self.run_check("optimize"))]
        m = bar.addMenu(T("Tools"))
        m.addActions([self.a_vacuum, self.a_encrypt, self.a_extension])
        m.addSeparator()
        m.addActions(self.a_checks)
        # Schema pane options
        self.drop_menu = QMenu(T("Drag && Drop inserts"), self)
        for text, key in ((T("SELECT Statement"), "select"), (T("INSERT Statement"), "insert"), (T("Just Names"), "names")):
            act = self.drop_menu.addAction(text, lambda k=key: self.settings.__setitem__("schema/drop", k))
            act.setData(key)
            act.setCheckable(True)
        self.drop_menu.addSeparator()
        for text, key in ((T("Qualified Names"), "schema/qualified"), (T("Enquoted Names"), "schema/enquoted")):
            act = self.drop_menu.addAction(text)
            act.setCheckable(True)
            act.setChecked(self.settings[key])
            act.toggled.connect(lambda on, k=key: self.settings.__setitem__(k, on))
        self.drop_menu.aboutToShow.connect(lambda: [x.setChecked(x.data() == self.settings["schema/drop"])
                                                    for x in self.drop_menu.actions() if x.data()])
        self.a_counts = a(T("Show Row Counts"), self._toggle_counts, checkable=True)
        self.a_counts.setChecked(self.settings["schema/row_counts"])
        # Help
        m = bar.addMenu(T("Help"))
        m.addAction(a(T("What's This?"), QWhatsThis.enterWhatsThisMode, "Shift+F1"))
        for text, url, key in ((T("SQLite Documentation"), "https://www.sqlite.org/lang.html", "F1"),
                               (T("Wiki of the original DB Browser for SQLite"), "https://github.com/sqlitebrowser/sqlitebrowser/wiki", None),
                               (T("SQLCipher FAQ"), "https://discuss.zetetic.net/c/sqlcipher/sqlcipher-faq", None)):
            m.addAction(a(text, lambda u=url: QDesktopServices.openUrl(QUrl(u)), key))
        about = a(T("About"), self.about)
        about.setMenuRole(QAction.MenuRole.AboutRole)
        m.addAction(about)

    def _build_status(self):
        bar = self.statusBar()
        self.selection_label, self.readonly_label = QLabel(), QLabel(T("Read only"))
        self.cipher_label, self.encoding_label = QLabel(T("Encrypted")), QLabel()
        for w in (self.selection_label, self.readonly_label, self.cipher_label, self.encoding_label):
            bar.addPermanentWidget(w)

    def simplify_layout(self):
        for d in (self.dock_log, self.dock_plot, self.dock_schema):
            d.hide()
        self.dock_cell.show()

    def move_docks(self, area):
        for d in (self.dock_cell, self.dock_log, self.dock_plot, self.dock_schema):
            self.addDockWidget(area, d)

    # ================================================================ helpers
    def guard(self, work) -> bool:
        """Run *work*; show errors, and offer to save first when it cannot run in a transaction."""
        try:
            work()
            return True
        except NeedsCommit:
            if self.need_saved(T("This operation cannot run while there are unsaved changes. Save them to the database first?")):
                return self.guard(work)
        except (Error, NotADatabase, OSError, ValueError, InterruptedError) as e:
            common.show_error(self, e)
        return False

    def need_saved(self, message) -> bool:
        if not self.db.dirty:
            return True
        if not common.confirm(self, message, T("Save")):
            return False
        return self.write_changes()

    def update_actions(self):
        is_open, dirty = self.db.is_open, self.db.dirty
        rw = is_open and not self.db.readonly
        on_disk = is_open and not self.db.is_memory
        for x in (self.a_close, self.a_attach, self.a_save_as, self.a_export_sql, self.a_export_csv, self.a_export_json,
                  self.a_refresh, self.a_extension, *self.a_checks):
            x.setEnabled(is_open)
        for x in (self.a_create_table, self.a_create_index, self.a_import_csv, self.a_import_clip, self.a_vacuum):
            x.setEnabled(rw)
        self.a_encrypt.setEnabled(rw and on_disk and HAS_CIPHER)
        self.a_write.setEnabled(dirty)
        self.a_revert.setEnabled(dirty)
        self.a_undo.setEnabled(self.db.can_undo)
        o = self.tree.current_object()
        editable = bool(o and rw and o.sql and not o.name.startswith("sqlite_"))
        kind = {"table": 0, "index": 1, "view": 2, "trigger": 3}[o.type] if o else 0
        self.a_modify.setText([T("Modify Table..."), T("Modify Index..."), T("Modify View..."), T("Modify Trigger...")][kind])
        self.a_delete.setText([T("Delete Table..."), T("Delete Index..."), T("Delete View..."), T("Delete Trigger...")][kind])
        self.a_modify.setEnabled(editable and not o.is_virtual)
        self.a_delete.setEnabled(editable)
        self.a_browse.setEnabled(bool(o and o.type in ("table", "view")))
        self.a_copy_create.setEnabled(bool(o and o.sql))
        self.a_detach.setEnabled(is_open and any(s not in ("main", "temp") for s, _ in self.db.schemas()))
        for x in (self.a_save_project, self.a_save_project_as, self.a_close_project):
            x.setEnabled(is_open or bool(self.project_path))
        name = T("In-Memory") if self.db.is_memory else os.path.basename(self.db.path)
        title = "DB Browser" + (f" - {name}" if is_open else "") + ("*" if dirty else "")
        if self.project_path:
            title += f" [{os.path.basename(self.project_path)}{'*' if self.project_dirty else ''}]"
        self.setWindowTitle(title)
        self.readonly_label.setVisible(is_open and self.db.readonly)
        self.cipher_label.setVisible(is_open and self.db.cipher is not None)
        self.encoding_label.setText(str(self.db.pragma("encoding")) if is_open else "")

    def refresh_schema(self):
        objects, columns, schema = [], {}, {}
        if self.db.is_open:
            try:
                objects = self.db.objects()
            except Error as e:
                common.show_error(self, e)
            for o in objects:
                if o.type in ("table", "view"):
                    try:
                        columns[o.schema, o.name] = self.db.columns(o.schema, o.name)
                    except Error:
                        columns[o.schema, o.name] = []  # e.g. a view on a missing table
                    schema[o.name] = [c.name for c in columns[o.schema, o.name]]
        for tree in (self.tree, self.schema_tree):
            tree.refresh(objects, columns)
        self.sql.set_schema(schema)
        for log in self.logs.values():
            log.set_schema(schema)
        self.cell.expr.set_schema(schema)

    def refresh_all(self):
        self.refresh_schema()
        for b in (self.browser, *self.extra_browsers):
            b.refresh_tables()
        self.pragmas.refresh()
        self.update_actions()

    def after_change(self):
        """Something in the database changed that may include the schema."""
        self.refresh_all()

    def data_changed(self, source=None):
        for b in (self.browser, *self.extra_browsers):
            if b is not source and b.obj:
                b.refresh()
        self.update_actions()

    def _clear_log(self, key):
        self.logs[key].setReadOnly(False)
        self.logs[key].clear()
        self.logs[key].setReadOnly(True)

    def _add_log(self, stamp, sql, source):
        w = self.logs[source]
        w.setReadOnly(False)
        if w.lines() > 5000:
            w.setSelection(0, 0, 2500, 0)
            w.removeSelectedText()
        w.append(f"-- {stamp}\n{sql.strip()[:20000]}\n")
        w.setReadOnly(True)
        w.SendScintilla(w.SCI_DOCUMENTEND)

    # ================================================================ opening and closing
    def _options(self) -> OpenOptions:
        s = self.settings
        return OpenOptions(s["db/foreign_keys"], not s["ext/disable_regexp"], s["ext/extras"], s["ext/allow_sql"],
                           s["ext/list"], s["db/init_sql"])

    def _db_filter(self):
        return f"{T('Database files')} ({self.settings['general/extensions']});;{T('All files')} (*)"

    def close_database(self) -> bool:
        """Close the database after asking about unsaved changes. False if the user cancels."""
        if self.sql.runner:
            common.show_error(self, T("SQL is still being executed. Stop it first."))
            return False
        if not self.db.is_open:
            return True
        if self.db.dirty:
            choice = common.ask_save(self, T("Save the changes made to the database %1?", os.path.basename(self.db.path)))
            if choice == "cancel" or choice == "save" and not self.write_changes():
                return False
        if self.watcher.files():
            self.watcher.removePaths(self.watcher.files())
        self.db.close()
        self.browser.obj = None
        self.browser.states.clear()
        self.pragmas.like = "0"
        for b in list(self.extra_browsers):
            b.parentWidget().close()
        self.refresh_all()
        return True

    def new_database(self):
        path = common.save_file(self, self.settings, T("New Database..."), self._db_filter(), "")
        if path:
            if not os.path.splitext(path)[1]:
                path += ".db"
                if os.path.exists(path) and not common.confirm(self, T("%1 already exists. Replace it?", path)):
                    return
            if self.create_database(path):
                self.create_table()

    def create_database(self, path) -> bool:
        if not self.close_database():
            return False

        def work():
            for suffix in ("", "-wal", "-shm", "-journal"):
                if os.path.exists(path + suffix):
                    os.remove(path + suffix)
            self.db.options = self._options()
            self.db.open(path)
            self.db.execute(f'PRAGMA encoding = "{self.settings["db/encoding"]}"')
            self.db.set_pragma("user_version", 0)
            self.db.vacuum()  # writes the header, so the file exists from now on
        ok = self.guard(work)
        if ok:
            self._add_recent(path)
        self.refresh_all()
        return ok

    def new_memory(self):
        if self.close_database():
            self.db.options = self._options()
            self.guard(lambda: self.db.open(":memory:"))
            self.refresh_all()
            self.create_table()

    def open_dialog(self, readonly=False):
        path = common.open_file(self, self.settings, T("Open Database..."), self._db_filter())
        if path:
            self.open_path(path, readonly)

    def open_path(self, path, readonly=False) -> bool:
        """Open a database or project; asks for a password when needed."""
        if not os.path.isfile(path):
            common.show_error(self, T("The file %1 does not exist.", path))
            return False
        if path.lower().endswith(".sqbpro"):
            return self.open_project(path)
        if self.db.is_open and not self.close_database():
            return False
        self.db.options = self._options()
        readonly = readonly or not os.access(path, os.W_OK)
        cipher = env_cipher(path) if self.settings["db/search_env"] else None
        while True:
            try:
                self.db.open(path, readonly, cipher)
                break
            except NotADatabase:
                if not HAS_CIPHER:
                    common.show_error(self, T("%1 is not a SQLite database.", path))
                    return False
                dialog = CipherDialog(False, self, os.path.basename(path))
                if not dialog.exec() or not dialog.settings():
                    self.refresh_all()
                    return False
                cipher = dialog.settings()
            except (Error, OSError, ValueError) as e:
                common.show_error(self, e)
                self.refresh_all()
                return False
        self._add_recent(path)
        if readonly and self.settings["db/watch_readonly"]:
            self.watcher.addPath(path)
        self.refresh_all()
        return True

    def _file_changed(self, path):
        if path not in self.watcher.files() and os.path.exists(path):
            self.watcher.addPath(path)
        if self.db.is_open and self.db.readonly:
            self.refresh_all()

    def _add_recent(self, path):
        path = os.path.abspath(path)
        recent = [path] + [p for p in self.settings["general/recent"] if p != path]
        self.settings["general/recent"] = recent[:self.settings["general/max_recent"]]

    def _fill_recent(self):
        self.recent_menu.clear()
        self.recent_menu.setToolTipsVisible(True)
        for i, p in enumerate(self.settings["general/recent"][:self.settings["general/max_recent"]]):
            act = self.recent_menu.addAction(f"{i + 1}  {os.path.basename(p)}", lambda p=p: self.open_path(
                p, bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)))
            act.setToolTip(p + "\n" + T("Hold Shift to open read only"))
            if i < 9:
                act.setShortcut(f"Ctrl+{i + 1}")
        self.recent_menu.addSeparator()
        self.recent_menu.addAction(T("Clear List"), lambda: self.settings.__setitem__("general/recent", []))

    def attach_dialog(self):
        path = common.open_file(self, self.settings, T("Attach Database..."), self._db_filter())
        if not path or not self.need_saved(T("Databases can only be attached outside a transaction. Save the pending changes first?")):
            return
        default = re.sub(r"\W", "_", Path(path).stem) or "db"
        name, ok = QInputDialog.getText(self, T("Attach Database..."), T("Name to use for the attached database:"), text=default)
        if ok and name.strip():
            self.attach(path, name.strip())

    def attach(self, path, name, cipher=None):
        while True:
            try:
                self.db.attach(path, name, cipher)
                break
            except NotADatabase:
                dialog = CipherDialog(False, self, os.path.basename(path))
                if not HAS_CIPHER or not dialog.exec() or not dialog.settings():
                    return
                cipher = dialog.settings()
            except (Error, NeedsCommit) as e:
                common.show_error(self, e)
                return
        self.refresh_all()
        self.project_modified()

    def detach_current(self, name=None):
        names = [s for s, _ in self.db.schemas() if s not in ("main", "temp")]
        name = name or self.tree.current_schema()
        if name not in names:
            if len(names) > 1:
                name, ok = QInputDialog.getItem(self, T("Detach Database"), T("Database:"), names, 0, False)
                if not ok:
                    return
            else:
                name = names[0]
        if self.guard(lambda: self.db.detach(name)):
            self.refresh_all()
            self.project_modified()

    # ---- transactions ----
    def write_changes(self) -> bool:
        ok = self.guard(self.db.save)
        self.pragmas.refresh()
        self.update_actions()
        return ok

    def revert_changes(self):
        if common.confirm(self, T("Undo all changes made since the last save?"), T("Revert Changes")):
            self.guard(self.db.revert)
            self.refresh_all()

    def undo(self):
        self.guard(self.db.undo)
        self.refresh_all()

    def save_database_as(self):
        if not self.need_saved(T("This operation cannot run while there are unsaved changes. Save them to the database first?")):
            return
        path = common.save_file(self, self.settings, T("Save Database As..."), self._db_filter(), os.path.basename(self.db.path).strip(":"))
        if path and self.guard(lambda: self.db.save_as(path)):
            self.open_path(path)

    # ================================================================ import and export
    def import_sql(self):
        path = common.open_file(self, self.settings, T("Database from SQL file..."), T("SQL files") + " (*.sql *.txt);;" + T("All files") + " (*)")
        if not path:
            return
        fresh = not self.db.is_open or common.confirm(
            self, T("Create a new database for the imported data? Otherwise it is added to the current database."), T("New Database..."))
        if fresh:
            target = common.save_file(self, self.settings, T("New Database..."), self._db_filter(), Path(path).stem + ".db")
            if not target or not self.create_database(target):
                return
        self.import_sql_file(path)

    def import_sql_file(self, path) -> bool:
        def work():
            with open(path, encoding="utf-8-sig", errors="surrogateescape", newline="") as f, common.busy():
                transfer.import_sql(self.db, f.read())
        ok = self.guard(work)
        self.refresh_all()
        if ok:
            self.statusBar().showMessage(T("Import completed."), 5000)
        return ok

    def import_csv(self, files=None):
        files = files or common.open_file(self, self.settings, T("Table from CSV file..."),
                                          T("Text files") + " (*.csv *.tsv *.txt);;" + T("All files") + " (*)", many=True)
        if files:
            self._csv_dialog(files, None)

    def import_clipboard(self):
        text = QApplication.clipboard().text()
        if text.strip():
            self._csv_dialog([], text)
        else:
            common.show_error(self, T("The clipboard does not contain text."))

    def _csv_dialog(self, files, clipboard):
        dialog = ImportCsvDialog(self.db, self.settings, files, clipboard, self)
        if dialog.exec():
            self.refresh_all()
            self.statusBar().showMessage(T("%1 rows imported.", dialog.count), 5000)

    def export_sql(self):
        names = [o.name for o in self.db.tables() if o.schema == "main"]
        dialog = ExportSqlDialog(names, [o.name for o in self.tree.selected_objects() if o.type == "table"], self)
        if not names or not dialog.exec():
            return
        path = common.save_file(self, self.settings, T("Database to SQL file..."), T("SQL files") + " (*.sql)",
                                Path(self.db.path.strip(":")).stem + ".sql")
        if path and self.guard(lambda: self._dump(path, dialog.options())):
            self.statusBar().showMessage(T("Export completed."), 5000)

    def _dump(self, path, options):
        tmp = path + ".part"
        try:
            with transfer.open_export(tmp) as out, common.busy():
                transfer.export_sql(self.db, out, **options)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def export_tables(self, kind):
        tables = self.db.tables(views=True)
        if not tables:
            return
        dialog = ExportDataDialog(kind, tables, [o.name for o in self.tree.selected_objects()], self)
        if not dialog.exec():
            return
        objs = dialog.objects()
        if len(objs) == 1:
            path = common.save_file(self, self.settings, T("Export"), f"{kind.upper()} (*.{kind})", f"{objs[0].name}.{kind}")
            targets = [path] if path else []
        else:
            folder = QFileDialog.getExistingDirectory(self, T("Choose a folder for the files"), self.settings.start_dir())
            targets = [os.path.join(folder, re.sub(r'[/\\:*?"<>|]', "_", o.name) + f".{kind}") for o in objs] if folder else []
            taken = [os.path.basename(t) for t in targets if os.path.exists(t)]
            if taken and not common.confirm(self, T("%1 already exists. Replace it?", ", ".join(taken))):
                return

        def work():
            with common.busy():
                for o, target in zip(objs, targets):
                    cur = self.db.execute(f"SELECT * FROM {o.full_name}")
                    dialog.write(target, [d[0] for d in cur.description], cur)
        if targets and self.guard(work):
            self.statusBar().showMessage(T("Export completed."), 5000)

    def export_rows(self, headers, rows, kind, name):
        dialog = ExportDataDialog(kind, parent=self)
        if dialog.exec():
            path = common.save_file(self, self.settings, T("Export"), f"{kind.upper()} (*.{kind})", f"{name}.{kind}")
            if path:
                self.guard(lambda: dialog.write(path, headers, rows))

    def export_query(self, headers, sql, kind, name):
        self.export_rows(headers, (r for r in self.db.execute(sql)), kind, name)

    def save_query_as(self, sql, kind):
        """Create a view or table from a SELECT."""
        name, ok = QInputDialog.getText(self, T("Save as view") if kind == "VIEW" else T("Save Table As..."), T("Name:"))
        if ok and name.strip():
            def work():
                with self.db.change():
                    self.db.execute(f"CREATE {kind} {quote_id(name.strip())} AS {sql}")
            if self.guard(work):
                self.refresh_all()

    # ================================================================ schema editing
    def create_table(self):
        if self.db.is_open and EditTableDialog(self.db, self.settings, parent=self).exec():
            self.refresh_all()

    def create_index(self):
        o = self.tree.current_object()
        table = o.name if o and o.type == "table" else (o.table if o else "")
        if EditIndexDialog(self.db, self.settings, o.schema if o else "main", None, table, self).exec():
            self.refresh_all()

    def modify_object(self, obj=None):
        o = obj or self.tree.current_object()
        if not o:
            return
        if o.type in ("view", "trigger"):  # edited as SQL, like the original
            text = f"DROP {o.type.upper()} {o.full_name};\n{o.sql.rstrip(';')};"
            self.sql.add_tab(text, o.name)
            self.show_tab("query")
            return
        try:
            if o.type == "index":
                dialog = EditIndexDialog(self.db, self.settings, o.schema, parse_index(o.sql), parent=self)
            else:
                table = parse_table(o.sql)
                if self.db.dirty and self.db.pragma("foreign_keys") and not self.need_saved(
                        T("Changing a table requires saving the pending changes first. Save them now?")):
                    return
                dialog = EditTableDialog(self.db, self.settings, o, table, self)
        except ParseError as e:
            common.show_error(self, T("The definition of %1 could not be understood: %2", o.name, e))
            return
        if dialog.exec():
            self.refresh_all()

    def delete_object(self):
        objs = [o for o in self.tree.selected_objects() if o.sql and not o.name.startswith("sqlite_")] or \
            [o for o in [self.tree.current_object()] if o]
        names = ", ".join(o.name for o in objs)
        if objs and common.confirm(self, T("Delete %1? All data in a deleted table is lost, but you can still revert the change until you save.", names), T("Delete")):
            def work():
                with self.db.change():
                    for o in objs:
                        if self.db.find(o.schema, o.name):  # may be gone with its table
                            self.db.drop(o)
            self.guard(work)
            self.refresh_all()

    def browse_object(self, obj=None):
        o = obj or self.tree.current_object()
        if o and o.type in ("table", "view"):
            self.show_tab("browser")
            self.browser.select_table(o.schema, o.name)

    def copy_create(self):
        o = self.tree.current_object()
        if o:
            QApplication.clipboard().setText(o.sql + ";")

    def _tree_double(self, tree):
        it = tree.currentItem()
        o = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if getattr(o, "type", "") in ("table", "view"):
            self.browse_object(o)

    def _tree_menu(self, tree, pos):
        if tree is self.schema_tree:
            o = tree.current_object()
            if o:
                self.tree.select_object(o.schema, o.name)
        self.update_actions()
        menu = QMenu(self)
        schema = tree.current_schema()
        if schema and schema not in ("main", "temp"):
            menu.addAction(T("Detach Database"), lambda: self.detach_current(schema))
            menu.addSeparator()
        menu.addActions([self.a_browse, self.a_modify, self.a_delete])
        menu.addSeparator()
        menu.addActions([self.a_copy_create, self.a_export_one, self.a_export_json])
        menu.addSeparator()
        menu.addMenu(self.drop_menu)
        menu.addAction(self.a_counts)
        menu.exec(tree.viewport().mapToGlobal(pos))

    def _toggle_counts(self, on):
        self.settings["schema/row_counts"] = on
        self.refresh_schema()

    # ================================================================ tools
    def set_encryption(self):
        dialog = CipherDialog(True, self)
        if dialog.exec():
            new = dialog.settings()
            if new is None and self.db.cipher is None:
                return

            def work():
                with common.busy():
                    self.db.set_encryption(new)
            self.guard(work)
            self.refresh_all()

    def compact(self):
        names = [s for s, _ in self.db.schemas() if s != "temp"]
        message = T("Compact the database? This rewrites the whole file and saves pending changes.")
        if common.confirm(self, message, T("Compact")):
            before = os.path.getsize(self.db.path) if os.path.exists(self.db.path) else 0
            if self.write_changes() and self.guard(lambda: self.db.vacuum(names)):
                after = os.path.getsize(self.db.path) if os.path.exists(self.db.path) else 0
                self.statusBar().showMessage(T("Compacted: %1 bytes freed.", max(before - after, 0)), 8000)
            self.update_actions()

    def load_extension(self):
        path = common.open_file(self, self.settings, T("Load Extension..."), T("Extensions") + " (*.so *.dylib *.dll);;" + T("All files") + " (*)")
        if path and self.guard(lambda: self.db.load_extension(path)):
            common.show_info(self, T("Extension loaded."))

    def run_check(self, name):
        """Show the outcome of a check in a new SQL tab."""
        self.show_tab("query")
        self.sql.add_tab(f"PRAGMA {name};", name)
        self.sql.run()

    def about(self):
        cipher = self.db.conn.execute("PRAGMA cipher_version").fetchone() if self.db.is_open and HAS_CIPHER else None
        common.show_info(self, T("A Python clone of DB Browser for SQLite.") + f"\n\n{T('Version')} {__version__}\n"
                         f"SQLite {driver.sqlite_version}\nSQLCipher {cipher[0] if cipher else '✓' if HAS_CIPHER else '✗'}", T("About"))

    # ================================================================ panes
    def show_tab(self, name):
        self.tabs.setCurrentWidget(self.pages[name])

    def _tab_changed(self, _):
        self.selection_label.clear()
        if self.tabs.currentWidget() is self.browser:
            self._browser_cell(self.browser)
            self._plot_from(self.browser)
        elif self.tabs.currentWidget() is self.sql and self.sql.current():
            self._sql_cell(self.sql.current())
            self._plot_from(self.sql.current())

    def _connect_browser(self, b):
        b.cell_changed.connect(self._browser_cell)
        b.data_changed.connect(lambda b=b: self.data_changed(b))
        b.table_loaded.connect(self._plot_from)
        b.summary.connect(self.selection_label.setText)

    def new_browser(self):
        b = TableBrowser(self)
        self.extra_browsers.append(b)
        self._connect_browser(b)
        d = self._dock(T("Browse Data") + f" {len(self.extra_browsers) + 1}", b, f"dock_browser{len(self.extra_browsers)}",
                       Qt.DockWidgetArea.BottomDockWidgetArea)
        d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        d.destroyed.connect(lambda _=None, b=b: self.extra_browsers.remove(b) if b in self.extra_browsers else None)
        b.refresh_tables()
        return b

    def _browser_cell(self, b):
        i, m = b.grid.currentIndex(), b.model
        if not i.isValid() or i.row() >= m.total or i.column() >= len(m.headers):
            self.cell.show_value(None, None, "")
            return
        row, col = i.row(), i.column()
        apply_to = None
        if m.is_writable(col):
            key = m.key(row)

            def apply_to(value):
                if row >= m.total or m.key(row) != key:
                    common.show_error(self, T("The edited row is no longer shown at the same place. Select the cell again."))
                    return
                b._write_cells([(row, col, value)])
        try:
            value = m.stored_value(row, col)
        except Error as e:
            value = str(e)
        self.cell.show_value(value, apply_to, f"{m.obj.name} · {m.headers[col]} · {T('row %1', row + 1)}" if m.obj else "")

    def _sql_cell(self, tab: SqlTab):
        i = tab.grid.currentIndex()
        if i.isValid():
            self.cell.show_value(tab.model.value(i.row(), i.column()), None, f"{tab.model.headers[i.column()]} · {T('row %1', i.row() + 1)}")
        else:
            self.cell.show_value(None, None, "")

    def show_cell_editor(self):
        self.dock_cell.show()
        self.dock_cell.setFloating(True)
        self.dock_cell.raise_()

    def _plot_from(self, source):
        if isinstance(source, TableBrowser):
            title = f"{source.obj.schema}.{source.obj.name}" if source.obj else ""
        else:
            title = "sql:" + self.sql.names.get(source, "")
        self.plot.set_source(source.model, title)

    def _sql_running(self, on):
        """While a worker thread uses the connection nothing else may touch it."""
        for name in ("structure", "browser", "pragmas"):
            self.pages[name].setEnabled(not on)
        self.menuBar().setEnabled(not on)
        for w in (*self.toolbars, self.dock_schema, self.dock_cell, self.dock_plot, *self.extra_browsers):
            w.setEnabled(not on)
        for i in range(3):
            self.tabs.setTabEnabled(i, not on)

    def _sql_finished(self):
        self.refresh_all()
        if self.sql.current():
            self._plot_from(self.sql.current())

    # ================================================================ preferences
    def _apply_quotes(self):
        set_quote_style('"`['[self.settings["sql/quotes"]])

    def apply_preferences(self, first=False):
        s = self.settings
        if theme.apply(s["general/theme"]):
            self.refresh_icons()
        self.plot.apply_theme()
        self._apply_quotes()
        style = Qt.ToolButtonStyle(s["general/toolbar_style"])
        for t in self.toolbars:
            t.setToolButtonStyle(style)
        if not first:
            for b in (self.browser, *self.extra_browsers):
                b.reload_settings()
            self.sql.reload_settings()
            self.cell.reload_settings()
            for w in self.logs.values():
                w.reload_settings()
            self.refresh_schema()

    def preferences(self):
        if PreferencesDialog(self.settings, self).exec():
            self.apply_preferences()

    def refresh_icons(self):
        for act in self.findChildren(QAction):
            if act.property("icon_name"):
                act.setIcon(common.icon(act.property("icon_name")))

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.PaletteChange and hasattr(self, "logs") and hasattr(self, "default_state"):
            dark = common.dark_mode()
            if getattr(self, "_was_dark", None) != dark:
                self._was_dark = dark
                self.refresh_icons()
                self.sql.reload_settings()
                self.cell.reload_settings()
                for w in self.logs.values():
                    w.reload_settings()
                self.plot.apply_theme()
                self.refresh_schema()

    # ================================================================ projects
    def project_modified(self):
        if self.project_path and not self.loading_project and not self.project_dirty:
            self.project_dirty = True
            self.update_actions()

    def current_project(self) -> Project:
        schemas = self.db.schemas() if self.db.is_open else []
        tabs = [(self.sql.names[t], t.editor.text(), t.path) for t in self.sql.all_tabs()]
        pragmas = {k: str(self.db.pragma(k)) for k in ("foreign_keys", "synchronous", "temp_store", "wal_autocheckpoint")} if schemas else {}
        pragmas["case_sensitive_like"] = self.pragmas.like
        table = self.browser.obj
        return Project(self.db.path, self.db.readonly, [(n, p) for n, p in schemas if n not in ("main", "temp") and p], pragmas, tabs,
                       self.sql.tabs.currentIndex(), TABS[self.tabs.currentIndex()],
                       {"browse": self.browser.states, "table": [table.schema, table.name] if table else None,
                        "plot": self.plot.remembered, "line": self.plot.line.currentText(), "shape": self.plot.shape.currentText()})

    def save_project(self, ask=False) -> bool:
        path = self.project_path
        if ask or not path:
            path = common.save_file(self, self.settings, T("Save Project As..."), T("Project files") + " (*.sqbpro)",
                                    (Path(self.db.path.strip(":")).stem or "project") + ".sqbpro")
        if not path:
            return False
        project = self.current_project()
        if not self.project_path and self.settings["general/prompt_save_sql"] and any(t[1].strip() for t in project.sql_tabs):
            if not common.confirm(self, T("Include the contents of the SQL tabs in the project file?")):
                project.sql_tabs = [t for t in project.sql_tabs if t[2]]
        # Tabs that belong to a file are stored as a link to it.
        project.sql_tabs = [(n, "" if f else text, f) for n, text, f in project.sql_tabs]
        if not self.guard(lambda: project.save(path)):
            return False
        self.project_path, self.project_dirty = path, False
        self._add_recent(path)
        self.update_actions()
        return True

    def save_all(self):
        if self.db.dirty and not self.write_changes():
            return
        for t in self.sql.all_tabs():
            if t.path and t.editor.isModified():
                self.sql.save_file(tab=t)
        if self.project_path:
            self.save_project()

    def open_project_dialog(self):
        path = common.open_file(self, self.settings, T("Open Project..."), T("Project files") + " (*.sqbpro)")
        if path:
            self.open_project(path)

    def open_project(self, path) -> bool:
        try:
            p = Project.load(path)
        except (OSError, ValueError) as e:
            common.show_error(self, T("%1 is not a valid project file.", path) + f"\n{e}")
            return False
        if not self.close_project():
            return False
        self.loading_project = True
        try:
            if p.db_path == ":memory:":
                self.db.options = self._options()
                self.guard(lambda: self.db.open(":memory:"))
            elif p.db_path and not self.open_path(p.db_path, p.readonly):
                return False
            for name, file in p.attached:
                if os.path.isfile(file):
                    self.attach(file, name)
                else:
                    common.show_error(self, T("The file %1 does not exist.", file))
            if self.db.is_open:
                for k in ("foreign_keys", "synchronous", "temp_store", "wal_autocheckpoint", "case_sensitive_like"):
                    if p.pragmas.get(k, "").isdigit():
                        self.db.set_pragma(k, p.pragmas[k])
                self.pragmas.like = "1" if p.pragmas.get("case_sensitive_like") == "1" else "0"
            if p.sql_tabs:
                self.sql.clear()
                for name, text, file in p.sql_tabs:
                    if file and os.path.isfile(file):
                        self.sql.open_path(file)
                    else:
                        self.sql.add_tab(text, name)
                if not self.sql.tabs.count():
                    self.sql.add_tab()
                self.sql.tabs.setCurrentIndex(p.current_sql)
            states = p.state.get("browse")
            if isinstance(states, dict):
                self.browser.states = {k: v for k, v in states.items() if isinstance(v, dict)}
            if isinstance(p.state.get("plot"), dict):
                self.plot.remembered = p.state["plot"]
                self.plot.line.setCurrentText(p.state.get("line", "Line"))
                self.plot.shape.setCurrentText(p.state.get("shape", "Disc"))
            self.refresh_all()
            table = p.state.get("table")
            if isinstance(table, list) and len(table) == 2:
                self.browser.select_table(*table)
            self.show_tab(p.main_tab)
        finally:
            self.loading_project = False
        self.project_path, self.project_dirty = os.path.abspath(path), False
        self._add_recent(path)
        self.update_actions()
        return True

    def close_project(self) -> bool:
        """Close the project, or just the database when there is none. False if the user cancels."""
        if self.project_path and self.project_dirty:
            choice = common.ask_save(self, T("Save the changes made to the project %1?", os.path.basename(self.project_path)))
            if choice == "cancel" or choice == "save" and not self.save_project():
                return False
        if not self.close_database():
            return False
        if self.project_path:
            self.project_path, self.project_dirty = "", False
            self.sql.clear()
            self.sql.add_tab()
            self.project_dirty = False
            self.plot.remembered = {}
        self.update_actions()
        return True

    # ================================================================ window events
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        csvs = [f for f in files if f.lower().endswith((".csv", ".tsv"))]
        for f in files:
            if f.lower().endswith(".sql"):
                self.show_tab("query")
                self.sql.open_path(f)
            elif f not in csvs:
                self.open_path(f)
                break
        if csvs and self.db.is_open and not self.db.readonly:
            self.import_csv(csvs)

    def closeEvent(self, e):
        for t in self.sql.all_tabs():
            if t.path and t.editor.isModified():
                choice = common.ask_save(self, T("Save the changes made to the file %1?", t.path))
                if choice == "cancel" or choice == "save" and not self.sql.save_file(tab=t):
                    e.ignore()
                    return
        if not self.close_project():
            e.ignore()
            return
        self.cell.cleanup()
        self.settings["general/geometry"] = bytes(self.saveGeometry().toHex()).decode()
        self.settings["general/state"] = bytes(self.saveState().toHex()).decode()
        try:
            self.settings.save()
        except OSError:
            pass  # losing the window layout must not block closing
        e.accept()


