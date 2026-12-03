"""Pipeline endpoints, offline (no OpenAI, no Neo4j), against a temporary DB."""
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from kg import pipeline

OFFLINE = {"offline": True, "local_graph": True}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # write plan/dataset/reports to a temp folder, so tests never overwrite the real outputs/
    monkeypatch.setattr(pipeline, "OUT", tmp_path / "outputs")
    return TestClient(create_app(tmp_path / "pipeline_test.db"))


def test_home_page_and_sample_fdd(client):
    assert "Payroll KG Data" in client.get("/").text
    assert "BR-01" in client.get("/api/pipeline/sample-fdd").text


def test_context(client):
    r = client.post("/api/pipeline/context", json=OFFLINE)
    assert r.status_code == 200
    assert r.json()["graph_backend"] == "local" and "EarningEntry" in r.json()["load_order"]


def test_run_all_offline(client):
    r = client.post("/api/pipeline/run", json=OFFLINE)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["verify"]["failed"] == 0 and body["verify"]["passed"] > 50
    assert body["generate"]["summary"]["Employee"] == 20
    assert all(s["status"] < 300 for s in body["load"]["steps"])
    assert client.get("/api/pipeline/outputs/plan.json").status_code == 200


def test_steps_one_by_one(client):
    assert client.post("/api/pipeline/plan", json=OFFLINE).status_code == 200
    assert client.post("/api/pipeline/generate").status_code == 200
    assert client.post("/api/pipeline/load").json().get("error") is None
    assert client.post("/api/pipeline/verify").json()["failed"] == 0


def test_unknown_output_file_is_404(client):
    assert client.get("/api/pipeline/outputs/secrets.env").status_code == 404


def test_planned_dataset_before_load(client):
    assert client.get("/api/pipeline/dataset").status_code == 409          # nothing generated yet
    assert client.post("/api/pipeline/plan", json=OFFLINE).status_code == 200
    assert client.post("/api/pipeline/generate").status_code == 200
    tables = {t["class"]: t for t in client.get("/api/pipeline/dataset").json()["tables"]}
    emp = tables["Employee"]
    assert emp["request"] == "POST /api/employee/bulk?skip_existing=true" and emp["new"] and not emp["existing"]
    assert tables["PayCalendar"]["actions"][0]["body"]["skip_existing"] is True
    client.post("/api/pipeline/load")
    emp = {t["class"]: t for t in client.get("/api/pipeline/dataset").json()["tables"]}["Employee"]
    assert not emp["new"] and len(emp["existing"]) == emp["total"]       # after Load: all skipped next time
