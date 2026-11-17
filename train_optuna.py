# predict.py
import os
import pandas as pd
import numpy as np
import mlflow
import mlflow.sklearn
import config

def run_inference():
    print("Loading new patient records for scoring...")
    parquet_path = os.path.join(config.DATA_DIR, "patient_summary.parquet")
    
    if not os.path.exists(parquet_path):
        raise FileNotFoundError(f"Patient data not found at {parquet_path}.")
    
    df = pd.read_parquet(parquet_path)
    
    # Simulate selecting a batch of new/unseen patients (e.g., first 10 rows)
    df_new = df.head(10).copy()
    
    # Re-apply feature engineering matching training pipeline
    df_new['first_observation_date'] = pd.to_datetime(df_new['first_observation_date'], errors='coerce')
    df_new['last_observation_date'] = pd.to_datetime(df_new['last_observation_date'], errors='coerce')
    df_new['observation_span_days'] = (df_new['last_observation_date'] - df_new['first_observation_date']).dt.days.fillna(0)

    feature_cols = ['total_visits', 'distinct_facilities_visited', 'observation_span_days']
    X_new = df_new[feature_cols]

    # 1. Locate the latest MLflow run in the experiment
    mlflow.set_experiment("synpuf_mortality_optimization")
    client = mlflow.tracking.MlflowClient()
    experiment = client.get_experiment_by_name("synpuf_mortality_optimization")
    
    runs = client.search_runs(
        experiment_ids=[experiment.experiment_id],
        filter_string="",
        order_by=["attribute.start_time DESC"],
        max_results=1
    )

    if not runs:
        raise RuntimeError("No trained MLflow runs found. Run train_optuna_mlflow.py first.")

    latest_run_id = runs[0].info.run_id
    model_uri = f"runs:/{latest_run_id}/model"

    print(f"Loading MLflow model artifact from run ID: {latest_run_id}...")
    loaded_model = mlflow.sklearn.load_model(model_uri)

    # 2. Generate Predictions
    print("Generating predictions...")
    predictions = loaded_model.predict(X_new)
    probabilities = loaded_model.predict_proba(X_new)[:, 1]  # Probability of mortality (class 1)

    # 3. Compile Results
    df_new['predicted_mortality'] = predictions
    df_new['mortality_probability'] = np.round(probabilities, 4)

    print("\n--- Inference Results ---")
    output_cols = ['person_id', 'total_visits', 'distinct_facilities_visited', 'predicted_mortality', 'mortality_probability']
    print(df_new[output_cols].to_string(index=False))

    # Optional: Save scored results to Gold database or CSV
    scored_csv_path = os.path.join(config.reports_dir(), "scored_patients.csv")
    os.makedirs(config.reports_dir(), exist_ok=True)
    df_new[output_cols].to_csv(scored_csv_path, index=False)
    print(f"\nScored patient results saved to: {scored_csv_path}")

if __name__ == "__main__":
    run_inference()