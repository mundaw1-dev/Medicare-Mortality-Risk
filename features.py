# features.py
"""Model-ready Gold tables, built so the model can't see the answer.

Everything a patient's features are made from happens BEFORE an "as of" date;
the outcome is death in the prediction window (config.py) AFTER it.
Two tables, same features:

  model_training    as of one window before the data ends; label = died within
                    the window. The model learns from this.
  patient_features  as of the end of the data, living patients only. Scored as
                    "probability of death in the next <window>".

The counting is done by DuckDB inside the Silver database, so only one row per
patient ever comes into Python, however big the source tables are. Missing
source tables or columns (e.g. the 3-row sample data) give zero or blank
features rather than errors.
"""

import os

import pandas as pd

import config
import db
from conditions import CONDITIONS, FLAG_COLS

HORIZON_DAYS = config.PREDICTION_HORIZON_DAYS  # predict death within this many days
RECENT_DAYS = config.RECENT_VISIT_DAYS  # "recent visits" window before the as-of date
INPATIENT, EMERGENCY = 9201, 9203  # OMOP visit_concept_id
FEMALE = 8532  # OMOP gender_concept_id
LABEL = "died_in_horizon"  # died within HORIZON_DAYS of the as-of date

NUMERIC_FEATURES = {  # column -> label shown in the app and API
    "age": "Age",
    "history_days": "Days of history",
    "total_visits": "Visits",
    "inpatient_visits": "Hospital admissions",
    "er_visits": "A&E visits",
    "recent_visits": f"Visits in last {RECENT_DAYS} days",
    "distinct_facilities_visited": "Facilities visited",
    "distinct_drugs": "Different drugs",
    "condition_count": "Chronic conditions",
}
FEATURES = [*NUMERIC_FEATURES, "is_female", *FLAG_COLS]
VISIT_COUNTS = [
    "total_visits",
    "inpatient_visits",
    "er_visits",
    "recent_visits",
    "distinct_facilities_visited",
]
COUNTS = [*VISIT_COUNTS, "distinct_drugs"]

# Parses dates stored as '2009-03-14', 20090314 or '20090314' (SynPUF uses both).
DATE_MACRO = r"""
CREATE OR REPLACE TEMP MACRO d(x) AS
  CASE WHEN regexp_full_match(CAST(x AS VARCHAR), '\d{8}(\.0)?')
       THEN strptime(left(CAST(x AS VARCHAR), 8), '%Y%m%d')::DATE
       ELSE coalesce(TRY_CAST(CAST(x AS VARCHAR) AS DATE),
                     TRY_CAST(CAST(x AS VARCHAR) AS TIMESTAMP)::DATE)
  END
"""


def _dates(series):
    """The same date parsing in pandas, for small lookups (the patient panel)."""
    text = series.astype("string").str.strip().str.replace(r"\.0$", "", regex=True)
    compact = text.str.fullmatch(r"\d{8}").fillna(False)
    parsed = pd.to_datetime(text.where(~compact), errors="coerce")
    parsed[compact] = pd.to_datetime(text[compact], format="%Y%m%d", errors="coerce")
    return parsed


def _has(conn, table, *cols):
    return set(cols) <= set(db.columns(conn, table))


def _date(value):
    return f"DATE {db.literal(value.isoformat())}"


def _prepare(conn):
    """Per-person observation span and death date, as temp tables. Returns the
    last date in the data."""
    db.run(conn, DATE_MACRO)
    db.run(
        conn,
        """
        CREATE OR REPLACE TEMP TABLE _obs AS
        SELECT person_id,
               min(d(observation_period_start_date)) AS start_date,
               max(d(observation_period_end_date)) AS end_date
        FROM observation_period GROUP BY person_id
        """,
    )
    if _has(conn, "death", "person_id", "death_date"):
        death = "SELECT person_id, min(d(death_date)) AS death FROM death GROUP BY 1"
    else:
        death = "SELECT NULL::BIGINT AS person_id, NULL::DATE AS death WHERE FALSE"
    db.run(conn, f"CREATE OR REPLACE TEMP TABLE _death AS {death}")
    return db.scalar(conn, "SELECT max(end_date) FROM _obs")[0]


def _person_part(conn, a):
    if _has(conn, "person", "person_id", "year_of_birth", "gender_concept_id"):
        return "LEFT JOIN person p ON p.person_id = c.person_id", [
            f"year({a}) - TRY_CAST(p.year_of_birth AS DOUBLE) AS age",
            f"CAST(coalesce(TRY_CAST(p.gender_concept_id AS BIGINT) = {FEMALE}, "
            "FALSE) AS INTEGER) AS is_female",
        ]
    return "", ["NULL::DOUBLE AS age", "0 AS is_female"]


def _visit_part(conn, a):
    if not _has(conn, "visit_occurrence", "person_id", "visit_start_date"):
        return "", [f"NULL AS {col}" for col in VISIT_COUNTS]
    has_concept = _has(conn, "visit_occurrence", "visit_concept_id")
    concept = "TRY_CAST(visit_concept_id AS BIGINT)" if has_concept else "NULL"
    has_site = _has(conn, "visit_occurrence", "care_site_id")
    site = "care_site_id" if has_site else "NULL"
    join = f"""LEFT JOIN (
        SELECT person_id,
               COUNT(*) AS total_visits,
               COUNT(*) FILTER ({concept} = {INPATIENT}) AS inpatient_visits,
               COUNT(*) FILTER ({concept} = {EMERGENCY}) AS er_visits,
               COUNT(*) FILTER (d(visit_start_date) >=
                   {a} - INTERVAL {RECENT_DAYS} DAY) AS recent_visits,
               COUNT(DISTINCT {site}) AS distinct_facilities_visited
        FROM visit_occurrence
        WHERE d(visit_start_date) < {a}
        GROUP BY person_id) v ON v.person_id = c.person_id"""
    return join, [f"v.{col}" for col in VISIT_COUNTS]


def _drug_part(conn, a):
    cols = ("person_id", "drug_exposure_start_date", "drug_concept_id")
    if not _has(conn, "drug_exposure", *cols):
        return "", ["NULL AS distinct_drugs"]
    join = f"""LEFT JOIN (
        SELECT person_id, COUNT(DISTINCT drug_concept_id) AS distinct_drugs
        FROM drug_exposure WHERE d(drug_exposure_start_date) < {a}
        GROUP BY person_id) dr ON dr.person_id = c.person_id"""
    return join, ["dr.distinct_drugs"]


def _condition_part(conn, a):
    cols = ("person_id", "condition_start_date", "condition_source_value")
    if not _has(conn, "condition_occurrence", *cols):
        return "", [f"0 AS {f}" for f in FLAG_COLS]
    code = "replace(trim(CAST(condition_source_value AS VARCHAR)), '.', '')"
    flags = ",\n".join(
        "MAX(CASE WHEN "
        + " OR ".join(f"code LIKE {db.literal(p + '%')}" for p in prefixes)
        + f" THEN 1 ELSE 0 END) AS has_{key}"
        for key, (_, prefixes) in CONDITIONS.items()
    )
    join = f"""LEFT JOIN (
        SELECT person_id, {flags}
        FROM (SELECT person_id, {code} AS code FROM condition_occurrence
              WHERE d(condition_start_date) < {a})
        GROUP BY person_id) co ON co.person_id = c.person_id"""
    return join, [f"coalesce(co.{f}, 0) AS {f}" for f in FLAG_COLS]


def _features_sql(conn, as_of, cohort_sql):
    """One row per person in cohort_sql, from events strictly before as_of."""
    a = _date(as_of)
    joins, selects = [], []
    for part in (_person_part, _visit_part, _drug_part, _condition_part):
        join, cols = part(conn, a)
        joins.append(join)
        selects += cols
    sql = f"""
        SELECT c.person_id,
               greatest(date_diff('day', o.start_date, {a}), 0) AS history_days,
               {", ".join(selects)}
        FROM ({cohort_sql}) c
        LEFT JOIN _obs o ON o.person_id = c.person_id
        {" ".join(joins)}
        ORDER BY c.person_id
    """
    out = db.read(conn, sql)
    for col in [*COUNTS, *FLAG_COLS, "is_female"]:
        out[col] = pd.to_numeric(out[col]).fillna(0).astype("int64")
    out["age"] = pd.to_numeric(out["age"], errors="coerce").astype("float64")
    out["history_days"] = pd.to_numeric(out["history_days"]).astype("float64")
    out["condition_count"] = out[FLAG_COLS].sum(axis=1)
    return out[["person_id", *FEATURES]]


def training_table(conn, end):
    """As of one year before the data ends: people alive and under observation
    then, labelled with whether they died within the prediction window.

    Only people whose outcome is known: followed for the whole window, or died
    within it. Someone who left the data part-way (in Medicare, e.g. moving to a
    Medicare Advantage plan) might have died unrecorded, so counting them as
    survivors would bias the risk down."""
    as_of = end - pd.Timedelta(days=HORIZON_DAYS)
    a = _date(as_of)
    window_end = f"{a} + INTERVAL {HORIZON_DAYS} DAY"
    cohort = f"""
        SELECT o.person_id FROM _obs o LEFT JOIN _death x USING (person_id)
        WHERE o.start_date < {a} AND o.end_date >= {a}
          AND (x.death IS NULL OR x.death > {a})
          AND (o.end_date >= {window_end} OR x.death <= {window_end})
    """
    table = _features_sql(conn, as_of, cohort)
    died = db.read(
        conn,
        f"SELECT person_id FROM _death WHERE death > {a} "
        f"AND death <= {a} + INTERVAL {HORIZON_DAYS} DAY",
    )["person_id"]
    table[LABEL] = table["person_id"].isin(set(died)).astype(int)
    table["as_of"] = as_of.isoformat()
    return table


def scoring_table(conn, end):
    """As of the end of the data: everyone still alive and still under
    observation. Someone whose records stopped earlier may have died or left;
    their history would also look empty for the recent months."""
    e = _date(end)
    cohort = f"""
        SELECT o.person_id FROM _obs o LEFT JOIN _death x USING (person_id)
        WHERE (x.death IS NULL OR x.death > {e}) AND o.end_date >= {e}
    """
    table = _features_sql(conn, end, cohort)
    table["as_of"] = end.isoformat()
    return table


def build_model_tables():
    """Write model_training and patient_features into Gold, plus a Parquet copy
    of the training table for the model."""
    conn = db.connect(config.SILVER_DB, read_only=True, wait=db.BUSY_WAIT_SECONDS)
    try:
        end = _prepare(conn)
        if end is None:
            raise ValueError("observation_period has no usable dates.")
        end = pd.Timestamp(end).date()
        train, score = training_table(conn, end), scoring_table(conn, end)
    finally:
        conn.close()

    gold = db.connect(config.GOLD_DB)
    try:
        db.write(gold, train, "model_training")
        db.write(gold, score, "patient_features")
    finally:
        gold.close()
    train.to_parquet(
        os.path.join(config.DATA_DIR, "model_training.parquet"),
        index=False,
        compression=config.PARQUET_COMPRESSION,
    )

    as_of = train["as_of"].iloc[0] if len(train) else "n/a"
    print(
        f"Model training table: {len(train):,} patients as of {as_of}, "
        f"{int(train[LABEL].sum()):,} died in the next {config.horizon_text()}."
    )
    print(
        f"Scoring table: {len(score):,} living patients as of "
        f"{score['as_of'].iloc[0] if len(score) else 'n/a'}."
    )
    return train, score
