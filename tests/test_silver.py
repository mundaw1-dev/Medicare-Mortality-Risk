# test_silver.py
import pandas as pd
import pytest
import config
import db
from build_silver import build_silver_layer


@pytest.fixture
def dbs(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    bronze = data_dir / "bronze_synpuf.duckdb"
    silver = data_dir / "silver_synpuf.duckdb"
    monkeypatch.setattr(config, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(config, "BRONZE_DB", str(bronze))
    monkeypatch.setattr(config, "SILVER_DB", str(silver))
    return bronze, silver


def _write_bronze(bronze, tables):
    conn = db.connect(bronze)
    for name, df in tables.items():
        db.write(conn, df, name)
    conn.close()


def _read(path, sql):
    conn = db.connect(path)
    try:
        return db.read(conn, sql)
    finally:
        conn.close()


def _tables(path):
    conn = db.connect(path)
    try:
        return set(db.tables(conn))
    finally:
        conn.close()


def test_routes_invalid_person_ids_to_quarantine(dbs):
    bronze, silver = dbs
    _write_bronze(
        bronze,
        {
            "observation_period": pd.DataFrame(
                {
                    "person_id": ["101", " ", None, "abc", " 103 "],
                    "start": ["a", "b", "c", "d", "e"],
                }
            )
        },
    )

    build_silver_layer()

    valid = _read(silver, "SELECT * FROM observation_period ORDER BY person_id")
    quarantine = _read(silver, "SELECT * FROM quarantine_observation_period")

    assert valid["person_id"].tolist() == [101, 103]
    # Stored as a whole-number type, not text, so Gold joins work on numbers.
    types = _read(silver, "SELECT DISTINCT typeof(person_id) t FROM observation_period")
    assert types["t"].tolist() == ["BIGINT"]
    # Blank, null and non-numeric ids are kept for review, not dropped.
    assert len(quarantine) == 3
    assert sorted(quarantine["start"]) == ["b", "c", "d"]


def test_tables_without_person_id_pass_through(dbs):
    bronze, silver = dbs
    _write_bronze(bronze, {"concept": pd.DataFrame({"concept_id": [1, 2]})})

    build_silver_layer()

    assert len(_read(silver, "SELECT * FROM concept")) == 2
    assert "quarantine_concept" not in _tables(silver)


def test_clean_table_gets_empty_quarantine_table(dbs):
    bronze, silver = dbs
    _write_bronze(bronze, {"death": pd.DataFrame({"person_id": [1, 2]})})

    build_silver_layer()

    assert len(_read(silver, "SELECT * FROM quarantine_death")) == 0


def test_rebuild_clears_stale_quarantine(dbs):
    bronze, silver = dbs
    _write_bronze(bronze, {"death": pd.DataFrame({"person_id": ["1", ""]})})
    build_silver_layer()
    assert len(_read(silver, "SELECT * FROM quarantine_death")) == 1

    # Source fixed; the old quarantined row must not survive the rebuild.
    _write_bronze(bronze, {"death": pd.DataFrame({"person_id": ["1", "2"]})})
    build_silver_layer()
    assert len(_read(silver, "SELECT * FROM quarantine_death")) == 0


def test_rebuild_drops_tables_no_longer_in_bronze(dbs):
    bronze, silver = dbs
    _write_bronze(bronze, {"old_table": pd.DataFrame({"x": [1]})})
    build_silver_layer()

    bronze.unlink()
    _write_bronze(bronze, {"death": pd.DataFrame({"person_id": [1]})})
    build_silver_layer()

    assert "old_table" not in _tables(silver)


def test_table_name_with_dot(dbs):
    bronze, silver = dbs
    _write_bronze(bronze, {"claims.2008": pd.DataFrame({"person_id": [1]})})

    build_silver_layer()

    assert len(_read(silver, 'SELECT * FROM "claims.2008"')) == 1


def test_text_columns_get_numeric_types_but_codes_and_dates_stay_text(dbs):
    bronze, silver = dbs
    _write_bronze(
        bronze,
        {
            "condition_occurrence": pd.DataFrame(
                {
                    "person_id": ["1", "2"],
                    "visit_concept_id": ["9201", "9202"],
                    "condition_source_value": ["0389", "4019"],
                    "condition_start_date": ["20090101", "20090102"],
                }
            )
        },
    )
    build_silver_layer()
    df = _read(silver, "SELECT * FROM condition_occurrence ORDER BY person_id")
    assert df["visit_concept_id"].tolist() == [9201, 9202]
    assert df["condition_source_value"].tolist() == ["0389", "4019"]
    assert df["condition_start_date"].tolist() == ["20090101", "20090102"]


def test_missing_bronze_raises(dbs):
    with pytest.raises(FileNotFoundError):
        build_silver_layer()
