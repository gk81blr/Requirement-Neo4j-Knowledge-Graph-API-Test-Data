"""Command line.

  python -m kg.cli schema   [--source FILE]          ontology read from the database (db/schema.sql or a .db file)
  python -m kg.cli graph-load                      load ontology + taxonomy into Neo4j (needs NEO4J_* in .env)
  python -m kg.cli context  --fdd fdd/obbba_fdd.md  show graph RAG + vector RAG context
  python -m kg.cli plan     --fdd fdd/obbba_fdd.md  LLM data plan  -> outputs/plan.json   (--offline: cached plan)
  python -m kg.cli generate                         plan -> rows   -> outputs/dataset.json
  python -m kg.cli load     [--api URL]             rows -> API    -> outputs/load_report.json (default: in-process API)
  python -m kg.cli verify                           pytest DB verification
  python -m kg.cli all      --fdd fdd/obbba_fdd.md  plan + generate + load + verify
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from kg import config, graph_store, ontology, pipeline

OUT = config.OUTPUTS


def cmd_graph_load(args) -> None:
    if not (config.NEO4J_URI and config.NEO4J_PASSWORD):
        sys.exit("Set NEO4J_URI, NEO4J_USERNAME and NEO4J_PASSWORD in .env first.")
    g = graph_store.Neo4jGraph()
    print("Neo4j loaded:", g.load(ontology.load()))


def cmd_schema(args) -> None:
    """Show what the ontology reads from the database, and which tables have no semantics yet."""
    ont = ontology.load(Path(args.source) if args.source else None)
    print(f"source: {ont.source}")
    for name in ont.load_order():
        c = ont.classes[name]
        rels = ", ".join(f"{r.name}->{r.dst}" for r in ont.outgoing(name)) or "-"
        note = "" if c.description else "   (no semantics yet: add it to ontology/semantics.yaml)"
        print(f"  {name:<13} {c.table:<14} key={','.join(c.key):<18} {len(c.props)} columns  refs: {rels}{note}")
    print(f"{len(ont.classes)} tables, {len(ont.relations)} foreign keys, {len(ont.rules)} rules: semantics match the database")


def cmd_context(args):
    c = pipeline.context(Path(args.fdd).read_text(encoding="utf-8"), args.offline, args.local_graph, args.k)
    s = c["summary"]
    print(f"graph backend={s['graph_backend']} seeds={s['seeds']}")
    print(f"load order: {' -> '.join(s['load_order'])}")
    print(f"kb chunks ({s['kb_method']}): " + ", ".join(f"{k['label']} {k['score']}" for k in s["kb_chunks"]))


def cmd_plan(args) -> None:
    r = pipeline.plan(Path(args.fdd).read_text(encoding="utf-8"), args.offline, args.local_graph, args.k)
    s, plan, meta = r["context"], r["plan"], r["meta"]
    print(f"graph backend={s['graph_backend']}  kb={s['kb_method']}")
    print(f"load order: {' -> '.join(s['load_order'])}")
    print(f"plan -> {OUT / 'plan.json'}  ({len(plan['dimensions'])} dimensions, "
          f"{sum(len(b['values']) for b in plan['boundaries'])} boundary values, "
          f"{len(plan['special_cases'])} special cases)")
    for key in ("note", "dropped"):
        if meta.get(key):
            print(f"{key}:", meta[key])
    if plan["not_covered"]:
        print("not covered:", plan["not_covered"])


def cmd_generate(args) -> None:
    r = pipeline.generate_dataset()
    print(f"dataset -> {OUT / 'dataset.json'}  {r['summary']}  actions={len(r['actions'])}")
    for w in r["warnings"]:
        print("warning:", w)


def cmd_load(args) -> None:
    if args.api:
        import httpx
        client, where = httpx.Client(base_url=args.api, timeout=60), args.api
    else:
        from fastapi.testclient import TestClient
        from api.app import create_app
        client, where = TestClient(create_app(config.DB_PATH)), f"in-process API, DB {config.DB_PATH}"
    report = pipeline.load_dataset(client, where)
    for s in report["steps"]:
        print(f"  {s['status']}  {s['request']:<45} rows={s['rows']:<4} {s['ms']} ms")
    if report.get("error"):
        sys.exit(f"load failed: {report['error']}")
    print(f"loaded through {where}")


def cmd_verify(args) -> None:
    r = pipeline.verify(config.DB_PATH)
    print(f"verify: {r['passed']} passed, {r['failed']} failed, {r['skipped']} skipped ({r['seconds']} s)")
    for f in r["failures"]:
        print(f"  FAILED {f['check']}: {f['message']}")
    if r.get("error"):
        print(r["error"])
    sys.exit(r["exit_code"])


def cmd_all(args) -> None:
    cmd_plan(args)
    cmd_generate(args)
    cmd_load(args)
    cmd_verify(args)


def main() -> None:
    ap = argparse.ArgumentParser(prog="kg.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("schema", "graph-load", "context", "plan", "generate", "load", "verify", "all"):
        p = sub.add_parser(name)
        if name in ("context", "plan", "all"):
            p.add_argument("--fdd", default="fdd/obbba_fdd.md")
            p.add_argument("--k", type=int, default=4)
            p.add_argument("--offline", action="store_true", help="no OpenAI calls: keyword KB search + cached plan")
            p.add_argument("--local-graph", action="store_true", help="use the ontology in memory instead of Neo4j")
        if name == "schema":
            p.add_argument("--source", default=None, help="db/schema.sql (default) or an existing SQLite .db file")
        if name in ("load", "all"):
            p.add_argument("--api", default=None, help="base URL of a running API, e.g. http://127.0.0.1:8000")
    args = ap.parse_args()
    {"schema": cmd_schema, "graph-load": cmd_graph_load, "context": cmd_context, "plan": cmd_plan, "generate": cmd_generate,
     "load": cmd_load, "verify": cmd_verify, "all": cmd_all}[args.cmd](args)


if __name__ == "__main__":
    main()
