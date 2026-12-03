# Requirement → Neo4j Knowledge Graph → API → Test Data

> 🚧 **Work in progress.** The full pipeline runs end to end today; more features are on the way.

An FDD goes in; a **Neo4j knowledge graph** of the payroll ontology tells the LLM which tables, values and rules apply. Code generates the data, loads it through REST APIs and verifies it in the database.

Give it an FDD (here: OBBBA "no tax on tips / overtime"). It works out which payroll tables and values the FDD
needs, generates combination + boundary data, creates it through REST APIs and verifies it in the database.

```
   db/schema.sql (database first)  ──introspect──►  ontology  ◄──  ontology/semantics.yaml (meaning)
                                                       |
                         FastAPI routes + validation, Neo4j graph, load order, DB rules (SQL)
                              ^                 |
FDD ──► graph RAG (Neo4j) ────┼──► LLM planner ─┴► data plan ─► generator ─► loader ─► API ─► SQLite ─► pytest verify
    └─► vector RAG (kb/*.md) ─┘     (gpt-4o-mini, validated against the graph)
```

| Piece | File | What it does |
|---|---|---|
| Database definition | `db/schema.sql` | **Database first.** Tables, columns, types, NOT NULL, UNIQUE keys, foreign keys, CHECK allowed values / min / max / GLOB patterns, the profile view |
| Introspection | `kg/introspect.py` | Reads the structure from the database (`PRAGMA table_info / index_list / foreign_key_list` + CHECK parsing). Works on `schema.sql` or any existing SQLite `.db` (`SCHEMA_SOURCE`) |
| Semantics | `ontology/semantics.yaml` | Only what the database cannot hold: business names, descriptions, aliases, relation names, taxonomies (SOC, EarningType), reference data, rules, profile dimensions/measures, OBBBA extension |
| Ontology | `kg/ontology.py` | Structure (from the DB) + semantics. **Drift check:** loading fails if the semantics name a table, foreign key, column or view the database does not have; rule SQL must compile against the DB |
| API | `api/app.py` | CRUD + bulk routes **generated** for every class, `generate-pay-calendar` action, 409/422/404 errors |
| Graph RAG | `kg/graph_store.py` | Loads the ontology into Neo4j; for an FDD finds the entities mentioned and walks `REFERENCES` to every dependency, allowed values, rules, load order |
| Vector RAG | `kg/vector_store.py` | Chunks `kb/*.md`, OpenAI embeddings, cosine top-k |
| Planner | `kg/planner.py` | LLM returns a data plan (dimensions, boundary *limits* + filing status, special cases). Code derives just-under / at / just-over values, merges values listed as limits, sets the standard filing status. Guardrails: every name/value must exist in the graph, every limit must be stated in the FDD, two limits of one measure need different filing statuses; 1 repair retry, then drop |
| Generator | `kg/generator.py` | Deterministic pairwise combinations, boundary placement, special cases, earnings spread over pay periods |
| Loader | `kg/loader.py` | Calls the APIs in graph load order |
| Verify | `tests/test_db_verification.py` | Every generated row is in the DB, ontology rules, every pair / boundary / special case present in the DB (see below) |

## Setup (VS Code terminal, PowerShell)

```powershell
cd C:\Users\Geetanjali\edureka\payroll_kg
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # then fill OPENAI_API_KEY and the NEO4J_* values
```

## Run

```powershell
python -m kg.cli schema                     # what the ontology reads from the database (+ drift check)
python -m kg.cli schema --source data/payroll.db   # same, from an existing database file
python -m kg.cli graph-load                 # once: ontology + taxonomy -> Neo4j Aura
python -m kg.cli all                        # plan (LLM) -> generate -> load via API -> verify
python -m kg.cli all --offline --local-graph   # no OpenAI / Neo4j needed (cached plan, keyword KB search)
```

### Web page + pipeline API

```powershell
uvicorn api.app:create_app --factory --port 8000
```

- `http://127.0.0.1:8000/` : paste or open an FDD, click **Run all** (or run Plan / Generate / Load / Verify one by one).
  Shows the graph + KB context, the LLM plan (dimensions, boundaries, special cases, requirement map, repairs),
  where each boundary landed, every API call with its status, and the DB checks.
- **FDD loading**: pick a saved FDD from `fdd/` or upload `.md`, `.txt`, `.docx` or `.pdf` (saved to `fdd/`).
- **Planned data** (after Generate): pick a table and see the exact JSON the Load step will POST
  (`POST /api/<table>/bulk?skip_existing=true`, first 50 rows), with how many rows are new and which keys are
  already in the DB and will be skipped. Same data as REST: `GET /api/pipeline/dataset`.
- **Data entry tab**: every table in load order with row counts, a form (allowed values and existing keys as drop-downs), the exact request JSON, and the latest rows. PayCalendar uses the `generate-pay-calendar` action.
- `http://127.0.0.1:8000/docs` : the same as REST: `POST /api/pipeline/plan | generate | load | verify | run`
  with body `{"fdd_text": "...", "offline": false, "local_graph": false}` (empty `fdd_text` = sample FDD).

Against a real running API (two terminals):

```powershell
uvicorn api.app:create_app --factory --port 8000     # Swagger: http://127.0.0.1:8000/docs
python -m kg.cli load --api http://127.0.0.1:8000
python -m kg.cli verify
```

Tests: `pytest` (API contract, DB-first ontology + drift checks, graph/planner/generator; DB verification runs after a load).

Load keeps existing data: rows whose key is already in the DB are skipped and only new rows are added
(`POST /api/<table>/bulk?skip_existing=true`). Nothing is deleted unless you call `POST /api/admin/reset` yourself.

**Adding a table:** add it to `db/schema.sql` (or point `SCHEMA_SOURCE` at a database that has it). It appears in the
ontology, API, graph and data entry tab with a default name; add its description, aliases and relation names to
`semantics.yaml` when you want the LLM to understand it.

Outputs (in `outputs/`): `context.md` (graph + KB context sent to the LLM), `plan.json`, `dataset.json`, `load_report.json`.

## DB verification (the Verify step)

`tests/test_db_verification.py` reads `outputs/plan.json` + `outputs/dataset.json` and runs SQL against the DB.
Pass/fail comes from SQL, not from the AI.

| Check | FDD | What it proves |
|---|---|---|
| Rows loaded | AC-01 | Every generated row's key is in its table (other rows, e.g. entered by hand, may also be there) |
| Pay calendar | TD-07 | Each calendar action produced the right periods (26 / 24 / 12), check dates in the data year |
| Ontology rules | AC-02 | Each rule SQL in `semantics.yaml` returns 0 rows (e.g. ONT-03: earnings only in the job's own pay group) |
| Pairwise | TD-01 | Every pair of dimension values exists on at least one job (view `v_job_profile`) |
| Boundaries | TD-02..TD-04 | Exact just-under / at / just-over amounts exist, to the cent, on the right filing status |
| Special cases | TD-05/TD-06 | Each case kind's check SQL finds at least one employee (e.g. overtime on an EXEMPT job) |
| Employee count | | At least the number of employees the plan asked for |

Results: `outputs/verify.json`.

## Neo4j Browser queries (after graph-load)

```cypher
// the ontology: classes and how they reference each other
MATCH p=(:Class)-[:REFERENCES]->(:Class) RETURN p
// SOC taxonomy with tipped flags
MATCH p=(:Instance:SOC)-[:BROADER]->(:Instance:SOC) RETURN p
// what does EarningEntry depend on?
MATCH p=(:Class {name:'EarningEntry'})-[:REFERENCES*1..5]->(:Class) RETURN p
// which job codes are tipped occupations?
MATCH (j:Instance:JobCode)-[:HAS_SOC]->(s:Instance:SOC {tipped:true}) RETURN j.key, s.title
```

The graph-load only deletes its own labels (`Class`, `Property`, `Rule`, `Instance`, `Dimension`, `Measure`,
`CaseKind`); nodes from earlier demos stay.

## Interview line
"The database is the contract: the ontology reads its structure (tables, keys, foreign keys, allowed values) from the
DB, and a small semantics layer adds the business meaning, so the API, the Neo4j graph and the checks always match the
real schema. For a new FDD, graph RAG tells the LLM which entities and allowed values exist and in
what order to load them, vector RAG adds domain context, and the LLM only plans *what* data is needed. Code
builds it deterministically, loads it through the APIs and verifies it in the DB."
