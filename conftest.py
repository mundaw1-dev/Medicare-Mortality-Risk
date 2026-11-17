# conftest.py
"""Shared test setup: tests use their own temporary data, never the source folder
set in config.py."""
import pytest

import config


@pytest.fixture(autouse=True)
def _ignore_configured_source_dir(monkeypatch):
    monkeypatch.setattr(config, "SOURCE_DIR", None)
