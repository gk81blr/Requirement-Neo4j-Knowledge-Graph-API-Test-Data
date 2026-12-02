"""SQLite access. Tables, constraints and the profile view are generated from the ontology."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from kg import ontology


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def create_schema(con: sqlite3.Connection) -> None:
    for stmt in ontology.load().ddl():
        con.execute(stmt)
    con.commit()


def drop_schema(con: sqlite3.Connection) -> None:
    ont = ontology.load()
    con.execute(f"DROP VIEW IF EXISTS {ont.profile['view']}")
    for name in reversed(ont.load_order()):
        con.execute(f"DROP TABLE IF EXISTS {ont.classes[name].table}")
    con.commit()


def to_db(cls: ontology.OntClass, row: dict) -> dict:
    out = {}
    for k, v in row.items():
        if v is None:
            out[k] = None
        elif cls.props[k].type == "bool":
            out[k] = int(bool(v))
        elif cls.props[k].type == "date":
            out[k] = v.isoformat() if hasattr(v, "isoformat") else str(v)
        else:
            out[k] = v
    return out


def from_db(cls: ontology.OntClass, row: sqlite3.Row) -> dict:
    d = dict(row)
    for k, p in cls.props.items():
        if p.type == "bool" and d.get(k) is not None:
            d[k] = bool(d[k])
    return d
