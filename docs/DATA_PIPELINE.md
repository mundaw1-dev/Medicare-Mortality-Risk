# Data pipeline (ETL)

Last updated 19 November 2026

The pipeline turns the SynPUF OMOP source files into one row per patient and the
leak-free tables the model trains and scores on. It runs as `BUILD.BAT` on its own,
or as the first half of `MAIN.BAT` (the app's **Update risk scores** button and the
nightly scheduled task). Docker runs the same steps through `docker/pipeline.sh`.

Each layer is its own DuckDB file in `data\`, and Bronze and Silver are rebuilt from
scratch on every run, so nothing left from an earlier run can flow through. The
steps run in order and the run stops at the first failure.

![Data pipeline: source files through Bronze, Silver and Gold to the model](images/etl-pipeline.png)

An editable vector copy is in [images/etl-pipeline.svg](images/etl-pipeline.svg).

| Step | Script | Reads | Writes |
|---|---|---|---|
| 0 | `generate_sample_data.py` (only if no source files are found) | nothing | sample source files |
| 1 | `ingest_bronze.py` | source files | `data\bronze_synpuf.duckdb` |
| 2 | `build_silver.py` | Bronze, `data\corrections\` | `data\silver_synpuf.duckdb` |
| 3 | `export_quarantine_metrics.py` | Silver | `data\reports\quarantine_metrics.csv` |
| 4 | `build_gold.py` | Silver | `data\gold_synpuf.duckdb`, `data\patient_summary.parquet`, `data\model_training.parquet` |
| 5 | `report_audit.py` | Silver | `data\reports\pipeline_audit_report.csv` (and an email, if set up) |

## Step 0: finding the sources

The pipeline scans the folder set by `SOURCE_DIR` in `config.py` (or the
`SOURCE_DIR` environment variable) and its subfolders for `.csv`, `.csv.gz` and
`.csv.bz2` files. Tables of the same name in different subfolders are combined,
but if the same patient ID then appears twice in `person`, Bronze stops with an
error naming the folders: the source folder holds two versions of one download.
`prep/README.md` explains how the default source folder is made. Folders the
pipeline writes to (`reports`, `logs`,
`corrections`, `models`, `evaluations`) are skipped. If no source files are found,
`generate_sample_data.py` creates a small sample so a fresh install still runs.

## Step 1: Bronze (extract)

Bronze loads every source file into DuckDB as it is.

- **One table per OMOP table.** File names become standard OMOP names: the `cdm_`
  prefix is dropped and hyphens become underscores, so `CDM_VISIT_OCCURRENCE.csv.bz2`
  loads into `visit_occurrence`. Column names are lower-cased and trimmed.
- **Every column is text,** exactly as in the file. Nothing is typed or changed.
- **Memory-safe loading.** DuckDB reads `.csv` and `.csv.gz` directly. It cannot read
  `.bz2`, so those go through pandas in chunks of 250,000 rows.
- **Several downloads can be combined.** Put each download in its own subfolder; files
  for the same table in different subfolders are appended into one table.

Bronze fails the run if:

- two files in the same folder map to the same table;
- a file has no rows;
- a file's columns don't match a table already loaded from another folder.

It warns, but carries on, if patient IDs repeat in `person` (for example, the same
patients downloaded twice).

## Step 2: Silver (transform)

Silver attaches Bronze read-only and does all its work inside DuckDB, so tables with
tens of millions of rows never have to fit in Python's memory. For each table with a
`person_id` column:

1. **Drop empty rows.** Rows where every column is blank are removed and counted.
2. **Fingerprint every row.** Each row gets a `_row_id`: the first 16 hex digits of
   the SHA-256 of its values, plus an occurrence number so identical rows stay
   distinct. The fingerprint is stable across rebuilds, which is how a correction
   finds its row again.
3. **Apply steward corrections** from `data\corrections\<table>.csv`, matched on
   `_row_id`. Only `person_id` can be corrected; if a row is listed twice, the last
   edit wins. A correction whose row no longer exists is counted as stale.
4. **Validate `person_id`.** A valid ID is a finite whole number (`101.0` passes,
   `101.7`, `abc` and blanks don't).
    - Valid rows go to the Silver table, in their original order.
    - Invalid rows go to `quarantine_<table>` exactly as loaded, with their `_row_id`.
5. **Type the columns.** A text column becomes `BIGINT` if every value is a whole
   number, or `DOUBLE` if every value is a number. Dates and every `*_source_value`
   column stay text, so ICD-9 codes such as `0389` keep their leading zero.
6. **Reconcile.** For every table:

   `Bronze rows = Silver rows + quarantined rows + empty rows dropped`

   The counts go to the `silver_reconciliation` table. Any table that doesn't add up
   fails the run.

Tables without a `person_id` column (such as `care_site`, `location` and `provider`)
only have empty rows dropped and their columns typed.

### Data-quality checks

Last, `silver_checks.py` checks the finished Silver tables. The checks change no
data: each finding (check, table, rows, an example patient) goes to the
`silver_quality_checks` table and `data\reports\silver_quality_checks.csv`, and
is printed in the log.

| Check | Finds | Stops the run? |
|---|---|---|
| `duplicate_person` | a `person_id` more than once in `person` | Yes |
| `implausible_birth` | year of birth missing, before 1900 or after the data ends | No |
| `unknown_person` | rows whose `person_id` is not in `person` | No |
| `unreadable_date` | events whose date is missing or can't be read | No |
| `after_death` | events dated more than 30 days after the patient's death | No |
| `outside_observation` | events outside every observation period | No |

On the 1,000-patient sample they find 717 events dated after death across six
tables. These don't affect the model: its inputs stop at the as-of date, and
patients who died before it aren't in the training table.

### Fixing quarantined rows

1. Run `python reprocess_quarantine.py`. It writes `data\corrections\<table>.csv`
   with every quarantined row, keyed by `_row_id`, and keeps any edits already made.
2. A data steward edits `person_id` in those files.
3. Run an update. Silver applies the corrections and moves the fixed rows into the
   Silver table. Rows that are still invalid stay quarantined.

`DEMO.BAT` walks through this with three deliberately bad rows.

## Step 3: quarantine metrics

`export_quarantine_metrics.py` writes the reconciliation counts per table to
`data\reports\quarantine_metrics.csv`.

## Step 4: Gold (load)

Gold is the single hand-off between data engineering and modelling. `build_gold.py`
builds:

- **`patient_summary`**: one row per patient with first and last observation dates,
  total visits, distinct facilities visited, whether a death is recorded, and a 0/1
  flag for each of 10 chronic conditions. A patient has a condition if any of their
  ICD-9 codes starts with one of its prefixes in `conditions.py`. Also exported to
  `data\patient_summary.parquet`.

It then calls `features.py` to build the two leak-free model tables:

- **`model_training`**: patients alive and under observation on the as-of date (one
  prediction window, 365 days by default, before the data ends) whose outcome is
  known: followed to the end of the window, or died within it. Someone who leaves
  the data part-way might have died unrecorded, so they are left out rather than
  counted as survivors. Every feature comes from events strictly before the as-of
  date; the label is death within the window after it. Also exported to
  `data\model_training.parquet`.
- **`patient_features`**: everyone alive and still under observation at the end of
  the data, with the same features as of that date, ready to be scored.

The counting runs inside DuckDB, so only one row per patient reaches Python.

## Step 5: audit

`report_audit.py` writes `data\reports\pipeline_audit_report.csv`, showing valid
against quarantined rows for each table, and emails it if email is set up in `.env`.

## Around every run

- **Run history.** `run_history.py` records each run's start time, duration, exit
  code, row counts and the step that failed in `data\pipeline_runs.db`. See it on the
  app's History tab, or with `python run_history.py report`.
- **Unattended runs.** When run by the nightly scheduled task, output goes to a log
  in `data\logs\`, and `notify_failure.py` sends a Slack or email alert if a step
  fails.
- **Log clean-up.** `cleanup_logs.py` removes old logs at the end of each run.

## What the pipeline doesn't check yet

Silver validates only that `person_id` is a whole number. It does not yet check:

- that each `person_id` exists in `person` (orphan IDs);
- for duplicate primary keys;
- that start dates come before end dates;
- for events recorded after a patient's death.

These checks, an empty-Gold guard and PostgreSQL support exist in the standalone
pipeline package and are still to be merged in (see
[PROJECT_BRIEF.md](PROJECT_BRIEF.md#next-steps)).

## Known data issue

SynPUF never codes a visit as an emergency (`visit_concept_id` 9203), and about 85% of
its visits have concept 0 (unmapped). The `er_visits` feature is therefore always 0 on
this data.
