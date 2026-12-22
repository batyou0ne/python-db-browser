"""Database connection with explicit save/revert/undo semantics.

All edits happen inside a stack of savepoints. Nothing reaches the file until
save() releases the outermost one; undo() rolls back the innermost.
"""
from __future__ import annotations

import datetime
import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

try:
    from sqlcipher3 import dbapi2 as driver
    HAS_CIPHER = True
except ImportError:  # plain SQLite still works, only encryption is unavailable
    import sqlite3 as driver
    HAS_CIPHER = False

from . import functions
from .schema import Index, Table, parse_index, parse_table
from .sqltext import qualify_create, quote_id, quote_value

Error = driver.Error


class NotADatabase(Exception):
    """The file is encrypted (or not a database at all)."""


class NeedsCommit(Exception):
    """The operation cannot run while there are unsaved changes."""


@dataclass
class CipherSettings:
    key: str = ""
    raw_key: bool = False
    page_size: int = 4096
    kdf_iterations: int = 256000
    hmac: str = "SHA512"
    kdf: str = "SHA512"
    plaintext_header: int = 0

    def key_sql(self) -> str:
        if self.raw_key:
            digits = self.key[2:] if self.key.lower().startswith("0x") else self.key
            if len(digits) not in (64, 96) or any(c not in "0123456789abcdefABCDEF" for c in digits):
                raise ValueError("A raw key must be 64 or 96 hexadecimal digits")
            return f"\"x'{digits}'\""
        return quote_value(self.key)

    def pragmas(self) -> list[tuple[str, str]]:
        return [
            ("cipher_page_size", str(self.page_size)),
            ("kdf_iter", str(self.kdf_iterations)),
            ("cipher_hmac_algorithm", f"HMAC_{self.hmac}"),
            ("cipher_kdf_algorithm", f"PBKDF2_HMAC_{self.kdf}"),
            ("cipher_plaintext_header_size", str(self.plaintext_header)),
        ]


SQLCIPHER3 = dict(page_size=1024, kdf_iterations=64000, hmac="SHA1", kdf="SHA1", plaintext_header=0)
SQLCIPHER4 = dict(page_size=4096, kdf_iterations=256000, hmac="SHA512", kdf="SHA512", plaintext_header=0)


@dataclass
class SchemaObject:
    schema: str
    type: str
    name: str
    table: str
    sql: str

    @property
    def is_virtual(self) -> bool:
        return self.type == "table" and self.sql.lstrip()[:14].upper() == "CREATE VIRTUAL"

    @property
    def full_name(self) -> str:
        return f"{quote_id(self.schema)}.{quote_id(self.name)}"


@dataclass
class Column:
    name: str
    type: str
    notnull: bool
    default: str | None
    pk: int
    hidden: int = 0  # 1 hidden (virtual table), 2 virtual generated, 3 stored generated

    @property
    def generated(self) -> bool:
        return self.hidden in (2, 3)


@dataclass
class OpenOptions:
    foreign_keys: bool = True
    regexp: bool = True
    extras: bool = True
    allow_load_extension: bool = False
    extensions: list[str] = field(default_factory=list)
    init_sql: str = ""


class Database:
    def __init__(self, options: OpenOptions | None = None):
        self.options = options or OpenOptions()
        self.conn = None
        self.path = ""
        self.readonly = False
        self.cipher: CipherSettings | None = None
        self.encoding = "utf-8"
        self.log_listeners: list = []
        self._savepoints: list[str] = []
        self._counter = 0
        self._fk_restore = False
        self._in_change = False

    # ---- opening and closing -------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self.conn is not None

    @property
    def is_memory(self) -> bool:
        return self.path == ":memory:"

    def open(self, path: str, readonly=False, cipher: CipherSettings | None = None) -> None:
        """Open or create a database; the current one stays open if this fails."""
        if path == ":memory:":
            conn = driver.connect(path, isolation_level=None, check_same_thread=False)
        else:
            path = os.path.abspath(path)
            mode = "ro" if readonly else "rwc"
            conn = driver.connect(f"file:{quote(path)}?mode={mode}", uri=True,
                                  isolation_level=None, check_same_thread=False)
        try:
            if cipher:
                if not HAS_CIPHER:
                    raise NotADatabase("SQLCipher support is not installed")
                conn.execute(f"PRAGMA key = {cipher.key_sql()}")
                for name, value in cipher.pragmas():
                    conn.execute(f"PRAGMA {name} = {value}")
            try:
                conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            except driver.DatabaseError as e:
                if "not a database" in str(e):
                    raise NotADatabase(str(e)) from None
                raise
            conn.text_factory = self._decode
            functions.register(conn, self.options.regexp, self.options.extras)
            conn.execute(f"PRAGMA foreign_keys = {int(self.options.foreign_keys)}")
            for ext in self.options.extensions:
                self._load_extension(conn, ext)
            if hasattr(conn, "enable_load_extension"):
                conn.enable_load_extension(self.options.allow_load_extension)
            if self.options.init_sql.strip():
                conn.executescript(self.options.init_sql)
        except BaseException:
            conn.close()
            raise
        self.close()
        self.conn, self.path, self.readonly, self.cipher = conn, path, readonly, cipher
        self._log(f"-- Opened {path}", "app")

    def close(self) -> None:
        """Close without saving; callers ask the user about unsaved changes first."""
        if self.conn:
            self.conn.close()
        self.conn = None
        self.path = ""
        self.cipher = None
        self._savepoints.clear()
        self._fk_restore = False

    def _decode(self, raw: bytes) -> str:
        # surrogateescape lets undecodable bytes survive a round trip through exports.
        try:
            return raw.decode(self.encoding)
        except UnicodeDecodeError:
            return raw.decode("utf-8", "surrogateescape")

    @contextmanager
    def text_encoding(self, encoding: str | None):
        previous, self.encoding = self.encoding, encoding or "utf-8"
        try:
            yield
        finally:
            self.encoding = previous

    # ---- running SQL ---------------------------------------------------------
    def _log(self, sql: str, source: str) -> None:
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        for listener in self.log_listeners:
            listener(stamp, sql, source)

    def execute(self, sql: str, params=(), source="app"):
        if not self.conn:
            raise driver.ProgrammingError("No database is open")
        self._log(sql, source)
        try:
            return self.conn.execute(sql, params)
        except driver.OperationalError as e:
            prefix = "no such collation sequence: "
            if str(e).startswith(prefix):
                name = str(e)[len(prefix):]
                self.conn.create_collation(name, lambda a, b: (a > b) - (a < b))
                self._log(f"-- Unknown collation {name}: using plain comparison", "error")
                return self.conn.execute(sql, params)
            self._log(f"-- {e}\n{sql}", "error")
            raise
        except driver.Error as e:
            self._log(f"-- {e}\n{sql}", "error")
            raise

    def query(self, sql: str, params=()) -> list[tuple]:
        return self.execute(sql, params).fetchall()

    def scalar(self, sql: str, params=()):
        row = self.execute(sql, params).fetchone()
        return row[0] if row else None

    def interrupt(self) -> None:
        if self.conn:
            self.conn.interrupt()

    # ---- transactions --------------------------------------------------------
    @property
    def dirty(self) -> bool:
        return bool(self.conn and self.conn.in_transaction)

    @property
    def can_undo(self) -> bool:
        return bool(self._savepoints)

    def begin_change(self) -> None:
        """Open an undo step, unless the user controls the transaction by hand."""
        if self.readonly:
            raise driver.OperationalError("attempt to write a readonly database")
        self.sync_transaction_state()
        if self.conn.in_transaction and not self._savepoints:
            return
        self._counter += 1
        name = f"RESTOREPOINT{self._counter}"
        self.execute(f"SAVEPOINT {name}")
        self._savepoints.append(name)

    def sync_transaction_state(self) -> None:
        """A COMMIT/ROLLBACK typed by the user, or an automatic rollback, ends our savepoints."""
        if self._savepoints and not self.conn.in_transaction:
            self._savepoints.clear()
            self._restore_fk()

    @contextmanager
    def change(self):
        """Run an edit atomically: it becomes one undo step, or leaves no trace.

        Edits nested in another change belong to the outer step.
        """
        if self._in_change:
            yield
            return
        own_savepoint = not (self.conn.in_transaction and not self._savepoints)
        self.begin_change()
        self._in_change = True
        try:
            yield
        except BaseException:
            if own_savepoint:
                self.undo()
            raise
        finally:
            self._in_change = False

    def undo(self) -> None:
        self.sync_transaction_state()
        if self._savepoints:
            name = self._savepoints.pop()
            self.execute(f"ROLLBACK TO {name}")
            self.execute(f"RELEASE {name}")
            if not self._savepoints:
                self._restore_fk()

    def save(self) -> None:
        if self.dirty:
            self.execute("COMMIT")
        self._savepoints.clear()
        self._restore_fk()

    def revert(self) -> None:
        if self.dirty:
            self.execute("ROLLBACK")
        self._savepoints.clear()
        self._restore_fk()

    def _restore_fk(self) -> None:
        if self._fk_restore:
            self._fk_restore = False
            self.execute("PRAGMA foreign_keys = 1")

    def suspend_foreign_keys(self) -> None:
        """Turn enforcement off until the next save/revert (a no-op inside a transaction)."""
        if self.scalar("PRAGMA foreign_keys"):
            if self.dirty:
                raise NeedsCommit
            self.execute("PRAGMA foreign_keys = 0")
            self._fk_restore = True

    # ---- schema --------------------------------------------------------------
    def schemas(self) -> list[tuple[str, str]]:
        return [(r[1], r[2]) for r in self.query("PRAGMA database_list")]

    def objects(self, include_internal=True) -> list[SchemaObject]:
        out = []
        names = [s for s, _ in self.schemas()]
        for schema in names + ([] if "temp" in names else ["temp"]):
            for type_, name, table, sql in self.query(
                f"SELECT type, name, tbl_name, sql FROM {quote_id(schema)}.sqlite_master ORDER BY name COLLATE NOCASE"
            ):
                if include_internal or not name.startswith("sqlite_"):
                    out.append(SchemaObject(schema, type_, name, table, sql or ""))
        return out

    def find(self, schema: str, name: str) -> SchemaObject | None:
        return next((o for o in self.objects() if o.schema == schema and o.name.lower() == name.lower()), None)

    def tables(self, views=False) -> list[SchemaObject]:
        kinds = ("table", "view") if views else ("table",)
        return [o for o in self.objects(False) if o.type in kinds]

    def columns(self, schema: str, name: str) -> list[Column]:
        rows = self.query(f"PRAGMA {quote_id(schema)}.table_xinfo({quote_id(name)})")
        return [Column(r[1], r[2] or "", bool(r[3]), r[4], r[5], r[6]) for r in rows]

    def key_columns(self, obj: SchemaObject) -> list[str]:
        """Columns that identify a row: a rowid alias, or the key of a WITHOUT ROWID table."""
        if obj.type != "table":
            return []
        cols = self.columns(obj.schema, obj.name)
        taken = {c.name.lower() for c in cols}
        for alias in ("_rowid_", "rowid", "oid"):
            if alias not in taken:
                try:
                    self.conn.execute(f"SELECT {alias} FROM {obj.full_name} LIMIT 0")
                    return [alias]
                except driver.Error:
                    break
        return [c.name for c in sorted(cols, key=lambda c: c.pk) if c.pk]

    def row_count(self, obj: SchemaObject) -> int:
        return self.scalar(f"SELECT count(*) FROM {obj.full_name}")

    def pragma(self, name: str):
        return self.scalar(f"PRAGMA {name}")

    def set_pragma(self, name: str, value) -> None:
        self.execute(f"PRAGMA {name} = {value}")

    # ---- schema changes ------------------------------------------------------
    def create_table(self, table: Table, schema="main") -> None:
        with self.change():
            self.execute(table.to_sql(schema))

    def create_index(self, index: Index, schema="main", replace: str | None = None) -> None:
        with self.change():
            if replace:
                self.execute(f"DROP INDEX {quote_id(schema)}.{quote_id(replace)}")
            self.execute(index.to_sql(schema))

    def drop(self, obj: SchemaObject) -> None:
        with self.change():
            self.execute(f"DROP {obj.type.upper()} {obj.full_name}")

    def alter_table(self, schema: str, old_name: str, new: Table,
                    renames: dict[str, str] | None = None, new_schema: str | None = None) -> list[str]:
        """Bring a table to the definition *new*, keeping its data.

        *renames* maps old to new column names. Returns the SQL of indexes and
        triggers that no longer fit the table and had to be dropped.
        """
        target = new_schema or schema
        obj = self.find(schema, old_name)
        current = parse_table(obj.sql)
        renames = {o: n for o, n in (renames or {}).items() if o != n}
        preview = current.copy()
        # Two steps, so that swapping the names of two columns works.
        for i, old in enumerate(renames):
            preview.rename_field(old, f"__tmp_{i}__")
        for i, name in enumerate(renames.values()):
            preview.rename_field(f"__tmp_{i}__", name)
        preview.name = new.name
        if preview.to_sql() == new.to_sql() and not renames and new.name == old_name and target == schema:
            return []
        rebuild = preview.to_sql() != new.to_sql() or target != schema
        if rebuild:
            self.suspend_foreign_keys()
        full = f"{quote_id(schema)}.{quote_id(old_name)}"
        with self.change():
            for i, old in enumerate(renames):
                self.execute(f"ALTER TABLE {full} RENAME COLUMN {quote_id(old)} TO {quote_id(f'__tmp_{i}__')}")
            for i, name in enumerate(renames.values()):
                self.execute(f"ALTER TABLE {full} RENAME COLUMN {quote_id(f'__tmp_{i}__')} TO {quote_id(name)}")
            if new.name != old_name:
                self.execute(f"ALTER TABLE {full} RENAME TO {quote_id(new.name)}")
            return self._rebuild(schema, new, target) if rebuild else []

    def _rebuild(self, schema: str, new: Table, target: str) -> list[str]:
        old = f"{quote_id(schema)}.{quote_id(new.name)}"
        old_columns = self.columns(schema, new.name)
        old_names = {c.name.lower() for c in old_columns}
        old_obj = self.find(schema, new.name)
        attached = [o for o in self.objects() if o.schema == schema and o.sql
                    and o.type in ("index", "trigger") and o.table.lower() == new.name.lower()]
        seq = None
        if self.find(schema, "sqlite_sequence"):
            seq = self.scalar(f"SELECT seq FROM {quote_id(schema)}.sqlite_sequence WHERE name = ?", (new.name,))
        tmp = "__rebuild_" + new.name
        self.execute(new.to_sql(target, tmp))
        # Rename rules must not touch views and triggers that mention the table.
        legacy = self.scalar("PRAGMA legacy_alter_table")
        self.execute("PRAGMA legacy_alter_table = 1")
        try:
            cols = [quote_id(f.name) for f in new.fields if f.name.lower() in old_names and not f.generated]
            pk = new.pk_columns()
            alias = len(pk) == 1 and any(f.name == pk[0] and f.type.upper() == "INTEGER" for f in new.fields)
            key = self.key_columns(old_obj)
            if key and key[0] in ("_rowid_", "rowid", "oid") and key[0] not in old_names \
                    and not new.without_rowid and not alias and key[0] not in {f.name.lower() for f in new.fields}:
                cols.insert(0, key[0])
            if cols:
                names = ", ".join(cols)
                self.execute(f"INSERT INTO {quote_id(target)}.{quote_id(tmp)} ({names}) SELECT {names} FROM {old}")
            self.execute(f"DROP TABLE {old}")
            self.execute(f"ALTER TABLE {quote_id(target)}.{quote_id(tmp)} RENAME TO {quote_id(new.name)}")
        finally:
            self.execute(f"PRAGMA legacy_alter_table = {int(legacy or 0)}")
        if seq is not None and new.primary_key and new.primary_key.autoincrement:
            table = f"{quote_id(target)}.sqlite_sequence"
            self.execute(f"DELETE FROM {table} WHERE name = ?", (new.name,))
            self.execute(f"INSERT INTO {table}(name, seq) VALUES (?, ?)", (new.name, seq))
        dropped = []
        for o in attached:
            try:
                self.execute(qualify_create(o.sql, target))
                if o.type == "index":
                    # A quoted name that is not a column any more becomes a string literal.
                    names = {f.name.lower() for f in new.fields}
                    if any(not c.is_expr and c.name.lower() not in names for c in parse_index(o.sql).columns):
                        self.execute(f"DROP INDEX {quote_id(target)}.{quote_id(o.name)}")
                        dropped.append(o.sql)
            except driver.Error:
                dropped.append(o.sql)
        return dropped

    # ---- row edits -----------------------------------------------------------
    @staticmethod
    def _where(keys: list[str]) -> str:
        return " AND ".join(f"{quote_id(k)} IS ?" for k in keys)

    def update_cell(self, obj: SchemaObject, keys: list[str], key: tuple, column: str, value) -> None:
        with self.change():
            cur = self.execute(f"UPDATE {obj.full_name} SET {quote_id(column)} = ? WHERE {self._where(keys)}",
                               (value, *key))
            if obj.type == "table" and cur.rowcount != 1:
                raise driver.IntegrityError(f"{cur.rowcount} rows would be changed instead of 1")

    def delete_rows(self, obj: SchemaObject, keys: list[str], rows: list[tuple]) -> None:
        with self.change():
            for key in rows:
                self.execute(f"DELETE FROM {obj.full_name} WHERE {self._where(keys)}", key)

    def insert_row(self, obj: SchemaObject, values: dict | None = None):
        """Insert a row; without values, required columns get a neutral filler."""
        if values is None:
            values = {}
            for c in self.columns(obj.schema, obj.name):
                is_rowid = c.pk and c.type.upper() == "INTEGER" and self._has_rowid(obj)
                if c.notnull and c.default is None and not c.generated and not is_rowid:
                    numeric = any(k in c.type.upper() for k in ("INT", "REAL", "NUM", "FLOA", "DOUB", "DEC"))
                    if c.pk and numeric:
                        top = self.scalar(f"SELECT max({quote_id(c.name)}) FROM {obj.full_name}")
                        values[c.name] = (top or 0) + 1
                    else:
                        values[c.name] = 0 if numeric else ""
        with self.change():
            if values:
                names = ", ".join(map(quote_id, values))
                marks = ", ".join("?" * len(values))
                cur = self.execute(f"INSERT INTO {obj.full_name} ({names}) VALUES ({marks})", tuple(values.values()))
            else:
                cur = self.execute(f"INSERT INTO {obj.full_name} DEFAULT VALUES")
            return cur.lastrowid

    def _has_rowid(self, obj) -> bool:
        return self.key_columns(obj)[:1] in (["_rowid_"], ["rowid"], ["oid"])

    def duplicate_row(self, obj: SchemaObject, keys: list[str], key: tuple):
        cols = [c for c in self.columns(obj.schema, obj.name) if not c.pk and not c.generated]
        if not cols:
            return self.insert_row(obj)
        names = ", ".join(quote_id(c.name) for c in cols)
        with self.change():
            return self.execute(f"INSERT INTO {obj.full_name} ({names}) SELECT {names} FROM {obj.full_name} "
                                f"WHERE {self._where(keys)}", key).lastrowid

    # ---- maintenance ---------------------------------------------------------
    def attach(self, path: str, name: str, cipher: CipherSettings | None = None) -> None:
        if self.dirty:
            raise NeedsCommit
        key = f" KEY {cipher.key_sql()}" if cipher else ""
        if HAS_CIPHER and not cipher:
            key = " KEY ''"  # do not try the main database's key on a plain file
        try:
            self.execute(f"ATTACH DATABASE ? AS {quote_id(name)}{key}", (path,))
            self.scalar(f"SELECT count(*) FROM {quote_id(name)}.sqlite_master")
        except driver.DatabaseError as e:
            if name in [s for s, _ in self.schemas()]:
                self.detach(name)
            if "not a database" in str(e):
                raise NotADatabase(str(e)) from None
            raise

    def detach(self, name: str) -> None:
        if self.dirty:
            raise NeedsCommit
        self.execute(f"DETACH DATABASE {quote_id(name)}")

    def vacuum(self, schemas=("main",)) -> None:
        if self.dirty:
            raise NeedsCommit
        for s in schemas:
            self.execute(f"VACUUM {quote_id(s)}")

    def save_as(self, path: str) -> None:
        """Write a compacted copy to *path*, replacing any file there only on success."""
        if self.dirty:
            raise NeedsCommit
        in_use = [p for _, p in self.schemas() if p]
        if os.path.realpath(path) in map(os.path.realpath, in_use):
            raise ValueError("The target file is one of the open databases")
        tmp = Path(f"{path}.tmp{os.getpid()}")
        try:
            self.execute("VACUUM INTO ?", (str(tmp),))
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def set_encryption(self, new: CipherSettings | None) -> None:
        """Encrypt, re-key or decrypt the file through a temporary copy."""
        if self.dirty:
            raise NeedsCommit
        if self.is_memory:
            raise ValueError("In-memory databases cannot be encrypted")
        path, tmp = self.path, f"{self.path}.enctmp{os.getpid()}"
        version = self.pragma("user_version")
        try:
            self.execute(f"ATTACH DATABASE ? AS enc KEY {new.key_sql() if new else quote_value('')}", (tmp,))
            try:
                if new:
                    for name, value in new.pragmas():
                        self.execute(f"PRAGMA enc.{name} = {value}")
                self.execute("SELECT sqlcipher_export('enc')")
                self.execute(f"PRAGMA enc.user_version = {version}")
            finally:
                self.execute("DETACH DATABASE enc")
            check = Database(self.options)  # never replace the original with an unreadable file
            check.open(tmp, True, new)
            ok = check.scalar("PRAGMA quick_check")
            check.close()
            if ok != "ok":
                raise driver.DatabaseError(f"Encrypted copy failed verification: {ok}")
            if str(self.pragma("journal_mode")).lower() == "wal":
                self.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                self.execute("PRAGMA journal_mode = DELETE")
            self.close()
            os.replace(tmp, path)
        finally:
            for leftover in (tmp, tmp + "-journal"):
                if os.path.exists(leftover):
                    os.remove(leftover)
        self.open(path, False, new)

    def _load_extension(self, conn, path: str) -> None:
        if not hasattr(conn, "enable_load_extension"):
            raise driver.OperationalError("This Python build cannot load SQLite extensions")
        conn.enable_load_extension(True)
        try:
            conn.load_extension(path)
        finally:
            conn.enable_load_extension(self.options.allow_load_extension)

    def load_extension(self, path: str) -> None:
        self._load_extension(self.conn, path)
