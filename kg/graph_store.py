"""Graph RAG over the ontology.

Graph model (same in Neo4j and in the local fallback):
  (:Class)-[:HAS_PROPERTY]->(:Property)
  (:Class)-[:REFERENCES {name, fields}]->(:Class)          relations = foreign keys
  (:Rule)-[:CONSTRAINS]->(:Class)
  (:Instance:<Class>)-[:INSTANCE_OF]->(:Class)             taxonomy + reference rows
  (:Instance)-[:BROADER|HAS_SOC|OF_TYPE ...]->(:Instance)  links between reference rows
  (:Dimension), (:Measure), (:CaseKind)                    what a data plan may use

Retrieval for an FDD:
  1. seed classes = classes whose aliases or instance keys appear in the FDD text
  2. walk REFERENCES from the seeds -> every class the data depends on
  3. return properties + allowed values, relations, rules, instances, load order
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from kg import config, ontology

_LABEL = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


@dataclass
class GraphContext:
    backend: str
    seeds: list[str]
    classes: list[str]
    load_order: list[str]
    properties: dict[str, list[dict]]
    references: list[dict]
    rules: list[dict]
    instances: dict[str, list[dict]]
    dimensions: list[dict]
    measures: list[dict]
    case_kinds: list[dict]
    matched_terms: dict[str, list[str]] = field(default_factory=dict)

    def to_prompt(self) -> str:
        out = [f"GRAPH CONTEXT (ontology graph, backend={self.backend})",
               f"Entities touched by the FDD (seeds): {', '.join(self.seeds)}",
               f"All entities needed, in API load order: {' -> '.join(self.load_order)}", ""]
        for c in self.load_order:
            props = "; ".join(
                p["name"] + (f" in {p['allowed']}" if p.get("allowed") else f" ({p['type']})")
                for p in self.properties.get(c, []))
            out.append(f"[{c}] {props}")
            if self.instances.get(c):
                inst = ", ".join(i["label"] for i in self.instances[c])
                out.append(f"   existing values: {inst}")
        out.append("")
        out.append("Relations: " + "; ".join(f"{r['from']} -{r['name']}-> {r['to']}" for r in self.references))
        out.append("Rules: " + " ".join(f"{r['id']}: {r['text']}" for r in self.rules))
        out.append("")
        out.append("Plan DIMENSIONS you may use (property -> allowed values):")
        for d in self.dimensions:
            out.append(f"  {d['name']}: {d['values']}")
        out.append("Plan MEASURES you may put boundary values on:")
        for m in self.measures:
            out.append(f"  {m['name']}: {m['description']} (eligible jobs: {m['eligible']})")
        out.append("Plan SPECIAL CASE kinds you may request:")
        for k in self.case_kinds:
            out.append(f"  {k['name']}: {k['description']}")
        return "\n".join(out)


# ---------------------------------------------------------------- raw graph rows
def _instance_label(cls: ontology.OntClass, row: dict) -> str:
    key = "/".join(str(row[k]) for k in cls.key)
    extra = row.get("title") or row.get("name") or row.get("description") or ""
    flags = " (tipped)" if row.get("tipped") else ""
    return f"{key} {extra}{flags}".strip()


def graph_rows(ont: ontology.Ontology) -> dict:
    """Everything the graph holds, as plain rows (used to load Neo4j and by the local backend)."""
    classes = [{"name": c.name, "table": c.table, "description": c.description, "key": c.key,
                "aliases": c.aliases} for c in ont.classes.values()]
    props = [{"cls": c.name, "id": f"{c.name}.{p.name}", "name": p.name, "type": p.type,
              "required": p.required, "allowed": [str(a) for a in p.allowed] if p.allowed else None,
              "pattern": p.pattern} for c in ont.classes.values() for p in c.props.values()]
    rels = [{"src": r.src, "dst": r.dst, "name": r.name, "fields": json.dumps(r.fields),
             "required": r.required} for r in ont.relations]
    rules = [{"id": r["id"], "text": r["text"], "applies_to": r["applies_to"]} for r in ont.rules]
    instances, inst_edges = [], []
    for cname in ont.classes:
        cls = ont.classes[cname]
        for row in ont.instances(cname):
            key = "/".join(str(row[k]) for k in cls.key)
            flat = {k: v for k, v in row.items() if isinstance(v, (str, int, float, bool))}
            instances.append({"cls": cname, "uid": f"{cname}:{key}", "key": key,
                              "label": _instance_label(cls, row), "flat": flat})
            for r in ont.outgoing(cname):
                vals = [row.get(f) for f in r.fields]
                if all(v is not None for v in vals):
                    inst_edges.append({"rel": r.name, "a": f"{cname}:{key}",
                                       "b": f"{r.dst}:{'/'.join(str(v) for v in vals)}"})
    dims = []
    for dim in ont.profile["dimensions"]:
        cname, pname = dim.split(".")
        p = ont.classes[cname].props[pname]
        if p.allowed:
            values = [str(v) for v in p.allowed]
        elif p.type == "bool":
            values = ["true", "false"]
        else:  # a foreign key: values are the instances of the referenced class
            rel = next(r for r in ont.outgoing(cname) if pname in r.fields)
            dst = ont.classes[rel.dst]
            values = [str(i[rel.fields[pname]]) for i in ont.instances(rel.dst)] if dst else []
        dims.append({"name": dim, "values": values})
    measures = [{"name": n, "description": m["description"], "eligible": m["eligible"]}
                for n, m in ont.profile["measures"].items()]
    kinds = [{"name": n, "description": k["description"]} for n, k in ont.case_kinds().items()]
    return {"classes": classes, "props": props, "rels": rels, "rules": rules, "instances": instances,
            "instance_edges": inst_edges, "dimensions": dims, "measures": measures, "case_kinds": kinds}


# ---------------------------------------------------------------- backends
class LocalGraph:
    """In-memory graph built from ontology.yaml; used when Neo4j is not configured."""
    name = "local"

    def __init__(self, ont: ontology.Ontology):
        self.g = graph_rows(ont)

    def all_classes(self) -> list[dict]:
        return self.g["classes"]

    def all_instances(self) -> list[dict]:
        return self.g["instances"]

    def closure(self, seeds: list[str]) -> list[str]:
        seen, stack = set(), list(seeds)
        while stack:
            c = stack.pop()
            if c in seen:
                continue
            seen.add(c)
            stack += [r["dst"] for r in self.g["rels"] if r["src"] == c]
        return sorted(seen)

    def details(self, names: list[str]) -> dict:
        g = self.g
        return {
            "props": [p for p in g["props"] if p["cls"] in names],
            "rels": [r for r in g["rels"] if r["src"] in names and r["dst"] in names],
            "rules": [r for r in g["rules"] if set(r["applies_to"]) & set(names)],
            "instances": [i for i in g["instances"] if i["cls"] in names],
            "dimensions": g["dimensions"], "measures": g["measures"], "case_kinds": g["case_kinds"],
        }


class Neo4jGraph:
    """Same queries against Neo4j (Aura). Load once with `python -m kg.cli graph-load`."""
    name = "neo4j"

    def __init__(self):
        from neo4j import GraphDatabase
        uri, extra = config.NEO4J_URI, {}
        if uri.startswith(("neo4j+s://", "bolt+s://")):
            # Verify the server certificate against the OS (Windows) trust store instead of Python's
            # bundle; needed when antivirus / proxy TLS inspection adds its own root CA.
            import ssl
            import truststore
            uri = uri.replace("+s://", "://", 1)
            extra["ssl_context"] = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.driver = GraphDatabase.driver(uri, auth=(config.NEO4J_USERNAME, config.NEO4J_PASSWORD), **extra)
        self.driver.verify_connectivity()

    def run(self, cypher: str, **params) -> list[dict]:
        records, _, _ = self.driver.execute_query(cypher, params, database_=config.NEO4J_DATABASE)
        return [r.data() for r in records]

    # ---- load ----------------------------------------------------------
    def load(self, ont: ontology.Ontology) -> dict:
        g = graph_rows(ont)
        self.run("MATCH (n) WHERE n:Class OR n:Property OR n:Rule OR n:Instance OR n:Dimension "
                 "OR n:Measure OR n:CaseKind DETACH DELETE n")
        self.run("CREATE CONSTRAINT kg_class_name IF NOT EXISTS FOR (c:Class) REQUIRE c.name IS UNIQUE")
        self.run("CREATE CONSTRAINT kg_instance_uid IF NOT EXISTS FOR (i:Instance) REQUIRE i.uid IS UNIQUE")
        self.run("UNWIND $rows AS c CREATE (:Class {name: c.name, table: c.table, description: c.description, "
                 "key: c.key, aliases: c.aliases})", rows=g["classes"])
        self.run("UNWIND $rows AS p MATCH (c:Class {name: p.cls}) "
                 "CREATE (c)-[:HAS_PROPERTY]->(:Property {id: p.id, name: p.name, type: p.type, "
                 "required: p.required, allowed: p.allowed, pattern: p.pattern})", rows=g["props"])
        self.run("UNWIND $rows AS r MATCH (a:Class {name: r.src}), (b:Class {name: r.dst}) "
                 "CREATE (a)-[:REFERENCES {name: r.name, fields: r.fields, required: r.required}]->(b)",
                 rows=g["rels"])
        self.run("UNWIND $rows AS r CREATE (x:Rule {id: r.id, text: r.text}) WITH x, r "
                 "UNWIND r.applies_to AS cn MATCH (c:Class {name: cn}) CREATE (x)-[:CONSTRAINS]->(c)",
                 rows=g["rules"])
        for cname in ont.classes:
            rows = [i for i in g["instances"] if i["cls"] == cname]
            if rows:
                assert _LABEL.match(cname)
                self.run(f"UNWIND $rows AS row MATCH (c:Class {{name: $cls}}) "
                         f"CREATE (i:Instance:{cname} {{uid: row.uid, key: row.key, label: row.label}}) "
                         f"SET i += row.flat CREATE (i)-[:INSTANCE_OF]->(c)", rows=rows, cls=cname)
        for rel in {e["rel"] for e in g["instance_edges"]}:
            assert _LABEL.match(rel)
            self.run(f"UNWIND $rows AS e MATCH (a:Instance {{uid: e.a}}), (b:Instance {{uid: e.b}}) "
                     f"CREATE (a)-[:{rel}]->(b)", rows=[e for e in g["instance_edges"] if e["rel"] == rel])
        self.run("UNWIND $rows AS d CREATE (x:Dimension {name: d.name, values: d.values}) WITH x, d "
                 "MATCH (p:Property {id: d.name}) CREATE (x)-[:ON_PROPERTY]->(p)", rows=g["dimensions"])
        self.run("UNWIND $rows AS m CREATE (:Measure {name: m.name, description: m.description, "
                 "eligible: m.eligible})", rows=g["measures"])
        self.run("UNWIND $rows AS k CREATE (:CaseKind {name: k.name, description: k.description})",
                 rows=g["case_kinds"])
        counts = self.run("MATCH (n) WHERE n:Class OR n:Property OR n:Rule OR n:Instance OR n:Dimension "
                          "OR n:Measure OR n:CaseKind RETURN count(n) AS nodes")[0]
        rels = self.run("MATCH (a)-[r]->(b) WHERE (a:Class OR a:Property OR a:Rule OR a:Instance OR a:Dimension) "
                        "RETURN count(r) AS relationships")[0]
        return {**counts, **rels}

    # ---- retrieval -----------------------------------------------------
    def all_classes(self) -> list[dict]:
        return self.run("MATCH (c:Class) RETURN c.name AS name, c.aliases AS aliases")

    def all_instances(self) -> list[dict]:
        return self.run("MATCH (i:Instance)-[:INSTANCE_OF]->(c:Class) RETURN c.name AS cls, i.key AS key")

    def closure(self, seeds: list[str]) -> list[str]:
        rows = self.run("MATCH (s:Class) WHERE s.name IN $seeds "
                        "MATCH (s)-[:REFERENCES*0..10]->(d:Class) RETURN DISTINCT d.name AS name", seeds=seeds)
        return sorted(r["name"] for r in rows)

    def details(self, names: list[str]) -> dict:
        props = self.run("MATCH (c:Class)-[:HAS_PROPERTY]->(p:Property) WHERE c.name IN $n "
                         "RETURN c.name AS cls, p.name AS name, p.type AS type, p.required AS required, "
                         "p.allowed AS allowed ORDER BY p.id", n=names)
        rels = self.run("MATCH (a:Class)-[r:REFERENCES]->(b:Class) WHERE a.name IN $n AND b.name IN $n "
                        "RETURN a.name AS src, b.name AS dst, r.name AS name, r.fields AS fields", n=names)
        rules = self.run("MATCH (r:Rule)-[:CONSTRAINS]->(c:Class) WHERE c.name IN $n "
                         "RETURN DISTINCT r.id AS id, r.text AS text ORDER BY id", n=names)
        inst = self.run("MATCH (i:Instance)-[:INSTANCE_OF]->(c:Class) WHERE c.name IN $n "
                        "RETURN c.name AS cls, i.key AS key, i.label AS label ORDER BY i.uid", n=names)
        dims = self.run("MATCH (d:Dimension) RETURN d.name AS name, d.values AS values ORDER BY name")
        meas = self.run("MATCH (m:Measure) RETURN m.name AS name, m.description AS description, "
                        "m.eligible AS eligible ORDER BY name")
        kinds = self.run("MATCH (k:CaseKind) RETURN k.name AS name, k.description AS description ORDER BY name")
        return {"props": props, "rels": rels, "rules": rules, "instances": inst,
                "dimensions": dims, "measures": meas, "case_kinds": kinds}


def get_backend(prefer_neo4j: bool = True):
    ont = ontology.load()
    if prefer_neo4j and config.NEO4J_URI and config.NEO4J_PASSWORD:
        return Neo4jGraph()
    return LocalGraph(ont)


# ---------------------------------------------------------------- retrieval
def _mentions(text: str, term: str) -> bool:
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, re.I) is not None


def retrieve(fdd_text: str, backend=None) -> GraphContext:
    backend = backend or get_backend()
    matched: dict[str, list[str]] = {}
    for c in backend.all_classes():
        hits = [a for a in (c["aliases"] or []) if _mentions(fdd_text, a)]
        if hits:
            matched[c["name"]] = hits
    for i in backend.all_instances():
        if len(i["key"]) >= 2 and _mentions(fdd_text, i["key"]):
            matched.setdefault(i["cls"], []).append(i["key"])
    seeds = sorted(matched)
    names = backend.closure(seeds)
    d = backend.details(names)

    ont = ontology.load()
    props: dict[str, list[dict]] = {}
    for p in d["props"]:
        props.setdefault(p["cls"], []).append(p)
    instances: dict[str, list[dict]] = {}
    for i in d["instances"]:
        instances.setdefault(i["cls"], []).append(i)
    refs = [{"from": r["src"], "to": r["dst"], "name": r["name"]} for r in d["rels"]]
    rules = [{"id": r["id"], "text": r["text"]} for r in d["rules"]]
    rules.sort(key=lambda r: r["id"])
    return GraphContext(
        backend=backend.name, seeds=seeds, classes=names, load_order=ont.load_order(set(names)),
        properties=props, references=refs, rules=rules, instances=instances,
        dimensions=d["dimensions"], measures=d["measures"], case_kinds=d["case_kinds"], matched_terms=matched,
    )
