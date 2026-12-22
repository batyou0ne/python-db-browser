"""Text widgets: the SQL editor with completion, and a hex editor."""
from __future__ import annotations

import re

from PyQt6.Qsci import QsciLexerSQL, QsciScintilla
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QPainter
from PyQt6.QtWidgets import QAbstractScrollArea, QApplication

from ..core.sqltext import quote_id, split_statements, tokenize, unquote_id
from .common import dark_mode
from .settings import EDITOR_COLORS

KEYWORDS = """abort action add after all alter always analyze and as asc attach autoincrement before begin between by
cascade case cast check collate column commit conflict constraint create cross current current_date current_time
current_timestamp database default deferrable deferred delete desc detach distinct do drop each else end escape except
exclude exclusive exists explain fail filter first following for foreign from full generated glob group groups having if
ignore immediate in index indexed initially inner insert instead intersect into is isnull join key last left like limit
match materialized natural no not nothing notnull null nulls of offset on or order others outer over partition plan
pragma preceding primary query raise range recursive references regexp reindex release rename replace restrict returning
right rollback row rows savepoint select set strict table temp temporary then ties to transaction trigger unbounded
union unique update using vacuum values view virtual when where window with without""".split()
FUNCTIONS = """abs changes char coalesce concat concat_ws count cume_dist date datetime dense_rank first_value format
glob group_concat hex ifnull iif instr json json_array json_each json_extract json_group_array json_group_object
json_object json_tree json_type json_valid julianday lag last_insert_rowid last_value lead length lower ltrim max min
median nth_value ntile nullif octet_length percent_rank printf quote random randomblob rank replace round row_number
rtrim sign soundex sqlite_version stdev strftime substr substring sum time timediff total total_changes trim typeof
unhex unicode unixepoch upper variance zeroblob""".split()


def mono_font(settings) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    if settings["sql/font"]:
        font.setFamily(settings["sql/font"])
    font.setPointSize(settings["sql/font_size"])
    return font


def editor_colors(settings) -> dict:
    return EDITOR_COLORS["dark" if dark_mode() else "light"] | settings["sql/colors"]


class SqlLexer(QsciLexerSQL):
    def __init__(self, parent):
        super().__init__(parent)
        self.tables = ""

    def keywords(self, number):
        return {1: " ".join(KEYWORDS), 6: " ".join(FUNCTIONS), 7: self.tables}.get(number)


class CodeEditor(QsciScintilla):
    """Scintilla set up from the preferences; the base of the SQL and cell editors."""

    ERROR = 8
    FOUND = 9

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.setUtf8(True)
        self.setEolMode(QsciScintilla.EolMode.EolUnix)
        self.setBraceMatching(QsciScintilla.BraceMatch.SloppyBraceMatch)
        self.setAutoIndent(True)
        self.setCaretLineVisible(True)
        self.setMarginType(0, QsciScintilla.MarginType.NumberMargin)
        self.setMarginWidth(1, 0)
        self.setFrameShape(self.Shape.NoFrame)
        self.linesChanged.connect(self._resize_margin)
        self.indicatorDefine(QsciScintilla.IndicatorStyle.SquigglePixmapIndicator, self.ERROR)
        self.setIndicatorForegroundColor(QColor("#d13438"), self.ERROR)
        self.indicatorDefine(QsciScintilla.IndicatorStyle.StraightBoxIndicator, self.FOUND)
        self.reload_settings()

    def _resize_margin(self):
        self.setMarginWidth(0, "0" * (len(str(self.lines())) + 1))

    def use_lexer(self, lexer) -> None:
        self.setLexer(lexer)
        self.reload_settings()

    def reload_settings(self) -> None:
        s, colors, font = self.settings, editor_colors(self.settings), mono_font(self.settings)
        bg, fg = QColor(colors["background"]), QColor(colors["foreground"])
        self.setFont(font)
        self.setPaper(bg)
        self.setColor(fg)
        lexer = self.lexer()
        if lexer is not None:
            lexer.setDefaultFont(font)
            lexer.setDefaultPaper(bg)
            lexer.setDefaultColor(fg)
            lexer.setFont(font)
            lexer.setPaper(bg)
            self._color_lexer(lexer, colors, fg)
        self.setCaretForegroundColor(fg)
        self.setCaretLineBackgroundColor(QColor(colors["currentline"]))
        self.setSelectionBackgroundColor(QColor(colors["selected_bg"]))
        self.setSelectionForegroundColor(QColor(colors["selected_fg"]))
        self.setMatchedBraceBackgroundColor(QColor(colors["highlight"]))
        self.setMatchedBraceForegroundColor(fg)
        self.setUnmatchedBraceForegroundColor(QColor("#d13438"))
        self.setUnmatchedBraceBackgroundColor(bg)
        self.setIndicatorForegroundColor(QColor(colors["highlight"]), self.FOUND)
        self.setIndicatorForegroundColor(QColor("#d13438"), self.ERROR)
        self.setMarginsBackgroundColor(bg)
        self.setMarginsForegroundColor(QColor(colors["comment"]))
        self.setMarginsFont(font)
        self.setFoldMarginColors(bg, bg)
        self.setTabWidth(s["sql/tab_size"])
        self.setIndentationsUseTabs(s["sql/use_tabs"])
        self.setWrapMode(QsciScintilla.WrapMode(s["sql/wrap"]))
        self._resize_margin()

    def _color_lexer(self, lexer, colors, fg):
        """Map every style of a lexer to the palette by its description."""
        for style in range(128):
            name = lexer.description(style).lower()
            if not name:
                continue
            key = next((k for word, k in (
                ("comment", "comment"), ("number", "number"), ("property", "keyword"), ("tag", "keyword"),
                ("attribute", "identifier"), ("string", "string"), ("entity", "function"), ("keyword", "keyword"),
            ) if word in name), None)
            lexer.setColor(QColor(colors[key]) if key else fg, style)

    # ---- offsets: Python counts characters, Scintilla counts UTF-8 bytes ----
    def _to_bytes(self, offset: int) -> int:
        return len(self.text()[:offset].encode("utf-8", "surrogatepass"))

    def cursor_offset(self) -> int:
        pos = self.SendScintilla(self.SCI_GETCURRENTPOS)
        return len(self.text().encode("utf-8", "surrogatepass")[:pos].decode("utf-8", "ignore"))

    def mark(self, start: int, end: int, indicator: int) -> None:
        a, b = self._to_bytes(start), self._to_bytes(end)
        self.SendScintilla(self.SCI_SETINDICATORCURRENT, indicator)
        self.SendScintilla(self.SCI_INDICATORFILLRANGE, a, max(b - a, 1))

    def clear_marks(self, indicator: int) -> None:
        self.SendScintilla(self.SCI_SETINDICATORCURRENT, indicator)
        self.SendScintilla(self.SCI_INDICATORCLEARRANGE, 0, self.length())

    def select_range(self, start: int, end: int) -> None:
        a, b = self._to_bytes(start), self._to_bytes(end)
        self.SendScintilla(self.SCI_SETSEL, a, b)

    def replace_range(self, start: int, end: int, text: str) -> None:
        self.select_range(start, end)
        self.replaceSelectedText(text)


class SqlEditor(CodeEditor):
    def __init__(self, settings, parent=None, read_only=False):
        super().__init__(settings, parent)
        self._lexer = SqlLexer(self)
        self.schema: dict[str, list[str]] = {}
        self.use_lexer(self._lexer)
        self.setReadOnly(read_only)
        if not read_only:
            self.setFolding(QsciScintilla.FoldStyle.BoxedTreeFoldStyle, 2)
            self.setAcceptDrops(True)
            self.SendScintilla(self.SCI_AUTOCSETIGNORECASE, 1)
            self.SendScintilla(self.SCI_AUTOCSETORDER, 1)
            self.SendScintilla(self.SCI_AUTOCSETSEPARATOR, 10)
            self.SCN_CHARADDED.connect(self._char_added)

    def _color_lexer(self, lexer, colors, fg):
        L = QsciLexerSQL
        for style in range(128):
            if lexer.description(style):
                lexer.setColor(fg, style)
        for styles, key in (((L.Keyword,), "keyword"), ((L.KeywordSet6,), "function"), ((L.KeywordSet7,), "table"),
                            ((L.Comment, L.CommentLine, L.CommentDoc), "comment"),
                            ((L.SingleQuotedString,), "string"), ((L.Number,), "number"),
                            ((L.DoubleQuotedString, L.QuotedIdentifier), "identifier")):
            for style in styles:
                lexer.setColor(QColor(colors[key]), style)
        bold = mono_font(self.settings)
        bold.setBold(True)
        lexer.setFont(bold, L.Keyword)

    def set_schema(self, schema: dict[str, list[str]]) -> None:
        """Table and view names with their columns, for colours and completion."""
        self.schema = schema
        names = " ".join(n.lower() for n in schema if re.fullmatch(r"\w+", n))
        if names != self._lexer.tables:
            self._lexer.tables = names
            self.setLexer(self._lexer)
            self.reload_settings()

    # ---- completion ----
    def completions(self) -> tuple[str, list[str]]:
        """The word before the cursor and what could complete it."""
        text, pos = self.text(), self.cursor_offset()
        before = text[:pos]
        toks = tokenize(before)
        if toks and toks[-1].kind in ("string",) and not toks[-1].text.endswith("'"):
            return "", []
        if re.search(r"--[^\n]*\Z", before):
            return "", []
        m = re.search(r"(?:(\w+|\"[^\"]+\")\.)?(\w*)\Z", before)
        owner, word = m.group(1), m.group(2)
        lookup = {t.lower(): cols for t, cols in self.schema.items()}
        if owner:
            stmt = next((s.text for s in split_statements(text) if s.start <= pos <= s.end), text)
            name = self._aliases(stmt).get(unquote_id(owner).lower(), unquote_id(owner).lower())
            pool = lookup.get(name, [])
        else:
            if len(word) < 2:
                return word, []
            upper = self.settings["sql/upper_keywords"] or word.isupper()
            pool = [k.upper() if upper else k for k in KEYWORDS + FUNCTIONS]
            pool += list(self.schema) + [c for cols in self.schema.values() for c in cols]
        found = {p.lower(): p for p in pool if p.lower().startswith(word.lower()) and p.lower() != word.lower()}
        plain = [p if re.fullmatch(r"\w+", p) else quote_id(p) for p in found.values()]
        return word, sorted(plain, key=str.lower)

    def _aliases(self, stmt: str) -> dict[str, str]:
        toks, out = tokenize(stmt), {}
        tables = {t.lower() for t in self.schema}
        for i, t in enumerate(toks):
            name = unquote_id(t.text).lower()
            if t.kind in ("word", "quoted") and name in tables:
                j = i + 1
                if j < len(toks) and toks[j].upper == "AS":
                    j += 1
                if j < len(toks) and toks[j].kind in ("word", "quoted") and toks[j].text.lower() not in KEYWORDS:
                    out[unquote_id(toks[j].text).lower()] = name
        return out

    def _char_added(self, code: int) -> None:
        if self.settings["sql/completion"] and (chr(code).isalnum() or chr(code) in "_."):
            self.show_completions()

    def show_completions(self) -> None:
        word, items = self.completions()
        if items:
            self.SendScintilla(self.SCI_AUTOCSHOW, len(word.encode()), "\n".join(items[:500]).encode())
        elif self.SendScintilla(self.SCI_AUTOCACTIVE):
            self.SendScintilla(self.SCI_AUTOCCANCEL)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Space and e.modifiers() == Qt.KeyboardModifier.ControlModifier:
            self.show_completions()
            return
        super().keyPressEvent(e)

    # ---- editing ----
    def toggle_comment(self) -> None:
        first, _, last, col = self.getSelection() if self.hasSelectedText() else (self.getCursorPosition()[0], 0) * 2
        if last > first and col == 0:
            last -= 1
        lines = [self.text(i) for i in range(first, last + 1)]
        remove = all(ln.lstrip().startswith("--") for ln in lines if ln.strip())
        self.beginUndoAction()
        for i, ln in enumerate(lines, first):
            if remove:
                at = ln.find("--")
                if at >= 0:
                    self.setSelection(i, at, i, at + (3 if ln[at + 2:at + 3] == " " else 2))
                    self.removeSelectedText()
            elif ln.strip():
                self.insertAt("-- ", i, 0)
        self.endUndoAction()
        self.setSelection(first, 0, last, self.lineLength(last))

    def dropEvent(self, e):
        # Dropping names from the schema tree must never remove them there.
        e.setDropAction(Qt.DropAction.CopyAction)
        super().dropEvent(e)


class HexEditor(QAbstractScrollArea):
    """Hexadecimal and ASCII view; typing hex digits or characters edits the bytes."""

    changed = pyqtSignal()
    PER_LINE = 16

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.data = bytearray()
        self.read_only = False
        self.cursor = 0         # nibble index
        self.anchor = None      # byte index of the other selection end
        self.ascii_side = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.reload_settings()

    def reload_settings(self):
        self.setFont(mono_font(self.settings))
        fm = QFontMetricsF(self.font())
        self.cw, self.ch = fm.horizontalAdvance("0"), fm.height() + 2
        self.asc = fm.ascent() + 1
        self._layout()

    def set_data(self, data: bytes) -> None:
        self.data = bytearray(data)
        self.cursor, self.anchor = 0, None
        self._layout()

    def _layout(self):
        rows = len(self.data) // self.PER_LINE + 1
        page = max(int(self.viewport().height() / self.ch), 1)
        self.verticalScrollBar().setRange(0, max(rows - page, 0))
        self.verticalScrollBar().setPageStep(page)
        width = int(self._ascii_x(self.PER_LINE) + self.cw)
        self.horizontalScrollBar().setRange(0, max(width - self.viewport().width(), 0))
        self.horizontalScrollBar().setPageStep(self.viewport().width())
        self.viewport().update()

    def resizeEvent(self, e):
        self._layout()

    def _hex_x(self, col):
        return (10 + col * 3 + (col >= 8)) * self.cw

    def _ascii_x(self, col):
        return (10 + self.PER_LINE * 3 + 2 + col) * self.cw

    def selection(self) -> tuple[int, int]:
        here = self.cursor // 2
        if self.anchor is None:
            return here, here
        return min(here, self.anchor), max(here, self.anchor)

    def paintEvent(self, e):
        p = QPainter(self.viewport())
        p.setFont(self.font())
        p.translate(-self.horizontalScrollBar().value(), 0)
        pal = self.palette()
        top = self.verticalScrollBar().value()
        a, b = self.selection()
        for line in range(int(self.viewport().height() / self.ch) + 1):
            start = (top + line) * self.PER_LINE
            if start > len(self.data):
                break
            y = line * self.ch
            p.setPen(pal.placeholderText().color())
            p.drawText(int(self.cw * 0.5), int(y + self.asc), f"{start:08x}")
            for col in range(self.PER_LINE):
                i = start + col
                if a <= i <= b and (self.anchor is not None or i == a) and i <= len(self.data):
                    p.fillRect(int(self._hex_x(col)), int(y), int(self.cw * 2), int(self.ch), pal.highlight())
                    p.fillRect(int(self._ascii_x(col)), int(y), int(self.cw), int(self.ch), pal.highlight())
                    p.setPen(pal.highlightedText().color())
                else:
                    p.setPen(pal.text().color())
                if i < len(self.data):
                    v = self.data[i]
                    p.drawText(int(self._hex_x(col)), int(y + self.asc), f"{v:02x}")
                    p.drawText(int(self._ascii_x(col)), int(y + self.asc), chr(v) if 32 <= v < 127 else ".")

    def _hit(self, pos):
        x = pos.x() + self.horizontalScrollBar().value()
        row = self.verticalScrollBar().value() + int(pos.y() / self.ch)
        self.ascii_side = x >= self._ascii_x(0) - self.cw
        if self.ascii_side:
            col = int((x - self._ascii_x(0)) / self.cw)
        else:
            col = next((c for c in reversed(range(self.PER_LINE)) if x >= self._hex_x(c)), 0)
        return min(max(row * self.PER_LINE + min(max(col, 0), self.PER_LINE - 1), 0), len(self.data))

    def mousePressEvent(self, e):
        self.cursor, self.anchor = self._hit(e.position()) * 2, None
        self.viewport().update()

    def mouseMoveEvent(self, e):
        if self.anchor is None:
            self.anchor = self.cursor // 2
        self.cursor = self._hit(e.position()) * 2
        self.viewport().update()

    def copy_hex_ascii(self):
        a, b = self.selection() if self.anchor is not None else (0, len(self.data) - 1)
        lines = []
        for i in range(a, b + 1, self.PER_LINE):
            part = self.data[i:min(i + self.PER_LINE, b + 1)]
            lines.append(f"{i:08x}  {part.hex(' '):<47}  {''.join(chr(c) if 32 <= c < 127 else '.' for c in part)}")
        QApplication.clipboard().setText("\n".join(lines))

    def keyPressEvent(self, e):
        k, K, mod = e.key(), Qt.Key, e.modifiers()
        moves = {K.Key_Left: -2, K.Key_Right: 2, K.Key_Up: -32, K.Key_Down: 32,
                 K.Key_PageUp: -32 * self.verticalScrollBar().pageStep(), K.Key_PageDown: 32 * self.verticalScrollBar().pageStep(),
                 K.Key_Home: -(self.cursor % 32), K.Key_End: 30 - self.cursor % 32}
        if mod & Qt.KeyboardModifier.ControlModifier:
            if k == K.Key_A:
                self.anchor, self.cursor = 0, max(len(self.data) - 1, 0) * 2
            elif k == K.Key_C:
                a, b = self.selection()
                QApplication.clipboard().setText(self.data[a:b + 1].hex(" "))
            else:
                return super().keyPressEvent(e)
        elif k in moves:
            if mod & Qt.KeyboardModifier.ShiftModifier:
                self.anchor = self.cursor // 2 if self.anchor is None else self.anchor
            else:
                self.anchor = None
            self.cursor = min(max((self.cursor + moves[k]) // 2 * 2, 0), len(self.data) * 2)
        elif self.read_only:
            return super().keyPressEvent(e)
        elif k in (K.Key_Backspace, K.Key_Delete):
            a, b = self.selection()
            if self.anchor is None and k == K.Key_Backspace:
                a = b = a - 1
            if a >= 0:
                del self.data[a:b + 1]
                self.cursor, self.anchor = a * 2, None
                self.changed.emit()
        elif e.text() and e.text().isprintable():
            i = self.cursor // 2
            if self.ascii_side:
                self.data[i:i + 1] = e.text().encode()
                self.cursor = (i + len(e.text().encode())) * 2
            elif e.text().lower() in "0123456789abcdef":
                if i == len(self.data):
                    self.data.append(0)
                v, digit = self.data[i], int(e.text(), 16)
                self.data[i] = (v & 0x0F) | digit << 4 if self.cursor % 2 == 0 else (v & 0xF0) | digit
                self.cursor += 1
            else:
                return
            self.anchor = None
            self.changed.emit()
        else:
            return super().keyPressEvent(e)
        self._layout()
        row, bar = self.cursor // 2 // self.PER_LINE, self.verticalScrollBar()
        if row < bar.value():
            bar.setValue(row)
        elif row >= bar.value() + bar.pageStep():
            bar.setValue(row - bar.pageStep() + 1)
