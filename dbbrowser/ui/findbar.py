"""Find / replace bar shared by the data browser and the SQL editor."""
from __future__ import annotations

import re

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from .i18n import T


class FindBar(QWidget):
    find = pyqtSignal(bool)         # backwards?
    replace = pyqtSignal()
    replace_all = pyqtSignal()
    closed = pyqtSignal()

    def __init__(self, whole_text, parent=None):
        super().__init__(parent)
        self.text = QLineEdit(placeholderText=T("Find"))
        self.new_text = QLineEdit(placeholderText=T("Replace with"))
        self.case = QCheckBox(T("Case sensitive"))
        self.whole = QCheckBox(whole_text)
        self.regex = QCheckBox(T("Regular expression"))
        self.message = QLabel()
        prev, nxt = QPushButton(T("Previous")), QPushButton(T("Next"))
        self.rep, self.rep_all = QPushButton(T("Replace")), QPushButton(T("Replace all"))
        close = QPushButton(T("Close"))
        rows = QVBoxLayout(self)
        rows.setContentsMargins(6, 4, 6, 4)
        rows.setSpacing(4)
        top, self.bottom = QHBoxLayout(), QWidget()
        for w in (self.text, prev, nxt, self.case, self.whole, self.regex, self.message, close):
            top.addWidget(w, 1 if w is self.text else 0)
        bottom = QHBoxLayout(self.bottom)
        bottom.setContentsMargins(0, 0, 0, 0)
        for w in (self.new_text, self.rep, self.rep_all):
            bottom.addWidget(w, 1 if w is self.new_text else 0)
        rows.addLayout(top)
        rows.addWidget(self.bottom)
        for b in (prev, nxt, self.rep, self.rep_all, close):
            b.setAutoDefault(False)
        prev.clicked.connect(lambda: self.find.emit(True))
        nxt.clicked.connect(lambda: self.find.emit(False))
        self.text.returnPressed.connect(lambda: self.find.emit(False))
        self.rep.clicked.connect(lambda: self.replace.emit())
        self.rep_all.clicked.connect(lambda: self.replace_all.emit())
        close.clicked.connect(self.hide_bar)
        self.hide()

    def open(self, with_replace=False, text="") -> None:
        self.bottom.setVisible(with_replace)
        if text:
            self.text.setText(text)
        self.message.clear()
        self.show()
        self.text.setFocus()
        self.text.selectAll()

    def hide_bar(self) -> None:
        self.hide()
        self.closed.emit()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.hide_bar()
        else:
            super().keyPressEvent(e)

    def pattern(self, whole_cell=False) -> re.Pattern | None:
        """The compiled search, or None (with a message) if there is nothing valid to search."""
        self.message.clear()
        text = self.text.text()
        if not text:
            return None
        body = text if self.regex.isChecked() else re.escape(text)
        if self.whole.isChecked():
            body = rf"\A(?:{body})\Z" if whole_cell else rf"\b(?:{body})\b"
        try:
            return re.compile(body, 0 if self.case.isChecked() else re.I)
        except re.error as e:
            self.message.setText(str(e))
            return None

    def replacement(self):
        new = self.new_text.text()
        if self.regex.isChecked():
            return re.sub(r"\\(\d)", r"\\g<\1>", new)
        return lambda _m: new
