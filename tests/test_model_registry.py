# test_model_registry.py
"""When a retrained model replaces the one in use (model_store.decide), and the
training-table fingerprint that tells whether two models saw the same data."""
import pandas as pd
import pytest

import config
from features import FEATURES, LABEL
from model_store import decide
from train_optuna_mlflow import _fingerprint

SAME = {"as_of": "2024-12-31", "n_features": "20", "data_fingerprint": "abc"}


def _run(auc, deaths, **data):
    return {**SAME, **data, "auc": auc, "test_deaths": deaths, "version": 1}


@pytest.fixture(autouse=True)
def minimum(monkeypatch):
    monkeypatch.setattr(config, "MIN_TEST_DEATHS_TO_COMPARE", 30)


def test_first_model_becomes_champion():
    assert decide(None, _run(0.6, 50)) == (True, "first model")


def test_changed_training_data_replaces_a_better_champion():
    ok, reason = decide(_run(0.9, 50), _run(0.6, 50, data_fingerprint="xyz"))
    assert ok and "changed" in reason


def test_champion_without_a_fingerprint_counts_as_different_data():
    ok, reason = decide(_run(0.9, 50, data_fingerprint=None), _run(0.6, 50))
    assert ok and "changed" in reason


def test_too_few_test_deaths_uses_the_newest_model_even_if_its_auc_is_lower():
    # The live case: champion 0.683 vs new 0.551, both on 2 test deaths.
    ok, reason = decide(_run(0.683, 2), _run(0.551, 2))
    assert ok and "only 2 deaths" in reason


def test_missing_death_count_counts_as_too_few():
    ok, _ = decide(_run(0.9, None), _run(0.6, 50))
    assert ok


def test_enough_deaths_keeps_a_weaker_model_as_challenger():
    ok, reason = decide(_run(0.70, 40), _run(0.65, 45))
    assert not ok and "below the champion's 0.700" in reason


def test_enough_deaths_promotes_an_equal_or_better_model():
    assert decide(_run(0.70, 40), _run(0.70, 45))[0]
    assert decide(_run(0.70, 40), _run(0.72, 45))[0]


def _table():
    df = pd.DataFrame(0, index=range(6), columns=FEATURES, dtype=float)
    df["age"] = [70, 71, 72, 73, 74, 75]
    df[LABEL] = [0, 0, 1, 0, 0, 1]
    df.insert(0, "person_id", range(1, 7))
    df["as_of"] = "2024-12-31"
    return df


def test_fingerprint_ignores_row_order_but_sees_any_change():
    df = _table()
    assert _fingerprint(df) == _fingerprint(df.sample(frac=1, random_state=1))
    changed = df.copy()
    changed.loc[0, LABEL] = 1
    assert _fingerprint(changed) != _fingerprint(df)
    changed = df.copy()
    changed.loc[0, "age"] = 90
    assert _fingerprint(changed) != _fingerprint(df)
