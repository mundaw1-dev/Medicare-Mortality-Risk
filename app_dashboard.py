# app_dashboard.py
import pandas as pd
import streamlit as st
import config
import db

st.set_page_config(
    page_title="Medicare Patient Mortality Risk",
    page_icon="🩺",
    layout="wide",
)

st.title("🩺 Medicare Patient Mortality Risk")
st.subheader("Cohort explorer")
st.markdown(
    "Find the patients most likely to die: filter by mortality probability and "
    "number of visits. Scores come from the latest model run (synthetic Medicare "
    "data, not for clinical use)."
)


@st.cache_data
def load_risk_data():
    df = db.query_file(config.GOLD_DB, "SELECT * FROM patient_risk_scores")
    return pd.DataFrame() if df is None else df


df_risk = load_risk_data()

if df_risk.empty:
    st.warning(
        "⚠️ No risk scores yet. Run MAIN.BAT (or press Update risk scores in "
        "app.bat) first."
    )
else:
    # Sidebar Filters
    st.sidebar.header("🔍 Filter patients")
    risk_threshold = st.sidebar.slider(
        "Minimum mortality probability", 0.0, 1.0, config.HIGH_RISK_THRESHOLD, 0.05
    )
    min_visits = st.sidebar.number_input("Minimum total visits", min_value=0, value=1)

    filtered_df = df_risk[
        (df_risk["mortality_probability"] >= risk_threshold)
        & (df_risk["total_visits"] >= min_visits)
    ]

    # Top Metric Cards
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Patients scored", f"{len(df_risk):,}")
    col2.metric("Patients matching filters", f"{len(filtered_df):,}")
    col3.metric(
        "Share matching filters",
        f"{(len(filtered_df) / len(df_risk) * 100):.1f}%" if len(df_risk) > 0 else "0%",
    )
    col4.metric(
        "Average mortality probability",
        f"{df_risk['mortality_probability'].mean():.2%}",
    )

    st.markdown("---")

    # Visualizations
    col_chart, col_stats = st.columns([2, 1])

    with col_chart:
        st.subheader("📊 How risk is spread across patients")
        bands = pd.cut(
            df_risk["mortality_probability"], bins=[i / 10 for i in range(11)]
        )
        counts = bands.value_counts().sort_index()
        # Labels sort correctly as text (0-10%, 10-20%, ... 90-100%).
        counts.index = [f"{b.left * 100:.0f}-{b.right:.0%}" for b in counts.index]
        st.bar_chart(counts, x_label="Mortality probability", y_label="Patients")

    with col_stats:
        st.subheader("📌 Summary")
        st.write(
            f"Showing patients with ≥ **{min_visits}** visits and "
            f"≥ **{risk_threshold*100:.0f}%** mortality probability."
        )
        st.write(f"Highest risk: **{df_risk['mortality_probability'].max():.2%}**")
        st.write(f"Median visits: **{df_risk['total_visits'].median():.0f}**")

    st.markdown("---")
    st.subheader("🚨 Highest-risk patients")
    st.dataframe(
        filtered_df.sort_values(by="mortality_probability", ascending=False),
        use_container_width=True,
    )
