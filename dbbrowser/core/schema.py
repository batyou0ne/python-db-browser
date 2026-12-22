"""Editable model of tables and indexes, with a CREATE statement parser."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

from .sqltext import Token, quote_id, tokenize, unquote_id

CONFLICTS = ("ROLLBACK", "ABORT", "FAIL", "IGNORE", "REPLACE")
COLUMN_KEYWORDS = {
    "CONSTRAINT", "PRIMARY", "NOT", "NULL", "UNIQUE", "CHECK", "DEFAULT", "COLLATE",
    "REFERENCES", "GENERATED", "AS",
}


class ParseError(ValueError):
    pass


@dataclass
class Field:
    name: str
    type: str = ""
    notnull: bool = False
    unique: bool = False
    default: str = ""       # raw SQL: literal or parenthesised expression
    check: str = ""         # expression without the outer parentheses
    collation: str = ""
    references: str = ""    # everything after REFERENCES
    generated: str = ""     # expression without the outer parentheses
    stored: bool = False
    notnull_conflict: str = ""
    unique_conflict: str = ""
    names: dict = field(default_factory=dict)  # kind -> constraint name

    def to_sql(self) -> str:
        def named(kind, text):
            n = self.names.get(kind)
            return f"CONSTRAINT {quote_id(n)} {text}" if n else text

        def conflict(c):
            return f" ON CONFLICT {c}" if c else ""

        parts = [quote_id(self.name)]
        if self.type:
            parts.append(self.type)
        if self.notnull:
            parts.append(named("notnull", "NOT NULL" + conflict(self.notnull_conflict)))
        if self.default:
            parts.append(named("default", f"DEFAULT {self.default}"))
        if self.check:
            parts.append(named("check", f"CHECK({self.check})"))
        if self.unique:
            parts.append(named("unique", "UNIQUE" + conflict(self.unique_conflict)))
        if self.collation:
            parts.append(named("collate", f"COLLATE {quote_id(self.collation)}"))
        if self.references:
            parts.append(named("references", f"REFERENCES {self.references}"))
        if self.generated:
            kind = "STORED" if self.stored else "VIRTUAL"
            parts.append(named("generated", f"GENERATED ALWAYS AS ({self.generated}) {kind}"))
        return " ".join(parts)


@dataclass
class IndexedColumn:
    name: str               # column name, or raw expression when is_expr
    order: str = ""
    collation: str = ""
    is_expr: bool = False

    def to_sql(self) -> str:
        s = self.name if self.is_expr else quote_id(self.name)
        if self.collation:
            s += f" COLLATE {quote_id(self.collation)}"
        return s + (f" {self.order}" if self.order else "")


@dataclass
class Constraint:
    kind: str               # PRIMARY KEY, UNIQUE, CHECK, FOREIGN KEY
    columns: list[IndexedColumn] = field(default_factory=list)
    name: str = ""
    conflict: str = ""
    expr: str = ""          # CHECK expression or text after REFERENCES
    autoincrement: bool = False

    def to_sql(self) -> str:
        s = f"CONSTRAINT {quote_id(self.name)} " if self.name else ""
        if self.kind == "CHECK":
            return s + f"CHECK({self.expr})"
        cols = ", ".join(c.to_sql() for c in self.columns)
        if self.autoincrement:
            cols += " AUTOINCREMENT"
        s += f"{self.kind}({cols})"
        if self.kind == "FOREIGN KEY":
            return s + f" REFERENCES {self.expr}"
        return s + (f" ON CONFLICT {self.conflict}" if self.conflict else "")


@dataclass
class Table:
    name: str
    fields: list[Field] = field(default_factory=list)
    constraints: list[Constraint] = field(default_factory=list)
    without_rowid: bool = False
    strict: bool = False

    def copy(self) -> "Table":
        return copy.deepcopy(self)

    @property
    def primary_key(self) -> Constraint | None:
        return next((c for c in self.constraints if c.kind == "PRIMARY KEY"), None)

    def pk_columns(self) -> list[str]:
        pk = self.primary_key
        return [c.name for c in pk.columns] if pk else []

    def set_pk(self, name: str, on: bool) -> None:
        pk = self.primary_key
        if on:
            if pk is None:
                pk = Constraint("PRIMARY KEY")
                self.constraints.insert(0, pk)
            if name not in [c.name for c in pk.columns]:
                pk.columns.append(IndexedColumn(name))
        elif pk:
            pk.columns = [c for c in pk.columns if c.name != name]
            if not pk.columns:
                self.constraints.remove(pk)
        if pk and len(pk.columns) != 1:
            pk.autoincrement = False

    def rename_field(self, old: str, new: str) -> None:
        """Rename a column everywhere the model knows about it."""
        for f in self.fields:
            if f.name == old:
                f.name = new
            f.check = rename_in_expr(f.check, old, new)
            f.generated = rename_in_expr(f.generated, old, new)
        for c in self.constraints:
            for col in c.columns:
                if col.name == old:
                    col.name = new
            if c.kind == "CHECK":
                c.expr = rename_in_expr(c.expr, old, new)

    def remove_field(self, name: str) -> None:
        self.fields = [f for f in self.fields if f.name != name]
        for c in list(self.constraints):
            if any(col.name == name for col in c.columns):
                c.columns = [col for col in c.columns if col.name != name]
                if not c.columns or c.kind == "FOREIGN KEY":
                    self.constraints.remove(c)

    def to_sql(self, schema: str | None = None, name: str | None = None) -> str:
        target = quote_id(name or self.name)
        if schema:
            target = f"{quote_id(schema)}.{target}"
        lines = [f.to_sql() for f in self.fields] + [c.to_sql() for c in self.constraints]
        opts = [o for o, on in (("WITHOUT ROWID", self.without_rowid), ("STRICT", self.strict)) if on]
        body = ",\n\t".join(lines)
        return f"CREATE TABLE {target} (\n\t{body}\n)" + (" " + ", ".join(opts) if opts else "")


@dataclass
class Index:
    name: str
    table: str
    columns: list[IndexedColumn] = field(default_factory=list)
    unique: bool = False
    where: str = ""

    def to_sql(self, schema: str | None = None) -> str:
        target = (quote_id(schema) + "." if schema else "") + quote_id(self.name)
        cols = ",\n\t".join(c.to_sql() for c in self.columns)
        s = f"CREATE {'UNIQUE ' if self.unique else ''}INDEX {target} ON {quote_id(self.table)} (\n\t{cols}\n)"
        return s + (f" WHERE {self.where}" if self.where else "")


def rename_in_expr(expr: str, old: str, new: str) -> str:
    if not expr:
        return expr
    out = []
    toks = tokenize(expr, keep_trivia=True)
    for i, t in enumerate(toks):
        is_call = i + 1 < len(toks) and toks[i + 1].text == "("
        if t.kind in ("word", "quoted") and not is_call and unquote_id(t.text).lower() == old.lower():
            out.append(quote_id(new))
        else:
            out.append(t.text)
    return "".join(out)


class _Parser:
    def __init__(self, sql: str):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0

    def peek(self, offset=0) -> Token | None:
        j = self.i + offset
        return self.toks[j] if j < len(self.toks) else None

    def next(self) -> Token:
        t = self.peek()
        if t is None:
            raise ParseError("Unexpected end of statement")
        self.i += 1
        return t

    def at(self, *words) -> bool:
        return all((t := self.peek(k)) is not None and t.upper == w for k, w in enumerate(words))

    def accept(self, *words) -> bool:
        if self.at(*words):
            self.i += len(words)
            return True
        return False

    def expect(self, *words) -> None:
        if not self.accept(*words):
            t = self.peek()
            raise ParseError(f"Expected {' '.join(words)}, found {t.text if t else 'end'}")

    def ident(self) -> str:
        t = self.next()
        if t.kind not in ("word", "quoted", "string"):
            raise ParseError(f"Expected a name, found {t.text}")
        return unquote_id(t.text)

    def parens(self) -> str:
        """Consume a balanced (...) group; return the text inside."""
        self.expect("(")
        start, depth = self.toks[self.i - 1].end, 1
        while depth:
            t = self.next()
            if t.kind == "op":
                depth += (t.text == "(") - (t.text == ")")
        return self.sql[start:self.toks[self.i - 1].start].strip()

    def conflict(self) -> str:
        return self.next().upper if self.accept("ON", "CONFLICT") else ""

    def indexed_columns(self) -> tuple[list[IndexedColumn], bool]:
        self.expect("(")
        cols, auto = [], False
        while True:
            start = self.peek()
            depth = 0
            begin = self.i
            while True:
                t = self.peek()
                if t is None:
                    raise ParseError("Unterminated column list")
                if depth == 0 and (t.text in (",", ")") and t.kind == "op"
                                   or t.upper in ("ASC", "DESC", "COLLATE", "AUTOINCREMENT")):
                    break
                if t.kind == "op":
                    depth += (t.text == "(") - (t.text == ")")
                self.i += 1
            if self.i == begin:
                raise ParseError("Empty column in list")
            simple = self.i == begin + 1 and start.kind in ("word", "quoted", "string")
            text = self.sql[start.start:self.toks[self.i - 1].end]
            col = IndexedColumn(unquote_id(text) if simple else text, is_expr=not simple)
            if self.accept("COLLATE"):
                col.collation = self.ident()
            if self.at("ASC") or self.at("DESC"):
                col.order = self.next().upper
            auto = self.accept("AUTOINCREMENT") or auto
            cols.append(col)
            if self.accept(")"):
                return cols, auto
            self.expect(",")

    def references(self) -> str:
        """Text after REFERENCES, up to the end of the foreign key clause."""
        start = self.peek().start if self.peek() else 0
        self.ident()
        if self.at("("):
            self.parens()
        while True:
            if self.at("ON", "DELETE") or self.at("ON", "UPDATE"):
                self.i += 2
                if self.next().upper in ("SET", "NO"):
                    self.next()
            elif self.accept("MATCH"):
                self.next()
            elif self.accept("NOT", "DEFERRABLE") or self.accept("DEFERRABLE"):
                if self.accept("INITIALLY"):
                    self.next()
            else:
                return self.sql[start:self.toks[self.i - 1].end]

    def column(self, table: Table) -> None:
        f = Field(self.ident())
        first = self.i
        while (t := self.peek()) and t.text not in (",", ")") and t.upper not in COLUMN_KEYWORDS:
            if t.text == "(":
                self.parens()
            else:
                self.i += 1
        if self.i > first:
            f.type = self.sql[self.toks[first].start:self.toks[self.i - 1].end]
        name = ""
        while (t := self.peek()) and t.text not in (",", ")"):
            kind = None
            if self.accept("CONSTRAINT"):
                name = self.ident()
                continue
            if self.accept("PRIMARY", "KEY"):
                pk = Constraint("PRIMARY KEY", [IndexedColumn(f.name)], name)
                if self.at("ASC") or self.at("DESC"):
                    pk.columns[0].order = self.next().upper
                pk.conflict = self.conflict()
                pk.autoincrement = self.accept("AUTOINCREMENT")
                table.constraints.append(pk)
            elif self.accept("NOT", "NULL"):
                f.notnull, f.notnull_conflict, kind = True, self.conflict(), "notnull"
            elif self.accept("NULL"):
                self.conflict()
            elif self.accept("UNIQUE"):
                f.unique, f.unique_conflict, kind = True, self.conflict(), "unique"
            elif self.accept("CHECK"):
                expr, kind = self.parens(), "check"
                if f.check:  # several checks on one column: keep the rest at table level
                    table.constraints.append(Constraint("CHECK", expr=expr, name=name))
                    kind = None
                else:
                    f.check = expr
            elif self.accept("DEFAULT"):
                kind = "default"
                if self.at("("):
                    f.default = f"({self.parens()})"
                else:
                    a = self.next()
                    b = self.next() if a.text in "+-" else a
                    f.default = self.sql[a.start:b.end]
            elif self.accept("COLLATE"):
                f.collation, kind = self.ident(), "collate"
            elif self.accept("REFERENCES"):
                f.references, kind = self.references(), "references"
            elif self.accept("GENERATED", "ALWAYS", "AS") or self.accept("AS"):
                f.generated, kind = self.parens(), "generated"
                f.stored = self.accept("STORED")
                self.accept("VIRTUAL")
            else:
                raise ParseError(f"Unexpected {t.text} in column {f.name}")
            if name and kind:
                f.names[kind] = name
            name = ""
        table.fields.append(f)

    def table_constraint(self, table: Table) -> None:
        name = self.ident() if self.accept("CONSTRAINT") else ""
        if self.accept("PRIMARY", "KEY"):
            cols, auto = self.indexed_columns()
            c = Constraint("PRIMARY KEY", cols, name, self.conflict(), autoincrement=auto)
        elif self.accept("UNIQUE"):
            c = Constraint("UNIQUE", self.indexed_columns()[0], name, self.conflict())
        elif self.accept("CHECK"):
            c = Constraint("CHECK", name=name, expr=self.parens())
            self.conflict()
        elif self.accept("FOREIGN", "KEY"):
            cols, _ = self.indexed_columns()
            self.expect("REFERENCES")
            c = Constraint("FOREIGN KEY", cols, name, expr=self.references())
        else:
            raise ParseError("Unknown table constraint")
        table.constraints.append(c)

    def object_name(self) -> str:
        if self.accept("IF", "NOT", "EXISTS"):
            pass
        name = self.ident()
        return self.ident() if self.accept(".") else name


def parse_table(sql: str) -> Table:
    p = _Parser(sql)
    p.expect("CREATE")
    p.accept("TEMP") or p.accept("TEMPORARY")
    p.expect("TABLE")
    table = Table(p.object_name())
    p.expect("(")
    in_constraints = False
    while True:
        t = p.peek()
        if t is None:
            raise ParseError("Unterminated table definition")
        if t.upper in ("CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "FOREIGN"):
            in_constraints = True
        if in_constraints:
            p.table_constraint(table)
        else:
            p.column(table)
        if p.accept(")"):
            break
        if not p.accept(",") and not in_constraints:  # commas between constraints are optional
            raise ParseError("Expected , or )")
    while p.peek():
        if p.accept("WITHOUT", "ROWID"):
            table.without_rowid = True
        elif p.accept("STRICT"):
            table.strict = True
        elif not (p.accept(",") or p.accept(";")):
            raise ParseError(f"Unexpected {p.peek().text} after table definition")
    # Column names are case-insensitive: make constraints use the declared spelling.
    declared = {f.name.lower(): f.name for f in table.fields}
    for c in table.constraints:
        for col in c.columns:
            col.name = declared.get(col.name.lower(), col.name)
    return table


def parse_index(sql: str) -> Index:
    p = _Parser(sql)
    p.expect("CREATE")
    unique = p.accept("UNIQUE")
    p.expect("INDEX")
    name = p.object_name()
    p.expect("ON")
    table = p.ident()
    cols, _ = p.indexed_columns()
    where = ""
    if p.accept("WHERE"):
        where = sql[p.toks[p.i - 1].end:].strip().rstrip(";").strip()
    return Index(name, table, cols, unique, where)
