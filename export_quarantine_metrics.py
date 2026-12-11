# export_quarantine_metrics.py
import os

import pandas as pd

import config
import db


def export_metrics():
    print("Exporting Quarantine Metrics...")

    if not os.path.exists(config.SILVER_DB):
        print(f"[WARNING] Silver database not found at {config.SILVER_DB}.")
        return

    conn = db.connect(config.SILVER_DB, read_only=True, wait=db.BUSY_WAIT_SECONDS)
    try:
        metrics = []
        for qt in db.tables(conn, prefix="quarantine_"):
            count = db.scalar(conn, f"SELECT COUNT(*) FROM {db.quote(qt)}")[0]
            metrics.append({"table": qt, "quarantined_count": count})

        df_metrics = pd.DataFrame(metrics, columns=["table", "quarantined_count"])
        os.makedirs(config.reports_dir(), exist_ok=True)
        out_csv = os.path.join(config.reports_dir(), config.QUARANTINE_METRICS_CSV)
        df_metrics.to_csv(out_csv, index=False)
        print(f"Quarantine metrics successfully exported to {out_csv}")
    except Exception as e:
        print(f"[ERROR] Failed to export quarantine metrics: {e}")
        if isinstance(e, PermissionError):
            print("[HINT] The file is locked - close it in Excel and re-run.")
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    export_metrics()
