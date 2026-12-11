# explain.py
"""Why the model gave a patient their score, in plain words.

Each input's push on the risk is measured with SHAP, in percentage points. The
pushes start from the average risk and add up to the patient's risk. Used by
the app (patient_view.py) and the API (app_api.py).
"""

import threading

import numpy as np
import pandas as pd

from conditions import FLAG_COLS, LABELS
from model_store import NUMERIC_FEATURES, model_input

FEATURE_LABELS = {**NUMERIC_FEATURES, "is_female": "Sex", **LABELS}

_explainers = {}
_lock = threading.Lock()


def _explainer(run_id, model):
    with _lock:
        if run_id not in _explainers:
            import shap

            _explainers.clear()  # keep only the model in use
            _explainers[run_id] = shap.TreeExplainer(model.named_steps["classifier"])
        return _explainers[run_id]


def contributions_many(model, run_id, frame):
    """(points, values, base): points and values are DataFrames with one row
    per patient and one column per input; base is the average risk (0-1)."""
    x = model_input(model, frame)
    xi = model.named_steps["imputer"].transform(x)
    explainer = _explainer(run_id, model)
    sv = explainer.shap_values(xi)
    if isinstance(sv, list):  # older shap: one array per class
        sv = sv[1]
    sv = np.asarray(sv)
    if sv.ndim == 3:  # newer shap: (rows, features, classes)
        sv = sv[:, :, 1]
    base = np.ravel(explainer.expected_value)
    base = float(base[1] if base.size > 1 else base[0])
    points = pd.DataFrame(sv * 100, columns=x.columns, index=frame.index)
    values = pd.DataFrame(xi, columns=x.columns, index=frame.index)
    return points, values, base


def contributions(model, run_id, row):
    """One patient: a table of input, value and points, and the average risk."""
    points, values, base = contributions_many(model, run_id, row.iloc[:1])
    return (
        pd.DataFrame(
            {
                "feature": points.columns,
                "value": values.iloc[0].values,
                "points": points.iloc[0].values,
            }
        ),
        base,
    )


def describe(feature, value):
    """'Heart failure', 'No diabetes', 'Female', 'Hospital admissions: 3'."""
    label = FEATURE_LABELS.get(feature, feature)
    if feature == "is_female":
        return "Female" if value >= 0.5 else "Male"
    if feature in FLAG_COLS:
        return label if value >= 0.5 else f"No {label[0].lower()}{label[1:]}"
    return f"{label}: {value:,.0f}"


def reasons(model, run_id, frame, top=3, raising_only=True):
    """For each patient, the inputs that move their risk most, biggest first:
    [[{"reason": "Heart failure", "points": 4.2}, ...], ...]. With raising_only,
    only inputs that push the risk up (why someone is on the list)."""
    points, values, _ = contributions_many(model, run_id, frame)
    out = []
    for i in range(len(points)):
        p = points.iloc[i]
        p = p[p.abs() >= 0.05]  # would show as 0.0
        if raising_only:
            p = p[p > 0]
        order = p.abs().sort_values(ascending=False).index[:top]
        out.append(
            [
                {
                    "reason": describe(f, float(values.iloc[i][f])),
                    "points": round(float(p[f]), 1),
                }
                for f in order
            ]
        )
    return out
