"""Home page pieces: the case board and the quick-start tile.

Kept apart from ``views_portfolio`` so that module stays under the size cap.
"""

from __future__ import annotations

from typing import Any, Dict

import streamlit as st

from app.ui.components import board_card_html, quick_start_html
from app.ui.state import (
    STATE_INTAKE_DRAFT,
    STATE_INTAKE_WIZARD_STEP,
    can_role_access_page,
    navigate_to,
)
from app.ui.viewmodels import format_amount

# Board columns: (key, title, one-line meaning, dot colour token).
_BOARD_STAGES = (
    ("evaluating", "Evaluating", "Agents are checking the case", "info-fg"),
    ("attention", "Needs attention", "Failed or incomplete runs", "danger-fg"),
    ("underwriter", "With underwriter", "Paused for human review", "warning-fg"),
    ("decided", "Decided", "Underwriter recorded a decision", "success-fg"),
)
_BOARD_CARD_LIMIT = 4


def _render_board_card(card: Dict[str, Any]) -> None:
    """One case on the board: the whole card opens the case."""
    aid = card["aid"]
    with st.container(key=f"home_card_{aid}"):
        st.markdown(
            board_card_html(
                card["name"],
                aid,
                format_amount(card["amount"]),
                card["tenure"],
                card["line"],
                card["tone"],
            ),
            unsafe_allow_html=True,
        )
        if st.button(f"Open {aid}", key=f"home_open_{aid}"):
            navigate_to(
                "Application Details",
                applicant_id=aid,
                run_id=card["run_id"],
                thread_id=card["thread_id"],
            )
            st.rerun()


def _render_quick_start(
    active_role: Any, pending_human: int, review_metrics: Dict[str, Any]
) -> None:
    """Navy quick-start tile: start or continue an application, or for
    reviewers, jump into the review queue."""
    with st.container(key="home_quick"):
        if can_role_access_page(active_role, "New Application"):
            st.markdown(
                quick_start_html(
                    "Quick start",
                    "Start a new application",
                    "Four steps: applicant, financials, documents, then review and submit.",
                ),
                unsafe_allow_html=True,
            )
            if st.button(
                "New application",
                icon=":material/note_add:",
                key="dash_quick_new_application",
                width="stretch",
            ):
                navigate_to("New Application")
                st.rerun()
            draft = st.session_state.get(STATE_INTAKE_DRAFT) or {}
            step = int(st.session_state.get(STATE_INTAKE_WIZARD_STEP, 1) or 1)
            if str(draft.get("name") or "").strip() or step > 1:
                st.markdown(
                    '<div class="home-quick-label">Continue a draft</div>',
                    unsafe_allow_html=True,
                )
                label = (
                    f"{str(draft.get('name') or 'Untitled').strip()} · "
                    f"{draft.get('applicant_id') or ''} · step {step} of 4"
                )
                if st.button(
                    label,
                    icon=":material/arrow_forward:",
                    icon_position="right",
                    key="dash_quick_continue_draft",
                    width="stretch",
                ):
                    navigate_to("New Application")
                    st.rerun()
        elif can_role_access_page(active_role, "Underwriter Review Queue"):
            st.markdown(
                quick_start_html(
                    "Review queue",
                    f"{pending_human} case(s) wait for a decision",
                    f"{review_metrics['pending_reviews']} unclaimed · "
                    f"{review_metrics['in_progress']} in review · "
                    f"{review_metrics['additional_info_requested']} waiting on information.",
                ),
                unsafe_allow_html=True,
            )
            if st.button(
                "Open review queue",
                icon=":material/inbox:",
                key="dash_quick_review_queue",
                width="stretch",
            ):
                navigate_to("Underwriter Review Queue")
                st.rerun()
        else:
            st.markdown(
                quick_start_html(
                    "Oversight",
                    "Portfolio and audit trail",
                    "Decisions, overrides and every agent run, in one place.",
                ),
                unsafe_allow_html=True,
            )
            if can_role_access_page(active_role, "Oversight") and st.button(
                "Open oversight",
                icon=":material/monitoring:",
                key="dash_quick_oversight",
                width="stretch",
            ):
                navigate_to("Oversight")
                st.rerun()
