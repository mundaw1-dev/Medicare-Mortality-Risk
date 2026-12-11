# build_gold.py
import os
import time
import pandas as pd
import config
import db

from conditions import CONDITIONS, FLAG_COLS
from features import build_model_tables


def _has_column(conn, table, column):
    return column in db.columns(conn, table)


def _condition_flags(conn):
    """One row per patient with a 0/1 column per chronic condition (conditions.py),
    worked out inside DuckDB. Empty if condition_occurrence or its code column
    isn't there (e.g. sample data)."""
    if not _has_column(conn, "condition_occurrence", "condition_source_value"):
        print("[INFO] condition_occurrence not available - condition flags set to 0.")
        return pd.DataFrame(columns=["person_id", *FLAG_COLS])
    code = "replace(trim(CAST(condition_source_value AS VARCHAR)), '.', '')"
    flags = ", ".join(
        "MAX(CASE WHEN "
        + " OR ".join(f"code LIKE {db.literal(p + '%')}" for p in prefixes)
        + f" THEN 1 ELSE 0 END) AS has_{key}"
        for key, (_, prefixes) in CONDITIONS.items()
    )
    return db.read(
        conn,
        f"SELECT person_id, {flags} FROM (SELECT person_id, {code} AS code "
        "FROM condition_occurrence WHERE condition_source_value IS NOT NULL) "
        "GROUP BY person_id",
    )


def build_gold_layer():
    print("Building Gold Layer: Patient Summary & Encounter Metrics...")
    started = time.monotonic()
    print("(1/2) Building the patient summary...", flush=True)

    if not os.path.exists(config.SILVER_DB):
        raise FileNotFoundError(
            f"Silver database not found at {config.SILVER_DB}. Run silver layer first."
        )

    conn = db.connect(config.SILVER_DB, read_only=True, wait=db.BUSY_WAIT_SECONDS)

    gold_query = """
    SELECT
        op.person_id,
        MIN(op.observation_period_start_date) as first_observation_date,
        MAX(op.observation_period_end_date) as last_observation_date,
        COUNT(DISTINCT v.visit_occurrence_id) as total_visits,
        COUNT(DISTINCT v.care_site_id) as distinct_facilities_visited,
        MAX(CASE WHEN d.death_date IS NOT NULL THEN 1 ELSE 0 END) as has_recorded_death
    FROM observation_period op
    LEFT JOIN visit_occurrence v ON op.person_id = v.person_id
    LEFT JOIN death d ON op.person_id = d.person_id
    GROUP BY op.person_id
    """  # noqa: E501

    try:
        df_gold = db.read(conn, gold_query)
        flags = _condition_flags(conn)
    except Exception as e:
        raise RuntimeError(f"Error building Gold layer: {e}")
    finally:
        conn.close()

    df_gold = df_gold.merge(flags, on="person_id", how="left")
    flags_numeric = df_gold[FLAG_COLS].apply(pd.to_numeric)  # object if no flags
    df_gold[FLAG_COLS] = flags_numeric.fillna(0).astype("int64")
    df_gold["condition_count"] = df_gold[FLAG_COLS].sum(axis=1)
    print("Chronic conditions (patients with at least one diagnosis):")
    for key, (label, _) in CONDITIONS.items():
        print(f"  {label:<26} {int(df_gold[f'has_{key}'].sum()):>7,}")

    os.makedirs(os.path.dirname(config.GOLD_DB), exist_ok=True)
    gold_conn = db.connect(config.GOLD_DB)
    try:
        db.write(gold_conn, df_gold, "patient_summary")
    finally:
        gold_conn.close()

    parquet_path = os.path.join(config.DATA_DIR, "patient_summary.parquet")
    df_gold.to_parquet(
        parquet_path, index=False, compression=config.PARQUET_COMPRESSION
    )
    print(
        f"Patient summary: {len(df_gold):,} patients in "
        f"{time.monotonic() - started:.0f}s.",
        flush=True,
    )
    # Leak-free tables for the model (see features.py).
    started = time.monotonic()
    print("(2/2) Building the model inputs...", flush=True)
    build_model_tables()
    print(f"Model inputs built in {time.monotonic() - started:.0f}s.", flush=True)

    print(f"\nGold database created successfully at:\n{config.GOLD_DB}")
    print(f"Patient summary parquet exported to:\n{parquet_path}")


if __name__ == "__main__":
    build_gold_layer()
