# test_gold_diabetes.py
import pandas as pd
import pytest

import config
import db
from build_gold import build_gold_layer


@pytest.fixture
def silver(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", str(data))
    monkeypatch.setattr(config, "SILVER_DB", str(data / "silver.duckdb"))
    monkeypatch.setattr(config, "GOLD_DB", str(data / "gold.duckdb"))
    conn = db.connect(config.SILVER_DB)
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 2, 3],
                "observation_period_start_date": ["2008-01-01"] * 3,
                "observation_period_end_date": ["2010-12-31"] * 3,
            }
        ),
        "observation_period",
    )
    db.write(
        conn,
        pd.DataFrame(
            {"visit_occurrence_id": [10], "person_id": [1], "care_site_id": [5]}
        ),
        "visit_occurrence",
    )
    db.write(
        conn, pd.DataFrame({"person_id": [3], "death_date": ["2010-06-01"]}), "death"
    )
    return conn


def _gold():
    conn = db.connect(config.GOLD_DB, read_only=True)
    try:
        return db.read(
            conn,
            "SELECT person_id, has_diabetes FROM patient_summary ORDER BY person_id",
        ).set_index("person_id")
    finally:
        conn.close()


def test_flags_icd9_250_with_or_without_dot(silver):
    db.write(
        silver,
        pd.DataFrame(
            {
                "person_id": [1, 1, 2, 2, 3],
                # 25000 and 250.02 = diabetes; 2500 too short-coded but still
                # 250.x; 4019 = hypertension; 52500 must not match (contains 250,
                # wrong start)
                "condition_source_value": ["25000", "250.02", "4019", "52500", "2500"],
            }
        ),
        "condition_occurrence",
    )
    silver.close()

    build_gold_layer()

    gold = _gold()
    assert gold["has_diabetes"].to_dict() == {1: 1, 2: 0, 3: 1}


def test_no_condition_table_means_no_diabetes(silver):
    silver.close()
    build_gold_layer()
    assert _gold()["has_diabetes"].sum() == 0
