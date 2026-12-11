# Medicare Mortality Risk – STAR talk track

Last updated 19 November 2026

The project told as Situation, Task, Action, Result, for interviews and
presentations. The full version takes about 2 minutes to say; the short version
about 30 seconds. Slide 14 of
[Medicare-Mortality-Risk-master-deck.pptx](Medicare-Mortality-Risk-master-deck.pptx)
summarises it, with this script in its speaker notes.

## Full version (about 2 minutes)

### Situation

Care teams can't review every patient, and a risk score with no reason attached is
hard to trust or act on. I wanted to show how you'd build a system that tells a care
team who to review first, and why, using Medicare claims. Real Medicare data needs
governed access, so I built and tested it on CMS SynPUF, a public synthetic Medicare
dataset in OMOP format.

### Task

Build an end-to-end system, not just a model:

- a data pipeline people could trust and rebuild;
- a 12-month mortality model that explains every score;
- a worklist the care team could act on;
- all of it able to run unattended, with every number traceable.

### Action

- **Pipeline.** A Bronze, Silver and Gold pipeline in DuckDB. Bronze loads all 15
  source tables as they are. Silver validates patient IDs, quarantines bad rows
  instead of dropping them, lets data stewards fix them, and fails the run if any
  table doesn't reconcile. Gold produces one row per patient.
- **Model.** A random forest tuned with Optuna and tracked in MLflow, with champion
  and challenger versions. SHAP explains each score in percentage points.
- **Front end.** A care-team worklist, a REST API and a Streamlit app.
- **Operations.** 98 automated tests with a 90% coverage gate, a nightly scheduled
  run with run history, Slack and email failure alerts, and Docker.
- **The key turn.** My first model scored an AUC of 0.75, which looked strong. Its
  inputs ran right up to each patient's date of death, so it was leaking the outcome.
  I rebuilt every feature to stop at a fixed cut-off date.

### Result

- **The engineering works** end to end and is tested.
- **The honest result.** Leak-free, the model scores 0.52, close to chance. It is well
  calibrated (1.6% predicted, 1.6% actual) but can't tell patients apart.
- **Proving it's the data.** On 100,000 patients the death rate is flat with age (1.3%
  to 1.8% from under 65 to over 90), none of 33 features predicts death, and no model
  beats chance. That matches CMS's warning that the dataset has very limited research
  value.
- **The lesson.** Be suspicious of a good result: catching the leak mattered more
  than any tuning. The system is ready to run unchanged on real OMOP data.

## Short version (about 30 seconds)

> I built an end-to-end system that ranks Medicare patients by 12-month mortality
> risk, explains each score and puts the highest-risk patients on a care-team
> worklist, with a tested pipeline, a tracked model and nightly runs with alerts. My
> first model looked strong at 0.75 AUC, but it was leaking the outcome. Fixed, it
> dropped to 0.52, and I proved the synthetic data simply has no signal: the death
> rate doesn't even rise with age. The engineering is ready for real data.

## Likely follow-ups

| Question | Answer |
|---|---|
| How did you spot the leak? | The score was suspiciously good for this data, and the features were counted over each patient's whole record, including after the cut-off. |
| What would you do differently? | Run the age-only check first, to test whether the data had any signal before building the model. |
| Why not use real data? | It needs governed access. The code runs unchanged on any OMOP data. |
| Why not report accuracy? | Only 1.6% die, so predicting "everyone survives" is over 98% accurate. |
