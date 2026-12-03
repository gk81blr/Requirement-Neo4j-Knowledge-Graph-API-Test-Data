"""DB verification (AC-01..AC-03): compares the SQLite DB with outputs/plan.json and outputs/dataset.json.
Run after `python -m kg.cli load`. Every check comes from the ontology or the plan, nothing is FDD-specific here.
"""
import itertools
import json
import sqlite3

import pytest

from kg import config, ontology, paycal

ONT = ontology.load()
PLAN_FILE = config.OUTPUTS / "plan.json"
DATA_FILE = config.OUTPUTS / "dataset.json"

pytestmark = pytest.mark.skipif(not (DATA_FILE.exists() and config.DB_PATH.exists()),
                                reason="run `python -m kg.cli all` first")


def _json(p):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


PLAN = _json(PLAN_FILE).get("plan", {})
DATA = _json(DATA_FILE)


@pytest.fixture(scope="module")
def con():
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    yield c
    c.close()


# ---- AC-01 row counts ----------------------------------------------------------------
@pytest.mark.parametrize("cls", sorted(DATA.get("rows", {})))
def test_row_count_matches_dataset(con, cls):
    """Every generated row is in the DB (by key). Other rows, e.g. entered by hand, may also be there."""
    c = ONT.classes[cls]
    db_keys = {tuple(str(r[k]) for k in c.key) for r in con.execute(f"SELECT {','.join(c.key)} FROM {c.table}")}
    missing = [k for k in (tuple(str(row[k]) for k in c.key) for row in DATA["rows"][cls]) if k not in db_keys]
    assert not missing, f"{len(missing)} of {len(DATA['rows'][cls])} generated rows missing, e.g. {missing[:3]}"


@pytest.mark.parametrize("action", DATA.get("actions", []), ids=lambda a: a.get("paygroup_id"))
def test_pay_calendar_generated(con, action):
    """TD-07: periods of the pay group, all check dates inside the data year."""
    freq = con.execute("SELECT frequency FROM pay_group WHERE paygroup_id = ?",
                       (action["paygroup_id"],)).fetchone()[0]
    expected = paycal.periods(action["paygroup_id"], freq, action["year"])
    ids = [p["period_id"] for p in expected]
    rows = con.execute(f"SELECT period_id, check_date FROM pay_calendar WHERE period_id IN ({','.join('?' * len(ids))})"
                       " ORDER BY period_id", ids).fetchall()
    assert len(rows) == len(expected) == {"BIWEEKLY": 26, "SEMIMONTHLY": 24, "MONTHLY": 12}.get(freq, len(expected))
    assert all(r["check_date"].startswith(str(action["year"])) for r in rows)


# ---- AC-02 ontology integrity rules ----------------------------------------------------
@pytest.mark.parametrize("rule", ONT.rules, ids=lambda r: r["id"])
def test_ontology_rule(con, rule):
    bad = con.execute(rule["sql"]).fetchall()
    assert not bad, f"{rule['id']} {rule['text']} violated by {[tuple(r) for r in bad[:5]]}"


# ---- AC-03 coverage of the plan -------------------------------------------------------
def _dim_pairs():
    dims = [(d["name"], d["values"]) for d in PLAN.get("dimensions", [])]
    for (a, av), (b, bv) in itertools.combinations(dims, 2):
        for va, vb in itertools.product(av, bv):
            yield a, va, b, vb


def _sql_value(dim, value):
    cls, prop = dim.split(".")
    return int(value == "true") if ONT.classes[cls].props[prop].type == "bool" else value


@pytest.mark.parametrize("pair", list(_dim_pairs()), ids=lambda p: f"{p[0]}={p[1]}|{p[2]}={p[3]}")
def test_pairwise_combination_present(con, pair):
    """TD-01: every pair of dimension values exists on at least one job."""
    a, va, b, vb = pair
    col = ONT.profile["dimensions"]
    n = con.execute(f"SELECT COUNT(*) FROM {ONT.profile['view']} WHERE {col[a]} = ? AND {col[b]} = ?",
                    (_sql_value(a, va), _sql_value(b, vb))).fetchone()[0]
    assert n >= 1


def _boundaries():
    for b in PLAN.get("boundaries", []):
        for v in b["values"]:
            yield b["measure"], v, b.get("filing_status")


@pytest.mark.parametrize("boundary", list(_boundaries()), ids=lambda b: f"{b[0]}={b[1]}|{b[2]}")
def test_boundary_value_present(con, boundary):
    """TD-02..TD-04: the exact boundary amount exists (cent exact), on the right filing status."""
    measure, value, filing = boundary
    col = ONT.profile["measures"][measure]["column"]
    sql = f"SELECT COUNT(*) FROM {ONT.profile['view']} WHERE ROUND({col}, 2) = ROUND(?, 2)"
    args = [value]
    if filing:
        sql += " AND filing_status = ?"
        args.append(filing)
    assert con.execute(sql, args).fetchone()[0] >= 1


@pytest.mark.parametrize("case", PLAN.get("special_cases", []), ids=lambda c: c["kind"])
def test_special_case_present(con, case):
    """TD-05/TD-06: each requested special case exists in the DB."""
    check = ONT.case_kinds()[case["kind"]]["check_sql"]
    assert con.execute(check).fetchall(), f"{case['kind']} not found ({case.get('source')})"


def test_employee_count_meets_plan(con):
    assert con.execute("SELECT COUNT(*) FROM employee").fetchone()[0] >= PLAN.get("employee_count", 1)
