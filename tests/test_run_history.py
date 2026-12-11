# test_run_history.py
import datetime as dt
import os
import sqlite3
import time
import pandas as pd
import pytest
import config
import db
import run_history


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SILVER_DB", str(tmp_path / "silver.duckdb"))
    monkeypatch.setattr(config, "GOLD_DB", str(tmp_path / "gold.duckdb"))
    return tmp_path


def _ts(moment):
    return moment.strftime(run_history.TS_FORMAT)


def _write_outputs():
    conn = db.connect(config.SILVER_DB)
    db.write(
        conn,
        pd.DataFrame(
            {
                "table": ["person", "care_site"],
                "bronze_rows": [10, 4],
                "empty_rows_dropped": [0, 0],
                "corrected_rows": [1, 0],
                "stale_corrections": [0, 0],
                "quarantined_rows": [2, None],
                "silver_rows": [8, 4],
                "reconciled": [True, True],
            }
        ),
        "silver_reconciliation",
    )
    conn.close()
    conn = db.connect(config.GOLD_DB)
    db.write(conn, pd.DataFrame({"person_id": [1, 2, 3]}), "patient_summary")
    conn.close()


def _history(sql):
    conn = sqlite3.connect(config.run_history_db())
    try:
        return pd.read_sql_query(sql, conn)
    finally:
        conn.close()


def test_successful_run_records_headline_and_table_metrics(env):
    started = dt.datetime.now().replace(microsecond=0) - dt.timedelta(seconds=5)
    _write_outputs()

    run_id = run_history.record_run(_ts(started), 0, "6/6 Generating Report")

    run = _history("SELECT * FROM pipeline_runs").iloc[0]
    assert run["run_id"] == run_id
    assert run["status"] == "success"
    assert run["failed_step"] is None
    assert run["gold_patients"] == 3
    assert (run["tables_reconciled"], run["tables_total"]) == (2, 2)
    assert run["rows_quarantined"] == 2
    assert run["duration_seconds"] >= 5

    metrics = _history("SELECT * FROM run_table_metrics ORDER BY table_name")
    assert metrics["table_name"].tolist() == ["care_site", "person"]
    assert metrics["run_id"].unique().tolist() == [run_id]
    assert metrics.set_index("table_name").loc["person", "corrected_rows"] == 1


def test_failed_run_records_step_and_ignores_previous_runs_outputs(env):
    _write_outputs()
    old = time.time() - 3600
    for path in (config.SILVER_DB, config.GOLD_DB):
        os.utime(path, (old, old))  # outputs are from an earlier run
    started = dt.datetime.now().replace(microsecond=0)

    run_history.record_run(_ts(started), 1, "2/6 Building Bronze Layer", "x.log")

    run = _history("SELECT * FROM pipeline_runs").iloc[0]
    assert run["status"] == "failed"
    assert run["failed_step"] == "2/6 Building Bronze Layer"
    assert run["log_path"] == "x.log"
    assert pd.isna(run["gold_patients"]) and pd.isna(run["tables_total"])
    assert _history("SELECT COUNT(*) n FROM run_table_metrics")["n"][0] == 0


def test_history_accumulates_across_runs(env):
    for code in (0, 1, 0):
        run_history.record_run(_ts(dt.datetime.now()), code)
    runs = _history("SELECT run_id, status FROM pipeline_runs ORDER BY run_id")
    assert runs["status"].tolist() == ["success", "failed", "success"]
    assert runs["run_id"].tolist() == [1, 2, 3]


def test_bad_start_time_falls_back_to_now(env):
    run_history.record_run("unknown_time", 1)
    run = _history("SELECT * FROM pipeline_runs").iloc[0]
    assert run["duration_seconds"] == 0
    assert run["failed_step"] == "unknown step"


def test_report_newest_first_with_summary_and_csv(env, capsys):
    for code in (0, 1, 1):
        run_history.record_run(_ts(dt.datetime.now()), code, "3/6 Silver")

    runs = run_history.report(last=10)

    assert runs["run_id"].tolist() == [3, 2, 1]
    out = capsys.readouterr().out
    assert "success rate: 33%" in out
    assert "the last 2 run(s) failed in a row" in out
    csv = pd.read_csv(os.path.join(config.reports_dir(), "run_history.csv"))
    assert len(csv) == 3


def test_report_last_limits_rows(env):
    for _ in range(5):
        run_history.record_run(_ts(dt.datetime.now()), 0)
    assert len(run_history.report(last=2)) == 2


def test_report_with_no_history(env, capsys):
    assert run_history.report().empty
    assert "No runs recorded yet" in capsys.readouterr().out


def test_cli_record_then_report(env, capsys):
    started = _ts(dt.datetime.now())
    assert run_history.main(["record", "--started", started, "--exit-code", "0"]) == 0
    assert run_history.main(["report", "--last", "5"]) == 0
    assert "Recorded run 1: success" in capsys.readouterr().out
