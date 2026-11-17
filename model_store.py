# model_store.py
"""Where the mortality model lives in MLflow, and which one is in use.

Every training run registers its model as a new version of REGISTERED_MODEL in
MLflow's model registry. The version carrying the "champion" alias is the one
scoring, the app and the API use. A new version becomes champion automatically
when there is none yet, when the training data changed (different as-of date or
inputs, so the old one can't be compared), or when it scores at least as well on
the test patients. Otherwise it's kept as "challenger", and someone can promote it
deliberately from the app (Update tab) or with:  python model_store.py promote <v>

MLflow keeps its tracking store in the current folder, so run these scripts from
the project folder (the .bat files do this).
"""

import sys
import time

import mlflow
import mlflow.sklearn
from mlflow.tracking import MlflowClient

from features import FEATURES, LABEL, NUMERIC_FEATURES  # noqa: F401

EXPERIMENT_NAME = "synpuf_mortality_optimization"
FINAL_RUN_NAME = "final_optimized_random_forest"
REGISTERED_MODEL = "synpuf_mortality"
CHAMPION, CHALLENGER = "champion", "challenger"
# Inputs: age, sex, visit/admission/drug counts and the chronic-condition flags,
# all built from before the as-of date (features.py).
FEATURE_COLS = FEATURES


def model_features(model):
    """The columns a trained model expects (its own list if it has one)."""
    return list(getattr(model, "feature_names_in_", FEATURE_COLS))


def model_input(model, df):
    """df's columns in the model's order; a column the model expects but df
    lacks is left blank, and the model's imputer fills it in."""
    return df.reindex(columns=model_features(model))


# ---- Registry -------------------------------------------------------------------
def _retry(action, attempts=6, pause=2.0):
    """MLflow keeps its registry in a small SQLite file; if the app happens to be
    reading it at the same moment, a write can briefly fail. Try again."""
    for attempt in range(attempts):
        try:
            return action()
        except Exception as e:
            if "locked" not in str(e).lower() or attempt == attempts - 1:
                raise
            time.sleep(pause)


def _version(alias):
    try:
        return MlflowClient().get_model_version_by_alias(REGISTERED_MODEL, alias)
    except Exception:
        return None


def describe(alias):
    """Facts about the version carrying an alias, or None."""
    mv = _version(alias)
    if mv is None:
        return None
    run = MlflowClient().get_run(mv.run_id)
    return {
        "version": int(mv.version),
        "run_id": mv.run_id,
        "auc": run.data.metrics.get("test_roc_auc"),
        "as_of": run.data.params.get("as_of"),
        "n_features": run.data.params.get("n_features"),
        "trained": run.info.start_time,
    }


def register(run_id, model_uri=None):
    """Register a run's model; make it champion if it should be. Returns a
    one-line explanation of what happened."""
    client = MlflowClient()
    mv = _retry(
        lambda: mlflow.register_model(
            model_uri or f"runs:/{run_id}/model", REGISTERED_MODEL
        )
    )
    new = describe_run(run_id)
    old = describe(CHAMPION)
    if old is None:
        reason = "first model"
    elif (old["as_of"], old["n_features"]) != (new["as_of"], new["n_features"]):
        reason = "training data or inputs changed"
    elif (new["auc"] or 0) >= (old["auc"] or 0):
        reason = (
            f"AUC {new['auc']:.3f} vs {old['auc']:.3f} for version {old['version']}"
        )
    else:
        _retry(
            lambda: client.set_registered_model_alias(
                REGISTERED_MODEL, CHALLENGER, mv.version
            )
        )
        return (
            f"Version {mv.version} kept as challenger: AUC {new['auc']:.3f} is below "
            f"the champion's {old['auc']:.3f} (version {old['version']}). "
            "Promote it from the app's Update tab if you want to use it."
        )
    promote(mv.version)
    return f"Version {mv.version} is now the champion ({reason})."


def describe_run(run_id):
    run = MlflowClient().get_run(run_id)
    return {
        "auc": run.data.metrics.get("test_roc_auc"),
        "as_of": run.data.params.get("as_of"),
        "n_features": run.data.params.get("n_features"),
    }


def promote(version):
    client = MlflowClient()
    _retry(
        lambda: client.set_registered_model_alias(
            REGISTERED_MODEL, CHAMPION, str(version)
        )
    )
    challenger = _version(CHALLENGER)  # an older challenger is no longer of interest
    if challenger is not None and int(challenger.version) <= int(version):
        _retry(
            lambda: client.delete_registered_model_alias(REGISTERED_MODEL, CHALLENGER)
        )


# ---- Loading --------------------------------------------------------------------
def latest_model_run_id():
    """Newest finished final-model run (used only before anything is registered)."""
    runs = mlflow.search_runs(
        experiment_names=[EXPERIMENT_NAME],
        filter_string=(
            f"tags.mlflow.runName = '{FINAL_RUN_NAME}' "
            "and attributes.status = 'FINISHED'"
        ),
        order_by=["start_time DESC"],
        max_results=1,
    )
    if runs.empty:
        raise RuntimeError(
            f"No finished '{FINAL_RUN_NAME}' run in MLflow experiment "
            f"'{EXPERIMENT_NAME}'. Run an update first."
        )
    return runs.iloc[0].run_id


def load_latest_model():
    """Return (model, run_id) for the model in use: the registry's champion, or
    for older setups with nothing registered yet, the newest run."""
    champion = _version(CHAMPION)
    if champion is not None:
        model = mlflow.sklearn.load_model(f"models:/{REGISTERED_MODEL}@{CHAMPION}")
        return model, champion.run_id
    run_id = latest_model_run_id()
    return mlflow.sklearn.load_model(f"runs:/{run_id}/model"), run_id


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "promote":
        promote(sys.argv[2])
        print(f"Version {sys.argv[2]} is now the champion. Rescore: run an update.")
    else:
        for alias in (CHAMPION, CHALLENGER):
            print(f"{alias:>10}: {describe(alias)}")
