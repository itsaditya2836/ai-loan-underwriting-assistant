"""Landing page shown at the workbench entry point before sign-in.

Visitors who are not signed in see the project landing page first
(``landing/`` at the repository root). It is served as a Streamlit
component, so its own HTML, CSS, JavaScript and images load from their real
paths. Its Launch application buttons send ``"signin"`` back to Streamlit,
which opens the normal sign-in card (``?view=signin``). The sign-in card has
a way back to the overview.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from config.settings import get_settings

LANDING_DIR = Path(__file__).resolve().parents[2] / "landing"
SIGN_IN_VIEW = "signin"

_HIDE_CHROME_CSS = """
<style>
header[data-testid="stHeader"], [data-testid="stSidebar"],
[data-testid="stSidebarCollapsedControl"], [data-testid="stToolbar"],
[data-testid="stDecoration"] { display: none !important; }
[data-testid="stMainBlockContainer"], .block-container {
  padding: 0 !important; max-width: none !important;
}
[data-testid="stMainBlockContainer"] [data-testid="stVerticalBlock"] { gap: 0 !important; }
[data-testid="stMainBlockContainer"] iframe {
  display: block; width: 100% !important; border: 0;
  height: 100vh !important; height: 100dvh !important;
}
html, body, [data-testid="stAppViewContainer"], [data-testid="stMain"] {
  overflow: hidden !important;
}
</style>
"""

_landing_component = None


def landing_available() -> bool:
    """Return whether the landing page is switched on and its files exist."""
    if not get_settings().streamlit_landing_first:
        return False
    return (LANDING_DIR / "index.html").is_file()


def wants_sign_in() -> bool:
    """Return whether the visitor asked for the sign-in screen."""
    return st.query_params.get("view") == SIGN_IN_VIEW


def show_overview() -> None:
    """Return from the sign-in screen to the landing page."""
    st.query_params.pop("view", None)


def _component():
    global _landing_component
    if _landing_component is None:
        _landing_component = components.declare_component(
            "landing_page", path=str(LANDING_DIR)
        )
    return _landing_component


def render_landing_page() -> None:
    """Render the landing page full-screen; open sign-in when it asks to."""
    st.markdown(_HIDE_CHROME_CSS, unsafe_allow_html=True)
    action = _component()(key="landing_page", default=None)
    if action == SIGN_IN_VIEW:
        st.query_params["view"] = SIGN_IN_VIEW
        st.rerun()
