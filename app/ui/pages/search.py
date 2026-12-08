"""Find-a-case search used on Home and in the Applications list."""

from __future__ import annotations

from typing import Any, Dict, List

import streamlit as st

from app.ui.state import navigate_to


def render_case_search(catalog: List[Dict[str, Any]]) -> None:
    """Render an in-session global case search without widening data access."""
    query = (
        st.text_input(
            "Search applications",
            placeholder="Search by application ID or applicant name",
            key="ui_global_case_search",
            label_visibility="collapsed",
            icon=":material/search:",
        )
        .strip()
        .lower()
    )

    if not query:
        return
    matches = [
        rec
        for rec in catalog
        if query in str(rec.get("applicant_id", "")).lower()
        or query in str(rec.get("name", "")).lower()
    ][:20]
    if not matches:
        st.caption("No matching application or applicant found.")
        return
    labels = {
        f"{rec['applicant_id']} — {rec.get('name', 'N/A')}": rec for rec in matches
    }
    pick_col, open_col = st.columns([3.1, 1.0], vertical_alignment="bottom")
    with pick_col:
        selected_label = st.selectbox(
            "Search result",
            options=list(labels),
            key="ui_global_case_search_result",
            label_visibility="collapsed",
        )
    with open_col:
        if st.button(
            "Open case",
            key="ui_global_case_search_open",
            icon=":material/arrow_forward:",
            width="stretch",
        ):
            navigate_to(
                "Application Details",
                applicant_id=labels[selected_label]["applicant_id"],
            )
            st.rerun()
