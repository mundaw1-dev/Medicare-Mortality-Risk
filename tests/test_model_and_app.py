# test_model_and_app.py
"""Training, the model registry, per-patient explanations and the app screens,
on a small synthetic project built in a temporary folder."""
import os

import numpy as np
import pandas as pd
import pytest

import config
import db
from features import FEATURES, LABEL

N = 600


def _features(rng, n):
    df = pd.DataFrame(0, index=range(n), columns=FEATURES, dtype=float)
    df["age"] = rng.integers(65, 95, n)
    df["inpatient_visits"] = rng.poisson(1, n)
    df["total_visits"] = rng.poisson(15, n)
    df["has_heart_failure"] = (rng.random(n) < 0.2).astype(int)
    df["is_female"] = (rng.random(n) < 0.5).astype(int)
    df["condition_count"] = df["has_heart_failure"]
    return df


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    """A trained model, scores and a small Silver database, shared by the tests."""
    root = tmp_path_factory.mktemp("project")
    mp = pytest.MonkeyPatch()
    mp.chdir(root)
    mp.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{root / 'mlflow.db'}")
    data = root / "data"
    data.mkdir()
    for name, value in {
        "DATA_DIR": str(data),
        "SILVER_DB": str(data / "silver.duckdb"),
        "GOLD_DB": str(data / "gold.duckdb"),
    }.items():
        mp.setattr(config, name, value)

    rng = np.random.default_rng(0)
    train = _features(rng, N)
    logit = -4 + 0.08 * (train["age"] - 75) + 1.5 * train["has_heart_failure"]
    train[LABEL] = (rng.random(N) < 1 / (1 + np.exp(-logit))).astype(int)
    train["as_of"] = "2009-12-31"
    train.insert(0, "person_id", range(1, N + 1))
    train.to_parquet(data / "model_training.parquet")

    score = _features(rng, 50)
    score.insert(0, "person_id", range(1, 51))
    score["as_of"] = "2010-12-31"
    conn = db.connect(config.GOLD_DB)
    db.write(conn, score, "patient_features")
    conn.close()
    conn = db.connect(config.SILVER_DB)
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 1],
                "visit_start_date": ["2009-01-05", "2010-03-01"],
                "visit_concept_id": [9201, 9202],
            }
        ),
        "visit_occurrence",
    )
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1],
                "condition_start_date": ["2009-01-05"],
                "condition_source_value": ["4280"],
            }
        ),
        "condition_occurrence",
    )
    conn.close()

    import train_optuna_mlflow

    mp.setattr(train_optuna_mlflow, "N_TRIALS", 2)
    train_optuna_mlflow.train_with_mlflow_optuna()

    import predict_to_db

    predict_to_db.score_and_export_to_gold()
    yield root
    mp.undo()


def test_training_registers_a_champion_and_saves_an_evaluation(project):
    import evaluation
    from model_store import CHAMPION, describe

    champ = describe(CHAMPION)
    assert champ["version"] == 1 and champ["as_of"] == "2009-12-31"
    assert len(champ["data_fingerprint"]) == 16  # recorded for the next comparison
    ev = evaluation.load(champ["run_id"])
    assert ev["test_patients"] == N // 5
    assert champ["test_deaths"] == ev["deaths"]
    assert abs(ev["mean_predicted"] - ev["base_rate"]) < 0.05  # calibrated
    assert len(ev["calibration"]) == evaluation.BANDS


def test_weaker_retrain_stays_challenger_until_promoted(project, monkeypatch):
    import model_store

    first = model_store.describe(model_store.CHAMPION)
    # The small test set has few deaths; allow the AUC comparison anyway.
    monkeypatch.setattr(config, "MIN_TEST_DEATHS_TO_COMPARE", 0)
    monkeypatch.setattr(
        model_store,
        "describe_run",
        # Pretend the new model is worse; the champion keeps its own figures.
        lambda run_id: first if run_id == first["run_id"] else {**first, "auc": 0.0},
    )
    import train_optuna_mlflow

    monkeypatch.setattr(train_optuna_mlflow, "N_TRIALS", 1)
    train_optuna_mlflow.train_with_mlflow_optuna()
    challenger = model_store.describe(model_store.CHALLENGER)
    assert model_store.describe(model_store.CHAMPION)["version"] == first["version"]
    assert challenger["version"] == first["version"] + 1

    model_store.promote(challenger["version"])
    assert (
        model_store.describe(model_store.CHAMPION)["version"] == challenger["version"]
    )
    assert model_store.describe(model_store.CHALLENGER) is None


def test_explanation_adds_up_to_the_patients_risk(project):
    import patient_view
    from model_store import load_latest_model, model_input

    model, run_id = load_latest_model()
    conn = db.connect(config.GOLD_DB)
    row = db.read(conn, "SELECT * FROM patient_features LIMIT 1")
    conn.close()
    risk = model.predict_proba(model_input(model, row))[0, 1]
    contrib, base = patient_view.contributions(model, run_id, row)
    assert base + contrib["points"].sum() / 100 == pytest.approx(risk, abs=1e-6)


def _app():
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    st.cache_data.clear()  # results cached by an earlier test
    st.cache_resource.clear()

    return AppTest.from_file(
        os.path.join(config.BASE_DIR, "app.py"), default_timeout=60
    ).run()


def test_app_screens_render_with_results(project):
    at = _app()
    assert not at.exception
    labels = [m.label for m in at.metric]
    assert "Living patients scored" in labels
    assert any(label.startswith("Of the") for label in labels)  # model quality
    at.button(key="FormSubmitter:score-Score patient").click().run()
    assert not at.exception
    assert any(
        m.label == "Probability of death in the next 12 months" for m in at.metric
    )
    assert any("high-risk threshold" in m.value for m in at.markdown)


def test_app_renders_on_an_empty_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path / 'mlflow.db'}")
    for name in ("DATA_DIR", "SILVER_DB", "GOLD_DB"):
        monkeypatch.setattr(config, name, str(tmp_path / f"{name}.missing"))
    at = _app()
    assert not at.exception
    assert any("No risk scores yet" in w.value for w in at.warning)


@pytest.fixture
def api(project, monkeypatch):
    from fastapi.testclient import TestClient

    import app_api

    monkeypatch.setenv("API_KEY", "k")
    app_api.state.__init__()
    with TestClient(app_api.app, headers={"X-API-Key": "k"}) as c:
        yield c


def test_worklist_lists_highest_risk_first_with_reasons(api):
    body = api.get("/worklist", params={"min_risk": 0, "limit": 10}).json()
    risks = [p["risk"] for p in body["patients"]]
    assert len(risks) == 10 and risks == sorted(risks, reverse=True)
    assert body["matching"] == 50 and body["as_of"] == "2010-12-31"
    assert all(p["reasons"] for p in body["patients"])
    assert all(r["points"] > 0 for p in body["patients"] for r in p["reasons"])


def test_review_takes_patient_off_the_list_and_is_kept(api):
    first = api.get("/worklist", params={"min_risk": 0}).json()["patients"][0]
    pid = first["person_id"]
    r = api.put(f"/patients/{pid}/review", json={"status": "contacted", "note": "GP"})
    assert r.json()["status"] == "contacted"
    body = api.get("/worklist", params={"min_risk": 0}).json()
    assert pid not in [p["person_id"] for p in body["patients"]]
    assert body["by_status"]["contacted"] == 1
    done = api.get("/worklist", params={"min_risk": 0, "status": "contacted"}).json()
    assert [p["note"] for p in done["patients"]] == ["GP"]
    api.put(f"/patients/{pid}/review", json={"status": "to_review"})  # undo
    assert api.put(f"/patients/{pid}/review", json={"status": "x"}).status_code == 422


def test_patient_detail_has_reasons_and_history(api):
    p = api.get("/patients/1").json()
    assert p["person_id"] == 1 and 0 <= p["risk"] <= 1
    assert p["reasons"] or p["reasons_lowering"]
    assert p["last_visit"] == "2010-03-01"
    assert [v["period"] for v in p["visits_by_year"]] == ["2009", "2010"]
    assert p["condition_history"][0]["condition"] == "Heart failure"
    assert api.get("/patients/999999").status_code == 404


def test_predict_explains_the_score(api):
    r = api.post("/predict", json={"age": 90, "has_heart_failure": True}).json()
    assert r["reasons"] and r["reasons"][0]["points"] > 0


def test_explain_uses_the_llm_reply_only_when_grounded(api, monkeypatch):
    import llm_explainer

    p = api.get("/patients/1").json()
    risk = f"{p['risk'] * 100:.1f}%"
    monkeypatch.setattr(
        llm_explainer,
        "_chat",
        lambda *a: f"The risk over the next 12 months is {risk}.",
    )
    r = api.get("/patients/1/explain").json()
    assert r["source"] == "llm" and r["grounded"] is True and risk in r["text"]

    monkeypatch.setattr(llm_explainer, "_chat", lambda *a: "The risk is 97.3%.")
    r = api.get("/patients/1/explain").json()
    assert r["source"] == "template" and r["unsupported_numbers"] == [97.3]


def test_worklist_by_default_lists_everyone_even_below_the_threshold(api, monkeypatch):
    monkeypatch.setattr(config, "HIGH_RISK_THRESHOLD", 0.999)  # nobody reaches it
    body = api.get("/worklist", params={"status": "all"}).json()
    risks = [p["risk"] for p in body["patients"]]
    assert body["min_risk"] == 0 and body["matching"] == 50
    assert risks and risks == sorted(risks, reverse=True)
