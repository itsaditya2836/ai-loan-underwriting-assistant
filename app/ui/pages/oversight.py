"""Oversight: portfolio performance and the audit trail, as two tabs."""

from __future__ import annotations

import streamlit as st

from app.ui.components import render_page_title
from app.ui.views_portfolio import render_audit_history_view, render_portfolio_view

OVERSIGHT_TABS = ("Portfolio", "Audit trail")


def render_oversight_view(default_tab: str = "Portfolio") -> None:
    """Render the supervisor and administrator oversight page."""
    render_page_title(
        "Oversight",
        "Portfolio outcomes, review workload and the append-only audit trail.",
    )
    tab = default_tab if default_tab in OVERSIGHT_TABS else "Portfolio"
    t_port, t_audit = st.tabs(list(OVERSIGHT_TABS), default=tab)
    with t_port:
        render_portfolio_view(embedded=True)
    with t_audit:
        render_audit_history_view(embedded=True)


__all__ = ["render_oversight_view"]
