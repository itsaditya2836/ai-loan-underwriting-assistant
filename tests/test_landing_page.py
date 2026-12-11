"""The public landing page is served by the API without touching /api routes."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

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
