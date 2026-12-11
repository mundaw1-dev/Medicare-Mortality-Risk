# ingest_bronze.py
"""Bronze: load every source file into DuckDB as-is, one table per OMOP table.
Every column is stored as text exactly as it appears in the file; Silver gives
columns their types.

Source files can sit directly in data\\ or in subfolders of it, one subfolder per
download (e.g. data\\synpuf_part1\\, data\\synpuf_part2\\). Files for the same
table in different folders are combined into one table. Within one folder there
must be one file per table. Large files are read in chunks, so a 100,000-patient
extract doesn't need to fit in memory at once.
"""

import os
import time

import pandas as pd

import config
import db

SOURCE_EXTENSIONS = (".csv", ".csv.gz", ".csv.bz2")
# Folders inside data\ that hold the pipeline's own output, never source data.
SKIP_DIRS = {"reports", "logs", "corrections", "models", "evaluations"}
CHUNK_ROWS = 250_000


def _find_source_files(data_dir):
    """Sorted source files in data_dir (not subfolders), skipping pipeline reports."""
    files = []
    for f in sorted(os.listdir(data_dir)):
        if not f.lower().endswith(SOURCE_EXTENSIONS):
            continue
        if f in config.PIPELINE_OUTPUT_CSVS:
            # Left over from older runs that wrote reports into DATA_DIR.
            print(f"[SKIP] {f} is a pipeline report, not source data. Delete it.")
            continue
        files.append(f)
    return files


def find_all_sources(data_dir=None):
    """Source files in data_dir and its subfolders, as paths relative to it."""
    data_dir = data_dir or config.source_dir()
    if not os.path.isdir(data_dir):
        return []
    found = [f for f in _find_source_files(data_dir)]
    for sub in sorted(os.listdir(data_dir)):
        path = os.path.join(data_dir, sub)
        if not os.path.isdir(path) or sub in SKIP_DIRS or sub.startswith("."):
            continue
        found += [os.path.join(sub, f) for f in _find_source_files(path)]
    return found


def _table_name(filename):
    """'CDM_Visit-Occurrence.csv.bz2' -> 'visit_occurrence'.

    The 'cdm_' prefix used by the CMS SynPUF OMOP extracts is dropped so tables
    get the standard OMOP names that the Gold layer queries.
    """
    name = os.path.basename(filename).lower()
    for ext in (".gz", ".bz2", ".csv"):
        name = name.removesuffix(ext)
    if name != "cdm_source":  # an OMOP table whose real name starts with cdm_
        name = name.removeprefix("cdm_")
    return name.replace("-", "_")


def _check_duplicate_tables(files):
    """Fail if two files in the SAME folder would load into the same table,
    rather than letting one silently overwrite or double the other."""
    by_key = {}
    for f in files:
        by_key.setdefault((os.path.dirname(f), _table_name(f)), []).append(f)
    clashes = {k: fs for k, fs in by_key.items() if len(fs) > 1}
    if clashes:
        lines = "\n".join(
            f"  {table}: {', '.join(os.path.basename(f) for f in fs)}"
            + (f" (in {folder})" if folder else "")
            for (folder, table), fs in clashes.items()
        )
        raise ValueError(
            "Several source files map to the same table. Keep one file per "
            f"table in each folder of {config.source_dir()}:\n{lines}"
        )


def _clean(name):
    return name.lower().strip()


def _load_file(conn, path, table, first):
    """Add one file to its table, every column as text. Returns rows loaded.
    .csv and .csv.gz are read by DuckDB directly (fast, little memory); .csv.bz2,
    which DuckDB can't read, goes through pandas in chunks."""
    if path.lower().endswith(".bz2"):
        return _load_file_pandas(conn, path, table, first)
    source = f"read_csv({db.literal(path)}, header=true, all_varchar=true)"
    names = [r[0] for r in conn.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()]
    select = ", ".join(f"{db.quote(n)} AS {db.quote(_clean(n))}" for n in names)
    if not first:
        _check_columns(conn, table, [_clean(n) for n in names])
        db.run(
            conn, f"INSERT INTO {db.quote(table)} BY NAME SELECT {select} FROM {source}"
        )
    else:
        target = db.quote(table)
        db.run(
            conn, f"CREATE OR REPLACE TABLE {target} AS SELECT {select} FROM {source}"
        )
    rows = db.scalar(conn, f"SELECT COUNT(*) FROM {source}")[0]
    if rows == 0:
        raise ValueError("the file has no rows")
    return rows


def _check_columns(conn, table, columns):
    if sorted(db.columns(conn, table)) != sorted(columns):
        raise ValueError(
            f"its columns don't match the '{table}' table already loaded "
            "from another folder"
        )


def _load_file_pandas(conn, path, table, first):
    rows = 0
    reader = pd.read_csv(path, compression="infer", dtype=str, chunksize=CHUNK_ROWS)
    for chunk in reader:
        chunk.columns = [_clean(c) for c in chunk.columns]
        if not first and rows == 0:
            _check_columns(conn, table, list(chunk.columns))
        db.write(
            conn, chunk, table, mode="replace" if first and rows == 0 else "append"
        )
        rows += len(chunk)
    if rows == 0:
        raise ValueError("the file has no rows")
    return rows


def _check_duplicate_people(conn, person_files):
    """Stop if a patient appears more than once in the person table. That happens
    when the source folder holds the same patients twice, e.g. the original
    2008-2010 files beside a date-shifted 2023-2025 copy: every table would be
    doubled, and death dates from one copy would cut the other's history short."""
    if "person_id" not in db.columns(conn, "person"):
        return
    total, distinct = db.scalar(
        conn, "SELECT COUNT(*), COUNT(DISTINCT person_id) FROM person"
    )
    if total != distinct:
        folders = sorted({os.path.dirname(f) or "(top level)" for f in person_files})
        raise ValueError(
            f"{total - distinct:,} patient IDs appear more than once in the person "
            f"table, loaded from: {', '.join(folders)}. These look like copies of "
            "the same patients. Point SOURCE_DIR at the one folder you want "
            "(config.py or .env)."
        )


def build_bronze_layer():
    source = config.source_dir()
    print(f"Scanning for CSV/CSV.GZ/CSV.BZ2 files in {source}...")
    if not os.path.exists(source):
        raise FileNotFoundError(f"Source folder not found at {source}.")

    files = find_all_sources(source)
    folders = sorted({os.path.dirname(f) or "." for f in files})
    print(f"Found {len(files)} source files in {len(folders)} folder(s)\n")
    if not files:
        raise FileNotFoundError(f"No source CSV files found in {source}.")
    _check_duplicate_tables(files)

    # Rebuild Bronze from scratch so tables from earlier runs (or from files
    # since removed) can't flow on into Silver.
    os.makedirs(os.path.dirname(config.BRONZE_DB), exist_ok=True)
    db.remove(config.BRONZE_DB)
    conn = db.connect(config.BRONZE_DB)

    failed, loaded = [], set()
    for i, file in enumerate(files, 1):
        table = _table_name(file)
        path = os.path.join(source, file)
        size = os.path.getsize(path) / 1e6
        print(f"({i}/{len(files)}) Loading {file} ({size:,.1f} MB)...", flush=True)
        started = time.monotonic()
        try:
            rows = _load_file(conn, path, table, table not in loaded)
            loaded.add(table)
            print(
                f"Loaded table: {table} ({rows:,} rows in "
                f"{time.monotonic() - started:.0f}s)",
                flush=True,
            )
        except Exception as e:
            print(f"[ERROR] Failed to process {file}: {e}")
            failed.append(file)

    try:
        if failed:
            raise RuntimeError(f"Bronze layer failed for file(s): {', '.join(failed)}")
        person_files = [f for f in files if _table_name(f) == "person"]
        _check_duplicate_people(conn, person_files)
    finally:
        conn.close()
    print(f"\nBronze database created successfully at:\n{config.BRONZE_DB}")


if __name__ == "__main__":
    build_bronze_layer()
