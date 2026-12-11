"""Public landing page served next to the API.

The page itself is static (``landing/`` at the repository root: HTML, CSS and
vanilla JavaScript, no build step). The API adds two things:

- ``GET /`` redirects to ``/landing/``;
- ``GET /landing/landing-config.js`` tells the page where the Streamlit
  workbench runs (``WORKBENCH_URL``), so the Launch buttons follow the
  deployment instead of a hard-coded port.

Nothing here needs authentication and nothing here reads application data.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from config.settings import get_settings

LANDING_DIR = Path(__file__).resolve().parents[2] / "landing"
_FALLBACK_WORKBENCH_URL = "http://localhost:8501"


def safe_workbench_url(raw: str | None) -> str:
    """Return the configured workbench URL if it is a plain http(s) URL."""
    candidate = (raw or "").strip()
    parsed = urlparse(candidate)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return candidate
    return _FALLBACK_WORKBENCH_URL


def mount_landing_page(application: FastAPI) -> bool:
    """Serve the landing page at /landing/ when the folder is present."""
    if not (LANDING_DIR / "index.html").is_file():
        return False

    @application.get("/", include_in_schema=False)
    async def landing_root() -> RedirectResponse:
        return RedirectResponse(url="/landing/", status_code=307)

    @application.get("/landing/landing-config.js", include_in_schema=False)
    async def landing_config() -> Response:
        url = safe_workbench_url(get_settings().workbench_url)
        body = f"window.LANDING_CONFIG = {json.dumps({'workbenchUrl': url})};\n"
        return Response(
            content=body,
            media_type="text/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    application.mount(
        "/landing",
        StaticFiles(directory=LANDING_DIR, html=True),
        name="landing",
    )
    return True
