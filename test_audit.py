# test_audit.py
import os
import pandas as pd
import pytest
import config
import db
import report_audit
from export_quarantine_metrics import export_metrics
from report_audit import generate_audit_report


@pytest.fixture
def sent_emails(monkeypatch):
    """Capture email calls so tests can never send real mail."""
    calls = []
    monkeypatch.setattr(
        report_audit, "send_email_report", lambda **kw: calls.append(kw)
    )
    return calls


def test_audit_and_metrics_export(tmp_path, monkeypatch, sent_emails):
    temp_data_dir = tmp_path / "data"
    temp_data_dir.mkdir()
    temp_silver = temp_data_dir / "silver_synpuf.duckdb"

    monkeypatch.setattr(config, "DATA_DIR", str(temp_data_dir))
    monkeypatch.setattr(config, "SILVER_DB", str(temp_silver))

    conn = db.connect(temp_silver)
    db.write(conn, pd.DataFrame({"person_id": [None]}), "quarantine_observation_period")
    db.write(
        conn,
        pd.DataFrame(
            {"person_id": [999, 1000], "observation_period_start_date": ["a", "b"]}
        ),
        "observation_period",
    )
    # Must NOT be counted as a quarantine table.
    db.write(conn, pd.DataFrame({"x": [1]}), "quarantineXmetrics")
    conn.close()

    export_metrics()
    generate_audit_report()

    reports = temp_data_dir / config.REPORTS_SUBDIR
    metrics = pd.read_csv(reports / config.QUARANTINE_METRICS_CSV)
    assert metrics.to_dict("records") == [
        {"table": "quarantine_observation_period", "quarantined_count": 1}
    ]

    audit = pd.read_csv(reports / config.AUDIT_REPORT_CSV)
    assert audit.to_dict("records") == [
        {"domain_table": "observation_period", "valid_rows": 2, "quarantined_rows": 1}
    ]

    # Reports must not land in DATA_DIR, where Bronze would ingest them.
    assert not list(temp_data_dir.glob("*.csv"))

    assert len(sent_emails) == 1
    assert sent_emails[0]["attachment_path"] == str(reports / config.AUDIT_REPORT_CSV)


def test_audit_missing_silver_db(tmp_path, monkeypatch, sent_emails):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SILVER_DB", str(tmp_path / "nonexistent.duckdb"))

    export_metrics()
    generate_audit_report()

    assert sent_emails == []
    assert not os.path.exists(tmp_path / config.REPORTS_SUBDIR)


def test_report_errors_propagate(tmp_path, monkeypatch, sent_emails):
    """A broken Silver DB must fail the step so MAIN.BAT stops."""
    bad_db = tmp_path / "silver_synpuf.duckdb"
    bad_db.write_text("not a database")
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SILVER_DB", str(bad_db))

    with pytest.raises(Exception):
        export_metrics()
    with pytest.raises(Exception):
        generate_audit_report()
    assert sent_emails == []
