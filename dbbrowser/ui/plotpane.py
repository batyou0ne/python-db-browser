"""The plot pane: draws columns of the current table or result."""
from __future__ import annotations

import datetime

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QMarginsF, QRectF, QSize, QSizeF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QPageSize, QPainter, QPalette, QPdfWriter
from PyQt6.QtSvg import QSvgGenerator
from PyQt6.QtWidgets import (QColorDialog, QComboBox, QLabel, QMenu, QSplitter, QToolBar, QTreeWidget,
                             QTreeWidgetItem, QVBoxLayout, QWidget)

from . import common
from .common import action
from .i18n import T

PALETTE = ["#2f6fb3", "#d9822b", "#3a9466", "#b5485d", "#7b5ea7", "#8c6d46", "#c4699b", "#6d7a86"]
SHAPES = {"None": None, "Cross": "x", "Plus": "+", "Circle": "o", "Disc": "o", "Square": "s", "Diamond": "d", "Star": "star",
          "Triangle": "t1", "TriangleInverted": "t", "CrossSquare": "s", "PlusSquare": "s", "CrossCircle": "o",
          "PlusCircle": "o", "Peace": "o"}
OVERLAY = {"CrossSquare": "x", "CrossCircle": "x", "PlusSquare": "+", "PlusCircle": "+", "Peace": "arrow_up"}
LINES = ["None", "Line", "StepLeft", "StepRight", "StepCenter", "Impulse"]


def to_time(value) -> float | None:
    if isinstance(value, str) and len(value) >= 8:
        try:
            d = datetime.datetime.fromisoformat(value)
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp()
    return None


class PlotPane(QWidget):
    changed = pyqtSignal()
    X, Y1, Y2 = 1, 2, 3

    def __init__(self, main):
        super().__init__(main)
        self.main, self.settings = main, main.settings
        self.model = None
        self.title = ""
        self.remembered: dict[str, dict] = {}   # title -> {column: {"x","y1","y2","color"}}
        self.load_all = False
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([T("Columns"), "X", "Y1", "Y2", T("Axis Type")])
        self.tree.setRootIsDecorated(False)
        self.tree.itemChanged.connect(self._item_changed)
        self.tree.itemDoubleClicked.connect(self._pick_color)
        self.axis = pg.AxisItem("bottom")
        self.axis.setStyle(hideOverlappingLabels=False)  # keep the first and last label
        self.plot = pg.PlotWidget(axisItems={"bottom": self.axis})
        self.plot.setMenuEnabled(False)
        self.right = pg.ViewBox()
        item = self.plot.getPlotItem()
        item.scene().addItem(self.right)
        item.getAxis("right").linkToView(self.right)
        self.right.setXLink(item)
        item.vb.sigResized.connect(lambda: self.right.setGeometry(item.vb.sceneBoundingRect()))
        self.legend = item.addLegend(offset=(-10, 10))
        self.plot.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.plot.customContextMenuRequested.connect(self._menu)
        self.line, self.shape = QComboBox(), QComboBox()
        self.line.addItems(LINES)
        self.shape.addItems(SHAPES)
        self.line.setCurrentText("Line")
        self.shape.setCurrentText("Disc")
        for c in (self.line, self.shape):
            c.currentIndexChanged.connect(lambda _: self.redraw())
        bar = QToolBar(iconSize=QSize(18, 18))
        bar.addWidget(QLabel(T("Line type:") + " "))
        bar.addWidget(self.line)
        bar.addWidget(QLabel(" " + T("Point shape:") + " "))
        bar.addWidget(self.shape)
        bar.addAction(action(self, T("Save current plot..."), self.save, icon_name="save"))
        bar.addAction(action(self, T("Load all data and redraw plot"), self.draw_all, icon_name="refresh"))
        self.note = QLabel()
        bar.addWidget(self.note)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.tree)
        split.addWidget(self.plot)
        split.setSizes([140, 320])
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(split, 1)
        box.addWidget(bar)
        self.apply_theme()

    def apply_theme(self):
        pal = QGuiApplication.palette()  # widget palettes lag behind a theme change
        self.plot.setBackground(pal.color(QPalette.ColorRole.Base))
        fg = pal.color(QPalette.ColorRole.Text)
        for name in ("bottom", "left", "right"):
            ax = self.plot.getPlotItem().getAxis(name)
            ax.setPen(fg)
            ax.setTextPen(fg)
        self.legend.setLabelTextColor(fg)

    # ---- columns ----
    def set_source(self, model, title) -> None:
        self.model, self.title, self.load_all = model, title, False
        self.tree.blockSignals(True)
        self.tree.clear()
        saved = self.remembered.get(title, {})
        headers = model.headers if model else []
        first = [model.row_values(i) for i in range(min(model.total, 50))] if model else []
        for i, name in enumerate([T("Row #"), *headers]):
            st = saved.get(name, {})
            it = QTreeWidgetItem([name])
            it.setData(0, Qt.ItemDataRole.UserRole, i - 1)
            it.setCheckState(self.X, Qt.CheckState.Checked if st.get("x") else Qt.CheckState.Unchecked)
            values = [r[i - 1] for r in first if len(r) > i - 1 and r[i - 1] is not None] if i else [0]
            kind = T("Numeric") if any(isinstance(v, (int, float)) for v in values) else \
                T("Date/Time") if values and all(to_time(v) is not None for v in values) else T("Label")
            it.setText(4, kind)
            if i and kind == T("Numeric"):
                for c, k in ((self.Y1, "y1"), (self.Y2, "y2")):
                    it.setCheckState(c, Qt.CheckState.Checked if st.get(k) else Qt.CheckState.Unchecked)
            color = st.get("color") or PALETTE[(i - 1) % len(PALETTE)]
            it.setData(1, Qt.ItemDataRole.UserRole, color)
            if i:
                it.setForeground(0, QColor(color))
            self.tree.addTopLevelItem(it)
        for c in range(4):
            self.tree.resizeColumnToContents(c)
        self.tree.blockSignals(False)
        self.redraw()

    def items(self):
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def _checked(self, col):
        return [it for it in self.items() if it.checkState(col) == Qt.CheckState.Checked]

    def _item_changed(self, item, col):
        if col not in (self.X, self.Y1, self.Y2):
            return
        self.tree.blockSignals(True)
        if item.checkState(col) == Qt.CheckState.Checked:
            if col == self.X:       # one X column only
                for it in self.items():
                    if it is not item:
                        it.setCheckState(self.X, Qt.CheckState.Unchecked)
            else:                   # a column belongs to one Y axis
                item.setCheckState(self.Y1 + self.Y2 - col, Qt.CheckState.Unchecked)
        self.tree.blockSignals(False)
        self._remember()
        self.redraw()

    def _remember(self):
        self.remembered[self.title] = {
            it.text(0): {"x": it.checkState(1) == Qt.CheckState.Checked, "y1": it.checkState(2) == Qt.CheckState.Checked,
                         "y2": it.checkState(3) == Qt.CheckState.Checked, "color": it.data(1, Qt.ItemDataRole.UserRole)}
            for it in self.items()}
        self.changed.emit()

    def _pick_color(self, item, _col):
        c = QColorDialog.getColor(QColor(item.data(1, Qt.ItemDataRole.UserRole)), self)
        if c.isValid():
            item.setData(1, Qt.ItemDataRole.UserRole, c.name())
            item.setForeground(0, c)
            self._remember()
            self.redraw()

    # ---- drawing ----
    def draw_all(self):
        self.load_all = True
        self.redraw()

    def redraw(self) -> None:
        item = self.plot.getPlotItem()
        item.clear()
        for it in list(self.right.addedItems):
            self.right.removeItem(it)
        self.legend.clear()
        self.axis.setTicks(None)
        self.axis.setLabel("")
        self.axis.setHeight(None)
        self.note.clear()
        y1, y2 = self._checked(self.Y1), self._checked(self.Y2)
        item.showAxis("right", bool(y2))
        self.legend.setVisible(self.settings["plot/legend"])
        if not self.model or not (y1 or y2):
            return
        limit = self.model.total if self.load_all else min(self.model.total, max(self.model.chunk, 1000))
        if limit < self.model.total:
            self.note.setText(T("Showing the first %1 of %2 rows", limit, self.model.total))
        with common.busy():
            rows = [r for r in self.model.rows(0, limit) if r]
        x, ticks = self._x_values(rows)
        if ticks:
            self.axis.setTicks([ticks])
        base = np.zeros(len(rows))
        width = float(np.min(np.diff(np.unique(x)))) * 0.8 if len(np.unique(x)) > 1 else 0.8
        for box, chosen in ((item, y1), (self.right, y2)):
            for it in chosen:
                col = it.data(0, Qt.ItemDataRole.UserRole)
                y = np.array([float(r[col]) if isinstance(r[col], (int, float)) else np.nan for r in rows])
                color = QColor(it.data(1, Qt.ItemDataRole.UserRole))
                if self.settings["plot/stacked"]:
                    heights = np.nan_to_num(y)
                    bars = pg.BarGraphItem(x=x, y0=base.copy(), height=heights, width=width, brush=color, pen=color)
                    box.addItem(bars)
                    base += heights
                    self._legend(bars, it.text(0), color)
                else:
                    self._curve(box, x, y, color, it.text(0))
        item.enableAutoRange()
        self.right.enableAutoRange()
        if ticks and ticks[0][0] == 1 and x is not None and ticks[-1][0] <= len(rows):
            # Leave room at both ends for the first and last text label.
            pad = max(len(rows) * 0.08, 0.5)
            item.setXRange(1 - pad, len(rows) + pad, padding=0)

    def _legend(self, graph, name, color):
        self.legend.addItem(pg.PlotDataItem(pen=pg.mkPen(color, width=6)), name)

    def _x_values(self, rows):
        chosen = self._checked(self.X)
        col = chosen[0].data(0, Qt.ItemDataRole.UserRole) if chosen else -1
        n = np.arange(1, len(rows) + 1, dtype=float)
        if col < 0:
            return n, None
        self.axis.setLabel(chosen[0].text(0))
        values = [r[col] for r in rows]
        kind = chosen[0].text(4)
        if kind == T("Numeric"):
            return np.array([float(v) if isinstance(v, (int, float)) else np.nan for v in values]), None
        step = max(len(rows) // 10, 1)
        if kind == T("Date/Time"):
            times = [to_time(v) for v in values]
            x = np.array([np.nan if t is None else t for t in times])
            good = sorted({(t, str(v)[:16]) for t, v in zip(times, values) if t is not None})
            return x, good[::max(len(good) // 8, 1)]
        # Labels alternate between two lines so that neighbours do not overlap.
        self.axis.setHeight(58)
        labels = [(i + 1, str(values[i])) for i in range(0, len(rows), step)]
        return n, [(at, ("\n" if k % 2 else "") + (t[:12] + "…" if len(t) > 13 else t)) for k, (at, t) in enumerate(labels)]

    def _curve(self, box, x, y, color, name):
        pen, line, shape = pg.mkPen(color, width=1.8), self.line.currentText(), self.shape.currentText()
        if line == "Impulse":
            curve = pg.PlotDataItem(np.repeat(x, 2), np.column_stack([np.zeros(len(y)), y]).ravel(), pen=pen, connect="pairs")
        elif line.startswith("Step") and len(x):
            if line == "StepCenter":
                mids = (x[:-1] + x[1:]) / 2
                edges = np.concatenate([[x[0]], mids, [x[-1]]])
                curve = pg.PlotDataItem(edges, y, stepMode="center", pen=pen)
            else:
                curve = pg.PlotDataItem(x, y, stepMode="left" if line == "StepLeft" else "right", pen=pen)
        else:
            curve = pg.PlotDataItem(x, y, pen=pen if line == "Line" else None, connect="finite")
        box.addItem(curve, ignoreBounds=False) if isinstance(box, pg.ViewBox) else box.addItem(curve)
        if SHAPES[shape]:
            filled = shape in ("Disc", "Diamond", "Star")
            ok = ~(np.isnan(x) | np.isnan(y))
            for symbol, size, brush in ((SHAPES[shape], 8, color if filled else None), (OVERLAY.get(shape), 6, None)):
                if symbol:
                    box.addItem(pg.ScatterPlotItem(x[ok], y[ok], symbol=symbol, size=size, pen=pen, brush=brush))
        self._legend(curve, name, color)

    # ---- output ----
    def _menu(self, pos):
        menu = QMenu(self)
        menu.addAction(T("Copy"), self.copy)
        menu.addAction(T("Print..."), self.print)
        menu.addAction(T("Save current plot..."), self.save)
        menu.addSeparator()
        for key, text in (("plot/legend", T("Show legend")), ("plot/stacked", T("Stacked bars"))):
            a = menu.addAction(text)
            a.setCheckable(True)
            a.setChecked(self.settings[key])
            a.toggled.connect(lambda on, k=key: (self.settings.__setitem__(k, on), self.redraw()))
        menu.exec(self.plot.mapToGlobal(pos))

    def copy(self):
        common.QApplication.clipboard().setPixmap(self.plot.grab())

    def print(self):
        from PyQt6.QtPrintSupport import QPrinter, QPrintPreviewDialog
        dialog = QPrintPreviewDialog(QPrinter(), self)

        def paint(printer):
            p = QPainter(printer)
            self.plot.render(p)
            p.end()
        dialog.paintRequested.connect(paint)
        dialog.exec()

    def save(self):
        path = common.save_file(self, self.settings, T("Save current plot..."), "PNG (*.png);;JPEG (*.jpg);;SVG (*.svg);;PDF (*.pdf);;BMP (*.bmp)", "plot.png")
        if path and not self.save_to(path):
            common.show_error(self, T("The plot could not be saved to %1", path))

    def save_to(self, path) -> bool:
        kind, size = path.lower().rsplit(".", 1)[-1], self.plot.size()
        if kind in ("svg", "pdf"):
            if kind == "svg":
                device = QSvgGenerator()
                device.setFileName(path)
                device.setSize(size)
                device.setViewBox(QRectF(0, 0, size.width(), size.height()).toRect())
            else:
                device = QPdfWriter(path)
                device.setResolution(96)
                device.setPageSize(QPageSize(QSizeF(size.width() * 0.75, size.height() * 0.75), QPageSize.Unit.Point))
                device.setPageMargins(QMarginsF(0, 0, 0, 0))
            p = QPainter()
            if not p.begin(device):
                return False
            self.plot.render(p, QRectF(0, 0, size.width(), size.height()))
            return p.end()
        return self.plot.grab().save(path)
