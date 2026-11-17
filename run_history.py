# run_history.py
"""Persistent history of pipeline runs.

data/pipeline_runs.db (SQLite) survives every rebuild and holds:
  pipeline_runs      one row per run: times, status, failed step, headline counts
  run_table_metrics  per-table Silver reconciliation for that run

MAIN.BAT records every run (interactive and --unattended):
    python run_history.py record --started 20261112_020000 --exit-code 0 \\
        --step "6/6 Generating Pipeline Audit Report" [--log data\\logs\\run.log]

Report on recent runs (also written to data/reports/run_history.csv):
    python run_history.py report [--last 30]
"""

import argparse
import datetime as dt
import os
import socket
import sqlite3
import sys
import pandas as pd
import config
import db

TS_FORMAT = "%Y%m%d_%H%M%S"
RUN_HISTORY_CSV = "run_history.csv"

SCHEMA = """
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at        TEXT NOT NULL,
    finished_at       TEXT NOT NULL,
    duration_seconds  REAL,
    status            TEXT NOT NULL CHECK (status IN ('success', 'failed')),
    exit_code         INTEGER NOT NULL,
    failed_step       TEXT,
    gold_patients     INTEGER,
    tables_total      INTEGER,
    tables_reconciled INTEGER,
    rows_quarantined  INTEGER,
    log_path          TEXT,
    host              TEXT
);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_started ON pipeline_runs (started_at);
CREATE TABLE IF NOT EXISTS run_table_metrics (
    run_id             INTEGER NOT NULL REFERENCES pipeline_runs (run_id),
    table_name         TEXT NOT NULL,
    bronze_rows        INTEGER,
    silver_rows        INTEGER,
    quarantined_rows   INTEGER,
    empty_rows_dropped INTEGER,
    corrected_rows     INTEGER,
    stale_corrections  INTEGER,
    reconciled         INTEGER,
    PRIMARY KEY (run_id, table_name)
);
"""

METRIC_COLUMNS = [
    "bronze_rows",
    "silver_rows",
    "quarantined_rows",
    "empty_rows_dropped",
    "corrected_rows",
    "stale_corrections",
    "reconciled",
]
REPORT_COLUMNS = [
    "run_id",
    "started_at",
    "duration_seconds",
    "status",
    "failed_step",
    "gold_patients",
    "tables_reconciled",
    "tables_total",
    "rows_quarantined",
]


def _parse_started(text, now):
    try:
        return dt.datetime.strptime(text, TS_FORMAT)
    except (TypeError, ValueError):
        return now


def _written_since(path, started):
    """True if path was (re)written during this run. Stops a run that failed
    early from recording the previous run's Silver/Gold numbers."""
    if not os.path.exists(path):
        return False
    return dt.datetime.fromtimestamp(os.path.getmtime(path)) >= started


def _read_this_runs(db_path, started, sql):
    if not _written_since(db_path, started):
        return None
    return db.query_file(db_path, sql)


def _connect():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(config.run_history_db())
    conn.executescript(SCHEMA)
    return conn


def record_run(started, exit_code, step=None, log_path=None, now=None):
    """Store one run and its per-table metrics. Returns the new run_id."""
    now = now or dt.datetime.now().replace(microsecond=0)
    started_at = _parse_started(started, now)

    recon = _read_this_runs(
        config.SILVER_DB, started_at, "SELECT * FROM silver_reconciliation"
    )
    gold = _read_this_runs(
        config.GOLD_DB, started_at, "SELECT COUNT(*) AS n FROM patient_summary"
    )

    run = {
        "started_at": started_at.isoformat(sep=" "),
        "finished_at": now.isoformat(sep=" "),
        "duration_seconds": (now - started_at).total_seconds(),
        "status": "success" if exit_code == 0 else "failed",
        "exit_code": exit_code,
        "failed_step": None if exit_code == 0 else (step or "unknown step"),
        "gold_patients": None if gold is None else int(gold["n"].iloc[0]),
        "tables_total": None if recon is None else len(recon),
        "tables_reconciled": None if recon is None else int(recon["reconciled"].sum()),
        "rows_quarantined": (
            None if recon is None else int(recon["quarantined_rows"].fillna(0).sum())
        ),
        "log_path": log_path,
        "host": socket.gethostname(),
    }

    conn = _connect()
    try:
        cols = ", ".join(run)
        marks = ", ".join("?" for _ in run)
        cur = conn.execute(
            f"INSERT INTO pipeline_runs ({cols}) VALUES ({marks})", list(run.values())
        )
        run_id = cur.lastrowid
        if recon is not None and not recon.empty:
            metrics = recon.rename(columns={"table": "table_name"})
            metrics = metrics[["table_name"] + METRIC_COLUMNS].copy()
            metrics["reconciled"] = metrics["reconciled"].astype(int)
            metrics.insert(0, "run_id", run_id)
            metrics.to_sql("run_table_metrics", conn, if_exists="append", index=False)
        conn.commit()
    finally:
        conn.close()

    print(
        f"[HISTORY] Recorded run {run_id}: {run['status']}"
        + (f" at step {run['failed_step']}" if run["failed_step"] else "")
    )
    return run_id


def _summary_lines(runs):
    ok = runs[runs["status"] == "success"]
    lines = [
        f"Runs shown: {len(runs)}  |  succeeded: {len(ok)}  |  "
        f"failed: {len(runs) - len(ok)}  |  "
        f"success rate: {len(ok) / len(runs):.0%}",
        "Last success: "
        + (ok["started_at"].iloc[0] if not ok.empty else "none in this window"),
    ]
    streak = 0
    for status in runs["status"]:
        if status != "failed":
            break
        streak += 1
    if streak:
        lines.append(f"WARNING: the last {streak} run(s) failed in a row.")
    return lines


def report(last=20):
    """Print the most recent runs and write them to reports/run_history.csv."""
    if not os.path.exists(config.run_history_db()):
        print("No runs recorded yet.")
        return pd.DataFrame(columns=REPORT_COLUMNS)

    conn = sqlite3.connect(config.run_history_db())
    try:
        runs = pd.read_sql_query(
            f"SELECT {', '.join(REPORT_COLUMNS)} FROM pipeline_runs "
            "ORDER BY run_id DESC LIMIT ?",
            conn,
            params=(last,),
        )
    finally:
        conn.close()

    if runs.empty:
        print("No runs recorded yet.")
        return runs

    print("=" * 70)
    print(f"PIPELINE RUN HISTORY (last {last})")
    print("=" * 70)
    print(runs.to_string(index=False))
    print("-" * 70)
    print("\n".join(_summary_lines(runs)))

    os.makedirs(config.reports_dir(), exist_ok=True)
    out = os.path.join(config.reports_dir(), RUN_HISTORY_CSV)
    runs.to_csv(out, index=False)
    print(f"Saved to {out}")
    return runs


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pipeline run history")
    sub = parser.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("record", help="record a finished run (used by MAIN.BAT)")
    rec.add_argument("--started", required=True, help="start time, YYYYMMDD_HHMMSS")
    rec.add_argument("--exit-code", type=int, required=True)
    rec.add_argument("--step", help="last step MAIN.BAT started")
    rec.add_argument("--log", help="path of this run's log file")

    rep = sub.add_parser("report", help="show recent runs")
    rep.add_argument("--last", type=int, default=20)

    args = parser.parse_args(argv)
    if args.command == "record":
        record_run(args.started, args.exit_code, args.step, args.log)
    else:
        report(args.last)
    return 0


if __name__ == "__main__":
    sys.exit(main())
