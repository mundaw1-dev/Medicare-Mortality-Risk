# evaluation.py
"""How good is the model, in terms a clinician would use.

Computed on the held-out test patients after every training run, saved to
data/reports/evaluations/<run_id>.json (and logged to MLflow), and shown in the
app under Results -> How good is the model?
"""

import json
import os

import numpy as np
import pandas as pd
from sklearn.metrics import brier_score_loss, roc_auc_score

import config

TOP_N = config.TOP_N_FLAGGED  # "of the N flagged as highest risk, how many died?"
BANDS = 5  # calibration: patients split into this many equal-sized risk bands


def evaluate(y_true, y_proba):
    y = pd.Series(np.asarray(y_true), name="died").reset_index(drop=True)
    p = pd.Series(np.asarray(y_proba, dtype=float), name="risk")
    n = len(y)
    top_n = min(TOP_N, n)
    top = p.sort_values(ascending=False).index[:top_n]
    decile = p.sort_values(ascending=False).index[: max(1, n // 10)]

    # Calibration: within each risk band, does predicted risk match what happened?
    bands = pd.qcut(p.rank(method="first"), q=min(BANDS, n), labels=False)
    calibration = [
        {
            "band": int(b) + 1,
            "patients": int((bands == b).sum()),
            "predicted": float(p[bands == b].mean()),
            "actual": float(y[bands == b].mean()),
        }
        for b in sorted(bands.unique())
    ]
    return {
        "test_patients": n,
        "deaths": int(y.sum()),
        "auc": float(roc_auc_score(y, p)) if y.nunique() > 1 else None,
        "brier": float(brier_score_loss(y, p)),
        "base_rate": float(y.mean()),
        "mean_predicted": float(p.mean()),
        "top_n": top_n,
        "top_n_deaths": int(y[top].sum()),
        "top_decile_rate": float(y[decile].mean()),
        "calibration": calibration,
    }


def summary_lines(ev):
    lift = ev["top_decile_rate"] / ev["base_rate"] if ev["base_rate"] else 0
    return [
        f"Test patients: {ev['test_patients']:,}, of whom {ev['deaths']} died "
        f"within {config.horizon_text()} ({ev['base_rate']:.1%}).",
        f"Of the {ev['top_n']} flagged as highest risk, {ev['top_n_deaths']} died.",
        f"Top 10% by risk: {ev['top_decile_rate']:.1%} died - {lift:.1f}x average.",
        f"Average predicted risk {ev['mean_predicted']:.1%} vs actual "
        f"{ev['base_rate']:.1%} (should be close).",
        "AUC: " + (f"{ev['auc']:.3f}" if ev["auc"] is not None else "n/a"),
    ]


def evaluations_dir():
    return os.path.join(config.reports_dir(), "evaluations")


def save(run_id, ev, extra=None):
    os.makedirs(evaluations_dir(), exist_ok=True)
    path = os.path.join(evaluations_dir(), f"{run_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, **(extra or {}), **ev}, f, indent=2)
    return path


def load(run_id):
    path = os.path.join(evaluations_dir(), f"{run_id}.json")
    if not run_id or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)
