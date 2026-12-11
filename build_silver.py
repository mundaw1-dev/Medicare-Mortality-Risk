# build_silver.py
"""Silver: validate person_id, quarantine bad rows, apply steward corrections,
reconcile row counts and give columns their types.

All the work happens inside DuckDB (Bronze is attached read-only), so tables with
tens of millions of rows never have to fit in Python's memory.
"""

import hashlib
import os
import time

import pandas as pd

import config
import db
import silver_checks

ROW_ID = "_row_id"  # fingerprint of a source row; keys steward corrections
CORRECTABLE = "person_id"  # the only column stewards may correct
RECON_TABLE = "silver_reconciliation"
NULL_TEXT = "\\N"  # how a missing value is spelled inside a fingerprint
SEPARATOR = "\x1f"
WORK = "_silver_work"


def _quote(name):
    """Quote an identifier safely (handles dots, spaces, quotes)."""
    return db.quote(name)


def _text(value):
    if value is None or (isinstance(value, float) and value != value):
        return NULL_TEXT
    try:
        if pd.isna(value):
            return NULL_TEXT
    except (TypeError, ValueError):
        pass
    return str(value)


def _fingerprint(df):
    """Stable id per source row: the first 16 hex digits of the SHA-256 of its
    values, plus an occurrence number so identical rows can be corrected one by
    one. The same formula as the SQL in build_silver_layer (used by tests and to
    check a steward's file)."""
    rows = df.astype(object).itertuples(index=False, name=None)
    digests = pd.Series(
        [
            hashlib.sha256(SEPARATOR.join(_text(v) for v in row).encode()).hexdigest()[
                :16
            ]
            for row in rows
        ],
        index=df.index,
        dtype=object,
    )
    return digests + "-" + digests.groupby(digests).cumcount().astype(str)


def _fingerprint_sql(columns):
    parts = ", ".join(
        f"coalesce(CAST({_quote(c)} AS VARCHAR), {db.literal(NULL_TEXT)})"
        for c in columns
    )
    return f"left(sha256(concat_ws(chr(31), {parts})), 16)"


def _load_corrections(table):
    path = os.path.join(config.corrections_dir(), f"{table}.csv")
    if not os.path.exists(path):
        return None
    corrections = pd.read_csv(path, dtype=str, keep_default_na=False)
    if ROW_ID not in corrections or CORRECTABLE not in corrections:
        return None
    # One correction per row; if a row appears twice, the last edit wins.
    return corrections[[ROW_ID, CORRECTABLE]].drop_duplicates(ROW_ID, keep="last")


def _metrics(table, bronze, empty, corrected, stale, quarantined, silver):
    return {
        "table": table,
        "bronze_rows": bronze,
        "empty_rows_dropped": empty,
        "corrected_rows": corrected,
        "stale_corrections": stale,
        "quarantined_rows": quarantined,
        "silver_rows": silver,
        "reconciled": bool(bronze == silver + quarantined + empty),
    }


def _typed(conn, source, columns, where="TRUE"):
    """SELECT expressions giving each text column its natural type: whole
    numbers -> BIGINT, other numbers -> DOUBLE. Dates and *_source_value codes
    stay text (codes like '0389' keep their leading zero)."""
    types = dict(
        conn.execute(
            f"SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM {source})"
        ).fetchall()
    )
    candidates = [
        c
        for c in columns
        if types.get(c) == "VARCHAR"
        and c != CORRECTABLE
        and not c.endswith("_source_value")
        and "date" not in c
    ]
    exprs = {c: _quote(c) for c in columns}
    if candidates:
        checks = []
        for c in candidates:
            v = f"trim({_quote(c)})"
            checks += [
                f"COUNT({_quote(c)})",
                f"COUNT(*) FILTER ({_quote(c)} IS NOT NULL "
                f"AND TRY_CAST({v} AS DOUBLE) IS NULL)",
                f"COUNT(*) FILTER ({_quote(c)} IS NOT NULL "
                f"AND TRY_CAST({v} AS BIGINT) IS NULL)",
            ]
        stats = db.scalar(
            conn, f"SELECT {', '.join(checks)} FROM {source} WHERE {where}"
        )
        for i, c in enumerate(candidates):
            present, not_number, not_whole = stats[3 * i : 3 * i + 3]
            if present and not not_number:
                kind = "BIGINT" if not not_whole else "DOUBLE"
                exprs[c] = f"CAST(trim({_quote(c)}) AS {kind}) AS {_quote(c)}"
    return exprs


def _process_table(conn, table, corrections):
    """Build Silver's table (and quarantine table) for one Bronze table, inside
    DuckDB. Returns the reconciliation metrics."""
    bronze = f"bronze.{_quote(table)}"
    columns = db.columns(conn, table, catalog="bronze")
    bronze_rows = db.scalar(conn, f"SELECT COUNT(*) FROM {bronze}")[0]
    not_empty = " OR ".join(f"{_quote(c)} IS NOT NULL" for c in columns) or "TRUE"

    if CORRECTABLE not in columns:
        db.run(
            conn,
            f"CREATE OR REPLACE TABLE {WORK} AS "
            f"SELECT * FROM {bronze} WHERE {not_empty}",
        )
        exprs = _typed(conn, WORK, columns)
        db.run(
            conn,
            f"CREATE OR REPLACE TABLE {_quote(table)} AS "
            f"SELECT {', '.join(exprs[c] for c in columns)} FROM {WORK}",
        )
        db.run(conn, f"DROP TABLE {WORK}")
        silver = db.scalar(conn, f"SELECT COUNT(*) FROM {_quote(table)}")[0]
        return _metrics(table, bronze_rows, bronze_rows - silver, 0, 0, 0, silver)

    # 1. Fingerprint every non-empty row, in Bronze's order.
    digest = _fingerprint_sql(columns)
    db.run(
        conn,
        f"""
        CREATE OR REPLACE TABLE {WORK} AS
        WITH src AS (
            SELECT *, rowid AS _ord, {digest} AS _digest
            FROM {bronze} WHERE {not_empty}
        )
        SELECT * EXCLUDE (_digest),
               _digest || '-' || CAST(
                   row_number() OVER (PARTITION BY _digest ORDER BY _ord) - 1
                   AS VARCHAR) AS {ROW_ID}
        FROM src
        """,
    )
    kept = db.scalar(conn, f"SELECT COUNT(*) FROM {WORK}")[0]

    # 2. Apply steward corrections, then 3. validate person_id.
    corr = (
        corrections
        if corrections is not None
        else pd.DataFrame({ROW_ID: [], CORRECTABLE: []})
    )
    conn.register("_corrections", corr.astype("string"))
    try:
        db.run(
            conn,
            f"""
            CREATE OR REPLACE TABLE {WORK} AS
            SELECT w.*,
                   c.{ROW_ID} IS NOT NULL AS _corrected,
                   CASE WHEN c.{ROW_ID} IS NOT NULL THEN c.{CORRECTABLE}
                        ELSE CAST(w.{CORRECTABLE} AS VARCHAR) END AS _pid_text
            FROM {WORK} w LEFT JOIN _corrections c ON w.{ROW_ID} = c.{ROW_ID}
            """,
        )
        corrected, stale = db.scalar(
            conn,
            f"SELECT (SELECT COUNT(*) FROM {WORK} WHERE _corrected), "
            f"(SELECT COUNT(*) FROM _corrections WHERE {ROW_ID} NOT IN "
            f"(SELECT {ROW_ID} FROM {WORK}))",
        )
    finally:
        conn.unregister("_corrections")
    db.run(
        conn,
        f"""
        CREATE OR REPLACE TABLE {WORK} AS
        SELECT *, TRY_CAST(trim(_pid_text) AS DOUBLE) AS _pid_num,
               coalesce(isfinite(TRY_CAST(trim(_pid_text) AS DOUBLE))
                        AND TRY_CAST(trim(_pid_text) AS DOUBLE)
                            = floor(TRY_CAST(trim(_pid_text) AS DOUBLE)), FALSE)
                   AS _valid
        FROM {WORK}
        """,
    )

    # 4. Valid rows -> Silver (typed); the rest -> quarantine, as loaded.
    exprs = _typed(conn, WORK, columns, where="_valid")
    exprs[CORRECTABLE] = f"CAST(_pid_num AS BIGINT) AS {_quote(CORRECTABLE)}"
    db.run(
        conn,
        f"CREATE OR REPLACE TABLE {_quote(table)} AS "
        f"SELECT {', '.join(exprs[c] for c in columns)} FROM {WORK} "
        "WHERE _valid ORDER BY _ord",
    )
    raw = [
        f"_pid_text AS {_quote(c)}" if c == CORRECTABLE else _quote(c) for c in columns
    ]
    db.run(
        conn,
        f"CREATE OR REPLACE TABLE {_quote('quarantine_' + table)} AS "
        f"SELECT {', '.join(raw)}, {ROW_ID} FROM {WORK} "
        "WHERE NOT _valid ORDER BY _ord",
    )
    silver = db.scalar(conn, f"SELECT COUNT(*) FROM {_quote(table)}")[0]
    db.run(conn, f"DROP TABLE {WORK}")
    return _metrics(
        table,
        bronze_rows,
        bronze_rows - kept,
        corrected,
        stale,
        kept - silver,
        silver,
    )


def build_silver_layer():
    print("Building Silver Layer: Cleaning & Quarantine Routing...")

    if not os.path.exists(config.BRONZE_DB):
        raise FileNotFoundError(
            f"Bronze database not found at {config.BRONZE_DB}. Run bronze layer first."
        )

    # Rebuild Silver from scratch every run so tables (and quarantine tables)
    # from earlier runs can't linger and skew the audit.
    os.makedirs(os.path.dirname(config.SILVER_DB), exist_ok=True)
    db.remove(config.SILVER_DB)
    conn = db.connect(config.SILVER_DB)

    failed, metrics, findings = [], [], None
    try:
        db.attach(conn, config.BRONZE_DB, "bronze")
        tables = db.tables(conn, catalog="bronze")
        for i, table in enumerate(tables, 1):
            rows = db.scalar(conn, f"SELECT COUNT(*) FROM bronze.{_quote(table)}")[0]
            print(
                f"({i}/{len(tables)}) Checking {table} ({rows:,} rows)...", flush=True
            )
            started = time.monotonic()
            try:
                m = _process_table(conn, table, _load_corrections(table))
                metrics.append(m)
                print(
                    f"Processed table '{table}': {m['silver_rows']:,} valid, "
                    f"{m['quarantined_rows']:,} quarantined, "
                    f"{m['corrected_rows']:,} corrected "
                    f"in {time.monotonic() - started:.0f}s.",
                    flush=True,
                )
            except Exception as e:
                print(f"[ERROR] Failed to process table {table} in silver layer: {e}")
                failed.append(table)
        if metrics:
            db.write(conn, pd.DataFrame(metrics), RECON_TABLE)
        if not failed:
            findings = silver_checks.run(conn)
    finally:
        conn.close()

    if failed:
        raise RuntimeError(f"Silver layer failed for table(s): {', '.join(failed)}")
    unreconciled = [m["table"] for m in metrics if not m["reconciled"]]
    if unreconciled:
        raise RuntimeError(
            "Reconciliation failed (bronze != silver + quarantined + dropped) for: "
            + ", ".join(unreconciled)
        )
    blocking = silver_checks.report(findings)
    if blocking:
        raise RuntimeError(f"Data quality check failed: {blocking}")
    print(f"\nSilver database created successfully at:\n{config.SILVER_DB}")


if __name__ == "__main__":
    build_silver_layer()
