# My model scored 0.75. Then I found the leak.

*Building an explainable Medicare mortality-risk system end to end, and what synthetic data taught me about trusting a good result*

My first mortality model scored an AUC of 0.75. For a risk model built on claims data, that looks respectable, the kind of number you put on a slide.

It was wrong. The model was quietly reading the answer: its inputs ran right up to each patient's date of death. Once I cut every input off at a fixed date, the score fell to 0.52, barely better than a coin flip.

This is the story of that project: an end-to-end system that predicts which Medicare patients are most at risk of dying in the next 12 months, explains every score, and puts the highest-risk patients on a worklist for a care team. It covers the parts that worked (a tested data pipeline, a tracked model, explanations that add up), the part that didn't (the prediction itself), and how I proved the failure was the data, not the model.

## The problem: who to review first, and why

Care teams can't review every patient. They need a short list, and they need to know why each person is on it. A bare risk score, "this patient is 14%", is hard to trust and harder to act on.

So the project supports one decision: which patients to review first, and why. Four groups need something from it:

| Who | What they need |
| --- | --- |
| Care manager | A short list of who to look at today |
| Clinical reviewer | The reasons behind each score |
| Data team | Data they can trust and rebuild |
| Governance | Every number traceable to the model that produced it |

That last row shaped most of the design. Nothing is allowed to act on a score automatically: the system ranks and explains, and a person decides.

## The data: synthetic Medicare claims in OMOP format

Real Medicare data needs governed access, so I built on CMS SynPUF: synthetic Medicare claims from 2008 to 2010, released by CMS for developers. I used the 1,000-patient sample to build and the 100,000-patient extract to test at scale.

### OMOP: one shape for every dataset

The files come in the OMOP Common Data Model, an open standard maintained by the OHDSI community. Every source (claims, hospital records, GP systems) is reshaped into the same patient-centred tables, so code written once runs on any converted dataset. The model uses six of the fifteen tables:

| Table | Holds | Used for |
| --- | --- | --- |
| `person` | Year of birth, sex | Age and sex |
| `observation_period` | When each patient's data covers | Who is under observation on a given date |
| `visit_occurrence` | Each visit and its type | Visit, admission and A&E counts |
| `condition_occurrence` | Each diagnosis | Chronic-condition flags |
| `drug_exposure` | Each prescription | Number of distinct drugs |
| `death` | Date of death | The outcome |

OMOP also standardises codes. Every value maps to a concept ID (`8532` is female, `9201` an inpatient visit), and each row keeps the original source code alongside it.

### ICD: the diagnosis codes underneath

Diagnoses arrive as ICD codes, the International Classification of Diseases. SynPUF uses ICD-9-CM, the US version until October 2015. Codes are hierarchical: `250` is diabetes, `250.0` diabetes without complications, `250.00` type 2. That makes prefix matching easy: any code starting `250` counts as diabetes.

Two details bit me:

- **Leading zeros matter.** `0389` is septicaemia; read as a number it becomes `389`, an ear condition. The pipeline keeps every source code as text.
- **ICD-9 doesn't travel.** ICD-10 isn't ICD-9 renumbered: diabetes moves from `250` to `E08`–`E13`, heart failure from `428` to `I50`. Prefixes written for ICD-9 match nothing in modern data. The portable fix is to match OMOP's standard concept IDs instead, which is on my list.

## The pipeline: Bronze, Silver, Gold

The ETL follows the medallion pattern, with each layer in its own DuckDB file. Bronze and Silver are rebuilt from scratch on every run, so nothing stale can flow through.

![The ETL: source files load into Bronze, are validated, quarantined and reconciled in Silver, then summarised in Gold for the model](images/etl-pipeline.png)

- **Bronze (extract)** loads every source file as it is, every column as text. Large compressed files are read in chunks, so the 100,000-patient extract never has to fit in memory.
- **Silver (transform)** checks every table. It drops empty rows, gives each row a stable fingerprint, applies any fixes from a data steward, validates the patient ID, and gives columns proper types. Rows with a bad patient ID aren't dropped: they go to a quarantine table, where a steward can fix them in a CSV for the next run. Then it reconciles: Bronze rows must equal Silver rows plus quarantined plus empty, for every table, or the run fails.
- **Gold (load)** builds one summary row per patient, plus the two tables the model uses. Every feature in those tables is counted from events strictly before a fixed as-of date. That rule turned out to be the most important line in the project.

Around every run, the pipeline logs counts, timings and any failed step, sends Slack or email alerts when something breaks, and cleans up old logs. A nightly scheduled task runs the whole thing unattended.

## The model: a random forest, tuned and tracked

### Random forest

A decision tree asks a series of yes/no questions (age 85 or over? heart failure? two or more admissions?) and gives each patient the death rate of the group they end up in. One tree is easy to read but unstable: small changes in the data give a very different tree.

A random forest builds many trees, each trained on a random resample of patients and allowed to choose from a random subset of features at each split. Their mistakes point in different directions, so averaging them cancels much of the noise.

It suited this project for three reasons. It handles a mix of counts and yes/no flags with no scaling. It finds interactions such as "old *and* heart failure" on its own. And SHAP, which I used for explanations, has an exact, fast method for tree models.

The model sees 20 features: age, sex, days of history, visit, admission and A&E counts, recent visits, facilities, distinct drugs, a condition count and 10 chronic-condition flags. I deliberately didn't up-weight deaths. With only 1.6% of patients dying, up-weighting is tempting, but it pushes every probability up, so a "20%" score stops meaning about 1 in 5.

### Optuna

Settings such as the number of trees and their depth aren't learned from data; you choose them. Optuna chooses them for you. It runs a series of trials, and its default TPE sampler uses earlier results to pick more promising settings for each new trial.

I gave it five settings to tune (trees 50–300, depth 3–25, and three limits on splits and features), 20 trials, and one score to maximise: average AUC over 3-fold cross-validation. The search is seeded, so if the AUC changes between runs, the data or the code changed, not luck.

### MLflow

MLflow records every run: its settings, its scores and its files, including the model, the SHAP summary chart and an evaluation report. Every score the system stores carries the ID of the run that produced it, so any number can be traced to its model.

Its model registry decides which version is in use. A new model becomes `champion` if it's the first, if the training data changed, or if its test AUC is at least as good. Otherwise it stays `challenger` until a person promotes it, so a worse retrain can't silently take over.

## Explaining every score: risk plus SHAP

SHAP (SHapley Additive exPlanations) splits a single prediction into a share for each input. The idea comes from game theory: Lloyd Shapley worked out how to share a team's winnings fairly among players who contributed different amounts. SHAP treats each feature as a player and the prediction as the winnings, averaging each feature's effect across every combination of the others.

In practice, every score starts from the average risk, about 1.6%, and each feature adds or subtracts percentage points. An illustrative patient:

| | Risk |
| --- | --- |
| Average patient | 1.6% |
| Age 88 | +0.9 points |
| 3 hospital admissions | +0.6 points |
| Heart failure | +0.4 points |
| Only 2 visits in the last 6 months | −0.3 points |
| **This patient** | **3.2%** |

The contributions always add up exactly to the score. That's the property I cared about most: a reviewer, or later an AI explainer, can never be shown a number that doesn't trace back to the model.

The two halves run at different times. Risk is scored for every patient in a batch after each update and stored with the model's run ID. SHAP is worked out live, only for the patients on screen: the worklist shows the top three factors raising each risk, and a patient's page shows up to six raising it and four lowering it.

One caveat goes on every screen: **SHAP explains how the model scored someone, not what causes their risk.** "+0.6 for admissions" means the model links admissions with risk, not that the admissions are the reason.

## The leak, and the proof that the data was the problem

The first version measured each patient over their whole record: how long it ran, and the visits and facilities in it. For patients who died, the record stopped at their death, so its length carried the answer: a record that ends early usually ends because the patient died. The model wasn't predicting death; it was recognising it. That's where the 0.75 came from.

The fix was to pick an as-of date, 31 December 2009, build every feature only from events before it, and ask whether the patient died in the 12 months after. Leak-free, the 100,000-patient extract gave:

| Measure | Result |
| --- | --- |
| AUC on 17,137 held-out patients | 0.52 (0.5 is guessing) |
| Deaths among the 50 highest-risk patients | 0 (about 1 expected by chance) |
| Mean predicted vs actual death rate | 1.6% vs 1.6% |

Was the model at fault, or the data? A simple check answered it. In real Medicare data, the chance of dying within a year climbs steeply with age. In SynPUF, it doesn't:

![Death within 12 months barely changes with age: 1.3% to 1.8%](images/death-rate-by-age.png)

*SynPUF 100,000-patient extract · patients alive on 31 Dec 2009, deaths in 2010*

Nothing else did better. Each of 33 candidate features, including metastatic cancer and sepsis, scored an AUC between 0.49 and 0.51 on its own. Age alone, logistic regression and gradient boosting all landed between 0.49 and 0.51. CMS itself says the file has [very limited inferential research value](https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files/cms-2008-2010-data-entrepreneurs-synthetic-public-use-file-de-synpuf): every variable is imputed, suppressed or coarsened, which breaks the link between a patient's history and their death.

No amount of tuning finds signal that isn't there.

## What I learned

- **Be suspicious of a good result.** The 0.75 was the most dangerous number in the project. Catching the leak mattered more than any tuning, and the lesson generalises: whenever a model looks better than the data should allow, check what it can see.
- **Test the data before the model.** A ten-line check of death rate by age would have told me on day one that SynPUF had no signal. Next time, that check comes first.
- **Calibrated isn't the same as useful.** The model's probabilities are honest, 1.6% predicted against 1.6% actual, but every patient sits between 1% and 2%, so it can't rank anyone.
- **The engineering is still worth it.** Quarantine, reconciliation, run history, a model registry and explanations that add up are what make a model trustworthy on data that does have signal.

## What's next

1. Switch the condition flags from ICD-9 prefixes to OMOP standard concepts, so they work on ICD-10 and SNOMED-coded data.
2. Run the pipeline and model on real, governed OMOP data, where history and outcome are linked.
3. Report performance by sex and age group before any wider use.
4. Add precision-recall AUC and confidence intervals, better measures for a rare outcome.
5. Add a small local language model that explains scores in plain English, but only numbers it is given.

The code is on GitHub: [mundaw1-dev/Medicare-Mortality-Risk](https://github.com/mundaw1-dev/Medicare-Mortality-Risk). It runs on Windows with one click, or anywhere with Docker.

*Built on the CMS 2008–2010 Data Entrepreneurs' Synthetic Public Use File (DE-SynPUF), converted to OMOP. Synthetic data only: nothing here describes real patients, and none of it is a clinical tool.*
