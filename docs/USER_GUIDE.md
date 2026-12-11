# SynPUF Healthcare Data Pipeline & Mortality Model

A Python pipeline for the CMS SynPUF OMOP extracts. It builds a Medallion data
warehouse in DuckDB (**Bronze → Silver → Gold**) with row-level quarantine,
reconciliation and steward corrections. It then trains a mortality-risk model
(Optuna + MLflow), scores every patient, and serves the results through a
browser front end, a dashboard and a REST API.

---

## 🚀 Quick start

1. Put the source extracts in `data\` (`*.csv`, `*.csv.gz` or `*.csv.bz2`).
2. Double-click **`START.BAT`**.

That's it. The first time, it installs what it needs (a few minutes), then opens
**Medicare Patient Mortality Risk** in your browser. Keep its black window open
while you use the app; close it to stop.

In the app:

| Tab | What it's for |
|---|---|
| 📊 Results | Headline figures, the highest-risk patients, how risk is spread |
| 🔍 Explore patients | Filter by risk and visits; download the list as CSV |
| 🧮 Score a patient | Type in a patient's numbers, get their probability of death |
| 🔄 Update | Rebuild the data, retrain and rescore (press **Update risk scores**) |
| 📒 History | Past updates and whether they succeeded |

On a fresh install there are no scores yet: open **Update** and press
**Update risk scores** once.

**Demoing it?** `DEMO.BAT` adds a small feed with 3 bad patient IDs (your real
files are untouched), so an update shows bad rows being caught, fixed and accepted
on the **History** tab. Choose 3 in its menu to remove it afterwards.

Everything below is optional: email/Slack alerts (`.env`), nightly runs, the REST
API for other programs, and how it works inside.

---

## ⚙️ Settings (`config.py`)

Everything you'd want to change is at the top of `config.py`. After changing a
setting, run **1. Update** so everything is rebuilt with it.

| Setting | Default | What it does |
|---|---|---|
| `SOURCE_DIR` | `data_1000\2023-2025_omop54_remapped` | The ONE folder of source files (made by `prep\PREPARE.BAT`, see `prep\README.md`). Can also be set in `.env`. Databases and reports stay in `data`. |
| `PREDICTION_HORIZON_DAYS` | `365` | Predict death within this many days; `183` = 6 months. All wording follows it. |
| `RECENT_VISIT_DAYS` | `180` | The "recent visits" window before the prediction date |
| `HIGH_RISK_THRESHOLD` | `0.15` | What counts as high risk ("at 15%+" on the card, `predicted_mortality` in the API). The worklist and Explore list everyone, highest risk first, unless you filter. |
| `OPTUNA_TRIALS` | `20` | Model settings tried per update |
| `TUNING_SAMPLE_PATIENTS` | `30,000` | Patients used to compare settings (all are used for the final model) |
| `TEST_SHARE` | `0.20` | Share of patients held back to test the model |
| `SHAP_SAMPLE_PATIENTS` | `2,000` | Patients explained for the "what drives the risk score" chart |
| `TOP_N_FLAGGED` | `50` | "Of the N flagged as highest risk, how many died?" |
| `OLLAMA_MODEL` | `qwen3:4b` | Language model for **Explain in plain English** (set it in `.env`) |
| `OLLAMA_URL` | `http://localhost:11434` | Where Ollama is running |
| `OLLAMA_TIMEOUT` | `120` | Seconds to wait for a reply before showing standard wording |

The chronic conditions have their own file, `conditions.py`.

Settings in `.env` (`API_KEY`, `OLLAMA_MODEL`, alert settings) are read when any
script starts. A Windows environment variable with a value overrides `.env`; an
empty one doesn't. Restart `app_api.bat` and the app after changing `.env`.

## 🦆 Storage: DuckDB

Bronze, Silver and Gold are DuckDB files in `data\` (`bronze_synpuf.duckdb`,
`silver_synpuf.duckdb`, `gold_synpuf.duckdb`), read and written only through
`db.py`. Bronze stores every column as text exactly as loaded; Silver gives columns
their types (numbers become numbers; dates and `*_source_value` codes stay text so
codes like `0389` keep their leading zero). The run history (`pipeline_runs.db`) and
MLflow's tracking store stay SQLite: both are small and never rebuilt.

DuckDB lets one program write a file at a time. Pipeline steps wait up to a minute
for a busy file; the app gives up after a few seconds and shows what it already
has, and it doesn't read the databases while an update is running.

To look inside a layer yourself: `.venv\Scripts\python -c "import duckdb;
print(duckdb.connect('data/gold_synpuf.duckdb', read_only=True).sql('SELECT * FROM
patient_risk_scores LIMIT 5'))"` (close the app first, or it may be busy).

## 🏗️ How it fits together

```text
Raw sources (data\*.csv.bz2)
      │
      ▼  BUILD.BAT ─────────────────────────────────────────────────────────────
┌──────────────┐   ┌──────────────────────┐   ┌──────────────────────────────┐
│ Bronze       │ → │ Silver               │ → │ Gold                         │
│ one table    │   │ person_id validation │   │ patient_summary              │
│ per file     │   │ quarantine_* tables  │   │ + patient_summary.parquet    │
└──────────────┘   │ reconciliation       │   └──────────────┬───────────────┘
                   │ steward corrections  │                  │
                   └──────────────────────┘                  │
      ▼  MAIN.BAT (BUILD.BAT, then) ─────────────────────────┼──────────────────
                                    ┌────────────────────────▼───────────────┐
                                    │ train_optuna_mlflow.py                 │
                                    │ 20 Optuna trials → final random forest │
                                    │ logged to MLflow, SHAP plot            │
                                    └────────────────────────┬───────────────┘
                                    ┌────────────────────────▼───────────────┐
                                    │ predict_to_db.py                       │
                                    │ scores all patients →                  │
                                    │ Gold table patient_risk_scores         │
                                    └────────────────────────┬───────────────┘
                                                             ▼
                     app.py · app_dashboard.py · query_scores.py · app_api.py
```

---

## ▶️ Running

### Graphical front end

**`START.BAT`** opens the app in your browser (the older `app.bat` still works). Close its window to stop it.

- **Run**: start or cancel the full pipeline and watch the output live, with
  the current stage and step.
- **Results**: patients scored, predicted deaths, the 20 highest-risk patients,
  the spread of risk scores, and the SHAP chart of what drives the model.
- **History**: the last 30 data builds.

The sidebar has options for sample data and for reinstalling packages.

### Command line

| Command | What it does |
|---|---|
| `MAIN.BAT` | **Everything:** setup, data build, training, scoring, top-10 results |
| `MAIN.BAT --dashboard` | Same, then opens the cohort dashboard |
| `MAIN.BAT --sample` | Uses the 3-row sample dataset (testing only) |
| `MAIN.BAT --reinstall` | Runs pip even if `requirements.txt` hasn't changed |
| `MAIN.BAT --setup` | Only creates `.venv` and installs packages |
| `MAIN.BAT --unattended` | For Task Scheduler: no pause, output to log files, alerts on failure |
| `BUILD.BAT` | Data build only (Bronze → Silver → Gold → audit), no model |
| `PYTESTS.BAT` | Test suite with coverage (live output, also saved to `tests.txt`) |
| `check_scripts.bat` | Black + Flake8 checks |

`MAIN.BAT` runs four stages and stops at the first failure. If the data build
fails, the model is not trained or scored on stale or half-built data.

| Stage | Does |
|---|---|
| 1 Setup | Creates `.venv` if missing; installs `requirements.txt` only when it has changed |
| 2 Data | Runs `BUILD.BAT` (six steps: sample data, Bronze, Silver, quarantine metrics, Gold, audit) |
| 3 Model | `train_optuna_mlflow.py`, then `predict_to_db.py` |
| 4 Results | `query_scores.py`: prints the 10 highest-risk patients |

### Other tools

| Command | Shows |
|---|---|
| `streamlit run app_dashboard.py` | Cohort dashboard with risk and visit filters |
| `python query_scores.py` | Top 10 high-risk patients |
| `mlflow ui` | Training runs, parameters and metrics at http://127.0.0.1:5000 |
| `python run_history.py report` | Data build history and success rate |
| `app_api.bat` | REST scoring API and scoring page at http://127.0.0.1:8000/ |

Run these from the project folder with `.venv` activated
(`.venv\Scripts\activate.bat`).

### Outputs

| File | Contents |
|---|---|
| `data\bronze_synpuf.duckdb`, `silver_synpuf.duckdb`, `gold_synpuf.duckdb` | The three layers |
| `data\patient_summary.parquet` | Gold patient summary (zstd) |
| `gold_synpuf.db` → `patient_risk_scores` | Every patient with `predicted_mortality` and `mortality_probability` |
| `data\reports\pipeline_audit_report.csv`, `quarantine_metrics.csv` | Data quality (the audit is also emailed) |
| `data\reports\shap_summary.png` | Feature importance for the current model |
| `data\models\mortality_model.pkl` | Standalone copy of the model (joblib) |
| `mlruns\` | MLflow tracking: every trial and the final model |
| `data\pipeline_runs.db` | Run history (never rebuilt) |
| `data\logs\` | Logs from unattended runs (kept 30 days) |

---

## 🩺 Data quality: quarantine, reconciliation and corrections

**Quarantine.** Silver moves every row whose `person_id` is missing, blank, or not
a whole number (e.g. `101.7`) into `quarantine_<table>`, tagged with a `_row_id`
fingerprint. Tables without a `person_id` column (e.g. `care_site`, `location`,
`provider`) pass through unchecked.

**Reconciliation.** For every table, Silver checks what it actually wrote:

    bronze rows = silver rows + quarantined rows + empty rows dropped

Results go to the `silver_reconciliation` table and into the emailed audit
(`reconciled` = 1 means the counts add up). Any mismatch fails the run.

**Fixing quarantined rows.**

1. `python reprocess_quarantine.py` writes `data\corrections\<table>.csv` with
   every quarantined row. Don't edit the `_row_id` column.
2. Correct `person_id` in those files. Delete any rows you can't fix.
3. Run `MAIN.BAT` (or `BUILD.BAT`). Silver applies the corrections, re-validates
   them, and moves the fixed rows into the Silver table. Corrections are
   re-applied on every run, so rebuilds keep them. Rows that are still invalid
   stay quarantined.

Re-running step 1 keeps your edits and only adds newly quarantined rows. The
audit shows `corrected_rows` per table. It also shows `stale_corrections`:
corrections whose row no longer exists in the source because it was fixed
upstream. You can delete those.

---

## 🤖 The mortality model

**Question it answers:** what is each living patient's probability of dying in the
next 12 months?

**Built so it can't see the answer** (`features.py`). Every input comes from
*before* an as-of date; the outcome is death in the 12 months *after* it.

| Table (Gold) | As of | Who | Used for |
|---|---|---|---|
| `model_training` | one year before the data ends | alive and under observation then | training; label = died within 12 months |
| `patient_features` | the end of the data | everyone still alive | scoring (`patient_risk_scores`) |

**Inputs:** age, sex, days of history, visits, hospital admissions
(visit_concept_id 9201), A&E visits (9203), visits in the last 180 days, facilities
visited, different drugs, number of chronic conditions, and one flag per chronic
condition in `conditions.py` (ICD-9 codes, diagnosed before the as-of date).

**Model:** random forest with median imputation; Optuna tries 20 settings with
3-fold cross-validation on 80% of the training cohort, then it's tested on the
other 20%. No class weighting, so probabilities can be read literally.

**What each run reports** (printed and logged to MLflow):

- `test_roc_auc`: how well it ranks patients (0.5 = guessing, 1.0 = perfect)
- `top_decile_death_rate` vs `base_death_rate`: how many of the 10% it ranks
  highest actually died, against everyone
- `mean_predicted_risk`: should be close to `base_death_rate`; if it is, a 20%
  score means roughly 1 in 5

**Which model is used: the registry.** Every training run registers a new version
of `synpuf_mortality` in MLflow's model registry. The version with the `champion`
alias does the scoring (app, API, `predict_to_db.py`). A new version becomes champion
automatically if there is none yet, if the training data changed, or if it scores at
least as well on the test patients; otherwise it's kept as `challenger`, and the app's
**1. Update** tab offers a button to switch to it. From a Command Prompt:
`python model_store.py` shows both; `python model_store.py promote 3` switches.

**How good is it?** Each run saves an evaluation of the held-out test patients to
`data\reports\evaluations\<run_id>.json` (and MLflow): how many of the 50 ranked
highest died, the top-10% death rate, predicted vs actual risk by risk band, and AUC.
The app shows it under **3. Results → How good is the model?**

**Why did a patient score high?** Click a patient in **3. Results** or
**4. Explore patients**: their profile, the inputs that pushed their risk up or down
in percentage points (SHAP values that add up to their score), their visits by
quarter and their chronic conditions with first-diagnosis dates.

**Caveats.** The data is synthetic. The 1,000-patient sample has few deaths in its
last year, so the AUC is noisy; see *Using more data* below.

## 📦 Using more data

The OMOP version of SynPUF is published free on AWS in three sizes: 1,000 patients
(what this project started with), **100,000** and 2.3 million (bucket `synpuf-omop`,
region us-east-1, no account needed). The 100,000-patient set has roughly a thousand
deaths in its last year to learn from, against about a dozen in the 1,000-patient set.

**Switching to the 100,000-patient files** (one `.csv.gz` per table, with headers):

1. Put the download in `data_100000\2008-2010`.
2. Run `prep\PREPARE.BAT 100000` (or `data_100000.bat`). It writes
   `data_100000\2023-2025_omop54_remapped`; see `prep\README.md`.
3. Add `SOURCE_DIR=C:\Medicare-Mortality-Risk-streamlined-project\data_100000\2023-2025_omop54_remapped`
   to `.env`, then run **Update**.

Point `SOURCE_DIR` at one folder of files. Its subfolders are read too, and
tables of the same name in different subfolders are combined (useful for a
download split into parts). If that makes a patient appear twice, Bronze stops
with an error naming the folders, because they are two versions of the same data.

**What to expect** (measured on 100,000 synthetic patients, 40 million rows, on a
laptop with 7 GB of memory and 2 CPUs; a bigger PC is faster):

| Step | Time | Peak memory |
|---|---|---|
| Bronze | about 1.5 minutes | 2 GB |
| Silver | about 3.5 minutes | 5 GB |
| Gold and model inputs | under 15 seconds | under 1 GB |
| Training (20 trials) | see the update output | - |

Bronze reads `.csv` and `.csv.gz` directly in DuckDB (`.csv.bz2`, which DuckDB can't
read, goes through pandas in chunks). Silver's checks, corrections and typing, Gold's
condition flags and the model inputs all run as SQL inside DuckDB, so only one row
per patient ever comes into Python. DuckDB uses up to about 80% of the PC's memory
while it works and spills to disk beyond that.

---

## 🌐 Care team worklist and REST API

**What it's for:** each week a care team works down the list of living patients
most likely to die in the next 12 months, sees why each is on the list, and
records what they did. The same endpoints let other systems (a records screen,
an overnight job) get a patient's risk and reasons.

Set a key in `.env` first (any long random string):

```text
API_KEY=change-me-to-a-long-random-string
```

Then double-click **`app_api.bat`**. It opens **http://127.0.0.1:8000/**, the
**Care Team Worklist**:

1. Paste the key at the top right and tick **Remember**.
2. The list shows the highest-risk patients still **To review**, with the top
   reasons each is on it. Filter by risk, condition or age; download as CSV.
3. Click a patient: their risk, how much each factor adds or takes away, visits
   by year and when each condition was first recorded.
4. Under **What did you do?** pick Contacted, Referred or No action needed, add
   a note, and press **Save and next patient**. They move to that tab.

Statuses and notes are saved in `data\worklist.db` (SQLite). An Update never
touches it, so the team's progress carries over when the scores are refreshed.
It holds notes about patients: never commit it.

**Check a patient who isn't on the list** (bottom of the page) scores someone
from typed-in details, e.g. a new referral, with the reasons.

| Endpoint | Key needed | |
|---|---|---|
| `GET /` | no | The worklist page (`api_client.html`) |
| `GET /health` | no | Status, whether a model is loaded, its MLflow run ID |
| `GET /worklist` | yes | Highest-risk patients with reasons and status, highest first. Filters: `min_risk` (default: everyone), `condition`, `min_age`, `status` (or `all`), `limit` (default 50) |
| `GET /patients/{id}` | yes | One patient: risk, reasons up and down, visits by year, conditions, status |
| `PUT /patients/{id}/review` | yes | Save `{"status": "contacted", "note": "..."}` |
| `POST /predict` | yes | Score one patient from their details, with reasons |
| `POST /predict/batch` | yes | Up to 10,000 patients; also returns the model's run ID |
| `GET /patients/{id}/explain` | yes | The score in plain English from a language model (see below) |
| `POST /reload` | yes | Use the model from the latest Update without restarting |

Send the key in the `X-API-Key` header. `python client.py` shows a batch call.
While an Update is rebuilding the data, the worklist answers "try again shortly".
After an Update, press **Reload model** (or call `/reload`).

The page's styling script (Tailwind CSS) is served by the API itself from
`static/`, so it needs no internet access. If you tick **Remember** next to the
key, the browser keeps it in its local storage for this page: fine on your own
computer, but leave it unticked on a shared one.

### Explain in plain English (optional)

In a patient's panel, **Explain in plain English** has a language model rewrite
the score and its factors as three or four sentences. The language model never
predicts anything: it is handed the risk model's output and rewords it.

Every reply is checked before it is shown (`llm_explainer.py`). If any number in
it isn't in the risk model's output, if it copies the facts back or uses a list,
if it runs over 120 words, or if the model doesn't answer in time, the page shows
fixed standard wording instead and says why. A wrong number never appears.

It needs [Ollama](https://ollama.com) running. Choose the model in `.env`:

```text
OLLAMA_MODEL=qwen3:4b              # runs on this computer; nothing leaves it
OLLAMA_MODEL=glm-5.3-flash:cloud   # runs on Ollama's servers: fast, but the prompt leaves the computer
```

| | Local model (e.g. `qwen3:4b`) | Cloud model (`:cloud`) |
|---|---|---|
| Speed on a laptop without a GPU | 20 to 60 seconds a reply | About 3 seconds |
| Where the prompt goes | Nowhere: stays on this computer | Ollama's servers (may be processed in the US) |
| Use with real patient data | Yes | Only with information governance approval |
| Limits | None | Free tier: limits reset every 5 hours and weekly |

The note under each reply says which model wrote it and where it ran. The
prompt holds the score and factors only, with no names or IDs.

**Compare models** on your own scores before choosing one:

```text
.venv\Scripts\python eval_llm.py --models qwen3:4b llama3.2 glm-5.3-flash:cloud --patients 10
```

For each model it reports `grounded_%` (every number matched), `usable_%` (would
be shown) and seconds per reply, and saves every reply to
`data\reports\llm_eval_<time>.csv`. Ctrl+C stops early and keeps the results so
far. Each cloud request counts against the free quota.

## 🐳 Running in Docker

The project also runs in Docker on Windows, macOS or Linux, with no Python
install: one image for the pipeline, the app and the worklist API.

```text
docker compose build
docker compose run --rm pipeline      # an Update
docker compose up -d app api          # app on :8501, worklist on :8000
```

Docker keeps its own data, model registry and worklist in Docker volumes,
separate from the `.venv` setup. Volumes, backups, Ollama access and
troubleshooting are in [DOCKER.md](DOCKER.md).

---

## 📒 Run history

Every data build (interactive or unattended) is recorded in
`data\pipeline_runs.db`, which is never rebuilt:

- `pipeline_runs`: start and finish time, duration, status, the step that
  failed, Gold patient count, tables reconciled and rows quarantined;
- `run_table_metrics`: the per-table Silver reconciliation for each run.

```bat
python run_history.py report            :: last 20 runs + success rate
python run_history.py report --last 90
```

The report is also saved to `data\reports\run_history.csv`. It warns when the
most recent runs failed in a row. The History tab in `app.bat` shows the same
data.

---

## ⏰ Running daily with Windows Task Scheduler

`pipeline_task.xml` runs `MAIN.BAT --unattended` every day at 02:00 as SYSTEM.
That is the full pipeline, including retraining and rescoring. To rebuild only
the data each night, change the `Command` to `BUILD.BAT`.

If the project is not in `C:\Medicare-Mortality-Risk-streamlined-project`, edit the `Command`
and `WorkingDirectory` paths in the XML first. Run `MAIN.BAT` once by hand
before scheduling it, so `.venv` exists and the nightly run doesn't need
internet access.

From an **Administrator** Command Prompt:

```bat
schtasks /create /tn "Healthcare Pipeline" /xml "C:\Medicare-Mortality-Risk-streamlined-project\pipeline_task.xml"
schtasks /run /tn "Healthcare Pipeline"
```

Each unattended run writes:

| Log | Contents |
|---|---|
| `data\logs\main_YYYYMMDD_HHMMSS.log` | Setup, training, scoring and results |
| `data\logs\run_YYYYMMDD_HHMMSS.log` | The data build (`BUILD.BAT`) |
| `..._notify.log` | Output of the failure alert, if one was sent |

If any stage fails, `notify_failure.py` posts to Slack and emails the log, naming
the step that failed. A data build failure sends one alert, not two. Logs older
than 30 days are deleted automatically.

Task Scheduler's "Last Run Result" is `0x0` on success and `0x1` on failure.

---

## ✅ Tests, CI and pre-commit hooks

**Tests:** `PYTESTS.BAT` runs the suite with coverage. The 90% gate covers the
pipeline layers listed in `pyproject.toml`. The model, API and front-end scripts
are not yet covered by tests.

**GitHub Actions:** the workflow must be at `.github/workflows/ci.yml`; GitHub
ignores a `ci.yml` in the project root. It runs Black and Flake8, then pytest on
Windows and Linux, on every push and pull request. If anything fails, it posts
to Slack once you add a repository secret named `SLACK_WEBHOOK_URL` (Settings →
Secrets and variables → Actions).

**Pre-commit** runs the same checks before each commit. It also blocks
committing `.env`, private keys and files over 500 KB. The config file must be
named `.pre-commit-config.yaml`, with a leading dot.

```bat
pre-commit install
pre-commit run --all-files
```

---

## 📁 Project files

| File | Purpose |
|---|---|
| `MAIN.BAT` | Runs everything: setup, data build, model, results |
| `BUILD.BAT` | Data build only |
| `app.bat` / `app.py` | Graphical front end |
| `generate_sample_data.py` | 3-row test dataset |
| `ingest_bronze.py` | Bronze: loads source files |
| `build_silver.py` | Silver: validation, quarantine, corrections, reconciliation |
| `export_quarantine_metrics.py` | Quarantine counts CSV |
| `build_gold.py` | Gold: patient summary and Parquet export |
| `report_audit.py` | Audit report CSV and email |
| `reprocess_quarantine.py` | Writes steward correction files |
| `train_optuna_mlflow.py` | Model training (Optuna + MLflow + SHAP) |
| `predict_to_db.py` | Scores all patients into Gold |
| `query_scores.py` | Prints the top-10 high-risk patients |
| `app_dashboard.py` | Cohort dashboard (Streamlit) |
| `app_api.py` / `api_client.html` / `client.py` | REST scoring API, its browser page, example client |
| `etl/` / `ETL.BAT` | Converts a hospital EHR export to OMOP files the pipeline loads (see `etl/README.md`) |
| `llm_explainer.py` | Plain-English explanations from Ollama, with the number check and standard wording |
| `eval_llm.py` | Compares language models on grounding, usability and speed |
| `Dockerfile`, `docker-compose.yml`, `docker/pipeline.sh` | Docker image, services, and the Linux version of `MAIN.BAT` |
| `run_tests.py` | Runs pytest with live output, saved to `tests.txt` (used by `PYTESTS.BAT`) |
| `model_store.py` | Finds and loads the current model from MLflow (shared) |
| `conditions.py` | The chronic conditions and their ICD-9 codes |
| `pipeline_view.py` | The Bronze/Silver/Gold pipeline diagram in the app |
| `patient_view.py` | The patient detail panel (profile, why this score, history) |
| `features.py` | Leak-free model inputs and the training/scoring cohorts |
| `evaluation.py` | Model quality measures saved after each training run |
| `DEMO.BAT` / `demo_tool.py` | Demo helper: adds, fixes and removes deliberately bad rows |
| `run_history.py` | Run history recording and report |
| `notify_failure.py`, `alerts.py`, `email_alerts.py` | Failure and audit alerts |
| `cleanup_logs.py` | Deletes logs older than 30 days |
| `config.py` | Paths and settings |
| `db.py` | The one place that reads and writes the DuckDB databases |
| `pipeline_task.xml` | Task Scheduler definition |
| `predict.py` | Scores 10 patients to a CSV (demo; superseded by `predict_to_db.py`) |
