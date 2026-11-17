
# alerts.py
import os
import requests
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL")
SLACK_TIMEOUT_SECONDS = 10
# Placeholder fragments that mean "not configured yet" (see .env.example).
PLACEHOLDER_MARKERS = ("YOUR/WEBHOOK", "T00000000")


def send_slack_alert(table_name, status, details):
    """Send a Slack notification; returns True on success. Never raises."""
    if not SLACK_WEBHOOK_URL or any(
        m in SLACK_WEBHOOK_URL for m in PLACEHOLDER_MARKERS
    ):
        print("[ALERTS] Slack webhook URL not configured in .env. Skipping alert.")
        return False

    emoji = "⚠️" if status == "WARNING" else "🚨"
    payload = {
        "text": f"{emoji} *Pipeline Status Alert: {status}*\n"
        f"• *Table:* `{table_name}`\n"
        f"• *Details:* {details}"
    }

    try:
        response = requests.post(
            SLACK_WEBHOOK_URL, json=payload, timeout=SLACK_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        print(f"  [ALERT SENT] Slack notification dispatched for {table_name}.")
        return True
    except Exception as e:
        print(f"  [ALERT ERROR] Failed to send Slack notification: {e}")
        return False


