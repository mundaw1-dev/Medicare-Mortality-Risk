# test_gold_diabetes.py
import sqlite3

import pandas as pd
import pytest

import config
from build_gold import build_gold_layer


@pytest.fixture
def silver(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", str(data))
    monkeypatch.setattr(config, "SILVER_DB", str(data / "silver.db"))
    monkeypatch.setattr(config, "GOLD_DB", str(data / "gold.db"))
    conn = sqlite3.connect(config.SILVER_DB)
    pd.DataFrame(
        {
            "person_id": [1, 2, 3],
            "observation_period_start_date": ["2008-01-01"] * 3,
            "observation_period_end_date": ["2010-12-31"] * 3,
        }
    ).to_sql("observation_period", conn, index=False)
    pd.DataFrame(
        {"visit_occurrence_id": [10], "person_id": [1], "care_site_id": [5]}
    ).to_sql("visit_occurrence", conn, index=False)
    pd.DataFrame({"person_id": [3], "death_date": ["2010-06-01"]}).to_sql(
        "death", conn, index=False
    )
    return conn


def _gold():
    conn = sqlite3.connect(config.GOLD_DB)
    try:
        return pd.read_sql_query(
            "SELECT person_id, has_diabetes, diabetes_diagnoses FROM patient_summary "
            "ORDER BY person_id",
            conn,
        ).set_index("person_id")
    finally:
        conn.close()


def test_flags_icd9_250_with_or_without_dot(silver):
    pd.DataFrame(
        {
            "person_id": [1, 1, 2, 2, 3],
            # 25000 and 250.02 = diabetes; 2500 too short-coded but still 250.x;
            # 4019 = hypertension; 52500 must not match (contains 250, wrong start)
            "condition_source_value": ["25000", "250.02", "4019", "52500", "2500"],
        }
    ).to_sql("condition_occurrence", silver, index=False)
    silver.close()

    build_gold_layer()

    gold = _gold()
    assert gold["has_diabetes"].to_dict() == {1: 1, 2: 0, 3: 1}
    assert gold.loc[1, "diabetes_diagnoses"] == 2


def test_no_condition_table_means_no_diabetes(silver):
    silver.close()
    build_gold_layer()
    assert _gold()["has_diabetes"].sum() == 0
