# train_model.py
import os
import pandas as pd
import numpy as np
import config
from sklearn.model_selection import train_test_split
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import classification_report, roc_auc_score, confusion_matrix
from sklearn.pipeline import Pipeline
from sklearn.impute import SimpleImputer

def train_mortality_model():
    print("Loading Gold layer patient summary dataset...")
    parquet_path = os.path.join(config.DATA_DIR, "patient_summary.parquet")
    
    if not os.path.exists(parquet_path):
        raise FileNotFoundError(f"Gold Parquet file not found at {parquet_path}. Run build_gold.py first.")
    
    df = pd.read_parquet(parquet_path)
    print(f"Loaded {len(df):,} patient records.")

    # 1. Feature Engineering
    df['first_observation_date'] = pd.to_datetime(df['first_observation_date'], errors='coerce')
    df['last_observation_date'] = pd.to_datetime(df['last_observation_date'], errors='coerce')
    
    # Calculate observation duration in days
    df['observation_span_days'] = (df['last_observation_date'] - df['first_observation_date']).dt.days.fillna(0)

    # Define feature columns and target
    feature_cols = [
        'total_visits',
        'distinct_facilities_visited',
        'observation_span_days'
    ]
    target_col = 'has_recorded_death'

    X = df[feature_cols]
    y = df[target_col]

    print(f"Class distribution:\n{y.value_counts(normalize=True)}")

    # 2. Train / Test Split
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.2, random_state=42, stratify=y if y.nunique() > 1 else None
    )

    # 3. Model Pipeline with Imputation & Random Forest Classifier
    pipeline = Pipeline([
        ('imputer', SimpleImputer(strategy='median')),
        ('classifier', RandomForestClassifier(n_estimators=100, random_state=42, class_weight='balanced'))
    ])

    print("Training Random Forest Classifier...")
    pipeline.fit(X_train, y_train)

    # 4. Evaluation
    y_pred = pipeline.predict(X_test)
    y_proba = pipeline.predict_proba(X_test)[:, 1] if len(np.unique(y_test)) > 1 else [0.0] * len(y_test)

    print("\n--- Model Evaluation Report ---")
    print(classification_report(y_test, y_pred, zero_division=0))
    
    if len(np.unique(y_test)) > 1:
        roc_auc = roc_auc_score(y_test, y_proba)
        print(f"ROC-AUC Score: {roc_auc:.4f}")
    
    print("\nConfusion Matrix:")
    print(confusion_matrix(y_test, y_pred))

if __name__ == "__main__":
    train_mortality_model()