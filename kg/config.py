"""Paths and settings. Secrets come only from .env (never committed)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# Database first: the ontology structure is read from this database definition (a .sql script or an
# existing SQLite DB file); ontology/semantics.yaml adds the meaning.
SCHEMA_SOURCE = Path(os.getenv("SCHEMA_SOURCE", ROOT / "db" / "schema.sql"))
if not SCHEMA_SOURCE.is_absolute():
    SCHEMA_SOURCE = (ROOT / SCHEMA_SOURCE).resolve()
SEMANTICS_PATH = ROOT / "ontology" / "semantics.yaml"
KB_DIR = ROOT / "kb"
OUTPUTS = Path(os.getenv("OUTPUTS_DIR", ROOT / "outputs"))  # override used by tests
CACHE = ROOT / ".cache"
FIXTURES = ROOT / "fixtures"

DB_PATH = Path(os.getenv("DB_PATH", ROOT / "data" / "payroll.db"))
if not DB_PATH.is_absolute():  # relative paths are relative to the project, not the shell's folder
    DB_PATH = (ROOT / DB_PATH).resolve()
API_BASE = os.getenv("API_BASE", "http://127.0.0.1:8000")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")
EMBED_MODEL = os.getenv("EMBED_MODEL", "text-embedding-3-small")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "120"))

NEO4J_URI = os.getenv("NEO4J_URI", "")
NEO4J_USERNAME = os.getenv("NEO4J_USERNAME", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "")
NEO4J_DATABASE = os.getenv("NEO4J_DATABASE", "") or None

DATA_YEAR = int(os.getenv("DATA_YEAR", "2026"))
