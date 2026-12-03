"""Read the ontology STRUCTURE from a database: tables, columns, types, required, allowed values,
min / max, format patterns, business keys and foreign keys.

The database is the source of truth. ontology/semantics.yaml adds only meaning (names, aliases, rules, ...).
Works on any SQLite database file, or on db/schema.sql applied to an in-memory database.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Column:
    name: str
    type: str                       # str | int | number | date | bool
    required: bool
    allowed: list | None = None
    pattern: str | None = None      # regex, converted from a CHECK (... GLOB ...)
    min: float | None = None
    max: float | None = None


@dataclass
class ForeignKey:
    table: str
    columns: dict[str, str]         # local column -> referenced column
    ref_table: str
    required: bool                  # every local column is NOT NULL


@dataclass
class Table:
    name: str
    columns: dict[str, Column]
    key: list[str]
    foreign_keys: list[ForeignKey] = field(default_factory=list)


@dataclass
class Schema:
    tables: dict[str, Table]
    views: dict[str, str]           # view name -> CREATE VIEW sql
    ddl: list[str] = field(default_factory=list)   # CREATE ... IF NOT EXISTS, in creation order


def _if_not_exists(sql: str) -> str:
    return re.sub(r"^\s*CREATE\s+(TABLE|VIEW)\s+(IF\s+NOT\s+EXISTS\s+)?", r"CREATE \1 IF NOT EXISTS ", sql, flags=re.I)


def map_type(declared: str) -> str:
    t = (declared or "").upper()
    if "BOOL" in t:
        return "bool"
    if "DATE" in t or "TIME" in t:
        return "date"
    if "INT" in t:
        return "int"
    if any(x in t for x in ("REAL", "FLOA", "DOUB", "NUMERIC", "DECIMAL")):
        return "number"
    return "str"


def glob_to_regex(glob: str) -> str:
    """SQLite GLOB -> anchored regex. [..] classes are kept, * and ? become .* and ."""
    out, i = "^", 0
    while i < len(glob):
        ch = glob[i]
        if ch == "[":
            j = glob.index("]", i + 1)
            out += glob[i:j + 1]
            i = j + 1
            continue
        out += ".*" if ch == "*" else "." if ch == "?" else ("\\" + ch if ch in ".^$+{}()|\\" else ch)
        i += 1
    return out + "$"


def _number(s: str) -> float | int:
    f = float(s)
    return int(f) if f.is_integer() and "." not in s else f


def _split_and(expr: str) -> list[str]:
    """Split on top-level AND (not inside parentheses or quotes)."""
    parts, depth, quote, buf, i = [], 0, False, "", 0
    while i < len(expr):
        ch = expr[i]
        if ch == "'":
            quote = not quote
        elif not quote and ch == "(":
            depth += 1
        elif not quote and ch == ")":
            depth -= 1
        if not quote and depth == 0 and expr[i:i + 5].upper() == " AND ":
            parts.append(buf)
            buf, i = "", i + 5
            continue
        buf += ch
        i += 1
    return [p.strip() for p in parts + [buf] if p.strip()]


def _column_checks(create_sql: str) -> dict[str, list[str]]:
    """column name -> its CHECK expressions, from the CREATE TABLE text."""
    body = create_sql[create_sql.index("(") + 1:create_sql.rindex(")")]
    checks: dict[str, list[str]] = {}
    for line in _split_top(body):
        m = re.match(r'\s*"?(\w+)"?\s+\w+', line)
        c = re.search(r"CHECK\s*\((.*)\)\s*$", line, re.I | re.S)
        if m and c and m.group(1).upper() not in ("UNIQUE", "FOREIGN", "PRIMARY", "CHECK", "CONSTRAINT"):
            checks.setdefault(m.group(1), []).extend(_split_and(c.group(1)))
    return checks


def _split_top(body: str) -> list[str]:
    """Split a CREATE TABLE body on top-level commas."""
    parts, depth, quote, buf = [], 0, False, ""
    for ch in body:
        if ch == "'":
            quote = not quote
        elif not quote and ch == "(":
            depth += 1
        elif not quote and ch == ")":
            depth -= 1
        if ch == "," and depth == 0 and not quote:
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    return parts + [buf]


def _apply_check(col: Column, expr: str) -> None:
    n = re.escape(col.name)
    if m := re.fullmatch(rf"{n}\s+IN\s*\((.*)\)", expr, re.I | re.S):
        vals = [v.strip() for v in _split_top(m.group(1))]
        if all(v.startswith("'") for v in vals):
            col.allowed = [v[1:-1].replace("''", "'") for v in vals]
        # numeric IN lists such as (0, 1) on a BOOLEAN column add nothing beyond the type
    elif m := re.fullmatch(rf"{n}\s*>=\s*(-?[\d.]+)", expr):
        col.min = _number(m.group(1))
    elif m := re.fullmatch(rf"{n}\s*<=\s*(-?[\d.]+)", expr):
        col.max = _number(m.group(1))
    elif m := re.fullmatch(rf"{n}\s+GLOB\s+'(.*)'", expr, re.I):
        col.pattern = glob_to_regex(m.group(1))


def read(con: sqlite3.Connection) -> Schema:
    tables: dict[str, Table] = {}
    objs = con.execute("SELECT type, name, sql FROM sqlite_master WHERE type IN ('table', 'view') "
                       "AND name NOT LIKE 'sqlite_%' ORDER BY rowid").fetchall()
    views = {name: sql for typ, name, sql in objs if typ == "view"}
    for typ, name, sql in objs:
        if typ != "table":
            continue
        checks = _column_checks(sql)
        cols: dict[str, Column] = {}
        for _cid, cname, ctype, notnull, _dflt, pk in con.execute(f"PRAGMA table_info('{name}')"):
            if pk and cname == "id":
                continue                            # surrogate key, not part of the business model
            col = Column(cname, map_type(ctype), bool(notnull))
            for expr in checks.get(cname, []):
                _apply_check(col, expr)
            cols[cname] = col
        key: list[str] = []
        for _seq, iname, unique, origin, _partial in con.execute(f"PRAGMA index_list('{name}')"):
            if unique and origin == "u" and not key:
                key = [r[2] for r in con.execute(f"PRAGMA index_info('{iname}')")]
        fks: dict[int, ForeignKey] = {}
        for fid, _seq, ref, frm, to, *_ in con.execute(f"PRAGMA foreign_key_list('{name}')"):
            fk = fks.setdefault(fid, ForeignKey(name, {}, ref, True))
            fk.columns[frm] = to
            fk.required = fk.required and cols[frm].required
        tables[name] = Table(name, cols, key, sorted(fks.values(), key=lambda f: list(f.columns)))
    return Schema(tables, views, [_if_not_exists(sql) for _t, _n, sql in objs])


def from_sql(sql: str) -> Schema:
    con = sqlite3.connect(":memory:")
    con.executescript(sql)
    try:
        return read(con)
    finally:
        con.close()


def from_file(path: Path) -> Schema:
    """A .sql script, or an existing SQLite database file."""
    path = Path(path)
    if path.suffix.lower() == ".sql":
        return from_sql(path.read_text(encoding="utf-8"))
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return read(con)
    finally:
        con.close()
