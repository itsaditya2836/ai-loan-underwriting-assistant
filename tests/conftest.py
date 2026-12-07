"""Shared test fixtures for manifest-backed historical synthetic dossiers."""

import pytest

from config.settings import get_settings
from tests.dossier_fixtures import enroll_catalogue


@pytest.fixture
def synthetic_catalogue_manifest(tmp_path, monkeypatch):
    database = tmp_path / "catalogue-fixtures.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    get_settings.cache_clear()
    enroll_catalogue(database)
    yield
    get_settings.cache_clear()
