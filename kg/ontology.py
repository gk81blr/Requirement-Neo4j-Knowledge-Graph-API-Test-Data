"""Load ontology.yaml and derive everything else from it (DDL, validation models, load order)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, create_model

from kg.config import ONTOLOGY_PATH

PY_TYPES = {"str": str, "int": int, "number": float, "bool": bool, "date": dt.date}
SQL_TYPES = {"str": "TEXT", "int": "INTEGER", "number": "REAL", "bool": "INTEGER", "date": "TEXT"}


@dataclass
class Prop:
    name: str
    type: str
    required: bool = False
    allowed: list | None = None
    pattern: str | None = None
    min: float | None = None
    max: float | None = None


@dataclass
class Relation:
    name: str
    src: str
    dst: str
    fields: dict[str, str]          # src column -> dst column
    required: bool = True


@dataclass
class OntClass:
    name: str
    table: str
    description: str
    key: list[str]
    props: dict[str, Prop]
    aliases: list[str] = field(default_factory=list)
    action: str | None = None


@dataclass
class Ontology:
    classes: dict[str, OntClass]
    relations: list[Relation]
    taxonomies: dict[str, list[dict]]
    reference: dict[str, list[dict]]
    rules: list[dict]
    profile: dict
    extensions: dict

    # ---- lookups -------------------------------------------------------
    def by_table(self, table: str) -> OntClass:
        for c in self.classes.values():
            if c.table == table:
                return c
        raise KeyError(table)

    def outgoing(self, cls: str) -> list[Relation]:
        return [r for r in self.relations if r.src == cls]

    def instances(self, cls: str) -> list[dict]:
        """Taxonomy or reference rows defined in the ontology for this class."""
        return self.taxonomies.get(cls) or self.reference.get(cls) or []

    def case_kinds(self) -> dict[str, dict]:
        kinds: dict[str, dict] = {}
        for ext in self.extensions.values():
            kinds.update(ext.get("case_kinds", {}))
        return kinds

    # ---- load order ----------------------------------------------------
    def load_order(self, subset: set[str] | None = None) -> list[str]:
        """Topological order: a class comes after every class it references (self-loops ignored)."""
        names = list(subset or self.classes)
        deps = {n: {r.dst for r in self.outgoing(n) if r.dst != n and r.dst in names} for n in names}
        order: list[str] = []
        while deps:
            ready = sorted(n for n, d in deps.items() if not d)
            if not ready:
                raise ValueError(f"cycle in relations: {deps}")
            for n in ready:
                order.append(n)
                deps.pop(n)
            for d in deps.values():
                d.difference_update(ready)
        return order

    # ---- SQL -----------------------------------------------------------
    def ddl(self) -> list[str]:
        stmts = []
        for name in self.load_order():
            c = self.classes[name]
            cols = ["id INTEGER PRIMARY KEY AUTOINCREMENT"]
            for p in c.props.values():
                col = f"{p.name} {SQL_TYPES[p.type]}"
                if p.required:
                    col += " NOT NULL"
                checks = []
                if p.allowed:
                    vals = ", ".join("'" + str(v).replace("'", "''") + "'" for v in p.allowed)
                    checks.append(f"{p.name} IN ({vals})")
                if p.type == "bool":
                    checks.append(f"{p.name} IN (0, 1)")
                if p.min is not None:
                    checks.append(f"{p.name} >= {p.min}")
                if p.max is not None:
                    checks.append(f"{p.name} <= {p.max}")
                if checks:
                    col += " CHECK (" + " AND ".join(checks) + ")"
                cols.append(col)
            cols.append(f"UNIQUE ({', '.join(c.key)})")
            for r in self.outgoing(name):
                dst = self.classes[r.dst]
                cols.append(f"FOREIGN KEY ({', '.join(r.fields)}) REFERENCES {dst.table} ({', '.join(r.fields.values())})")
            stmts.append(f"CREATE TABLE IF NOT EXISTS {c.table} (\n  " + ",\n  ".join(cols) + "\n)")
        stmts.append(self.profile["sql"].strip())
        return stmts

    # ---- Pydantic ------------------------------------------------------
    def model(self, cls: str) -> type[BaseModel]:
        return _model(self, cls)


_MODELS: dict[str, type[BaseModel]] = {}


def _model(ont: Ontology, cls: str) -> type[BaseModel]:
    if cls in _MODELS:
        return _MODELS[cls]
    c = ont.classes[cls]
    fields: dict[str, Any] = {}
    for p in c.props.values():
        typ: Any = PY_TYPES[p.type]
        if p.allowed:
            typ = Literal[tuple(p.allowed)]  # type: ignore[misc]
        kw: dict[str, Any] = {}
        if p.pattern:
            kw["pattern"] = p.pattern
        if p.min is not None:
            kw["ge"] = p.min
        if p.max is not None:
            kw["le"] = p.max
        if p.required:
            fields[p.name] = (typ, Field(..., **kw))
        else:
            fields[p.name] = (Optional[typ], Field(None, **kw))
    m = create_model(cls, __config__=ConfigDict(extra="forbid", strict=False), **fields)
    _MODELS[cls] = m
    return m


@lru_cache(maxsize=1)
def load(path: Path = ONTOLOGY_PATH) -> Ontology:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    classes = {}
    for name, c in raw["classes"].items():
        props = {pn: Prop(name=pn, **pv) for pn, pv in c["properties"].items()}
        classes[name] = OntClass(
            name=name, table=c["table"], description=c.get("description", ""), key=c["key"],
            props=props, aliases=[a.lower() for a in c.get("aliases", [])], action=c.get("action"),
        )
    relations = [Relation(name=r["name"], src=r["from"], dst=r["to"], fields=r["fields"],
                          required=r.get("required", True)) for r in raw["relations"]]
    ont = Ontology(classes, relations, raw.get("taxonomies", {}), raw.get("reference", {}),
                   raw.get("rules", []), raw["profile"], raw.get("extensions", {}))
    _check(ont)
    return ont


def _check(ont: Ontology) -> None:
    """Fail fast if the ontology contradicts itself."""
    for r in ont.relations:
        for end in (r.src, r.dst):
            if end not in ont.classes:
                raise ValueError(f"relation {r.name}: unknown class {end}")
        for s, d in r.fields.items():
            if s not in ont.classes[r.src].props or d not in ont.classes[r.dst].props:
                raise ValueError(f"relation {r.name}: bad field mapping {s}->{d}")
    for cls, rows in {**ont.taxonomies, **ont.reference}.items():
        m = ont.model(cls)
        for row in rows:
            m(**row)  # raises if reference data breaks the ontology
    for dim in ont.profile["dimensions"]:
        c, p = dim.split(".")
        if p not in ont.classes[c].props:
            raise ValueError(f"profile dimension {dim} is not an ontology property")
