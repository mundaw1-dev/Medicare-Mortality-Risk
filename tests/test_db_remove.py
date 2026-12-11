# test_db_remove.py
"""Rebuilding a layer deletes its database file first; on Windows that fails
while another program has the file open, so db.remove waits and retries."""
import os

import pytest

import db


def test_remove_waits_until_the_file_is_free(tmp_path, monkeypatch):
    path = tmp_path / "layer.duckdb"
    path.write_text("x")
    real_remove, calls = os.remove, []

    def busy_twice(p):
        calls.append(p)
        if len(calls) < 3:
            raise PermissionError("in use")
        real_remove(p)

    monkeypatch.setattr(db.os, "remove", busy_twice)
    monkeypatch.setattr(db.time, "sleep", lambda s: None)
    db.remove(str(path), wait=5)
    assert len(calls) == 3 and not path.exists()


def test_remove_gives_up_with_a_clear_error(tmp_path, monkeypatch):
    def always_busy(p):
        raise PermissionError("in use")

    monkeypatch.setattr(db.os, "remove", always_busy)
    with pytest.raises(db.Busy, match="in use by another program"):
        db.remove(str(tmp_path / "layer.duckdb"), wait=0)


def test_remove_of_a_missing_file_is_fine(tmp_path):
    db.remove(str(tmp_path / "missing.duckdb"))
