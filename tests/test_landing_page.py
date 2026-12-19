"""The public landing page is served by the API without touching /api routes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app.api.landing import LANDING_DIR, safe_workbench_url
from app.api.main import create_app


def _client() -> TestClient:
    # No context manager: the lifespan (database init, admin seed) is not needed.
    return TestClient(create_app())


def test_root_redirects_to_landing_page() -> None:
    response = _client().get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/landing/"


def test_landing_page_and_assets_are_served() -> None:
    client = _client()
    page = client.get("/landing/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "Intelligent underwriting." in page.text
    for asset in ("styles.css", "main.js", "assets/mark.svg"):
        assert client.get(f"/landing/{asset}").status_code == 200


def test_landing_config_uses_workbench_url(monkeypatch) -> None:
    from config import settings as settings_module

    monkeypatch.setenv("WORKBENCH_URL", "http://127.0.0.1:8502")
    settings_module.get_settings.cache_clear()
    try:
        body = _client().get("/landing/landing-config.js").text
    finally:
        monkeypatch.delenv("WORKBENCH_URL")
        settings_module.get_settings.cache_clear()
    assert '"workbenchUrl": "http://127.0.0.1:8502"' in body


def test_built_folio_is_the_same_origin_workbench(tmp_path, monkeypatch) -> None:
    from config.settings import get_settings

    (tmp_path / "index.html").write_text("<title>Folio</title>")
    monkeypatch.setattr("app.api.main.DIST_DIR", tmp_path)
    monkeypatch.setenv("WORKBENCH_URL", "http://localhost:8501")
    get_settings.cache_clear()
    try:
        client = _client()
        assert (
            client.get("/?view=signin", follow_redirects=False).headers["location"]
            == "/folio/"
        )
        assert client.get("/landing/landing-config.js").text == (
            'window.LANDING_CONFIG = {"workbenchUrl": "/folio/"};\n'
        )
        assert client.get("/folio/").text == "<title>Folio</title>"
    finally:
        get_settings.cache_clear()


def test_unsafe_workbench_url_falls_back() -> None:
    assert safe_workbench_url("javascript:alert(1)") == "http://localhost:8501"
    assert safe_workbench_url("") == "http://localhost:8501"
    assert (
        safe_workbench_url("https://lend.example.test/app")
        == "https://lend.example.test/app"
    )


def test_api_routes_keep_priority() -> None:
    client = _client()
    assert client.get("/api/v1/health").json()["status"] == "ok"
    missing = client.get("/api/v1/does-not-exist")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/json")


def test_landing_links_point_inside_the_page() -> None:
    html = (LANDING_DIR / "index.html").read_text(encoding="utf-8")
    ids = set(re.findall(r'id="([^"]+)"', html))
    anchors = set(re.findall(r'href="#([^"]+)"', html))
    assert anchors <= ids, f"broken in-page links: {sorted(anchors - ids)}"
    for ref in re.findall(
        r'(?:src|href)="((?:assets/)?[\w./-]+\.(?:css|js|svg))"', html
    ):
        assert (LANDING_DIR / ref).is_file(), ref


def test_landing_source_links_exist_in_repo() -> None:
    js = (LANDING_DIR / "main.js").read_text(encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    for src in re.findall(r'src: "([^"]+)"', js):
        assert (root / src).exists(), src


# --- Workbench entry point: landing page first, then sign-in -----------------

APP_MAIN = str(Path(__file__).resolve().parents[1] / "app" / "main.py")


@pytest.fixture
def workbench_entry(tmp_path, monkeypatch):
    from config.settings import get_settings

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'landing.db'}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(tmp_path / "cp.db"))
    monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
    monkeypatch.setenv("STREAMLIT_LANDING_FIRST", "true")
    monkeypatch.delenv("API_BASE_URL", raising=False)
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _sign_in_shown(at) -> bool:
    return any(b.key == "ui_btn_sign_in" for b in at.button)


def test_entry_point_shows_landing_page_before_sign_in(workbench_entry) -> None:
    at = AppTest.from_file(APP_MAIN).run(timeout=20)
    assert not at.exception
    assert not _sign_in_shown(at)


def test_sign_in_view_shows_card_and_returns_to_overview(workbench_entry) -> None:
    at = AppTest.from_file(APP_MAIN)
    at.query_params["view"] = "signin"
    at.run(timeout=20)
    assert not at.exception
    assert _sign_in_shown(at)

    at.button(key="ui_btn_back_to_overview").click().run(timeout=20)
    assert not at.exception
    assert not _sign_in_shown(at)


def test_landing_first_can_be_switched_off(workbench_entry) -> None:
    from config.settings import get_settings

    workbench_entry.setenv("STREAMLIT_LANDING_FIRST", "false")
    get_settings.cache_clear()
    at = AppTest.from_file(APP_MAIN).run(timeout=20)
    assert not at.exception
    assert _sign_in_shown(at)
