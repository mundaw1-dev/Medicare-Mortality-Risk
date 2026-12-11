# Medicare Patient Mortality Risk

An end-to-end clinical risk project on Medicare claims data: a tested
**Bronze → Silver → Gold** data pipeline, a leak-free 12-month mortality model
with explanations for every score, and a care-team worklist and REST API built on
top of it.

It runs on the public, synthetic **CMS SynPUF** dataset in OMOP format, so it is a
working demonstration of the engineering, **not a clinical tool** (see
[Results](#results) for why that matters).

<!-- Add a screenshot of the worklist here, e.g.:
![Care team worklist](docs/images/worklist.png) -->

---

## What it does

- **Builds a medallion warehouse in DuckDB.** Bronze loads every source file
  as-is; Silver validates patient IDs, quarantines bad rows, applies data-steward
  corrections, reconciles row counts and runs data-quality checks (events after
  death or outside observation, unknown patients, unreadable dates); Gold
  produces one summary row per patient.
- **Trains a leak-free mortality model.** Every input comes from before an as-of
  date and the label is death in the 12 months after it. Patients who leave the
  data during those 12 months without a recorded death are left out, since their
  outcome is unknown. A random forest is tuned
  with Optuna, tracked in MLflow and registered as a `champion` or `challenger`.
- **Explains every score.** SHAP values in percentage points show which inputs
  pushed each patient's risk up or down, and they add up to the score.
- **Puts it in front of a care team.** A worklist of the highest-risk patients,
  with their reasons, where reviewers record what they did. The same data is
  available through a REST API, a Streamlit app and a dashboard.
- **Runs unattended.** One-click setup, a nightly Task Scheduler job, run history,
  and Slack and email alerts when a step fails.

## How it fits together

```mermaid
flowchart LR
    A[SynPUF OMOP<br/>CSV files] --> B[Bronze<br/>raw tables]
    B --> C[Silver<br/>validated, quarantined,<br/>reconciled]
    C --> D[Gold<br/>patient summary,<br/>leak-free features]
    D --> E[Train<br/>random forest<br/>Optuna + MLflow]
    E --> F[(Model registry<br/>champion / challenger)]
    F --> G[Score every<br/>patient + SHAP]
    G --> H[Care-team worklist<br/>and REST API]
    G --> I[Streamlit app<br/>and dashboard]
```

## Results

The model is evaluated on patients held back from training. On SynPUF it barely
beats chance, and that is the expected outcome on this data rather than a bug.

| Run | Data | Test patients | Deaths | AUC | Of the 50 highest-risk, died | Mean predicted vs actual |
|---|---|---|---|---|---|---|
| 100,000-patient extract | original 2008-2010 dates, earlier code version | 17,137 | 275 | 0.52 | 0 | 1.6% vs 1.6% |
| 1,000-patient sample | prepared 2023-2025 data, measured 6 Dec 2026 | 184 | 2 | 0.60 | 1 | 1.6% vs 1.1% |

*AUC: 0.5 is guessing, 1.0 is perfect. The 1,000-patient figure rests on two
deaths, so it is noise: across retrains on the same data it has ranged from
0.55 to 0.68, and the cross-validated AUC used for tuning is 0.44. The
100,000-patient run predates the December changes (censored patients now left
out of training, the 2023-2025 date shift); rerun it before quoting it.*

What the numbers show:

- **The predictions are well calibrated but don't separate patients.** Predicted
  and actual death rates match within each risk band, but every band sits
  between about 1% and 2%.
- **Removing data leakage was the important fix.** An earlier version, whose
  inputs ran up to each patient's date of death, scored an AUC of 0.75. Once every
  input was cut off at the as-of date, that apparent signal disappeared.
- **SynPUF is not built for this.** CMS states that the file has
  [very limited inferential research value](https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files/cms-2008-2010-data-entrepreneurs-synthetic-public-use-file-de-synpuf)
  because of how it was synthesised. Every variable is imputed, suppressed or
  coarsened, which breaks the links between a patient's history and their death.

**Checking the data directly confirms it.** On the 100,000-patient extract
(85,685 patients alive on 31 Dec 2009, 1,376 of whom died in 2010), the
12-month death rate barely changes with age, where in real Medicare data it
rises steeply:

| Age | Patients | Died within 12 months |
|---|---|---|
| Under 65 | 13,003 | 1.4% |
| 65–69 | 15,794 | 1.6% |
| 70–74 | 16,911 | 1.6% |
| 75–79 | 14,233 | 1.8% |
| 80–84 | 11,880 | 1.7% |
| 85–89 | 8,129 | 1.7% |
| 90+ | 5,735 | 1.3% |

No other input does better. Each of 33 candidate features (the model's own plus
extra conditions such as metastatic cancer and sepsis, and recent-visit counts)
scores an AUC between 0.49 and 0.51 on its own, and age alone, logistic
regression and gradient boosting all land between 0.49 and 0.51 on the held-out
patients, with 95% intervals of about 0.46 to 0.53. Better modelling cannot find
signal that the data doesn't contain.

The pipeline, model and app are designed to run on real, governed Medicare or
OMOP data, where those links exist. One change is needed first: the condition
flags match ICD-9 codes (see [Limitations](#limitations-and-responsible-use)).

## Quick start (Windows)

**You need:** Windows 10 or 11 and Python 3.10 or newer.

1. **Get the data.** The OMOP version of SynPUF is free on AWS
   ([listing](https://aws.amazon.com/marketplace/pp/prodview-f7br22sw3qlg2)) in
   1,000, 100,000 and 2.3 million patient sizes (bucket `synpuf-omop`, region
   `us-east-1`, no account needed). Put the files in `data_1000\2008-2010\`,
   then run `prep\PREPARE.BAT`. It moves the dates to 2023-2025, upgrades the
   files to OMOP CDM v5.4 and maps them to a current vocabulary, writing
   `data_1000\2023-2025_omop54_remapped\`, the folder the pipeline reads by
   default. It needs a free [Athena](https://athena.ohdsi.org) vocabulary
   download; see [prep/README.md](prep/README.md). To skip the preparation,
   point `SOURCE_DIR` in `.env` at `data_1000\2008-2010` instead.
2. **Create your settings file.** Copy `.env.example` to `.env`. To use the
   worklist, add a line `API_KEY=` followed by any long random string. Email and
   Slack settings are optional.
3. **Double-click `START.BAT`.** The first run creates a virtual environment and
   installs everything (a few minutes), then opens the app in your browser.
4. **In the app, open Update and press _Update risk scores_.** This builds the
   data, trains the model and scores every patient.

For the care-team worklist and API, double-click `app_api.bat` and open
http://127.0.0.1:8000/. Interactive API docs are at http://127.0.0.1:8000/docs.

To use the 100,000-patient extract, put it in `data_100000\2008-2010\`, run
`prep\PREPARE.BAT 100000`, add
`SOURCE_DIR=C:\Medicare-Mortality-Risk-streamlined-project\data_100000\2023-2025_omop54_remapped` to
`.env` and run Update again. The data build takes about 5 minutes and up to 5 GB
of memory on a laptop; training adds more.

**Always point `SOURCE_DIR` at one prepared folder**, never at `data_1000` or
`data_100000` themselves. The pipeline also reads the folders inside the one you
give it, so those would load the same patients several times. It stops with an
error naming the folders if that happens.

## Quick start (Docker)

Works on Windows, macOS and Linux with Docker installed; no Python needed.
Create `.env` with an `API_KEY=` line and prepare the data as above (it reads
`data_1000/2023-2025_omop54_remapped/` by default; set `SOURCE_FOLDER` in `.env`
to use another single folder), then:

```
docker compose build
docker compose run --rm pipeline      # build the data, train and score
docker compose up -d app api          # app on :8501, worklist on :8000
```

Open http://localhost:8501 for the app and http://localhost:8000 for the worklist.
Details, volumes, backups and troubleshooting: [docs/DOCKER.md](docs/DOCKER.md).

## Using your own hospital data (ETL)

The pipeline reads OMOP. `etl/` converts a typical hospital EHR export (patients,
encounters, ICD-10 diagnoses, prescriptions, labs, vitals, procedures, deaths)
into OMOP files, with cleaning, code mapping, rejects with reasons and a
reconciled report. `ETL.BAT` makes up a realistic, messy 3,000-patient export
and converts it; see [etl/README.md](etl/README.md). The ten conditions are
recognised from ICD-9 (SynPUF) and ICD-10 (hospital) codes alike.

## Using it

| Entry point | What it's for |
|---|---|
| `START.BAT` | The app: results, explore patients, score a patient, update, history |
| `app_api.bat` | Care-team worklist at http://127.0.0.1:8000/ and the REST API |
| `MAIN.BAT` | Everything from the command line: setup, data, training, scoring |
| `BUILD.BAT` | Data pipeline only (Bronze → Silver → Gold → audit) |
| `DEMO.BAT` | Adds a few deliberately bad rows to show quarantine and correction |
| `PYTESTS.BAT` | Test suite with coverage (live output, also saved to `tests.txt`) |

Main API endpoints (send the key in the `X-API-Key` header):

| Endpoint | Returns |
|---|---|
| `GET /worklist` | Highest-risk patients with their reasons and review status |
| `GET /patients/{id}` | One patient's risk, reasons, visits and conditions |
| `PUT /patients/{id}/review` | Saves a review status and note |
| `POST /predict`, `POST /predict/batch` | Scores patients from their details |
| `GET /health` | Whether a model is loaded, and its MLflow run ID |
| `GET /patients/{id}/explain` | The score in plain English from a local LLM (optional) |

**Plain-English explanations (optional).** With [Ollama](https://ollama.com) running and a model pulled
(`ollama pull qwen3:4b`), the worklist's **Explain in plain English** button has a local language model
reword the score and its factors. Nothing leaves the computer. Every number in the reply is checked
against the risk model's output; if any doesn't match, or Ollama isn't running, standard wording is
shown instead. Choose the model with `OLLAMA_MODEL` in `config.py` or `.env`, and compare models with
`python eval_llm.py --models qwen3:4b qwen3:8b llama3.2`. Don't use Ollama `:cloud` models: they send
the prompt off the computer.

The full guide, covering settings, the model registry, steward corrections,
scheduling and alerts, is in [docs/USER_GUIDE.md](docs/USER_GUIDE.md). The
project's goals, users, results and next steps are in
[docs/PROJECT_BRIEF.md](docs/PROJECT_BRIEF.md).

## Data quality built in

- **Quarantine:** rows with a missing or invalid `person_id` go to
  `quarantine_<table>` instead of being silently dropped.
- **Reconciliation:** for every table, Bronze rows = Silver rows + quarantined +
  empty rows dropped. Any mismatch fails the run.
- **Steward corrections:** quarantined rows can be fixed in a CSV and are
  reapplied on every rebuild.
- **Codes kept exact:** dates and `*_source_value` codes stay text, so ICD-9 codes
  such as `0389` keep their leading zero.
- **Run history:** every build is logged with counts, duration and the step that
  failed.

## Project structure

| Area | Files |
|---|---|
| Data preparation | `prep/`: `PREPARE.BAT` runs `roll_dates.py` (dates +15 years), `upgrade_to_cdm54.py` (OMOP CDM v5.4) and `remap_vocab.py` (current vocabulary); see `prep/README.md` |
| Data pipeline | `ingest_bronze.py`, `build_silver.py`, `build_gold.py`, `db.py`, `reprocess_quarantine.py`, `report_audit.py` |
| Model | `features.py`, `conditions.py`, `train_optuna_mlflow.py`, `evaluation.py`, `model_store.py`, `predict_to_db.py`, `explain.py` |
| ETL | `etl/ehr_to_omop.py` (EHR export → OMOP), `etl/generate_ehr.py` (made-up export), `etl/vocab/` (code mappings), `ETL.BAT` |
| Plain-English explanations | `llm_explainer.py` (Ollama, grounding check), `eval_llm.py` (compare models) |
| Apps | `app.py`, `app_dashboard.py`, `app_api.py`, `api_client.html`, `worklist.py`, `patient_view.py`, `pipeline_view.py` |
| Operations | `run_history.py`, `notify_failure.py`, `alerts.py`, `email_alerts.py`, `cleanup_logs.py`, `pipeline_task.xml` |
| Settings | `config.py`, `.env.example` |
| Docker | `Dockerfile`, `docker-compose.yml`, `docker/pipeline.sh` (the Linux version of `MAIN.BAT`) |
| Tests | `tests/` (pytest), configured in `pyproject.toml` |
| Documents | `docs/`: user guide, project brief, Docker guide, `DATA_PIPELINE.md` (the ETL, step by step), `DEMO_BRIEF.md` (demo checklist and running order), `Medicare-Mortality-Risk-master-deck.pptx` (18 slides: presentation, ETL, STAR summary and demo appendix), `STAR_TALK_TRACK.md` (the project as Situation, Task, Action, Result), `MEDIUM_ARTICLE.md` (the project as a blog post), `Medicare-Mortality-Risk-deck.pptx` (11-slide presentation) and `Medicare-Mortality-Risk-architecture.pptx` (one-slide architecture overview) |

## Tests and CI

- `PYTESTS.BAT` runs the pytest suite with a 90% coverage gate on the pipeline
  layers. The tests live in `tests/`; the model, API and app have their own
  (`test_features.py`, `test_model_and_app.py`, `test_api.py`).
- GitHub Actions (`.github/workflows/ci.yml`) runs Black, Flake8 and the tests on
  Windows and Linux for every push and pull request.
- Pre-commit hooks run the same checks before each commit and block committing
  `.env` and large files.

## Limitations and responsible use

- **Synthetic data only.** Nothing learned here describes real Medicare patients.
- **Not a medical device.** Scores must never be used to make decisions about
  real people without validation on real data and proper clinical governance.
- **SHAP shows the model's reasoning, not causes.** A top factor explains the
  score, not why a patient is at risk.
- **Rare outcome.** Under 2% of patients die in the prediction window, so judge
  the model on ranking and calibration, never on accuracy.
- **Condition flags use ICD-9 source codes.** `conditions.py` matches ICD-9
  prefixes in `condition_source_value`, which fits SynPUF's 2008–2010 claims.
  Most current data is coded in ICD-10 (US claims since 2015) or SNOMED, so on
  that data every condition flag would be 0. To make the project portable across
  OMOP datasets, match on standard `condition_concept_id` values (with OMOP's
  concept hierarchy) instead.
- **A&E visits are always zero on SynPUF.** The feature counts visits with OMOP
  `visit_concept_id` 9203, which never appears in this data; about 85% of
  SynPUF visits have concept 0 (unmapped). The feature works on data that codes
  emergency visits.

## Data source and licence

Data: [CMS 2008–2010 Data Entrepreneurs' Synthetic Public Use File (DE-SynPUF)](https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files/cms-2008-2010-data-entrepreneurs-synthetic-public-use-file-de-synpuf),
converted to the OMOP Common Data Model. The data files are not included in this
repository.

<!-- Add your licence here, e.g. "Code released under the MIT Licence; see LICENSE." -->
