"""Shared helpers: icons, dialogs, actions, printing."""
from __future__ import annotations

import html

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QAction, QColor, QGuiApplication, QIcon, QKeySequence, QPainter, QPalette, QPixmap, QTextDocument
from PyQt6.QtPrintSupport import QPrinter, QPrintPreviewDialog
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from . import theme
from .i18n import T

# 24x24 stroke paths
_ICONS = {
    "db-new": "M4 6c0-4 14-4 14 0s-14 4-14 0v12c0 2 4 3 7 3M18 6v5M4 12c0 2 4 3 7 3M18 14v7M14.5 17.5h7",
    "db-open": "M3 19V5h6l2 3h9v3M3 19l3-8h16l-3 8z",
    "db-close": "M4 6c0-4 14-4 14 0s-14 4-14 0v12c0 2 4 3 7 3M18 6v5M15 15l6 6M21 15l-6 6",
    "save": "M4 4h13l3 3v13H4zM8 4v5h8V4M8 20v-6h8v6",
    "revert": "M4 4v6h6M4 10a8 8 0 1 1 1 7",
    "undo": "M9 5L4 10l5 5M4 10h10a6 6 0 0 1 0 11h-3",
    "attach": "M8 12l6-6a3.5 3.5 0 0 1 5 5l-9 9a5 5 0 0 1-7-7l8-8",
    "project": "M4 4h7v7H4zM13 13h7v7h-7zM13 4h7v7h-7zM4 13h7v7H4z",
    "table": "M3 5h18v14H3zM3 10h18M9 5v14",
    "table-add": "M21 11V5H3v14h9M3 10h18M9 5v14M18 14v7M14.5 17.5h7",
    "table-edit": "M21 9V5H3v14h7M3 10h9M9 5v14M13 20l1-3 6-6 2 2-6 6z",
    "table-del": "M21 11V5H3v14h9M3 10h18M9 5v14M15 15l6 6M21 15l-6 6",
    "index": "M4 6h10M4 12h7M4 18h4M17 4v16M14 17l3 3 3-3",
    "view": "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6",
    "trigger": "M13 2L5 14h6l-1 8 8-12h-6z",
    "column": "M9 4h6v16H9zM9 9h6M9 14h6",
    "key": "M14 10a4 4 0 1 0-4 4l1 0 9-9M16 9l3 3",
    "folder": "M3 19V5h6l2 3h10v11z",
    "refresh": "M20 5v5h-5M20 10a8 8 0 1 0 0 5",
    "filter-clear": "M3 5h16l-6 7v7l-4-2v-5zM16 16l5 5M21 16l-5 5",
    "sort-clear": "M7 4v16M4 17l3 3 3-3M12 6h8M12 11h5M15 16l5 5M20 16l-5 5",
    "export": "M4 14v6h16v-6M12 15V3M7 8l5-5 5 5",
    "print": "M7 8V3h10v5M7 17H3V8h18v9h-4M7 14h10v7H7z",
    "row-add": "M3 5h18v6H3zM12 14v7M8.5 17.5h7",
    "row-del": "M3 5h18v6H3zM9 15l6 6M15 15l-6 6",
    "find": "M10 4a6 6 0 1 0 0 12 6 6 0 0 0 0-12M15 15l6 6",
    "format": "M5 20L12 4l7 16M8 14h8",
    "tab-new": "M5 3h9l5 5v13H5zM12 10v7M8.5 13.5h7",
    "sql-open": "M3 19V5h6l2 3h10v11zM8 13h8",
    "run": "M7 4l12 8-12 8z",
    "run-line": "M5 4l9 8-9 8zM18 4v16",
    "stop": "M6 6h12v12H6z",
    "comment": "M9 4L6 20M15 4l-3 16",
    "null": "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16M6 18L18 6",
    "import": "M4 14v6h16v-6M12 3v12M7 10l5 5 5-5",
    "bold": "M7 4h6a4 4 0 0 1 0 8H7zM7 12h7a4 4 0 0 1 0 8H7z",
    "italic": "M10 4h8M6 20h8M14 4l-4 16",
    "underline": "M7 4v7a5 5 0 0 0 10 0V4M5 21h14",
    "left": "M4 5h16M4 10h10M4 15h16M4 20h10",
    "center": "M4 5h16M7 10h10M4 15h16M7 20h10",
    "right": "M4 5h16M10 10h10M4 15h16M10 20h10",
    "justify": "M4 5h16M4 10h16M4 15h16M4 20h16",
    "fg": "M6 16L12 3l6 13M8 11h8M4 21h16",
    "bg": "M5 11l7-7 7 7-7 7zM12 4L9 1M20 15s2 3 0 4-2-1 0-4",
    "rules": "M4 6h4v4H4zM4 14h4v4H4zM12 8h8M12 16h8",
    "up": "M12 20V5M6 11l6-6 6 6",
    "down": "M12 4v15M6 13l6 6 6-6",
    "top": "M12 21V8M6 14l6-6 6 6M5 3h14",
    "bottom": "M12 3v13M6 10l6 6 6-6M5 21h14",
    "add": "M12 4v16M4 12h16",
    "remove": "M4 12h16",
    "lock": "M5 11h14v10H5zM8 11V7a4 4 0 0 1 8 0v4",
}


def icon(name: str) -> QIcon:
    path = _ICONS[name]
    result = QIcon()
    palette = QGuiApplication.palette()
    for mode, role in ((QIcon.Mode.Normal, QPalette.ColorGroup.Active), (QIcon.Mode.Disabled, QPalette.ColorGroup.Disabled)):
        color = palette.color(role, QPalette.ColorRole.WindowText)
        if mode == QIcon.Mode.Normal and theme.icon_color():
            color = QColor(theme.icon_color())
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{path}" fill="none" '
               f'stroke="{color.name()}" stroke-opacity="{color.alphaF():.2f}" stroke-width="1.7" '
               f'stroke-linecap="round" stroke-linejoin="round"/></svg>')
        renderer = QSvgRenderer(QByteArray(svg.encode()))
        for size in (16, 24, 32, 48):
            pix = QPixmap(size, size)
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            renderer.render(p, QRectF(0, 0, size, size))
            p.end()
            result.addPixmap(pix, mode)
    return result


def action(parent, text, slot=None, shortcut=None, icon_name=None, checkable=False, tip=None) -> QAction:
    a = QAction(text, parent)
    if icon_name:
        a.setIcon(icon(icon_name))
        a.setProperty("icon_name", icon_name)
    if shortcut:
        keys = shortcut if isinstance(shortcut, (list, tuple)) else [shortcut]
        a.setShortcuts([QKeySequence(k) for k in keys])
    a.setCheckable(checkable)
    if slot:
        if checkable:
            a.toggled.connect(slot)
        else:
            a.triggered.connect(lambda *_: slot())
    if tip:
        a.setStatusTip(tip)
        a.setWhatsThis(tip)
    a.setMenuRole(QAction.MenuRole.NoRole)
    return a


# ---- message boxes (tests replace these) ---------------------------------------------
def show_error(parent, message, title=None) -> None:
    QMessageBox.critical(parent, title or T("Error"), str(message))


def show_info(parent, message, title=None) -> None:
    QMessageBox.information(parent, title or "DB Browser", str(message))


def confirm(parent, message, yes=None) -> bool:
    box = QMessageBox(QMessageBox.Icon.Question, "DB Browser", message, parent=parent)
    ok = box.addButton(yes or T("Yes"), QMessageBox.ButtonRole.AcceptRole)
    box.setDefaultButton(ok)
    box.addButton(T("Cancel"), QMessageBox.ButtonRole.RejectRole)
    box.exec()
    return box.clickedButton() is ok


def ask_save(parent, message) -> str:
    """Returns 'save', 'discard' or 'cancel'."""
    box = QMessageBox(QMessageBox.Icon.Warning, "DB Browser", message, parent=parent)
    save = box.addButton(T("Save"), QMessageBox.ButtonRole.AcceptRole)
    discard = box.addButton(T("Don't Save"), QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(T("Cancel"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(save)
    box.setEscapeButton(cancel)
    box.exec()
    clicked = box.clickedButton()
    return "save" if clicked is save else "discard" if clicked is discard else "cancel"


def open_file(parent, settings, title, filters="", many=False):
    if many:
        names, _ = QFileDialog.getOpenFileNames(parent, title, settings.start_dir(), filters)
    else:
        name, _ = QFileDialog.getOpenFileName(parent, title, settings.start_dir(), filters)
        names = [name] if name else []
    if names:
        settings.used_dir(names[0])
    return names if many else (names[0] if names else "")


def save_file(parent, settings, title, filters="", name="") -> str:
    path, _ = QFileDialog.getSaveFileName(parent, title, f"{settings.start_dir()}/{name}", filters)
    if path:
        settings.used_dir(path)
    return path


def dark_mode() -> bool:
    return QGuiApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128


def html_table(headers, rows) -> str:
    head = "".join(f"<th>{html.escape(str(h))}</th>" for h in headers)
    body = "".join("<tr>" + "".join(
        f"<td>{'' if v is None else 'BLOB' if isinstance(v, bytes) else html.escape(str(v))}</td>" for v in r)
        + "</tr>" for r in rows)
    return f'<meta charset="utf-8"><table border="1" cellspacing="0" cellpadding="3"><tr>{head}</tr>{body}</table>'


def print_html(parent, markup: str) -> None:
    printer = QPrinter()
    dialog = QPrintPreviewDialog(printer, parent)
    doc = QTextDocument()
    doc.setHtml(markup)
    dialog.paintRequested.connect(doc.print)
    dialog.exec()


class busy:
    """Wait cursor for the duration of a with block."""

    def __enter__(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

    def __exit__(self, *exc):
        QApplication.restoreOverrideCursor()
