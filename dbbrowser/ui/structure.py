"""The schema tree (Database Structure tab and DB Schema pane) and the pragma editor."""
from __future__ import annotations

from PyQt6.QtCore import QMimeData, Qt
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QPushButton, QScrollArea,
                             QSpinBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..core.database import Error, SchemaObject
from ..core.schema import ParseError, parse_index
from ..core.sqltext import quote_id
from . import common
from .i18n import T

ROLE = Qt.ItemDataRole.UserRole


class SchemaTree(QTreeWidget):
    def __init__(self, main):
        super().__init__()
        self.main, self.db, self.settings = main, main.db, main.settings
        self.setHeaderLabels([T("Name"), T("Type"), T("Schema")])
        self.setColumnWidth(0, 300)
        self.setColumnWidth(1, 130)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setUniformRowHeights(True)

    def refresh(self, objects: list[SchemaObject], columns: dict) -> None:
        expanded = {self._path(it) for it in self._walk() if it.isExpanded()}
        first = not self.topLevelItemCount()
        selected = {self._path(it) for it in self.selectedItems()}
        self.clear()
        if not self.db.is_open:
            return
        flat = self.settings["db/hide_linebreaks"]
        size = self.settings["db/structure_font_size"]
        if size:
            f = self.font()
            f.setPointSize(size)
            self.setFont(f)

        def sql_text(s):
            return " ".join(s.split()) if flat else s.replace("\n", " ")
        schemas = [s for s, _ in self.db.schemas() if s != "temp"]
        if any(o.schema == "temp" for o in objects):
            schemas.append("temp")
        for schema in schemas:
            mine = [o for o in objects if o.schema == schema]
            parent: QTreeWidget | QTreeWidgetItem = self
            if schema != "main":
                parent = QTreeWidgetItem(self, [T("Temporary") if schema == "temp" else schema])
                parent.setIcon(0, common.icon("db-open"))
                parent.setData(0, ROLE, ("schema", schema))
            for kind, title, ic in (("table", T("Tables"), "table"), ("index", T("Indices"), "index"),
                                    ("view", T("Views"), "view"), ("trigger", T("Triggers"), "trigger")):
                objs = [o for o in mine if o.type == kind]
                group = QTreeWidgetItem(parent, [f"{title} ({len(objs)})"])
                group.setIcon(0, common.icon("folder"))
                group.setData(0, ROLE, ("group", schema, kind))
                for o in objs:
                    label = o.name
                    if self.settings["schema/row_counts"] and kind == "table":
                        try:
                            label += f" [{self.db.row_count(o)}]"
                        except Error:
                            pass
                    it = QTreeWidgetItem(group, [label, T("Virtual") if o.is_virtual else "", sql_text(o.sql)])
                    it.setIcon(0, common.icon(ic))
                    it.setToolTip(2, o.sql)
                    it.setData(0, ROLE, o)
                    if kind == "index" and o.sql:
                        try:
                            for c in parse_index(o.sql).columns:
                                QTreeWidgetItem(it, [c.name, c.order]).setData(0, ROLE, ("column", o, c.name))
                        except ParseError:
                            pass
                    for c in columns.get((o.schema, o.name), ()) if kind in ("table", "view") else ():
                        child = QTreeWidgetItem(it, [c.name, c.type, f"{quote_id(c.name)} {c.type}".strip()
                                                     + (" NOT NULL" if c.notnull else "") + (f" DEFAULT {c.default}" if c.default is not None else "")])
                        child.setIcon(0, common.icon("key" if c.pk else "column"))
                        child.setData(0, ROLE, ("column", o, c.name))
        for it in self._walk():
            path = self._path(it)
            data = it.data(0, ROLE)
            default = isinstance(data, tuple) and (data[0] == "schema" or data[0] == "group" and data[2] == "table")
            it.setExpanded(path in expanded or (first and default))
            it.setSelected(path in selected)

    def _walk(self):
        stack = [self.topLevelItem(i) for i in range(self.topLevelItemCount())]
        while stack:
            it = stack.pop()
            yield it
            stack += [it.child(i) for i in range(it.childCount())]

    @staticmethod
    def _path(it) -> tuple:
        d = it.data(0, ROLE)
        if isinstance(d, SchemaObject):
            return d.schema, d.type, d.name
        return d if d[0] != "column" else (d[1].schema, d[1].type, d[1].name, d[2])

    def current_object(self) -> SchemaObject | None:
        it = self.currentItem()
        d = it.data(0, ROLE) if it else None
        return d if isinstance(d, SchemaObject) else d[1] if d and d[0] == "column" else None

    def selected_objects(self) -> list[SchemaObject]:
        out = [it.data(0, ROLE) for it in self.selectedItems()]
        return [d for d in out if isinstance(d, SchemaObject)]

    def current_schema(self) -> str | None:
        it = self.currentItem()
        d = it.data(0, ROLE) if it else None
        return d[1] if isinstance(d, tuple) and d[0] == "schema" else None

    def select_object(self, schema, name) -> None:
        for it in self._walk():
            d = it.data(0, ROLE)
            if isinstance(d, SchemaObject) and (d.schema, d.name) == (schema, name):
                self.setCurrentItem(it)
                return

    # ---- dragging names or statements into the SQL editor ----
    def drop_text(self, datas) -> str:
        s, out = self.settings, []

        def name(o, col=None):
            q = quote_id if s["schema/enquoted"] else str
            parts = ([o.schema] if s["schema/qualified"] and o.schema != "main" and not col else []) + [o.name]
            if col:
                parts = [o.name, col] if s["schema/qualified"] else [col]
            return ".".join(map(q, parts))
        for d in datas:
            if isinstance(d, tuple):
                if d[0] == "column":
                    out.append(name(d[1], d[2]))
                continue
            kind = s["schema/drop"]
            if d.type not in ("table", "view") or kind == "names":
                out.append(name(d))
                continue
            cols = [quote_id(c.name) if s["schema/enquoted"] else c.name
                    for c in self.db.columns(d.schema, d.name) if not c.hidden or kind == "select"]
            if kind == "select":
                out.append(f"SELECT {', '.join(cols)} FROM {name(d)};\n")
            else:
                out.append(f"INSERT INTO {name(d)} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))});\n")
        return "".join(out) if any(t.endswith("\n") for t in out) else ", ".join(out)

    def mimeData(self, items):
        mime = QMimeData()
        mime.setText(self.drop_text([it.data(0, ROLE) for it in items]))
        return mime


class PragmaTab(QWidget):
    """Shows the pragmas; nothing changes until Save."""

    ONOFF = "onoff"
    PRAGMAS = [
        ("auto_vacuum", "Auto Vacuum", ["None", "Full", "Incremental"]),
        ("automatic_index", "Automatic Index", ONOFF),
        ("case_sensitive_like", "Case Sensitive Like", ONOFF),
        ("checkpoint_fullfsync", "Checkpoint Full FSYNC", ONOFF),
        ("foreign_keys", "Foreign Keys", ONOFF),
        ("fullfsync", "Full FSYNC", ONOFF),
        ("ignore_check_constraints", "Ignore Check Constraints", ONOFF),
        ("journal_mode", "Journal Mode", {"delete": "Delete", "truncate": "Truncate", "persist": "Persist", "memory": "Memory", "wal": "WAL", "off": "Off"}),
        ("journal_size_limit", "Journal Size Limit", (-1, 2**31 - 1)),
        ("locking_mode", "Locking Mode", {"normal": "Normal", "exclusive": "Exclusive"}),
        ("max_page_count", "Max Page Count", (0, 2**31 - 1)),
        ("page_size", "Page Size", {str(2**i): str(2**i) for i in range(9, 17)}),
        ("recursive_triggers", "Recursive Triggers", ONOFF),
        ("secure_delete", "Secure Delete", ["Off", "On", "Fast"]),
        ("synchronous", "Synchronous", ["Off", "Normal", "Full", "Extra"]),
        ("temp_store", "Temp Store", ["Default", "File", "Memory"]),
        ("user_version", "User Version", (-2**31, 2**31 - 1)),
        ("wal_autocheckpoint", "WAL Auto Checkpoint", (0, 2**31 - 1)),
    ]

    def __init__(self, main):
        super().__init__(main)
        self.main, self.db = main, main.db
        inner = QWidget()
        form = QFormLayout(inner)
        self.widgets, self.loaded, self.like = {}, {}, "0"
        for name, title, kind in self.PRAGMAS:
            if kind == self.ONOFF:
                w = QCheckBox()
                w.toggled.connect(self._changed)
            elif isinstance(kind, tuple):
                w = QSpinBox(minimum=kind[0], maximum=kind[1])
                w.valueChanged.connect(self._changed)
            else:
                w = QComboBox()
                for value, text in (kind.items() if isinstance(kind, dict) else ((str(i), t) for i, t in enumerate(kind))):
                    w.addItem(text, value)
                w.currentIndexChanged.connect(self._changed)
            w.setMinimumWidth(180)
            self.widgets[name] = w
            form.addRow(title, w)
        area = QScrollArea(widgetResizable=True)
        area.setWidget(inner)
        self.save_button, self.cancel_button = QPushButton(T("Save")), QPushButton(T("Cancel"))
        self.save_button.clicked.connect(self.save)
        self.cancel_button.clicked.connect(self.refresh)
        row = QHBoxLayout()
        row.setContentsMargins(8, 4, 8, 8)
        row.addWidget(self.save_button)
        row.addWidget(self.cancel_button)
        row.addStretch()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(area)
        box.addLayout(row)

    def _read(self, w) -> str:
        return str(int(w.isChecked())) if isinstance(w, QCheckBox) else str(w.value()) if isinstance(w, QSpinBox) else str(w.currentData())

    def pending(self) -> dict[str, str]:
        return {n: self._read(w) for n, w in self.widgets.items() if n in self.loaded and self._read(w) != self.loaded[n]}

    def _changed(self, *_):
        on = bool(self.db.is_open and self.pending())
        self.save_button.setEnabled(on)
        self.cancel_button.setEnabled(on)

    def refresh(self) -> None:
        self.setEnabled(self.db.is_open)
        self.loaded = {}
        if self.db.is_open:
            for name, w in self.widgets.items():
                value = self.like if name == "case_sensitive_like" else str(self.db.pragma(name)).lower()
                w.blockSignals(True)
                if isinstance(w, QCheckBox):
                    w.setChecked(value == "1")
                elif isinstance(w, QSpinBox):
                    w.setValue(min(int(value), w.maximum()))
                else:
                    w.setCurrentIndex(w.findData(value))
                w.blockSignals(False)
                self.loaded[name] = self._read(w)
        self._changed()

    def save(self) -> None:
        pending = self.pending()

        def work():
            for name, value in pending.items():
                self.db.set_pragma(name, value)
                if name == "case_sensitive_like":
                    self.like = value
            if {"page_size", "auto_vacuum"} & pending.keys():
                self.db.vacuum()  # these two only take effect when the file is rebuilt
        if self.main.need_saved(T("Pragmas can only be changed outside a transaction. Save the pending changes first?")):
            self.main.guard(work)
        self.refresh()
        self.main.after_change()
