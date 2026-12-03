"""Pipeline steps as plain functions, shared by the CLI (kg/cli.py) and the API (/api/pipeline/*).

context -> plan -> generate -> load -> verify. Each step writes its output to outputs/ and returns a dict.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from kg import config, graph_store, vector_store
from kg.generator import generate
from kg.loader import LoadError, load
from kg.planner import DataPlan, plan_offline, plan_with_llm

OUT = config.OUTPUTS
SAMPLE_FDD = config.ROOT / "fdd" / "obbba_fdd.md"


def write(name: str, data) -> Path:
    OUT.mkdir(exist_ok=True)
    p = OUT / name
    p.write_text(data if isinstance(data, str) else json.dumps(data, indent=2, default=str), encoding="utf-8")
    return p


def read(name: str) -> dict:
    p = OUT / name
    if not p.exists():
        raise FileNotFoundError(f"{name} not found; run the previous step first")
    return json.loads(p.read_text(encoding="utf-8"))


def context(fdd_text: str, offline: bool = False, local_graph: bool = False, k: int = 4) -> dict:
    backend = graph_store.get_backend(prefer_neo4j=not local_graph)
    ctx = graph_store.retrieve(fdd_text, backend)
    chunks, method = vector_store.search(fdd_text, k=k, use_embeddings=False if offline else None)
    write("context.md", f"# Context\n\n## Graph RAG\nmatched terms: {ctx.matched_terms}\n\n```\n"
                        f"{ctx.to_prompt()}\n```\n\n## Vector RAG ({method})\n\n" + vector_store.to_prompt(chunks))
    return {"ctx": ctx, "chunks": chunks, "summary": {
        "graph_backend": ctx.backend, "seeds": ctx.seeds, "load_order": ctx.load_order,
        "rules": [r["id"] for r in ctx.rules], "kb_method": method,
        "kb_chunks": [{"label": c.label, "score": c.score} for c in chunks]}}


def plan(fdd_text: str, offline: bool = False, local_graph: bool = False, k: int = 4) -> dict:
    c = context(fdd_text, offline, local_graph, k)
    ctx, chunks = c["ctx"], c["chunks"]
    if offline or not config.OPENAI_API_KEY:
        p, meta = plan_offline(ctx, fdd_text)
        meta["note"] = "offline: cached plan" if offline else "OPENAI_API_KEY not set: cached plan"
    else:
        p, meta = plan_with_llm(fdd_text, ctx, vector_store.to_prompt(chunks))
    meta.update({"graph_backend": ctx.backend, "load_order": ctx.load_order,
                 "kb_chunks": [ch.label for ch in chunks]})
    saved = {"plan": p.model_dump(), "meta": meta}
    write("plan.json", saved)
    return {**saved, "context": c["summary"]}


def generate_dataset() -> dict:
    saved = read("plan.json")
    ds = generate(DataPlan.model_validate(saved["plan"]), saved["meta"]["load_order"])
    write("dataset.json", ds)
    return {"summary": ds["summary"], "actions": ds["actions"], "warnings": ds["warnings"],
            "targets": ds["targets"]}


def load_dataset(client, where: str) -> dict:
    ds = read("dataset.json")
    try:
        report = load(client, ds)
    except LoadError as e:
        write("load_report.json", e.report)
        return {**e.report, "where": where, "error": str(e)}
    report["where"] = where
    write("load_report.json", report)
    return report


def verify(db_path: Path) -> dict:
    """Run tests/test_db_verification.py against db_path; return counts and failures."""
    with tempfile.TemporaryDirectory() as tmp:
        junit = Path(tmp) / "verify.xml"
        t0 = time.perf_counter()
        proc = subprocess.run([sys.executable, "-m", "pytest", "tests/test_db_verification.py", "-q",
                               f"--junitxml={junit}"], cwd=config.ROOT, capture_output=True, text=True,
                              env={**os.environ, "DB_PATH": str(db_path), "OUTPUTS_DIR": str(OUT)})
        result = {"exit_code": proc.returncode, "seconds": round(time.perf_counter() - t0, 2),
                  "passed": 0, "failed": 0, "skipped": 0, "failures": [], "checks": []}
        if not junit.exists():
            result["error"] = proc.stdout[-2000:] + proc.stderr[-2000:]
            return result
        for case in ET.parse(junit).getroot().iter("testcase"):
            name = case.get("name")
            fail = case.find("failure")
            if fail is None:
                fail = case.find("error")
            if fail is not None:
                result["failed"] += 1
                result["failures"].append({"check": name, "message": (fail.get("message") or "")[:500]})
                status = "failed"
            elif case.find("skipped") is not None:
                result["skipped"] += 1
                status = "skipped"
            else:
                result["passed"] += 1
                status = "passed"
            result["checks"].append({"check": name, "status": status})
    write("verify.json", result)
    return result
