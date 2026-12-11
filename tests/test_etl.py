# test_etl.py
"""The EHR -> OMOP ETL (etl/), and ICD-10 condition flags in Gold."""
import os

import pandas as pd
import pytest

import config
import db
from build_gold import build_gold_layer
from etl import ehr_to_omop as etl
from etl.generate_ehr import generate

EXTRACT = pd.Timestamp("2025-12-31")


def _df(rows):
    df = pd.DataFrame(rows).astype(str)
    df["_row"] = range(len(df))
    return df


def test_dates_in_iso_uk_and_with_times():
    got = etl.parse_dates(
        pd.Series(
            [
                "2024-03-05",
                "05/03/2024",
                "2024-03-05 14:30",
                "",
                "next week",
                "2024-02-30",
            ]
        )
    )
    assert list(got[:3].dt.date.astype(str)) == ["2024-03-05"] * 3
    assert got[3:].isna().all()


def test_icd10_codes_are_tidied():
    got = etl.normalise_icd10(pd.Series([" i50.9 ", "I509", "e11.65", "I10", "c61"]))
    assert list(got) == ["I50.9", "I50.9", "E11.65", "I10", "C61"]


def test_latest_patient_record_wins_and_bad_birth_dates_are_rejected():
    ledger = etl.Ledger()
    pts = _df(
        [
            {
                "mrn": "A",
                "sex": "Male",
                "dob": "01/02/1950",
                "postcode": "NG1",
                "record_updated": "2024-01-01 09:00",
            },
            {
                "mrn": "A",
                "sex": "M",
                "dob": "1950-02-01",
                "postcode": "NG2",
                "record_updated": "2025-06-01 14:30",
            },
            {
                "mrn": "B",
                "sex": "Unknown",
                "dob": "1960-07-15",
                "postcode": "",
                "record_updated": "2024-01-01 09:00",
            },
            {
                "mrn": "C",
                "sex": "F",
                "dob": "",
                "postcode": "NG1",
                "record_updated": "2024-01-01 09:00",
            },
        ]
    )
    person, location, xwalk, _ = etl.person(ledger, pts, EXTRACT)
    assert xwalk == {"A": 1, "B": 2}
    a = person.iloc[0]
    assert (a.gender_concept_id, a.year_of_birth, a.month_of_birth) == (8507, 1950, 2)
    assert list(location["zip"]) == ["NG2"]  # A's latest address
    assert person.iloc[1].gender_concept_id == 0  # unknown sex kept, unmapped
    assert ledger.counts["patients"] == {
        "read": 4,
        "written": 2,
        "rejected": 1,
        "duplicates": 1,
    }
    assert ledger.rejects[0]["reason"].startswith("date of birth")


def test_encounters_are_mapped_and_bad_ones_rejected_with_reasons():
    ledger = etl.Ledger()
    row = {
        "mrn": "A",
        "start": "2024-01-01 10:00",
        "end": "2024-01-03 10:00",
        "site": "NGH-MAIN",
    }
    enc = _df(
        [
            {**row, "encounter_id": "E1", "type": "Non-elective admission"},
            {**row, "encounter_id": "E1", "type": "Non-elective admission"},  # copy
            {**row, "encounter_id": "E2", "type": "A&E"},
            {**row, "encounter_id": "E3", "type": "Telephone"},
            {
                **row,
                "encounter_id": "E4",
                "type": "Clinic",
                "start": "2024-01-05",
                "end": "2024-01-04",
            },
            {**row, "encounter_id": "E5", "type": "OP", "mrn": "NOBODY"},
            {
                **row,
                "encounter_id": "E6",
                "type": "OP",
                "start": "2024-09-01",
                "end": "2024-09-01",
            },
        ]
    )
    deaths = {1: pd.Timestamp("2024-06-01")}
    out, care_site, visit_of = etl.visits(ledger, enc, {"A": 1}, deaths)
    assert list(out["visit_concept_id"]) == [9201, 9203]
    assert set(visit_of) == {"E1", "E2"}
    reasons = sorted(r["reason"] for r in ledger.rejects)
    assert reasons == [
        "ends before it starts",
        "patient not in patients.csv, or their record was rejected",
        "recorded after the patient's death",
        "unknown encounter type",
    ]
    assert ledger.balanced() == {"encounters": True}
    assert list(care_site["care_site_name"]) == ["NGH-MAIN"]


def test_labs_convert_units_and_keep_text_results():
    ledger = etl.Ledger()
    base = {"mrn": "A", "taken": "2024-01-01", "loinc": "2160-0"}
    labs = _df(
        [
            {**base, "result": "1.0", "unit": "mg/dL"},
            {**base, "result": "88", "unit": "umol/L"},
            {**base, "result": "haemolysed", "unit": "umol/L"},
            {**base, "result": "<5", "unit": "umol/L", "loinc": "1751-7"},
            {**base, "result": "9999", "unit": "umol/L"},
            {**base, "result": "5", "unit": "furlongs"},
            {**base, "result": "5", "unit": "g/L", "loinc": "XXXX-0"},
        ]
    )
    labs.loc[3, "unit"] = "g/L"
    vitals = _df(
        [
            {
                "mrn": "A",
                "recorded": "2024-01-01",
                "sbp": "0",
                "dbp": "80",
                "pulse": "",
                "weight_kg": "70.5",
                "height_cm": "170",
            }
        ]
    )
    m = etl.measurements(ledger, labs, vitals, {"A": 1}, {})
    labs_out = m[m["measurement_source_value"].isin(["2160-0", "1751-7"])]
    assert list(labs_out["value_as_number"].round(1).fillna(-1)) == [88.4, 88, -1, 5]
    assert list(labs_out["value_source_value"])[2:] == ["haemolysed", "<5"]
    assert set(m[m["measurement_source_value"] == "dbp"]["unit_concept_id"]) == {8876}
    assert ledger.counts["labs"]["rejected"] == 3
    assert ledger.counts["vitals"] == {  # 4 readings: sbp 0 rejected, pulse blank
        "read": 4,
        "written": 3,
        "rejected": 1,
        "duplicates": 0,
    }


def test_drugs_are_matched_by_keyword():
    ledger = etl.Ledger()
    meds = _df(
        [
            {"mrn": "A", "drug": d, "start": "2024-01-01", "stop": "2024-02-01"}
            for d in ["METFORMIN MR 1g", "Co-codamol 30/500", "Unicorn dust 5mg"]
        ]
    )
    out = etl.drugs(ledger, meds, {"A": 1}, {})
    assert list(out["drug_concept_id"]) == [1503297, 1125315, 0]
    assert list(out["days_supply"]) == [31, 31, 31]


@pytest.fixture(scope="module")
def omop(tmp_path_factory):
    src = tmp_path_factory.mktemp("ehr")
    out = tmp_path_factory.mktemp("omop")
    generate(n=120, out=str(src), seed=7)
    tables, ledger = etl.run(str(src), str(out))
    return out, tables, ledger


def test_whole_run_balances_and_writes_synpuf_style_files(omop):
    out, tables, ledger = omop
    assert all(ledger.balanced().values())
    files = sorted(f for f in os.listdir(out) if f.startswith("CDM_"))
    assert files == sorted(f"CDM_{t.upper()}.csv" for t in tables)
    assert {"rejects.csv", "etl_report.md"} <= set(os.listdir(out))
    report = (out / "etl_report.md").read_text(encoding="utf-8")
    assert "all checks passed" in report
    people = set(tables["person"]["person_id"])
    assert set(tables["observation_period"]["person_id"]) <= people
    # Nobody has events after their death, and every death is a known person
    death = tables["death"].set_index("person_id")["death_date"]
    v = tables["visit_occurrence"]
    after = v["visit_start_date"] > v["person_id"].map(death).fillna("9999")
    assert not after.any()


def test_validate_catches_orphans_and_imbalance(omop):
    _, tables, ledger = omop
    broken = {
        **tables,
        "death": pd.concat(
            [
                tables["death"],
                pd.DataFrame({"person_id": [999999], "death_date": ["2024-01-01"]}),
            ]
        ),
    }
    ledger.counts["labs"]["read"] += 1
    try:
        problems = etl.validate(broken, ledger)
    finally:
        ledger.counts["labs"]["read"] -= 1
    assert any("death: 1 rows for unknown persons" in p for p in problems)
    assert any(p.startswith("labs:") for p in problems)


def test_missing_export_file_is_a_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="patients.csv is missing"):
        etl.extract(str(tmp_path))


def test_icd10_codes_flag_conditions_in_gold(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", str(data))
    monkeypatch.setattr(config, "SILVER_DB", str(data / "silver.duckdb"))
    monkeypatch.setattr(config, "GOLD_DB", str(data / "gold.duckdb"))
    conn = db.connect(config.SILVER_DB)
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 2, 3],
                "observation_period_start_date": ["2021-01-01"] * 3,
                "observation_period_end_date": ["2025-12-31"] * 3,
            }
        ),
        "observation_period",
    )
    db.write(
        conn,
        pd.DataFrame(
            {"visit_occurrence_id": [1], "person_id": [1], "care_site_id": [1]}
        ),
        "visit_occurrence",
    )
    db.write(
        conn, pd.DataFrame({"person_id": [9], "death_date": ["2024-01-01"]}), "death"
    )
    db.write(
        conn,
        pd.DataFrame(
            {
                "person_id": [1, 1, 2, 3, 3],
                "condition_start_date": ["2022-01-01"] * 5,
                # ICD-10 with dots (ETL) next to ICD-9 without (SynPUF)
                "condition_source_value": ["I50.9", "E11.65", "C61", "42800", "J18.9"],
            }
        ),
        "condition_occurrence",
    )
    conn.close()
    build_gold_layer()
    g = db.query_file(
        config.GOLD_DB, "SELECT * FROM patient_summary ORDER BY person_id"
    )
    g = g.set_index("person_id")
    assert g.loc[1, ["has_heart_failure", "has_diabetes"]].tolist() == [1, 1]
    assert g.loc[2, "has_cancer"] == 1
    assert g.loc[3, "has_heart_failure"] == 1  # ICD-9 428 still works
    assert g.loc[3, "condition_count"] == 1  # pneumonia J18.9 is no condition
