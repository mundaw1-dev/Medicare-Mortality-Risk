# worklist.py
"""The care team's progress through the high-risk list: for each patient they
have reviewed, what they decided and a short note.

Kept in its own small SQLite file (config.worklist_db()), separate from the
Bronze/Silver/Gold databases, so an Update never wipes it and it can be written
while the data is being rebuilt. It holds notes about patients: never commit it.
"""

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import config

STATUSES = {
    "to_review": "To review",
    "contacted": "Contacted",
    "referred": "Referred",
    "no_action": "No action needed",
}
OPEN = "to_review"  # every patient starts here; it is never stored


def _connect():
    os.makedirs(os.path.dirname(config.worklist_db()), exist_ok=True)
    conn = sqlite3.connect(config.worklist_db(), timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS review ("
        " person_id INTEGER PRIMARY KEY,"
        " status TEXT NOT NULL,"
        " note TEXT NOT NULL DEFAULT '',"
        " updated_at TEXT NOT NULL)"
    )
    return conn


def all_reviews():
    """{person_id: {"status", "note", "updated_at"}} for every reviewed patient."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT person_id, status, note, updated_at FROM review"
        ).fetchall()
    return {
        pid: {"status": s, "note": n, "updated_at": u} for pid, s, n, u in rows
    }


def get(person_id):
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT status, note, updated_at FROM review WHERE person_id = ?",
            (int(person_id),),
        ).fetchone()
    if row is None:
        return {"status": OPEN, "note": "", "updated_at": None}
    return {"status": row[0], "note": row[1], "updated_at": row[2]}


def save(person_id, status, note=""):
    """Record a decision. Setting a patient back to 'to_review' with no note
    removes them from the file."""
    if status not in STATUSES:
        raise ValueError(f"Unknown status {status!r}; use one of {list(STATUSES)}")
    note = (note or "").strip()
    with closing(_connect()) as conn, conn:
        if status == OPEN and not note:
            conn.execute("DELETE FROM review WHERE person_id = ?", (int(person_id),))
        else:
            conn.execute(
                "INSERT INTO review (person_id, status, note, updated_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(person_id) DO UPDATE SET "
                "status = excluded.status, note = excluded.note, "
                "updated_at = excluded.updated_at",
                (
                    int(person_id),
                    status,
                    note,
                    datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
                ),
            )
    return get(person_id)
