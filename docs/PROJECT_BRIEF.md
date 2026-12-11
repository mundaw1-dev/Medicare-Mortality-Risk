# Medicare Patient Mortality Risk — Project Brief

Last updated 19 November 2026

## Summary

The project predicts each Medicare patient's 12-month mortality risk and explains the score, so care teams can prioritise who to review. It turns raw OMOP claims data into a scored, explained worklist through four parts: a Bronze-Silver-Gold data pipeline, a risk model with SHAP explanations, a scoring API with a review worklist, and an optional local language model (Ollama) that writes plain-English explanations of each score.

It is built and tested on CMS SynPUF, a synthetic Medicare dataset, so it is a working demonstration of the approach, not a tool for real patients. On SynPUF the leak-free model finds almost no signal (AUC 0.52 on 100,000 patients), which matches CMS's own warning that the data has very limited research value.

## Problem and users

Care teams can't review every patient, and a risk score with no reason attached is hard to trust or act on. The project supports one decision: which patients to review first, and why.

| User | What they need | What the project gives them |
| --- | --- | --- |
| Care manager or clinician | A short list of who to look at today | A worklist of patients above a risk threshold (default 15%) awaiting review |
| Clinical reviewer | Why a patient scored high | The top factors raising and lowering each score, in percentage points |
| Data or analytics team | Data they can trust and rebuild | A tested pipeline with reconciliation, verification and run history |
| Governance or audit | Evidence the numbers are traceable | Every explanation traceable to the model's output; the LLM never invents scores |

## Scope

**In scope**

- Loading, cleaning and summarising the 15 SynPUF OMOP tables (Bronze, Silver, Gold) in DuckDB
- A 12-month all-cause mortality model, tuned with Optuna and tracked in MLflow
- SHAP attributions for every score, with a configurable high-risk threshold (default 15%)
- A local scoring API and web page with a review worklist, protected by an API key
- Optional: a local LLM in Ollama (default qwen3:4b, no fine-tuning) that explains scores it is given, with every number checked against the model's output (`llm_explainer.py`). Fine-tuning (Qwen2.5-1.5B, QLoRA) stays outside the repository until the prompt-only model is shown to fall short
- A Streamlit app and dashboard; tests, CI, run history and Slack or email failure alerts

**Out of scope**

- Real patient data, or any clinical use
- Integration with an EHR or a live claims feed
- Causes of death, treatment recommendations or intervention planning
- Regulatory clearance as a medical device

## Data

The project was built on the CMS SynPUF 1,000-patient sample in OMOP format (15 compressed CSV files covering 2008 to 2010) and then run on the 100,000-patient extract. 45 of the 1,000 patients have a recorded death at some point in 2008 to 2010, but far fewer die inside the model's 12-month prediction window: 1.1% of test patients in the sample and 1.6% in the 100,000-patient extract. With so rare an outcome, every metric must be read with care.

| Table | Rows | Used for |
| --- | --- | --- |
| condition_occurrence | 160,322 | Chronic condition flags |
| drug_exposure | 49,542 | Medication counts |
| visit_occurrence | 47,457 | Visit, inpatient and ED counts; facilities |
| observation_period | 1,048 | Each patient's history window |
| person | 1,000 | Age and sex |
| death | 45 | The outcome label |

The other nine tables (eras, procedures, measurements, observations, providers, care sites, locations, devices) are loaded and cleaned but not yet used by the model. In the 1,000-patient run every table loaded fully, no rows were quarantined, and Gold held one summary row for each of the 1,000 patients.

## Solution

Data flows one way: raw claims become a per-patient summary, the model scores it, and the results reach a person through the worklist and the explainer.

```mermaid
flowchart TB
    subgraph P["1  Data pipeline (DuckDB)"]
        direction LR
        A["Source CSVs<br/>15 SynPUF OMOP files"] --> B["Bronze<br/>raw load, codes kept"]
        B --> C["Silver<br/>valid IDs only;<br/>bad rows quarantined"]
        C --> D["Gold<br/>one row per patient"]
    end
    subgraph M["2  Risk model"]
        direction LR
        E["Features and model<br/>Optuna + MLflow"] --> F["Scores and SHAP<br/>probability, top factors"]
    end
    subgraph U["3  Scoring and explanation"]
        direction LR
        G["Scoring API and worklist<br/>15% risk or more, to review"]
        H["LLM explainer<br/>Ollama, optional"]
    end
    D --> E
    F --> G
    F -.-> H
    G --> R(["A person decides who to review"])
    H -.-> R
```

The pipeline rebuilds all three layers on every run, so results always match the latest data. Gold is the single hand-off point between data engineering and modelling.

## Explainability and safety design

The risk model makes every prediction; the language model only explains numbers it is handed. This keeps every figure traceable to a model that can be validated, rather than to an LLM's guess.

- **SHAP in probability units.** Each score is split into a cohort baseline plus per-feature contributions in percentage points. In the app they add up to each patient's score. The LLM training script also checks this and stops if they don't (as happens with log-odds models).
- **Grounded explanations (LLM add-on).** The LLM's prompt contains the risk model's output. In tests on synthetic data, every number in every training answer appeared in its prompt.
- **Declines without data (LLM add-on).** About 5% of training examples omit the model output, and the target answer refuses to estimate. This teaches the LLM not to invent a score.
- **Attribution, not causation.** Every explanation states that SHAP describes how the model scored the patient, not what causes their risk.
- **A human decides.** The worklist feeds a review queue; nothing acts on a score automatically.

## Quality and operations

The repository has tests for the pipeline, model, API and app, with a 90% coverage gate on the pipeline layers. A standalone version of the pipeline adds further checks that are still to be merged in.

| Control | What it catches | Where |
| --- | --- | --- |
| Silver reconciliation | Rows lost between layers: Bronze must equal Silver + quarantined + empty, for every table | Repository |
| Quarantine and steward corrections | Rows with an invalid patient ID are held aside, fixed in a CSV and reapplied on the next run | Repository |
| Codes kept as text | Lost leading zeros on ICD-9 and other codes (e.g. 0389) | Repository |
| Leak-free features | Inputs dated after the as-of date leaking the outcome into training | Repository |
| CI (GitHub Actions) | Black, Flake8 and tests on Windows and Linux on every push | Repository |
| Run history and alerts | Every run logged with counts and duration; Slack and email on failure; daily schedule via Task Scheduler | Repository |
| `verify_transforms.py` and data-quality report | Values changed on load; Gold rebuilt independently to match the SQL exactly; orphan IDs, duplicate keys, dates out of order, events after death | Standalone package (75 tests, 91% coverage, DuckDB and PostgreSQL 16) |
| Empty-Gold guard | A run that would publish an empty Gold layer fails instead | Standalone package |

## Results

The leak-free model is well calibrated but barely ranks patients better than chance on SynPUF, even with 100,000 patients.

| Run | Test patients | Deaths in window | AUC | Of the top 50, died | Predicted vs actual rate |
| --- | --- | --- | --- | --- | --- |
| 100,000-patient extract | 17,137 | 275 | 0.52 | 0 | 1.6% vs 1.6% |
| 1,000-patient sample | 188 | 2 | 0.70 | 1 | 1.6% vs 1.1% |

- **The sample's AUC is noise.** It rests on two deaths.
- **Removing leakage was the key fix.** An earlier version, whose inputs ran up to each patient's date of death, scored an AUC of 0.75. Once every input was cut off at the as-of date, that apparent signal disappeared.
- **SynPUF is not built for prediction.** CMS states the file has [very limited inferential research value](https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files/cms-2008-2010-data-entrepreneurs-synthetic-public-use-file-de-synpuf), because every variable is imputed, suppressed or coarsened. That breaks the links between a patient's history and their death.
- **Checked directly against the data.** On the 100,000-patient extract (85,685 patients, 1,376 deaths in 2010) the 12-month death rate is flat with age, between 1.3% and 1.8% from under 65 to over 90. Each of 33 candidate features scores AUC 0.49–0.51 on its own, and age alone, logistic regression and gradient boosting all land between 0.49 and 0.51. The data has no signal for any model to find.
- **The approach still transfers.** The pipeline, model and app run unchanged on real, governed OMOP data, where those links exist.

Source: the project's evaluation reports in `data/reports/evaluations/` (runs `89e478ad` and `65751505`).

## Success measures

Under 2% of patients die in the prediction window, so accuracy is misleading: predicting "survives" for everyone scores over 98%. The model is judged on ranking and calibration instead. Model results are from the 100,000-patient extract (17,137 test patients, 275 deaths); targets are proposals.

| Measure | Target | Result | Status |
| --- | --- | --- | --- |
| AUC on held-out patients | 0.70 or more | 0.52 | Not met |
| Deaths among the 50 highest-risk patients | Well above the ~1 expected by chance | 0 | Not met |
| Death rate in the top 10% by risk | Well above the 1.6% average | 1.6% | Not met |
| Calibration: mean predicted vs actual rate | Within 0.5 percentage points | 1.6% vs 1.6% | Met |
| Brier score | Clearly below predicting 1.6% for everyone (0.01579) | 0.01579, no better | Not met |
| Precision-recall AUC | Well above the 0.016 base rate | Not yet computed by `evaluation.py` | Not measured yet |
| LLM replies where every number appears in the prompt; declines when output is missing | 100% on a held-out set | Built (prompt-only); run `eval_llm.py` on real models | Not measured yet |
| Pipeline test coverage | 90% or more | Gate passes | Met |

## Risks and limitations

| Risk | Effect | Mitigation |
| --- | --- | --- |
| Synthetic data | SynPUF breaks the links between history and outcome: the leak-free model scores AUC 0.52, and nothing learned transfers to real patients | Present the project as a method demonstration; revalidate on real, governed data before any use |
| Rare outcome (under 2% in the window) | Unstable metrics and a high chance of overfitting | Cross-validation, precision-recall metrics, calibration checks; now also run on the 100,000-patient extract |
| SHAP read as cause | A reviewer may treat a top factor as the reason a patient is at risk | Every explanation states it describes the model, not causation |
| LLM adds little over a template | Template answers could be written without an LLM | Train it on follow-up questions a template can't answer; report measured accuracy |
| Model and data drift | A retrained model makes stored scores and explanations stale | Scores are recalculated from the current model and stale ones are flagged |
| Fairness | Performance may differ by sex or age | Report metrics per group before any wider use |
| ICD-9-only condition flags | `conditions.py` matches ICD-9 source codes, so on ICD-10 or SNOMED-coded OMOP data (most data since 2015) every condition flag would be 0 | Match on standard OMOP `condition_concept_id` values with the concept hierarchy before running on real data |
| Unmapped visit types | SynPUF never codes a visit as an emergency (concept 9203) and about 85% of visits are unmapped (concept 0), so the A&E visits feature is always 0 | Remove or rebuild the feature; check visit coding on any new dataset before training |

## Next steps

- [x] Rerun on the 100,000-patient extract (done: AUC 0.52; see Results)
- [x] Test whether SynPUF has any signal (done: death rate flat with age; no feature or model beats AUC 0.51)
- [x] Put the CI workflow and pre-commit config where GitHub and pre-commit look for them (done: `.github/workflows/ci.yml`, `.pre-commit-config.yaml`)
- [ ] Switch the condition flags from ICD-9 source codes to standard OMOP concept IDs, so they work on ICD-10 and SNOMED-coded data
- [ ] Fix or remove the A&E visits feature
- [ ] Add precision-recall AUC to `evaluation.py`
- [ ] Merge `verify_transforms.py`, the empty-Gold guard and PostgreSQL support from the standalone pipeline package into the repository
- [ ] Run the pipeline and model on real, governed OMOP data, where outcome signal exists (after switching the condition flags to standard concepts)
- [x] Add the LLM explainer to the repository, with a grounding check and template fallback
- [ ] Run `eval_llm.py` on qwen3:4b, qwen3:8b and llama3.2; fine-tune only if none reaches 100% grounded
- [ ] Report model performance by sex and age group
- [ ] Try the unused tables (procedures, measurements, condition eras) as candidate features, on data that has signal (extra condition and visit features scored AUC 0.49–0.51 on SynPUF)
