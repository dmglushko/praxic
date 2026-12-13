"""Keep developer paths, resource limits and cache preferences out of fixtures."""

import os

import pytest


@pytest.fixture(autouse=True)
def praxic_environment(tmp_path, monkeypatch):
    # Leave explicit test controls intact (GPU, private display and replay).
    # Tests can still exercise normal project and machine config discovery.
    for key in list(os.environ):
        if key.startswith("PRAXIC_") and not key.startswith("PRAXIC_TEST_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "test-config"))
