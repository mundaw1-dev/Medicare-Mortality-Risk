# conditions.py
"""Chronic conditions flagged for every patient, from ICD-9-CM diagnosis codes in
condition_occurrence.condition_source_value (SynPUF stores codes without the dot,
e.g. "25000"). A patient has a condition if any of their codes starts with one of
its prefixes. Used by build_gold.py, the model, the app and the API.

To add a condition: add a line here and run an update. Nothing else changes.
"""


def _range(lo, hi):
    """Three-digit code prefixes lo..hi, e.g. _range(410, 414) -> 410 ... 414."""
    return tuple(str(n) for n in range(lo, hi + 1))


# key -> (label shown in the app, ICD-9 code prefixes)
CONDITIONS = {
    "diabetes": ("Diabetes", ("250",)),
    "heart_failure": ("Heart failure", ("428",)),
    "ischaemic_heart": ("Ischaemic heart disease", _range(410, 414)),
    "stroke": ("Stroke / TIA", _range(430, 438)),
    "copd": ("COPD", ("490", "491", "492", "494", "496")),
    "kidney": ("Chronic kidney disease", ("585",)),
    "cancer": ("Cancer", _range(140, 208)),
    "dementia": ("Alzheimer's / dementia", ("290", "2941", "3310")),
    "depression": ("Depression", ("2962", "2963", "311")),
    "hypertension": ("Hypertension", _range(401, 405)),
}

FLAG_COLS = [f"has_{key}" for key in CONDITIONS]  # one 0/1 column per condition
LABELS = {f"has_{key}": label for key, (label, _) in CONDITIONS.items()}
