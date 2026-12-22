"""Table models over query results, loading rows in chunks as they are needed."""
from __future__ import annotations

from collections import OrderedDict

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage

from ..core.database import Error
from ..core.query import filter_to_sql
from ..core.sqltext import quote_id

MAX_CHUNKS = 40
R = Qt.ItemDataRole
ALIGN = {"left": Qt.AlignmentFlag.AlignLeft, "right": Qt.AlignmentFlag.AlignRight,
         "center": Qt.AlignmentFlag.AlignHCenter, "justify": Qt.AlignmentFlag.AlignJustify}


class RowsModel(QAbstractTableModel):
    """Read-only rows; either all in memory or fetched page by page."""

    failed = pyqtSignal(str)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.headers: list[str] = []
        self.total = 0
        self.fetch = None           # (limit, offset) -> rows
        self.chunk = settings["db/chunk"]
        self.cache: OrderedDict[int, list] = OrderedDict()

    def set_rows(self, headers, rows, total=None, fetch=None, chunk=None) -> None:
        self.beginResetModel()
        self.headers = list(headers)
        self.fetch = fetch
        self.chunk = chunk or max(len(rows), 1)
        self.total = len(rows) if total is None else total
        self.cache = OrderedDict({0: list(rows)})
        self.endResetModel()

    def raw_row(self, row: int):
        """The full fetched tuple, or None if it cannot be read any more."""
        n, i = divmod(row, self.chunk)
        rows = self.cache.get(n)
        if rows is None:
            if not self.fetch:
                return None
            try:
                rows = list(self.fetch(self.chunk, n * self.chunk))
            except Error as e:
                rows = []
                self.failed.emit(str(e))
            self.cache[n] = rows
            if len(self.cache) > MAX_CHUNKS:
                self.cache.popitem(last=False)
        else:
            self.cache.move_to_end(n)
        return rows[i] if i < len(rows) else None

    def row_values(self, row: int):
        return self.raw_row(row) or ()

    def value(self, row: int, col: int):
        values = self.row_values(row)
        return values[col] if col < len(values) else None

    def rows(self, start=0, stop=None):
        for i in range(start, self.total if stop is None else min(stop, self.total)):
            yield self.row_values(i)

    # ---- Qt interface ----
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.total

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=R.DisplayRole):
        if role == R.DisplayRole:
            if orientation == Qt.Orientation.Vertical:
                return str(section + 1)
            return self.headers[section] if section < len(self.headers) else None
        return None

    def cell_format(self, row, col, value) -> dict:
        return {}

    def data(self, index, role=R.DisplayRole):
        if not index.isValid():
            return None
        if role not in (R.DisplayRole, R.EditRole, R.ForegroundRole, R.BackgroundRole, R.TextAlignmentRole,
                        R.FontRole, R.DecorationRole, R.ToolTipRole):
            return None
        s, value = self.settings, self.value(index.row(), index.column())
        if role == R.DisplayRole:
            if value is None:
                return s["browse/null_text"]
            if isinstance(value, bytes):
                return "" if self._image(value) else s["browse/blob_text"]
            text, limit = self.text(value), s["browse/symbol_limit"]
            if not s["browse/word_wrap"]:
                text = text.replace("\r\n", "\n").replace("\n", " ⏎ ")
            return text[:limit] + "…" if len(text) > limit else text
        if role == R.EditRole:
            return "" if value is None else value.decode("utf-8", "replace") if isinstance(value, bytes) else self.text(value)
        if role == R.ToolTipRole:
            return self.text(value)[:1000] if isinstance(value, str) and len(value) > 40 else None
        if role == R.DecorationRole:
            return self._image(value) if isinstance(value, bytes) else None
        fmt = self.cell_format(index.row(), index.column(), value)
        kind = "null" if value is None else "blob" if isinstance(value, bytes) else self.text_kind(index.column())
        if role == R.ForegroundRole:
            color = fmt.get("fg") or s[f"browse/{kind}_fg"]
            return QColor(color) if color else None
        if role == R.BackgroundRole:
            color = fmt.get("bg") or s[f"browse/{kind}_bg"]
            return QColor(color) if color else None
        if role == R.TextAlignmentRole:
            side = fmt.get("align") or ("right" if isinstance(value, (int, float)) else "left")
            return ALIGN[side] | Qt.AlignmentFlag.AlignVCenter
        font = QFont()
        if self.settings["browse/font"]:
            font.setFamily(s["browse/font"])
        if self.settings["browse/font_size"]:
            font.setPointSize(s["browse/font_size"])
        font.setBold(bool(fmt.get("bold")))
        font.setUnderline(bool(fmt.get("underline")))
        font.setItalic(bool(fmt.get("italic")) or value is None or isinstance(value, bytes))
        return font

    def text_kind(self, col) -> str:
        return "text"

    @staticmethod
    def text(value) -> str:
        # Undecodable bytes are kept as surrogates internally; show them as �.
        return str(value).encode("utf-8", "replace").decode() if isinstance(value, str) and not value.isprintable() \
            else str(value)

    def _image(self, value):
        if not self.settings["browse/show_images"]:
            return None
        image = QImage.fromData(value)
        return None if image.isNull() else image.scaledToHeight(min(image.height(), 64))


class BrowseModel(RowsModel):
    """An editable table or view. The first len(keys) values of a row identify it."""

    edited = pyqtSignal()

    def __init__(self, db, settings, parent=None):
        super().__init__(settings, parent)
        self.db = db
        self.obj = None
        self.query = None
        self.keys: list[str] = []
        self.editable = False
        self.show_key = False       # expose the rowid as a leading column
        self.readonly_columns: set[str] = set()
        self.encoding = None
        self.rules: dict[str, list] = {}
        self.cell_rules: dict[str, dict] = {}
        self._matches: dict = {}

    def load(self, obj, query, editable, show_key, readonly_columns, encoding, rules, cell_rules) -> None:
        with self.db.text_encoding(encoding):
            total = self.db.scalar(query.count())
            chunk = self.settings["db/chunk"]
            first = self.db.query(query.select(chunk))
        self.obj, self.query, self.keys = obj, query, list(query.keys)
        self.editable, self.show_key, self.encoding = editable, show_key and bool(query.keys), encoding
        self.readonly_columns, self.rules, self.cell_rules = readonly_columns, rules, cell_rules
        self._matches.clear()

        def fetch(limit, offset):
            with self.db.text_encoding(encoding):
                return self.db.query(query.select(limit, offset))
        headers = (self.keys if self.show_key else []) + query.columns
        self.set_rows(headers, first, total, fetch, chunk)

    def row_values(self, row):
        r = self.raw_row(row)
        return () if r is None else r if self.show_key else r[len(self.keys):]

    def key(self, row) -> tuple:
        r = self.raw_row(row)
        return tuple(r[:len(self.keys)]) if r else ()

    def is_writable(self, col: int) -> bool:
        return self.editable and bool(self.keys) and self.headers[col] not in self.readonly_columns

    def flags(self, index):
        f = super().flags(index)
        if index.isValid() and self.is_writable(index.column()):
            f |= Qt.ItemFlag.ItemIsEditable
        return f

    def text_kind(self, col):
        return "formatted" if self.query and self.headers[col] in self.query.formats else "text"

    def stored_value(self, row, col):
        """The value in the table, bypassing display formats."""
        name = self.headers[col]
        if self.query and name in self.query.formats and self.key(row):
            with self.db.text_encoding(self.encoding):
                return self.db.scalar(f"SELECT {quote_id(name)} FROM {self.query.table} WHERE "
                                      f"{self.db._where(self.keys)}", self.key(row))
        return self.value(row, col)

    def data(self, index, role=R.DisplayRole):
        if role == R.EditRole and index.isValid() and self.query and self.headers[index.column()] in self.query.formats:
            v = self.stored_value(index.row(), index.column())
            return "" if v is None else self.text(v)
        return super().data(index, role)

    def cell_format(self, row, col, value):
        name = self.headers[col]
        cells = self.cell_rules.get(name)
        if cells:
            fmt = cells.get(repr(self.key(row)))
            if fmt:
                return fmt
        for rule in self.rules.get(name, ()):
            if not rule["filter"] or self._match(rule["filter"], value):
                return rule
        return {}

    def _match(self, text, value) -> bool:
        cache_key = (text, type(value), value)
        if cache_key not in self._matches:
            if len(self._matches) > 50000:
                self._matches.clear()
            clause = filter_to_sql(text, "v", self.settings["browse/filter_escape"])
            try:
                hit = bool(clause) and bool(self.db.conn.execute(
                    f"SELECT {clause} FROM (SELECT ? AS v)", (value,)).fetchone()[0])
            except Error:
                hit = False
            self._matches[cache_key] = hit
        return self._matches[cache_key]

    def encode(self, value):
        """Text of a table with a special encoding is written back in that encoding."""
        if isinstance(value, str) and self.encoding and self.encoding.lower().replace("-", "") != "utf8":
            return value.encode(self.encoding)
        return value

    def write(self, row: int, col: int, value) -> None:
        """Store a value; raises on failure."""
        if not self.is_writable(col):
            raise PermissionError("This column cannot be edited")
        name, key = self.headers[col], self.key(row)
        original, value = value, self.encode(value)
        if value is not original:  # re-encoded text: store its raw bytes as TEXT
            with self.db.change():
                self.db.execute(f"UPDATE {self.obj.full_name} SET {quote_id(name)} = CAST(? AS TEXT) "
                                f"WHERE {self.db._where(self.keys)}", (value, *key))
        else:
            self.db.update_cell(self.obj, self.keys, key, name, value)
        if name in self.keys or (self.keys[0] in ("_rowid_", "rowid", "oid") and self._is_rowid_alias(name)):
            self.cache.clear()
        else:
            n, i = divmod(row, self.chunk)
            with self.db.text_encoding(self.encoding):
                cols = self.query.select().removesuffix(self.query.where() + self.query.order())
                fresh = self.db.execute(f"{cols} WHERE {self.db._where(self.keys)}", key).fetchone()
            if fresh and n in self.cache:
                self.cache[n][i] = fresh

    def _is_rowid_alias(self, name) -> bool:
        return any(c.name == name and c.pk and c.type.upper() == "INTEGER"
                   for c in self.db.columns(self.obj.schema, self.obj.name))

    def setData(self, index, value, role=R.EditRole):
        if role != R.EditRole or not index.isValid():
            return False
        if value == self.data(index, R.EditRole):  # closing an editor unchanged must not turn NULL into ''
            return False
        try:
            self.write(index.row(), index.column(), value)
        except (Error, PermissionError, UnicodeError) as e:
            self.failed.emit(str(e))
            return False
        self.dataChanged.emit(self.index(index.row(), 0), self.index(index.row(), self.columnCount() - 1))
        self.edited.emit()
        return True
