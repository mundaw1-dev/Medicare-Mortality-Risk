# test_config.py
"""The settings in config.py do what they say."""
import pytest

import config
import db
from ingest_bronze import build_bronze_layer


@pytest.mark.parametrize(
    "days, text",
    [
        (365, "12 months"),
        (183, "6 months"),
        (730, "2 years"),
        (90, "3 months"),
        (100, "100 days"),
    ],
)
def test_horizon_text(monkeypatch, days, text):
    monkeypatch.setattr(config, "PREDICTION_HORIZON_DAYS", days)
    assert config.horizon_text() == text


def test_source_dir_defaults_to_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SOURCE_DIR", None)
    assert config.source_dir() == str(tmp_path)


def test_bronze_loads_from_source_dir_but_writes_to_data(tmp_path, monkeypatch):
    data, elsewhere = tmp_path / "data", tmp_path / "data_100000"
    data.mkdir()
    elsewhere.mkdir()
    (elsewhere / "person.csv").write_text("person_id\n1\n2\n3\n")
    (data / "death.csv").write_text("person_id\n9\n")  # must be ignored
    monkeypatch.setattr(config, "DATA_DIR", str(data))
    monkeypatch.setattr(config, "BRONZE_DB", str(data / "bronze.duckdb"))
    monkeypatch.setattr(config, "SOURCE_DIR", str(elsewhere))

    build_bronze_layer()

    conn = db.connect(config.BRONZE_DB)
    try:
        assert db.tables(conn) == ["person"]
        assert db.scalar(conn, "SELECT COUNT(*) FROM person")[0] == 3
    finally:
        conn.close()
