# ETL: hospital EHR export → OMOP CDM

The mortality pipeline reads data in the OMOP Common Data Model. SynPUF arrives
already in that shape. A hospital's own records don't: this folder is the step
that converts them.

```
EHR export (8 CSVs)  →  extract  →  transform  →  validate  →  load  →  CDM_*.csv  →  Bronze → Silver → Gold → model
```

## Try it

```text
ETL.BAT
```

or step by step:

```text
.venv\Scripts\python -m etl.generate_ehr                  # make up an export in data_ehr_source\
.venv\Scripts\python -m etl.ehr_to_omop                   # convert it into data_ehr_omop\
```

Then add `SOURCE_DIR=C:\Medicare-Mortality-Risk-streamlined-project\data_ehr_omop` to `.env` and run
an Update. **This replaces the SynPUF data, scores and model in `data\`**, and
worklist statuses no longer match the patients, so keep a copy of `data\` first,
or run it in Docker instead (separate volumes):

```text
set SOURCE_FOLDER=./data_ehr_omop
docker compose run --rm pipeline
docker compose up -d app api
```

## The made-up source

`generate_ehr.py` writes what a typical hospital data warehouse exports for
"Northgate General Hospital": 3,000 simulated patients, 2021 to 2025.

| File | Holds | Codes | Deliberate problems |
|---|---|---|---|
| `patients.csv` | Demographics, one row per record update | Local MRN | Repeat rows after an address change; sex as M/Male/f/Unknown; UK and ISO dates; missing dates of birth |
| `encounters.csv` | Admissions, A&E, outpatients | Free-text type | 11 spellings of 3 types; exact duplicates; end before start; patients not in `patients.csv`; visits keyed in after death |
| `diagnoses.csv` | Diagnoses per encounter | ICD-10 | `i50.9`, `I509`, ` I50.9 `; a few non-codes |
| `medications.csv` | Prescriptions | Free-text names | `METFORMIN MR 1g`, `Co-codamol 30/500` |
| `labs.csv` | Albumin, creatinine, haemoglobin | LOINC | Creatinine in µmol/L and mg/dL; `<5`, `>200`, `haemolysed` |
| `vitals.csv` | BP, pulse, weight, height | One column each | Wide format; systolic 0; weight 780 kg |
| `procedures.csv` | Procedures | OPCS-4 | |
| `deaths.csv` | Date and cause of death | ICD-10 | Repeat registrations |

A hidden frailty score drives age, conditions, hospital use, lab values and
death, so the model has real signal to find. On the default export it scores an
AUC of about 0.9; that is what the simulation built in, not evidence about real
patients.

## What the ETL does

| Source | OMOP table | Key rules |
|---|---|---|
| patients | `person`, `location` | Latest record per MRN wins; sex → 8507/8532 (unknown kept as 0); no usable date of birth → rejected; `person_id` assigned in MRN order |
| deaths | `death` | Earliest registration kept; death before birth or after the extract → rejected |
| encounters | `visit_occurrence`, `care_site` | Type → 9201 inpatient / 9202 outpatient / 9203 emergency; unknown type, end before start, unknown patient, after death → rejected |
| diagnoses | `condition_occurrence` | ICD-10 tidied to `I50.9`; anything that isn't ICD-10 → rejected |
| medications | `drug_exposure` | Name matched to an ingredient by keyword; unmatched kept with concept 0 |
| labs, vitals | `measurement` | Units converted (creatinine mg/dL × 88.4); `<5` → 5 with the text kept; outside plausible range → rejected |
| procedures | `procedure_occurrence` | OPCS-4 codes kept as source values |
| (all) | `observation_period` | First record to death or the extract date |

Before anything is written, three checks must pass, or nothing is written:

1. every row belongs to a known person;
2. every source row is written, rejected or a duplicate (`read = written + rejected + duplicates`);
3. every event falls inside its person's observation period.

Output, in `data_ehr_omop\`: the `CDM_*.csv` files, `rejects.csv` (every rejected
row with its reason) and `etl_report.md` (counts, rejects by reason, mapping
coverage, checks).

## What a real ETL adds

- **Standard vocabularies.** Diagnoses and procedures are kept as ICD-10 and
  OPCS-4 source codes with concept 0. A production ETL maps them to SNOMED
  through the OHDSI vocabularies from [Athena](https://athena.ohdsi.org)
  (`CONCEPT_RELATIONSHIP`, "Maps to"). The concept IDs in `vocab/` are
  illustrative: check them in Athena before real use.
- **Stable IDs across runs.** `person_id` is assigned fresh each run; a real
  pipeline keeps a persistent MRN → person_id lookup.
- **Data quality tooling.** OHDSI's Data Quality Dashboard runs thousands of
  checks on the output.
- **Governance.** Real records need approval, pseudonymisation and access
  controls before any of this.

The mortality pipeline recognises both ICD-9 (SynPUF) and ICD-10 codes for its
ten chronic conditions (`conditions.py`), so it works on either source.
