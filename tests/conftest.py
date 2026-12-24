"""Shared fixtures."""

import pytest

from custom_components.lastfm_scrobbler.video import trakt


@pytest.fixture(autouse=True)
def _custom_integration(enable_custom_integrations):
    """Let Home Assistant load the integration from this repository."""


@pytest.fixture(autouse=True)
def _no_trakt_pause(monkeypatch):
    """Do not wait between two writes to Trakt."""
    monkeypatch.setattr(trakt, "WRITE_INTERVAL_SECONDS", 0)
