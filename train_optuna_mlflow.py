# train_optuna_mlflow.py
import hashlib
import os
import time

import joblib
import matplotlib

matplotlib.use("Agg")  # no display needed; also works under Task Scheduler
import matplotlib.pyplot as plt  # noqa: E402
import mlflow  # noqa: E402
import mlflow.sklearn  # noqa: E402
import optuna  # noqa: E402
import pandas as pd  # noqa: E402
import shap  # noqa: E402
from sklearn.ensemble import RandomForestClassifier  # noqa: E402
from sklearn.impute import SimpleImputer  # noqa: E402
from sklearn.model_selection import (  # noqa: E402
    StratifiedKFold,
    cross_val_score,
    train_test_split,
)
from sklearn.pipeline import Pipeline  # noqa: E402

import config  # noqa: E402
import evaluation  # noqa: E402
from model_store import (  # noqa: E402
    EXPERIMENT_NAME,
    FEATURE_COLS,
    FINAL_RUN_NAME,
    LABEL,
    register,
)

optuna.logging.set_verbosity(optuna.logging.WARNING)

TARGET_COL = LABEL  # died within the prediction window (features.py)
N_TRIALS = int(os.getenv("OPTUNA_TRIALS", config.OPTUNA_TRIALS))  # tests use fewer
TUNE_ROWS = config.TUNING_SAMPLE_PATIENTS
RANDOM_SEED = 42  # splits, tuning and the forest all use it


def _load_features():
    parquet_path = os.path.join(config.DATA_DIR, "model_training.parquet")
    if not os.path.exists(parquet_path):
        raise FileNotFoundError(
            f"Training table not found at {parquet_path}. Run build_gold.py first."
        )
    df = pd.read_parquet(parquet_path)
    as_of = df["as_of"].iloc[0] if len(df) else "n/a"
    fingerprint = _fingerprint(df)
    print(
        f"Loaded {len(df):,} patients as of {as_of}; predicting death in the "
        f"following {config.horizon_text()} from history before that date."
    )
    return df[FEATURE_COLS], df[TARGET_COL], as_of, fingerprint


def _fingerprint(df):
    """Short hash of the whole training table (patients, inputs and outcome).
    Two models are only compared on test AUC when they were trained on the same
    table; any change to the source data changes this."""
    cols = [c for c in ["person_id", *FEATURE_COLS, TARGET_COL] if c in df]
    table = df[cols]
    if "person_id" in table:
        table = table.sort_values("person_id")
    hashed = pd.util.hash_pandas_object(table, index=False).values
    return hashlib.sha256(hashed.tobytes()).hexdigest()[:16]


def _build_model(params):
    return Pipeline(
        [
            ("imputer", SimpleImputer(strategy="median")),
            ("classifier", RandomForestClassifier(**params)),
        ]
    )


def _positive_class_shap(shap_values):
    """SHAP values for class 1, whatever format this shap version returns."""
    if isinstance(shap_values, list):  # older shap: one array per class
        return shap_values[1]
    if shap_values.ndim == 3:  # newer shap: (rows, features, classes)
        return shap_values[:, :, 1]
    return shap_values


SHAP_SAMPLE = config.SHAP_SAMPLE_PATIENTS


def _save_shap_plot(final_model, X_test):
    print("Calculating SHAP feature importance values...")
    if len(X_test) > SHAP_SAMPLE:
        X_test = X_test.sample(SHAP_SAMPLE, random_state=RANDOM_SEED)
    imputer = final_model.named_steps["imputer"]
    classifier = final_model.named_steps["classifier"]
    X_test_imputed = pd.DataFrame(
        imputer.transform(X_test), columns=FEATURE_COLS, index=X_test.index
    )

    explainer = shap.TreeExplainer(classifier)
    shap_values = _positive_class_shap(explainer.shap_values(X_test_imputed))

    os.makedirs(config.reports_dir(), exist_ok=True)
    shap_plot_path = os.path.join(config.reports_dir(), "shap_summary.png")
    plt.figure(figsize=(8, 6))
    shap.summary_plot(shap_values, X_test_imputed, show=False)
    plt.savefig(shap_plot_path, bbox_inches="tight")
    plt.close("all")

    mlflow.log_artifact(shap_plot_path)
    print(f"SHAP summary plot logged to MLflow and saved to {shap_plot_path}")


def train_with_mlflow_optuna():
    print("Loading the model training table from Gold...")
    X, y, as_of, fingerprint = _load_features()
    if y.nunique() < 2:
        raise ValueError(
            f"'{TARGET_COL}' has only one class; cannot train a classifier."
        )
    print(f"Positive class rate: {y.mean():.1%} ({int(y.sum())} of {len(y)})")

    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=config.TEST_SHARE, random_state=RANDOM_SEED, stratify=y
    )
    # Tuning tries many settings, so on big data it uses a sample; the final
    # model is still trained on every training patient.
    X_tune, y_tune = X_train, y_train
    if len(X_train) > TUNE_ROWS:
        X_tune, _, y_tune, _ = train_test_split(
            X_train,
            y_train,
            train_size=TUNE_ROWS,
            random_state=RANDOM_SEED,
            stratify=y_train,
        )
        print(f"Tuning on a sample of {TUNE_ROWS:,} of {len(X_train):,} patients.")

    mlflow.set_experiment(EXPERIMENT_NAME)
    cv = StratifiedKFold(n_splits=3, shuffle=True, random_state=RANDOM_SEED)

    def objective(trial):
        params = {
            "n_estimators": trial.suggest_int("n_estimators", 50, 300, step=50),
            "max_depth": trial.suggest_int("max_depth", 3, 25),
            "min_samples_split": trial.suggest_int("min_samples_split", 2, 10),
            "min_samples_leaf": trial.suggest_int("min_samples_leaf", 1, 8),
            "max_features": trial.suggest_categorical(
                "max_features", ["sqrt", "log2", None]
            ),
            # No class weighting: weighting deaths up would push every probability
            # up, so "20%" would no longer mean about 1 in 5.
            "class_weight": None,
            "random_state": RANDOM_SEED,
            "n_jobs": -1,
        }
        # Errors are not swallowed: a broken trial should fail the run.
        scores = cross_val_score(
            _build_model(params), X_tune, y_tune, cv=cv, scoring="roc_auc"
        )
        return scores.mean()

    print(f"\nStarting Optuna Optimization with MLflow tracking ({N_TRIALS} trials)...")
    # Seeded so the same data always gives the same settings, model and AUC; a
    # change in AUC then means the data or the code changed, not luck.
    study = optuna.create_study(
        direction="maximize",
        study_name=EXPERIMENT_NAME,
        sampler=optuna.samplers.TPESampler(seed=RANDOM_SEED),
    )
    started = time.monotonic()

    def report_trial(study, trial):
        # One MLflow run per trial, in the same experiment as the final model.
        with mlflow.start_run(run_name=f"trial_{trial.number}"):
            mlflow.log_params(trial.params)
            mlflow.log_metric("roc_auc", trial.value)
        print(
            f"({trial.number + 1}/{N_TRIALS}) Trial: AUC {trial.value:.3f}, "
            f"best so far {study.best_value:.3f} "
            f"({time.monotonic() - started:.0f}s elapsed)",
            flush=True,
        )

    study.optimize(objective, n_trials=N_TRIALS, callbacks=[report_trial])

    with mlflow.start_run(run_name=FINAL_RUN_NAME) as run:
        best_params = {**study.best_params, "random_state": RANDOM_SEED, "n_jobs": -1}
        mlflow.log_params(best_params)
        mlflow.log_params(
            {
                "as_of": as_of,
                "horizon_days": config.PREDICTION_HORIZON_DAYS,
                "n_features": X.shape[1],
                "data_fingerprint": fingerprint,
                "n_patients": len(X),
            }
        )
        mlflow.log_metric("best_cv_roc_auc", study.best_value)

        final_model = _build_model(best_params)
        final_model.fit(X_train, y_train)

        model_dir = os.path.join(config.DATA_DIR, "models")
        os.makedirs(model_dir, exist_ok=True)
        joblib_path = os.path.join(model_dir, "mortality_model.pkl")
        joblib.dump(final_model, joblib_path)
        print(f"Standalone model saved via joblib at: {joblib_path}")

        _save_shap_plot(final_model, X_test)

        y_proba = final_model.predict_proba(X_test)[:, 1]
        ev = evaluation.evaluate(y_test, y_proba)
        mlflow.log_metrics(
            {
                "test_roc_auc": ev["auc"] or 0.5,
                "brier_score": ev["brier"],
                "base_death_rate": ev["base_rate"],
                "mean_predicted_risk": ev["mean_predicted"],
                "top_decile_death_rate": ev["top_decile_rate"],
                "top_n_deaths": ev["top_n_deaths"],
                "test_deaths": ev["deaths"],
            }
        )
        ev_path = evaluation.save(
            run.info.run_id, ev, {"as_of": as_of, "cv_auc": study.best_value}
        )
        mlflow.log_artifact(ev_path)
        print("\nHow good is the model (held-out test patients):")
        for line in evaluation.summary_lines(ev):
            print(f"  {line}")

        info = mlflow.sklearn.log_model(
            final_model, name="model", serialization_format="cloudpickle"
        )
        print(f"\n[MLflow] Model successfully logged to run ID: {run.info.run_id}")
    print(register(run.info.run_id, info.model_uri))


if __name__ == "__main__":
    train_with_mlflow_optuna()
