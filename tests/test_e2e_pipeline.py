# test_e2e_pipeline.py
import gzip
import os
import pandas as pd
from ingest_bronze import build_bronze_layer
from build_silver import build_silver_layer
from build_gold import build_gold_layer
import config
import db


def _read(path, sql):
    conn = db.connect(path)
    try:
        return db.read(conn, sql)
    finally:
        conn.close()


def test_e2e_pipeline_execution(tmp_path, monkeypatch):
    temp_data_dir = tmp_path / "data"
    temp_data_dir.mkdir()

    temp_bronze = temp_data_dir / "bronze_synpuf.duckdb"
    temp_silver = temp_data_dir / "silver_synpuf.duckdb"
    temp_gold = temp_data_dir / "gold_synpuf.duckdb"

    monkeypatch.setattr(config, "DATA_DIR", str(temp_data_dir))
    monkeypatch.setattr(config, "BRONZE_DB", str(temp_bronze))
    monkeypatch.setattr(config, "SILVER_DB", str(temp_silver))
    monkeypatch.setattr(config, "GOLD_DB", str(temp_gold))

    op_data = (
        "person_id,observation_period_start_date,"
        "observation_period_end_date\n"
        "101,2023-01-01,2023-12-31\n"
        "103,2023-01-01,2023-11-30\n"
        " ,2023-01-01,2023-06-30\n"
    )
    with gzip.open(temp_data_dir / "observation_period.csv.gz", "wt") as f:
        f.write(op_data)

    vo_data = "visit_occurrence_id,person_id,care_site_id\n" "1,101,501\n" "2,101,502\n"
    with gzip.open(temp_data_dir / "visit_occurrence.csv.gz", "wt") as f:
        f.write(vo_data)

    death_data = "person_id,death_date\n103,2023-10-15\n"
    with gzip.open(temp_data_dir / "death.csv.gz", "wt") as f:
        f.write(death_data)

    build_bronze_layer()
    assert os.path.exists(temp_bronze)

    build_silver_layer()
    assert os.path.exists(temp_silver)

    df_quarantine = _read(temp_silver, "SELECT * FROM quarantine_observation_period")
    assert len(df_quarantine) == 1
    assert (
        pd.isna(df_quarantine["person_id"].iloc[0])
        or str(df_quarantine["person_id"].iloc[0]).strip() == ""
    )

    build_gold_layer()
    assert os.path.exists(temp_gold)

    df_summary = _read(temp_gold, "SELECT * FROM patient_summary ORDER BY person_id")
    assert len(df_summary) == 2

    df_summary["person_id"] = df_summary["person_id"].astype(int)

    assert df_summary.loc[df_summary["person_id"] == 101, "total_visits"].iloc[0] == 2
    assert (
        df_summary.loc[df_summary["person_id"] == 103, "has_recorded_death"].iloc[0]
        == 1
    )

    parquet_file = temp_data_dir / "patient_summary.parquet"
    assert os.path.exists(parquet_file)
    df_parquet = pd.read_parquet(parquet_file)
    assert len(df_parquet) == 2


def test_rerun_does_not_ingest_own_reports(tmp_path, monkeypatch):
    import report_audit
    from export_quarantine_metrics import export_metrics
    from generate_sample_data import generate_sample_csvs

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(config, "BRONZE_DB", str(data_dir / "bronze_synpuf.duckdb"))
    monkeypatch.setattr(config, "SILVER_DB", str(data_dir / "silver_synpuf.duckdb"))
    monkeypatch.setattr(config, "GOLD_DB", str(data_dir / "gold_synpuf.duckdb"))
    monkeypatch.setattr(report_audit, "send_email_report", lambda **kw: None)

    # Simulate a leftover report from an older version that wrote into DATA_DIR.
    data_dir.mkdir()
    (data_dir / "quarantine_metrics.csv").write_text("table,quarantined_count\n")

    for _ in range(2):
        generate_sample_csvs()
        build_bronze_layer()
        build_silver_layer()
        export_metrics()
        build_gold_layer()
        report_audit.generate_audit_report()

    conn = db.connect(config.BRONZE_DB)
    bronze_tables = set(db.tables(conn))
    conn.close()
    assert bronze_tables == {"observation_period", "visit_occurrence", "death"}

    audit = pd.read_csv(data_dir / "reports" / "pipeline_audit_report.csv")
    assert sorted(audit["domain_table"]) == [
        "death",
        "observation_period",
        "visit_occurrence",
    ]
    assert audit.set_index("domain_table")["quarantined_rows"].to_dict() == {
        "death": 0,
        "observation_period": 1,
        "visit_occurrence": 1,
    }
