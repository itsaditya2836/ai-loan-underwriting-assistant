"""Navigation helper for Streamlit AppTests after the sidebar rebuild.

The sidebar now lists only top-level destinations (Home, Applications, New
application, Review queue, Oversight, Administration). Case pages
(Application Details, Document Review, Underwriting Results) and the legacy
Portfolio / Audit History ids are reached from inside the app, so a test that
opens one sets the current page directly, as navigate_to() does.
"""

from __future__ import annotations

from typing import Any

from app.ui.state import STATE_CURRENT_PAGE


def nav_to(at: Any, page: str) -> Any:
    """Open ``page`` and return an object whose ``.run()`` reruns the app."""
    radio = at.sidebar.radio(key="sidebar_nav_radio")
    if page in list(radio.options) and radio.value != page:
        return radio.set_value(page)
    at.session_state[STATE_CURRENT_PAGE] = page
    return at


def open_case(at: Any, application_id: str) -> Any:
    """Select a case the way navigate_to() does (clears run/thread context)."""
    from app.ui.state import (
        STATE_SELECTED_APP_ID,
        STATE_SELECTED_RUN_ID,
        STATE_SELECTED_THREAD_ID,
    )

    at.session_state[STATE_SELECTED_APP_ID] = application_id
    at.session_state[STATE_SELECTED_RUN_ID] = None
    at.session_state[STATE_SELECTED_THREAD_ID] = None
    return at


def current_page(at: Any) -> str:
    return at.session_state[STATE_CURRENT_PAGE]
