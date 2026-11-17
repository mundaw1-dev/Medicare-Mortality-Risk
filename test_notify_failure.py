
# test_notify_failure.py
import notify_failure

LOG_TEXT = """\
========================================================
Running Complete Medallion Data Engineering Pipeline
========================================================

[1/6] Source files found in data\\ - skipping sample generation.

[2/6] Building Bronze Layer...
Loaded table: person

[3/6] Building Silver Layer...
[ERROR] Failed to process table person in silver layer: boom
RuntimeError: Silver layer failed for table(s): person
PIPELINE FAILED - see the error above. Later steps were skipped.
"""


def _capture(monkeypatch):
    calls = {"slack": [], "email": []}
    monkeypatch.setattr(
        notify_failure,
        "send_slack_alert",
        lambda *a: calls["slack"].append(a),
    )
    monkeypatch.setattr(
        notify_failure,
        "send_email_report",
        lambda **kw: calls["email"].append(kw),
    )
    return calls


def test_failed_step_is_last_step_started():
    lines = LOG_TEXT.splitlines()
    assert notify_failure.failed_step(lines) == "3/6 Building Silver Layer"


def test_failed_step_unknown_when_no_step_lines():
    assert notify_failure.failed_step(["nothing useful"]) == "unknown step"


def test_notify_sends_slack_and_email_with_log(tmp_path, monkeypatch):
    log = tmp_path / "run_20261112_020000.log"
    log.write_text(LOG_TEXT, encoding="utf-8")
    calls = _capture(monkeypatch)

    assert notify_failure.main(["notify_failure.py", str(log)]) == 0

    table, status, details = calls["slack"][0]
    assert status == "FAILED"
    assert "3/6 Building Silver Layer" in details
    assert "Silver layer failed" in details

    email = calls["email"][0]
    assert email["subject"] == "Pipeline FAILED at step 3/6 Building Silver Layer"
    assert email["attachment_path"] == str(log)
    assert "Silver layer failed" in email["body"]


def test_missing_log_still_alerts(tmp_path, monkeypatch):
    calls = _capture(monkeypatch)

    notify_failure.notify_failure(str(tmp_path / "missing.log"))

    assert calls["slack"] and calls["email"]
    assert calls["email"][0]["attachment_path"] is None
    assert "could not read log file" in calls["email"][0]["body"]


def test_usage_error(capsys):
    assert notify_failure.main(["notify_failure.py"]) == 2
    assert "Usage" in capsys.readouterr().out


