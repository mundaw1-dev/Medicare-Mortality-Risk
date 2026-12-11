# etl/generate_ehr.py
"""Make up a typical hospital EHR export to practise the ETL on.

"Northgate General Hospital" exports eight CSV files from its electronic health
record each month, the way most hospital data warehouses do: one file per kind of
record, local identifiers, free-text fields and the usual mess.

    patients.csv     demographics; one row per record update, so some patients
                     appear twice (keep the latest)
    encounters.csv   inpatient stays, A&E attendances, outpatient appointments
    diagnoses.csv    ICD-10 codes per encounter (inconsistent case, dots, spaces)
    medications.csv  prescriptions as free-text drug names
    labs.csv         lab results with LOINC codes; mixed units, "<5", "haemolysed"
    vitals.csv       observations in wide format (one column per measure)
    procedures.csv   OPCS-4 procedure codes
    deaths.csv       date and cause of death, from the death registration feed

Deliberate problems the ETL has to handle: duplicate rows, UK and ISO date
formats, unknown sex, missing dates of birth, codes in mixed case with dots,
creatinine in two units, implausible vital signs, encounters ending before they
start, records for patients who aren't in patients.csv, and events after death.

The patients are simulated, with a hidden frailty score that drives age,
conditions, hospital use, lab values and death, so a model has real signal to
find (unlike SynPUF). Nothing here describes a real person.

    python -m etl.generate_ehr                       # 3,000 patients -> data_ehr_source
    python -m etl.generate_ehr --patients 10000 --out somewhere
"""

import argparse
import os

import numpy as np
import pandas as pd

START, EXTRACT = pd.Timestamp("2021-01-01"), pd.Timestamp("2025-12-31")
DAYS = (EXTRACT - START).days

# condition -> (ICD-10 codes used, base prevalence, how much frailty raises it)
CONDITIONS = {
    "hypertension": (["I10"], 0.45, 0.4),
    "diabetes": (["E11.9", "E11.65", "E10.9"], 0.20, 0.4),
    "ischaemic_heart": (["I25.10", "I21.9", "I20.9"], 0.15, 0.6),
    "heart_failure": (["I50.9", "I50.0"], 0.07, 0.9),
    "copd": (["J44.9", "J44.1"], 0.09, 0.7),
    "kidney": (["N18.3", "N18.4"], 0.10, 0.8),
    "cancer": (["C34.9", "C18.9", "C50.9", "C61"], 0.08, 0.8),
    "stroke": (["I63.9", "G45.9"], 0.05, 0.7),
    "dementia": (["F03", "G30.9"], 0.05, 1.0),
    "depression": (["F32.9", "F33.1"], 0.12, 0.3),
}
ACUTE = ["J18.9", "N39.0", "R07.4", "M54.5", "R55", "S72.0", "K59.0"]
DRUGS = {  # condition -> free-text names as clinicians type them
    "hypertension": ["Amlodipine 5mg tablets", "LISINOPRIL 10 MG", "Ramipril 5mg caps"],
    "diabetes": ["Metformin 500mg tablets", "metformin MR 1g", "Gliclazide 80mg"],
    "ischaemic_heart": [
        "Atorvastatin 40mg",
        "Aspirin 75mg dispersible",
        "Bisoprolol 2.5mg",
    ],
    "heart_failure": ["Furosemide 40mg", "Bisoprolol 2.5mg", "Spironolactone 25mg"],
    "copd": ["Salbutamol 100mcg inhaler", "Tiotropium 18mcg inhaler"],
    "kidney": ["Furosemide 40mg", "Calcium carbonate 1.25g"],
    "cancer": ["Morphine sulfate 10mg/5ml oral solution", "Ondansetron 4mg"],
    "stroke": ["Clopidogrel 75mg", "Atorvastatin 80mg", "Apixaban 5mg"],
    "dementia": ["Donepezil 10mg", "Memantine 10mg"],
    "depression": ["Sertraline 50mg", "Mirtazapine 15mg"],
}
COMMON_DRUGS = [
    "Paracetamol 500mg tablets",
    "Omeprazole 20mg",
    "Simvastatin 20mg",
    "Lansoprazole 30mg",
    "Co-codamol 30/500",
]
PROCEDURES = ["X29.2", "U05.1", "E85.1", "K40.1", "W37.1", "G45.1", "M45.9"]
SITES = ["NGH-MAIN", "NGH-AE", "NGH-OPD", "NGH-DAY", "CRK-COMM"]


def _uk_date(ts):
    return ts.strftime("%d/%m/%Y")


def _dates_between(rng, start, end, n):
    span = max((end - start).days, 1)
    return [start + pd.Timedelta(days=int(d)) for d in rng.integers(0, span, n)]


def make_patients(rng, n):
    age = np.clip(rng.gamma(9, 6, n) + 18, 18, 100).round()  # mostly 55-90
    frailty = (age - 70) / 12 + rng.normal(0, 1, n)
    has = {
        key: rng.random(n) < np.clip(base * np.exp(lift * frailty), 0, 0.95)
        for key, (_, base, lift) in CONDITIONS.items()
    }
    n_cond = sum(has.values())
    frailty = frailty + 0.35 * n_cond
    sex = rng.choice(["M", "F"], n)
    dob = [
        EXTRACT - pd.Timedelta(days=int(a * 365.25 + rng.integers(0, 365))) for a in age
    ]
    # Death: yearly hazard rising steeply with frailty (about 2-4% a year overall)
    yearly = np.clip(0.006 * np.exp(0.7 * frailty), 0, 0.6)
    died_by = 1 - (1 - yearly) ** (DAYS / 365.25)
    dies = rng.random(n) < died_by
    death = [
        START + pd.Timedelta(days=int(rng.integers(30, DAYS))) if d else pd.NaT
        for d in dies
    ]
    return pd.DataFrame(
        {
            "mrn": [f"NGH{100000 + i}" for i in range(n)],
            "sex": sex,
            "dob": dob,
            "frailty": frailty,
            "death": death,
            "postcode": rng.choice(["NG1", "NG5", "NG7", "NG9", "DE7", "LE11"], n),
            "ethnicity": rng.choice(
                ["White British", "Asian", "Black", "Mixed", "Other", "Not stated"],
                n,
                p=[0.7, 0.1, 0.05, 0.03, 0.02, 0.1],
            ),
            **{f"has_{k}": v for k, v in has.items()},
        }
    )


def make_events(rng, people):
    enc, dx, meds, labs, vit, procs = [], [], [], [], [], []
    for p in people.itertuples(index=False):
        end = p.death if pd.notna(p.death) else EXTRACT
        years = max((end - START).days, 1) / 365.25
        conds = [k for k in CONDITIONS if getattr(p, f"has_{k}")]
        rates = {  # encounters a year
            "Outpatient": 2 + 1.2 * len(conds),
            "Emergency": 0.15 * np.exp(0.55 * p.frailty),
            "Inpatient": 0.08 * np.exp(0.6 * p.frailty),
        }
        for kind, rate in rates.items():
            k = rng.poisson(min(rate, 25) * years)
            for when in _dates_between(rng, START, end, k):
                eid = f"E{len(enc) + 1:07d}"
                los = rng.integers(1, 12) if kind == "Inpatient" else 0
                enc.append(
                    {
                        "encounter_id": eid,
                        "mrn": p.mrn,
                        "type": kind,
                        "start": when,
                        "end": when
                        + pd.Timedelta(days=int(los), hours=int(rng.integers(1, 9))),
                        "site": {"Inpatient": "NGH-MAIN", "Emergency": "NGH-AE"}.get(
                            kind, rng.choice(["NGH-OPD", "NGH-DAY", "CRK-COMM"])
                        ),
                    }
                )
                codes = [
                    CONDITIONS[c][0][rng.integers(len(CONDITIONS[c][0]))]
                    for c in conds
                    if rng.random() < 0.5
                ]
                if kind != "Outpatient" or rng.random() < 0.2:
                    codes.append(rng.choice(ACUTE))
                for rank, code in enumerate(codes):
                    dx.append(
                        {
                            "encounter_id": eid,
                            "mrn": p.mrn,
                            "icd10": code,
                            "diag_date": when,
                            "primary": rank == 0,
                        }
                    )
                if kind == "Inpatient" and rng.random() < 0.4:
                    procs.append(
                        {
                            "mrn": p.mrn,
                            "encounter_id": eid,
                            "opcs4": rng.choice(PROCEDURES),
                            "proc_date": when,
                        }
                    )
                if kind != "Outpatient" or rng.random() < 0.5:
                    alb = rng.normal(40 - 3.5 * p.frailty, 3)
                    crea = rng.normal(80 + (90 if "kidney" in conds else 0), 15)
                    hb = rng.normal(135 - 6 * p.frailty, 10)
                    labs += [
                        {
                            "mrn": p.mrn,
                            "loinc": "1751-7",
                            "test": "Albumin",
                            "result": f"{alb:.0f}",
                            "unit": "g/L",
                            "taken": when,
                        },
                        {
                            "mrn": p.mrn,
                            "loinc": "2160-0",
                            "test": "Creatinine",
                            "result": f"{crea:.0f}",
                            "unit": "umol/L",
                            "taken": when,
                        },
                        {
                            "mrn": p.mrn,
                            "loinc": "718-7",
                            "test": "Haemoglobin",
                            "result": f"{hb:.0f}",
                            "unit": "g/L",
                            "taken": when,
                        },
                    ]
                    vit.append(
                        {
                            "mrn": p.mrn,
                            "recorded": when,
                            "sbp": int(rng.normal(135, 18)),
                            "dbp": int(rng.normal(78, 10)),
                            "pulse": int(rng.normal(78 + 4 * p.frailty, 12)),
                            "weight_kg": round(rng.normal(78 - 3 * p.frailty, 14), 1),
                            "height_cm": round(rng.normal(168, 9), 1),
                        }
                    )
        for c in conds:
            for name in rng.choice(DRUGS[c], size=min(2, len(DRUGS[c])), replace=False):
                start = _dates_between(rng, START, end, 1)[0]
                meds.append(
                    {
                        "mrn": p.mrn,
                        "drug": name,
                        "start": start,
                        "stop": min(
                            end, start + pd.Timedelta(days=int(rng.integers(28, 720)))
                        ),
                    }
                )
        if rng.random() < 0.6:
            start = _dates_between(rng, START, end, 1)[0]
            meds.append(
                {
                    "mrn": p.mrn,
                    "drug": rng.choice(COMMON_DRUGS),
                    "start": start,
                    "stop": start + pd.Timedelta(days=28),
                }
            )
    return [pd.DataFrame(x) for x in (enc, dx, meds, labs, vit, procs)]


def add_mess(rng, t):
    """The problems a real export has."""
    pts, enc, dx, meds, labs, vit, procs, deaths = (
        t[k]
        for k in (
            "patients",
            "encounters",
            "diagnoses",
            "medications",
            "labs",
            "vitals",
            "procedures",
            "deaths",
        )
    )
    n = len(pts)
    # patients: sex spelt many ways; a few unknown; some DOBs missing; UK dates
    pts["sex"] = pts["sex"].map(
        lambda s: rng.choice(
            {"M": ["M", "Male", "male", "M "], "F": ["F", "Female", "f"]}[s]
        )
    )
    pts.loc[rng.random(n) < 0.01, "sex"] = rng.choice(["U", "", "Unknown"])
    pts["dob"] = [
        _uk_date(d) if rng.random() < 0.3 else d.strftime("%Y-%m-%d")
        for d in pts["dob"]
    ]
    pts.loc[rng.random(n) < 0.004, "dob"] = ""
    # patients: some changed address, so appear twice; latest record wins
    moved = pts.sample(frac=0.03, random_state=1).copy()
    moved["postcode"] = "NG2"
    pts["record_updated"] = "2024-01-01 09:00"
    moved["record_updated"] = "2025-06-01 14:30"
    pts = pd.concat([pts, moved]).sample(frac=1, random_state=2)
    # encounters: type spelt many ways, exact duplicates, end before start,
    # a few for patients not in patients.csv
    alias = {
        "Inpatient": [
            "Inpatient",
            "IP",
            "Elective admission",
            "Non-elective admission",
        ],
        "Emergency": ["Emergency", "A&E", "ED attendance"],
        "Outpatient": ["Outpatient", "OP", "Clinic", "Day case"],
    }
    enc["type"] = enc["type"].map(lambda k: rng.choice(alias[k]))
    bad = enc.sample(frac=0.003, random_state=3).index
    enc.loc[bad, ["start", "end"]] = enc.loc[bad, ["end", "start"]].values
    orphans = enc.sample(5, random_state=4).copy()
    orphans["mrn"] = [f"NGH9{i:05d}" for i in range(5)]
    orphans["encounter_id"] = [f"X{i:07d}" for i in range(5)]
    # a few encounters keyed in after the patient died (data entry errors)
    dead = deaths.sample(min(8, len(deaths)), random_state=12)
    ghosts = pd.DataFrame(
        {
            "encounter_id": [f"G{i:07d}" for i in range(len(dead))],
            "mrn": dead["mrn"].values,
            "type": "Outpatient",
            "start": pd.to_datetime(dead["date_of_death"]).values
            + np.timedelta64(30, "D"),
            "site": "NGH-OPD",
        }
    )
    ghosts["end"] = ghosts["start"]
    enc = pd.concat([enc, enc.sample(frac=0.01, random_state=5), orphans, ghosts])
    # diagnoses: codes typed inconsistently; a few that aren't ICD-10 at all
    dx["icd10"] = dx["icd10"].map(
        lambda c: rng.choice([c, c.lower(), c.replace(".", ""), f" {c} "])
    )
    dx.loc[dx.sample(frac=0.002, random_state=6).index, "icd10"] = "UNKNOWN"
    # labs: creatinine sometimes in mg/dL; some non-numeric results
    cr = labs[labs["loinc"] == "2160-0"].sample(frac=0.15, random_state=7).index
    labs.loc[cr, "result"] = (
        (labs.loc[cr, "result"].astype(float) / 88.4).round(2).astype(str)
    )
    labs.loc[cr, "unit"] = "mg/dL"
    odd = labs.sample(frac=0.01, random_state=8).index
    labs.loc[odd, "result"] = rng.choice(
        ["<5", ">200", "haemolysed", "see comment"], len(odd)
    )
    # vitals: implausible values
    vit.loc[vit.sample(frac=0.003, random_state=9).index, "sbp"] = 0
    vit.loc[vit.sample(frac=0.002, random_state=10).index, "weight_kg"] = 780.0
    # deaths: duplicate registrations
    deaths = pd.concat([deaths, deaths.sample(frac=0.02, random_state=11)])
    return {
        "patients": pts,
        "encounters": enc,
        "diagnoses": dx,
        "medications": meds,
        "labs": labs,
        "vitals": vit,
        "procedures": procs,
        "deaths": deaths,
    }


def generate(n=3000, out="data_ehr_source", seed=42):
    rng = np.random.default_rng(seed)
    people = make_patients(rng, n)
    enc, dx, meds, labs, vit, procs = make_events(rng, people)
    dead = people[people["death"].notna()]
    cause = {k: v[0][0] for k, v in CONDITIONS.items()}
    deaths = pd.DataFrame(
        {
            "mrn": dead["mrn"],
            "date_of_death": dead["death"].dt.strftime("%Y-%m-%d"),
            "cause_icd10": [
                next(
                    (
                        cause[k]
                        for k in (
                            "cancer",
                            "heart_failure",
                            "copd",
                            "dementia",
                            "stroke",
                        )
                        if row[f"has_{k}"]
                    ),
                    "I25.10",
                )
                for _, row in dead.iterrows()
            ],
            "source": "death registration",
        }
    )
    pts = people[["mrn", "sex", "dob", "postcode", "ethnicity"]].copy()
    tables = add_mess(
        rng,
        {
            "patients": pts,
            "encounters": enc,
            "diagnoses": dx,
            "medications": meds,
            "labs": labs,
            "vitals": vit,
            "procedures": procs,
            "deaths": deaths,
        },
    )
    os.makedirs(out, exist_ok=True)
    for name, df in tables.items():
        for col in df.columns:
            if pd.api.types.is_datetime64_any_dtype(df[col]):
                df[col] = df[col].dt.strftime("%Y-%m-%d %H:%M")
        df.to_csv(os.path.join(out, f"{name}.csv"), index=False)
    print(
        f"Made up {n:,} patients ({int(people['death'].notna().sum()):,} deaths) "
        f"from {START.date()} to {EXTRACT.date()} in {out}:"
    )
    for name, df in tables.items():
        print(f"  {name + '.csv':<17} {len(df):>9,} rows")
    return tables


def main(argv=None):
    parser = argparse.ArgumentParser(description="Make up a hospital EHR export.")
    parser.add_argument("--patients", type=int, default=3000)
    parser.add_argument("--out", default="data_ehr_source")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    generate(args.patients, args.out, args.seed)


if __name__ == "__main__":
    main()
