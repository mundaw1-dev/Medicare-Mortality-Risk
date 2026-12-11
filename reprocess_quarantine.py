# reprocess_quarantine.py
"""Write steward correction files for quarantined rows.

Writes data/corrections/<table>.csv with every currently quarantined row, keyed by
_row_id. Stewards edit person_id in those files; the next MAIN.BAT run applies the
edits (see build_silver.py). Existing edits are kept; only newly quarantined rows
are appended. Rows that are still invalid stay quarantined.
"""

import os

import pandas as pd

import config
import db
from build_silver import CORRECTABLE, ROW_ID


def _quarantine_tables(conn):
    return db.tables(conn, prefix="quarantine_")


def reprocess_quarantine():
    print("Writing correction files for quarantined rows...")
    if not os.path.exists(config.SILVER_DB):
        print(f"[WARNING] Silver database not found at {config.SILVER_DB}.")
        return

    os.makedirs(config.corrections_dir(), exist_ok=True)
    conn = db.connect(config.SILVER_DB, read_only=True, wait=db.BUSY_WAIT_SECONDS)
    try:
        for qt in _quarantine_tables(conn):
            table = qt.removeprefix("quarantine_")
            quarantined = db.read(conn, f"SELECT * FROM {db.quote(qt)}")
            if quarantined.empty or ROW_ID not in quarantined.columns:
                continue
            quarantined = quarantined.astype(object).where(quarantined.notna(), "")
            quarantined = quarantined.astype(str)

            path = os.path.join(config.corrections_dir(), f"{table}.csv")
            if os.path.exists(path):
                existing = pd.read_csv(path, dtype=str, keep_default_na=False)
            else:
                existing = pd.DataFrame(columns=quarantined.columns)

            new_rows = quarantined[~quarantined[ROW_ID].isin(set(existing[ROW_ID]))]
            out = pd.concat([existing, new_rows], ignore_index=True)
            out.to_csv(path, index=False)
            print(
                f"{table}: {len(new_rows)} new row(s) added to {path} "
                f"({len(out)} total). Edit {CORRECTABLE} there, then run MAIN.BAT."
            )
    finally:
        conn.close()


if __name__ == "__main__":
    reprocess_quarantine()
