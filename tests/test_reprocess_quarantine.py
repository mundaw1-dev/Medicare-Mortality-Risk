# test_reprocess_quarantine.py
import pandas as pd
import config
import db
from build_silver import ROW_ID
from reprocess_quarantine import reprocess_quarantine


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SILVER_DB", str(tmp_path / "silver_synpuf.duckdb"))
    conn = db.connect(config.SILVER_DB)
    db.write(
        conn,
        pd.DataFrame(
            {
                ROW_ID: ["aaa-0", "bbb-0"],
                "person_id": ["", "abc"],
                "start": ["2023-01-01", "2023-02-01"],
            }
        ),
        "quarantine_observation_period",
    )
    conn.close()


def test_writes_corrections_file_for_quarantined_rows(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    reprocess_quarantine()

    out = pd.read_csv(
        config.corrections_dir() + "/observation_period.csv",
        dtype=str,
        keep_default_na=False,
    )
    assert sorted(out[ROW_ID]) == ["aaa-0", "bbb-0"]


def test_keeps_steward_edits_and_adds_only_new_rows(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    path = config.corrections_dir() + "/observation_period.csv"
    (tmp_path / "corrections").mkdir()
    pd.DataFrame({ROW_ID: ["aaa-0"], "person_id": ["105"]}).to_csv(path, index=False)

    reprocess_quarantine()

    out = pd.read_csv(path, dtype=str, keep_default_na=False)
    edited = out.set_index(ROW_ID)["person_id"].to_dict()
    assert edited["aaa-0"] == "105"  # steward edit preserved
    assert edited["bbb-0"] == "abc"  # newly quarantined row appended


def test_missing_silver_db_is_a_no_op(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SILVER_DB", str(tmp_path / "nonexistent.duckdb"))
    reprocess_quarantine()
    assert not (tmp_path / "corrections").exists()
