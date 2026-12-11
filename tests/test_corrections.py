# test_corrections.py
import sqlite3
import pandas as pd
import pytest
import config
import db
import run_history
from build_silver import ROW_ID, _fingerprint, build_silver_layer


@pytest.fixture
def dbs(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", str(data))
    monkeypatch.setattr(config, "BRONZE_DB", str(data / "bronze_synpuf.duckdb"))
    monkeypatch.setattr(config, "SILVER_DB", str(data / "silver_synpuf.duckdb"))
    return data


def _bronze(data, df, name="observation_period"):
    conn = db.connect(config.BRONZE_DB)
    db.write(conn, df, name)
    conn.close()


def _read(sql):
    conn = db.connect(config.SILVER_DB)
    try:
        return db.read(conn, sql)
    finally:
        conn.close()


def _write_corrections(data, rows):
    (data / "corrections").mkdir(exist_ok=True)
    pd.DataFrame(rows).to_csv(
        data / "corrections" / "observation_period.csv", index=False
    )


def test_reconciliation_table_written_and_balanced(dbs):
    _bronze(dbs, pd.DataFrame({"person_id": ["101", "", "x", None, "102"]}))
    build_silver_layer()

    recon = _read("SELECT * FROM silver_reconciliation").iloc[0]
    assert recon["bronze_rows"] == 5
    assert recon["silver_rows"] == 2
    assert recon["quarantined_rows"] == 2  # "" and "x"
    assert recon["empty_rows_dropped"] == 1  # the all-null row
    assert recon["reconciled"]


def test_fractional_person_id_is_quarantined_not_truncated(dbs):
    _bronze(dbs, pd.DataFrame({"person_id": ["101", "101.7", "102.0"]}))
    build_silver_layer()

    assert _read("SELECT person_id FROM observation_period ORDER BY person_id")[
        "person_id"
    ].tolist() == [101, 102]
    assert len(_read("SELECT * FROM quarantine_observation_period")) == 1


def test_correction_moves_quarantined_row_into_silver(dbs):
    source = pd.DataFrame({"person_id": ["", "103"], "start": ["a", "b"]})
    _bronze(dbs, source)
    row_id = _fingerprint(source).iloc[0]
    _write_corrections(dbs, [{ROW_ID: row_id, "person_id": "104"}])

    build_silver_layer()

    valid = _read("SELECT person_id, start FROM observation_period ORDER BY person_id")
    assert valid["person_id"].tolist() == [103, 104]
    assert _read("SELECT COUNT(*) n FROM quarantine_observation_period")["n"][0] == 0
    recon = _read("SELECT * FROM silver_reconciliation").iloc[0]
    assert recon["corrected_rows"] == 1
    assert recon["reconciled"]


def test_correction_survives_rebuild_and_stale_is_counted(dbs):
    source = pd.DataFrame({"person_id": ["", "103"]})
    _bronze(dbs, source)
    row_id = _fingerprint(source).iloc[0]
    _write_corrections(dbs, [{ROW_ID: row_id, "person_id": "104"}])
    build_silver_layer()
    build_silver_layer()  # second run must re-apply the same correction
    assert (
        104 in _read("SELECT person_id FROM observation_period")["person_id"].tolist()
    )

    # Source fixed upstream: the correction no longer matches anything.
    _bronze(dbs, pd.DataFrame({"person_id": ["103"]}))
    build_silver_layer()
    recon = _read("SELECT * FROM silver_reconciliation").iloc[0]
    assert recon["stale_corrections"] == 1


def test_run_history_reads_reconciliation_from_real_silver_output(dbs, monkeypatch):
    _bronze(dbs, pd.DataFrame({"person_id": ["101", ""]}))
    build_silver_layer()
    monkeypatch.setattr(config, "GOLD_DB", str(dbs / "gold_synpuf.duckdb"))

    run_id = run_history.record_run("unknown_time", 0, "6/6 Generating Report")

    conn = sqlite3.connect(config.run_history_db())
    run = pd.read_sql_query(
        "SELECT tables_total, tables_reconciled, rows_quarantined FROM pipeline_runs "
        "WHERE run_id = ?",
        conn,
        params=(run_id,),
    ).iloc[0]
    conn.close()
    assert run["tables_total"] == 1
    assert run["tables_reconciled"] == 1
    assert run["rows_quarantined"] == 1
