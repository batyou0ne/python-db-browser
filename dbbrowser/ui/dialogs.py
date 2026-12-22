"""Dialogs for schema design, import/export, encryption and formats."""
from __future__ import annotations

import codecs
import io
import os

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
                             QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMenu, QPlainTextEdit, QPushButton, QRadioButton, QSpinBox,
                             QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QToolBar, QToolButton, QVBoxLayout,
                             QWidget)

from ..core import transfer
from ..core.database import SQLCIPHER3, SQLCIPHER4, CipherSettings, Error
from ..core.query import DISPLAY_FORMATS
from ..core.schema import CONFLICTS, Constraint, Field, Index, IndexedColumn, Table
from ..core.sqltext import quote_id, tokenize
from . import common
from .common import action
from .editors import SqlEditor
from .i18n import T

B = QDialogButtonBox.StandardButton
CHECKED, UNCHECKED = Qt.CheckState.Checked, Qt.CheckState.Unchecked


def buttons(dialog, layout, ok_text=None) -> QDialogButtonBox:
    box = QDialogButtonBox(B.Ok | B.Cancel)
    box.button(B.Ok).setText(ok_text or T("OK"))
    box.button(B.Cancel).setText(T("Cancel"))
    box.accepted.connect(dialog.accept)
    box.rejected.connect(dialog.reject)
    layout.addWidget(box)
    return box


def grid(headers, stretch=()) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    for c in stretch:
        t.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch)
    return t


def check_item(on, enabled=True) -> QTableWidgetItem:
    it = QTableWidgetItem()
    flags = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable
    it.setFlags(flags | Qt.ItemFlag.ItemIsEnabled if enabled else flags)
    it.setCheckState(CHECKED if on else UNCHECKED)
    return it


class EditTableDialog(QDialog):
    TYPES = ["INTEGER", "TEXT", "BLOB", "REAL", "NUMERIC", "ANY"]
    NAME, TYPE, NN, PK, AI, U, DEFAULT, CHECK, COLLATE, FK = range(10)

    def __init__(self, db, settings, obj=None, table: Table | None = None, parent=None):
        super().__init__(parent)
        self.db, self.settings, self.obj = db, settings, obj
        self.table = table.copy() if table else Table("")
        self.original = {id(f): f.name for f in self.table.fields} if obj else {}
        self.setWindowTitle(T("Edit table definition"))
        self.resize(960, 680)
        self.filling = False
        box = QVBoxLayout(self)
        form = QHBoxLayout()
        self.name = QLineEdit(self.table.name, placeholderText=T("Table name"))
        form.addWidget(QLabel(T("Table")))
        form.addWidget(self.name, 1)
        box.addLayout(form)

        adv = QGroupBox(T("Advanced"))
        row = QHBoxLayout(adv)
        self.schema = QComboBox()
        self.schema.addItems([s for s, _ in db.schemas()] + ([] if any(s == "temp" for s, _ in db.schemas()) else ["temp"]))
        self.schema.setCurrentText(obj.schema if obj else "main")
        self.without_rowid = QCheckBox(T("Without Rowid"), checked=self.table.without_rowid)
        self.strict = QCheckBox(T("Strict"), checked=self.table.strict)
        self.conflict = QComboBox()
        self.conflict.addItems(["", *CONFLICTS])
        pk = self.table.primary_key
        self.conflict.setCurrentText(pk.conflict if pk else "")
        for w in (QLabel(T("Database schema")), self.schema, self.without_rowid, self.strict,
                  QLabel(T("Primary key on conflict")), self.conflict):
            row.addWidget(w)
        row.addStretch()
        box.addWidget(adv)

        split = QSplitter(Qt.Orientation.Vertical)
        self.tabs = QTabWidget()
        split.addWidget(self.tabs)
        box.addWidget(split, 1)

        page = QWidget()
        v = QVBoxLayout(page)
        bar = QToolBar()
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for text, slot, ic in ((T("Add"), self.add_field, "add"), (T("Remove"), self.remove_field, "remove"),
                               (T("Move to top"), lambda: self.move(-10**6), "top"), (T("Move up"), lambda: self.move(-1), "up"),
                               (T("Move down"), lambda: self.move(1), "down"), (T("Move to bottom"), lambda: self.move(10**6), "bottom")):
            bar.addAction(action(self, text, slot, icon_name=ic))
        v.addWidget(bar)
        self.fields = grid([T("Name"), T("Type"), "NN", "PK", "AI", "U", T("Default"), T("Check"), T("Collation"), T("Foreign Key")],
                           (self.NAME, self.FK))
        for col, tip in ((self.NN, T("Not null")), (self.PK, T("Primary key")), (self.AI, T("Autoincrement")), (self.U, T("Unique"))):
            self.fields.horizontalHeaderItem(col).setToolTip(tip)
            self.fields.setColumnWidth(col, 36)
        self.fields.itemChanged.connect(self._field_changed)
        v.addWidget(self.fields)
        self.tabs.addTab(page, T("Fields"))

        self.lists = {}
        for kinds, title, headers in ((("PRIMARY KEY", "UNIQUE"), T("Index Constraints"), [T("Type"), T("Columns"), T("Name"), T("On Conflict")]),
                                      (("FOREIGN KEY",), T("Foreign Keys"), [T("Columns"), T("References"), T("Name")]),
                                      (("CHECK",), T("Check Constraints"), [T("Check"), T("Name")])):
            page = QWidget()
            v = QVBoxLayout(page)
            h = QHBoxLayout()
            t = grid(headers, (0, 1) if kinds != ("PRIMARY KEY", "UNIQUE") else (1,))
            add = QPushButton(T("Add constraint"))
            if len(kinds) == 2:
                menu = QMenu(add)
                menu.addAction(T("Primary Key"), lambda: self.add_constraint("PRIMARY KEY"))
                menu.addAction(T("Unique"), lambda: self.add_constraint("UNIQUE"))
                add.setMenu(menu)
            else:
                add.clicked.connect(lambda _, k=kinds[0]: self.add_constraint(k))
            rem = QPushButton(T("Remove constraint"))
            rem.clicked.connect(lambda _, k=kinds: self.remove_constraint(k))
            h.addWidget(add)
            h.addWidget(rem)
            h.addStretch()
            v.addLayout(h)
            v.addWidget(t)
            t.itemChanged.connect(lambda it, k=kinds: self._constraint_changed(k, it))
            self.lists[kinds] = t
            self.tabs.addTab(page, title)

        self.preview = SqlEditor(settings, read_only=True)
        split.addWidget(self.preview)
        split.setSizes([420, 200])
        self.buttons = buttons(self, box)
        self.name.textChanged.connect(self.update_sql)
        self.schema.currentTextChanged.connect(self.update_sql)
        for w in (self.without_rowid, self.strict):
            w.toggled.connect(self.update_sql)
        self.conflict.currentTextChanged.connect(self.update_sql)
        self.refill()

    # ---- filling the widgets from the model ----
    def refill(self, row=None):
        self.filling = True
        self.fields.setRowCount(len(self.table.fields))
        pk, pk_cols = self.table.primary_key, self.table.pk_columns()
        for r, f in enumerate(self.table.fields):
            self.fields.setItem(r, self.NAME, QTableWidgetItem(f.name))
            combo = QComboBox(editable=True)
            combo.addItems(self.TYPES)
            combo.setCurrentText(f.type)
            combo.currentTextChanged.connect(lambda text, f=f: self._type_changed(f, text))
            self.fields.setCellWidget(r, self.TYPE, combo)
            is_pk = f.name in pk_cols
            for c, on in ((self.NN, f.notnull), (self.PK, is_pk), (self.U, f.unique)):
                self.fields.setItem(r, c, check_item(on))
            self.fields.setItem(r, self.AI, check_item(is_pk and pk.autoincrement))
            for c, text in ((self.DEFAULT, f.default), (self.CHECK, f.check), (self.COLLATE, f.collation), (self.FK, f.references)):
                self.fields.setItem(r, c, QTableWidgetItem(text))
            self.fields.item(r, self.FK).setToolTip(T('For example: "parent"("id") ON DELETE CASCADE'))
        if row is not None and self.table.fields:
            self.fields.selectRow(min(row, len(self.table.fields) - 1))
        for kinds, t in self.lists.items():
            cons = self._constraints(kinds)
            t.setRowCount(len(cons))
            for r, c in enumerate(cons):
                cols = ", ".join(x.to_sql() for x in c.columns)
                values = [c.kind, cols, c.name, c.conflict] if len(kinds) == 2 else \
                    [cols, c.expr, c.name] if kinds[0] == "FOREIGN KEY" else [c.expr, c.name]
                for i, text in enumerate(values):
                    it = QTableWidgetItem(text)
                    if len(kinds) == 2 and i == 0:
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    t.setItem(r, i, it)
        self.filling = False
        self.update_sql()

    def _constraints(self, kinds):
        return [c for c in self.table.constraints if c.kind in kinds]

    # ---- user edits ----
    def _type_changed(self, f, text):
        f.type = text.strip()
        self.update_sql()

    def _field_changed(self, it):
        if self.filling:
            return
        f, c, text = self.table.fields[it.row()], it.column(), it.text().strip()
        on = it.checkState() == CHECKED
        if c == self.NAME:
            if not text or any(o is not f and o.name.lower() == text.lower() for o in self.table.fields):
                common.show_error(self, T("Column names must be unique and not empty."))
            else:
                self.table.rename_field(f.name, text)
        elif c == self.NN:
            f.notnull = on
        elif c == self.U:
            f.unique = on
        elif c == self.PK:
            self.table.set_pk(f.name, on)
        elif c == self.AI:
            pk = self.table.primary_key
            if on:
                if pk and self.table.pk_columns() != [f.name]:
                    self.table.constraints.remove(pk)
                self.table.set_pk(f.name, True)
                self.table.primary_key.autoincrement = True
                f.type = "INTEGER"  # the only type SQLite allows here
            elif pk:
                pk.autoincrement = False
        elif c == self.DEFAULT:
            f.default = self._default_sql(text)
        elif c == self.CHECK:
            f.check = text
        elif c == self.COLLATE:
            f.collation = text
        elif c == self.FK:
            f.references = text
        self.refill(it.row())

    @staticmethod
    def _default_sql(text):
        """Accept a literal, an expression, or plain words typed without quotes."""
        toks = tokenize(text)
        if not text or text[0] in "('\"" or text.upper() in ("NULL", "TRUE", "FALSE", "CURRENT_TIME", "CURRENT_DATE", "CURRENT_TIMESTAMP"):
            return text
        if all(t.kind == "number" or t.text in "+-" for t in toks) or toks[0].kind == "blob":
            return text
        if text[0] == "=":
            return f"({text[1:].strip()})"
        return "'" + text.replace("'", "''") + "'"

    def add_field(self):
        n = len(self.table.fields) + 1
        names = {f.name.lower() for f in self.table.fields}
        while f"field{n}" in names:
            n += 1
        self.table.fields.append(Field(f"Field{n}", self.settings["db/default_type"]))
        self.refill(len(self.table.fields) - 1)
        self.fields.editItem(self.fields.item(self.fields.rowCount() - 1, 0))

    def remove_field(self):
        row = self.fields.currentRow()
        if row >= 0:
            self.table.remove_field(self.table.fields[row].name)
            self.refill(row)

    def move(self, by):
        row, fs = self.fields.currentRow(), self.table.fields
        if row >= 0:
            to = min(max(row + by, 0), len(fs) - 1)
            fs.insert(to, fs.pop(row))
            self.refill(to)

    def add_constraint(self, kind):
        row = max(self.fields.currentRow(), 0)
        if not self.table.fields:
            common.show_error(self, T("Add a field first."))
            return
        if kind == "PRIMARY KEY" and self.table.primary_key:
            common.show_error(self, T("There can only be one primary key for each table."))
            return
        name = self.table.fields[row].name
        c = Constraint(kind, [] if kind == "CHECK" else [IndexedColumn(name)])
        if kind == "CHECK":
            c.expr = f"{quote_id(name)} IS NOT NULL"
        elif kind == "FOREIGN KEY":
            other = next((o.name for o in self.db.tables() if not self.obj or o.name != self.obj.name), self.name.text() or "t")
            c.expr = quote_id(other)
        self.table.constraints.append(c)
        self.refill(row)

    def remove_constraint(self, kinds):
        cons, row = self._constraints(kinds), self.lists[kinds].currentRow()
        if 0 <= row < len(cons):
            self.table.constraints = [c for c in self.table.constraints if c is not cons[row]]
            self.refill()

    def _constraint_changed(self, kinds, it):
        if self.filling:
            return
        c, text, col = self._constraints(kinds)[it.row()], it.text().strip(), it.column()
        if len(kinds) == 2:
            what = ("kind", "columns", "name", "conflict")[col]
        else:
            what = ("columns", "expr", "name")[col] if kinds[0] == "FOREIGN KEY" else ("expr", "name")[col]
        if what == "columns":
            try:
                from ..core.schema import _Parser
                cols, _ = _Parser(f"({text})").indexed_columns()
                known = {f.name.lower(): f.name for f in self.table.fields}
                for x in cols:
                    if x.name.lower() not in known:
                        raise ValueError(T("Unknown column: %1", x.name))
                    x.name = known[x.name.lower()]
                c.columns = cols
            except ValueError as e:
                common.show_error(self, e)
        elif what == "conflict":
            c.conflict = text.upper() if text.upper() in CONFLICTS else ""
        else:
            setattr(c, what, text)
        self.refill()

    # ---- result ----
    def result_table(self) -> Table:
        t = self.table.copy()
        t.name = self.name.text().strip()
        t.without_rowid, t.strict = self.without_rowid.isChecked(), self.strict.isChecked()
        if t.primary_key:
            t.primary_key.conflict = self.conflict.currentText()
            if t.primary_key.autoincrement:
                t.without_rowid = False
        return t

    def renames(self) -> dict[str, str]:
        return {self.original[id(f)]: f.name for f in self.table.fields if id(f) in self.original}

    def update_sql(self, *_):
        t = self.result_table()
        self.preview.setReadOnly(False)
        self.preview.setText(t.to_sql(None if self.schema.currentText() == "main" else self.schema.currentText()) + ";")
        self.preview.setReadOnly(True)
        self.buttons.button(B.Ok).setEnabled(bool(t.name and t.fields))

    def accept(self):
        t, schema = self.result_table(), self.schema.currentText()
        try:
            if self.obj:
                dropped = self.db.alter_table(self.obj.schema, self.obj.name, t, self.renames(), schema)
                if dropped:
                    common.show_info(self, T("These indexes or triggers no longer fit the table and were removed:") + "\n\n" + "\n\n".join(dropped))
            else:
                self.db.create_table(t, schema)
        except Error as e:
            common.show_error(self, T("The table could not be saved:") + f"\n{e}")
            return
        super().accept()


class EditIndexDialog(QDialog):
    def __init__(self, db, settings, schema="main", index: Index | None = None, table="", parent=None):
        super().__init__(parent)
        self.db, self.schema, self.old = db, schema, index
        self.setWindowTitle(T("Edit Index Schema"))
        self.resize(760, 600)
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(index.name if index else "")
        self.table = QComboBox()
        self.table.addItems([o.name for o in db.tables() if o.schema == schema and not o.is_virtual])
        self.table.setCurrentText(index.table if index else table)
        self.unique = QCheckBox(checked=bool(index and index.unique))
        self.where = QLineEdit(index.where if index else "")
        for label, w in ((T("Name"), self.name), (T("Table"), self.table), (T("Unique"), self.unique), (T("Partial index clause"), self.where)):
            form.addRow(label, w)
        box.addLayout(form)
        h = QHBoxLayout()
        self.available = QListWidget()
        self.available.itemDoubleClicked.connect(lambda _: self.add())
        mid = QVBoxLayout()
        mid.addStretch()
        for text, slot in ((T("Add") + " →", self.add), (T("Expression") + " →", self.add_expression), ("← " + T("Remove"), self.remove),
                           (T("Move up"), lambda: self.move(-1)), (T("Move down"), lambda: self.move(1))):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _, s=slot: s())
            mid.addWidget(b)
        mid.addStretch()
        self.chosen = grid([T("Column"), T("Order"), T("Collation")], (0,))
        self.chosen.itemChanged.connect(self._item_changed)
        h.addWidget(self.available, 1)
        h.addLayout(mid)
        h.addWidget(self.chosen, 2)
        box.addLayout(h, 1)
        self.preview = SqlEditor(settings, read_only=True)
        self.preview.setMaximumHeight(140)
        box.addWidget(self.preview)
        self.buttons = buttons(self, box)
        self.columns = [IndexedColumn(c.name, c.order, c.collation, c.is_expr) for c in index.columns] if index else []
        self.filling = False
        self.table.currentTextChanged.connect(lambda _: (self.columns.clear(), self.refill()))
        self.name.textChanged.connect(self.update_sql)
        self.where.textChanged.connect(self.update_sql)
        self.unique.toggled.connect(self.update_sql)
        self.refill()

    def refill(self, row=None):
        self.filling = True
        used = {c.name for c in self.columns}
        self.available.clear()
        self.available.addItems([c.name for c in self.db.columns(self.schema, self.table.currentText()) if c.name not in used])
        self.chosen.setRowCount(len(self.columns))
        for r, c in enumerate(self.columns):
            it = QTableWidgetItem(c.name)
            if not c.is_expr:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.chosen.setItem(r, 0, it)
            combo = QComboBox()
            combo.addItems(["", "ASC", "DESC"])
            combo.setCurrentText(c.order)
            combo.currentTextChanged.connect(lambda t, c=c: (setattr(c, "order", t), self.update_sql()))
            self.chosen.setCellWidget(r, 1, combo)
            self.chosen.setItem(r, 2, QTableWidgetItem(c.collation))
        if row is not None and self.columns:
            self.chosen.selectRow(min(max(row, 0), len(self.columns) - 1))
        self.filling = False
        self.update_sql()

    def _item_changed(self, it):
        if not self.filling:
            c = self.columns[it.row()]
            if it.column() == 0:
                c.name = it.text().strip() or c.name
            elif it.column() == 2:
                c.collation = it.text().strip()
            self.update_sql()

    def add(self):
        it = self.available.currentItem() or self.available.item(0)
        if it:
            self.columns.append(IndexedColumn(it.text()))
            self.refill(len(self.columns) - 1)

    def add_expression(self):
        it = self.available.currentItem() or self.available.item(0)
        self.columns.append(IndexedColumn(f"lower({quote_id(it.text())})" if it else "1", is_expr=True))
        self.refill(len(self.columns) - 1)
        self.chosen.editItem(self.chosen.item(len(self.columns) - 1, 0))

    def remove(self):
        r = self.chosen.currentRow()
        if r >= 0:
            del self.columns[r]
            self.refill(r)

    def move(self, by):
        r = self.chosen.currentRow()
        if r >= 0 and 0 <= r + by < len(self.columns):
            self.columns.insert(r + by, self.columns.pop(r))
            self.refill(r + by)

    def index(self) -> Index:
        return Index(self.name.text().strip(), self.table.currentText(), self.columns, self.unique.isChecked(), self.where.text().strip())

    def update_sql(self, *_):
        i = self.index()
        self.preview.setReadOnly(False)
        self.preview.setText(i.to_sql(None if self.schema == "main" else self.schema) + ";")
        self.preview.setReadOnly(True)
        self.buttons.button(B.Ok).setEnabled(bool(i.name and i.columns))

    def accept(self):
        try:
            self.db.create_index(self.index(), self.schema, self.old.name if self.old else None)
        except Error as e:
            common.show_error(self, T("The index could not be saved:") + f"\n{e}")
            return
        super().accept()


class InsertDialog(QDialog):
    """Insert a row with explicit values; untouched fields use their defaults."""

    def __init__(self, obj, columns, db, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle(T("Insert Values into %1", obj.name))
        self.resize(560, 420)
        box = QVBoxLayout(self)
        self.table = grid([T("Name"), T("Type"), T("Value"), "NULL"], (2,))
        self.table.setRowCount(len(columns))
        for r, c in enumerate(columns):
            for i, text in ((0, c.name), (1, c.type)):
                it = QTableWidgetItem(text)
                it.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.table.setItem(r, i, it)
            hint = T("Default: %1", c.default) if c.default is not None else T("Automatic") if c.pk and c.type.upper() == "INTEGER" else ""
            self.table.setCellWidget(r, 2, QLineEdit(placeholderText=hint))
            self.table.setItem(r, 3, check_item(False, not c.notnull))
        box.addWidget(self.table)
        buttons(self, box, T("Insert"))

    def values(self) -> dict:
        out = {}
        for r in range(self.table.rowCount()):
            edit = self.table.cellWidget(r, 2)
            if self.table.item(r, 3).checkState() == CHECKED:
                out[self.table.item(r, 0).text()] = None
            elif edit.isModified() and edit.text():
                out[self.table.item(r, 0).text()] = edit.text()
        return out


class CharCombo(QComboBox):
    """Choice of a single character, with a free 'Other' entry."""

    def __init__(self, choices, current):
        super().__init__(editable=True)
        self.choices = choices
        self.addItems([label for label, _ in choices])
        self.set_char(current)

    def set_char(self, c):
        self.setCurrentText(next((label for label, v in self.choices if v == c), c))

    def char(self) -> str:
        """Also accepts a character code such as #9 or 0x1F."""
        text = self.currentText()
        known = dict(self.choices)
        if text in known:
            return known[text]
        try:
            if len(text) > 1 and text[0] == "#":
                return chr(int(text[1:]))
            if text[:2].lower() == "0x":
                return chr(int(text, 16))
        except (ValueError, OverflowError):
            pass
        return text[:1]


def separators():
    return [(",", ","), (";", ";"), (T("Tab"), "\t"), ("|", "|")]


def quotes():
    return [('"', '"'), ("'", "'"), (T("None"), "")]


class ImportCsvDialog(QDialog):
    def __init__(self, db, settings, files, clipboard: str | None = None, parent=None):
        super().__init__(parent)
        self.db, self.clipboard = db, clipboard
        self.setWindowTitle(T("Import CSV file"))
        self.resize(860, 680)
        try:
            with open(files[0], "rb") as f:
                raw = f.read(65536)
        except IndexError:
            raw = (clipboard or "").encode()
        encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"
        try:
            # A sample cut in the middle of a character is fine; a bad byte is not.
            codecs.getincrementaldecoder(encoding)().decode(raw, final=len(raw) < 65536)
        except UnicodeDecodeError:
            encoding = "iso-8859-1"
        sep, quote = transfer.guess_dialect(raw.decode(encoding, "replace"))
        outer = QHBoxLayout()
        box = QVBoxLayout(self)
        box.addLayout(outer)
        form = QFormLayout()
        outer.addLayout(form, 1)
        self.names = []
        self.files = QListWidget()
        self.files.setMaximumHeight(110)
        for f in files:
            it = QListWidgetItem(os.path.basename(f))
            it.setData(Qt.ItemDataRole.UserRole, f)
            it.setToolTip(f)
            it.setCheckState(CHECKED)
            self.files.addItem(it)
        self.files.setCurrentRow(0)
        self.files.currentRowChanged.connect(lambda _: self.update_preview())
        if len(files) > 1:
            form.addRow(T("Files"), self.files)
        self.separate = QCheckBox(checked=True)
        if len(files) > 1:
            form.addRow(T("Separate tables"), self.separate)
        self.name = QLineEdit(os.path.splitext(os.path.basename(files[0]))[0] if files else "clipboard")
        self.name.setEnabled(len(files) <= 1)
        self.separate.toggled.connect(lambda on: self.name.setEnabled(not on))
        form.addRow(T("Table name"), self.name)
        self.header = QCheckBox(checked=True)
        form.addRow(T("Column names in first line"), self.header)
        self.sep = CharCombo(separators(), sep if raw else ",")
        form.addRow(T("Field separator"), self.sep)
        self.quote = CharCombo(quotes(), quote)
        form.addRow(T("Quote character"), self.quote)
        self.encoding = QComboBox(editable=True)
        self.encoding.addItems(["utf-8", "utf-16", "iso-8859-1", "iso-8859-9", "windows-1252", "windows-1254"])
        self.encoding.setCurrentText(encoding)
        if files:
            form.addRow(T("Encoding"), self.encoding)
        self.trim = QCheckBox()
        form.addRow(T("Trim fields?"), self.trim)
        adv = QGroupBox(T("Advanced"))
        f2 = QFormLayout(adv)
        self.ignore_defaults, self.fail_missing, self.no_types, self.local, self.quoted, self.clean = (QCheckBox() for _ in range(6))
        f2.addRow(T("Ignore default values"), self.ignore_defaults)
        f2.addRow(T("Fail on missing values"), self.fail_missing)
        f2.addRow(T("Disable data type detection"), self.no_types)
        f2.addRow(T("Use local number conventions") + " (1.234,5)", self.local)
        f2.addRow(T("Treat quoted values as text"), self.quoted)
        f2.addRow(T("Replace non-alphanumeric in column name"), self.clean)
        self.conflict = QComboBox()
        for text, value in ((T("Abort import"), ""), (T("Ignore row"), "IGNORE"), (T("Replace existing row"), "REPLACE")):
            self.conflict.addItem(text, value)
        f2.addRow(T("Conflict strategy"), self.conflict)
        outer.addWidget(adv, 1)
        self.preview = grid([])
        self.preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        box.addWidget(self.preview, 1)
        self.message = QLabel(wordWrap=True)
        box.addWidget(self.message)
        self.buttons = buttons(self, box, T("Import"))
        for w in (self.header, self.trim, self.quoted, self.clean):
            w.toggled.connect(self.update_preview)
        for w in (self.sep, self.quote, self.encoding):
            w.currentTextChanged.connect(self.update_preview)
        self.update_preview()

    def options(self) -> transfer.CsvOptions:
        return transfer.CsvOptions(
            self.sep.char(), self.quote.char(), self.encoding.currentText(), self.header.isChecked(), self.trim.isChecked(),
            self.ignore_defaults.isChecked(), self.fail_missing.isChecked(), not self.no_types.isChecked(),
            self.local.isChecked(), self.quoted.isChecked(), self.clean.isChecked(), self.conflict.currentData())

    def source(self, row=0):
        if self.clipboard is not None:
            return io.StringIO(self.clipboard, newline="")
        return self.files.item(max(row, 0)).data(Qt.ItemDataRole.UserRole)

    def update_preview(self, *_):
        opts = self.options()
        try:
            rows = list(transfer.read_csv(self.source(self.files.currentRow()), opts, 21))
        except Exception as e:  # any codec or csv problem is shown, not raised
            self.message.setText(str(e))
            self.preview.setRowCount(0)
            self.buttons.button(B.Ok).setEnabled(False)
            return
        self.message.clear()
        self.buttons.button(B.Ok).setEnabled(bool(rows))
        width = max(map(len, rows), default=0)
        names = transfer.column_names((rows[0] if rows else []) + [""] * (width - len(rows[0]) if rows else 0), opts)
        body = rows[1:] if opts.header else rows
        self.preview.setColumnCount(width)
        self.preview.setHorizontalHeaderLabels(names)
        self.preview.setRowCount(len(body))
        for r, row in enumerate(body):
            for c, v in enumerate(row):
                self.preview.setItem(r, c, QTableWidgetItem(v))

    def jobs(self):
        """(source, table name) pairs to import."""
        if self.clipboard is not None:
            return [(self.source(), self.name.text().strip())]
        out = []
        for i in range(self.files.count()):
            it = self.files.item(i)
            if it.checkState() == CHECKED:
                path = it.data(Qt.ItemDataRole.UserRole)
                own = os.path.splitext(os.path.basename(path))[0]
                separate = self.files.count() > 1 and self.separate.isChecked()
                out.append((path, own if separate else self.name.text().strip()))
        return out

    def accept(self):
        jobs = self.jobs()
        if not all(name for _, name in jobs):
            common.show_error(self, T("Please enter a table name."))
            return
        existing = sorted({n for _, n in jobs if self.db.find("main", n)})
        if existing and not common.confirm(self, T("These tables already exist: %1. Import the data into them?", ", ".join(existing))):
            return
        try:
            with common.busy(), self.db.change():
                self.count = sum(transfer.import_csv(self.db, src, name, self.options()) for src, name in jobs)
        except (Error, ValueError, OSError, LookupError, transfer.csv.Error) as e:
            common.show_error(self, T("Nothing was imported:") + f"\n{e}")
            return
        super().accept()


class ExportDataDialog(QDialog):
    """Options for CSV or JSON; with *tables* the user also picks which to export."""

    def __init__(self, kind, tables=None, selected=(), parent=None):
        super().__init__(parent)
        self.setWindowTitle(T("Export data as CSV") if kind == "csv" else T("Export data as JSON"))
        box = QVBoxLayout(self)
        form = QFormLayout()
        box.addLayout(form)
        self.list = None
        if tables is not None:
            self.list = QListWidget(selectionMode=QAbstractItemView.SelectionMode.ExtendedSelection)
            for o in tables:
                it = QListWidgetItem(o.name if o.schema == "main" else f"{o.schema}.{o.name}")
                it.setData(Qt.ItemDataRole.UserRole, o)
                self.list.addItem(it)
                it.setSelected(o.name in selected or len(tables) == 1)
            form.addRow(T("Table(s)"), self.list)
        self.header = QCheckBox(checked=True)
        self.sep, self.quote = CharCombo(separators(), ","), CharCombo(quotes(), '"')
        self.newline = QComboBox()
        self.newline.addItem("Unix: LF (\\n)", "\n")
        self.newline.addItem("Windows: CR+LF (\\r\\n)", "\r\n")
        self.pretty = QCheckBox(checked=True)
        if kind == "csv":
            form.addRow(T("Column names in first line"), self.header)
            form.addRow(T("Field separator"), self.sep)
            form.addRow(T("Quote character"), self.quote)
            form.addRow(T("New line characters"), self.newline)
        else:
            form.addRow(T("Pretty print"), self.pretty)
        self.kind = kind
        buttons(self, box, T("Export"))

    def objects(self):
        return [it.data(Qt.ItemDataRole.UserRole) for it in self.list.selectedItems()]

    def accept(self):
        if self.list is not None and not self.list.selectedItems():
            common.show_error(self, T("Please select at least one table."))
            return
        if self.kind == "csv" and not self.sep.char():
            common.show_error(self, T("Please choose a field separator."))
            return
        super().accept()

    def write(self, path, headers, rows) -> int:
        """Write to a temporary file first so a failure cannot damage an existing one."""
        tmp = path + ".part"
        try:
            with transfer.open_export(tmp) as out:
                if self.kind == "csv":
                    n = transfer.rows_to_csv(out, headers, rows, self.header.isChecked(), self.sep.char(),
                                             self.quote.char(), self.newline.currentData())
                else:
                    n = transfer.rows_to_json(out, headers, rows, self.pretty.isChecked())
            os.replace(tmp, path)
            return n
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


class ExportSqlDialog(QDialog):
    def __init__(self, tables, selected=(), parent=None):
        super().__init__(parent)
        self.setWindowTitle(T("Export SQL..."))
        box = QVBoxLayout(self)
        box.addWidget(QLabel(T("Table(s)")))
        self.list = QListWidget(selectionMode=QAbstractItemView.SelectionMode.ExtendedSelection)
        for name in tables:
            self.list.addItem(name)
            self.list.item(self.list.count() - 1).setSelected(not selected or name in selected)
        box.addWidget(self.list)
        row = QHBoxLayout()
        for text, slot in ((T("Select All"), self.list.selectAll), (T("Deselect All"), self.list.clearSelection)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        box.addLayout(row)
        group = QGroupBox(T("Options"))
        g = QVBoxLayout(group)
        self.names = QCheckBox(T("Keep column names in INSERT INTO"))
        self.multi = QCheckBox(T("Multiple rows (VALUES) per INSERT statement"))
        self.original = QCheckBox(T("Keep original CREATE statements"), checked=True)
        self.what = QComboBox()
        self.what.addItems([T("Export everything"), T("Export schema only"), T("Export data only")])
        self.old = QComboBox()
        self.old.addItems([T("Plain CREATE statements"), T("Keep old schema (CREATE TABLE IF NOT EXISTS)"),
                           T("Overwrite old schema (DROP TABLE, then CREATE TABLE)")])
        for w in (self.names, self.multi, self.original, self.what, self.old):
            g.addWidget(w)
        box.addWidget(group)
        self.buttons = buttons(self, box, T("Export"))
        self.list.itemSelectionChanged.connect(lambda: self.buttons.button(B.Ok).setEnabled(bool(self.list.selectedItems())))

    def options(self) -> dict:
        chosen = [i.text() for i in self.list.selectedItems()]
        what, old = self.what.currentIndex(), self.old.currentIndex()
        return dict(tables=None if len(chosen) == self.list.count() else chosen, schema=what != 2, data=what != 1,
                    column_names=self.names.isChecked(), multi_row=self.multi.isChecked(),
                    if_not_exists=old == 1, overwrite=old == 2, original_sql=self.original.isChecked())


class CipherDialog(QDialog):
    def __init__(self, creating, parent=None, name=""):
        super().__init__(parent)
        self.creating = creating
        self.setWindowTitle(T("SQLCipher encryption"))
        box = QVBoxLayout(self)
        box.addWidget(QLabel(
            T("Choose the password and settings used to encrypt the database. Leave the password empty to remove encryption. There is no way to recover a forgotten password.")
            if creating else T("%1 is encrypted, or is not a database. Enter its password to open it.", name), wordWrap=True))
        form = QFormLayout()
        box.addLayout(form)
        self.kind = QComboBox()
        self.kind.addItems([T("Passphrase"), T("Raw key")])
        self.password = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.again = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        row = QHBoxLayout()
        row.addWidget(self.password, 1)
        row.addWidget(self.kind)
        form.addRow(T("Password"), row)
        if creating:
            form.addRow(T("Reenter password"), self.again)
        group = QGroupBox(T("Encryption settings"))
        f = QFormLayout(group)
        self.v4, self.v3, self.custom = (QRadioButton(t) for t in (T("SQLCipher 4 defaults"), T("SQLCipher 3 defaults"), T("Custom")))
        presets = QHBoxLayout()
        for r in (self.v4, self.v3, self.custom):
            presets.addWidget(r)
        f.addRow(presets)
        self.page = QComboBox()
        self.page.addItems([str(2 ** i) for i in range(9, 17)])
        self.kdf_iter = QSpinBox(minimum=1, maximum=2**31 - 1)
        self.hmac, self.kdf = QComboBox(), QComboBox()
        for c in (self.hmac, self.kdf):
            c.addItems(["SHA512", "SHA256", "SHA1"])
        self.plain = QSpinBox(maximum=96, singleStep=16)
        self.fields = (self.page, self.kdf_iter, self.hmac, self.kdf, self.plain)
        for label, w in zip((T("Page size"), T("KDF iterations"), T("HMAC algorithm"), T("KDF algorithm"), T("Plaintext Header Size")), self.fields):
            f.addRow(label, w)
        box.addWidget(group)
        self.v4.toggled.connect(lambda on: on and self._preset(SQLCIPHER4))
        self.v3.toggled.connect(lambda on: on and self._preset(SQLCIPHER3))
        self.custom.toggled.connect(lambda on: [w.setEnabled(on) for w in self.fields])
        self.v4.setChecked(True)
        for w in self.fields:
            w.setEnabled(False)
        buttons(self, box)
        self.password.setFocus()

    def _preset(self, p):
        self.page.setCurrentText(str(p["page_size"]))
        self.kdf_iter.setValue(p["kdf_iterations"])
        self.hmac.setCurrentText(p["hmac"])
        self.kdf.setCurrentText(p["kdf"])
        self.plain.setValue(p["plaintext_header"])

    def settings(self) -> CipherSettings | None:
        if not self.password.text():
            return None
        return CipherSettings(self.password.text(), self.kind.currentIndex() == 1, int(self.page.currentText()),
                              self.kdf_iter.value(), self.hmac.currentText(), self.kdf.currentText(), self.plain.value())

    def accept(self):
        if self.creating and self.password.text() != self.again.text():
            common.show_error(self, T("The passwords do not match."))
            return
        try:
            if self.settings():
                self.settings().key_sql()
        except ValueError:
            common.show_error(self, T("A raw key must have 64 or 96 hexadecimal digits."))
            return
        super().accept()


class DisplayFormatDialog(QDialog):
    def __init__(self, column, current, db, table, parent=None):
        super().__init__(parent)
        self.column, self.db, self.table = quote_id(column), db, table
        self.setWindowTitle(T("Choose display format"))
        self.resize(560, 280)
        box = QVBoxLayout(self)
        box.addWidget(QLabel(T("Choose a display format for the column '%1' which is applied to each value prior to showing it.", column), wordWrap=True))
        self.combo = QComboBox()
        self.combo.addItem(T("Default"), "")
        for name, sql in DISPLAY_FORMATS.items():
            self.combo.addItem(T(name), sql.format(c=self.column))
        self.combo.addItem(T("Custom"), None)
        self.sql = QPlainTextEdit(current)
        box.addWidget(self.combo)
        box.addWidget(self.sql)
        i = self.combo.findData(current)
        self.combo.setCurrentIndex(i if i >= 0 else self.combo.count() - 1)
        self.combo.activated.connect(lambda _: self.combo.currentData() is not None and self.sql.setPlainText(self.combo.currentData()))
        buttons(self, box)

    def expression(self) -> str:
        text = self.sql.toPlainText().strip()
        return "" if text == self.column else text

    def accept(self):
        if self.expression():
            try:
                self.db.query(f"SELECT ({self.expression()}) FROM {self.table} LIMIT 1")
            except Error as e:
                common.show_error(self, e)
                return
        super().accept()


class ColorButton(QToolButton):
    def __init__(self, color, changed=None):
        super().__init__()
        self.changed = changed
        self.set(color)
        self.clicked.connect(self._pick)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda _: self.set("", True))
        self.setToolTip(T("Click to choose a colour, right-click for the default"))

    def set(self, color, notify=False):
        self.color = color or ""
        self.setText("" if color else T("Default"))
        self.setStyleSheet(f"QToolButton {{ background: {color}; min-width: 60px; min-height: 18px; border: 1px solid gray; }}" if color else "")
        if notify and self.changed:
            self.changed(self.color)

    def _pick(self):
        c = QColorDialog.getColor(QColor(self.color or "#ffffff"), self)
        if c.isValid():
            self.set(c.name(), True)


class CondFormatDialog(QDialog):
    """Rules are tried from top to bottom; the first match formats the cell."""

    def __init__(self, columns, column, rules, others, parent=None):
        super().__init__(parent)
        self.all = {c: [dict(r) for r in rs] for c, rs in others.items()}
        self.all[column] = rules
        self.setWindowTitle(T("Conditional Format Manager"))
        self.resize(820, 420)
        box = QVBoxLayout(self)
        top = QHBoxLayout()
        self.column = QComboBox()
        self.column.addItems(columns)
        self.column.setCurrentText(column)
        top.addWidget(QLabel(T("Column:")))
        top.addWidget(self.column)
        for text, slot in ((T("Add"), self.add), (T("Remove"), self.remove), (T("Move up"), lambda: self.move(-1)), (T("Move down"), lambda: self.move(1))):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _, s=slot: s())
            top.addWidget(b)
        top.addStretch()
        box.addLayout(top)
        self.table = grid([T("Condition"), T("Text"), T("Background"), T("Bold"), T("Italic"), T("Underline"), T("Alignment")], (0,))
        self.table.itemChanged.connect(self._changed)
        box.addWidget(self.table)
        box.addWidget(QLabel(T("Conditions use the same syntax as the filters. An empty condition matches every cell.")))
        buttons(self, box)
        self.filling = False
        self.column.currentTextChanged.connect(lambda _: self.refill())
        self.refill()

    @property
    def rules(self):
        return self.all.setdefault(self.column.currentText(), [])

    def refill(self, row=None):
        self.filling = True
        self.table.setRowCount(len(self.rules))
        for r, rule in enumerate(self.rules):
            self.table.setItem(r, 0, QTableWidgetItem(rule["filter"]))
            for c, k in ((1, "fg"), (2, "bg")):
                self.table.setCellWidget(r, c, ColorButton(rule.get(k), lambda v, k=k, rule=rule: rule.__setitem__(k, v)))
            for c, k in ((3, "bold"), (4, "italic"), (5, "underline")):
                self.table.setItem(r, c, check_item(rule.get(k)))
            combo = QComboBox()
            for text, v in ((T("Default"), ""), (T("Align Left"), "left"), (T("Center Horizontally"), "center"), (T("Align Right"), "right"), (T("Justify"), "justify")):
                combo.addItem(text, v)
            combo.setCurrentIndex(max(combo.findData(rule.get("align", "")), 0))
            combo.currentIndexChanged.connect(lambda _, combo=combo, rule=rule: rule.__setitem__("align", combo.currentData()))
            self.table.setCellWidget(r, 6, combo)
        if row is not None and self.rules:
            self.table.selectRow(min(max(row, 0), len(self.rules) - 1))
        self.filling = False

    def _changed(self, it):
        if not self.filling:
            rule = self.rules[it.row()]
            if it.column() == 0:
                rule["filter"] = it.text()
            else:
                rule[{3: "bold", 4: "italic", 5: "underline"}[it.column()]] = it.checkState() == CHECKED

    def add(self):
        self.rules.insert(0, {"filter": "", "bg": "#ffe08a", "fg": "#1d1f21"})
        self.refill(0)
        self.table.editItem(self.table.item(0, 0))

    def remove(self):
        r = self.table.currentRow()
        if r >= 0:
            del self.rules[r]
            self.refill(r)

    def move(self, by):
        r = self.table.currentRow()
        if r >= 0 and 0 <= r + by < len(self.rules):
            self.rules.insert(r + by, self.rules.pop(r))
            self.refill(r + by)

    def result_rules(self):
        return {c: rs for c, rs in self.all.items() if rs}


__all__ = ["EditTableDialog", "EditIndexDialog", "InsertDialog", "ImportCsvDialog", "ExportDataDialog", "ExportSqlDialog",
           "CipherDialog", "DisplayFormatDialog", "CondFormatDialog", "ColorButton", "buttons", "grid"]
