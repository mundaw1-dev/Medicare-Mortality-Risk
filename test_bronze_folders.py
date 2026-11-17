# test_bronze_folders.py
"""Several downloads in subfolders of data\\ are combined table by table."""
import pandas as pd
import pytest

import config
import db
from ingest_bronze import build_bronze_layer, find_all_sources


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", str(d))
    monkeypatch.setattr(config, "BRONZE_DB", str(d / "bronze_synpuf.duckdb"))
    return d


def _count(table):
    conn = db.connect(config.BRONZE_DB)
    try:
        return db.scalar(conn, f"SELECT COUNT(*) FROM {table}")[0]
    finally:
        conn.close()


def test_subfolders_are_combined(data_dir, capsys):
    for part, ids in (("part1", "1\n2\n"), ("part2", "3\n2\n")):
        (data_dir / part).mkdir()
        (data_dir / part / "CDM_PERSON.csv").write_text("person_id\n" + ids)
    (data_dir / "reports").mkdir()
    (data_dir / "reports" / "pipeline_audit_report.csv").write_text("x\n1\n")

    build_bronze_layer()

    assert _count("person") == 4
    assert "1 patient IDs appear more than once" in capsys.readouterr().out
    assert all("reports" not in f for f in find_all_sources())


def test_same_table_twice_in_one_folder_still_fails(data_dir):
    (data_dir / "part1").mkdir()
    (data_dir / "part1" / "CDM_DEATH.csv").write_text("person_id\n1\n")
    (data_dir / "part1" / "death.csv").write_text("person_id\n2\n")
    with pytest.raises(ValueError, match="in part1"):
        build_bronze_layer()


def test_different_columns_across_folders_fail_clearly(data_dir):
    (data_dir / "a").mkdir()
    (data_dir / "b").mkdir()
    (data_dir / "a" / "death.csv").write_text("person_id,death_date\n1,2010-01-01\n")
    (data_dir / "b" / "death.csv").write_text("person_id\n2\n")
    with pytest.raises(RuntimeError, match="death.csv"):
        build_bronze_layer()


def test_large_file_is_read_in_chunks(data_dir, monkeypatch):
    import ingest_bronze

    monkeypatch.setattr(ingest_bronze, "CHUNK_ROWS", 3)
    pd.DataFrame({"person_id": range(10)}).to_csv(data_dir / "person.csv", index=False)
    build_bronze_layer()
    assert _count("person") == 10
