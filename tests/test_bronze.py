# test_bronze.py
import pytest
import config
import db
from ingest_bronze import _table_name, build_bronze_layer


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", str(d))
    monkeypatch.setattr(config, "BRONZE_DB", str(d / "bronze_synpuf.duckdb"))
    return d


def test_loads_csv_and_normalises_names(data_dir):
    (data_dir / "Visit-Occurrence.csv").write_text(" Person_ID ,X\n1,a\n")
    build_bronze_layer()
    conn = db.connect(config.BRONZE_DB)
    df = db.read(conn, "SELECT * FROM visit_occurrence")
    conn.close()
    assert list(df.columns) == ["person_id", "x"]


def test_no_source_files_raises(data_dir):
    with pytest.raises(FileNotFoundError):
        build_bronze_layer()


def test_unreadable_file_fails_the_run(data_dir):
    (data_dir / "good.csv").write_text("person_id\n1\n")
    (data_dir / "empty.csv").write_text("")
    with pytest.raises(RuntimeError, match="empty.csv"):
        build_bronze_layer()


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("death.csv", "death"),
        ("Visit-Occurrence.csv.gz", "visit_occurrence"),
        ("DE1_0_2008_Sample.csv.bz2", "de1_0_2008_sample"),
        ("CDM_PERSON.csv.bz2", "person"),  # SynPUF's prefix is dropped
        ("cdm_source.csv.gz", "cdm_source"),  # OMOP v5.4's own table keeps its name
    ],
)
def test_table_name(filename, expected):
    assert _table_name(filename) == expected


def test_reads_gzip_and_bz2(data_dir):
    import bz2
    import gzip

    with gzip.open(data_dir / "a.csv.gz", "wt") as f:
        f.write("person_id\n1\n2\n")
    with bz2.open(data_dir / "b.csv.bz2", "wt") as f:
        f.write("person_id\n3\n")
    build_bronze_layer()
    conn = db.connect(config.BRONZE_DB)
    counts = {
        t: db.read(conn, f"SELECT COUNT(*) n FROM {t}")["n"].iloc[0] for t in ("a", "b")
    }
    conn.close()
    assert counts == {"a": 2, "b": 1}


def test_cdm_prefix_dropped():
    assert _table_name("CDM_OBSERVATION_PERIOD.csv.bz2") == "observation_period"


def test_duplicate_sources_fail_before_loading(data_dir):
    (data_dir / "CDM_DEATH.csv").write_text("person_id\n1\n")
    (data_dir / "death.csv").write_text("person_id\n2\n")
    with pytest.raises(ValueError, match="death: CDM_DEATH.csv, death.csv"):
        build_bronze_layer()
    assert not (data_dir / "bronze_synpuf.duckdb").exists()


def test_rebuild_drops_tables_from_earlier_runs(data_dir):
    (data_dir / "old.csv").write_text("x\n1\n")
    build_bronze_layer()
    (data_dir / "old.csv").unlink()
    (data_dir / "death.csv").write_text("person_id\n1\n")
    build_bronze_layer()
    conn = db.connect(config.BRONZE_DB)
    tables = set(db.tables(conn))
    conn.close()
    assert tables == {"death"}
