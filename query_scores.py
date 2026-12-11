# query_scores.py
import os

import config
import db


def query_gold_risk_scores():
    if not os.path.exists(config.GOLD_DB):
        print(f"Gold database not found at {config.GOLD_DB}.")
        return

    # Top 10 living patients by risk of death in the prediction window.
    df_top_risk = db.query_file(
        config.GOLD_DB,
        """
        SELECT
            person_id,
            age,
            inpatient_visits,
            total_visits,
            condition_count,
            mortality_probability
        FROM patient_risk_scores
        ORDER BY mortality_probability DESC
        LIMIT 10
        """,
    )

    print("\n========================================================")
    print(f"   TOP 10 HIGH-RISK PATIENTS ({config.horizon_text()} risk, GOLD)")
    print("========================================================")
    if df_top_risk is not None and not df_top_risk.empty:
        print(df_top_risk.to_string(index=False))
    else:
        print("No records found in 'patient_risk_scores'. Run an update first.")
    print("========================================================\n")


if __name__ == "__main__":
    query_gold_risk_scores()
