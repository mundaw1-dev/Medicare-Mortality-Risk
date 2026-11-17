
# test_cleanup.py
import os
import time
import config
from cleanup_logs import cleanup_old_logs


def test_cleanup_old_logs(tmp_path, monkeypatch):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()

    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))

    # Create an old log file (>30 days old)
    old_log = logs_dir / "old_pipeline.log"
    old_log.write_text("Old log data")
    old_mtime = time.time() - (35 * 86400)
    os.utime(old_log, (old_mtime, old_mtime))

    # Create a recent log file
    recent_log = logs_dir / "recent_pipeline.log"
    recent_log.write_text("Recent log data")

    # Run cleanup for logs older than 30 days
    cleanup_old_logs(days=30)

    assert not old_log.exists()
    assert recent_log.exists()


def test_cleanup_logs_missing_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "empty"))
    # Should safely return without error if logs directory doesn't exist
    cleanup_old_logs(days=30)


