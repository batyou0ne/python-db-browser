"""The "Edit Database Cell" pane: text, JSON, XML, binary, image and expression modes."""
from __future__ import annotations

import json
import os
import tempfile
import xml.dom.minidom
from xml.parsers.expat import ExpatError

from PyQt6.Qsci import QsciLexerJSON, QsciLexerXML, QsciScintilla
from PyQt6.QtCore import QBuffer, QByteArray, QFileSystemWatcher, QMimeDatabase, QSize, Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QImage, QPixmap
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QMenu, QPlainTextEdit, QPushButton, QScrollArea,
                             QSizePolicy, QStackedWidget, QToolBar, QToolButton, QVBoxLayout, QWidget)

from ..core.database import Error
from . import common
from .common import action
from .editors import CodeEditor, HexEditor, SqlEditor
from .i18n import T

TEXT, RTL, BINARY, IMAGE, JSON, XML, EVAL = range(7)


def detect(value) -> int:
    """Pick the editing mode that suits a value."""
    if isinstance(value, bytes):
        return IMAGE if not QImage.fromData(value).isNull() or b"<svg" in value[:1000] else BINARY
    if isinstance(value, str):
        head = value.lstrip()[:1]
        if head and head in "{[":
            try:
                json.loads(value)
                return JSON
            except ValueError:
                pass
        if head == "<":
            try:
                xml.dom.minidom.parseString(value.encode("utf-8", "replace"))
                return XML
            except (ExpatError, ValueError):
                pass
        if any("\u0590" <= c <= "\u08ff" for c in value[:200]):
            return RTL
    return TEXT


class CellPane(QWidget):
    def __init__(self, main):
        super().__init__(main)
        self.main, self.settings, self.db = main, main.settings, main.db
        self.value = None
        self.apply_to = None        # callable(value) that writes to the table
        self.sort_keys = False
        self.is_null = True
        self.external: dict[str, tuple] = {}
        self.watcher = QFileSystemWatcher(self)
        self.watcher.fileChanged.connect(self._external_changed)
        a = lambda *args, **kw: action(self, *args, **kw)

        self.mode = QComboBox()
        self.mode.addItems([T("Text"), T("RTL Text"), T("Binary"), T("Image"), "JSON", "XML", T("Evaluation")])
        self.mode.activated.connect(lambda _: self._mode_picked())
        self.auto = QCheckBox(T("Auto-switch"), checked=self.settings["editor/auto_switch"])
        self.auto.toggled.connect(lambda on: self.settings.__setitem__("editor/auto_switch", on))
        bar = QToolBar(iconSize=QSize(18, 18))
        bar.addWidget(QLabel(T("Mode:") + " "))
        bar.addWidget(self.mode)
        bar.addWidget(self.auto)
        self.act_format = a(T("Autoformat"), lambda on: self._auto_format(on), icon_name="justify", checkable=True)
        self.act_format.setChecked(self.settings["editor/auto_format"])
        self.act_wrap = a(T("Word Wrap"), lambda on: self._wrap(on), icon_name="left", checkable=True)
        self.act_import = a(T("Import..."), self.import_, icon_name="import")
        self.act_export = a(T("Export..."), self.export, icon_name="export")
        self.act_null = a(T("Set as NULL"), self.set_null, icon_name="null")
        self.act_print = a(T("Print..."), self.print, icon_name="print")
        self.act_open = a(T("Open in external application"), self.open_external, icon_name="folder")
        more = QMenu(self)
        more.addAction(a(T("Open in default application or browser"), self.open_link))
        more.addAction(a(T("Save file reference..."), self.save_reference))
        self.act_sort = a(T("Sort JSON keys"), self._toggle_sort, checkable=True)
        more.addAction(self.act_sort)
        more.addAction(a(T("Copy Hex and ASCII"), lambda: self.hex.copy_hex_ascii()))
        self.act_open.setMenu(more)
        bar.addActions([self.act_format, self.act_wrap, self.act_import, self.act_export, self.act_null, self.act_print, self.act_open])
        bar.widgetForAction(self.act_open).setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)

        self.stack = QStackedWidget()
        self.text = QPlainTextEdit()
        self.hex = HexEditor(self.settings)
        self.image = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setWidget(self.image)
        self.code = CodeEditor(self.settings)
        self.code.setFolding(QsciScintilla.FoldStyle.BoxedTreeFoldStyle, 2)
        self.json_lexer, self.xml_lexer = QsciLexerJSON(self.code), QsciLexerXML(self.code)
        self.expr = SqlEditor(self.settings)
        self.pages = {TEXT: self.text, RTL: self.text, BINARY: self.hex, IMAGE: scroll, JSON: self.code, XML: self.code, EVAL: self.expr}
        for w in (self.text, self.hex, scroll, self.code, self.expr):
            self.stack.addWidget(w)
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        for w in (self.text, self.code, self.expr):
            w.textChanged.connect(self._touched)
        self.hex.changed.connect(self._touched)
        self.info, self.where = QLabel(), QLabel()
        self.where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.apply_button = QPushButton(T("Apply"))
        self.apply_button.clicked.connect(self.apply)
        foot = QHBoxLayout()
        foot.setContentsMargins(6, 2, 6, 4)
        foot.addWidget(self.info, 1)
        foot.addWidget(self.where)
        foot.addWidget(self.apply_button)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(bar)
        box.addWidget(self.stack, 1)
        box.addLayout(foot)
        self.loading = False
        self.act_wrap.setChecked(self.settings["editor/word_wrap"])
        self._wrap(self.settings["editor/word_wrap"])
        self.show_value(None, None, "")

    # ---- showing values ----
    def show_value(self, value, apply_to, where) -> None:
        self.value, self.apply_to, self.is_null = value, apply_to, value is None
        self.where.setText(where)
        if self.auto.isChecked() and value is not None:
            self.mode.setCurrentIndex(detect(value))
        self._render()

    def _mode_picked(self):
        if self.touched:  # keep what was typed when only the view changes
            try:
                self.value, self.is_null = self.current_value(), False
                self._render()
                self._touched()
            except (ValueError, Error) as e:
                common.show_error(self, e)
            return
        self._render()

    def _render(self):
        self.loading = True
        mode, v = self.mode.currentIndex(), self.value
        raw = b"" if v is None else v if isinstance(v, bytes) else str(v).encode("utf-8", "surrogateescape")
        text = "" if v is None else raw.decode("utf-8", "replace")
        self.lossy = isinstance(v, bytes) and text.encode() != raw
        self.stack.setCurrentWidget(self.pages[mode])
        if mode in (TEXT, RTL):
            self.text.setLayoutDirection(Qt.LayoutDirection.RightToLeft if mode == RTL else Qt.LayoutDirection.LeftToRight)
            self.text.setPlaceholderText("NULL" if v is None else "")
            self.text.setPlainText(text)
        elif mode == BINARY:
            self.hex.set_data(raw)
        elif mode == IMAGE:
            pix = QPixmap()
            pix.loadFromData(raw)
            self.image.setPixmap(pix) if not pix.isNull() else self.image.setText("NULL" if v is None else T("This value is not an image."))
        elif mode in (JSON, XML):
            if self.code.lexer() is not (self.json_lexer if mode == JSON else self.xml_lexer):
                self.code.use_lexer(self.json_lexer if mode == JSON else self.xml_lexer)
            self.code.setText(self._pretty(text, mode) if self.act_format.isChecked() else text)
        else:
            self.expr.setText("" if v is None else str(v) if isinstance(v, (int, float)) else "")
        writable = self.apply_to is not None
        self.text.setReadOnly(not writable or self.lossy)
        self.code.setReadOnly(not writable or self.lossy)
        self.expr.setReadOnly(not writable)
        self.hex.read_only = not writable
        for act in (self.act_import, self.act_null):
            act.setEnabled(writable)
        self.apply_button.setEnabled(False)
        self.touched = False
        kind = T("NULL value") if v is None else T("Binary, %1 bytes", len(raw)) if isinstance(v, bytes) else \
            T("Number") if isinstance(v, (int, float)) else T("Text, %1 characters", len(v))
        if mode == IMAGE and self.image.pixmap() and not self.image.pixmap().isNull():
            kind += f", {self.image.pixmap().width()} × {self.image.pixmap().height()}"
        self.info.setText(kind)
        self.loading = False

    def _pretty(self, text, mode):
        try:
            if mode == JSON:
                return json.dumps(json.loads(text), indent=4, ensure_ascii=False, sort_keys=self.sort_keys)
            dom = xml.dom.minidom.parseString(text.encode())
            lines = dom.toprettyxml(indent="  ").splitlines()
            if not text.lstrip().startswith("<?xml"):
                lines = lines[1:]
            return "\n".join(ln for ln in lines if ln.strip())
        except (ValueError, ExpatError):
            return text

    def _touched(self):
        if not self.loading:
            self.touched, self.is_null = True, False
            self.apply_button.setEnabled(self.apply_to is not None)

    def _auto_format(self, on):
        self.settings["editor/auto_format"] = on
        if hasattr(self, "touched") and not self.touched:
            self._render()

    def _toggle_sort(self, on):
        self.sort_keys = on
        if not self.touched:
            self._render()

    def _wrap(self, on):
        self.settings["editor/word_wrap"] = on
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth if on else QPlainTextEdit.LineWrapMode.NoWrap)
        self.code.setWrapMode(QsciScintilla.WrapMode.WrapWord if on else QsciScintilla.WrapMode.WrapNone)

    # ---- changing values ----
    def current_value(self):
        """The edited value. JSON must be valid; Evaluation returns the result of the expression."""
        mode = self.mode.currentIndex()
        if self.is_null or not self.touched:
            return self.value
        if mode in (TEXT, RTL):
            return self.text.toPlainText()
        if mode == BINARY:
            data = bytes(self.hex.data)
            if isinstance(self.value, str):  # text viewed as bytes stays text while it is valid
                try:
                    return data.decode()
                except UnicodeDecodeError:
                    pass
            return data
        if mode in (JSON, XML):
            text = self.code.text()
            if mode == JSON and text.strip():
                json.loads(text)
            return text
        if mode == EVAL:
            return self.db.scalar(f"SELECT {self.expr.text()}")
        return self.value

    def apply(self) -> None:
        if not self.apply_to:
            return
        try:
            value = self.current_value()
        except ValueError as e:
            if not common.confirm(self, T("This is not valid JSON (%1). Save it anyway?", e)):
                return
            value = self.code.text()
        except Error as e:
            common.show_error(self, e)
            return
        self.apply_to(value)

    def set_null(self):
        if self.apply_to:
            self.apply_to(None)

    def import_(self):
        path = common.open_file(self, self.settings, T("Import..."))
        if path:
            self.load_file(path)

    def load_file(self, path):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            common.show_error(self, e)
            return
        try:
            value = data.decode() if b"\0" not in data else data
        except UnicodeDecodeError:
            value = data
        if self.apply_to:
            self.apply_to(value)

    def _raw(self) -> bytes:
        v = self.value
        return b"" if v is None else v if isinstance(v, bytes) else str(v).encode("utf-8", "surrogateescape")

    def _suffix(self) -> str:
        if isinstance(self.value, bytes):
            return "." + (QMimeDatabase().mimeTypeForData(QByteArray(self.value)).preferredSuffix() or "bin")
        return {JSON: ".json", XML: ".xml"}.get(self.mode.currentIndex(), ".txt")

    def export(self):
        path = common.save_file(self, self.settings, T("Export..."), "", "cell" + self._suffix())
        if path:
            try:
                with open(path, "wb") as f:
                    f.write(self._raw())
            except OSError as e:
                common.show_error(self, e)

    def save_reference(self):
        """Store the path of a file instead of its contents."""
        path = common.open_file(self, self.settings, T("Save file reference..."))
        if path and self.apply_to:
            self.apply_to(path)

    def open_external(self):
        """Edit the value in another program; saving there offers to take the change back."""
        fd, path = tempfile.mkstemp(suffix=self._suffix(), prefix="cell-")
        with os.fdopen(fd, "wb") as f:
            f.write(self._raw())
        self.external[path] = (self.apply_to, isinstance(self.value, bytes), self._raw())
        self.watcher.addPath(path)
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _external_changed(self, path):
        apply_to, binary, old = self.external.get(path, (None, False, b""))
        if not os.path.exists(path):
            return
        if path not in self.watcher.files():
            self.watcher.addPath(path)  # editors that replace the file drop the watch
        with open(path, "rb") as f:
            data = f.read()
        if apply_to and data != old and common.confirm(self, T("The external application changed the data. Apply it to the cell?")):
            self.external[path] = (apply_to, binary, data)
            apply_to(data if binary else data.decode("utf-8", "replace"))

    def cleanup(self):
        for path in self.external:
            if os.path.exists(path):
                os.remove(path)

    def open_link(self):
        v = self.value
        if isinstance(v, str) and v.strip():
            v = v.strip()
            url = QUrl.fromLocalFile(v) if os.path.exists(v) else QUrl(v)
            # Data can come from anywhere: only hand web, mail and existing files to the system.
            if url.scheme() in ("http", "https", "mailto") or (url.isLocalFile() and os.path.exists(v) and not os.access(v, os.X_OK) or os.path.isdir(v)):
                QDesktopServices.openUrl(url)
                return
        common.show_error(self, T("The cell does not contain a web address or the path of a document."))

    def print(self):
        from html import escape
        if self.mode.currentIndex() == IMAGE and self.image.pixmap() and not self.image.pixmap().isNull():
            buf = QBuffer()
            buf.open(QBuffer.OpenModeFlag.WriteOnly)
            self.image.pixmap().save(buf, "PNG")
            data = bytes(buf.data().toBase64()).decode()
            common.print_html(self, f'<img src="data:image/png;base64,{data}">')
        else:
            text = self.code.text() if self.mode.currentIndex() in (JSON, XML) else self._raw().decode("utf-8", "replace")
            common.print_html(self, f"<pre style='white-space: pre-wrap'>{escape(text)}</pre>")

    def reload_settings(self):
        for w in (self.code, self.expr, self.hex):
            w.reload_settings()
        self._wrap(self.settings["editor/word_wrap"])


