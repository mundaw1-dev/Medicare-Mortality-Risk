# app.py
"""Medicare Patient Mortality Risk - the one screen for everything.

Start it by double-clicking START.BAT. Tabs, in the order you use them:
  1. Update            rebuild the data, retrain and rescore (runs MAIN.BAT)
  2. Data check        rows loaded, accepted and set aside; past updates
  3. Results           headline figures, highest-risk patients, risk drivers
  4. Explore patients  filter patients by risk and visits, download the list
  5. Score a patient   type in a patient's numbers, get their probability of death
"""

import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time

import pandas as pd
import streamlit as st

import mlflow

import config
import db
import evaluation
import patient_view
import pipeline_view
from conditions import FLAG_COLS, LABELS
from model_store import (
    CHALLENGER,
    CHAMPION,
    NUMERIC_FEATURES,
    describe,
    load_latest_model,
    model_input,
    promote,
)

MAIN_BAT = os.path.join(config.BASE_DIR, "MAIN.BAT")
# On Linux and in Docker the same update runs from a shell script.
PIPELINE_SH = os.path.join(config.BASE_DIR, "docker", "pipeline.sh")
ON_WINDOWS = os.name == "nt"
UPDATE_SCRIPT = MAIN_BAT if ON_WINDOWS else PIPELINE_SH
LIVE_LINES = 40
STAGE_RE = re.compile(r"^=+ (STAGE \d+ of \d+: .*?) =+$")
STEP_RE = re.compile(r"^\[(\d+/\d+)\]\s*(.*?)\.*\s*$")
# Finer progress inside a step: "(6/17) Loading condition_occurrence.csv.gz ..."
ITEM_RE = re.compile(r"^\((\d+)/(\d+)\)\s*(.*?)\.*\s*$")
# Columns shown in the patient tables, in order.
SHOW_COLS = [
    "person_id",
    "age",
    "sex",
    "conditions",
    "inpatient_visits",
    "er_visits",
    "total_visits",
    "recent_visits",
    "distinct_drugs",
    "mortality_probability",
]
ANY_CONDITION = "Any chronic condition"
ALL_PATIENTS = "All patients"

st.set_page_config(page_title="Medicare Patient Mortality Risk", layout="wide")


# ---- Background run of MAIN.BAT ----------------------------------------------------
class Run:
    """One MAIN.BAT run. Output is read on a background thread so the page stays
    responsive (and Cancel works) while it runs."""

    def __init__(self, args, cmd=None):
        self.lines = []
        self.started = time.time()
        self.finished = None
        self.cancelled = False
        self.proc = subprocess.Popen(
            cmd or self._update_command(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,  # so MAIN.BAT's final "pause" returns at once
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=config.BASE_DIR,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            # Linux: its own process group, so Cancel can stop every step.
            start_new_session=not ON_WINDOWS,
        )
        threading.Thread(target=self._read_output, daemon=True).start()

    @staticmethod
    def _update_command(args):
        if ON_WINDOWS:
            return ["cmd.exe", "/c", MAIN_BAT, *args]
        return ["bash", PIPELINE_SH, *args]

    def _read_output(self):
        for line in self.proc.stdout:
            self.lines.append(line.rstrip("\r\n"))
        self.proc.wait()
        self.finished = time.time()

    @property
    def running(self):
        return self.finished is None

    @property
    def elapsed(self):
        seconds = int((self.finished or time.time()) - self.started)
        return f"{seconds // 60}m {seconds % 60:02d}s"

    def cancel(self):
        self.cancelled = True
        if not ON_WINDOWS:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass  # already finished
            return
        # MAIN.BAT starts python.exe children; /T stops the whole process tree.
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True
        )

    def progress(self):
        """'STAGE 2 of 4: Data build · 3/6 Building Silver Layer · 6 of 17:
        Checking condition_occurrence (16,206,825 rows)'."""
        stage = step = item = ""
        for line in self.lines:
            text = line.strip()
            if m := STAGE_RE.match(text):
                stage, step, item = m.group(1), "", ""
            elif m := STEP_RE.match(text):
                step, item = f"{m.group(1)} {m.group(2)}", ""
            elif m := ITEM_RE.match(text):
                item = f"{m.group(1)} of {m.group(2)}: {m.group(3)}"
        return " · ".join(p for p in (stage, step, item) if p)


# ---- Data access --------------------------------------------------------------------
def _query(db_path, sql):
    """Read from a pipeline database (DuckDB), or the run history (SQLite).
    None if it's missing, busy (an update is writing it) or the query fails."""
    if db_path != config.run_history_db():
        return db.query_file(db_path, sql)
    if not os.path.exists(db_path):
        return None
    conn = sqlite3.connect(db_path)
    try:
        return pd.read_sql_query(sql, conn)
    except Exception:
        return None
    finally:
        conn.close()


@st.cache_data
def load_scores():
    df = _query(
        config.GOLD_DB,
        "SELECT * FROM patient_risk_scores ORDER BY mortality_probability DESC",
    )
    if df is None or df.empty:
        return df
    for col in [*NUMERIC_FEATURES, "is_female", *FLAG_COLS]:
        if col not in df:  # scores built by an older version
            df[col] = 0 if col in FLAG_COLS else float("nan")
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["sex"] = df["is_female"].map({1: "F", 0: "M"})
    df["conditions"] = df[FLAG_COLS].apply(
        lambda row: ", ".join(LABELS[f] for f in FLAG_COLS if row[f] == 1), axis=1
    )
    if "as_of" not in df:
        df["as_of"] = ""
    return df


@st.cache_data(ttl=15)
def model_versions():
    """Champion and challenger, re-checked at most every 15 seconds so the app
    doesn't compete with training for MLflow's registry file."""
    return describe(CHAMPION), describe(CHALLENGER)


@st.cache_resource
def load_model():
    try:
        return load_latest_model()
    except Exception as e:
        return None, str(e)


def condition_mask(df, choice):
    if choice == ALL_PATIENTS:
        return pd.Series(True, index=df.index)
    if choice == ANY_CONDITION:
        return df[FLAG_COLS].sum(axis=1) > 0
    flag = next(f for f in FLAG_COLS if LABELS[f] == choice)
    return df[flag] == 1


def risk_by_condition_chart(df):
    """Average mortality probability per condition, highest first."""
    import altair as alt

    rows = []
    for flag in FLAG_COLS:
        group = df[df[flag] == 1]
        if len(group):
            rows.append(
                {
                    "Condition": LABELS[flag],
                    "Average risk": group["mortality_probability"].mean(),
                    "Patients": len(group),
                }
            )
    if not rows:
        st.info("No chronic conditions found in the data.")
        return
    data = pd.DataFrame(rows)
    overall = df["mortality_probability"].mean()
    bars = (
        alt.Chart(data)
        .mark_bar(color="#818cf8", cornerRadiusEnd=3)
        .encode(
            x=alt.X("Average risk:Q", axis=alt.Axis(format="%", title=None)),
            y=alt.Y(
                "Condition:N", sort="-x", title=None, axis=alt.Axis(labelLimit=220)
            ),
            tooltip=[
                "Condition",
                alt.Tooltip("Average risk:Q", format=".1%"),
                "Patients",
            ],
        )
    )
    rule = (
        alt.Chart(pd.DataFrame({"x": [overall]}))
        .mark_rule(color="#94a3b8", strokeDash=[4, 4])
        .encode(x="x:Q")
    )
    st.altair_chart(bars + rule, width="stretch")
    st.caption(f"Dashed line: average for all patients ({overall:.1%}).")


def risk_band_chart(probabilities):
    bands = pd.cut(probabilities, bins=[i / 10 for i in range(11)], include_lowest=True)
    counts = bands.value_counts().sort_index()
    # Labels sort correctly as text (0-10%, 10-20%, ... 90-100%).
    counts.index = [f"{max(b.left, 0) * 100:.0f}-{b.right:.0%}" for b in counts.index]
    st.bar_chart(counts, x_label="Mortality probability", y_label="Patients")


def show_patients(df, key):
    """The patients table; returns the row clicked, or None."""
    event = st.dataframe(
        df[SHOW_COLS],
        hide_index=True,
        width="stretch",
        on_select="rerun",
        selection_mode="single-row",
        key=key,
        column_config={
            "person_id": st.column_config.NumberColumn("Patient", format="%d"),
            "age": st.column_config.NumberColumn("Age", format="%d"),
            "sex": "Sex",
            "conditions": st.column_config.TextColumn("Conditions", width="large"),
            "inpatient_visits": "Admissions",
            "er_visits": "A&E",
            "total_visits": "Visits",
            "recent_visits": "Recent visits",
            "distinct_drugs": "Drugs",
            "mortality_probability": st.column_config.ProgressColumn(
                f"{config.horizon_text()} risk",
                format="percent",
                min_value=0,
                max_value=1,
            ),
        },
    )
    rows = event.selection.rows if event and event.selection else []
    return df.iloc[rows[0]] if rows else None


def model_quality(run_id):
    """How good is the model? From its held-out test patients."""
    ev = evaluation.load(run_id)
    if ev is None:
        st.caption("Evaluation appears after the next update.")
        return
    lift = ev["top_decile_rate"] / ev["base_rate"] if ev["base_rate"] else 0
    q1, q2, q3, q4 = st.columns(4)
    q1.metric(
        f"Of the {ev['top_n']} highest-risk",
        f"{ev['top_n_deaths']} died",
        help="Test patients the model ranked highest who then died within "
        f"{config.horizon_text()}.",
    )
    q2.metric(
        "Top 10% by risk",
        f"{ev['top_decile_rate']:.1%} died",
        delta=f"{lift:.1f}x the average",
        delta_color="off",
    )
    q3.metric(
        "Predicted vs actual",
        f"{ev['mean_predicted']:.1%} vs {ev['base_rate']:.1%}",
        help="Average predicted risk against the share who actually died. Close = "
        "the percentages can be read literally.",
    )
    q4.metric(
        "AUC",
        f"{ev['auc']:.2f}" if ev["auc"] is not None else "-",
        help="How well it ranks patients: 0.5 = guessing, 1.0 = perfect.",
    )
    cal = pd.DataFrame(ev["calibration"]).melt(
        id_vars=["band", "patients"],
        value_vars=["predicted", "actual"],
        var_name="what",
        value_name="rate",
    )
    cal["Risk band"] = "Band " + cal["band"].astype(str)
    import altair as alt

    chart = (
        alt.Chart(cal)
        .mark_bar()
        .encode(
            x=alt.X(
                "Risk band:N",
                title="Patients grouped by predicted risk, low to high",
                axis=alt.Axis(labelAngle=0),
            ),
            xOffset="what:N",
            y=alt.Y(
                "rate:Q",
                axis=alt.Axis(format="%"),
                title=f"Died within {config.horizon_text()}",
            ),
            color=alt.Color(
                "what:N",
                scale=alt.Scale(
                    domain=["predicted", "actual"], range=["#818cf8", "#34d399"]
                ),
                legend=alt.Legend(title=None, orient="top"),
            ),
            tooltip=[
                "Risk band",
                "what",
                alt.Tooltip("rate:Q", format=".1%"),
                "patients",
            ],
        )
    )
    st.altair_chart(chart, width="stretch")
    st.caption(
        f"Measured on {ev['test_patients']:,} patients the model never saw "
        f"({ev['deaths']} deaths), as of {ev.get('as_of', '?')}. Bars of similar "
        "height mean a predicted 20% really is about 1 in 5."
    )


# ---- Page ---------------------------------------------------------------------------
st.html(
    """
<style>
  #MainMenu, header[data-testid="stHeader"], footer {visibility: hidden; height: 0}
  .block-container {padding-top: 2rem; max-width: 1240px}
  html, body, [class*="css"] {font-family: Inter, 'Segoe UI', system-ui, sans-serif}
  [data-testid="stMetric"] {background: #0f172a; border: 1px solid #1e293b;
    border-radius: 12px; padding: 14px 16px}
  [data-testid="stMetricLabel"] p {color: #94a3b8; font-size: 13px}
  [data-baseweb="tab-list"] {gap: 6px}
  [data-baseweb="tab"] {font-weight: 600}
  h3 {font-weight: 650; letter-spacing: -0.01em}
  .app-head {display: flex; align-items: baseline; justify-content: space-between;
    border-bottom: 1px solid #1e293b; padding-bottom: 14px; margin-bottom: 18px}
  .app-title {font-size: 26px; font-weight: 700; color: #f8fafc;
    letter-spacing: -0.02em}
  .app-sub {font-size: 13px; color: #94a3b8; margin-top: 2px}
  .app-tag {font-size: 11px; color: #94a3b8; border: 1px solid #334155;
    border-radius: 999px; padding: 2px 10px; white-space: nowrap}
</style>
<div class="app-head">
  <div>
    <div class="app-title">Medicare Patient Mortality Risk</div>
    <div class="app-sub">Each living patient's probability of death in the next
      __HORIZON__, from CMS SynPUF records via a Bronze &rarr; Silver &rarr; Gold
      pipeline</div>
  </div>
  <div class="app-tag">Synthetic data &middot; not for clinical use</div>
</div>
""".replace(
        "__HORIZON__", config.horizon_text()
    )
)

run = st.session_state.get("run")
busy = run is not None and run.running


@st.cache_data
def model_auc(run_id):
    try:
        return mlflow.get_run(run_id).data.metrics.get("test_roc_auc")
    except Exception:
        return None


@st.fragment(run_every=1.0 if busy else None)
def pipeline_diagram():
    current = st.session_state.get("run")
    model, run_id = load_model()
    auc = model_auc(run_id) if model is not None else None
    states = pipeline_view.stage_states(current)
    running = current is not None and current.running
    if not running or "facts" not in st.session_state:
        st.session_state.facts = pipeline_view.gather_facts(auc)
        st.session_state.facts_fresh = (None, set())
    else:
        # During an update each card refreshes once, as soon as its layer is
        # finished; files still being written are left alone.
        run_key, fresh = st.session_state.get("facts_fresh", (None, set()))
        if run_key != current.started:
            fresh = set()
        for key in pipeline_view.safe_to_read(states) - fresh:
            new_auc = auc
            if key == "model":  # the model just trained, not the cached one
                champ = describe(CHAMPION)
                new_auc = champ["auc"] if champ else None
            st.session_state.facts[key] = pipeline_view.gather_stage(key, new_auc)
            fresh.add(key)
        st.session_state.facts_fresh = (current.started, fresh)
    st.html(pipeline_view.render(st.session_state.facts, states))


pipeline_diagram()
scores = load_scores()
have_scores = scores is not None and not scores.empty

if busy:
    st.info(f"Updating risk scores ({run.elapsed}). Progress is shown above.")
elif not have_scores:
    st.warning(
        "No risk scores yet. Press **Update risk scores** on **1. Update** "
        "(the first run takes a few minutes)."
    )

# In the order you use them: build the data, check it, see the results, use them.
tab_update, tab_history, tab_results, tab_explore, tab_score = st.tabs(
    [
        "1. Update",
        "2. Data check",
        "3. Results",
        "4. Explore patients",
        "5. Score a patient",
    ]
)

# ---- Results ----
with tab_results:
    if have_scores:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric(
            "Living patients scored",
            f"{len(scores):,}",
            help=f"Scored as of {scores['as_of'].iloc[0]}, the end of the data.",
        )
        m2.metric(
            f"Average {config.horizon_text()} risk",
            f"{scores['mortality_probability'].mean():.1%}",
        )
        focus = m3.selectbox(
            "Compare risk for", [LABELS[f] for f in FLAG_COLS], key="focus"
        )
        has_it = condition_mask(scores, focus)
        if has_it.any() and (~has_it).any():
            with_c = scores.loc[has_it, "mortality_probability"].mean()
            without_c = scores.loc[~has_it, "mortality_probability"].mean()
            m4.metric(
                f"Average risk: {focus.lower()} ({int(has_it.sum()):,} patients)",
                f"{with_c:.1%}",
                delta=f"{(with_c - without_c) * 100:+.1f} pts vs without",
                delta_color="inverse",
            )
        else:
            m4.metric(f"Average risk: {focus.lower()}", "-", help="No patients.")
        left, right = st.columns(2)
        with left:
            st.subheader("Risk by condition")
            risk_by_condition_chart(scores)
        with right:
            st.subheader("How risk is spread")
            risk_band_chart(scores["mortality_probability"])
        st.subheader("Highest-risk patients")
        st.caption("Click a patient to see why they scored as they did.")
        picked = show_patients(scores.head(15), key="top_table")
        if picked is not None:
            with st.container(border=True):
                patient_view.show(picked, *load_model())
        model_now, run_now = load_model()
        if model_now is not None:
            st.subheader("How good is the model?")
            model_quality(run_now)
        shap_png = os.path.join(config.reports_dir(), "shap_summary.png")
        if os.path.exists(shap_png):
            with st.expander("What drives the risk score"):
                st.image(shap_png, width=700)
    else:
        st.info("No results yet. Run **1. Update** first.")

# ---- Explore ----
with tab_explore:
    if have_scores:
        f1, f2, f3 = st.columns([2, 1, 1])
        min_prob = f1.slider(
            f"Minimum {config.horizon_text()} risk",
            0.0,
            1.0,
            0.0,  # everyone, highest risk first; never empty
            0.05,
        )
        min_age = f2.number_input("Minimum age", min_value=0, max_value=120, value=0)
        condition = f3.selectbox(
            "Condition",
            [ALL_PATIENTS, ANY_CONDITION, *[LABELS[f] for f in FLAG_COLS]],
        )
        hits = scores[
            (scores["mortality_probability"] >= min_prob)
            & (scores["age"].fillna(0) >= min_age)
            & condition_mask(scores, condition)
        ]
        st.markdown(
            f"**{len(hits):,}** of {len(scores):,} patients "
            f"({len(hits) / len(scores):.1%}) match."
        )
        st.caption("Click a patient to see why they scored as they did.")
        picked = show_patients(hits, key="explore_table")
        if picked is not None:
            with st.container(border=True):
                patient_view.show(picked, *load_model())
        st.download_button(
            "Download these patients (CSV)",
            hits.to_csv(index=False),
            file_name="high_risk_patients.csv",
            mime="text/csv",
            disabled=hits.empty,
        )
    else:
        st.info("No patients yet. Run **1. Update** first.")

# ---- Score a patient ----
with tab_score:
    model, run_id = load_model()
    if model is None:
        st.info("No trained model yet. Run **1. Update** first.")
    else:
        with st.form("score"):
            st.caption("The patient's history up to today.")
            a1, a2, a3, a4 = st.columns(4)
            age = a1.number_input("Age", min_value=0, max_value=120, value=75)
            sex = a2.selectbox("Sex", ["Female", "Male"])
            admissions = a3.number_input("Hospital admissions", min_value=0, value=0)
            er = a4.number_input("A&E visits", min_value=0, value=0)
            b1, b2, b3, b4 = st.columns(4)
            visits = b1.number_input("Visits", min_value=0, value=20)
            recent = b2.number_input("Visits in last 180 days", min_value=0, value=5)
            drugs = b3.number_input("Different drugs", min_value=0, value=5)
            history = b4.number_input("Days of history", min_value=0, value=730)
            chosen = st.multiselect(
                "Chronic conditions", [LABELS[f] for f in FLAG_COLS], default=[]
            )
            submitted = st.form_submit_button("Score patient", type="primary")
        if submitted:
            patient = {
                "age": age,
                "is_female": int(sex == "Female"),
                "inpatient_visits": admissions,
                "er_visits": er,
                "total_visits": visits,
                "recent_visits": recent,
                "distinct_drugs": drugs,
                "history_days": history,
                **{f: int(LABELS[f] in chosen) for f in FLAG_COLS},
                "condition_count": len(chosen),
            }
            row = model_input(model, pd.DataFrame([patient]))
            prob = float(model.predict_proba(row)[0][1])
            threshold = config.HIGH_RISK_THRESHOLD
            st.metric(
                f"Probability of death in the next {config.horizon_text()}",
                "under 0.1%" if prob < 0.001 else f"{prob:.1%}",
            )
            st.progress(min(prob, 1.0))
            if prob >= threshold:
                st.write(
                    f"**High risk:** at or above the {threshold:.0%} high-risk "
                    "threshold, so this patient would be on the worklist."
                )
            else:
                st.write(
                    f"Below the {threshold:.0%} high-risk threshold, "
                    "so this patient would not be on the worklist."
                )
        st.caption(f"Model run {run_id}")

# ---- Update ----
with tab_update:
    st.write(
        f"Rebuilds the data from the files in `{config.source_dir()}`, retrains "
        "the model and rescores every patient. Takes a few minutes "
        "(10-15 for the 100,000-patient data)."
    )
    b1, b2, _ = st.columns([2, 1, 3])
    start = b1.button("Update risk scores", type="primary", disabled=busy)
    stop = b2.button("Cancel", disabled=not busy)
    with st.expander("Advanced options"):
        sample = st.checkbox("Use the 3-row sample data (testing only)", disabled=busy)
        reinstall = st.checkbox("Reinstall Python packages", disabled=busy)

    champ, chall = model_versions()
    if champ:
        with st.container(border=True):
            st.markdown(
                f"**Model in use:** version {champ['version']} · AUC "
                f"{champ['auc']:.2f} · trained on data as of {champ['as_of']}"
            )
            if chall and chall["version"] > champ["version"]:
                st.markdown(
                    f"**Newer model not in use:** version {chall['version']} · AUC "
                    f"{chall['auc']:.2f}. It scored lower on the test patients, so "
                    "it wasn't switched in automatically."
                )
                if st.button(f"Use version {chall['version']} instead", disabled=busy):
                    promote(chall["version"])
                    load_model.clear()
                    model_versions.clear()
                    st.session_state.run = Run(
                        [], cmd=[sys.executable, "predict_to_db.py"]
                    )
                    st.session_state.seen_finish = False
                    st.rerun()

    if start:
        if not os.path.exists(UPDATE_SCRIPT):
            st.error(f"{os.path.basename(UPDATE_SCRIPT)} not found at {UPDATE_SCRIPT}")
        else:
            args = [
                a for a, on in (("--sample", sample), ("--reinstall", reinstall)) if on
            ]
            st.session_state.run = Run(args)
            st.session_state.seen_finish = False
            st.rerun()
    if stop:
        run.cancel()
        st.rerun()

    @st.fragment(run_every=1.0 if busy else None)
    def live_run():
        run = st.session_state.get("run")
        if run is None:
            return
        where = run.progress()
        if run.running:
            st.info(f"Running for {run.elapsed} - {where or 'starting'}")
        elif run.cancelled:
            st.warning(f"Cancelled after {run.elapsed}.")
        elif run.proc.returncode == 0:
            st.success(
                f"Updated in {run.elapsed}. Next: **2. Data check**, "
                "then **3. Results**."
            )
        else:
            st.error(
                f"Failed after {run.elapsed} at {where or 'an unknown step'}. "
                "The output below shows why."
            )
        st.code("\n".join(run.lines[-LIVE_LINES:]) or "(waiting for output…)", "text")
        with st.expander(f"Full output ({len(run.lines)} lines)"):
            st.code("\n".join(run.lines), "text")
        # When the run ends, reload scores and model, then refresh the whole page.
        if not run.running and not st.session_state.get("seen_finish"):
            st.session_state.seen_finish = True
            load_scores.clear()
            load_model.clear()
            model_auc.clear()
            model_versions.clear()
            st.rerun(scope="app")

    live_run()

# ---- History ----
with tab_history:
    recon = _query(
        config.SILVER_DB,
        'SELECT "table", bronze_rows, silver_rows, quarantined_rows, '
        "corrected_rows, reconciled FROM silver_reconciliation "
        'ORDER BY quarantined_rows DESC, corrected_rows DESC, "table"',
    )
    if recon is not None and not recon.empty:
        st.subheader("Latest data check")
        set_aside = int(recon["quarantined_rows"].sum())
        fixed = int(recon["corrected_rows"].sum())
        balanced = bool(recon["reconciled"].astype(bool).all())
        st.markdown(
            f"**{set_aside}** row(s) set aside for fixing, **{fixed}** fixed by "
            "data stewards. "
            + (
                "Every row is accounted for."
                if balanced
                else "Some tables don't add up - see below."
            )
        )
        st.dataframe(
            recon,
            hide_index=True,
            width="stretch",
            column_config={
                "table": "Table",
                "bronze_rows": "Rows loaded",
                "silver_rows": "Rows accepted",
                "quarantined_rows": "Set aside",
                "corrected_rows": "Fixed",
                "reconciled": st.column_config.CheckboxColumn("All accounted for"),
            },
        )
        st.subheader("Past updates")
    history = _query(
        config.run_history_db(),
        "SELECT run_id, started_at, duration_seconds, status, failed_step, "
        "gold_patients, tables_reconciled, tables_total, rows_quarantined "
        "FROM pipeline_runs ORDER BY run_id DESC LIMIT 30",
    )
    if history is None or history.empty:
        st.info("Nothing to check yet. Run **1. Update** first.")
    else:
        ok = (history["status"] == "success").sum()
        st.caption(f"Last {len(history)} data builds: {ok} succeeded.")
        st.dataframe(history, hide_index=True, width="stretch")
