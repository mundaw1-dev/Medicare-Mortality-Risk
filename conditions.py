# conditions.py
"""Chronic conditions flagged for every patient, from the diagnosis codes in
condition_occurrence.condition_source_value. Both code systems are recognised:
ICD-9-CM, as in SynPUF ("25000"), and ICD-10, as in hospital records loaded
through the ETL ("E11.9"). Dots are ignored. A patient has a condition if any of
their codes starts with one of its prefixes. ICD-9 codes are numbers and ICD-10
codes start with a letter, so the two never clash. Used by build_gold.py, the
model, the app and the API.

To add a condition: add a line here and run an update. Nothing else changes.
"""


def _range(lo, hi, letter=""):
    """Code prefixes lo..hi: _range(410, 414) -> '410' ... '414';
    _range(20, 25, "I") -> 'I20' ... 'I25'."""
    width = 2 if letter else 3
    return tuple(f"{letter}{n:0{width}d}" for n in range(lo, hi + 1))


# key -> (label shown in the app, ICD-9 prefixes + ICD-10 prefixes)
CONDITIONS = {
    "diabetes": ("Diabetes", ("250",) + _range(10, 14, "E")),
    "heart_failure": ("Heart failure", ("428", "I50")),
    "ischaemic_heart": (
        "Ischaemic heart disease",
        _range(410, 414) + _range(20, 25, "I"),
    ),
    "stroke": ("Stroke / TIA", _range(430, 438) + _range(60, 64, "I") + ("G45",)),
    "copd": ("COPD", ("490", "491", "492", "494", "496") + _range(41, 44, "J")),
    "kidney": ("Chronic kidney disease", ("585", "N18")),
    "cancer": ("Cancer", _range(140, 208) + ("C",)),
    "dementia": (
        "Alzheimer's / dementia",
        ("290", "2941", "3310") + _range(0, 3, "F") + ("G30",),
    ),
    "depression": ("Depression", ("2962", "2963", "311", "F32", "F33")),
    "hypertension": ("Hypertension", _range(401, 405) + _range(10, 15, "I")),
}

FLAG_COLS = [f"has_{key}" for key in CONDITIONS]  # one 0/1 column per condition
LABELS = {f"has_{key}": label for key, (label, _) in CONDITIONS.items()}
