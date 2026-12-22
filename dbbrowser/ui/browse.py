"""The data browser: a filterable, sortable, editable grid over one table or view."""
from __future__ import annotations

import csv
import io
import re

from PyQt6.QtCore import QItemSelectionModel, QMimeData, QSignalBlocker, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIntValidator, QKeySequence
from PyQt6.QtWidgets import (QApplication, QColorDialog, QComboBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                             QLineEdit, QMenu, QTableView, QToolBar, QToolButton, QVBoxLayout, QWidget)

from ..core.database import Error
from ..core.query import BrowseQuery, value_as_filter
from ..core.sqltext import quote_id, quote_value
from . import common
from .common import action
from .dialogs import CondFormatDialog, DisplayFormatDialog, InsertDialog
from .findbar import FindBar
from .i18n import T
from .models import BrowseModel


class FilterHeader(QHeaderView):
    """Horizontal header with a filter box under every column title."""

    filter_changed = pyqtSignal(int, str)

    def __init__(self, delay: int, parent):
        self.edits: list[QLineEdit] = []
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.pending: dict[int, str] = {}
        self.timer = QTimer(self, singleShot=True, interval=delay)
        self.timer.timeout.connect(self._flush)
        self.setSectionsClickable(True)
        self.setSectionsMovable(True)
        self.setHighlightSections(True)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for sig in (self.sectionResized, self.sectionMoved, self.sectionCountChanged):
            sig.connect(lambda *_: self.place())
        parent.horizontalScrollBar().valueChanged.connect(lambda _: self.place())

    def set_columns(self, texts: list[str]) -> None:
        while len(self.edits) > len(texts):
            e = self.edits.pop()
            e.hide()
            e.deleteLater()
        while len(self.edits) < len(texts):
            e = QLineEdit(self, placeholderText=T("Filter"), clearButtonEnabled=True)
            e.setToolTip(T("abc contains · =abc equals · <>abc · >5 · <=5 · 1~5 range · /regex/ · =NULL · <>NULL · % and _ wildcards"))
            i = len(self.edits)
            e.textEdited.connect(lambda text, i=i: self._edited(i, text))
            e.textChanged.connect(lambda text, e=e, i=i: self._edited(i, text) if not text and not e.signalsBlocked() else None)
            e.returnPressed.connect(self._flush)
            self.edits.append(e)
        for e, t in zip(self.edits, texts):
            if e.text() != t:
                with QSignalBlocker(e):
                    e.setText(t)
            e.show()
        self.updateGeometries()
        self.place()

    def _edited(self, i, text):
        self.pending[i] = text
        self.timer.start()

    def _flush(self):
        self.timer.stop()
        pending, self.pending = self.pending, {}
        for i, text in pending.items():
            self.filter_changed.emit(i, text)

    def sizeHint(self):
        s = super().sizeHint()
        return QSize(s.width(), s.height() + (self.edits[0].sizeHint().height() + 2 if self.edits else 0))

    def updateGeometries(self):
        h = self.edits[0].sizeHint().height() + 2 if self.edits else 0
        self.setViewportMargins(0, 0, 0, h)
        super().updateGeometries()
        self.place()

    def place(self):
        for i, e in enumerate(self.edits):
            if i < self.count():
                visible = not self.isSectionHidden(i)
                e.setVisible(visible)
                if visible:
                    e.setGeometry(self.sectionViewportPosition(i) + 1, self.height() - e.sizeHint().height() - 1,
                                  max(self.sectionSize(i) - 2, 0), e.sizeHint().height())


class Grid(QTableView):
    """Table view with an overlay that keeps the first N columns in place."""

    def __init__(self, delay=250, filters=True, parent=None):
        self.frozen, self.frozen_count = None, 0  # used by events that arrive during construction
        super().__init__(parent)
        self.setWordWrap(False)
        self.setStyleSheet("QTableView { gridline-color: rgba(128, 128, 128, 70); }")
        self.setHorizontalScrollMode(self.ScrollMode.ScrollPerPixel)
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 8)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        if filters:
            self.setHorizontalHeader(FilterHeader(delay, self))
            self.frozen = QTableView(self)
            self.frozen.setHorizontalHeader(FilterHeader(delay, self.frozen))
            self.frozen.verticalHeader().hide()
            self.frozen.setWordWrap(False)
            self.frozen.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.frozen.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.frozen.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.frozen.setHorizontalScrollMode(self.ScrollMode.ScrollPerPixel)
            self.frozen.setFrameShape(self.Shape.NoFrame)
            self.frozen.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.frozen.hide()
            self.verticalScrollBar().valueChanged.connect(self.frozen.verticalScrollBar().setValue)
            self.frozen.verticalScrollBar().valueChanged.connect(self.verticalScrollBar().setValue)
            self.horizontalHeader().sectionResized.connect(self._width_changed)
            self.verticalHeader().sectionResized.connect(lambda i, _o, n: self.frozen.setRowHeight(i, n))
        else:
            self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def setModel(self, model):
        super().setModel(model)
        if self.frozen:
            self.frozen.setModel(model)
            self.frozen.setSelectionModel(self.selectionModel())
            self.frozen.verticalHeader().setDefaultSectionSize(self.verticalHeader().defaultSectionSize())

    def freeze(self, count: int) -> None:
        self.frozen_count = count
        self.frozen.setVisible(count > 0)
        for i in range(self.model().columnCount() if self.model() else 0):
            self.frozen.setColumnHidden(i, i >= count or self.isColumnHidden(i))
            self.frozen.setColumnWidth(i, self.columnWidth(i))
        self._place_frozen()

    def _width_changed(self, i, _old, new):
        if self.frozen_count:
            self.frozen.setColumnWidth(i, new)
            self._place_frozen()

    def _place_frozen(self):
        if self.frozen and self.frozen_count:
            width = sum(self.columnWidth(i) for i in range(self.frozen_count) if not self.isColumnHidden(i))
            f = self.frameWidth()
            self.frozen.setGeometry(self.verticalHeader().width() + f, f, width,
                                    self.viewport().height() + self.horizontalHeader().height())
            self.frozen.horizontalHeader().setFixedHeight(self.horizontalHeader().height())
            self.frozen.raise_()

    def updateGeometries(self):
        super().updateGeometries()
        self._place_frozen()

    def scrollTo(self, index, hint=QTableView.ScrollHint.EnsureVisible):
        if index.column() < self.frozen_count:  # always visible sideways: only scroll vertically
            x = self.horizontalScrollBar().value()
            super().scrollTo(index, hint)
            self.horizontalScrollBar().setValue(x)
            return
        super().scrollTo(index, hint)
        if self.frozen_count:
            overlap = self.frozen.width() - self.visualRect(index).left()
            if overlap > 0:
                self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - overlap)


def selection_grid(view) -> tuple[list[int], list[int]]:
    """Rows and visible columns covered by the selection."""
    rows, cols = set(), set()
    for r in view.selectionModel().selection():
        rows.update(range(r.top(), r.bottom() + 1))
        cols.update(range(r.left(), r.right() + 1))
    header = view.horizontalHeader()
    return sorted(rows), sorted((c for c in cols if not view.isColumnHidden(c)), key=header.visualIndex)


def copy_selection(view, headers=False, as_sql=False, table="table") -> None:
    model = view.model()
    if model is None or not view.selectionModel():
        return
    rows, cols = selection_grid(view)
    if not rows or not cols:
        return
    names = [model.headers[c] for c in cols]
    data = [[model.value(r, c) for c in cols] for r in rows]
    if as_sql:
        head = f"INSERT INTO {quote_id(table)} ({', '.join(map(quote_id, names))}) VALUES "
        QApplication.clipboard().setText("\n".join(head + "(" + ", ".join(map(quote_value, r)) + ");" for r in data))
        return
    mime = QMimeData()
    if len(rows) == len(cols) == 1 and not headers:
        v = data[0][0]
        mime.setText("" if v is None else v.decode("utf-8", "replace") if isinstance(v, bytes) else model.text(v))
        if isinstance(v, bytes):
            mime.setData("application/octet-stream", v)
    else:
        out = io.StringIO()
        w = csv.writer(out, delimiter="\t", lineterminator="\n")
        if headers:
            w.writerow(names)
        w.writerows([["" if v is None else v.decode("utf-8", "replace") if isinstance(v, bytes) else model.text(v)
                      for v in r] for r in data])
        mime.setText(out.getvalue().rstrip("\n"))
        mime.setHtml(common.html_table(names if headers else [], data))
    QApplication.clipboard().setMimeData(mime)


def selection_summary(view, threshold) -> str:
    """Count, sum, average, min and max of the selected cells."""
    model = view.model()
    if not model or not view.selectionModel():
        return ""
    count = sum(r.height() * r.width() for r in view.selectionModel().selection())
    if count < 2:
        return ""
    text = T("%1 cells selected", count)
    if count <= threshold:
        rows, cols = selection_grid(view)
        nums = [v for r in rows for c in cols if isinstance(v := model.value(r, c), (int, float))]
        if nums:
            total = sum(nums)
            text += "   " + T("Sum: %1   Average: %2   Min: %3   Max: %4", f"{total:g}" if isinstance(total, float) else total,
                             f"{total / len(nums):g}", min(nums), max(nums))
    return text


class TableBrowser(QWidget):
    cell_changed = pyqtSignal(object)       # this browser: current cell moved
    data_changed = pyqtSignal()             # the database was modified
    table_loaded = pyqtSignal(object)
    summary = pyqtSignal(str)

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main, self.db, self.settings = main, main.db, main.settings
        self.states: dict[str, dict] = {}   # per table: filters, sorting, widths, formats...
        self.obj = None
        self.columns: list[str] = []
        self.keys: list[str] = []
        self._loading = False

        self.combo = QComboBox(sizeAdjustPolicy=QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.combo.setMinimumWidth(180)
        self.combo.currentIndexChanged.connect(self._table_picked)
        self.model = BrowseModel(self.db, self.settings, self)
        self.model.failed.connect(lambda m: common.show_error(self, m))
        self.model.edited.connect(self._edited)
        self.grid = Grid(self.settings["browse/filter_delay"])
        self.grid.setModel(self.model)
        self.header: FilterHeader = self.grid.horizontalHeader()
        self._build_toolbar()

        for view in (self.grid, self.grid.frozen):
            h = view.horizontalHeader()
            h.sectionClicked.connect(self._sort_clicked)
            h.filter_changed.connect(self.set_filter_index)
            h.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            h.customContextMenuRequested.connect(lambda pos, h=h: self._header_menu(h, pos))
            view.customContextMenuRequested.connect(lambda pos, v=view: self._cell_menu(v, pos))
        self.header.sectionResized.connect(self._remember_width)
        self.header.sectionMoved.connect(self._remember_order)
        self.grid.selectionModel().currentChanged.connect(lambda *_: self.cell_changed.emit(self))
        self.grid.selectionModel().selectionChanged.connect(self._selection_changed)
        self.model.modelReset.connect(self._update_position)

        self.find_bar = FindBar(T("Whole cell"))
        self.find_bar.find.connect(self.find_next)
        self.find_bar.replace.connect(self.replace_current)
        self.find_bar.replace_all.connect(self.replace_all)

        nav = QHBoxLayout()
        nav.setContentsMargins(6, 2, 6, 4)
        nav.setSpacing(8)
        self.position = QLabel()
        for text, tip, slot in (("|<", T("First page"), lambda: self.go_to(0)),
                                ("<", T("Previous page"), lambda: self._page(-1))):
            nav.addWidget(self._nav_button(text, tip, slot))
        nav.addWidget(self.position)
        for text, tip, slot in ((">", T("Next page"), lambda: self._page(1)),
                                (">|", T("Last page"), lambda: self.go_to(self.model.total - 1))):
            nav.addWidget(self._nav_button(text, tip, slot))
        nav.addStretch()
        nav.addWidget(QLabel(T("Go to:")))
        self.goto = QLineEdit("1", maximumWidth=90)
        self.goto.setValidator(QIntValidator(1, 2**31 - 1, self))
        self.goto.returnPressed.connect(lambda: self.go_to(int(self.goto.text()) - 1))
        nav.addWidget(self.goto)
        self.grid.verticalScrollBar().valueChanged.connect(lambda _: self._update_position())

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        for w in (self.toolbar, self.format_bar, self.grid, self.find_bar):
            box.addWidget(w, 1 if w is self.grid else 0)
        box.addLayout(nav)

    # ---- construction ----
    @staticmethod
    def _nav_button(text, tip, slot):
        b = QToolButton(text=text, toolTip=tip, autoRaise=True)
        b.clicked.connect(lambda: slot())
        return b

    def _build_toolbar(self):
        a = lambda *args, **kw: action(self, *args, **kw)
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        self.toolbar = bar = QToolBar(iconSize=QSize(18, 18))
        bar.addWidget(QLabel(T("Table:") + " "))
        bar.addWidget(self.combo)
        self.act_refresh = a(T("Refresh"), self.refresh, ["F5", "Ctrl+R"], "refresh")
        self.act_clear_filters = a(T("Clear Filters"), self.clear_filters, icon_name="filter-clear")
        self.act_clear_sort = a(T("Clear Sorting"), self.clear_sorting, icon_name="sort-clear")
        save_menu = QMenu(self)
        save_menu.addAction(a(T("Export to CSV"), lambda: self.export("csv")))
        save_menu.addAction(a(T("Export to JSON"), lambda: self.export("json")))
        save_menu.addAction(a(T("Save as view"), lambda: self.save_as("VIEW")))
        save_menu.addAction(a(T("Save Table As..."), lambda: self.save_as("TABLE")))
        self.act_export = a(T("Save results"), icon_name="export")
        self.act_export.setMenu(save_menu)
        self.act_print = a(T("Print"), self.print, icon_name="print")
        self.act_new = a(T("New Record"), self.new_record, icon_name="row-add")
        new_menu = QMenu(self)
        new_menu.addAction(a(T("New Record"), self.new_record))
        new_menu.addAction(a(T("Insert Values..."), self.insert_values))
        self.act_new.setMenu(new_menu)
        self.act_delete = a(T("Delete Record"), self.delete_records, icon_name="row-del")
        self.act_find = a(T("Find in cells"), lambda: self.find_bar.open(True), "Ctrl+F", "find")
        self.act_format = a(T("Toggle Format Toolbar"), lambda on: self.format_bar.setVisible(on), icon_name="format", checkable=True)
        bar.addActions([self.act_refresh, self.act_clear_filters, self.act_clear_sort, self.act_export, self.act_print])
        bar.addSeparator()
        bar.addActions([self.act_new, self.act_delete])
        bar.addSeparator()
        bar.addActions([self.act_format, self.act_find])
        for act in (self.act_export,):
            bar.widgetForAction(act).setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        bar.widgetForAction(self.act_new).setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.any_filter = QLineEdit(placeholderText=T("Filter in any column"), clearButtonEnabled=True, maximumWidth=260)
        self.any_timer = QTimer(self, singleShot=True, interval=self.settings["browse/filter_delay"])
        self.any_timer.timeout.connect(self._any_changed)
        self.any_filter.textChanged.connect(lambda _: self.any_timer.start())
        bar.addWidget(self.any_filter)

        self.format_bar = fb = QToolBar(iconSize=QSize(18, 18))
        for text, key, short in ((T("Bold"), "bold", "Ctrl+B"), (T("Italic"), "italic", "Ctrl+I"),
                                 (T("Underline"), "underline", "Ctrl+U")):
            fb.addAction(a(text, lambda k=key: self.apply_format(k, None), short, key))
        fb.addSeparator()
        for text, side in ((T("Align Left"), "left"), (T("Center Horizontally"), "center"),
                           (T("Align Right"), "right"), (T("Justify"), "justify")):
            fb.addAction(a(text, lambda s=side: self.apply_format("align", s), icon_name=side))
        fb.addSeparator()
        fb.addAction(a(T("Font Color"), lambda: self._pick_color("fg"), icon_name="fg"))
        fb.addAction(a(T("Background Color"), lambda: self._pick_color("bg"), icon_name="bg"))
        fb.addSeparator()
        fb.addAction(a(T("Clear Format"), self.clear_format, icon_name="remove"))
        fb.addAction(a(T("Edit Conditional Formats..."), self.edit_conditional, icon_name="rules"))
        fb.hide()

        self.addActions(fb.actions() + [self.act_refresh, self.act_find])
        self.act_copy = a(T("Copy"), lambda: copy_selection(self.grid), QKeySequence.StandardKey.Copy)
        self.act_copy_headers = a(T("Copy with Headers"), lambda: copy_selection(self.grid, headers=True), "Ctrl+Shift+C")
        self.act_copy_sql = a(T("Copy as SQL"), lambda: copy_selection(
            self.grid, as_sql=True, table=self.obj.name if self.obj else "t"), "Ctrl+Alt+C")
        self.act_paste = a(T("Paste"), self.paste, QKeySequence.StandardKey.Paste)
        self.act_null = a(T("Set to NULL"), self.set_null, "Alt+Del")
        self.act_empty = a(T("Clear cells"), lambda: self.fill_selection(""), "Del")
        self.act_select_col = a(T("Select column"), self.select_column, "Ctrl+Space")
        self.act_duplicate = a(T("Duplicate record"), self.duplicate, 'Ctrl+"')
        self.grid.addActions([self.act_copy, self.act_copy_headers, self.act_copy_sql, self.act_paste, self.act_null,
                              self.act_empty, self.act_select_col, self.act_duplicate])
        for act in self.actions() + self.grid.actions():
            act.setShortcutContext(ctx)

    # ---- state ----
    @property
    def state(self) -> dict:
        key = f"{self.obj.schema}.{self.obj.name}" if self.obj else ""
        default = {"filters": {}, "any": "", "sort": [], "hidden": [], "widths": {}, "order": [], "display": {},
                   "encoding": "", "rowid": False, "rules": {}, "cells": {}, "frozen": 0, "view_key": ""}
        st = self.states.setdefault(key, default)
        for k, v in default.items():
            st.setdefault(k, v)
        return st

    def refresh_tables(self) -> None:
        """Reload the table list, keeping the current table if it still exists."""
        current = (self.obj.schema, self.obj.name) if self.obj else None
        tables = self.db.tables(views=True) if self.db.is_open else []
        with QSignalBlocker(self.combo):
            self.combo.clear()
            for o in tables:
                self.combo.addItem(common.icon("view" if o.type == "view" else "table"),
                                   o.name if o.schema == "main" else f"{o.schema}.{o.name}", o)
            index = next((i for i, o in enumerate(tables) if (o.schema, o.name) == current), 0 if tables else -1)
            self.combo.setCurrentIndex(index)
        self._table_picked(index)

    def select_table(self, schema, name) -> None:
        for i in range(self.combo.count()):
            o = self.combo.itemData(i)
            if (o.schema, o.name) == (schema, name):
                self.combo.setCurrentIndex(i)
                if not self.obj or (self.obj.schema, self.obj.name) != (schema, name):
                    self._table_picked(i)

    def _table_picked(self, index) -> None:
        self.obj = self.combo.itemData(index) if index >= 0 else None
        self.refresh()

    def refresh(self) -> None:
        for w in (self.act_refresh, self.act_export, self.act_print, self.act_find, self.any_filter):
            w.setEnabled(self.obj is not None)
        if not self.obj:
            self.columns, self.model.obj, self.model.query = [], None, None
            self.header.set_columns([])
            self.model.editable = False
            self.model.set_rows([], [])
            self.act_new.setEnabled(False)
            self.act_delete.setEnabled(False)
            return
        st = self.state
        index = self.grid.currentIndex()
        scroll = self.grid.verticalScrollBar().value(), self.grid.horizontalScrollBar().value()
        same = getattr(self, "_shown", None) == (self.obj.schema, self.obj.name)
        try:
            cols = self.db.columns(self.obj.schema, self.obj.name)
            self.columns = [c.name for c in cols if c.hidden != 1]
            view = self.obj.type == "view"
            self.keys = ([st["view_key"]] if st["view_key"] in self.columns else []) if view else self.db.key_columns(self.obj)
            query = BrowseQuery(self.obj.full_name, self.columns, self.keys, st["filters"], st["any"],
                                [tuple(s) for s in st["sort"]], st["display"], self.settings["browse/filter_escape"])
            editable = not self.db.readonly and bool(self.keys)
            locked = {c.name for c in cols if c.generated}
            show_key = st["rowid"] and self.keys[:1] in (["_rowid_"], ["rowid"], ["oid"])
            self._loading = True
            with common.busy():
                self.model.load(self.obj, query, editable, show_key, locked, st["encoding"], st["rules"], st["cells"])
        except (Error, LookupError) as e:
            self.model.query = None
            self.model.editable = False
            self.model.set_rows([], [])
            self.header.set_columns([])
            common.show_error(self, e)
            return
        finally:
            self._loading = False
        self._shown = (self.obj.schema, self.obj.name)
        self._apply_layout()
        self.act_new.setEnabled(editable)
        self.act_delete.setEnabled(editable)
        with QSignalBlocker(self.any_filter):
            self.any_filter.setText(st["any"])
        if same:
            self.grid.verticalScrollBar().setValue(scroll[0])
            self.grid.horizontalScrollBar().setValue(scroll[1])
        if self.model.total:
            row = min(index.row(), self.model.total - 1) if same and index.isValid() else 0
            col = min(index.column(), len(self.model.headers) - 1) if same and index.isValid() else 0
            self.grid.selectionModel().setCurrentIndex(self.model.index(row, col), QItemSelectionModel.SelectionFlag.ClearAndSelect)
        else:
            self.cell_changed.emit(self)
        self.table_loaded.emit(self)

    def _apply_layout(self) -> None:
        st, names = self.state, self.model.headers
        self._loading = True
        texts = [st["filters"].get(n, "") for n in names]
        self.header.set_columns(texts)
        for i, n in enumerate(names):
            self.grid.setColumnHidden(i, n in st["hidden"])
            if n in st["widths"]:
                self.grid.setColumnWidth(i, st["widths"][n])
            else:
                self.grid.resizeColumnToContents(i)
                self.grid.setColumnWidth(i, min(max(self.grid.columnWidth(i), 90), 320))
        wanted = [n for n in st["order"] if n in names]
        wanted += [n for n in names if n not in wanted]
        for pos, n in enumerate(wanted):
            self.header.moveSection(self.header.visualIndex(names.index(n)), pos)
        self.grid.frozen.horizontalHeader().set_columns(texts)
        self.grid.freeze(st["frozen"])
        primary = st["sort"][0] if st["sort"] else None
        for h in (self.header, self.grid.frozen.horizontalHeader()):
            h.setSortIndicatorShown(primary is not None)
            if primary and primary[0] in names:
                h.setSortIndicator(names.index(primary[0]), Qt.SortOrder.DescendingOrder if primary[1] else Qt.SortOrder.AscendingOrder)
        self.grid.setWordWrap(self.settings["browse/word_wrap"])
        self._loading = False

    def _remember_width(self, i, _old, new):
        if not self._loading and self.obj and new and i < len(self.model.headers):
            self.state["widths"][self.model.headers[i]] = new

    def _remember_order(self, *_):
        if not self._loading and self.obj:
            self.state["order"] = [self.model.headers[self.header.logicalIndex(v)] for v in range(self.header.count())]

    # ---- filters and sorting ----
    def set_filter_index(self, i, text):
        if self.obj and i < len(self.model.headers):
            self.set_filter(self.model.headers[i], text)

    def set_filter(self, column, text) -> None:
        if text.strip():
            self.state["filters"][column] = text
        else:
            self.state["filters"].pop(column, None)
        focus = self.header.edits.index(QApplication.focusWidget()) if QApplication.focusWidget() in self.header.edits else None
        self.refresh()
        if focus is not None and focus < len(self.header.edits):
            self.header.edits[focus].setFocus()

    def _any_changed(self):
        if self.obj and self.state["any"] != self.any_filter.text():
            self.state["any"] = self.any_filter.text()
            self.refresh()

    def clear_filters(self):
        if self.obj:
            self.state["filters"].clear()
            self.state["any"] = ""
            self.refresh()

    def _sort_clicked(self, i):
        mods = QApplication.keyboardModifiers()
        if mods & Qt.KeyboardModifier.AltModifier:
            self.grid.selectColumn(i)
            return
        self.sort_by(self.model.headers[i], bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)))

    def sort_by(self, column, add=False) -> None:
        """Cycle a column through ascending, descending, unsorted."""
        sort = [list(s) for s in self.state["sort"]]
        old = next((s for s in sort if s[0] == column), None)
        if not add:
            sort = [old] if old else []
        if old is None:
            sort.append([column, False])
        elif not old[1]:
            old[1] = True
        else:
            sort.remove(old)
        self.state["sort"] = sort
        self.refresh()

    def clear_sorting(self):
        if self.obj:
            self.state["sort"] = []
            self.refresh()

    # ---- navigation ----
    def _update_position(self):
        total = self.model.total
        first = self.grid.rowAt(0)
        last = self.grid.rowAt(self.grid.viewport().height() - 1)
        if total:
            first = max(first, 0)
            last = total - 1 if last < 0 else last
            self.position.setText(T("%1 - %2 of %3", first + 1, last + 1, total))
        else:
            self.position.setText(T("%1 - %2 of %3", 0, 0, 0))

    def _page(self, direction):
        bar = self.grid.verticalScrollBar()
        bar.setValue(bar.value() + direction * bar.pageStep())

    def go_to(self, row):
        if self.model.total:
            row = min(max(row, 0), self.model.total - 1)
            col = max(self.grid.currentIndex().column(), 0)
            self.grid.setCurrentIndex(self.model.index(row, col))
            self.grid.scrollTo(self.model.index(row, col), QTableView.ScrollHint.PositionAtCenter)

    def select_column(self):
        if self.grid.currentIndex().isValid():
            self.grid.selectColumn(self.grid.currentIndex().column())

    def _selection_changed(self, *_):
        self.summary.emit(selection_summary(self.grid, self.settings["browse/threshold"]))

    # ---- editing ----
    def _edited(self):
        self.data_changed.emit()
        self.cell_changed.emit(self)

    def _guard(self, work) -> bool:
        """Run an edit, show errors, then refresh."""
        try:
            work()
        except (Error, PermissionError, UnicodeError) as e:
            common.show_error(self, e)
            self.refresh()
            return False
        self.refresh()
        self.data_changed.emit()
        return True

    def new_record(self):
        result = {}
        if self._guard(lambda: result.update(id=self.db.insert_row(self.obj))):
            self._show_row(result["id"])

    def _show_row(self, rowid):
        """Move to a new row: at the end normally, by key when sorted."""
        last = self.model.total - 1
        for row in [last] if not self.state["sort"] else range(min(self.model.total, 5000)):
            if self.model.key(row) == (rowid,) or not self.state["sort"]:
                self.go_to(row)
                return

    def insert_values(self):
        cols = [c for c in self.db.columns(self.obj.schema, self.obj.name) if not c.generated]
        dialog = InsertDialog(self.obj, cols, self.db, self.settings, self)
        while dialog.exec():
            result = {}
            try:
                result["id"] = self.db.insert_row(self.obj, dialog.values())
            except Error as e:
                common.show_error(self, e)
                continue
            self.refresh()
            self.data_changed.emit()
            self._show_row(result["id"])
            return

    def delete_records(self):
        rows, _ = selection_grid(self.grid)
        if not rows and self.grid.currentIndex().isValid():
            rows = [self.grid.currentIndex().row()]
        if rows:
            keys = [self.model.key(r) for r in rows]
            self._guard(lambda: self.db.delete_rows(self.obj, self.keys, keys))

    def duplicate(self):
        row = self.grid.currentIndex().row()
        if row >= 0 and self.model.editable:
            key = self.model.key(row)
            self._guard(lambda: self.db.duplicate_row(self.obj, self.keys, key))

    def fill_selection(self, value):
        rows, cols = selection_grid(self.grid)
        cols = [c for c in cols if self.model.is_writable(c)]
        if rows and cols:
            cells = [(r, c) for c in cols for r in rows]
            self._write_cells([(r, c, value) for r, c in cells])

    def set_null(self):
        self.fill_selection(None)

    def _write_cells(self, cells):
        """Write many cells as a single undo step, keyed before anything moves."""
        targets = [(self.model.key(r), c, v) for r, c, v in cells]
        row_of = {self.model.key(r): r for r, _, _ in cells}

        def work():
            with self.db.change():
                for key, c, v in targets:
                    if self.model.key(row_of[key]) == key:
                        self.model.write(row_of[key], c, v)
                    else:
                        self.db.update_cell(self.obj, self.keys, key, self.model.headers[c], v)
        return self._guard(work)

    def paste(self):
        mime = QApplication.clipboard().mimeData()
        index = self.grid.currentIndex()
        if not index.isValid() or not self.model.editable:
            return
        if mime.hasFormat("application/octet-stream"):
            self._write_cells([(index.row(), index.column(), bytes(mime.data("application/octet-stream")))])
            return
        data = list(csv.reader(io.StringIO(mime.text()), delimiter="\t"))
        if not data:
            return
        rows, cols = selection_grid(self.grid)
        if len(data) == 1 and len(data[0]) == 1:
            self._write_cells([(r, c, data[0][0]) for r in rows for c in cols if self.model.is_writable(c)])
            return
        start = rows[0] if rows else index.row()
        order = [self.header.logicalIndex(v) for v in range(self.header.count())]
        order = [c for c in order if not self.grid.isColumnHidden(c)]
        order = order[order.index(cols[0] if cols else index.column()):]
        missing = start + len(data) - self.model.total
        wide = max(map(len, data)) > len(order)
        if (missing > 0 or wide) and not common.confirm(
                self, T("The clipboard is larger than the target range. Rows are added as needed and extra columns are ignored. Continue?")):
            return
        if missing > 0:
            if not self._guard(lambda: [self.db.insert_row(self.obj) for _ in range(missing)]):
                return
            if start + len(data) > self.model.total:
                common.show_error(self, T("New rows are hidden by the current filter; nothing was pasted into them."))
        self._write_cells([(start + i, order[j], v) for i, r in enumerate(data) if start + i < self.model.total
                           for j, v in enumerate(r) if j < len(order) and self.model.is_writable(order[j])])

    # ---- find and replace ----
    def find_next(self, backwards=False, include_current=False) -> bool:
        pattern = self.find_bar.pattern(whole_cell=True)
        rows, cols = self.model.total, len(self.model.headers)
        if not pattern or not rows:
            return False
        cur = self.grid.currentIndex()
        pos = cur.row() * cols + cur.column() if cur.isValid() else -1
        step, size = (-1 if backwards else 1), rows * cols
        with common.busy():
            for n in range(0 if include_current else 1, size + 1):
                p = (pos + n * step) % size
                r, c = divmod(p, cols)
                v = self.model.value(r, c)
                if v is not None and not isinstance(v, bytes) and not self.grid.isColumnHidden(c) and pattern.search(str(v)):
                    self.grid.setCurrentIndex(self.model.index(r, c))
                    return True
        self.find_bar.message.setText(T("Not found"))
        return False

    def replace_current(self):
        pattern, i = self.find_bar.pattern(whole_cell=True), self.grid.currentIndex()
        if pattern and i.isValid() and self.model.is_writable(i.column()):
            v = self.model.stored_value(i.row(), i.column())
            if v is not None and not isinstance(v, bytes) and pattern.search(str(v)):
                self._write_cells([(i.row(), i.column(), pattern.sub(self.find_bar.replacement(), str(v)))])
        self.find_next()

    def replace_all(self):
        pattern = self.find_bar.pattern(whole_cell=True)
        if not pattern:
            return
        cells = []
        try:
            with common.busy():
                for c in range(len(self.model.headers)):
                    if self.model.is_writable(c) and not self.grid.isColumnHidden(c):
                        for r in range(self.model.total):
                            v = self.model.value(r, c)
                            if v is not None and not isinstance(v, bytes) and pattern.search(str(v)):
                                cells.append((r, c, pattern.sub(self.find_bar.replacement(), str(v))))
        except (re.error, IndexError) as e:
            self.find_bar.message.setText(str(e))
            return
        if cells and self._write_cells(cells):
            self.find_bar.message.setText(T("%1 cells replaced", len(cells)))
        elif not cells:
            self.find_bar.message.setText(T("Not found"))

    # ---- formats ----
    def _format_targets(self):
        """Yield the format dictionaries to change: per column when it is fully selected, else per cell."""
        rows, cols = selection_grid(self.grid)
        for c in cols:
            name = self.model.headers[c]
            if len(rows) == self.model.total or not self.model.keys:
                rules = self.state["rules"].setdefault(name, [])
                base = next((r for r in rules if not r["filter"]), None)
                if base is None:
                    base = {"filter": ""}
                    rules.append(base)
                yield base
            else:
                cells = self.state["cells"].setdefault(name, {})
                for r in rows:
                    yield cells.setdefault(repr(self.model.key(r)), {})

    def apply_format(self, key, value):
        targets = list(self._format_targets())
        if value is None:  # toggle
            value = not all(t.get(key) for t in targets)
        for t in targets:
            t[key] = value
        self._formats_changed()

    def _pick_color(self, key):
        color = QColorDialog.getColor(parent=self)
        if color.isValid():
            self.apply_format(key, color.name())

    def clear_format(self):
        rows, cols = selection_grid(self.grid)
        for c in cols:
            name = self.model.headers[c]
            if len(rows) == self.model.total:
                self.state["rules"].pop(name, None)
                self.state["cells"].pop(name, None)
            else:
                for r in rows:
                    self.state["cells"].get(name, {}).pop(repr(self.model.key(r)), None)
        self._formats_changed()

    def edit_conditional(self, column=None, new_filter=None):
        if not self.obj or not self.model.headers:
            return
        column = column or self.model.headers[max(self.grid.currentIndex().column(), 0)]
        rules = [dict(r) for r in self.state["rules"].get(column, [])]
        if new_filter is not None:
            rules.insert(0, {"filter": new_filter, "bg": "#ffe08a", "fg": "#1d1f21"})
        dialog = CondFormatDialog(self.model.headers, column, rules, self.state["rules"], self)
        if dialog.exec():
            self.state["rules"].clear()
            self.state["rules"].update(dialog.result_rules())
            self._formats_changed()

    def _formats_changed(self):
        self.model._matches.clear()
        self.grid.viewport().update()
        self.grid.frozen.viewport().update()
        self.main.project_modified()

    # ---- column options ----
    def _header_menu(self, header, pos):
        i = header.logicalIndexAt(pos)
        if i < 0 or not self.obj:
            return
        self.column_menu(i).exec(header.mapToGlobal(pos))

    def column_menu(self, i) -> QMenu:
        name, st = self.model.headers[i], self.state
        menu = QMenu(self)

        def update(**kw):
            st.update(kw)
            self.refresh()
            self.main.project_modified()
        a = menu.addAction(T("Show rowid column"), lambda: update(rowid=not st["rowid"]))
        a.setCheckable(True)
        a.setChecked(st["rowid"])
        a.setEnabled(self.keys[:1] in (["_rowid_"], ["rowid"], ["oid"]))
        menu.addAction(T("Hide column(s)"), lambda: self.hide_columns(i))
        show = menu.addAction(T("Show all columns"), lambda: update(hidden=[]))
        show.setEnabled(bool(st["hidden"]))
        frozen = menu.addAction(T("Freeze columns"), lambda: update(frozen=0 if st["frozen"] == i + 1 else i + 1, order=[]))
        frozen.setCheckable(True)
        frozen.setChecked(st["frozen"] == i + 1)
        menu.addSeparator()
        menu.addAction(T("Select column"), lambda: self.grid.selectColumn(i))
        menu.addAction(T("Copy column name"), lambda: QApplication.clipboard().setText(name))
        menu.addAction(T("Find Column"), self.find_column)
        menu.addSeparator()
        fmt = menu.addAction(T("Edit display format"), lambda: self.edit_display_format(name))
        fmt.setEnabled(name in self.columns)
        menu.addAction(T("Edit Conditional Formats..."), lambda: self.edit_conditional(name))
        menu.addSeparator()
        if self.obj.type == "view":
            unlock = menu.addAction(T("Unlock view editing"), lambda: self.unlock_view(name))
            unlock.setCheckable(True)
            unlock.setChecked(bool(st["view_key"]))
        menu.addAction(T("Set encoding"), lambda: self.set_encoding(False))
        menu.addAction(T("Set encoding for all tables"), lambda: self.set_encoding(True))
        return menu

    def hide_columns(self, i):
        _, cols = selection_grid(self.grid)
        cols = cols if i in cols and len(cols) < len(self.model.headers) else [i]
        self.state["hidden"] = sorted({*self.state["hidden"], *(self.model.headers[c] for c in cols)})
        self.refresh()

    def find_column(self):
        name, ok = QInputDialog.getItem(self, T("Find Column"), T("Column:"), self.model.headers, 0, True)
        if ok and name in self.model.headers:
            col = self.model.headers.index(name)
            self.grid.setCurrentIndex(self.model.index(max(self.grid.currentIndex().row(), 0), col))

    def edit_display_format(self, name):
        dialog = DisplayFormatDialog(name, self.state["display"].get(name, ""), self.db, self.obj.full_name, self)
        if dialog.exec():
            if dialog.expression():
                self.state["display"][name] = dialog.expression()
            else:
                self.state["display"].pop(name, None)
            self.refresh()
            self.main.project_modified()

    def unlock_view(self, suggestion):
        if self.state["view_key"]:
            self.state["view_key"] = ""
        else:
            if not any(o.type == "trigger" and o.table == self.obj.name and re.search(r"\bINSTEAD\s+OF\b", o.sql, re.I)
                       for o in self.db.objects()):
                common.show_error(self, T("Views can only be edited when they have INSTEAD OF triggers."))
                return
            name, ok = QInputDialog.getItem(self, T("Unlock view editing"), T("Column that uniquely identifies a row:"),
                                            self.columns, self.columns.index(suggestion) if suggestion in self.columns else 0, False)
            if not ok:
                return
            self.state["view_key"] = name
        self.refresh()

    def set_encoding(self, everywhere):
        text, ok = QInputDialog.getItem(self, T("Set encoding"), T("Text encoding of the data:"),
                                        ["utf-8", "iso-8859-1", "iso-8859-9", "windows-1252", "windows-1254", "cp437",
                                         "shift_jis", "gb18030", "big5", "euc-kr", "koi8-r"], 0, True)
        if not ok:
            return
        try:
            "".encode(text)
        except LookupError as e:
            common.show_error(self, e)
            return
        text = "" if text.lower() in ("utf-8", "utf8") else text
        if everywhere:
            shown = self.obj
            for i in range(self.combo.count()):
                self.obj = self.combo.itemData(i)
                self.state["encoding"] = text
            self.obj = shown
        self.state["encoding"] = text
        self.refresh()

    # ---- cell menu ----
    def _cell_menu(self, view, pos):
        index = view.indexAt(pos)
        if index.isValid():
            self.cell_menu(index).exec(view.viewport().mapToGlobal(pos))

    def cell_menu(self, index) -> QMenu:
        name, value = self.model.headers[index.column()], self.model.stored_value(index.row(), index.column())
        text = "" if isinstance(value, bytes) else value_as_filter(value)
        menu = QMenu(self)
        writable = self.model.is_writable(index.column())
        menu.addAction(T("Use as Exact Filter"), lambda: self.set_filter(name, text))
        ops = menu.addMenu(T("Use in Filter Expression"))
        plain = "NULL" if value is None else "" if isinstance(value, bytes) else str(value)
        for label, op in ((T("Containing"), "{}"), (T("Not equal to"), "<>{}"), (T("Greater than"), ">{}"),
                          (T("Less than"), "<{}"), (T("Greater or equal"), ">={}"), (T("Less or equal"), "<={}"),
                          (T("Between this and..."), "{}~"), (T("Regular expression"), "/{}/")):
            ops.addAction(label, lambda op=op: self._start_filter(index.column(), name, op.format(plain)))
        menu.addAction(T("Use for Conditional Format"), lambda: self.edit_conditional(name, text))
        menu.addSeparator()
        for act in (self.act_null, self.act_empty):
            act.setEnabled(writable)
        self.act_paste.setEnabled(self.model.editable)
        self.act_duplicate.setEnabled(self.model.editable)
        menu.addActions([self.act_null, self.act_empty])
        menu.addSeparator()
        menu.addActions([self.act_copy, self.act_copy_headers, self.act_copy_sql, self.act_paste])
        menu.addSeparator()
        menu.addActions([self.act_duplicate, self.act_delete, self.act_print])
        menu.addSeparator()
        menu.addAction(T("Edit in new window"), lambda: self.main.show_cell_editor())
        menu.addAction(T("Adjust rows to contents"), self.grid.resizeRowsToContents)
        fk = self._foreign_target(name)
        if fk:
            menu.addAction(T("Go to %1", f"{fk[0]}.{fk[1]}"), lambda: self.follow(fk, value))
        return menu

    def _start_filter(self, col, name, text):
        self.set_filter(name, text)
        if col < len(self.header.edits):
            self.header.edits[col].setFocus()

    def _foreign_target(self, column):
        for r in self.db.query(f"PRAGMA {quote_id(self.obj.schema)}.foreign_key_list({quote_id(self.obj.name)})"):
            if r[3].lower() == column.lower():
                target = r[4]
                if target is None:
                    pks = [c.name for c in self.db.columns(self.obj.schema, r[2]) if c.pk]
                    target = pks[0] if pks else None
                return (r[2], target) if target else None
        return None

    def follow(self, target, value):
        """Jump to the parent row of a foreign key."""
        table, column = target
        o = self.db.find(self.obj.schema, table)
        if o:
            self.select_table(o.schema, o.name)
            self.set_filter(column, value_as_filter(value))

    # ---- output ----
    def _current_query(self, keys=False) -> tuple[list[str], str]:
        q = self.model.query
        visible = [self.model.headers[self.header.logicalIndex(v)] for v in range(self.header.count())]
        cols = [c for c in visible if c in self.columns and c not in self.state["hidden"]]
        out = BrowseQuery(q.table, q.columns, q.keys, q.filters, q.any_column, q.sort, q.formats, q.escape)
        names = ", ".join(map(quote_id, cols))
        return cols, f"SELECT {names} FROM {q.table}{out.where()}{out.order()}"

    def export(self, kind):
        if self.model.query:
            cols, sql = self._current_query()
            with self.db.text_encoding(self.state["encoding"]):
                self.main.export_query(cols, sql, kind, self.obj.name)

    def save_as(self, kind):
        if self.model.query:
            _, sql = self._current_query()
            self.main.save_query_as(sql, kind)

    def print(self):
        rows, cols = selection_grid(self.grid)
        if len(rows) * len(cols) <= 1:
            rows = range(self.model.total)
            cols = [i for i in range(len(self.model.headers)) if not self.grid.isColumnHidden(i)]
        common.print_html(self, common.html_table([self.model.headers[c] for c in cols],
                                                 ([self.model.value(r, c) for c in cols] for r in rows)))

    def reload_settings(self):
        delay = self.settings["browse/filter_delay"]
        self.any_timer.setInterval(delay)
        self.header.timer.setInterval(delay)
        self.grid.frozen.horizontalHeader().timer.setInterval(delay)
        self.refresh()
