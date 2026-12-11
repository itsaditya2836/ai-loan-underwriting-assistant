"""Shared test fixtures for manifest-backed historical synthetic dossiers."""

import os

import pytest

from config.settings import get_settings
from tests.dossier_fixtures import enroll_catalogue

# Workbench tests open the sign-in card directly; tests/test_landing_page.py
# turns the landing-first entry point back on where it is under test.
os.environ["STREAMLIT_LANDING_FIRST"] = "false"


@pytest.fixture
def synthetic_catalogue_manifest(tmp_path, monkeypatch):
    database = tmp_path / "catalogue-fixtures.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    get_settings.cache_clear()
    enroll_catalogue(database)
    yield
    get_settings.cache_clear()
