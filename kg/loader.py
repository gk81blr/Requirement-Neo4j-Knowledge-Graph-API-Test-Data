"""Post a generated dataset through the API, in ontology load order. Stops at the first failure.

By default existing data is kept: rows whose key is already in the DB are skipped, only new rows are added.
reset=True drops and recreates every table first (deletes ALL data, including rows entered by hand).
"""
from __future__ import annotations

import time

from kg import ontology

BATCH = 500


class LoadError(RuntimeError):
    def __init__(self, msg: str, report: dict):
        super().__init__(msg)
        self.report = report


def load(client, dataset: dict, reset: bool = False) -> dict:
    """client: httpx.Client(base_url=...) or fastapi TestClient."""
    ont = ontology.load()
    steps: list[dict] = []
    report = {"steps": steps, "ok": False}

    def call(method: str, path: str, body, cls: str, rows: int) -> None:
        t0 = time.perf_counter()
        resp = client.request(method, path, json=body)
        step = {"class": cls, "request": f"{method} {path}", "status": resp.status_code, "rows": rows,
                "ms": round((time.perf_counter() - t0) * 1000)}
        if resp.status_code >= 300:
            step["error"] = resp.json() if resp.headers.get("content-type", "").startswith("application/json") \
                else resp.text
            steps.append(step)
            raise LoadError(f"{method} {path} -> {resp.status_code}: {step['error']}", report)
        body_out = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if path.startswith("/api/actions/"):
            step["result"] = body_out
        if isinstance(body_out, dict) and "skipped" in body_out:
            step["skipped"] = body_out["skipped"]
        steps.append(step)

    if reset:
        call("POST", "/api/admin/reset", None, "-", 0)
    for cls in dataset["load_order"]:
        table = ont.classes[cls].table
        for a in (a for a in dataset["actions"] if a["class"] == cls):
            call("POST", "/api/actions/generate-pay-calendar",
                 {"paygroup_id": a["paygroup_id"], "year": a["year"], "skip_existing": not reset}, cls, 0)
        rows = dataset["rows"].get(cls, [])
        for i in range(0, len(rows), BATCH):
            chunk = rows[i:i + BATCH]
            call("POST", f"/api/{table}/bulk" + ("" if reset else "?skip_existing=true"), chunk, cls, len(chunk))
    report["ok"] = True
    return report
