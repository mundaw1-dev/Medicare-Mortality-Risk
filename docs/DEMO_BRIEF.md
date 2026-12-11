# Medicare Mortality Risk – demo brief

Last updated 19 November 2026

## Purpose and key message

In about 15 minutes, show a working end-to-end clinical risk system: a tested data pipeline, a leak-free model that explains every score, and a care-team worklist. Be open that on SynPUF the model cannot predict deaths, and show why.

**The one thing to remember:** the engineering works; the data has no signal to find (AUC 0.52, and the death rate is flat across age).

- **Materials:** `docs/Medicare-Mortality-Risk-master-deck.pptx` (18 slides with speaker notes; the appendix holds this brief's running order, checklist and Q&A) and the live app.
- **Audience:** not decided yet. For a technical audience, spend longer on the leakage fix and the data check. For a clinical audience, spend longer on the worklist.

## Before you start

Allow 15 minutes, and do a full dry run the day before.

- [ ] Use the 1,000-patient sample: `SOURCE_DIR` in `config.py` points at `data_1000\2023-2025_omop54_remapped` (the default). An update then takes seconds; the 100,000-patient files take about 5 minutes.
- [ ] Check `.env` has an `API_KEY=` line (it does).
- [ ] Run one full **Update risk scores** to confirm training works end to end. The training script was moved back to the project folder on 19 Nov and the tests pass, but the button hasn't been tried since.
- [ ] Run `DEMO.BAT` option 3 so no demo rows are left from a previous run.
- [ ] Double-click `START.BAT` and check the app opens in the browser.
- [ ] Double-click `app_api.bat`, open http://127.0.0.1:8000/ and check http://127.0.0.1:8000/docs.
- [ ] On the worklist page, lower the risk filter to 5%. At the default 15% only 1 of 955 patients shows; at 5%, 32 do.
- [ ] Be online: the worklist page loads its styling from the internet.
- [ ] Open the deck in presenter view, with the app and worklist in browser tabs behind it.

## Running order

About 15 minutes: slides frame it, and two live sections show it working.

| Time | Slides | Live | Point to land |
| --- | --- | --- | --- |
| 0:00–1:00 | 1–2 | — | Care teams need to know who to review first, and why |
| 1:00–3:00 | 3–5 | — | Four parts; data flows one way, Gold is the hand-off; the ETL |
| 3:00–6:00 | 6 | `DEMO.BAT` option 1, then Update; show the 3 quarantined rows on the History tab. Option 2, then Update again: rows corrected | Bad data is caught and fixed, never lost |
| 6:00–9:00 | — | Worklist at 5%: open a patient, show the reasons, save a review with a note; then the API docs page | What a reviewer actually sees and does |
| 9:00–11:00 | 7–9 | — | Leakage fix (0.75 to 0.52); results; the data has no signal |
| 11:00–13:00 | 10–11 | — | Built to run unattended; real data comes next |
| 13:00–15:00 | 12 | — | The engineering works; questions |

Afterwards, run `DEMO.BAT` option 3 and one more Update to remove the demo rows.

## What to say and what to avoid

Present it as a method demonstration with an honest result; the weak AUC is a finding, not a failure.

**Say**

- "This shows the method. On synthetic data it can't predict deaths, and here's the evidence."
- "It's well calibrated: it predicts 1.6% and 1.6% die. It just can't tell patients apart."
- "Here's how a reviewer would see a flagged patient."
- "SHAP explains how the model scored someone, not what causes their risk."

**Avoid**

- "It predicts who will die," or treating any patient's score as meaningful.
- Quoting the 0.70 AUC from the 1,000-patient sample: it rests on 2 deaths.
- Pointing at A&E visits: the figure is always 0 on SynPUF.
- Saying CI runs on every push: this copy has no `.github/workflows` folder or git repository.

## Likely questions

| Question | Short answer |
| --- | --- |
| How do you know it's the data, not the model? | The death rate is flat with age (1.3% to 1.8%). Each of 33 features scores AUC 0.49–0.51 alone, and three model types all land near 0.5. |
| Why not use real data? | Real Medicare data needs governed access. The code runs unchanged on any OMOP data. |
| Why a random forest? | A strong, simple baseline. Gradient boosting did no better here (0.51). |
| Why not report accuracy? | Only 1.6% die, so predicting "everyone survives" is over 98% accurate. |
| Is it fair across groups? | Not measured yet; results by sex and age are on the next-steps list. |
| What stops the planned LLM inventing numbers? | It only explains figures it is given, and is trained to decline when model output is missing. It isn't built yet. |
| How long does a run take? | Seconds on 1,000 patients. On 100,000, about 5 minutes and up to 5 GB of memory for the data, plus training. |

## If something goes wrong

The slides carry the whole story, so no failure stops the demo.

- **Update fails:** show the failed step on the History tab as an example of run history, then carry on with the scores already loaded.
- **Worklist page looks unstyled:** the internet is down; use the API docs page at `/docs` instead.
- **API key rejected:** check the `API_KEY=` line in `.env` and restart `app_api.bat`.
- **Anything else:** skip the live part and use slides 4–5 (architecture and ETL) and slides 8–9 (results).
