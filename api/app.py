"""FastAPI app whose CRUD routes are generated from the ontology (DB structure from db/schema.sql + semantics.yaml).

Run:  uvicorn api.app:create_app --factory --port 8000      (docs at /docs)

For every ontology class:
  POST   /api/<table>          create one row (201, 409 duplicate / missing reference, 422 invalid)
  POST   /api/<table>/bulk     create many rows, all or nothing
  GET    /api/<table>          list, filter by any property: ?flsa_status=EXEMPT
  GET    /api/<table>/{id}     one row
  PUT    /api/<table>/{id}     replace one row
  DELETE /api/<table>/{id}     delete (409 if another row references it)
Actions:
  POST   /api/actions/generate-pay-calendar   {paygroup_id, year}
Pipeline (FDD -> data), also used by the web page at /:
  GET    /api/pipeline/sample-fdd             the OBBBA sample FDD
  POST   /api/pipeline/context | plan | generate | load | verify | run
  GET    /api/pipeline/outputs/{name}         context.md, plan.json, dataset.json, load_report.json, verify.json
  POST   /api/admin/reset                     drop and recreate all tables (test DB only)
  GET    /api/ontology                        classes, keys, relations, load order
  GET    /api/tables                          tables open for data entry: fields, allowed values, FK options, row counts
FDD documents (fdd/ folder):
  GET    /api/fdd                             list saved FDDs
  GET    /api/fdd/{name}                      one FDD as text (.md, .txt, .docx, .pdf)
  POST   /api/fdd                             upload {name, content_base64, overwrite}
"""
import base64
import binascii
import sqlite3
import threading
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from api import db, fdd_docs
from kg import config, ontology, paycal, pipeline

STATIC = Path(__file__).parent / "static"
OUTPUT_FILES = {"context.md", "plan.json", "dataset.json", "load_report.json", "verify.json"}


def integrity_error(e: sqlite3.IntegrityError, **extra) -> HTTPException:
    """Map SQLite constraint errors to HTTP errors."""
    msg = str(e)
    if msg.startswith("UNIQUE"):
        return HTTPException(409, {"error": "duplicate", "detail": msg, **extra})
    if "FOREIGN KEY" in msg:
        return HTTPException(409, {"error": "in_use_or_missing_reference", "detail": msg, **extra})
    return HTTPException(422, {"error": "constraint", "detail": msg, **extra})


class PipelineRequest(BaseModel):
    fdd_text: Optional[str] = Field(None, description="FDD text (markdown). Empty = the OBBBA sample FDD")
    offline: bool = Field(False, description="no OpenAI calls: keyword KB search + cached plan")
    local_graph: bool = Field(False, description="ontology in memory instead of Neo4j")
    k: int = Field(4, ge=1, le=10, description="KB chunks to retrieve")


class CalendarRequest(BaseModel):
    paygroup_id: str
    year: int = Field(..., ge=2025, le=2028)
    skip_existing: bool = False  # True: periods already in the DB are kept and not inserted again


class FddUpload(BaseModel):
    name: str = Field(..., description="file name, e.g. my_fdd.docx (.md, .txt, .docx, .pdf)")
    content_base64: str = Field(..., description="file bytes, base64 encoded")
    overwrite: bool = False


def create_app(db_path: Optional[Path] = None) -> FastAPI:
    ont = ontology.load()
    con = db.connect(Path(db_path or config.DB_PATH))
    db.create_schema(con)
    lock = threading.Lock()

    app = FastAPI(title="Payroll KG data API",
                  description="CRUD routes generated from the database definition (db/schema.sql) + ontology/semantics.yaml")
    app.state.con = con
    app.state.ontology = ont
    app.state.db_path = Path(db_path or config.DB_PATH)
    busy = threading.Lock()

    def write(fn):
        """Run fn in one transaction; map SQLite constraint errors to HTTP errors."""
        with lock:
            try:
                result = fn()
                con.commit()
                return result
            except HTTPException:
                con.rollback()
                raise
            except sqlite3.IntegrityError as e:
                con.rollback()
                raise integrity_error(e)

    for cls in ont.classes.values():
        app.include_router(_router(ont, cls, con, write))

    @app.post("/api/actions/generate-pay-calendar", status_code=201, tags=["Actions"])
    def generate_pay_calendar(req: CalendarRequest):
        pg = con.execute("SELECT * FROM pay_group WHERE paygroup_id = ?", (req.paygroup_id,)).fetchone()
        if not pg:
            raise HTTPException(404, {"error": "not_found", "detail": f"pay group {req.paygroup_id}"})
        rows = paycal.periods(pg["paygroup_id"], pg["frequency"], req.year)

        def do():
            inserted = skipped = 0
            for r in rows:
                if req.skip_existing and con.execute("SELECT 1 FROM pay_calendar WHERE period_id = ?",
                                                     (r["period_id"],)).fetchone():
                    skipped += 1
                    continue
                cols = list(r)
                con.execute(f"INSERT INTO pay_calendar ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                            [r[c] for c in cols])
                inserted += 1
            return {"paygroup_id": req.paygroup_id, "year": req.year, "inserted": inserted, "skipped": skipped,
                    "first_check_date": rows[0]["check_date"], "last_check_date": rows[-1]["check_date"]}
        return write(do)

    @app.post("/api/admin/reset", tags=["Admin"])
    def reset():
        with lock:
            db.drop_schema(con)
            db.create_schema(con)
        return {"status": "reset"}

    @app.get("/api/ontology", tags=["Admin"])
    def describe():
        return {
            "load_order": ont.load_order(),
            "classes": {
                c.name: {"table": c.table, "key": c.key, "endpoint": f"/api/{c.table}",
                         "properties": {p.name: {k: v for k, v in vars(p).items() if v is not None and k != "name"}
                                        for p in c.props.values()},
                         "references": [{"relation": r.name, "to": r.dst, "fields": r.fields} for r in ont.outgoing(c.name)]}
                for c in ont.classes.values()
            },
        }

    @app.get("/api/tables", tags=["Admin"], summary="Tables open for data entry, in load order")
    def tables():
        out = []
        for name in ont.load_order():
            c = ont.classes[name]
            refs = {src: {"table": ont.classes[r.dst].table, "column": dst}
                    for r in ont.outgoing(name) for src, dst in r.fields.items()}
            fields = []
            for p in c.props.values():
                f = {k: v for k, v in vars(p).items() if v is not None}
                if p.allowed:
                    f["allowed"] = [str(a) for a in p.allowed]
                if p.name in refs:
                    ref = refs[p.name]
                    vals = con.execute(f"SELECT DISTINCT {ref['column']} FROM {ref['table']} "
                                       f"ORDER BY {ref['column']} LIMIT 500").fetchall()
                    f["ref"] = {**ref, "options": [v[0] for v in vals]}
                fields.append(f)
            out.append({"class": c.name, "table": c.table, "description": c.description,
                        "endpoint": f"/api/{c.table}", "key": c.key, "action": c.action,
                        "rows": con.execute(f"SELECT COUNT(*) FROM {c.table}").fetchone()[0],
                        "fields": fields})
        return out

    # ------------------------------------------------------------------ FDD documents
    @app.get("/api/fdd", tags=["FDD"], summary="FDD documents saved in fdd/")
    def fdd_list():
        return fdd_docs.list_docs()

    @app.get("/api/fdd/{name}", response_class=PlainTextResponse, tags=["FDD"], summary="FDD document as text")
    def fdd_read(name: str):
        try:
            return fdd_docs.read(name)
        except FileNotFoundError:
            raise HTTPException(404, {"error": "not_found", "detail": name})
        except ValueError as e:
            raise HTTPException(422, {"error": "invalid", "detail": str(e)})

    @app.post("/api/fdd", status_code=201, tags=["FDD"], summary="Upload an FDD (.md, .txt, .docx, .pdf)")
    def fdd_upload(req: FddUpload):
        try:
            data = base64.b64decode(req.content_base64, validate=True)
            name, text = fdd_docs.save(req.name, data, req.overwrite)
        except binascii.Error:
            raise HTTPException(422, {"error": "invalid", "detail": "content_base64 is not valid base64"})
        except FileExistsError:
            raise HTTPException(409, {"error": "duplicate", "detail": f"{req.name} already exists"})
        except ValueError as e:
            raise HTTPException(422, {"error": "invalid", "detail": str(e)})
        return {"name": name, "chars": len(text), "text": text}

    @app.get("/health", tags=["Admin"])
    def health():
        return {"status": "ok"}

    # ------------------------------------------------------------------ pipeline
    def step(fn):
        """One pipeline step at a time; map failures to HTTP errors."""
        if not busy.acquire(blocking=False):
            raise HTTPException(409, {"error": "busy", "detail": "a pipeline step is already running"})
        try:
            return fn()
        except HTTPException:
            raise
        except FileNotFoundError as e:
            raise HTTPException(409, {"error": "step_order", "detail": str(e)})
        except ValueError as e:
            raise HTTPException(422, {"error": "invalid", "detail": str(e)[:1000]})
        except Exception as e:  # LLM, embeddings, Neo4j
            raise HTTPException(502, {"error": type(e).__name__, "detail": str(e)[:1000]})
        finally:
            busy.release()

    def fdd(req: PipelineRequest) -> str:
        return req.fdd_text if (req.fdd_text or "").strip() else pipeline.SAMPLE_FDD.read_text(encoding="utf-8")

    def self_client(request: Request):
        """Load through this app's own HTTP routes (in-process when running under TestClient)."""
        if request.url.hostname == "testserver":
            from fastapi.testclient import TestClient
            return TestClient(app), "in-process API"
        import httpx
        return httpx.Client(base_url=str(request.base_url), timeout=120), str(request.base_url)

    def load_step(request: Request):
        client, where = self_client(request)
        return pipeline.load_dataset(client, where)

    @app.get("/api/pipeline/sample-fdd", response_class=PlainTextResponse, tags=["Pipeline"])
    def sample_fdd():
        return pipeline.SAMPLE_FDD.read_text(encoding="utf-8")

    @app.post("/api/pipeline/context", tags=["Pipeline"], summary="Graph RAG + vector RAG context for an FDD")
    def run_context(req: PipelineRequest):
        return step(lambda: pipeline.context(fdd(req), req.offline, req.local_graph, req.k)["summary"])

    @app.post("/api/pipeline/plan", tags=["Pipeline"], summary="LLM data plan (validated against the graph)")
    def run_plan(req: PipelineRequest):
        return step(lambda: pipeline.plan(fdd(req), req.offline, req.local_graph, req.k))

    @app.post("/api/pipeline/generate", tags=["Pipeline"], summary="Plan -> rows (deterministic)")
    def run_generate():
        return step(pipeline.generate_dataset)

    @app.post("/api/pipeline/load", tags=["Pipeline"], summary="Rows -> this API (adds new rows, keeps existing data)")
    def run_load(request: Request):
        return step(lambda: load_step(request))

    @app.post("/api/pipeline/verify", tags=["Pipeline"], summary="DB verification (pytest)")
    def run_verify():
        return step(lambda: pipeline.verify(app.state.db_path))

    @app.post("/api/pipeline/run", tags=["Pipeline"], summary="plan + generate + load + verify")
    def run_all(req: PipelineRequest, request: Request):
        def do():
            out = {"plan": pipeline.plan(fdd(req), req.offline, req.local_graph, req.k)}
            out["generate"] = pipeline.generate_dataset()
            out["load"] = load_step(request)
            out["verify"] = pipeline.verify(app.state.db_path) if not out["load"].get("error") else None
            out["ok"] = bool(out["verify"]) and out["verify"]["failed"] == 0 and out["verify"]["exit_code"] == 0
            return out
        return step(do)

    @app.get("/api/pipeline/dataset", tags=["Pipeline"],
             summary="Planned data: per table the exact bulk request body, and which rows are new or already in the DB")
    def planned_dataset():
        try:
            ds = pipeline.read("dataset.json")
        except FileNotFoundError as e:
            raise HTTPException(409, {"error": "step_order", "detail": str(e)})
        out = []
        for cls_name in ds["load_order"]:
            c = ont.classes[cls_name]
            rows = ds["rows"].get(cls_name, [])
            actions = [a for a in ds["actions"] if a["class"] == cls_name]
            if not rows and not actions:
                continue
            have = {tuple(str(r[k]) for k in c.key)
                    for r in con.execute(f"SELECT {','.join(c.key)} FROM {c.table}")}
            new, existing = [], []
            for r in rows:
                key = tuple(str(v) for v in (db.to_db(c, {k: r[k] for k in c.key})[k] for k in c.key))
                (existing if key in have else new).append(r)
            out.append({"class": cls_name, "table": c.table, "key": c.key,
                        "request": f"POST /api/{c.table}/bulk?skip_existing=true" if rows else None,
                        "actions": [{"request": "POST /api/actions/generate-pay-calendar",
                                     "body": {"paygroup_id": a["paygroup_id"], "year": a["year"], "skip_existing": True}}
                                    for a in actions],
                        "total": len(rows), "rows": rows, "new": new, "existing": [{k: r[k] for k in c.key} for r in existing]})
        return {"tables": out}

    @app.get("/api/pipeline/outputs/{name}", tags=["Pipeline"], summary="Raw output file of the last run")
    def output_file(name: str):
        path = pipeline.OUT / name
        if name not in OUTPUT_FILES or not path.exists():
            raise HTTPException(404, {"error": "not_found", "detail": name})
        return FileResponse(path)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def home():
        return (STATIC / "index.html").read_text(encoding="utf-8")

    return app


def _router(ont: ontology.Ontology, cls: ontology.OntClass, con: sqlite3.Connection, write) -> APIRouter:
    Model = ont.model(cls.name)
    t = cls.table
    router = APIRouter(prefix=f"/api/{t}", tags=[cls.name])

    def check_refs(row: dict) -> None:
        """Clear error naming the relation, instead of SQLite's generic FOREIGN KEY failure."""
        for r in ont.outgoing(cls.name):
            vals = [row.get(f) for f in r.fields]
            if any(v is None for v in vals):
                continue
            dst = ont.classes[r.dst]
            where = " AND ".join(f"{d} = ?" for d in r.fields.values())
            if not con.execute(f"SELECT 1 FROM {dst.table} WHERE {where}", vals).fetchone():
                raise HTTPException(409, {"error": "missing_reference", "relation": r.name, "to": r.dst,
                                          "detail": dict(zip(r.fields.values(), vals))})

    def insert(body: BaseModel) -> int:
        row = db.to_db(cls, body.model_dump())
        check_refs(row)
        cols = list(row)
        cur = con.execute(f"INSERT INTO {t} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          [row[c] for c in cols])
        return cur.lastrowid

    def get_row(item_id: int) -> dict:
        r = con.execute(f"SELECT * FROM {t} WHERE id = ?", (item_id,)).fetchone()
        if not r:
            raise HTTPException(404, {"error": "not_found", "detail": f"{t} id {item_id}"})
        return db.from_db(cls, r)

    @router.post("", status_code=201, summary=f"Create {cls.name}")
    def create(body: Model):  # type: ignore[valid-type]
        new_id = write(lambda: insert(body))
        return get_row(new_id)

    def exists(body: BaseModel) -> bool:
        row = db.to_db(cls, body.model_dump())
        where = " AND ".join(f"{k} = ?" for k in cls.key)
        return con.execute(f"SELECT 1 FROM {t} WHERE {where}", [row[k] for k in cls.key]).fetchone() is not None

    @router.post("/bulk", status_code=201, summary=f"Create many {cls.name} (all or nothing)")
    def create_bulk(body: List[Model], skip_existing: bool = False):  # type: ignore[valid-type]
        """skip_existing=true: rows whose key is already in the table are kept as they are (not updated)."""
        def do():
            inserted = skipped = 0
            for i, item in enumerate(body):
                if skip_existing and exists(item):
                    skipped += 1
                    continue
                try:
                    insert(item)
                except HTTPException as e:
                    raise HTTPException(e.status_code, {**e.detail, "row": i})
                except sqlite3.IntegrityError as e:
                    raise integrity_error(e, row=i)
                inserted += 1
            return {"inserted": inserted, "skipped": skipped}
        return write(do)

    @router.get("", summary=f"List {cls.name}")
    def list_items(request: Request, limit: int = 100, offset: int = 0):
        filters = {k: v for k, v in request.query_params.items() if k in cls.props}
        where = " AND ".join(f"{k} = ?" for k in filters) or "1 = 1"
        args = list(filters.values())
        total = con.execute(f"SELECT COUNT(*) FROM {t} WHERE {where}", args).fetchone()[0]
        rows = con.execute(f"SELECT * FROM {t} WHERE {where} ORDER BY id LIMIT ? OFFSET ?",
                           args + [min(limit, 5000), offset]).fetchall()
        return {"items": [db.from_db(cls, r) for r in rows], "total": total, "limit": limit, "offset": offset}

    @router.get("/{item_id}", summary=f"Get one {cls.name}")
    def get_one(item_id: int):
        return get_row(item_id)

    @router.put("/{item_id}", summary=f"Replace one {cls.name}")
    def replace(item_id: int, body: Model):  # type: ignore[valid-type]
        get_row(item_id)
        row = db.to_db(cls, body.model_dump())

        def do():
            check_refs(row)
            sets = ", ".join(f"{c} = ?" for c in row)
            con.execute(f"UPDATE {t} SET {sets} WHERE id = ?", list(row.values()) + [item_id])
        write(do)
        return get_row(item_id)

    @router.delete("/{item_id}", status_code=204, summary=f"Delete one {cls.name}")
    def delete(item_id: int):
        get_row(item_id)
        write(lambda: con.execute(f"DELETE FROM {t} WHERE id = ?", (item_id,)))
        return Response(status_code=204)

    return router
