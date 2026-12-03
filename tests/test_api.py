"""API contract tests for the ontology-generated routes (temporary DB, no server needed)."""
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from kg import ontology

ONT = ontology.load()


@pytest.fixture()
def client(tmp_path):
    c = TestClient(create_app(tmp_path / "api_test.db"))
    for cls in ("SOC", "Department", "Location", "PayGroup", "JobCode"):
        rows = ONT.instances(cls)
        if cls == "SOC":
            rows = sorted(rows, key=lambda r: r.get("parent_code") is not None)
        assert c.post(f"/api/{ONT.classes[cls].table}/bulk", json=rows).status_code == 201
    return c


EMP = {"emplid": "KU0001", "first_name": "Ava", "last_name": "Testa", "hire_date": "2020-01-15"}
JOB = {"emplid": "KU0001", "empl_rcd": 0, "jobcode": "WTR01", "dept_id": "FNB", "location_id": "NYC",
       "paygroup_id": "BW1", "flsa_status": "NONEXEMPT", "comp_frequency": "HOURLY", "comp_rate": 12.5,
       "std_hours": 40}


def test_every_class_has_routes(client):
    paths = set(client.get("/openapi.json").json()["paths"])
    for c in ONT.classes.values():
        assert f"/api/{c.table}" in paths and f"/api/{c.table}/{{item_id}}" in paths


def test_create_get_update_delete(client):
    r = client.post("/api/employee", json=EMP)
    assert r.status_code == 201
    emp_id = r.json()["id"]
    assert client.get(f"/api/employee/{emp_id}").json()["emplid"] == "KU0001"
    r = client.put(f"/api/employee/{emp_id}", json={**EMP, "last_name": "Changed"})
    assert r.status_code == 200 and r.json()["last_name"] == "Changed"
    assert client.delete(f"/api/employee/{emp_id}").status_code == 204
    assert client.get(f"/api/employee/{emp_id}").status_code == 404


def test_duplicate_business_key_is_409(client):
    client.post("/api/employee", json=EMP)
    r = client.post("/api/employee", json=EMP)
    assert r.status_code == 409 and r.json()["detail"]["error"] == "duplicate"


@pytest.mark.parametrize("bad", [
    {"flsa_status": "PARTTIME"},   # not an allowed value
    {"comp_rate": 0},              # below min
    {"empl_rcd": -1},              # below min
    {"bonus": 100},                # property not in the ontology
])
def test_invalid_job_is_422(client, bad):
    client.post("/api/employee", json=EMP)
    assert client.post("/api/job", json={**JOB, **bad}).status_code == 422


def test_missing_required_is_422(client):
    body = dict(EMP)
    body.pop("hire_date")
    assert client.post("/api/employee", json=body).status_code == 422


def test_bad_pattern_is_422(client):
    assert client.post("/api/employee", json={**EMP, "emplid": "E1"}).status_code == 422


def test_missing_reference_is_409_with_relation(client):
    client.post("/api/employee", json=EMP)
    r = client.post("/api/job", json={**JOB, "paygroup_id": "XX9"})
    assert r.status_code == 409
    assert r.json()["detail"]["relation"] == "PAID_IN"


def test_delete_referenced_row_is_409(client):
    pg = client.get("/api/pay_group", params={"paygroup_id": "BW1"}).json()["items"][0]
    client.post("/api/employee", json=EMP)
    client.post("/api/job", json=JOB)
    assert client.delete(f"/api/pay_group/{pg['id']}").status_code == 409


def test_bulk_is_all_or_nothing(client):
    rows = [EMP, {**EMP, "emplid": "KU0002"}, {**EMP, "emplid": "KU0001"}]  # third is a duplicate
    r = client.post("/api/employee/bulk", json=rows)
    assert r.status_code == 409 and r.json()["detail"]["row"] == 2
    assert client.get("/api/employee").json()["total"] == 0


def test_list_filter(client):
    r = client.get("/api/soc", params={"tipped": 1})
    assert {i["soc_code"] for i in r.json()["items"]} == {"35-3031", "35-3011", "39-5012"}


@pytest.mark.parametrize("pg,count", [("BW1", 26), ("SM1", 24)])
def test_generate_pay_calendar(client, pg, count):
    r = client.post("/api/actions/generate-pay-calendar", json={"paygroup_id": pg, "year": 2026})
    assert r.status_code == 201 and r.json()["inserted"] == count
    assert r.json()["first_check_date"].startswith("2026-01")
    again = client.post("/api/actions/generate-pay-calendar", json={"paygroup_id": pg, "year": 2026})
    assert again.status_code == 409


def test_generate_pay_calendar_unknown_group_is_404(client):
    assert client.post("/api/actions/generate-pay-calendar",
                       json={"paygroup_id": "NOPE", "year": 2026}).status_code == 404


def test_bulk_skip_existing_keeps_rows(client):
    """Load keeps existing data: rows already in the table are skipped, not replaced or deleted."""
    gbb = {"paygroup_id": "GBB", "name": "Monthly salaried", "frequency": "MONTHLY"}
    assert client.post("/api/pay_group", json=gbb).status_code == 201
    new = {"paygroup_id": "BW9", "name": "Biweekly test", "frequency": "BIWEEKLY"}
    clash = {**gbb, "name": "Generated name"}
    r = client.post("/api/pay_group/bulk?skip_existing=true", json=[clash, new])
    assert r.status_code == 201 and r.json() == {"inserted": 1, "skipped": 1}
    got = client.get("/api/pay_group", params={"paygroup_id": "GBB"}).json()["items"]
    assert len(got) == 1 and got[0]["name"] == "Monthly salaried"
    assert client.post("/api/pay_group/bulk", json=[clash]).status_code == 409  # default: duplicates still rejected


def test_generate_pay_calendar_skip_existing(client):
    body = {"paygroup_id": "SM1", "year": 2026}
    assert client.post("/api/actions/generate-pay-calendar", json=body).json()["inserted"] == 24
    r = client.post("/api/actions/generate-pay-calendar", json={**body, "skip_existing": True})
    assert r.status_code == 201 and r.json()["inserted"] == 0 and r.json()["skipped"] == 24
