# predict_to_db.py
import os

import numpy as np

import config
import db
from model_store import load_latest_model, model_input


def score_and_export_to_gold():
    """Score every living patient: probability of death in the prediction window,
    from all their history up to the end of the data (features.py)."""
    print("Loading patient features from the Gold database...")
    if not os.path.exists(config.GOLD_DB):
        raise FileNotFoundError(
            f"Gold database not found at {config.GOLD_DB}. Run build_gold.py first."
        )

    conn_gold = db.connect(config.GOLD_DB)
    try:
        df = db.read(conn_gold, "SELECT * FROM patient_features")
        if df.empty:
            print("No living patients to score.")
            return

        model, run_id = load_latest_model()
        print(f"Loaded model from run ID: {run_id}")

        X = model_input(model, df)
        probs = model.predict_proba(X)[:, 1]
        df["mortality_probability"] = np.round(probs, 4)
        # 1 = at or above the high-risk threshold (model.predict would use 50%).
        df["predicted_mortality"] = (probs >= config.HIGH_RISK_THRESHOLD).astype(int)
        df["model_run_id"] = run_id

        output_table = "patient_risk_scores"
        db.write(conn_gold, df, output_table)
    finally:
        conn_gold.close()

    print(
        f"\nScored {len(df):,} living patients (risk of death in the next "
        f"{config.horizon_text()}, "
        f"as of {df['as_of'].iloc[0]}) into table '{output_table}' in:\n"
        f"{config.GOLD_DB}"
    )


if __name__ == "__main__":
    score_and_export_to_gold()
