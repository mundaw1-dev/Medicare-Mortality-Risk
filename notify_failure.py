
# notify_failure.py
"""Send Slack and email alerts when an unattended pipeline run fails.

MAIN.BAT --unattended calls this with the run's log file:
    python notify_failure.py data\\logs\\run_20261112_020000.log
"""

import os
import re
import sys
from alerts import send_slack_alert
from email_alerts import send_email_report

# Matches MAIN.BAT step headers such as "[3/6] Building Silver Layer..."
STEP_PATTERN = re.compile(r"^\[(\d+/\d+)\]\s*(.*?)\.*\s*$")
SLACK_TAIL_LINES = 15
EMAIL_TAIL_LINES = 40


def read_log(log_path):
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except OSError as e:
        return [f"(could not read log file {log_path}: {e})"]


def failed_step(lines):
    """Return the last step MAIN.BAT started, e.g. '3/6 Building Silver Layer'."""
    for line in reversed(lines):
        match = STEP_PATTERN.match(line.strip())
        if match:
            return f"{match.group(1)} {match.group(2)}"
    return "unknown step"


def notify_failure(log_path):
    lines = read_log(log_path)
    step = failed_step(lines)

    slack_tail = "\n".join(lines[-SLACK_TAIL_LINES:])
    send_slack_alert(
        "pipeline",
        "FAILED",
        f"Failed at step {step}.\nLog: {log_path}\n```{slack_tail}```",
    )

    email_tail = "\n".join(lines[-EMAIL_TAIL_LINES:])
    send_email_report(
        subject=f"Pipeline FAILED at step {step}",
        body=(
            f"The scheduled pipeline run failed at step {step}.\n"
            f"Full log attached ({log_path}).\n\n"
            f"Last {EMAIL_TAIL_LINES} lines:\n{email_tail}"
        ),
        attachment_path=log_path if os.path.exists(log_path) else None,
    )
    return step


def main(argv):
    if len(argv) != 2:
        print("Usage: python notify_failure.py <path-to-run-log>")
        return 2
    step = notify_failure(argv[1])
    print(f"[NOTIFY] Failure alerts dispatched for step: {step}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))


