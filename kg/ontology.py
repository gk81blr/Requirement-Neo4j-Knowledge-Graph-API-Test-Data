"""The ontology = database STRUCTURE (read from the DB) + SEMANTICS (ontology/semantics.yaml).

Database first: db/schema.sql (or any existing SQLite DB, see SCHEMA_SOURCE) defines tables, columns, types,
required, allowed values, min/max, patterns, keys and foreign keys. kg/introspect.py reads them.
semantics.yaml adds business names, aliases, relation names, reference data, rules, profile and extensions.
Everything else (validation models, API routes, load order, Neo4j graph) is derived from the merged result.
"""
from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, create_model

from kg import introspect
from kg.config import SCHEMA_SOURCE, SEMANTICS_PATH

PY_TYPES = {"str": str, "int": int, "number": float, "bool": bool, "date": dt.date}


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
    schema_ddl: list[str] = field(default_factory=list)   # CREATE statements of the source database
    source: str = ""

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
        """CREATE ... IF NOT EXISTS statements of the source database (used to create a new, empty DB)."""
        return list(self.schema_ddl)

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


class DriftError(ValueError):
    """semantics.yaml names something the database does not have (or the reverse)."""


def _class_name(table: str) -> str:
    return "".join(part.capitalize() for part in table.split("_"))


@lru_cache(maxsize=4)
def load(source: Path | None = None, semantics: Path | None = None) -> Ontology:
    """source: db/schema.sql or an existing SQLite DB file (default SCHEMA_SOURCE)."""
    source = Path(source or SCHEMA_SOURCE)
    schema = introspect.from_file(source)
    sem = yaml.safe_load(Path(semantics or SEMANTICS_PATH).read_text(encoding="utf-8"))

    # ---- classes: structure from the DB, meaning from semantics -------------------------------
    sem_classes = sem.get("classes", {})
    by_table = {c["table"]: name for name, c in sem_classes.items()}
    missing = sorted(t for t in by_table if t not in schema.tables)
    if missing:
        raise DriftError(f"semantics.yaml: tables not in the database {source.name}: {missing}")
    classes: dict[str, OntClass] = {}
    for table, t in schema.tables.items():
        name = by_table.get(table, _class_name(table))
        meta = sem_classes.get(name, {})
        if not t.key:
            raise DriftError(f"table {table} has no UNIQUE business key")
        props = {c.name: Prop(c.name, c.type, c.required, c.allowed, c.pattern, c.min, c.max)
                 for c in t.columns.values()}
        classes[name] = OntClass(
            name=name, table=table, description=meta.get("description", ""), key=list(t.key), props=props,
            aliases=[a.lower() for a in meta.get("aliases", [table.replace("_", " ")])], action=meta.get("action"),
        )
    cls_of = {c.table: n for n, c in classes.items()}

    # ---- relations: foreign keys from the DB, names from semantics ---------------------------
    names = dict(sem.get("relations", {}))
    relations: list[Relation] = []
    for t in schema.tables.values():
        for fk in t.foreign_keys:
            src, dst = cls_of[t.name], cls_of[fk.ref_table]
            key = f"{src}.{','.join(fk.columns)}"
            relations.append(Relation(name=names.pop(key, f"REFERENCES_{dst.upper()}"), src=src, dst=dst,
                                      fields=dict(fk.columns), required=fk.required))
    if names:
        raise DriftError(f"semantics.yaml: relations with no matching foreign key in the database: {sorted(names)}")

    # ---- profile view lives in the DB --------------------------------------------------------
    profile = dict(sem["profile"])
    if profile["view"] not in schema.views:
        raise DriftError(f"profile view {profile['view']} is not in the database")
    profile["sql"] = schema.views[profile["view"]]

    ont = Ontology(classes, relations, sem.get("taxonomies", {}), sem.get("reference", {}), sem.get("rules", []),
                   profile, sem.get("extensions", {}), schema.ddl, str(source))
    _check(ont)
    return ont


def _check_sql(ont: Ontology) -> None:
    """Every rule and case-kind SQL must compile against the database (catches renamed or missing columns)."""
    con = sqlite3.connect(":memory:")
    try:
        for stmt in ont.ddl():
            con.execute(stmt)
        checks = [(r["id"], r["sql"]) for r in ont.rules]
        checks += [(k, v["check_sql"]) for k, v in ont.case_kinds().items()]
        for ident, sql in checks:
            try:
                con.execute("EXPLAIN " + sql)
            except sqlite3.Error as e:
                raise DriftError(f"{ident}: SQL does not match the database: {e}") from None
    finally:
        con.close()


def _check(ont: Ontology) -> None:
    """Fail fast if the semantics contradict the database or themselves."""
    for cls in {**ont.taxonomies, **ont.reference}:
        if cls not in ont.classes:
            raise DriftError(f"reference data for unknown class {cls}")
    _check_sql(ont)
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
