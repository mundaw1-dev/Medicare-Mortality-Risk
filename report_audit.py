# report_audit.py
import os

import pandas as pd

import config
import db
from email_alerts import send_email_report


def generate_audit_report():
    print("Generating Pipeline Audit & Quality Report...")

    if not os.path.exists(config.SILVER_DB):
        print(f"[WARNING] Silver database not found at {config.SILVER_DB}.")
        return

    conn = db.connect(config.SILVER_DB, read_only=True, wait=db.BUSY_WAIT_SECONDS)

    try:
        tables = set(db.tables(conn))
        audit_summary = []
        for q_table in db.tables(conn, prefix="quarantine_"):
            target_table = q_table.removeprefix("quarantine_")
            q_count = db.scalar(conn, f"SELECT COUNT(*) FROM {db.quote(q_table)}")[0]
            t_count = (
                db.scalar(conn, f"SELECT COUNT(*) FROM {db.quote(target_table)}")[0]
                if target_table in tables
                else 0
            )
            audit_summary.append(
                {
                    "domain_table": target_table,
                    "valid_rows": t_count,
                    "quarantined_rows": q_count,
                }
            )

        df_audit = pd.DataFrame(
            audit_summary, columns=["domain_table", "valid_rows", "quarantined_rows"]
        )
        print("\n" + "=" * 50)
        print("PIPELINE AUDIT REPORT: QUARANTINE SUMMARY")
        print("=" * 50)
        if not df_audit.empty:
            print(df_audit.to_string(index=False))
        else:
            print("No quarantine tables found. All records successfully passed.")
        print("=" * 50 + "\n")

        os.makedirs(config.reports_dir(), exist_ok=True)
        report_csv = os.path.join(config.reports_dir(), config.AUDIT_REPORT_CSV)
        df_audit.to_csv(report_csv, index=False)

        # Dispatch email report with audit summary attachment
        email_body = (
            "Attached is the latest pipeline audit report "
            "summarizing valid vs. quarantined records."
        )
        send_email_report(
            subject="Pipeline Audit & Quality Report",
            body=email_body,
            attachment_path=report_csv,
        )

    except Exception as e:
        print(f"[ERROR] Failed to generate audit report: {e}")
        if isinstance(e, PermissionError):
            print("[HINT] The file is locked - close it in Excel and re-run.")
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    generate_audit_report()
