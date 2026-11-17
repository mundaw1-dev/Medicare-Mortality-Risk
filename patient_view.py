# patient_view.py
"""One patient in detail: who they are, why the model scored them as it did, and
their history. Shown in the app when a patient is clicked in a table."""

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

import config
import db
import explain
from conditions import CONDITIONS

VISIT_TYPES = {9201: "Hospital admission", 9203: "A&E", 9202: "Outpatient"}


def contributions(model, run_id, row):
    return explain.contributions(model, run_id, row)


def _describe(feature, value):
    return explain.describe(feature, value)


def _query(sql, params):
    return db.query_file(config.SILVER_DB, sql, list(params))


def show(patient, model, run_id):
    """patient: one row of the scores table (a Series)."""
    pid = int(patient["person_id"])
    risk = float(patient["mortality_probability"])
    age = patient.get("age")
    who = ", ".join(
        p
        for p in (
            f"age {age:.0f}" if pd.notna(age) else "",
            {1: "female", 0: "male"}.get(patient.get("is_female"), ""),
        )
        if p
    )
    st.markdown(f"### Patient {pid}" + (f" · {who}" if who else ""))
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(f"Risk of death in the next {config.horizon_text()}", f"{risk:.1%}")
    c2.metric("Hospital admissions", f"{patient.get('inpatient_visits', 0):.0f}")
    c3.metric("Visits", f"{patient.get('total_visits', 0):.0f}")
    c4.metric("Chronic conditions", f"{patient.get('condition_count', 0):.0f}")
    st.caption(f"Conditions: {patient.get('conditions') or 'none recorded'}")

    left, right = st.columns([1, 1])
    with left:
        st.markdown("**Why this score**")
        if model is None:
            st.info("No trained model yet.")
        else:
            contrib, base = contributions(
                model,
                run_id,
                patient.to_frame().T.apply(pd.to_numeric, errors="coerce"),
            )
            contrib["what"] = [
                _describe(f, v) for f, v in zip(contrib["feature"], contrib["value"])
            ]
            top = contrib.reindex(
                contrib["points"].abs().sort_values(ascending=False).index
            ).head(8)
            top["direction"] = np.where(
                top["points"] >= 0, "raises risk", "lowers risk"
            )
            chart = (
                alt.Chart(top)
                .mark_bar(cornerRadiusEnd=3)
                .encode(
                    x=alt.X("points:Q", title="Percentage points"),
                    y=alt.Y(
                        "what:N",
                        sort=alt.EncodingSortField(
                            "points", op="sum", order="descending"
                        ),
                        title=None,
                        axis=alt.Axis(labelLimit=240),
                    ),
                    color=alt.Color(
                        "direction:N",
                        scale=alt.Scale(
                            domain=["raises risk", "lowers risk"],
                            range=["#f87171", "#34d399"],
                        ),
                        legend=alt.Legend(title=None, orient="bottom"),
                    ),
                    tooltip=["what", alt.Tooltip("points:Q", format="+.1f")],
                )
            )
            st.altair_chart(chart, width="stretch")
            st.caption(
                f"Starts from the average risk ({base:.1%}); each bar is how much that "
                f"input moves this patient's risk. Together they give {risk:.1%}."
            )

    with right:
        st.markdown("**History**")
        visits = _query(
            "SELECT visit_start_date, visit_concept_id FROM visit_occurrence "
            "WHERE person_id = ?",
            (pid,),
        )
        if visits is not None and not visits.empty:
            from features import _dates

            visits["date"] = _dates(visits["visit_start_date"])
            visits["quarter"] = visits["date"].dt.to_period("Q").astype(str)
            visits["type"] = visits["visit_concept_id"].map(VISIT_TYPES).fillna("Other")
            counts = (
                visits.groupby(["quarter", "type"]).size().reset_index(name="visits")
            )
            chart = (
                alt.Chart(counts)
                .mark_bar()
                .encode(
                    x=alt.X("quarter:N", title=None),
                    y=alt.Y("visits:Q", title="Visits"),
                    color=alt.Color(
                        "type:N",
                        scale=alt.Scale(
                            domain=["Hospital admission", "A&E", "Outpatient", "Other"],
                            range=["#f87171", "#fbbf24", "#818cf8", "#64748b"],
                        ),
                        legend=alt.Legend(title=None, orient="bottom"),
                    ),
                    tooltip=["quarter", "type", "visits"],
                )
            )
            st.altair_chart(chart, width="stretch")
        else:
            st.caption("No visits recorded.")

        conds = _query(
            "SELECT condition_start_date, condition_source_value FROM "
            "condition_occurrence WHERE person_id = ?",
            (pid,),
        )
        if conds is not None and not conds.empty:
            from features import _dates

            conds["date"] = _dates(conds["condition_start_date"])
            code = (
                conds["condition_source_value"]
                .astype("string")
                .str.replace(".", "", regex=False)
            )
            rows = []
            for key, (label, prefixes) in CONDITIONS.items():
                hit = conds[code.str.startswith(prefixes).fillna(False)]
                if len(hit):
                    rows.append(
                        {
                            "Condition": label,
                            "First recorded": hit["date"].min().date(),
                            "Times recorded": len(hit),
                        }
                    )
            if rows:
                st.dataframe(
                    pd.DataFrame(rows).sort_values("First recorded"),
                    hide_index=True,
                    width="stretch",
                )
            st.caption(f"{len(conds):,} diagnoses recorded in total.")
