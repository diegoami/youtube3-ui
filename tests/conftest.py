"""Shared test helpers."""

import time

import pytest


def wait_until(condition, timeout=30):
    """Wait for condition() to hold, so a test never depends on timing."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the job")
        time.sleep(0.05)


@pytest.fixture(autouse=True)
def own_config(tmp_path, monkeypatch):
    """Keep the tests away from the profiles and client secrets of the real user."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
