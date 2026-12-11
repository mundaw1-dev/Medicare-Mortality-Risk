# etl/ehr_to_omop.py
"""ETL: a hospital EHR export -> OMOP Common Data Model CSV files.

    Extract    read the eight export files as text, check the columns are there
    Transform  clean, standardise and map each kind of record to its OMOP table:
                 patients     -> person, location
                 encounters   -> visit_occurrence, care_site
                 diagnoses    -> condition_occurrence
                 medications  -> drug_exposure
                 labs, vitals -> measurement
                 procedures   -> procedure_occurrence
                 deaths       -> death
               then derive observation_period (first record to death or extract)
    Validate   every event belongs to a known person; nothing after death; every
               source row is either written, rejected with a reason, or dropped
               as a duplicate (in = out + rejected + duplicates, per source)
    Load       write CDM_<TABLE>.csv, the same layout as the SynPUF OMOP files,
               so the Bronze -> Silver -> Gold pipeline loads them unchanged

Rejected rows go to rejects.csv with the reason; etl_report.md summarises the run.

    python -m etl.ehr_to_omop --source data_ehr_source --out data_ehr_omop

Then point the pipeline at the output: SOURCE_DIR=data_ehr_omop (config.py or
.env) and run an Update.
"""

import argparse
import json
import os
import re
import time

import numpy as np
import pandas as pd

VOCAB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vocab")
EHR_TYPE = 32817  # OMOP type concept: record comes from an EHR
ICD10 = re.compile(r"^[A-Z]\d{2}(\.[0-9A-Z]{1,4})?$")
OPCS4 = re.compile(r"^[A-Z]\d{2}(\.\d)?$")

REQUIRED = {
    "patients": ["mrn", "sex", "dob", "postcode", "record_updated"],
    "encounters": ["encounter_id", "mrn", "type", "start", "end", "site"],
    "diagnoses": ["encounter_id", "mrn", "icd10", "diag_date"],
    "medications": ["mrn", "drug", "start", "stop"],
    "labs": ["mrn", "loinc", "result", "unit", "taken"],
    "vitals": ["mrn", "recorded", "sbp", "dbp", "pulse", "weight_kg", "height_cm"],
    "procedures": ["mrn", "encounter_id", "opcs4", "proc_date"],
    "deaths": ["mrn", "date_of_death", "cause_icd10"],
}
VITALS = ["sbp", "dbp", "pulse", "weight_kg", "height_cm"]


class Ledger:
    """Counts per source file (read, written, rejected, duplicates) and keeps
    every rejected row with its reason."""

    def __init__(self):
        self.counts, self.rejects = {}, []

    def read(self, source, n):
        self.counts[source] = {"read": n, "written": 0, "rejected": 0, "duplicates": 0}

    def reject(self, source, rows, reason):
        """Record rows (a DataFrame) as rejected; returns how many."""
        if len(rows):
            self.counts[source]["rejected"] += len(rows)
            for rec in rows.drop(columns=["_row"], errors="ignore").to_dict("records"):
                self.rejects.append(
                    {
                        "source": source,
                        "reason": reason,
                        "record": json.dumps(rec, default=str),
                    }
                )
        return len(rows)

    def drop_duplicates(self, source, n):
        self.counts[source]["duplicates"] += n

    def wrote(self, source, n):
        self.counts[source]["written"] += n

    def balanced(self):
        return {
            s: c["read"] == c["written"] + c["rejected"] + c["duplicates"]
            for s, c in self.counts.items()
        }


# ---- Extract -----------------------------------------------------------------
def extract(source):
    tables = {}
    for name, cols in REQUIRED.items():
        path = os.path.join(source, f"{name}.csv")
        if not os.path.exists(path):
            raise FileNotFoundError(f"{name}.csv is missing from {source}")
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        missing = [c for c in cols if c not in df.columns]
        if missing:
            raise ValueError(f"{name}.csv has no column(s): {', '.join(missing)}")
        df = df.apply(lambda s: s.str.strip())
        df["_row"] = np.arange(len(df))
        tables[name] = df
    return tables


def _vocab(name, key):
    df = pd.read_csv(os.path.join(VOCAB, f"{name}.csv"), dtype=str)
    return df.set_index(key)


# ---- Helpers -----------------------------------------------------------------
def parse_dates(s):
    """'2024-03-05', '2024-03-05 14:30' or UK '05/03/2024' -> Timestamp (NaT if
    none of these)."""
    s = s.fillna("").astype(str).str.strip()
    iso = pd.to_datetime(
        s.where(s.str.match(r"^\d{4}-\d{2}-\d{2}")), format="ISO8601", errors="coerce"
    )
    uk = pd.to_datetime(
        s.where(s.str.match(r"^\d{2}/\d{2}/\d{4}$")), format="%d/%m/%Y", errors="coerce"
    )
    return iso.fillna(uk)


def _ymd(ts):
    return ts.dt.strftime("%Y-%m-%d")


def _known_person(ledger, source, df, xwalk):
    """Attach person_id; reject rows for patients not in patients.csv."""
    df = df.copy()
    df["person_id"] = df["mrn"].map(xwalk)
    ledger.reject(
        source,
        df[df["person_id"].isna()],
        "patient not in patients.csv, or their record was rejected",
    )
    df = df[df["person_id"].notna()].copy()
    df["person_id"] = df["person_id"].astype("int64")
    return df


def _drop_exact_duplicates(ledger, source, df):
    cols = [c for c in df.columns if c != "_row"]
    dup = df.duplicated(subset=cols)
    ledger.drop_duplicates(source, int(dup.sum()))
    return df[~dup]


def _before_death(ledger, source, df, date_col, deaths):
    """Reject events more than a day after the patient's recorded death."""
    death = pd.to_datetime(df["person_id"].map(deaths))  # NaT if alive
    late = death.notna() & (df[date_col] > death + pd.Timedelta(days=1))
    ledger.reject(source, df[late], "recorded after the patient's death")
    return df[~late]


def _bad_dates(ledger, source, df, col):
    bad = df[col].isna()
    ledger.reject(source, df[bad], f"{col} missing or not a date")
    return df[~bad]


# ---- Transform ---------------------------------------------------------------
def person(ledger, pts, extract_date):
    src = "patients"
    ledger.read(src, len(pts))
    # One record per patient: the most recently updated wins.
    pts = pts.assign(_upd=pd.to_datetime(pts["record_updated"], errors="coerce"))
    pts = pts.sort_values(["mrn", "_upd"], na_position="first")
    superseded = pts.duplicated("mrn", keep="last")
    ledger.drop_duplicates(src, int(superseded.sum()))
    pts = pts[~superseded].copy()

    pts["_dob"] = parse_dates(pts["dob"])
    bad = pts["_dob"].isna() | (pts["_dob"] > extract_date)
    ledger.reject(src, pts[bad], "date of birth missing, unreadable or in the future")
    pts = pts[~bad].sort_values("mrn").copy()

    gender = _vocab("gender", "source_value")["concept_id"]
    pts["gender_concept_id"] = (
        pts["sex"].str.lower().map(gender).fillna(0).astype("int64")
    )
    postcodes = sorted(pts["postcode"].replace("", np.nan).dropna().unique())
    loc_id = {p: i + 1 for i, p in enumerate(postcodes)}
    pts["person_id"] = np.arange(1, len(pts) + 1)
    out = pd.DataFrame(
        {
            "person_id": pts["person_id"],
            "gender_concept_id": pts["gender_concept_id"],
            "year_of_birth": pts["_dob"].dt.year,
            "month_of_birth": pts["_dob"].dt.month,
            "day_of_birth": pts["_dob"].dt.day,
            "birth_datetime": _ymd(pts["_dob"]),
            "race_concept_id": 0,
            "ethnicity_concept_id": 0,
            "location_id": pts["postcode"].map(loc_id).astype("Int64"),
            "provider_id": pd.NA,
            "care_site_id": pd.NA,
            "person_source_value": pts["mrn"],
            "gender_source_value": pts["sex"],
            "race_source_value": pts.get("ethnicity", ""),
            "ethnicity_source_value": "",
        }
    )
    ledger.wrote(src, len(out))
    location = pd.DataFrame(
        {
            "location_id": list(loc_id.values()),
            "address_1": "",
            "address_2": "",
            "city": "",
            "state": "",
            "zip": list(loc_id.keys()),
            "county": "",
            "location_source_value": list(loc_id.keys()),
        }
    )
    xwalk = dict(zip(pts["mrn"], pts["person_id"]))
    dob = dict(zip(pts["person_id"], pts["_dob"]))
    return out, location, xwalk, dob


def death(ledger, deaths, xwalk, dob, extract_date):
    src = "deaths"
    ledger.read(src, len(deaths))
    d = _known_person(ledger, src, deaths, xwalk)
    d["_date"] = parse_dates(d["date_of_death"])
    d = _bad_dates(ledger, src, d, "_date")
    impossible = (d["_date"] < d["person_id"].map(dob)) | (d["_date"] > extract_date)
    ledger.reject(src, d[impossible], "death before birth or after the extract date")
    d = d[~impossible].sort_values(["person_id", "_date"])
    dup = d.duplicated("person_id")  # repeat registrations: keep the earliest
    ledger.drop_duplicates(src, int(dup.sum()))
    d = d[~dup]
    out = pd.DataFrame(
        {
            "person_id": d["person_id"],
            "death_date": _ymd(d["_date"]),
            "death_datetime": _ymd(d["_date"]),
            "death_type_concept_id": EHR_TYPE,
            "cause_concept_id": 0,
            "cause_source_value": d["cause_icd10"].str.upper(),
            "cause_source_concept_id": 0,
        }
    )
    ledger.wrote(src, len(out))
    return out, dict(zip(d["person_id"], d["_date"]))


def visits(ledger, enc, xwalk, deaths):
    src = "encounters"
    ledger.read(src, len(enc))
    enc = _drop_exact_duplicates(ledger, src, enc)
    dup_id = enc.duplicated("encounter_id")
    ledger.reject(src, enc[dup_id], "encounter_id used twice with different details")
    enc = _known_person(ledger, src, enc[~dup_id], xwalk)
    vt = _vocab("visit_type", "source_value")["concept_id"].astype("int64")
    enc["visit_concept_id"] = enc["type"].str.lower().map(vt)
    ledger.reject(src, enc[enc["visit_concept_id"].isna()], "unknown encounter type")
    enc = enc[enc["visit_concept_id"].notna()].copy()
    enc["_start"], enc["_end"] = parse_dates(enc["start"]), parse_dates(enc["end"])
    enc = _bad_dates(ledger, src, enc, "_start")
    enc["_end"] = enc["_end"].fillna(enc["_start"])
    backwards = enc["_end"] < enc["_start"]
    ledger.reject(src, enc[backwards], "ends before it starts")
    enc = _before_death(ledger, src, enc[~backwards], "_start", deaths)
    enc = enc.sort_values(["person_id", "_start", "encounter_id"])

    sites = sorted(enc["site"].replace("", np.nan).dropna().unique())
    site_id = {s: i + 1 for i, s in enumerate(sites)}
    enc["visit_occurrence_id"] = np.arange(1, len(enc) + 1)
    out = pd.DataFrame(
        {
            "visit_occurrence_id": enc["visit_occurrence_id"],
            "person_id": enc["person_id"],
            "visit_concept_id": enc["visit_concept_id"].astype("int64"),
            "visit_start_date": _ymd(enc["_start"]),
            "visit_start_datetime": enc["_start"].dt.strftime("%Y-%m-%d %H:%M"),
            "visit_end_date": _ymd(enc["_end"]),
            "visit_end_datetime": enc["_end"].dt.strftime("%Y-%m-%d %H:%M"),
            "visit_type_concept_id": EHR_TYPE,
            "provider_id": pd.NA,
            "care_site_id": enc["site"].map(site_id).astype("Int64"),
            "visit_source_value": enc["type"],
            "visit_source_concept_id": 0,
        }
    )
    ledger.wrote(src, len(out))
    care_site = pd.DataFrame(
        {
            "care_site_id": list(site_id.values()),
            "care_site_name": list(site_id.keys()),
            "place_of_service_concept_id": 0,
            "location_id": pd.NA,
            "care_site_source_value": list(site_id.keys()),
            "place_of_service_source_value": "",
        }
    )
    visit_of = dict(zip(enc["encounter_id"], enc["visit_occurrence_id"]))
    return out, care_site, visit_of


def normalise_icd10(code):
    """' i50.9 ' / 'I509' / 'i509' -> 'I50.9'."""
    c = code.str.upper().str.replace(r"[\s.]", "", regex=True)
    return c.where(c.str.len() <= 3, c.str[:3] + "." + c.str[3:])


def conditions(ledger, dx, xwalk, visit_of, deaths):
    src = "diagnoses"
    ledger.read(src, len(dx))
    dx = _drop_exact_duplicates(ledger, src, dx)
    dx = _known_person(ledger, src, dx, xwalk)
    dx["_code"] = normalise_icd10(dx["icd10"])
    bad = ~dx["_code"].str.match(ICD10)
    ledger.reject(src, dx[bad], "not an ICD-10 code")
    dx = dx[~bad].copy()
    dx["_date"] = parse_dates(dx["diag_date"])
    dx = _before_death(
        ledger, src, _bad_dates(ledger, src, dx, "_date"), "_date", deaths
    )
    out = pd.DataFrame(
        {
            "condition_occurrence_id": np.arange(1, len(dx) + 1),
            "person_id": dx["person_id"],
            "condition_concept_id": 0,  # ICD-10 -> SNOMED needs the Athena vocabulary
            "condition_start_date": _ymd(dx["_date"]),
            "condition_end_date": "",
            "condition_type_concept_id": EHR_TYPE,
            "visit_occurrence_id": dx["encounter_id"].map(visit_of).astype("Int64"),
            "condition_source_value": dx["_code"],
            "condition_source_concept_id": 0,
        }
    )
    ledger.wrote(src, len(out))
    return out


def drugs(ledger, meds, xwalk, deaths):
    src = "medications"
    ledger.read(src, len(meds))
    meds = _drop_exact_duplicates(ledger, src, meds)
    meds = _known_person(ledger, src, meds, xwalk)
    meds["_start"], meds["_stop"] = parse_dates(meds["start"]), parse_dates(
        meds["stop"]
    )
    meds = _bad_dates(ledger, src, meds, "_start")
    meds["_stop"] = meds["_stop"].fillna(meds["_start"])
    back = meds["_stop"] < meds["_start"]
    ledger.reject(src, meds[back], "stops before it starts")
    meds = _before_death(ledger, src, meds[~back], "_start", deaths)
    vocab = pd.read_csv(os.path.join(VOCAB, "drug.csv"), dtype=str)
    name = meds["drug"].str.lower()
    concept = pd.Series(0, index=meds.index, dtype="int64")
    for kw, cid in zip(vocab["keyword"], vocab["concept_id"].astype("int64")):
        hit = (concept == 0) & name.str.contains(kw, regex=False)
        concept[hit] = cid
    out = pd.DataFrame(
        {
            "drug_exposure_id": np.arange(1, len(meds) + 1),
            "person_id": meds["person_id"],
            "drug_concept_id": concept,
            "drug_exposure_start_date": _ymd(meds["_start"]),
            "drug_exposure_end_date": _ymd(meds["_stop"]),
            "drug_type_concept_id": EHR_TYPE,
            "quantity": pd.NA,
            "days_supply": (meds["_stop"] - meds["_start"]).dt.days,
            "drug_source_value": meds["drug"],
            "drug_source_concept_id": 0,
        }
    )
    ledger.wrote(src, len(out))
    return out


def _number(s):
    """'42' -> 42.0, '<5' -> 5.0, '>200' -> 200.0, 'haemolysed' -> NaN."""
    return pd.to_numeric(s.str.replace(r"^[<>]=?", "", regex=True), errors="coerce")


def measurements(ledger, labs, vitals, xwalk, deaths):
    mvocab = _vocab("measurement", "source_code")
    conv = pd.read_csv(os.path.join(VOCAB, "unit_conversion.csv"), dtype=str)
    conv = {
        (r.source_code, r.from_unit): (r.to_unit, float(r.multiply_by))
        for r in conv.itertuples()
    }
    rows = []

    # Labs: one row each; convert units; keep non-numeric results as text
    src = "labs"
    ledger.read(src, len(labs))
    labs = _drop_exact_duplicates(ledger, src, labs)
    labs = _known_person(ledger, src, labs, xwalk)
    unknown = ~labs["loinc"].isin(mvocab.index)
    ledger.reject(src, labs[unknown], "lab code not in the measurement mapping")
    labs = labs[~unknown].copy()
    labs["_date"] = parse_dates(labs["taken"])
    labs = _before_death(
        ledger, src, _bad_dates(ledger, src, labs, "_date"), "_date", deaths
    )
    factor = [conv.get((c, u.lower())) for c, u in zip(labs["loinc"], labs["unit"])]
    no_unit = pd.Series([f is None for f in factor], index=labs.index)
    ledger.reject(src, labs[no_unit], "unit not convertible to the standard unit")
    labs = labs[~no_unit].copy()
    mult = np.array([f[1] for f in factor if f is not None])
    labs["_value"] = _number(labs["result"]) * mult
    lo = labs["loinc"].map(mvocab["low"]).astype(float)
    hi = labs["loinc"].map(mvocab["high"]).astype(float)
    wild = labs["_value"].notna() & ((labs["_value"] < lo) | (labs["_value"] > hi))
    ledger.reject(src, labs[wild], "value outside the plausible range")
    labs = labs[~wild]
    rows.append(
        pd.DataFrame(
            {
                "person_id": labs["person_id"],
                "code": labs["loinc"],
                "_date": labs["_date"],
                "value": labs["_value"].round(2),
                "source": labs["result"],
                "unit_source": labs["unit"],
            }
        )
    )
    ledger.wrote(src, len(labs))

    # Vitals: wide -> one row per reading; implausible readings rejected
    src = "vitals"
    long = vitals.melt(
        id_vars=["_row", "mrn", "recorded"],
        value_vars=VITALS,
        var_name="code",
        value_name="result",
    )
    long = long[long["result"] != ""]
    ledger.read(src, len(long))
    long = _drop_exact_duplicates(ledger, src, long)
    long = _known_person(ledger, src, long, xwalk)
    long["_date"] = parse_dates(long["recorded"])
    long = _before_death(
        ledger, src, _bad_dates(ledger, src, long, "_date"), "_date", deaths
    )
    long["_value"] = pd.to_numeric(long["result"], errors="coerce")
    lo = long["code"].map(mvocab["low"]).astype(float)
    hi = long["code"].map(mvocab["high"]).astype(float)
    wild = long["_value"].isna() | (long["_value"] < lo) | (long["_value"] > hi)
    ledger.reject(src, long[wild], "reading missing or outside the plausible range")
    long = long[~wild]
    rows.append(
        pd.DataFrame(
            {
                "person_id": long["person_id"],
                "code": long["code"],
                "_date": long["_date"],
                "value": long["_value"],
                "source": long["result"],
                "unit_source": long["code"].map(mvocab["unit"]),
            }
        )
    )
    ledger.wrote(src, len(long))

    m = pd.concat(rows, ignore_index=True)
    return pd.DataFrame(
        {
            "measurement_id": np.arange(1, len(m) + 1),
            "person_id": m["person_id"],
            "measurement_concept_id": m["code"]
            .map(mvocab["concept_id"])
            .astype("int64"),
            "measurement_date": _ymd(m["_date"]),
            "measurement_type_concept_id": EHR_TYPE,
            "operator_concept_id": pd.NA,
            "value_as_number": m["value"],
            "value_as_concept_id": pd.NA,
            "unit_concept_id": m["code"].map(mvocab["unit_concept_id"]).astype("int64"),
            "range_low": pd.NA,
            "range_high": pd.NA,
            "measurement_source_value": m["code"],
            "measurement_source_concept_id": 0,
            "unit_source_value": m["unit_source"],
            "value_source_value": m["source"],
        }
    )


def procedures(ledger, procs, xwalk, visit_of, deaths):
    src = "procedures"
    ledger.read(src, len(procs))
    procs = _drop_exact_duplicates(ledger, src, procs)
    procs = _known_person(ledger, src, procs, xwalk)
    procs["_code"] = procs["opcs4"].str.upper().str.replace(" ", "")
    bad = ~procs["_code"].str.match(OPCS4)
    ledger.reject(src, procs[bad], "not an OPCS-4 code")
    procs = procs[~bad].copy()
    procs["_date"] = parse_dates(procs["proc_date"])
    procs = _before_death(
        ledger, src, _bad_dates(ledger, src, procs, "_date"), "_date", deaths
    )
    out = pd.DataFrame(
        {
            "procedure_occurrence_id": np.arange(1, len(procs) + 1),
            "person_id": procs["person_id"],
            "procedure_concept_id": 0,  # OPCS-4 -> SNOMED needs the Athena vocabulary
            "procedure_date": _ymd(procs["_date"]),
            "procedure_type_concept_id": EHR_TYPE,
            "visit_occurrence_id": procs["encounter_id"].map(visit_of).astype("Int64"),
            "procedure_source_value": procs["_code"],
            "procedure_source_concept_id": 0,
        }
    )
    ledger.wrote(src, len(out))
    return out


def observation_period(person_df, events, deaths, extract_date):
    """One period per person: first record to death or the extract date."""
    firsts = (
        pd.concat(
            [
                pd.DataFrame({"person_id": e["person_id"], "d": pd.to_datetime(e[col])})
                for e, col in events
            ]
        )
        .groupby("person_id")["d"]
        .min()
    )
    ids = person_df["person_id"]
    start = ids.map(firsts)
    end = ids.map(deaths).fillna(extract_date)
    keep = start.notna()
    end = np.maximum(end[keep], start[keep])
    return pd.DataFrame(
        {
            "observation_period_id": np.arange(1, int(keep.sum()) + 1),
            "person_id": ids[keep].values,
            "observation_period_start_date": _ymd(start[keep]).values,
            "observation_period_end_date": _ymd(pd.Series(end)).values,
            "period_type_concept_id": EHR_TYPE,
        }
    ), int((~keep).sum())


# ---- Validate ----------------------------------------------------------------
def validate(omop, ledger):
    """Checks that must hold before the files are written. Returns problems."""
    problems = []
    people = set(omop["person"]["person_id"])
    for name, df in omop.items():
        if "person_id" in df.columns and name != "person":
            orphans = int((~df["person_id"].isin(people)).sum())
            if orphans:
                problems.append(f"{name}: {orphans} rows for unknown persons")
    for src, ok in ledger.balanced().items():
        if not ok:
            problems.append(f"{src}: rows read != written + rejected + duplicates")
    dated = {
        "visit_occurrence": "visit_start_date",
        "condition_occurrence": "condition_start_date",
        "drug_exposure": "drug_exposure_start_date",
        "measurement": "measurement_date",
        "procedure_occurrence": "procedure_date",
    }
    op = omop["observation_period"].set_index("person_id")
    for name, col in dated.items():
        d = omop[name]
        s = d["person_id"].map(op["observation_period_start_date"])
        e = d["person_id"].map(op["observation_period_end_date"])
        outside = int(((d[col] < s) | (d[col] > e)).sum())
        if outside:
            problems.append(f"{name}: {outside} rows outside the observation period")
    return problems


# ---- Load --------------------------------------------------------------------
def load(omop, out):
    os.makedirs(out, exist_ok=True)
    for f in os.listdir(out):  # never mix files from an earlier run
        if f.upper().startswith("CDM_") and f.lower().endswith(".csv"):
            os.remove(os.path.join(out, f))
    for name, df in omop.items():
        df.to_csv(os.path.join(out, f"CDM_{name.upper()}.csv"), index=False)


def report(omop, ledger, problems, extract_date, out, seconds, no_period):
    rejects = pd.DataFrame(ledger.rejects, columns=["source", "reason", "record"])
    rejects.to_csv(os.path.join(out, "rejects.csv"), index=False)
    drugs_mapped = (omop["drug_exposure"]["drug_concept_id"] != 0).mean()
    gender_mapped = (omop["person"]["gender_concept_id"] != 0).mean()
    lines = [
        "# ETL report: hospital EHR export -> OMOP CDM",
        "",
        f"Extract date {extract_date.date()} · {seconds:.0f}s · "
        + ("all checks passed" if not problems else f"{len(problems)} problem(s)"),
        "",
        "## Source rows",
        "",
        "| Source | Read | Written | Rejected | Duplicates | Balanced |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for src, c in ledger.counts.items():
        ok = ledger.balanced()[src]
        lines.append(
            f"| {src} | {c['read']:,} | {c['written']:,} | {c['rejected']:,}"
            f" | {c['duplicates']:,} | {'yes' if ok else 'NO'} |"
        )
    lines += [
        "",
        "(vitals are counted per reading, after splitting the wide rows)",
        "",
        "## OMOP tables written",
        "",
        "| Table | Rows |",
        "|---|---:|",
    ]
    lines += [f"| {n} | {len(df):,} |" for n, df in omop.items()]
    lines += [
        "",
        "## Rejected, by reason",
        "",
        "| Source | Reason | Rows |",
        "|---|---|---:|",
    ]
    if len(rejects):
        for (s, r), n in rejects.groupby(["source", "reason"]).size().items():
            lines.append(f"| {s} | {r} | {n:,} |")
    lines += [
        "",
        "## Mapping coverage",
        "",
        f"- Sex mapped to a gender concept: {gender_mapped:.1%} "
        "(the rest are unknown, kept with concept 0)",
        f"- Prescriptions mapped to a drug concept: {drugs_mapped:.1%}",
        "- Diagnoses and procedures keep their ICD-10 / OPCS-4 codes as source "
        "values; concept 0 until mapped through the Athena vocabulary",
        f"- Patients with no records at all (no observation period): {no_period:,}",
        "",
        "## Checks",
        "",
    ]
    lines += [f"- PROBLEM: {p}" for p in problems] or [
        "- Every row belongs to a known person",
        "- Every source row is written, rejected or a duplicate",
        "- Every event falls inside its person's observation period",
    ]
    with open(os.path.join(out, "etl_report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return "\n".join(lines)


def run(source="data_ehr_source", out="data_ehr_omop", extract_date=None):
    started = time.monotonic()
    print(f"Extract: reading the EHR export in {source}...")
    t = extract(source)
    if extract_date is None:  # the latest date anywhere in the export
        extract_date = max(
            parse_dates(t[n][c]).max()
            for n, c in [
                ("encounters", "start"),
                ("labs", "taken"),
                ("vitals", "recorded"),
            ]
        ).normalize()
    extract_date = pd.Timestamp(extract_date)
    ledger = Ledger()
    print(
        "Transform: patients, deaths, encounters, diagnoses, drugs, "
        "measurements, procedures..."
    )
    pers, location, xwalk, dob = person(ledger, t["patients"], extract_date)
    dth, deaths = death(ledger, t["deaths"], xwalk, dob, extract_date)
    vis, care_site, visit_of = visits(ledger, t["encounters"], xwalk, deaths)
    cond = conditions(ledger, t["diagnoses"], xwalk, visit_of, deaths)
    drug = drugs(ledger, t["medications"], xwalk, deaths)
    meas = measurements(ledger, t["labs"], t["vitals"], xwalk, deaths)
    proc = procedures(ledger, t["procedures"], xwalk, visit_of, deaths)
    op, no_period = observation_period(
        pers,
        [
            (vis, "visit_start_date"),
            (cond, "condition_start_date"),
            (drug, "drug_exposure_start_date"),
            (meas, "measurement_date"),
            (proc, "procedure_date"),
        ],
        deaths,
        extract_date,
    )
    omop = {
        "person": pers,
        "observation_period": op,
        "visit_occurrence": vis,
        "condition_occurrence": cond,
        "drug_exposure": drug,
        "measurement": meas,
        "procedure_occurrence": proc,
        "death": dth,
        "care_site": care_site,
        "location": location,
    }
    print("Validate: persons, row balance, observation periods...")
    problems = validate(omop, ledger)
    if problems:
        raise RuntimeError(
            "ETL checks failed, nothing written:\n  " + "\n  ".join(problems)
        )
    print(f"Load: writing OMOP files to {out}...")
    load(omop, out)
    text = report(
        omop, ledger, problems, extract_date, out, time.monotonic() - started, no_period
    )
    print("\n" + text)
    return omop, ledger


def main(argv=None):
    parser = argparse.ArgumentParser(description="Hospital EHR export -> OMOP CDM.")
    parser.add_argument("--source", default="data_ehr_source")
    parser.add_argument("--out", default="data_ehr_omop")
    parser.add_argument(
        "--extract-date",
        default=None,
        help="YYYY-MM-DD; default: the latest date in the export",
    )
    args = parser.parse_args(argv)
    run(args.source, args.out, args.extract_date)


if __name__ == "__main__":
    main()
