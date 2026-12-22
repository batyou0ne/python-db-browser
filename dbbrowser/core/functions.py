"""SQL functions implemented in Python and registered on every connection."""
from __future__ import annotations

import functools
import re
import statistics


@functools.lru_cache(maxsize=256)
def _compiled(pattern: str):
    return re.compile(pattern)


def regexp(pattern, value):
    if pattern is None or value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return int(_compiled(str(pattern)).search(str(value)) is not None)


def _text(fn):
    def wrapper(value, *args):
        return None if value is None or None in args else fn(str(value), *args)
    return wrapper


def _charindex(needle, haystack, start=1):
    if needle is None or haystack is None:
        return None
    return str(haystack).find(str(needle), max(int(start) - 1, 0)) + 1


def _padc(s, n):
    missing = max(int(n) - len(s), 0)
    return " " * (missing // 2) + s + " " * (missing - missing // 2)


SCALARS = {
    ("reverse", 1): _text(lambda s: s[::-1]),
    ("proper", 1): _text(lambda s: re.sub(r"\S+", lambda m: m.group().capitalize(), s)),
    ("padl", 2): _text(lambda s, n: s.rjust(int(n))),
    ("padr", 2): _text(lambda s, n: s.ljust(int(n))),
    ("padc", 2): _text(_padc),
    ("strfilter", 2): _text(lambda s, allowed: "".join(c for c in s if c in str(allowed))),
    ("replicate", 2): _text(lambda s, n: s * int(n)),
    ("leftstr", 2): _text(lambda s, n: s[:int(n)]),
    ("rightstr", 2): _text(lambda s, n: s[-int(n):] if int(n) > 0 else ""),
    ("charindex", 2): _charindex,
    ("charindex", 3): _charindex,
    ("square", 1): lambda x: None if x is None else x * x,
    ("cot", 1): lambda x: None if x is None else 1 / __import__("math").tan(x),
}


def _aggregate(final):
    class Aggregate:
        def __init__(self):
            self.values = []

        def step(self, value):
            if isinstance(value, (int, float)):
                self.values.append(value)

        def finalize(self):
            return final(sorted(self.values)) if self.values else None
    return Aggregate


def _quantile(q):
    def final(v):
        pos = (len(v) - 1) * q
        low = int(pos)
        high = min(low + 1, len(v) - 1)
        return v[low] + (v[high] - v[low]) * (pos - low)
    return final


def _mode(v):
    modes = statistics.multimode(v)
    return modes[0] if len(modes) == 1 else None


AGGREGATES = {
    "stdev": lambda v: statistics.stdev(v) if len(v) > 1 else 0.0,
    "variance": lambda v: statistics.variance(v) if len(v) > 1 else 0.0,
    "mode": _mode,
    "median": _quantile(0.5),
    "lower_quartile": _quantile(0.25),
    "upper_quartile": _quantile(0.75),
}


def register(conn, with_regexp=True, with_extras=True) -> None:
    if with_regexp:
        conn.create_function("regexp", 2, regexp, deterministic=True)
    if with_extras:
        existing = {r[0] for r in conn.execute("SELECT name FROM pragma_function_list")}
        for (name, argc), fn in SCALARS.items():
            if name not in existing:
                conn.create_function(name, argc, fn, deterministic=True)
        for name, fn in AGGREGATES.items():
            if name not in existing:
                conn.create_aggregate(name, 1, _aggregate(fn))
