# test_api.py
import numpy as np
import pytest
from fastapi.testclient import TestClient

import app_api

KEY = "test-key-123"
PATIENT = {
    "age": 80,
    "is_female": True,
    "total_visits": 5,
    "inpatient_visits": 1,
}


class FakeModel:
    """Probability = total_visits / 100, predicted death when >= 0.5."""

    def predict_proba(self, frame):
        p = (frame["total_visits"] / 100).clip(0, 1).to_numpy()
        return np.column_stack([1 - p, p])

    def predict(self, frame):
        return (self.predict_proba(frame)[:, 1] >= 0.5).astype(int)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_KEY", KEY)
    monkeypatch.setattr(app_api, "load_latest_model", lambda: (FakeModel(), "run123"))
    app_api.state.__init__()
    with TestClient(app_api.app) as c:
        yield c


def _post(client, path, body, key=KEY):
    return client.post(path, json=body, headers={"X-API-Key": key} if key else {})


def test_health_reports_loaded_model(client):
    assert client.get("/health").json() == {
        "status": "healthy",
        "horizon": "12 months",
        "model_loaded": True,
        "model_run_id": "run123",
        "detail": None,
    }


def test_predict_one(client):
    r = _post(client, "/predict", {**PATIENT, "total_visits": 70})
    assert r.status_code == 200
    assert r.json() == {
        "predicted_mortality": 1,
        "mortality_probability": 0.7,
        "reasons": [],  # the fake model can't be explained
    }


def test_predict_batch_keeps_order_and_reports_run(client):
    patients = [{**PATIENT, "total_visits": v} for v in (10, 90, 30)]
    r = _post(client, "/predict/batch", {"patients": patients})
    body = r.json()
    assert body["model_run_id"] == "run123"
    assert [x["mortality_probability"] for x in body["results"]] == [0.1, 0.9, 0.3]


@pytest.mark.parametrize("key", [None, "wrong"])
def test_bad_or_missing_key_is_rejected(client, key):
    assert _post(client, "/predict", PATIENT, key=key).status_code == 403


def test_server_without_api_key_refuses(client, monkeypatch):
    monkeypatch.delenv("API_KEY")
    r = _post(client, "/predict", PATIENT)
    assert r.status_code == 503
    assert "API_KEY" in r.json()["detail"]


def test_validation_rejects_negative_and_empty_batch(client):
    assert _post(client, "/predict", {**PATIENT, "total_visits": -1}).status_code == 422
    assert _post(client, "/predict/batch", {"patients": []}).status_code == 422


def test_no_model_gives_503_with_reason(monkeypatch):
    monkeypatch.setenv("API_KEY", KEY)

    def fail():
        raise RuntimeError("No finished run")

    monkeypatch.setattr(app_api, "load_latest_model", fail)
    app_api.state.__init__()
    with TestClient(app_api.app) as c:
        health = c.get("/health").json()
        assert health["model_loaded"] is False
        assert "No finished run" in health["detail"]
        r = _post(c, "/predict", PATIENT)
        assert r.status_code == 503
        assert "No finished run" in r.json()["detail"]


def test_reload_picks_up_new_model(client, monkeypatch):
    monkeypatch.setattr(app_api, "load_latest_model", lambda: (FakeModel(), "run456"))
    assert _post(client, "/reload", {}).json()["model_run_id"] == "run456"


def test_conditions_are_listed_and_accepted(client):
    conditions = client.get("/conditions").json()
    assert {"field": "has_diabetes", "label": "Diabetes"} in conditions
    r = _post(client, "/predict", {**PATIENT, "has_heart_failure": True})
    assert r.status_code == 200


def test_fields_are_optional_and_listed(client):
    assert _post(client, "/predict", {"total_visits": 10}).status_code == 200
    fields = {f["field"] for f in client.get("/features").json()}
    assert {"age", "inpatient_visits", "distinct_drugs"} <= fields


def test_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Medicare Patient Mortality Risk" in r.text


def test_worklist_without_scores_says_run_update(client, monkeypatch, tmp_path):
    monkeypatch.setattr(app_api.config, "GOLD_DB", str(tmp_path / "none.duckdb"))
    r = client.get("/worklist", headers={"X-API-Key": KEY})
    assert r.status_code == 404
    assert "Update" in r.json()["detail"]


def test_worklist_needs_key(client):
    assert client.get("/worklist").status_code == 403
    assert client.get("/patients/1").status_code == 403


def test_predicted_mortality_follows_the_high_risk_threshold(client):
    patients = [{**PATIENT, "total_visits": v} for v in (10, 90)]  # 10% and 90%
    results = _post(client, "/predict/batch", {"patients": patients}).json()["results"]
    assert [r["predicted_mortality"] for r in results] == [0, 1]


def test_page_and_its_styling_are_served_locally(client):
    page = client.get("/")
    assert page.status_code == 200 and "/static/tailwind-browser.js" in page.text
    assert "cdn." not in page.text  # works on networks without internet access
    assert client.get("/static/tailwind-browser.js").status_code == 200
