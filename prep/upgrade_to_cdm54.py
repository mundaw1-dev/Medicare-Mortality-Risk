"""Upgrade a legacy OMOP CDM (v5.0-5.2 style SynPUF export) to OMOP CDM v5.4.

Usage:  python upgrade_to_cdm54.py <input_dir> <output_dir>
        e.g. python upgrade_to_cdm54.py 2023-2025 2023-2025_cdm54

Input, either format (detected automatically):
  legacy : CDM_<TABLE>.csv.bz2 (uppercase headers, YYYYMMDD dates, "<X>_DATE 00:00:00" datetime columns)
           e.g. the OHDSI SynPUF 1k sample
  v5.3   : <table>.csv.gz or <table>.csv (lowercase CDM v5.3 headers, ISO dates)
           e.g. the OHDSI SynPUF 100k sample. v5.3 -> v5.4 renames: qualifier_source_value ->
           modifier_source_value; admitting_source_* -> admitted_from_*; discharge_to_* ->
           discharged_to_*; visit_detail_parent_id -> parent_visit_detail_id. Vocabulary tables in the
           input (e.g. drug_strength) are skipped: remap_vocab.py loads the current ones from Athena.
Output: <table>.csv.gz      v5.4 column names + order, ISO dates (YYYY-MM-DD), empty = NULL
        omop_cdm54.duckdb   all v5.4 tables created from OHDSI's official DuckDB DDL, populated
        upgrade_report.txt  what changed + validation results

Requires: pip install duckdb   (the official DDL + field spec are downloaded from the OHDSI GitHub
repo on first run and cached in ./_cdm54_spec/)

Changes applied (per the official v5.4 field spec + THEMIS conventions):
* Lowercase v5.4 names, v5.4 column order. "<X>_DATE 00:00:00" -> <x>_datetime.
* Renamed: procedure_occurrence.qualifier_source_value -> modifier_source_value;
  drug_exposure's unnamed column after drug_exposure_end_date -> drug_exposure_end_datetime.
* Dropped (removed in v5.4, and verified empty first): person.time_of_birth,
  observation.observation_time, observation_period.*_datetime (v5.4 has dates only).
* Added (empty unless derivable): all new v5.4 columns, e.g. visit admitted_from/discharged_to,
  condition_status, procedure_end_date, device unit/production_id, measurement/observation event
  links, location country/lat/long, visit_detail_id links.
* Derived:
  - person.birth_datetime = year/month/day_of_birth at 00:00:00
  - drug_exposure.verbatim_end_date = the source end date as given (THEMIS)
  - drug_exposure.drug_exposure_end_date (now required): source end date if given, else
    start + days_supply - 1 (THEMIS), else start date (days_supply 0/missing)
  - cdm_source row (cdm_version 'v5.4'; cdm_version_concept_id 0 - set the real ID from your
    vocabulary: SELECT concept_id FROM concept WHERE vocabulary_id='CDM' AND concept_class_id='CDM')
* NOT changed: concept IDs. Legacy type concepts (e.g. 38000175) are kept as-is; remapping them to
  the newer 'Type Concept' vocabulary needs the OHDSI vocabulary tables (Athena).
"""

import bz2
import csv
import datetime as dt
import io
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

import duckdb

SPEC_BASE = "https://raw.githubusercontent.com/OHDSI/CommonDataModel/main/inst"
SPEC_FILES = {
    "field_spec.csv": f"{SPEC_BASE}/csv/OMOP_CDMv5.4_Field_Level.csv",
    "ddl.sql": f"{SPEC_BASE}/ddl/5.4/duckdb/OMOPCDM_duckdb_5.4_ddl.sql",
}

RENAME = {("procedure_occurrence", "qualifier_source_value"): "modifier_source_value"}
UNNAMED = {("drug_exposure", 6): "drug_exposure_end_datetime"}
V53_RENAME = {
    ("procedure_occurrence", "qualifier_source_value"): "modifier_source_value",
    ("visit_occurrence", "admitting_source_concept_id"): "admitted_from_concept_id",
    ("visit_occurrence", "admitting_source_value"): "admitted_from_source_value",
    ("visit_occurrence", "discharge_to_concept_id"): "discharged_to_concept_id",
    ("visit_occurrence", "discharge_to_source_value"): "discharged_to_source_value",
    ("visit_detail", "admitting_source_concept_id"): "admitted_from_concept_id",
    ("visit_detail", "admitting_source_value"): "admitted_from_source_value",
    ("visit_detail", "discharge_to_concept_id"): "discharged_to_concept_id",
    ("visit_detail", "discharge_to_source_value"): "discharged_to_source_value",
    ("visit_detail", "visit_detail_parent_id"): "parent_visit_detail_id",
}
VOCAB_TABLES = {
    "concept",
    "vocabulary",
    "domain",
    "concept_class",
    "concept_relationship",
    "relationship",
    "concept_synonym",
    "concept_ancestor",
    "source_to_concept_map",
    "drug_strength",
}
DROP_IF_EMPTY = {
    ("person", "time_of_birth"),
    ("observation", "observation_time"),
    ("observation_period", "observation_period_start_datetime"),
    ("observation_period", "observation_period_end_datetime"),
}


def load_spec(cache: Path):
    cache.mkdir(exist_ok=True)
    for name, url in SPEC_FILES.items():
        p = cache / name
        if not p.exists():
            print(f"downloading {url}")
            p.write_bytes(urllib.request.urlopen(url, timeout=60).read())
    spec = {}
    for r in csv.DictReader(open(cache / "field_spec.csv", encoding="utf-8-sig")):
        spec.setdefault(r["cdmTableName"].lower(), []).append(
            (
                r["cdmFieldName"].lower(),
                r["cdmDatatype"].lower(),
                r["isRequired"].upper() == "TRUE",
            )
        )
    return spec, (cache / "ddl.sql").read_text()


def iso_date(v):  # 20240301 -> 2024-03-01
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if v else ""


def iso_datetime(v):  # "20240301 00:00:00" -> "2024-03-01 00:00:00"
    if not v:
        return ""
    d, _, t = v.partition(" ")
    return f"{iso_date(d)} {t or '00:00:00'}"


def target_name(table, i, src):
    s = src.strip().lower()
    if not s:
        return UNNAMED.get((table, i))
    if s.endswith(
        " 00:00:00"
    ):  # "condition_start_date 00:00:00" -> condition_start_datetime
        s = s[: -len(" 00:00:00")]
        s = s[: -len("_date")] + "_datetime" if s.endswith("_date") else s + "_datetime"
    return RENAME.get((table, s), s)


def convert_table(src: Path, table: str, fields: list, report: list) -> tuple[str, int]:
    lines = bz2.open(src, "rt", encoding="utf-8", newline="").read().splitlines()
    header = lines[0].split(",")
    rows = [l.split(",") for l in lines[1:]]
    names = [target_name(table, i, h) for i, h in enumerate(header)]
    spec_names = [f[0] for f in fields]
    types = {f[0]: f[1] for f in fields}

    src_idx = {}
    for i, n in enumerate(names):
        if n in spec_names:
            src_idx[n] = i
        elif n is None or (table, n) in DROP_IF_EMPTY:
            # Only drop a column if it carries no information: empty, or exactly "<date> 00:00:00".
            base = (
                header[i][: -len(" 00:00:00")]
                if header[i].endswith(" 00:00:00")
                else None
            )
            j = header.index(base) if base in header else None
            lossy = sum(
                1 for r in rows if r[i] and (j is None or r[i] != r[j] + " 00:00:00")
            )
            if lossy:
                raise ValueError(
                    f"{table}.{header[i]!r} is dropped in v5.4 but has {lossy} values "
                    "that aren't just its date at midnight"
                )
            why = (
                "empty"
                if not any(r[i] for r in rows)
                else f"identical to {base} at 00:00:00"
            )
            report.append(
                f"  dropped (not in v5.4, {why}): {header[i] or f'<unnamed col {i}>'}"
            )
        else:
            raise ValueError(
                f"{table}: source column {header[i]!r} -> {n!r} has no v5.4 home"
            )
    for n, i in src_idx.items():
        if header[i].strip().lower() != n:
            report.append(f"  renamed: {header[i] or f'<unnamed col {i}>'} -> {n}")
    added = [n for n in spec_names if n not in src_idx]

    derived = {}
    if table == "person":
        derived["birth_datetime"] = lambda r: (
            f"{int(r[src_idx['year_of_birth']]):04d}-{int(r[src_idx['month_of_birth']]):02d}-"
            f"{int(r[src_idx['day_of_birth']]):02d} 00:00:00"
            if r[src_idx["month_of_birth"]] and r[src_idx["day_of_birth"]]
            else ""
        )
    if table == "drug_exposure":
        s_i, e_i, d_i = (
            src_idx["drug_exposure_start_date"],
            src_idx["drug_exposure_end_date"],
            src_idx["days_supply"],
        )
        counts = {"source": 0, "days_supply": 0, "start": 0}

        def end_date(r):
            if r[e_i]:
                counts["source"] += 1
                return iso_date(r[e_i])
            start = dt.date(int(r[s_i][:4]), int(r[s_i][4:6]), int(r[s_i][6:8]))
            ds = int(float(r[d_i])) if r[d_i] else 0
            if ds > 0:
                counts["days_supply"] += 1
                return (start + dt.timedelta(days=ds - 1)).isoformat()
            counts["start"] += 1
            return start.isoformat()

        derived["drug_exposure_end_date"] = end_date
        derived["verbatim_end_date"] = lambda r: iso_date(r[e_i])
    for n in derived:
        if n in added:
            added.remove(n)
    report.append(f"  added (empty): {', '.join(added) if added else '-'}")
    if derived:
        report.append(f"  derived: {', '.join(derived)}")

    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(spec_names)
    for r in rows:
        row = []
        for n in spec_names:
            if n in derived:
                v = derived[n](r)
            elif n in src_idx:
                v = r[src_idx[n]]
                if types[n] == "date":
                    v = iso_date(v)
                elif types[n] == "datetime":
                    v = iso_datetime(v)
            else:
                v = ""
            row.append(v)
        w.writerow(row)
    if table == "drug_exposure":
        report.append(
            f"  drug_exposure_end_date from: source={counts['source']}, "
            f"start+days_supply-1={counts['days_supply']}, start date (no days_supply)={counts['start']}"
        )
    return out.getvalue(), len(rows)


def load_v53_table(con, src: Path, table: str, fields: list, report: list) -> int:
    """Load one lowercase CDM v5.3 CSV into the v5.4 table, streaming through DuckDB (no Python rows)."""
    rd = (
        f"read_csv('{src.as_posix()}', header=true, delim=',', quote='\"', all_varchar=true, "
        "sample_size=-1)"
    )
    header = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {rd}").fetchall()]
    spec_names = [f[0] for f in fields]
    src_of = {}
    for h in header:
        n = V53_RENAME.get((table, h.lower()), h.lower())
        if n in spec_names:
            src_of[n] = h
            if n != h.lower():
                report.append(f"  renamed: {h} -> {n}")
        else:
            filled = con.execute(
                f"SELECT count(*) FROM {rd} WHERE nullif(trim(\"{h}\"), '') IS NOT NULL"
            ).fetchone()[0]
            if filled:
                raise ValueError(
                    f"{table}: source column {h!r} has {filled} values and no v5.4 home"
                )
            report.append(f"  dropped (not in v5.4, empty): {h}")
    col = lambda n: f"nullif(trim(\"{src_of[n]}\"), '')"
    derived = {}
    if table == "person" and "birth_datetime" in spec_names:
        born = "CASE WHEN {m} IS NOT NULL AND {d} IS NOT NULL THEN make_timestamp({y}::INT, {m}::INT, {d}::INT, 0, 0, 0) END".format(
            y=col("year_of_birth"), m=col("month_of_birth"), d=col("day_of_birth")
        )
        derived["birth_datetime"] = (
            f"coalesce({col('birth_datetime')}::TIMESTAMP, {born})"
            if "birth_datetime" in src_of
            else born
        )
    if table == "drug_exposure":
        s, e = col("drug_exposure_start_date"), (
            col("drug_exposure_end_date")
            if "drug_exposure_end_date" in src_of
            else "NULL"
        )
        ds = (
            f"try_cast({col('days_supply')} AS DOUBLE)::INT"
            if "days_supply" in src_of
            else "NULL"
        )
        derived["drug_exposure_end_date"] = (
            f"coalesce({e}::DATE, CASE WHEN {ds} > 0 THEN {s}::DATE + ({ds} - 1) END, {s}::DATE)"
        )
        if "verbatim_end_date" not in src_of:
            derived["verbatim_end_date"] = f"{e}::DATE"
        c = con.execute(
            f"SELECT count(*) FILTER (WHERE {e} IS NOT NULL), "
            f"count(*) FILTER (WHERE {e} IS NULL AND {ds} > 0), "
            f"count(*) FILTER (WHERE {e} IS NULL AND coalesce({ds}, 0) <= 0) FROM {rd}"
        ).fetchone()
        report.append(
            f"  drug_exposure_end_date from: source={c[0]}, start+days_supply-1={c[1]}, "
            f"start date (no days_supply)={c[2]}"
        )
    added = [n for n in spec_names if n not in src_of and n not in derived]
    report.append(f"  added (empty): {', '.join(added) if added else '-'}")
    if derived:
        report.append(f"  derived (where empty): {', '.join(derived)}")
    exprs = [
        derived[n] if n in derived else (col(n) if n in src_of else "NULL")
        for n in spec_names
    ]
    con.execute(
        f"INSERT INTO {table} ({', '.join(spec_names)}) SELECT {', '.join(exprs)} FROM {rd}"
    )
    return con.execute(f"SELECT count(*) FROM {rd}").fetchone()[0]


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__.split("\n\n")[1])
    src_dir, out_dir = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    if src_dir == out_dir:
        sys.exit("Output folder must differ from the input folder.")
    files = sorted(src_dir.glob("CDM_*.csv.bz2"))
    legacy = bool(files)
    if not legacy:  # CDM v5.3 export: <table>.csv.gz / <table>.csv with lowercase names
        files = sorted(
            f
            for f in list(src_dir.glob("*.csv.gz")) + list(src_dir.glob("*.csv"))
            if f.name.split(".")[0] == f.name.split(".")[0].lower()
        )
    if not files:
        sys.exit(
            f"No CDM_*.csv.bz2 (legacy) or <table>.csv.gz (CDM v5.3) files in {src_dir}"
        )
    print(
        f"input format: {'legacy CDM_*.csv.bz2' if legacy else 'CDM v5.3 <table>.csv(.gz)'}",
        flush=True,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    spec, ddl = load_spec(Path(__file__).resolve().parent / "_cdm54_spec")

    # Build everything in a private temp folder, then copy finished files to out_dir. Nothing is
    # ever deleted in out_dir, and DuckDB's .wal log never lands next to the delivered database.
    tmp_dir = Path(tempfile.mkdtemp(prefix="cdm54_"))
    db_path = tmp_dir / "omop_cdm54.duckdb"
    con = duckdb.connect(str(db_path))
    if (
        not legacy
    ):  # large v5.3 inputs: let DuckDB stream without keeping row order (saves memory)
        con.execute("SET preserve_insertion_order=false")
    con.execute(f"SET temp_directory='{(tmp_dir / 'spill').as_posix()}'")
    con.execute(ddl.replace("@cdmDatabaseSchema.", ""))  # official v5.4 tables (all 39)

    report = [
        f"OMOP CDM v5.4 upgrade of {src_dir}",
        f"run {dt.datetime.now():%Y-%m-%d %H:%M}",
        f"input format: {'legacy CDM_*.csv.bz2' if legacy else 'CDM v5.3 <table>.csv(.gz)'}",
        "",
    ]
    counts = {}
    for f in files:
        table = (f.name[4:] if legacy else f.name).split(".")[0].lower()
        if table not in spec:
            raise ValueError(f"{f.name}: no v5.4 table called {table}")
        if table in VOCAB_TABLES:
            report += [
                f"[{table}]",
                "  skipped: vocabulary table (remap_vocab.py loads the current one from Athena)",
            ]
            print(f"{table:24} skipped (vocabulary table)", flush=True)
            continue
        report.append(f"[{table}]")
        if legacy:
            text, n = convert_table(f, table, spec[table], report)
            tmp = tmp_dir / f"{table}.csv"
            tmp.write_text(text, encoding="utf-8")
            con.execute(
                f"COPY {table} FROM '{tmp.as_posix()}' (HEADER, NULLSTR '')"
            )  # NOT NULL/types enforced
            tmp.unlink()
        else:
            n = load_v53_table(
                con, f, table, spec[table], report
            )  # NOT NULL/types enforced on INSERT
        counts[table] = n
        print(f"{table:24} {n:8} rows", flush=True)

    today = dt.date.today().isoformat()
    n_person = counts.get("person", 0)
    size = f"{round(n_person / 1000)}k" if n_person >= 1000 else str(n_person)
    con.execute(
        "INSERT INTO cdm_source VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            f"CMS DE-SynPUF {size} (dates rolled +15y to 2023-2025)",
            f"SynPUF{size}",
            "Medicare-Mortality-Risk",
            f"CMS 2008-2010 Data Entrepreneurs' Synthetic Public Use File, {n_person:,}-person sample; "
            f"dates shifted +15 years; upgraded from {'legacy CDM' if legacy else 'CDM v5.3'} to v5.4",
            None,
            "upgrade_to_cdm54.py",
            "2023-01-01",
            today,
            "v5.4",
            0,
            "unknown",
        ],
    )

    # ---- validation -------------------------------------------------------------------------
    report += ["", "Validation"]
    ok = True
    for t, n in counts.items():
        got = con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        ok &= got == n
        report.append(
            f"  rows {t:24} source={n:8} loaded={got:8} {'OK' if got == n else 'MISMATCH'}"
        )
    for t in counts:
        pk = f"{t}_id" if t not in ("death",) else "person_id"
        if pk in [c[0] for c in spec[t]]:
            dup = con.execute(
                f"SELECT count(*) - count(DISTINCT {pk}) FROM {t}"
            ).fetchone()[0]
            ok &= dup == 0
            report.append(
                f"  unique {t}.{pk}: {'OK' if dup == 0 else f'{dup} DUPLICATES'}"
            )
    for t, (s, e) in {
        "visit_occurrence": ("visit_start_date", "visit_end_date"),
        "condition_occurrence": ("condition_start_date", "condition_end_date"),
        "drug_exposure": ("drug_exposure_start_date", "drug_exposure_end_date"),
        "device_exposure": ("device_exposure_start_date", "device_exposure_end_date"),
        "observation_period": (
            "observation_period_start_date",
            "observation_period_end_date",
        ),
        "drug_era": ("drug_era_start_date", "drug_era_end_date"),
        "condition_era": ("condition_era_start_date", "condition_era_end_date"),
    }.items():
        if t in counts:
            bad = con.execute(f"SELECT count(*) FROM {t} WHERE {e} < {s}").fetchone()[0]
            ok &= bad == 0
            report.append(
                f"  {t}: end >= start {'OK' if bad == 0 else f'{bad} violations'}"
            )
    for t in counts:
        if "person_id" in [c[0] for c in spec[t]] and t != "person":
            orphans = con.execute(
                f"SELECT count(*) FROM {t} x WHERE NOT EXISTS "
                f"(SELECT 1 FROM person p WHERE p.person_id = x.person_id)"
            ).fetchone()[0]
            report.append(f"  {t}: person_id not in person = {orphans}")
    rng = con.execute(
        "SELECT min(visit_start_date), max(visit_end_date) FROM visit_occurrence"
    ).fetchone()
    report.append(f"  visit dates: {rng[0]} .. {rng[1]}")
    report += ["", "RESULT: " + ("PASS" if ok else "FAIL")]

    # ---- export CSVs from the typed tables ----------------------------------------------------
    for t in list(counts) + ["cdm_source"]:
        con.execute(
            f"COPY {t} TO '{(tmp_dir / (t + '.csv.gz')).as_posix()}' "
            f"(HEADER, DATEFORMAT '%Y-%m-%d', TIMESTAMPFORMAT '%Y-%m-%d %H:%M:%S')"
        )
    con.execute("CHECKPOINT")
    con.close()
    for f in [db_path] + sorted(tmp_dir.glob("*.csv.gz")):
        shutil.copyfile(f, out_dir / f.name)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    (out_dir / "upgrade_report.txt").write_text(
        "\n".join(report) + "\n", encoding="utf-8"
    )
    print("\n".join(report[report.index("Validation") :]))


if __name__ == "__main__":
    main()
