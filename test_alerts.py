
# test_alerts.py
from unittest.mock import patch
import alerts

TEST_URL = "https://hooks.slack.com/services/T000/B000/XXXX"


@patch("alerts.requests.post")
def test_send_slack_alert_success(mock_post, monkeypatch):
    monkeypatch.setattr(alerts, "SLACK_WEBHOOK_URL", TEST_URL)

    assert alerts.send_slack_alert("test_table", "WARNING", "Low row count") is True
    mock_post.assert_called_once()
    assert mock_post.call_args.kwargs["timeout"] == alerts.SLACK_TIMEOUT_SECONDS


@patch("alerts.requests.post")
def test_send_slack_alert_missing_or_placeholder_url(mock_post, monkeypatch):
    for url in ("", None, "https://hooks.slack.com/services/YOUR/WEBHOOK/URL"):
        monkeypatch.setattr(alerts, "SLACK_WEBHOOK_URL", url)
        assert alerts.send_slack_alert("test_table", "ERROR", "Critical") is False
    mock_post.assert_not_called()


@patch("alerts.requests.post", side_effect=Exception("Connection timeout"))
def test_send_slack_alert_exception_handling(mock_post, monkeypatch):
    monkeypatch.setattr(alerts, "SLACK_WEBHOOK_URL", TEST_URL)

    assert alerts.send_slack_alert("test_table", "WARNING", "Test") is False
    mock_post.assert_called_once()


