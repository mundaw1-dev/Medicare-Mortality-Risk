# test_features.py
"""The model's inputs must come only from before the as-of date, and the label
only from the 12 months after it."""
import pandas as pd
import pytest

import config
import db
from features import LABEL, build_model_tables


@pytest.fixture
def tables(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SILVER_DB", str(tmp_path / "silver.duckdb"))
    monkeypatch.setattr(config, "GOLD_DB", str(tmp_path / "gold.duckdb"))
    conn = db.connect(config.SILVER_DB)
    # Data runs to 2010-12-31, so training is as of 2009-12-31 (end - 365 days).
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 2, 3, 4, 5],
                "observation_period_start_date": [
                    "2008-01-01",
                    "2008-01-01",
                    "2010-03-01",  # joined after the training as-of date
                    "20080101",  # compact date format
                    "2008-01-01",
                ],
                "observation_period_end_date": [
                    "2010-06-01",
                    "2009-06-01",
                    "2010-12-31",
                    "2010-12-31",
                    "2010-08-01",  # left the data in the window, no death
                ],
            }
        ),
        "observation_period",
    )
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 2, 3, 4, 5],
                "year_of_birth": [1930, 1940, 1950, 1925, 1935],
                "gender_concept_id": [8507, 8532, 8532, 8532, 8507],
            }
        ),
        "person",
    )
    db.write(
        conn,
        pd.DataFrame({"person_id": [1, 2], "death_date": ["2010-06-01", "2009-06-01"]}),
        "death",
    )
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 1, 4, 4, 4],
                "visit_start_date": [
                    "2009-05-01",
                    "2010-03-01",  # after as-of: must not count for training
                    "20091101",  # inpatient, within the last 180 days
                    "2008-02-01",  # emergency
                    "2010-08-01",  # after training as-of; counts when scoring
                ],
                "visit_concept_id": [9202, 9201, 9201, 9203, 9202],
                "care_site_id": [10, 11, 12, 13, 14],
            }
        ),
        "visit_occurrence",
    )
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [4, 4, 4],
                "drug_exposure_start_date": ["2009-01-01", "2009-02-01", "2010-05-01"],
                "drug_concept_id": [100, 200, 300],
            }
        ),
        "drug_exposure",
    )
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 4],
                "condition_start_date": ["2009-01-01", "2010-02-01"],
                "condition_source_value": ["25000", "4280"],
            }
        ),
        "condition_occurrence",
    )
    conn.close()
    train, score = build_model_tables()
    return train.set_index("person_id"), score.set_index("person_id")


def test_training_cohort_and_label(tables):
    train, _ = tables
    # 2 died before the as-of date; 3 joined after it; 5 left the data during
    # the window, so whether they died is unknown. 1 left when they died: kept.
    assert sorted(train.index) == [1, 4]
    assert train[LABEL].to_dict() == {1: 1, 4: 0}
    assert set(train["as_of"]) == {"2009-12-31"}


def test_training_features_use_only_the_past(tables):
    train, _ = tables
    assert train.loc[1, "total_visits"] == 1  # the 2010 admission is excluded
    assert train.loc[1, "inpatient_visits"] == 0
    assert train.loc[1, "has_diabetes"] == 1
    assert train.loc[4, "inpatient_visits"] == 1
    assert train.loc[4, "er_visits"] == 1
    assert train.loc[4, "recent_visits"] == 1
    assert train.loc[4, "distinct_drugs"] == 2  # the 2010 drug is excluded
    assert train.loc[4, "has_heart_failure"] == 0  # diagnosed in 2010
    assert train.loc[4, "age"] == 2009 - 1925
    assert train.loc[4, "is_female"] == 1


def test_scoring_is_living_patients_with_all_history(tables):
    _, score = tables
    assert sorted(score.index) == [3, 4]  # not 5: no longer in the data
    assert score.loc[4, "total_visits"] == 3
    assert score.loc[4, "distinct_drugs"] == 3
    assert score.loc[4, "has_heart_failure"] == 1
    assert set(score["as_of"]) == {"2010-12-31"}


def test_written_to_gold_and_parquet(tables, tmp_path):
    conn = db.connect(config.GOLD_DB)
    names = set(db.tables(conn))
    conn.close()
    assert {"model_training", "patient_features"} <= names
    assert (tmp_path / "model_training.parquet").exists()
