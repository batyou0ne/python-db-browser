"""The preferences dialog; every widget is bound to one settings key."""
from __future__ import annotations

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFontComboBox, QFormLayout, QGroupBox,
                             QHBoxLayout, QLabel, QLineEdit, QListWidget, QPlainTextEdit, QPushButton, QSpinBox,
                             QTabWidget, QVBoxLayout, QWidget)

from . import common
from .dialogs import ColorButton, buttons
from .editors import editor_colors
from .i18n import LANGUAGES, T
from .settings import DEFAULTS


class PreferencesDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.readers: dict[str, tuple] = {}     # key -> (read, write)
        self.setWindowTitle(T("Preferences"))
        self.resize(640, 620)
        box = QVBoxLayout(self)
        self.tabs = QTabWidget()
        box.addWidget(self.tabs)
        for title, build in ((T("General"), self._general), (T("Database"), self._database), (T("Data Browser"), self._browser),
                             ("SQL", self._sql), (T("Extensions"), self._extensions)):
            page = QWidget()
            build(QFormLayout(page))
            self.tabs.addTab(page, title)
        row = QHBoxLayout()
        for text, slot in ((T("Export Settings"), self.export), (T("Import Settings"), self.import_), (T("Restore Defaults"), self.restore)):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _, s=slot: s())
            row.addWidget(b)
        row.addStretch()
        box.addLayout(row)
        buttons(self, box, T("Save"))
        self.load()

    # ---- bound widgets ----
    def _check(self, form, key, text):
        w = QCheckBox()
        self.readers[key] = (w.isChecked, w.setChecked)
        form.addRow(text, w)

    def _spin(self, form, key, text, low, high, special=""):
        w = QSpinBox(minimum=low, maximum=high)
        w.setMinimumWidth(120)
        if special:
            w.setSpecialValueText(special)
        self.readers[key] = (w.value, w.setValue)
        form.addRow(text, w)

    def _choice(self, form, key, text, items):
        """*items*: labels for an int setting, or (label, value) pairs."""
        w = QComboBox()
        for i, it in enumerate(items):
            w.addItem(*(it if isinstance(it, tuple) else (it, i)))
        self.readers[key] = (w.currentData, lambda v: w.setCurrentIndex(max(w.findData(v), 0)))
        form.addRow(text, w)

    def _text(self, form, key, text, browse=False):
        w = QLineEdit()
        self.readers[key] = (w.text, w.setText)
        if browse:
            row = QHBoxLayout()
            b = QPushButton("...")
            b.clicked.connect(lambda: w.setText(QFileDialog.getExistingDirectory(self, text, w.text()) or w.text()))
            row.addWidget(w)
            row.addWidget(b)
            form.addRow(text, row)
        else:
            form.addRow(text, w)

    def _font(self, form, key, text):
        row, use, combo = QHBoxLayout(), QCheckBox(T("Custom")), QFontComboBox()
        use.toggled.connect(combo.setEnabled)
        combo.setEnabled(False)
        row.addWidget(use)
        row.addWidget(combo, 1)

        def write(v):
            use.setChecked(bool(v))
            if v:
                combo.setCurrentFont(QFont(v))
        self.readers[key] = (lambda: combo.currentFont().family() if use.isChecked() else "", write)
        form.addRow(text, row)

    # ---- pages ----
    def _general(self, f):
        self._choice(f, "general/location_mode", T("Default location"), [
            T("Remember last location"), T("Always use this location"), T("Remember last location for session only")])
        self._text(f, "general/location", "", browse=True)
        self._choice(f, "general/language", T("Language") + " *", [(T(n) if not c else n, c) for c, n in LANGUAGES.items()])
        self._choice(f, "general/theme", T("Application style"), [T("Green and white"), T("Follow the desktop style"), T("Dark style"), T("Light style")])
        self._spin(f, "general/font_size", T("Font size") + " *", 0, 40, T("Default"))
        self._spin(f, "general/max_recent", T("Max Recent Files"), 0, 50)
        self._choice(f, "general/toolbar_style", T("Toolbar style"), [
            T("Only display the icon"), T("Only display the text"), T("The text appears beside the icon"), T("The text appears under the icon")])
        self._check(f, "general/prompt_save_sql", T("Prompt to save SQL tabs in new project file"))
        self._text(f, "general/extensions", T("DB file extensions"))
        f.addRow(QLabel("* " + T("Takes effect after a restart.")))

    def _database(self, f):
        self._choice(f, "db/encoding", T("Database encoding"), [("UTF-8", "UTF-8"), ("UTF-16", "UTF-16")])
        self._check(f, "db/foreign_keys", T("Foreign keys"))
        self._check(f, "db/hide_linebreaks", T("Remove line breaks in schema view"))
        self._spin(f, "db/chunk", T("Prefetch block size"), 100, 1000000)
        self._choice(f, "db/default_type", T("Default field type"), [(t, t) for t in ("INTEGER", "TEXT", "BLOB", "REAL", "NUMERIC")])
        self._spin(f, "db/structure_font_size", T("Database structure font size"), 0, 40, T("Default"))
        self._check(f, "db/watch_readonly", T("When readonly, refresh on changed file"))
        self._check(f, "db/search_env", T("Search parent folders for .db4s.env SQLCipher passwords"))
        init = QPlainTextEdit()
        self.readers["db/init_sql"] = (init.toPlainText, init.setPlainText)
        f.addRow(T("SQL to execute after opening database"), init)

    def _browser(self, f):
        self._font(f, "browse/font", T("Font"))
        self._spin(f, "browse/font_size", T("Font size"), 0, 40, T("Default"))
        group = QGroupBox(T("Field display"))
        g = QFormLayout(group)
        for key, title, text in (("null", "NULL", True), ("blob", T("Binary"), True), ("text", T("Regular"), False), ("formatted", T("Formatted"), False)):
            row = QHBoxLayout()
            for part in ("fg", "bg"):
                b = ColorButton("")
                self.readers[f"browse/{key}_{part}"] = (lambda b=b: b.color, b.set)
                row.addWidget(QLabel(T("Text color") if part == "fg" else T("Background color")))
                row.addWidget(b)
            if text:
                e = QLineEdit(maximumWidth=100)
                self.readers[f"browse/{key}_text"] = (e.text, e.setText)
                row.addWidget(QLabel(T("Displayed text")))
                row.addWidget(e)
            row.addStretch()
            g.addRow(title, row)
        f.addRow(group)
        self._spin(f, "browse/symbol_limit", T("Symbol limit in cell"), 10, 1000000)
        self._spin(f, "browse/threshold", T("Threshold for calculation on selection"), 0, 10000000)
        self._check(f, "browse/show_images", T("Show images in cell"))
        self._check(f, "browse/word_wrap", T("Enable word wrap in cell"))
        self._spin(f, "browse/filter_delay", T("Filter delay time (ms)"), 0, 5000)
        self._text(f, "browse/filter_escape", T("Filter escape character"))

    def _sql(self, f):
        group = QGroupBox(T("Colours"))
        rows = QFormLayout(group)
        self.colors = {}
        line = None
        labels = {"keyword": T("Keyword"), "function": T("Function"), "table": T("Table"), "comment": T("Comment"),
                  "identifier": T("Identifier"), "string": T("String"), "number": T("Number"), "currentline": T("Current line"),
                  "background": T("Background"), "foreground": T("Foreground"), "selected_bg": T("Selection background"),
                  "selected_fg": T("Selection foreground"), "highlight": T("Highlight")}
        for i, (key, label) in enumerate(labels.items()):
            if i % 3 == 0:
                line = QHBoxLayout()
                rows.addRow(line)
            self.colors[key] = ColorButton("")
            line.addWidget(QLabel(label))
            line.addWidget(self.colors[key])

        def read():
            base = editor_colors(_NoColors(self.settings))
            return {k: b.color for k, b in self.colors.items() if b.color and b.color != base[k]}

        def write(v):
            for k, b in self.colors.items():
                b.set(v.get(k) or editor_colors(_NoColors(self.settings))[k])
        self.readers["sql/colors"] = (read, write)
        f.addRow(group)
        self._font(f, "sql/font", T("SQL editor font"))
        self._spin(f, "sql/font_size", T("SQL editor font size"), 6, 60)
        self._spin(f, "sql/results_font_size", T("SQL results font size"), 0, 60, T("Default"))
        self._spin(f, "sql/tab_size", T("Tab size"), 1, 16)
        self._check(f, "sql/use_tabs", T("Use tabs for indentation"))
        self._choice(f, "sql/wrap", T("Wrap lines"), [T("Never"), T("At word boundaries"), T("At character boundaries"), T("At whitespace boundaries")])
        self._choice(f, "sql/quotes", T("Quotes for identifiers"), ['"' + T("Double quotes") + '" - SQL', "`" + T("Grave accents") + "` - MySQL", "[" + T("Square brackets") + "] - SQL Server"])
        self._check(f, "sql/completion", T("Code completion"))
        self._check(f, "sql/upper_keywords", T("Keywords in UPPER CASE"))
        self._check(f, "sql/error_indicators", T("Error indicators"))
        self._check(f, "sql/horizontal", T("Horizontal tiling"))
        self._check(f, "sql/close_buttons", T("Close button on tabs"))

    def _extensions(self, f):
        f.addRow(QLabel(T("Select extensions to load for every database:")))
        w = QListWidget()
        self.readers["ext/list"] = (lambda: [w.item(i).text() for i in range(w.count())], lambda v: (w.clear(), w.addItems(v)))
        f.addRow(w)
        row = QHBoxLayout()
        add, rem = QPushButton(T("Add")), QPushButton(T("Remove"))
        add.clicked.connect(lambda: w.addItems(QFileDialog.getOpenFileNames(self, T("Load Extension..."), "", T("Extensions") + " (*.so *.dylib *.dll)")[0]))
        rem.clicked.connect(lambda: w.takeItem(w.currentRow()))
        row.addWidget(add)
        row.addWidget(rem)
        row.addStretch()
        f.addRow(row)
        self._check(f, "ext/extras", T("Extra string and statistics functions (median, stdev, reverse...)"))
        self._check(f, "ext/disable_regexp", T("Disable Regular Expression extension"))
        self._check(f, "ext/allow_sql", T("Allow loading extensions from SQL code"))

    # ---- values ----
    def load(self, source=None):
        for key, (_, write) in self.readers.items():
            write((source or self.settings)[key])

    def accept(self):
        for key, (read, _) in self.readers.items():
            if key != "general/location" or self.settings["general/location_mode"] == 1 or read() != self.settings[key]:
                self.settings[key] = read()
        self.settings.save()
        super().accept()

    def restore(self):
        self.load(DEFAULTS)

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, T("Export Settings"), "settings.json", "JSON (*.json)")
        if path:
            try:
                self.settings.save(path)
            except OSError as e:
                common.show_error(self, e)

    def import_(self):
        path, _ = QFileDialog.getOpenFileName(self, T("Import Settings"), "", "JSON (*.json)")
        if path:
            self.settings.load(path)
            self.load()


class _NoColors:
    """Settings seen without the user's colour overrides."""

    def __init__(self, settings):
        self.settings = settings

    def __getitem__(self, key):
        return {} if key == "sql/colors" else self.settings[key]
