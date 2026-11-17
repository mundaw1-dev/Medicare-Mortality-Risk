
# email_alerts.py
import os
import smtplib
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from dotenv import load_dotenv

load_dotenv()

SMTP_TIMEOUT_SECONDS = 30
SSL_PORT = 465  # implicit TLS; any other port (normally 587) uses STARTTLS


def _build_message(sender, recipient, subject, body, attachment_path):
    msg = MIMEMultipart()
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    if attachment_path and os.path.exists(attachment_path):
        try:
            with open(attachment_path, "rb") as attachment:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(attachment.read())
            encoders.encode_base64(part)
            part.add_header(
                "Content-Disposition",
                "attachment",
                filename=os.path.basename(attachment_path),
            )
            msg.attach(part)
        except Exception as e:
            print(f"[ERROR] Failed to attach file to email: {e}")
    return msg


def _connect(smtp_server, smtp_port):
    if smtp_port == SSL_PORT:
        return smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=SMTP_TIMEOUT_SECONDS)
    server = smtplib.SMTP(smtp_server, smtp_port, timeout=SMTP_TIMEOUT_SECONDS)
    server.starttls()
    return server


def send_email_report(subject, body, attachment_path=None):
    """Send an email; returns True on success, False otherwise. Never raises."""
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", 587))
    sender_email = os.getenv("SENDER_EMAIL")
    sender_password = os.getenv("SENDER_PASSWORD")
    recipient_email = os.getenv("RECIPIENT_EMAIL", sender_email)

    if not sender_email or not sender_password:
        print("[WARNING] Email credentials not configured in .env. Skipping alert.")
        return False

    msg = _build_message(sender_email, recipient_email, subject, body, attachment_path)

    server = None
    try:
        server = _connect(smtp_server, smtp_port)
        server.login(sender_email, sender_password)
        server.sendmail(sender_email, recipient_email, msg.as_string())
        print(f"Email alert successfully sent to {recipient_email}")
        return True
    except smtplib.SMTPAuthenticationError as e:
        print(f"[ERROR] Email login rejected: {e}")
        print("[HINT] Gmail needs an App Password in SENDER_PASSWORD.")
        return False
    except Exception as e:
        print(f"[ERROR] Failed to send email alert: {e}")
        print(
            f"[HINT] Check SMTP_SERVER/SMTP_PORT ({smtp_server}:{smtp_port}). "
            "Use 587 for STARTTLS or 465 for SSL."
        )
        return False
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass


