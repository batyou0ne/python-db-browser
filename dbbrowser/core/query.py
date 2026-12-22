"""SQL generation for the data browser: filters, sorting, paging."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .sqltext import quote_id, quote_value

_NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\Z")


def _literal(text: str) -> str:
    text = text.strip()
    if text in ("''", '""'):
        return "''"
    return text if _NUMBER.match(text) else quote_value(text)


def filter_to_sql(text: str, lhs: str, escape: str = "\\") -> str:
    """Translate a filter box expression into a condition on *lhs*.

    abc contains · =abc equals · <>abc · > >= < <= · 1~5 range · /re/ regexp ·
    =NULL, <>NULL · % and _ are wildcards.
    """
    raw = text.strip()
    if not raw:
        return ""
    if len(raw) > 2 and raw[0] == raw[-1] == "/":
        return f"{lhs} REGEXP {quote_value(raw[1:-1])}"
    m = re.match(r"(<>|!=|>=|<=|>|<|=)(.*)\Z", raw, re.S)
    if m:
        op, value = m.group(1).replace("!=", "<>"), m.group(2).strip()
        if not value:
            return ""  # still being typed
        if value.upper() == "NULL" and op in ("=", "<>"):
            return f"{lhs} IS {'NOT ' if op == '<>' else ''}NULL"
        return f"{lhs} {op} {_literal(value)}"
    low, sep, high = raw.partition("~")
    if sep and _NUMBER.match(low.strip()) and _NUMBER.match(high.strip()):
        return f"{lhs} BETWEEN {low.strip()} AND {high.strip()}"
    pattern = raw if ("%" in raw or "_" in raw) and not escape else f"%{raw}%"
    clause = f"{lhs} LIKE {quote_value(pattern)}"
    return clause + (f" ESCAPE {quote_value(escape)}" if escape and escape in raw else "")


def value_as_filter(value) -> str:
    return "=NULL" if value is None else "=''" if value == "" else f"={value}"


@dataclass
class BrowseQuery:
    table: str                                  # quoted, schema-qualified
    columns: list[str]
    keys: list[str] = field(default_factory=list)
    filters: dict[str, str] = field(default_factory=dict)
    any_column: str = ""
    sort: list[tuple[str, bool]] = field(default_factory=list)   # (column, descending)
    formats: dict[str, str] = field(default_factory=dict)        # column -> SQL expression
    escape: str = "\\"

    def where(self) -> str:
        parts = [c for col, text in self.filters.items()
                 if col in self.columns + self.keys
                 and (c := filter_to_sql(text, quote_id(col), self.escape))]
        if self.any_column.strip():
            alt = [filter_to_sql(self.any_column, quote_id(c), self.escape) for c in self.columns]
            alt = [a for a in alt if a]
            if alt:
                parts.append("(" + " OR ".join(alt) + ")")
        return " WHERE " + " AND ".join(parts) if parts else ""

    def order(self) -> str:
        parts = [f"{quote_id(c)} {'DESC' if d else 'ASC'}" for c, d in self.sort if c in self.columns + self.keys]
        return " ORDER BY " + ", ".join(parts) if parts else ""

    def select(self, limit=None, offset=0, with_keys=True, formatted=True) -> str:
        cols = [quote_id(k) for k in self.keys] if with_keys else []
        for c in self.columns:
            expr = self.formats.get(c) if formatted else None
            cols.append(f"{expr} AS {quote_id(c)}" if expr else quote_id(c))
        sql = f"SELECT {', '.join(cols)} FROM {self.table}{self.where()}{self.order()}"
        return sql + (f" LIMIT {limit} OFFSET {offset}" if limit is not None else "")

    def count(self) -> str:
        return f"SELECT count(*) FROM {self.table}{self.where()}"


# name -> SQL template; {c} is the quoted column
DISPLAY_FORMATS = {
    "Decimal number": "printf('%d', {c})",
    "Exponent notation": "printf('%e', {c})",
    "Hex blob": "hex({c})",
    "Hex number": "printf('0x%x', {c})",
    "Octal number": "printf('%o', {c})",
    "Round number": "round({c})",
    "Apple NSDate to date": "datetime({c}, 'unixepoch', '31 years')",
    "Java epoch (milliseconds) to date": "strftime('%Y-%m-%d %H:%M:%S.', {c}/1000, 'unixepoch') || printf('%03d', {c}%1000)",
    ".NET DateTime.Ticks to date": "datetime({c} / 10000000 - 62135596800, 'unixepoch')",
    "Julian day to date": "datetime({c})",
    "Unix epoch to date": "datetime({c}, 'unixepoch')",
    "Unix epoch to local time": "datetime({c}, 'unixepoch', 'localtime')",
    "WebKit / Chromium epoch to date": "datetime({c} / 1000000 - 11644473600, 'unixepoch')",
    "Windows DATE to date": "datetime({c} * 86400 - 2209161600, 'unixepoch')",
    "Date as dd/mm/yyyy": "strftime('%d/%m/%Y', {c})",
    "Lower case": "lower({c})",
    "Upper case": "upper({c})",
    "Binary GUID to text": "substr(hex({c}),1,8)||'-'||substr(hex({c}),9,4)||'-'||substr(hex({c}),13,4)||'-'||substr(hex({c}),17,4)||'-'||substr(hex({c}),21,12)",
}
