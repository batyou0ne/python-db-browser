"""Import and export: CSV, JSON and SQL dumps."""
from __future__ import annotations

import base64
import csv
import io
import json
import re
from dataclasses import dataclass

from .database import Database, SchemaObject, driver
from .schema import Field, Table, parse_table
from .sqltext import quote_id, quote_value, split_statements

csv.field_size_limit(2**31 - 1)


# ---- CSV import ---------------------------------------------------------------
@dataclass
class CsvOptions:
    delimiter: str = ","
    quote: str = '"'
    encoding: str = "utf-8"
    header: bool = True
    trim: bool = False
    ignore_defaults: bool = False       # empty value -> '' instead of the column default
    fail_on_missing: bool = False
    detect_types: bool = True
    local_numbers: bool = False         # 1.234,5
    quoted_as_text: bool = False
    clean_names: bool = False
    conflict: str = ""                  # "", IGNORE, REPLACE


class Quoted(str):
    """A field that was quoted in the file."""


def _parse_marking_quotes(text: str, delimiter: str, quote: str):
    row, buf, quoted, inside = [], [], False, False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if inside:
            if c == quote:
                if text[i + 1:i + 2] == quote:
                    buf.append(quote)
                    i += 1
                else:
                    inside = False
            else:
                buf.append(c)
        elif quote and c == quote and not buf:
            inside = quoted = True
        elif c == delimiter or c in "\r\n":
            row.append(Quoted("".join(buf)) if quoted else "".join(buf))
            buf, quoted = [], False
            if c != delimiter:
                if c == "\r" and text[i + 1:i + 2] == "\n":
                    i += 1
                yield row
                row = []
        else:
            buf.append(c)
        i += 1
    if buf or quoted or row:
        row.append(Quoted("".join(buf)) if quoted else "".join(buf))
        yield row


def read_csv(source, opts: CsvOptions, limit: int | None = None):
    """Yield rows from a path, or from an io.StringIO."""
    f = source if hasattr(source, "read") else open(source, encoding=opts.encoding, newline="")
    try:
        if f.read(1) != "\ufeff":
            f.seek(0)
        if opts.quoted_as_text:
            rows = _parse_marking_quotes(f.read(), opts.delimiter, opts.quote)
        else:
            kw = {"quotechar": opts.quote} if opts.quote else {"quoting": csv.QUOTE_NONE}
            rows = csv.reader(f, delimiter=opts.delimiter, **kw)
        for i, row in enumerate(r for r in rows if r):
            if limit is not None and i >= limit:
                return
            yield [type(v)(v.strip()) for v in row] if opts.trim else row
    finally:
        if f is not source:
            f.close()


def guess_dialect(sample: str) -> tuple[str, str]:
    lines = [ln for ln in sample.splitlines()[:20] if ln]
    best, score = ",", 0
    for d in ",;\t|":
        counts = [ln.count(d) for ln in lines]
        s = min(counts) if counts else 0
        if s > score:
            best, score = d, s
    return best, "'" if sample.count("'") > sample.count('"') * 2 and f"'{best}'" in sample else '"'


def _number(text: str, local: bool):
    if local:
        text = text.replace(".", "").replace(",", ".")
    if re.fullmatch(r"[+-]?\d+", text):
        # Codes such as 007 are text, and larger numbers do not fit SQLite integers.
        digits = text.lstrip("+-")
        if text[0] == "+" or (len(digits) > 1 and digits[0] == "0") or abs(int(text)) >= 2**63:
            return None
        return int(text)
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+(?=[eE]))([eE][+-]?\d+)?", text):
        return float(text)
    return None


def column_names(first: list[str], opts: CsvOptions) -> list[str]:
    names, seen = [], set()
    for i, raw in enumerate(first):
        name = raw.strip() if opts.header else ""
        if opts.clean_names:
            name = re.sub(r"\W", "_", name)
        name = base = name or f"field{i + 1}"
        n = 2
        while name.lower() in seen:
            name, n = f"{base}_{n}", n + 1
        seen.add(name.lower())
        names.append(name)
    return names


def import_csv(db: Database, source, table: str, opts: CsvOptions, schema="main", progress=None) -> int:
    """Import into *table*, creating it when missing. Returns the number of rows read."""
    if hasattr(source, "read"):
        source.seek(0)
    text = source.getvalue() if hasattr(source, "getvalue") else None

    def rows():
        return read_csv(io.StringIO(text) if text is not None else source, opts)

    it = rows()
    first = next(it, None)
    if first is None:
        return 0
    width = len(first)
    kinds: list[set] = [set() for _ in range(width)]
    body = it if opts.header else rows()
    for row in body:
        width = max(width, len(row))
        while len(kinds) < width:
            kinds.append(set())
        if opts.detect_types:
            for k, v in zip(kinds, row):
                if v != "" and str not in k:
                    k.add(str if isinstance(v, Quoted) else type(_number(v, opts.local_numbers))
                          if _number(v, opts.local_numbers) is not None else str)
    names = column_names(first + [""] * (width - len(first)), opts)

    obj = db.find(schema, table)
    with db.change():
        if obj is None:
            def sql_type(k):
                if not opts.detect_types:
                    return ""
                return "TEXT" if str in k or not k else "REAL" if float in k else "INTEGER"
            db.execute(Table(table, [Field(n, sql_type(k)) for n, k in zip(names, kinds)]).to_sql(schema))
            targets, defaults = names, [None] * width
            notnull = [False] * width
        else:
            cols = [c for c in db.columns(schema, table) if not c.generated]
            if width > len(cols):
                raise ValueError(f"The file has {width} columns but table {table} has only {len(cols)}")
            by_name = {c.name.lower(): c for c in cols}
            if opts.header and all(n.lower() in by_name for n in names):
                cols = [by_name[n.lower()] for n in names]
            cols = cols[:width]
            targets = [c.name for c in cols]
            defaults = [db.scalar(f"SELECT {c.default}") if c.default is not None else None for c in cols]
            notnull = [c.notnull or bool(c.pk) for c in cols]
        verb = f"INSERT OR {opts.conflict}" if opts.conflict else "INSERT"
        sql = (f"{verb} INTO {quote_id(schema)}.{quote_id(table)} ({', '.join(map(quote_id, targets))}) "
               f"VALUES ({', '.join('?' * width)})")
        # A new typed column holding text must keep text; a numeric one gets real numbers.
        keep_text = [str in k for k in kinds] if obj is None else [False] * width
        db._log(sql, "app")
        count = 0

        def convert(row):
            out = []
            for i in range(width):
                v = row[i] if i < len(row) else ""
                if v == "" and not isinstance(v, Quoted):
                    if opts.ignore_defaults:
                        out.append("" if obj is not None else None)
                    elif defaults[i] is None and notnull[i] and opts.fail_on_missing:
                        raise ValueError(f"Row {count + 1}: missing value for column {targets[i]}")
                    else:
                        out.append(defaults[i])
                elif isinstance(v, Quoted):
                    out.append(str(v))
                elif opts.detect_types and not keep_text[i] and (num := _number(v, opts.local_numbers)) is not None:
                    out.append(num if opts.local_numbers or obj is None else v)
                else:
                    out.append(v)
            return out

        it = rows()
        if opts.header:
            next(it)
        for row in it:
            db.conn.execute(sql, convert(row))
            count += 1
            if progress and count % 2000 == 0 and not progress(count):
                raise InterruptedError("Import cancelled")
    return count


# ---- CSV and JSON export --------------------------------------------------------
def rows_to_csv(out, headers, rows, header=True, delimiter=",", quote='"', newline="\n") -> int:
    n = 0
    kw = {"quotechar": quote} if quote else {"quoting": csv.QUOTE_NONE, "escapechar": "\\"}
    w = csv.writer(out, delimiter=delimiter, lineterminator=newline, **kw)
    if header:
        w.writerow(headers)
    for row in rows:
        w.writerow([base64.b64encode(v).decode() if isinstance(v, bytes) else v for v in row])
        n += 1
    return n


def rows_to_json(out, headers, rows, pretty=True) -> int:
    def value(v):
        if isinstance(v, bytes):
            return base64.b64encode(v).decode()
        if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
            return None
        return v
    n = 0
    out.write("[")
    for row in rows:
        obj = {h: value(v) for h, v in zip(headers, row)}
        text = json.dumps(obj, ensure_ascii=False, indent=4 if pretty else None)
        if pretty:
            text = "\n" + "\n".join("    " + ln for ln in text.splitlines())
        out.write(("," if n else "") + text)
        n += 1
    out.write("\n]" if pretty and n else "]")
    return n


def open_export(path: str):
    return open(path, "w", encoding="utf-8", errors="surrogateescape", newline="")


# ---- SQL dump ---------------------------------------------------------------------
def export_sql(db: Database, out, tables: list[str] | None = None, *, schema=True, data=True,
               column_names=False, multi_row=False, if_not_exists=False, overwrite=False,
               original_sql=True, progress=None) -> None:
    """Dump the main schema. *tables* limits the dump to these tables and what hangs off them."""
    objs = [o for o in db.objects(False) if o.schema == "main"]
    chosen = None if tables is None else set(tables)
    # Shadow tables are created by their virtual table and must not be dumped twice.
    shadow = {r[1] for r in db.query("PRAGMA main.table_list") if r[2] == "shadow"}
    picked = [o for o in objs if o.type == "table" and (chosen is None or o.name in chosen) and o.name not in shadow]

    def create(o: SchemaObject) -> str:
        sql = o.sql.rstrip().rstrip(";")
        if not original_sql and o.type == "table" and not o.is_virtual:
            sql = parse_table(o.sql).to_sql()
        if if_not_exists:
            sql = re.sub(r"^(CREATE\s+(?:UNIQUE\s+|VIRTUAL\s+)?(?:TABLE|INDEX|VIEW|TRIGGER))\s+(?!IF\s+NOT)",
                         r"\1 IF NOT EXISTS ", sql, count=1, flags=re.I)
        return sql + ";\n"

    out.write("BEGIN TRANSACTION;\n")
    for o in picked:
        if schema:
            if overwrite:
                out.write(f"DROP TABLE IF EXISTS {quote_id(o.name)};\n")
            out.write(create(o))
        if not data or o.is_virtual and not _dumpable(db, o):
            continue
        cols = [c for c in db.columns("main", o.name) if not c.generated and c.hidden != 1]
        if not cols:
            continue
        names = ", ".join(quote_id(c.name) for c in cols)
        head = f"INSERT INTO {quote_id(o.name)}" + (f" ({names})" if column_names or len(cols) != len(
            db.columns("main", o.name)) else "") + " VALUES "
        batch: list[str] = []
        for n, row in enumerate(db.execute(f"SELECT {names} FROM {o.full_name}")):
            tup = "(" + ",".join(map(quote_value, row)) + ")"
            if multi_row:
                batch.append(tup)
                if len(batch) == 500:
                    out.write(head + ",\n ".join(batch) + ";\n")
                    batch = []
            else:
                out.write(head + tup + ";\n")
            if progress and n % 2000 == 0 and not progress(n):
                raise InterruptedError("Export cancelled")
        if batch:
            out.write(head + ",\n ".join(batch) + ";\n")
    if schema:
        names = {o.name for o in picked}
        for kind in ("index", "view", "trigger"):  # triggers last: they may be on views
            for o in objs:
                if o.type != kind or not o.sql:
                    continue
                if chosen is None or (kind != "view" and o.table in names):
                    if overwrite:
                        out.write(f"DROP {kind.upper()} IF EXISTS {quote_id(o.name)};\n")
                    out.write(create(o))
    out.write("COMMIT;\n")


def _dumpable(db, obj) -> bool:
    try:
        db.conn.execute(f"SELECT * FROM {obj.full_name} LIMIT 1").fetchall()
        return True
    except driver.Error:
        return False


def import_sql(db: Database, script: str, progress=None) -> int:
    """Run a dump as one undoable step; its own BEGIN/COMMIT are skipped."""
    statements = split_statements(script)
    db.suspend_foreign_keys()
    with db.change():
        for i, s in enumerate(statements):
            if s.keyword in ("BEGIN", "COMMIT", "END"):
                continue
            try:
                db.conn.execute(s.text)
            except driver.Error as e:
                line = script.count("\n", 0, s.start) + 1
                raise driver.OperationalError(f"Line {line}: {e}") from e
            if progress and i % 500 == 0 and not progress(i):
                raise InterruptedError("Import cancelled")
    return len(statements)
