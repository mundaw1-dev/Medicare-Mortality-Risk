# config.py
"""Settings for the whole project, in one place.

The settings you're most likely to change are in the first three sections.
After changing one, run an update (1. Update in the app) so everything is rebuilt
with it.
"""
import os

# Base directory for the project
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Data storage directory (can be overridden via monkeypatch in tests)
DATA_DIR = os.path.join(BASE_DIR, "data")


# ---- 1. Where the source files are ------------------------------------------------
# None = the data folder and its subfolders (one subfolder per download).
# Or point at a folder of your own, for example:
#     SOURCE_DIR = r"C:\synpuf-fixed\data_100000"
#     SOURCE_DIR = r"C:\synpuf-fixed\data_1000"     (quick test on 1,000 patients)
# The pipeline's own databases and reports stay in the data folder either way.
SOURCE_DIR = None


# ---- 2. The prediction ------------------------------------------------------------
# Predict death within this many days. 365 = 12 months; 183 = 6 months.
PREDICTION_HORIZON_DAYS = 365
# "Recent visits" counts visits in this many days before the prediction date.
RECENT_VISIT_DAYS = 180
# Risk at or above this counts as high risk (the app's default filter, the
# "at 15%+" figure on the Risk scores card).
HIGH_RISK_THRESHOLD = 0.15


# ---- 3. Training and evaluation ---------------------------------------------------
OPTUNA_TRIALS = 20  # model settings tried per update
TUNING_SAMPLE_PATIENTS = 30_000  # patients used to compare settings (all for the fit)
TEST_SHARE = 0.20  # share of patients held back to test the model
SHAP_SAMPLE_PATIENTS = 2_000  # patients explained for the "what drives it" chart
TOP_N_FLAGGED = 50  # "of the N patients flagged as highest risk, how many died?"


# ---- Files the pipeline writes (rarely changed) -----------------------------------
# Medallion layers: one DuckDB file each (see db.py).
BRONZE_DB = os.path.join(DATA_DIR, "bronze_synpuf.duckdb")
SILVER_DB = os.path.join(DATA_DIR, "silver_synpuf.duckdb")
GOLD_DB = os.path.join(DATA_DIR, "gold_synpuf.duckdb")

# Report CSVs written by the pipeline. They live in a subfolder so Bronze
# ingestion (which scans DATA_DIR for *.csv) never reads them back in.
REPORTS_SUBDIR = "reports"
QUARANTINE_METRICS_CSV = "quarantine_metrics.csv"
AUDIT_REPORT_CSV = "pipeline_audit_report.csv"
PIPELINE_OUTPUT_CSVS = {QUARANTINE_METRICS_CSV, AUDIT_REPORT_CSV}


# Data stewards put corrected versions of quarantined rows here, one CSV per
# table (data/corrections/<table>.csv). Silver applies them on every run.
CORRECTIONS_SUBDIR = "corrections"

# Explicit Parquet codec for the Gold export. zstd compresses noticeably
# better than the pyarrow default (snappy) and is read by Spark, DuckDB,
# Polars and pandas alike.
PARQUET_COMPRESSION = "zstd"


def source_dir():
    """Folder Bronze loads source files from (it and its subfolders)."""
    return SOURCE_DIR or DATA_DIR


def horizon_text():
    """The prediction window in words: '12 months', '6 months', '90 days'."""
    days = PREDICTION_HORIZON_DAYS
    if days % 365 == 0:
        years = days // 365
        return "12 months" if years == 1 else f"{years} years"
    months = days / (365 / 12)
    if abs(months - round(months)) < 0.05:
        return f"{round(months)} month" + ("s" if round(months) != 1 else "")
    return f"{days} days"


def corrections_dir():
    """Folder for steward corrections. Computed on each call (see reports_dir)."""
    return os.path.join(DATA_DIR, CORRECTIONS_SUBDIR)


def run_history_db():
    """Persistent run log (SQLite). Unlike Bronze/Silver/Gold it is never rebuilt."""
    return os.path.join(DATA_DIR, "pipeline_runs.db")


def worklist_db():
    """Care team's review status and notes per patient (SQLite). Kept across
    updates. Holds patient notes: never commit it."""
    return os.path.join(DATA_DIR, "worklist.db")


def reports_dir():
    """Folder for pipeline report CSVs. Computed on each call so tests that
    monkeypatch DATA_DIR are respected."""
    return os.path.join(DATA_DIR, REPORTS_SUBDIR)
