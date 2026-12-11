# silver_checks.py
"""Data-quality checks on the Silver tables, run at the end of every Silver build.

They change no data. Each finding is a count of rows with an example patient,
kept in Silver (silver_quality_checks), written to
reports/silver_quality_checks.csv and printed. Only a blocking finding (the same
patient twice in person) stops the update; the others are for a data steward to
look at.

  duplicate_person     a person_id appears more than once in person (blocking)
  implausible_birth    year of birth missing, before 1900 or after the data ends
  unknown_person       a row's person_id is not in person
  unreadable_date      an event's date is missing or can't be read
  after_death          an event dated more than POST_DEATH_GRACE_DAYS after death
  outside_observation  an event dated outside every observation period
"""

import os

import pandas as pd

import config
import db
from features import DATE_MACRO

CHECKS_TABLE = "silver_quality_checks"
REPORT_CSV = "silver_quality_checks.csv"
# Claims can be dated a little after death (billing, a final pharmacy fill).
POST_DEATH_GRACE_DAYS = 30
# Main date column of each event table (OMOP CDM).
EVENT_DATES = {
    "visit_occurrence": "visit_start_date",
    "condition_occurrence": "condition_start_date",
    "drug_exposure": "drug_exposure_start_date",
    "procedure_occurrence": "procedure_date",
    "measurement": "measurement_date",
    "observation": "observation_date",
    "device_exposure": "device_exposure_start_date",
}
COLUMNS = ["check", "table", "rows", "of_rows", "example_person_id", "blocking"]


def _has(conn, table, *cols):
    return set(cols) <= set(db.columns(conn, table))


def _finding(conn, check, table, where, blocking=False, source=None):
    """Count rows of table (or a source query) matching where; None if none."""
    source = source or db.quote(table)
    rows, total, example = db.scalar(
        conn,
        f"SELECT COUNT(*) FILTER ({where}), COUNT(*), "
        f"min(person_id) FILTER ({where}) FROM {source}",
    )
    if not rows:
        return None
    return {
        "check": check,
        "table": table,
        "rows": int(rows),
        "of_rows": int(total),
        "example_person_id": None if example is None else int(example),
        "blocking": blocking,
    }


def _person_checks(conn):
    if not _has(conn, "person", "person_id"):
        return []
    found = [
        _finding(
            conn,
            "duplicate_person",
            "person",
            "n > 1",
            blocking=True,
            source="(SELECT person_id, COUNT(*) OVER (PARTITION BY person_id) "
            "AS n FROM person)",
        )
    ]
    if _has(conn, "person", "year_of_birth") and _has(
        conn, "observation_period", "observation_period_end_date"
    ):
        last_year = (
            "(SELECT max(year(d(observation_period_end_date))) "
            "FROM observation_period)"
        )
        yob = "TRY_CAST(year_of_birth AS DOUBLE)"
        found.append(
            _finding(
                conn,
                "implausible_birth",
                "person",
                f"{yob} IS NULL OR {yob} < 1900 OR {yob} > {last_year}",
            )
        )
    return found


def _unknown_person_checks(conn):
    if not _has(conn, "person", "person_id"):
        return []
    return [
        _finding(
            conn,
            "unknown_person",
            table,
            "person_id NOT IN (SELECT person_id FROM person)",
        )
        for table in db.tables(conn)
        if table != "person"
        and not table.startswith(("quarantine_", "silver_"))
        and "person_id" in db.columns(conn, table)
    ]


def _event_checks(conn, table, date_col):
    if not _has(conn, table, "person_id", date_col):
        return []
    found = [_finding(conn, "unreadable_date", table, f"d({date_col}) IS NULL")]
    if _has(conn, "death", "person_id", "death_date"):
        source = (
            f"(SELECT e.person_id, d(e.{date_col}) AS day, x.death FROM "
            f"{db.quote(table)} e LEFT JOIN (SELECT person_id, "
            "min(d(death_date)) AS death FROM death GROUP BY 1) x USING (person_id))"
        )
        found.append(
            _finding(
                conn,
                "after_death",
                table,
                f"day > death + INTERVAL {POST_DEATH_GRACE_DAYS} DAY",
                source=source,
            )
        )
    obs = ("person_id", "observation_period_start_date", "observation_period_end_date")
    if _has(conn, "observation_period", *obs):
        source = (
            f"(SELECT e.person_id, d(e.{date_col}) AS day, EXISTS ("
            "SELECT 1 FROM observation_period o WHERE o.person_id = e.person_id "
            f"AND d(e.{date_col}) BETWEEN d(o.observation_period_start_date) "
            "AND d(o.observation_period_end_date)) AS inside "
            f"FROM {db.quote(table)} e)"
        )
        found.append(
            _finding(
                conn,
                "outside_observation",
                table,
                "day IS NOT NULL AND NOT inside",
                source=source,
            )
        )
    return found


def run(conn):
    """All checks on an open Silver connection. Stores and returns the findings
    (a DataFrame, one row per check and table that found something)."""
    db.run(conn, DATE_MACRO)
    found = _person_checks(conn) + _unknown_person_checks(conn)
    for table, date_col in EVENT_DATES.items():
        found += _event_checks(conn, table, date_col)
    findings = pd.DataFrame([f for f in found if f], columns=COLUMNS)
    db.write(conn, findings.astype({"blocking": bool}), CHECKS_TABLE)
    return findings


def report(findings):
    """Print the findings and write them to the reports folder. Returns the
    blocking ones as text (empty if none)."""
    os.makedirs(config.reports_dir(), exist_ok=True)
    findings.to_csv(os.path.join(config.reports_dir(), REPORT_CSV), index=False)
    if findings.empty:
        print("Data quality checks: nothing found.")
        return ""
    print("Data quality checks (no data changed; see reports\\" + REPORT_CSV + "):")
    for f in findings.itertuples():
        example = (
            f", e.g. patient {f.example_person_id}"
            if pd.notna(f.example_person_id)
            else ""
        )
        flag = "[BLOCKING]" if f.blocking else "[CHECK]"
        print(
            f"  {flag} {f.table}: {f.rows:,} of {f.of_rows:,} rows "
            f"{f.check.replace('_', ' ')}{example}"
        )
    blocking = findings[findings["blocking"]]
    return "; ".join(
        f"{f.table}: {f.rows:,} rows {f.check.replace('_', ' ')}"
        for f in blocking.itertuples()
    )
