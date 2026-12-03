"""Database first: the ontology structure is read from the database; semantics.yaml must match it."""
import sqlite3

import pytest
import yaml

from kg import config, introspect, ontology

SQL = config.SCHEMA_SOURCE.read_text(encoding="utf-8")
SEM = yaml.safe_load(config.SEMANTICS_PATH.read_text(encoding="utf-8"))


def test_structure_is_read_from_the_database():
    s = introspect.from_file(config.SCHEMA_SOURCE)
    job = s.tables["job"]
    assert job.key == ["emplid", "empl_rcd"]
    assert job.columns["flsa_status"].allowed == ["EXEMPT", "NONEXEMPT"]
    assert (job.columns["std_hours"].type, job.columns["std_hours"].min, job.columns["std_hours"].max) == ("number", 1, 60)
    assert s.tables["employee"].columns["hire_date"].type == "date"
    assert s.tables["soc"].columns["tipped"].type == "bool"
    assert s.tables["soc"].columns["soc_code"].pattern == "^[0-9][0-9]-[0-9][0-9][0-9][0-9]$"
    assert "id" not in job.columns                       # surrogate key is not part of the model
    fk = next(f for f in s.tables["earning_entry"].foreign_keys if f.ref_table == "job")
    assert fk.columns == {"emplid": "emplid", "empl_rcd": "empl_rcd"} and fk.required
    assert not next(f for f in s.tables["soc"].foreign_keys).required   # parent_code is nullable


def test_glob_to_regex():
    assert introspect.glob_to_regex("KU[0-9][0-9]") == "^KU[0-9][0-9]$"
    assert introspect.glob_to_regex("a.b*?") == "^a\\.b.*.$"


def test_existing_db_file_gives_the_same_ontology(tmp_path):
    db = tmp_path / "existing.db"
    con = sqlite3.connect(db)
    con.executescript(SQL)
    con.close()
    a, b = ontology.load(), ontology.load(db)
    assert {n: (c.table, c.key, c.props) for n, c in a.classes.items()} == \
           {n: (c.table, c.key, c.props) for n, c in b.classes.items()}
    assert {(r.name, r.src, r.dst) for r in a.relations} == {(r.name, r.src, r.dst) for r in b.relations}


def test_semantics_give_names_and_meaning():
    ont = ontology.load()
    assert ont.classes["SOC"].table == "soc" and "tipped occupation" in ont.classes["SOC"].aliases
    assert {r.name for r in ont.outgoing("Job")} == {"HOLDS", "HAS_JOBCODE", "IN_DEPT", "LOCATED_IN", "PAID_IN"}
    assert ont.load_order()[-1] == "EarningEntry"


def _write(tmp_path, sem=None, sql=SQL):
    (tmp_path / "s.yaml").write_text(yaml.safe_dump(sem or SEM, sort_keys=False), encoding="utf-8")
    (tmp_path / "schema.sql").write_text(sql, encoding="utf-8")
    return tmp_path / "schema.sql", tmp_path / "s.yaml"


def test_new_table_without_semantics_gets_default_name(tmp_path):
    sql = SQL + "\nCREATE TABLE bonus_plan (id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT NOT NULL," \
                " paygroup_id TEXT NOT NULL, UNIQUE (plan_id), FOREIGN KEY (paygroup_id) REFERENCES pay_group (paygroup_id));"
    ont = ontology.load(*_write(tmp_path, sql=sql))
    c = ont.classes["BonusPlan"]
    assert c.key == ["plan_id"] and c.aliases == ["bonus plan"]
    assert [(r.name, r.dst) for r in ont.outgoing("BonusPlan")] == [("REFERENCES_PAYGROUP", "PayGroup")]


@pytest.mark.parametrize("change, message", [
    (lambda s: s["classes"].update({"Bonus": {"table": "bonus"}}), "tables not in the database"),
    (lambda s: s["relations"].update({"Job.bonus_id": "HAS_BONUS"}), "no matching foreign key"),
    (lambda s: s["rules"][0].update({"sql": "SELECT j.no_such_col FROM job j"}), "ONT-01"),
    (lambda s: s["profile"].update({"view": "v_missing"}), "profile view"),
])
def test_drift_between_semantics_and_database_fails(tmp_path, change, message):
    sem = yaml.safe_load(config.SEMANTICS_PATH.read_text(encoding="utf-8"))
    change(sem)
    with pytest.raises(ontology.DriftError, match=message):
        ontology.load(*_write(tmp_path, sem=sem))
