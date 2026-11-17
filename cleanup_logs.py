
# cleanup_logs.py
import os
import time
import config


def cleanup_old_logs(days=30):
    logs_dir = os.path.join(config.DATA_DIR, "logs")
    if not os.path.exists(logs_dir):
        return

    now = time.time()
    cutoff_seconds = days * 86400
    deleted_count = 0

    for filename in os.listdir(logs_dir):
        if filename.endswith(".log"):
            filepath = os.path.join(logs_dir, filename)
            if os.path.isfile(filepath):
                if now - os.path.getmtime(filepath) > cutoff_seconds:
                    os.remove(filepath)
                    deleted_count += 1

    print(f"[CLEANUP] Removed {deleted_count} log file(s) older than {days} days.")


if __name__ == "__main__":
    cleanup_old_logs(30)


