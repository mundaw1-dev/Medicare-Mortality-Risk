# test_gold.py
import os
import pandas as pd
import config
import db
from build_gold import build_gold_layer


def test_gold_aggregation(tmp_path, monkeypatch):
    temp_data_dir = tmp_path / "data"
    temp_data_dir.mkdir()

    temp_silver = tmp_path / "silver_synpuf.duckdb"
    temp_gold = tmp_path / "gold_synpuf.duckdb"

    monkeypatch.setattr(config, "DATA_DIR", str(temp_data_dir))
    monkeypatch.setattr(config, "SILVER_DB", str(temp_silver))
    monkeypatch.setattr(config, "GOLD_DB", str(temp_gold))

    silver_conn = db.connect(temp_silver)
    db.write(
        silver_conn,
        pd.DataFrame(
            {
                "person_id": [101, 102],
                "observation_period_start_date": ["2023-01-01", "2023-01-01"],
                "observation_period_end_date": ["2023-12-31", "2023-06-30"],
            }
        ),
        "observation_period",
    )
    db.write(
        silver_conn,
        pd.DataFrame(
            {
                "visit_occurrence_id": [1, 2],
                "person_id": [101, 101],
                "care_site_id": [501, 502],
            }
        ),
        "visit_occurrence",
    )
    db.write(
        silver_conn,
        pd.DataFrame({"person_id": [102], "death_date": ["2023-04-15"]}),
        "death",
    )
    silver_conn.close()

    build_gold_layer()

    assert os.path.exists(temp_gold)
    gold_conn = db.connect(temp_gold)
    df_res = db.read(gold_conn, "SELECT * FROM patient_summary ORDER BY person_id")
    gold_conn.close()

    assert len(df_res) == 2
    assert df_res.loc[df_res["person_id"] == 101, "total_visits"].values[0] == 2
    assert df_res.loc[df_res["person_id"] == 102, "has_recorded_death"].values[0] == 1
