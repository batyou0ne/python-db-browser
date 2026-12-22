"""SQL tokenizer, statement splitter and quoting helpers."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

_TOKEN = re.compile(
    r"""(?P<ws>\s+)
    |(?P<comment>--[^\n]*|/\*.*?(?:\*/|\Z))
    |(?P<blob>[xX]'[0-9a-fA-F]*')
    |(?P<string>'(?:[^']|'')*(?:'|\Z))
    |(?P<quoted>"(?:[^"]|"")*(?:"|\Z)|`(?:[^`]|``)*(?:`|\Z)|\[[^\]]*(?:\]|\Z))
    |(?P<number>0[xX][0-9a-fA-F]+|(?:\d[\d_]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)
    |(?P<word>[^\W\d][\w$]*)
    |(?P<param>\?\d*|[:@$][\w]+)
    |(?P<op>\|\||->>|->|<<|>>|<=|>=|<>|!=|==|.)
    """,
    re.X | re.S,
)

_quote_style = '"'


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    start: int
    end: int

    @property
    def upper(self) -> str:
        return self.text.upper() if self.kind == "word" else self.text


def tokenize(sql: str, keep_trivia: bool = False) -> list[Token]:
    out = []
    for m in _TOKEN.finditer(sql):
        kind = m.lastgroup
        if keep_trivia or kind not in ("ws", "comment"):
            out.append(Token(kind, m.group(), m.start(), m.end()))
    return out


def set_quote_style(style: str) -> None:
    """Choose how identifiers are quoted: '"', '`' or '['."""
    global _quote_style
    if style not in ('"', "`", "["):
        raise ValueError(style)
    _quote_style = style


def quote_id(name: str) -> str:
    # ']' cannot be escaped inside [..], so such names fall back to standard quotes.
    if _quote_style == "[" and "]" not in name:
        return f"[{name}]"
    q = "`" if _quote_style == "`" else '"'
    return q + name.replace(q, q * 2) + q


def quote_value(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, float):
        if value != value:
            return "NULL"
        if value in (float("inf"), float("-inf")):
            return "9.0e+999" if value > 0 else "-9.0e+999"
        return repr(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "X'" + bytes(value).hex().upper() + "'"
    text = str(value)
    if "\0" in text:  # a NUL would truncate the statement
        return f"CAST(X'{text.encode('utf-8', 'surrogateescape').hex().upper()}' AS TEXT)"
    return "'" + text.replace("'", "''") + "'"


def unquote_id(text: str) -> str:
    if len(text) >= 2:
        if text[0] == "[" and text[-1] == "]":
            return text[1:-1]
        if text[0] in "\"`'" and text[-1] == text[0]:
            return text[1:-1].replace(text[0] * 2, text[0])
    return text


@dataclass(frozen=True)
class Statement:
    text: str
    start: int
    end: int

    @property
    def keyword(self) -> str:
        for m in _TOKEN.finditer(self.text):
            if m.lastgroup not in ("ws", "comment"):
                return m.group().upper()
        return ""


def split_statements(sql: str) -> list[Statement]:
    """Split a script at top-level semicolons; trigger bodies stay in one piece."""
    out: list[Statement] = []
    start = None
    end = 0
    for tok in tokenize(sql):
        if tok.text == ";" and tok.kind == "op":
            if start is None:
                continue
            if sqlite3.complete_statement(sql[start:tok.end]):
                out.append(Statement(sql[start:tok.end], start, tok.end))
                start = None
        elif start is None:
            start = tok.start
        end = tok.end
    if start is not None:
        out.append(Statement(sql[start:end], start, end))
    return out


_WRITE_WORDS = {"INSERT", "UPDATE", "DELETE", "REPLACE"}


def is_query(stmt: Statement) -> bool:
    """True for a pure SELECT-like statement which can be wrapped in a subquery."""
    if stmt.keyword in ("SELECT", "VALUES"):
        return True
    if stmt.keyword == "WITH":
        toks = tokenize(stmt.text)
        for i, t in enumerate(toks):
            # replace(...) is a function, REPLACE INTO is a statement
            if t.upper in _WRITE_WORDS and not (i + 1 < len(toks) and toks[i + 1].text == "("):
                return False
        return True
    return False


_NO_TRANSACTION_PRAGMAS = {
    "foreign_keys", "journal_mode", "page_size", "auto_vacuum", "synchronous", "rekey", "key",
    "encoding", "wal_checkpoint", "temp_store",
}


def is_pragma_write(stmt: Statement) -> bool:
    return stmt.keyword == "PRAGMA" and any(t.text == "=" for t in tokenize(stmt.text))


def needs_no_transaction(stmt: Statement) -> bool:
    """Statements that fail, or silently do nothing, inside an open transaction."""
    kw = stmt.keyword
    if kw in ("VACUUM", "ATTACH", "DETACH", "BEGIN"):
        return True
    if kw == "PRAGMA":
        toks = tokenize(stmt.text)
        names = {t.text.lower() for t in toks[1:4] if t.kind == "word"}
        return bool(names & _NO_TRANSACTION_PRAGMAS) and any(t.text in ("=", "(") for t in toks)
    return False


TRANSACTION_WORDS = ("BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE")


def qualify_create(sql: str, schema: str, new_name: str | None = None) -> str:
    """Return a CREATE statement with its object placed in *schema* (optionally renamed)."""
    toks = tokenize(sql)
    i = 1
    while toks[i].upper in ("TEMP", "TEMPORARY", "UNIQUE", "VIRTUAL"):
        i += 1
    i += 1  # TABLE / INDEX / VIEW / TRIGGER
    if toks[i].upper == "IF" and toks[i + 1].upper == "NOT":
        i += 3
    last = toks[i]
    if i + 2 < len(toks) and toks[i + 1].text == ".":
        last = toks[i + 2]
    name = new_name if new_name is not None else unquote_id(last.text)
    head = " ".join(t.text for t in toks[:i] if t.upper not in ("TEMP", "TEMPORARY"))
    return f"{head} {quote_id(schema)}.{quote_id(name)}{sql[last.end:]}"
