"""Streamlit Underwriting Dashboard & Application Controller.

Coordinates the multi-page fintech interface, theme switching (Light/Dark),
role-aware sidebar navigation, and backwards-compatible exports.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any, Dict, List, Optional

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import streamlit as st

from app.agents.decision_agent import DecisionReasoningAgent
from app.database import init_db
from app.database.audit import save_underwriting_run
from app.orchestration.orchestrator import UnderwritingOrchestrator
from app.schemas.decision import DecisionReasoningResult
from app.schemas.underwriting import UnderwritingAnalysisResult
from app.ui.api_client import (
    ApiClientError,
    UnderwritingApiClient,
    build_ui_api_client,
    get_configured_api_base_url,
    is_api_mode_enabled,
)
from app.ui.components import (
    _esc,
    apply_fintech_styles,
    format_eligibility_metrics_summary,
    format_inr,
    get_ui_theme,
    render_alert_box,
)
from app.ui.landing_gate import (
    landing_available,
    render_landing_page,
    show_overview,
    wants_sign_in,
)
from app.ui.pages.case import render_case_page
from app.ui.pages.oversight import render_oversight_view
from app.ui.pages.search import (
    render_case_search as _render_global_case_search,  # noqa: F401
)
from app.ui.services import (
    APPLICANTS_DATA_PATH,
    DOCUMENTS_BASE_DIR,
    generate_applicant_reference,
    get_applicant_record,
    has_physical_document_package,
    load_applicant_catalog,
    load_synthetic_applicants_raw,
)
from app.ui.state import (
    CASE_PAGES,
    CASE_TAB_FOR_PAGE,
    NAV_PAGES,
    STATE_API_CURRENT_USER,
    STATE_AUTH_ACCESS_TOKEN,
    STATE_AUTH_REFRESH_TOKEN,
    STATE_CURRENT_PAGE,
    STATE_UI_THEME,
    apply_pending_state_transitions,
    can_role_access_page,
    format_sidebar_nav_option,
    get_authenticated_ui_user,
    init_session_state,
    logout_ui_session,
    nav_parent,
    sidebar_pages_for_role,
)
from app.ui.theme import tile
from app.ui.views_intake import render_new_application_view
from app.ui.views_portfolio import (
    render_applications_directory_view,
    render_controls_administration_view,
    render_dashboard_overview,
)
from app.ui.views_review import render_underwriter_review_queue_view
from config.settings import get_settings


@st.cache_data
def load_all_applicants_metadata() -> List[Dict[str, Any]]:
    """Load applicant records from synthetic dataset (preserved helper for tests/callers)."""
    return load_synthetic_applicants_raw()


def get_applicant_by_id(app_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve applicant dictionary by ID from SQLite submissions or synthetic dataset."""
    return get_applicant_record(app_id)


def has_document_package(app_id: str) -> bool:
    """Check whether physical PDF documents or submitted uploads exist for applicant."""
    rec = get_applicant_record(app_id)
    if rec and rec.get("uploaded_files"):
        return True
    return has_physical_document_package(app_id)


def execute_underwriting_pipeline(
    application_id: str,
) -> tuple[UnderwritingAnalysisResult, DecisionReasoningResult, str, float]:
    """Execute pipeline and persist run immutably into SQLite audit trail."""
    start_time = time.perf_counter()

    orchestrator = UnderwritingOrchestrator()
    analysis = orchestrator.process(application_id)

    decision_agent = DecisionReasoningAgent()
    decision = decision_agent.evaluate(analysis)

    duration_ms = (time.perf_counter() - start_time) * 1000.0
    run_id = save_underwriting_run(
        analysis=analysis,
        decision=decision,
        execution_time_ms=round(duration_ms, 2),
    )
    analysis.audit_run_id = run_id
    analysis.audit_persisted = True
    analysis.audit_persistence_error = None
    return analysis, decision, run_id, duration_ms


def _on_theme_toggle() -> None:
    """Persist Light/Dark theme choice cleanly across reruns."""
    is_dark = bool(st.session_state.get("ui_theme_dark_toggle", False))
    st.session_state[STATE_UI_THEME] = "dark" if is_dark else "light"


def _on_nav_change() -> None:
    """Open the sidebar destination the user clicked."""
    page = st.session_state.get("sidebar_nav_radio")
    if page:
        st.session_state[STATE_CURRENT_PAGE] = page
        st.session_state["_ui_nav_synced_page"] = page


def configure_page() -> None:
    """Configure Streamlit page metadata once at the application entry point."""
    st.set_page_config(
        page_title="AI Loan Underwriting Assistant",
        layout="wide",
        initial_sidebar_state="auto",
    )


def _render_brand() -> None:
    """Render the product mark used in the sidebar and on the sign-in card."""
    st.markdown(
        """
        <div class="bank-brand">
            <div class="bank-brand-mark" aria-hidden="true"><svg viewBox="0 0 32 32"><rect x="1" y="1" width="30" height="30" rx="7" fill="#3730A3"/><path d="M9 10.5h14M9 15.5h9" stroke="#E7E8FB" stroke-width="2.2" stroke-linecap="round"/><path d="M9.5 21.2l2.8 2.8 5.6-5.6" fill="none" stroke="#E8B04B" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></div>
            <div>
                <div class="bank-brand-name">Loan Underwriting</div>
                <div class="bank-brand-sub">Decision-support workbench</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_sidebar_theme_toggle() -> None:
    """Render the light/dark theme switch."""
    current = get_ui_theme()
    st.toggle(
        "Dark theme",
        value=(current == "dark"),
        key="ui_theme_dark_toggle",
        on_change=_on_theme_toggle,
    )


def _sign_in(uname: str, pwd: str) -> None:
    """Authenticate through the configured service; rerun on success."""
    settings = get_settings()
    if is_api_mode_enabled():
        base_url = get_configured_api_base_url()
        try:
            client = UnderwritingApiClient(
                base_url=base_url or "",
                connect_timeout_seconds=settings.api_connect_timeout_seconds,
                read_timeout_seconds=settings.api_read_timeout_seconds,
            )
            tokens = client.login(uname, pwd)
            st.session_state[STATE_AUTH_ACCESS_TOKEN] = tokens["access_token"]
            st.session_state[STATE_AUTH_REFRESH_TOKEN] = tokens["refresh_token"]
            st.session_state.pop(STATE_API_CURRENT_USER, None)
            st.rerun()
        except ApiClientError as exc:
            st.error(exc.message)
        return
    from app.auth.service import AuthenticationError, AuthService

    try:
        auth_svc = AuthService()
        auth_svc.init_tables()
        if not settings.is_production():
            auth_svc.seed_default_admin()
        tokens = auth_svc.login(uname, pwd)
        st.session_state[STATE_AUTH_ACCESS_TOKEN] = tokens.access_token
        st.session_state[STATE_AUTH_REFRESH_TOKEN] = tokens.refresh_token
        st.session_state.pop(STATE_API_CURRENT_USER, None)
        st.rerun()
    except AuthenticationError as exc:
        st.error(str(exc))


def _render_sign_in_fields() -> None:
    """Render the credential inputs and authenticate through the configured service."""
    with st.form("workspace_credentials", border=False):
        uname = st.text_input(
            "Username", key="ui_login_username", autocomplete="username"
        )
        pwd = st.text_input(
            "Password",
            type="password",
            key="ui_login_password",
            autocomplete="current-password",
        )
        submitted = st.form_submit_button(
            "Sign In",
            key="ui_btn_sign_in",
            type="primary",
            width="stretch",
        )
    if submitted:
        if not uname.strip() or not pwd:
            st.warning("Please enter both username and password.")
        else:
            _sign_in(uname, pwd)


PUBLIC_DEMO_ROLES = (
    ("demo_officer", "Loan officer", "Create cases, upload documents, run the agents"),
    ("demo_underwriter", "Underwriter", "Review cases and record decisions"),
    ("demo_supervisor", "Supervisor", "Oversee decisions and issue corrections"),
)


def _render_public_demo_accounts() -> None:
    """Offer one-click sign-in to the shared demo accounts of the public demo."""
    settings = get_settings()
    password = settings.public_demo_password or ""
    if not settings.is_public_demo_account(PUBLIC_DEMO_ROLES[0][0]):
        return
    reset_hours = settings.public_demo_reset_hours
    reset_note = f" Everything resets every {reset_hours} hours." if reset_hours else ""
    st.markdown("**Try the public demo**")
    st.caption(
        "Shared accounts with synthetic data. Do not upload real documents."
        + reset_note
    )
    for username, label, help_text in PUBLIC_DEMO_ROLES:
        if st.button(
            f"Sign in as {label}",
            key=f"ui_btn_demo_{username}",
            help=help_text,
            width="stretch",
        ):
            _sign_in(username, password)
    st.caption(
        f"Or type a username ({', '.join(u for u, _, _ in PUBLIC_DEMO_ROLES)}) "
        f"with the password `{password}`."
    )


def _render_sidebar_session(auth_user: Optional[Any]) -> None:
    """Render the signed-in account block (or sign-in when auth is optional)."""
    if auth_user is None:
        with st.expander("Sign in", expanded=False):
            _render_sign_in_fields()
        return
    name = auth_user.full_name or auth_user.username
    initials = "".join(part[0] for part in str(name).split()[:2]).upper() or "U"
    role = auth_user.role.value.replace("_", " ").title()
    st.markdown(
        f"""
        <div class="bank-account" style="display:flex;gap:10px;align-items:center">
            <span class="bank-avatar">{_esc(initials)}</span>
            <div>
                <div class="bank-account-name">{_esc(name)}</div>
                <div class="bank-account-role">{_esc(role)}</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if st.button(
        "Sign out",
        key="ui_btn_sign_out",
        icon=":material/logout:",
        type="tertiary",
    ):
        logout_ui_session()
        st.rerun()


def _render_unauthenticated_landing() -> None:
    """Put required sign-in on the main canvas, including on narrow screens."""
    with tile(key="sign_in"):
        _render_brand()
        st.markdown(
            '<div class="bank-page-title" role="heading" aria-level="1">Sign in</div>',
            unsafe_allow_html=True,
        )
        if not get_settings().public_demo_mode:
            st.info(
                (
                    "Connected FastAPI Backend Mode is active. Use your workspace account."
                    if is_api_mode_enabled()
                    else "Authentication is required by default. Use your workspace account."
                ),
                icon=":material/lock:",
            )
        _render_public_demo_accounts()
        _render_sign_in_fields()
        st.caption(
            "AI output in this workbench is advisory. Credit decisions are made by authorised underwriters."
        )
        if landing_available() and st.button(
            "About this project",
            key="ui_btn_back_to_overview",
            icon=":material/arrow_back:",
            type="tertiary",
        ):
            show_overview()
            st.rerun()


def render_dashboard() -> None:
    """Render the complete Streamlit application controller with dual-theme styling."""
    settings = get_settings()
    api_mode = is_api_mode_enabled()
    if not api_mode:
        init_db()
    init_session_state(default_applicant_ref_fn=generate_applicant_reference)

    # Apply chosen Light or Dark theme tokens cleanly on every rerun
    apply_fintech_styles(get_ui_theme())

    # Fail closed if production configuration lacks secure secrets/CORS rules
    try:
        settings.validate_production_security()
    except RuntimeError as exc:
        st.error(f"Startup Blocked — Security Misconfiguration: {exc}")
        return

    auth_user = get_authenticated_ui_user(revalidate=True)
    if (settings.is_streamlit_auth_enforced() or api_mode) and auth_user is None:
        # First visit: the project landing page; its Launch button opens sign-in.
        if landing_available() and not wants_sign_in():
            render_landing_page()
            return
        _render_unauthenticated_landing()
        return

    active_role = auth_user.role if auth_user is not None else None
    allowed_pages = sidebar_pages_for_role(active_role)

    with st.sidebar:
        _render_brand()
        current_page = st.session_state.get(STATE_CURRENT_PAGE, "Dashboard")
        parent = nav_parent(current_page)
        # Keep the highlighted destination in step with programmatic
        # navigation (navigate_to); user clicks are handled in the callback.
        # A sub-page (a case, or an Oversight tab opened directly) leaves no
        # destination selected, so clicking its parent still navigates back.
        if st.session_state.get("_ui_nav_synced_page") != current_page:
            st.session_state["_ui_nav_synced_page"] = current_page
            if current_page in allowed_pages:
                st.session_state["sidebar_nav_radio"] = current_page
            elif parent in allowed_pages:
                st.session_state["sidebar_nav_radio"] = None
        selected = st.session_state.get("sidebar_nav_radio")
        if selected is not None and selected not in allowed_pages:
            st.session_state["sidebar_nav_radio"] = allowed_pages[0]
        st.radio(
            "Navigation",
            options=allowed_pages,
            format_func=lambda p: format_sidebar_nav_option(p, active_role),
            key="sidebar_nav_radio",
            on_change=_on_nav_change,
            label_visibility="collapsed",
        )
        _render_sidebar_session(auth_user)
        _render_sidebar_theme_toggle()

    if api_mode:
        api_client = build_ui_api_client()
        if api_client is None:
            render_alert_box(
                "Backend API Configuration Error",
                "API_BASE_URL is configured but the API client could not be initialized.",
                variant="danger",
            )
            return
        try:
            catalog = api_client.list_applicants(limit=500)
        except ApiClientError as exc:
            render_alert_box(
                "Backend API Unavailable",
                f"Failed to load applications from FastAPI without falling back locally: {exc.message}",
                variant="danger",
            )
            return
    else:
        catalog = load_applicant_catalog()

    app_ids = [rec["applicant_id"] for rec in catalog]
    apply_pending_state_transitions(app_ids)

    active_page = st.session_state.get(STATE_CURRENT_PAGE, "Dashboard")
    if active_page not in NAV_PAGES:
        active_page = "Dashboard"
    # The intake view applies its own read-only restriction, so a reviewer
    # following a supplementary-upload request can still see the case there.
    if active_page != "New Application" and not can_role_access_page(
        active_role, active_page
    ):
        role_label = (
            active_role.value.replace("_", " ").title() if active_role else "unknown"
        )
        st.error(
            f"Access denied: your role ({role_label}) cannot open this page. "
            "Choose a page from the sidebar.",
            icon=":material/block:",
        )
        return

    if active_page == "Dashboard":
        render_dashboard_overview(catalog=catalog)
    elif active_page == "New Application":
        render_new_application_view()
    elif active_page == "Applications":
        render_applications_directory_view()
    elif active_page in CASE_PAGES:
        render_case_page(CASE_TAB_FOR_PAGE.get(active_page))
    elif active_page == "Underwriter Review Queue":
        render_underwriter_review_queue_view()
    elif active_page in {"Oversight", "Portfolio", "Audit History"}:
        render_oversight_view(
            "Audit trail" if active_page == "Audit History" else "Portfolio"
        )
    elif active_page == "Controls & Administration":
        render_controls_administration_view()


__all__ = [
    "APPLICANTS_DATA_PATH",
    "DOCUMENTS_BASE_DIR",
    "configure_page",
    "execute_underwriting_pipeline",
    "format_eligibility_metrics_summary",
    "format_inr",
    "get_applicant_by_id",
    "has_document_package",
    "load_all_applicants_metadata",
    "render_dashboard",
]


if __name__ == "__main__":
    configure_page()
    render_dashboard()
