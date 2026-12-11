# test_silver_checks.py
"""Data-quality checks at the end of Silver: they report problems without
changing data, and only a duplicate patient stops the update."""
import pandas as pd
import pytest

import config
import db
import silver_checks
from build_silver import build_silver_layer
from ingest_bronze import build_bronze_layer


def _silver(conn, death=True):
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 2, 3],
                "year_of_birth": ["1930", "1850", "1940"],  # 2: implausible
            }
        ),
        "person",
    )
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
    if death:
        db.write(
            conn,
            pd.DataFrame({"person_id": [1], "death_date": ["2009-06-01"]}),
            "death",
        )
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 1, 1, 3, 3, 9],
                "visit_start_date": [
                    "2009-05-01",  # fine
                    "2009-06-20",  # after death, within the grace period
                    "2009-09-01",  # after death
                    "not a date",  # unreadable
                    "2011-02-01",  # outside observation
                    "2009-01-01",  # patient 9 doesn't exist
                ],
            }
        ),
        "visit_occurrence",
    )


@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "silver.duckdb"))
    yield c
    c.close()


def _found(findings):
    return {
        (f.check, f.table): (f.rows, f.example_person_id) for f in findings.itertuples()
    }


def test_checks_find_each_problem_once(conn):
    _silver(conn)
    found = _found(silver_checks.run(conn))
    assert found == {
        ("implausible_birth", "person"): (1, 2),
        ("unknown_person", "visit_occurrence"): (1, 9),
        ("unreadable_date", "visit_occurrence"): (1, 3),
        ("after_death", "visit_occurrence"): (1, 1),
        ("outside_observation", "visit_occurrence"): (2, 3),  # 2011 and patient 9
    }
    stored = db.read(conn, f"SELECT * FROM {silver_checks.CHECKS_TABLE}")
    assert len(stored) == 5 and not stored["blocking"].any()


def test_checks_change_no_data(conn):
    _silver(conn)
    silver_checks.run(conn)
    assert db.scalar(conn, "SELECT COUNT(*) FROM visit_occurrence")[0] == 6


def test_missing_tables_are_skipped(conn):
    db.write(conn, pd.DataFrame({"person_id": [1]}), "person")
    assert silver_checks.run(conn).empty


def test_report_writes_csv_and_names_blocking_findings(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    findings = pd.DataFrame(
        [
            ["duplicate_person", "person", 2, 3, 1, True],
            ["after_death", "visit_occurrence", 4, 10, 7, False],
        ],
        columns=silver_checks.COLUMNS,
    )
    blocking = silver_checks.report(findings)
    assert blocking == "person: 2 rows duplicate person"
    out = capsys.readouterr().out
    assert "[CHECK] visit_occurrence: 4 of 10 rows after death, e.g. patient 7" in out
    saved = pd.read_csv(tmp_path / "reports" / silver_checks.REPORT_CSV)
    assert len(saved) == 2


def test_report_with_nothing_found(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    assert silver_checks.report(pd.DataFrame(columns=silver_checks.COLUMNS)) == ""
    assert "nothing found" in capsys.readouterr().out


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", str(data))
    monkeypatch.setattr(config, "BRONZE_DB", str(data / "bronze.duckdb"))
    monkeypatch.setattr(config, "SILVER_DB", str(data / "silver.duckdb"))
    (data / "CDM_OBSERVATION_PERIOD.csv").write_text(
        "person_id,observation_period_start_date,observation_period_end_date\n"
        "1,2008-01-01,2010-12-31\n"
    )
    return data


def test_silver_build_stores_the_checks(pipeline):
    (pipeline / "CDM_PERSON.csv").write_text("person_id,year_of_birth\n1,1930\n")
    (pipeline / "CDM_VISIT_OCCURRENCE.csv").write_text(
        "person_id,visit_start_date\n1,2011-05-01\n"
    )
    build_bronze_layer()
    build_silver_layer()
    found = db.query_file(
        config.SILVER_DB, f"SELECT * FROM {silver_checks.CHECKS_TABLE}"
    )
    assert list(found["check"]) == ["outside_observation"]
    assert (pipeline / "reports" / silver_checks.REPORT_CSV).exists()


def test_silver_build_stops_on_a_duplicate_patient(pipeline, monkeypatch):
    # Bronze normally stops first; Silver checks again in case it didn't.
    monkeypatch.setattr("ingest_bronze._check_duplicate_people", lambda *a: None)
    (pipeline / "CDM_PERSON.csv").write_text(
        "person_id,year_of_birth\n1,1930\n1,1930\n"
    )
    build_bronze_layer()
    with pytest.raises(RuntimeError, match="duplicate person"):
        build_silver_layer()
