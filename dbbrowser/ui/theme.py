"""Application looks: the green and off-white theme, or the desktop's own style."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication

GREEN, SYSTEM, DARK, LIGHT = range(4)  # values of the general/theme preference

DEEP, MID, SOFT, PALE = "#1d5a49", "#2f7d63", "#cfe4da", "#e4efe9"
PAPER, OFF_WHITE, INK, MUTED, LINE = "#fdfefc", "#f4f8f4", "#17332a", "#8ba398", "#c3d6cc"

SHEET = f"""
QToolBar {{ background: {OFF_WHITE}; border: none; border-bottom: 1px solid {LINE}; spacing: 3px; padding: 2px; }}
QToolBar::separator {{ background: {LINE}; width: 1px; margin: 5px 4px; }}
QToolBar QToolButton {{ border: 1px solid transparent; border-radius: 5px; padding: 3px; }}
QToolBar QToolButton:hover {{ background: {PALE}; border-color: {LINE}; }}
QToolBar QToolButton:pressed, QToolBar QToolButton:checked {{ background: {SOFT}; border-color: {MID}; }}
QToolBar QToolButton[popupMode="1"] {{ padding-right: 15px; }}
QToolBar QToolButton::menu-button {{ border: none; width: 13px; }}
QToolBarExtension {{ min-width: 14px; }}
QTabBar::tab {{ background: {PALE}; color: {DEEP}; padding: 6px 14px; margin-right: 2px;
    border-top-left-radius: 5px; border-top-right-radius: 5px; }}
QTabBar::tab:hover:!selected {{ background: {SOFT}; }}
QTabBar::tab:selected {{ background: {DEEP}; color: #ffffff; }}
QTabBar::tab:disabled {{ color: {MUTED}; }}
QHeaderView::section {{ background: {PALE}; color: {DEEP}; border: none; padding: 4px 6px;
    border-right: 1px solid {LINE}; border-bottom: 1px solid {LINE}; }}
QHeaderView::section:checked {{ background: {SOFT}; font-weight: bold; }}
QDockWidget::title {{ background: {PALE}; padding: 5px; text-align: center; }}
QStatusBar {{ background: {PALE}; }}
"""


def _palette() -> QPalette:
    pal, role = QPalette(), QPalette.ColorRole
    for r, c in ((role.Window, OFF_WHITE), (role.WindowText, INK), (role.Base, PAPER), (role.AlternateBase, OFF_WHITE),
                 (role.Text, INK), (role.Button, PALE), (role.ButtonText, INK), (role.BrightText, "#ffffff"),
                 (role.Highlight, MID), (role.HighlightedText, "#ffffff"), (role.ToolTipBase, PAPER), (role.ToolTipText, INK),
                 (role.PlaceholderText, MUTED), (role.Link, MID), (role.LinkVisited, DEEP), (role.Light, "#ffffff"),
                 (role.Midlight, OFF_WHITE), (role.Mid, LINE), (role.Dark, MUTED), (role.Shadow, "#5e776c"), (role.Accent, MID)):
        pal.setColor(r, QColor(c))
    for r in (role.WindowText, role.Text, role.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, r, QColor(MUTED))
    pal.setColor(QPalette.ColorGroup.Disabled, role.Highlight, QColor(LINE))
    return pal


def apply(choice: int) -> bool:
    """Switch the whole application. Returns False when nothing had to change."""
    app = QApplication.instance()
    choice = choice if choice in (GREEN, SYSTEM, DARK, LIGHT) else GREEN
    before = app.property("theme")
    if before == choice:
        return False
    if app.property("native_style") is None:
        app.setProperty("native_style", app.style().name())
    app.setProperty("theme", choice)
    app.styleHints().setColorScheme({DARK: Qt.ColorScheme.Dark, SYSTEM: Qt.ColorScheme.Unknown}.get(choice, Qt.ColorScheme.Light))
    if choice == GREEN:
        app.setStyle("Fusion")  # native styles ignore most palette colours
        app.setPalette(_palette())
        app.setStyleSheet(SHEET)
    elif before == GREEN:
        app.setStyleSheet("")
        app.setStyle(app.property("native_style"))
        app.setPalette(QPalette())
    return True


def icon_color() -> str | None:
    """Colour of enabled icons, or None to follow the text colour."""
    return DEEP if QApplication.instance().property("theme") == GREEN else None
