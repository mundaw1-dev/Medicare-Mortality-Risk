
# test_email_alerts.py
from unittest.mock import MagicMock, patch
import email_alerts


def test_send_email_report_missing_credentials(monkeypatch):
    monkeypatch.delenv("SENDER_EMAIL", raising=False)
    monkeypatch.delenv("SENDER_PASSWORD", raising=False)
    # Should safely return when credentials are unconfigured
    email_alerts.send_email_report("Test Subject", "Test Body")


@patch("email_alerts.smtplib.SMTP")
def test_send_email_report_success_with_attachment(
    mock_smtp_class, tmp_path, monkeypatch
):
    monkeypatch.setenv("SENDER_EMAIL", "sender@example.com")
    monkeypatch.setenv("SENDER_PASSWORD", "securepassword")
    monkeypatch.setenv("RECIPIENT_EMAIL", "recipient@example.com")

    mock_server = MagicMock()
    mock_smtp_class.return_value = mock_server

    att_file = tmp_path / "report.csv"
    att_file.write_text("metric,value\nerror_count,0")

    email_alerts.send_email_report(
        "Audit Report", "Please find attached report.", attachment_path=str(att_file)
    )

    mock_server.starttls.assert_called_once()
    mock_server.login.assert_called_once_with("sender@example.com", "securepassword")
    mock_server.sendmail.assert_called_once()
    mock_server.quit.assert_called_once()


@patch("email_alerts.smtplib.SMTP", side_effect=Exception("SMTP Connection error"))
def test_send_email_report_smtp_exception(mock_smtp_class, monkeypatch):
    monkeypatch.setenv("SENDER_EMAIL", "sender@example.com")
    monkeypatch.setenv("SENDER_PASSWORD", "securepassword")

    # Should handle exception gracefully
    email_alerts.send_email_report("Subject", "Body")


def _creds(monkeypatch, port=None):
    monkeypatch.setenv("SENDER_EMAIL", "sender@example.com")
    monkeypatch.setenv("SENDER_PASSWORD", "securepassword")
    if port:
        monkeypatch.setenv("SMTP_PORT", str(port))
    else:
        monkeypatch.delenv("SMTP_PORT", raising=False)


@patch("email_alerts.smtplib.SMTP")
@patch("email_alerts.smtplib.SMTP_SSL")
def test_port_465_uses_ssl_without_starttls(mock_ssl, mock_plain, monkeypatch):
    _creds(monkeypatch, 465)

    assert email_alerts.send_email_report("S", "B") is True

    mock_plain.assert_not_called()
    server = mock_ssl.return_value
    assert mock_ssl.call_args.kwargs["timeout"] == email_alerts.SMTP_TIMEOUT_SECONDS
    server.starttls.assert_not_called()
    server.login.assert_called_once()
    server.quit.assert_called_once()


@patch("email_alerts.smtplib.SMTP")
def test_failure_returns_false_and_still_quits(mock_smtp, monkeypatch, capsys):
    import smtplib

    _creds(monkeypatch)
    server = mock_smtp.return_value
    server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"bad creds")

    assert email_alerts.send_email_report("S", "B") is False
    server.quit.assert_called_once()
    assert "App Password" in capsys.readouterr().out


@patch("email_alerts.smtplib.SMTP", side_effect=OSError("closed"))
def test_connection_error_prints_port_hint(mock_smtp, monkeypatch, capsys):
    _creds(monkeypatch)
    assert email_alerts.send_email_report("S", "B") is False
    assert "587" in capsys.readouterr().out


