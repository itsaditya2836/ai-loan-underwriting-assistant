"""Session-State Management Helpers for the Streamlit Underwriting Workbench.

Centralizes navigation routing, theme state, multi-step wizard state, grouped
role-aware navigation labels, draft preservation across reruns, upload staging
buffers, result caching keyed by applicant/run ID, and duplicate-submission guards.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

import streamlit as st

from app.ui.api_client import ApiClientError, build_ui_api_client, is_api_mode_enabled

# Every routable page id. Several are legacy ids kept so existing deep links
# and helpers (navigate_to("Underwriting Results"), ...) keep working: they
# resolve to a tab of the Case page or of Oversight.
NAV_PAGES: tuple[str, ...] = (
    "Dashboard",
    "Applications",
    "Application Details",
    "New Application",
    "Document Review",
    "Underwriting Results",
    "Underwriter Review Queue",
    "Oversight",
    "Portfolio",
    "Audit History",
    "Controls & Administration",
)

# The destinations shown in the sidebar, in order. A role sees only those it
# is permitted to open; the Case page is reached from a list, not the sidebar.
SIDEBAR_PAGES: tuple[str, ...] = (
    "Dashboard",
    "Applications",
    "New Application",
    "Underwriter Review Queue",
    "Oversight",
    "Controls & Administration",
)

NAV_SIDEBAR_LABELS: Dict[str, str] = {
    "Dashboard": ":material/home: Home",
    "Applications": ":material/folder_open: Applications",
    "New Application": ":material/note_add: New application",
    "Underwriter Review Queue": ":material/inbox: Review queue",
    "Oversight": ":material/monitoring: Oversight",
    "Controls & Administration": ":material/settings: Administration",
}

# Pages that live under a sidebar destination (highlight the parent).
PAGE_PARENT: Dict[str, str] = {
    "Application Details": "Applications",
    "Document Review": "Applications",
    "Underwriting Results": "Applications",
    "Portfolio": "Oversight",
    "Audit History": "Oversight",
}

CASE_PAGES = frozenset(
    {"Application Details", "Document Review", "Underwriting Results"}
)
CASE_TABS: tuple[str, ...] = ("Summary", "Documents", "Analysis", "Review", "Activity")
# Legacy page ids and tab names mapped to the Case page tabs.
CASE_TAB_FOR_PAGE: Dict[str, str] = {
    "Document Review": "Documents",
    "Underwriting Results": "Analysis",
}
LEGACY_CASE_TABS: Dict[str, str] = {
    "Overview": "Summary",
    "Applicant Profile": "Summary",
    "Underwriting": "Analysis",
    "Human Review": "Review",
}

STATE_UI_THEME = "ui_theme"
STATE_CURRENT_PAGE = "ui_current_page"
STATE_SELECTED_APP_ID = "ui_selected_app_id"
STATE_SELECTED_RUN_ID = "ui_selected_run_id"
STATE_SELECTED_THREAD_ID = "ui_selected_thread_id"
STATE_WORKFLOW_CACHE = "ui_workflow_cache"
STATE_WORKFLOW_START_IN_PROGRESS = "ui_workflow_start_in_progress"
STATE_WORKFLOW_THREAD_DRAFTS = "_ui_workflow_thread_drafts"
STATE_INTAKE_WIZARD_STEP = "ui_intake_wizard_step"
STATE_INTAKE_DRAFT = "ui_intake_draft"
STATE_STAGED_UPLOADS = "ui_staged_uploads"
STATE_DOC_PREVIEW_CACHE = "ui_doc_preview_cache"
STATE_LIVE_ANALYSES = "ui_live_analyses"
STATE_SUBMITTED_HASHES = "ui_submitted_hashes"
STATE_INTAKE_SEED_REF = "ui_intake_seed_ref"
STATE_LAST_SUBMISSION_RECEIPT = "ui_last_submission_receipt"
STATE_SUBMISSION_IN_PROGRESS = "ui_submission_in_progress"
STATE_UPLOAD_COUNTER = "ui_upload_counter"
STATE_PENDING_NAV_PAGE = "_ui_pending_nav_page"
STATE_PENDING_NAV_APP_ID = "_ui_pending_nav_app_id"
STATE_PENDING_NAV_RUN_ID = "_ui_pending_nav_run_id"
STATE_PENDING_NAV_THREAD_ID = "_ui_pending_nav_thread_id"
STATE_PENDING_CLEAR_INTAKE = "_ui_pending_clear_intake"
STATE_PENDING_GEN_APP_ID = "_ui_pending_gen_app_id"
STATE_PENDING_LOAD_INTAKE = "_ui_pending_load_intake"
STATE_PENDING_WIZARD_STEP = "_ui_pending_wizard_step"
STATE_LAST_REVIEW_RECEIPT = "ui_last_review_receipt"
STATE_AUTH_ACCESS_TOKEN = "ui_auth_access_token"
STATE_AUTH_REFRESH_TOKEN = "ui_auth_refresh_token"
STATE_API_CURRENT_USER = "_ui_api_current_user"


def can_role_access_page(role: Optional[Any], page: str) -> bool:
    """Return whether an authenticated RBAC role is permitted to access a page."""
    if role is None:
        return True
    from app.auth.permissions import Permission, check_permission

    if page == "Underwriter Review Queue":
        return check_permission(
            role, Permission.REVIEW_VIEW_ASSIGNED
        ) or check_permission(role, Permission.REVIEW_VIEW_ALL)
    if page == "New Application":
        return check_permission(role, Permission.APPLICANT_CREATE) and check_permission(
            role, Permission.UNDERWRITING_INITIATE
        )
    if page in {"Applications", "Application Details"}:
        return check_permission(
            role, Permission.APPLICANT_VIEW_OWN
        ) or check_permission(role, Permission.APPLICANT_VIEW_ALL)
    if page == "Document Review":
        return check_permission(role, Permission.DOCUMENT_VIEW)
    if page == "Underwriting Results":
        return check_permission(role, Permission.UNDERWRITING_VIEW_RESULTS)
    if page == "Audit History":
        return check_permission(role, Permission.AUDIT_VIEW_ALL) or check_permission(
            role, Permission.AUDIT_VIEW_OWN
        )
    if page in {"Portfolio", "Oversight"}:
        return check_permission(role, Permission.AUDIT_VIEW_ALL)
    if page == "Controls & Administration":
        return check_permission(role, Permission.SETTINGS_VIEW)
    return True


def format_sidebar_nav_option(page: str, role: Optional[Any] = None) -> str:
    """Return the sidebar label for a destination."""
    return NAV_SIDEBAR_LABELS.get(page, page)


def sidebar_pages_for_role(role: Optional[Any]) -> List[str]:
    """Return the sidebar destinations a role may open (all when auth is off)."""
    return [p for p in SIDEBAR_PAGES if can_role_access_page(role, p)]


def nav_parent(page: str) -> str:
    """Return the sidebar destination that owns a page."""
    return PAGE_PARENT.get(page, page)


def default_intake_draft(applicant_id: str = "") -> Dict[str, Any]:
    """Return a clean initial applicant draft matching the authoritative Applicant schema."""
    return {
        "applicant_id": applicant_id,
        "name": "",
        "age": 30,
        "employment_type": "Salaried",
        "employment_years": 3.0,
        "monthly_income": 75000.0,
        "monthly_expenses": None,
        "existing_emi": 0.0,
        "number_of_dependents": None,
        "credit_score": 720,
        "bank_balance": 100000.0,
        "loan_amount": 300000.0,
        "loan_tenure": 36,
    }


def init_session_state(default_applicant_ref_fn: Optional[Any] = None) -> None:
    """Initialize all required session-state containers safely once per session."""
    if STATE_UI_THEME not in st.session_state:
        st.session_state[STATE_UI_THEME] = "light"

    if STATE_CURRENT_PAGE not in st.session_state:
        st.session_state[STATE_CURRENT_PAGE] = "Dashboard"

    if STATE_SELECTED_APP_ID not in st.session_state:
        st.session_state[STATE_SELECTED_APP_ID] = None

    if STATE_SELECTED_RUN_ID not in st.session_state:
        st.session_state[STATE_SELECTED_RUN_ID] = None

    if STATE_INTAKE_WIZARD_STEP not in st.session_state:
        st.session_state[STATE_INTAKE_WIZARD_STEP] = 1

    if STATE_INTAKE_SEED_REF not in st.session_state:
        seed = default_applicant_ref_fn() if callable(default_applicant_ref_fn) else ""
        st.session_state[STATE_INTAKE_SEED_REF] = seed

    if STATE_INTAKE_DRAFT not in st.session_state:
        st.session_state[STATE_INTAKE_DRAFT] = default_intake_draft(
            st.session_state[STATE_INTAKE_SEED_REF]
        )

    if STATE_STAGED_UPLOADS not in st.session_state:
        st.session_state[STATE_STAGED_UPLOADS] = []

    if STATE_DOC_PREVIEW_CACHE not in st.session_state:
        st.session_state[STATE_DOC_PREVIEW_CACHE] = {}

    if STATE_LIVE_ANALYSES not in st.session_state:
        st.session_state[STATE_LIVE_ANALYSES] = {}

    if STATE_SUBMITTED_HASHES not in st.session_state:
        st.session_state[STATE_SUBMITTED_HASHES] = {}

    if STATE_LAST_SUBMISSION_RECEIPT not in st.session_state:
        st.session_state[STATE_LAST_SUBMISSION_RECEIPT] = None

    if STATE_SUBMISSION_IN_PROGRESS not in st.session_state:
        st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False

    if STATE_UPLOAD_COUNTER not in st.session_state:
        st.session_state[STATE_UPLOAD_COUNTER] = 0

    if STATE_SELECTED_THREAD_ID not in st.session_state:
        st.session_state[STATE_SELECTED_THREAD_ID] = None

    if STATE_WORKFLOW_CACHE not in st.session_state:
        st.session_state[STATE_WORKFLOW_CACHE] = {}

    if STATE_WORKFLOW_START_IN_PROGRESS not in st.session_state:
        st.session_state[STATE_WORKFLOW_START_IN_PROGRESS] = False

    if STATE_WORKFLOW_THREAD_DRAFTS not in st.session_state:
        st.session_state[STATE_WORKFLOW_THREAD_DRAFTS] = {}


def navigate_to(
    page: str,
    applicant_id: Optional[str] = None,
    run_id: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> None:
    """Queue navigation state atomically to apply safely before widgets instantiate on rerun."""
    if page in NAV_PAGES:
        st.session_state[STATE_CURRENT_PAGE] = page
        st.session_state[STATE_PENDING_NAV_PAGE] = page
    prev_app = st.session_state.get(STATE_SELECTED_APP_ID)
    if applicant_id is not None:
        st.session_state[STATE_SELECTED_APP_ID] = applicant_id
        st.session_state[STATE_PENDING_NAV_APP_ID] = applicant_id
        if applicant_id != prev_app and run_id is None:
            st.session_state[STATE_SELECTED_RUN_ID] = None
        if applicant_id != prev_app and thread_id is None:
            st.session_state[STATE_SELECTED_THREAD_ID] = None
    if run_id is not None:
        st.session_state[STATE_SELECTED_RUN_ID] = run_id
        st.session_state[STATE_PENDING_NAV_RUN_ID] = run_id
    if thread_id is not None:
        st.session_state[STATE_SELECTED_THREAD_ID] = thread_id
        st.session_state[STATE_PENDING_NAV_THREAD_ID] = thread_id


def queue_wizard_step(step: int) -> None:
    """Queue intake wizard step change before next rerun."""
    st.session_state[STATE_PENDING_WIZARD_STEP] = max(1, min(4, int(step)))


def navigate_to_case_tab(
    applicant_id: str,
    tab: str,
    *,
    run_id: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> None:
    """Open a specific authorized tab for the selected case."""
    tab = LEGACY_CASE_TABS.get(tab, tab)
    st.session_state["_ui_case_default_tab"] = (applicant_id, tab)
    navigate_to("Application Details", applicant_id, run_id, thread_id)


def navigate_to_case_review(
    role: Optional[Any],
    applicant_id: str,
    *,
    run_id: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> None:
    if can_role_access_page(role, "Underwriter Review Queue"):
        navigate_to("Underwriter Review Queue", applicant_id, run_id, thread_id)
    else:
        navigate_to_case_tab(applicant_id, "Review", run_id=run_id, thread_id=thread_id)


def apply_pending_state_transitions(available_app_ids: List[str]) -> None:
    """Apply queued navigation/reset transitions before Streamlit renders widgets."""
    if STATE_PENDING_NAV_PAGE in st.session_state:
        page = st.session_state.pop(STATE_PENDING_NAV_PAGE)
        st.session_state[STATE_CURRENT_PAGE] = page

    if STATE_PENDING_NAV_APP_ID in st.session_state:
        prev_app = st.session_state.get(STATE_SELECTED_APP_ID)
        aid = st.session_state.pop(STATE_PENDING_NAV_APP_ID)
        st.session_state[STATE_SELECTED_APP_ID] = aid
        if aid != prev_app and STATE_PENDING_NAV_THREAD_ID not in st.session_state:
            st.session_state[STATE_SELECTED_THREAD_ID] = None
        if aid in available_app_ids:
            for wk in (
                "sidebar_app_selector",
                "results_app_selector",
                "details_app_selector",
                "doc_review_app_selector",
                "rq_selected_case_id",
            ):
                st.session_state[wk] = aid

    if STATE_PENDING_WIZARD_STEP in st.session_state:
        st.session_state[STATE_INTAKE_WIZARD_STEP] = st.session_state.pop(
            STATE_PENDING_WIZARD_STEP
        )

    if STATE_PENDING_LOAD_INTAKE in st.session_state:
        draft_payload = st.session_state.pop(STATE_PENDING_LOAD_INTAKE)
        st.session_state[STATE_INTAKE_SEED_REF] = draft_payload.get("applicant_id", "")
        st.session_state[STATE_INTAKE_DRAFT] = draft_payload
        st.session_state[STATE_STAGED_UPLOADS] = []
        st.session_state[STATE_DOC_PREVIEW_CACHE] = {}
        st.session_state[STATE_INTAKE_WIZARD_STEP] = 3
        st.session_state[STATE_UPLOAD_COUNTER] = (
            int(st.session_state.get(STATE_UPLOAD_COUNTER, 0)) + 1
        )
        for key in list(st.session_state.keys()):
            if isinstance(key, str) and key.startswith("intake_field_"):
                del st.session_state[key]

    if STATE_PENDING_NAV_RUN_ID in st.session_state:
        rid = st.session_state.pop(STATE_PENDING_NAV_RUN_ID)
        st.session_state[STATE_SELECTED_RUN_ID] = rid

    if STATE_PENDING_NAV_THREAD_ID in st.session_state:
        tid = st.session_state.pop(STATE_PENDING_NAV_THREAD_ID)
        st.session_state[STATE_SELECTED_THREAD_ID] = tid

    if STATE_PENDING_CLEAR_INTAKE in st.session_state:
        new_ref = st.session_state.pop(STATE_PENDING_CLEAR_INTAKE)
        st.session_state[STATE_INTAKE_SEED_REF] = new_ref
        st.session_state[STATE_INTAKE_DRAFT] = default_intake_draft(new_ref)
        st.session_state[STATE_STAGED_UPLOADS] = []
        st.session_state[STATE_DOC_PREVIEW_CACHE] = {}
        st.session_state[STATE_INTAKE_WIZARD_STEP] = 1
        st.session_state[STATE_UPLOAD_COUNTER] = (
            int(st.session_state.get(STATE_UPLOAD_COUNTER, 0)) + 1
        )
        for key in list(st.session_state.keys()):
            if isinstance(key, str) and key.startswith("intake_field_"):
                del st.session_state[key]

    if STATE_PENDING_GEN_APP_ID in st.session_state:
        fresh_id = st.session_state.pop(STATE_PENDING_GEN_APP_ID)
        draft = dict(st.session_state.get(STATE_INTAKE_DRAFT) or default_intake_draft())
        draft["applicant_id"] = fresh_id
        st.session_state[STATE_INTAKE_SEED_REF] = fresh_id
        st.session_state[STATE_INTAKE_DRAFT] = draft
        st.session_state["intake_field_applicant_id"] = fresh_id


def clear_intake_after_submission(new_applicant_ref: str) -> None:
    """Queue draft & upload buffer reset safely without mutating post-render widget keys."""
    st.session_state[STATE_PENDING_CLEAR_INTAKE] = new_applicant_ref


def queue_new_applicant_ref(fresh_id: str) -> None:
    """Queue applicant ID widget update before next rerun renders widgets."""
    st.session_state[STATE_PENDING_GEN_APP_ID] = fresh_id


def queue_existing_applicant_for_intake(app_record: Dict[str, Any]) -> None:
    """Queue preloading an existing applicant record cleanly into New Application wizard."""
    draft = default_intake_draft(str(app_record.get("applicant_id", "")))
    for k in draft:
        if k in app_record:
            draft[k] = app_record[k]
    st.session_state[STATE_PENDING_LOAD_INTAKE] = draft


def store_live_result(
    applicant_id: str,
    result_bundle: Dict[str, Any],
) -> None:
    """Cache latest execution bundle scoped cleanly per applicant_id."""
    live_map: Dict[str, Dict[str, Any]] = st.session_state.setdefault(
        STATE_LIVE_ANALYSES, {}
    )
    live_map[applicant_id] = result_bundle
    st.session_state[STATE_SELECTED_APP_ID] = applicant_id
    if result_bundle.get("run_id"):
        st.session_state[STATE_SELECTED_RUN_ID] = result_bundle["run_id"]


def get_live_result(applicant_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Return cached live result strictly for the requested applicant_id (never cross-leaked)."""
    if not applicant_id:
        return None
    live_map: Dict[str, Dict[str, Any]] = st.session_state.get(STATE_LIVE_ANALYSES, {})
    return live_map.get(applicant_id)


def get_staged_uploads() -> List[Dict[str, Any]]:
    """Return current session staged upload entries."""
    return list(st.session_state.get(STATE_STAGED_UPLOADS, []))


_WORKFLOW_ALLOWLIST_KEYS = frozenset(
    {
        "application_id",
        "thread_id",
        "run_id",
        "status",
        "workflow_status",
        "human_review_status",
        "interrupted",
        "human_review_required",
        "final_loan_execution_authorized",
        "interrupt_payload",
        "state_summary",
        "routing_decisions",
        "budget_summary",
        "initiated_by_user_id",
        "initiated_by_username",
        "initiated_by_role",
        "legacy_projection_synced",
        "legacy_sync_recoverable",
        "legacy_sync_status",
        "legacy_run_id",
        "error_code",
        "error_message",
        "thread",
    }
)


def get_or_create_workflow_draft_thread_id(applicant_id: str) -> str:
    """Return a stable session thread_id for an applicant workflow initiation attempt."""
    clean_app = re.sub(r"[^A-Za-z0-9._-]", "-", str(applicant_id or "case"))[:48]
    drafts: Dict[str, str] = st.session_state.setdefault(
        STATE_WORKFLOW_THREAD_DRAFTS, {}
    )
    existing = drafts.get(clean_app)
    if existing:
        return existing
    created = f"wf-{clean_app}-{uuid.uuid4().hex[:8]}"
    drafts[clean_app] = created
    return created


def clear_workflow_draft_thread_id(applicant_id: str) -> None:
    """Clear the draft thread_id after completion or explicit reset."""
    clean_app = re.sub(r"[^A-Za-z0-9._-]", "-", str(applicant_id or "case"))[:48]
    drafts = st.session_state.get(STATE_WORKFLOW_THREAD_DRAFTS)
    if isinstance(drafts, dict):
        drafts.pop(clean_app, None)


def clear_stale_workflow_context(applicant_id: Optional[str]) -> None:
    """Clear selected thread_id if it belongs to a different application."""
    cur_thread = st.session_state.get(STATE_SELECTED_THREAD_ID)
    if not cur_thread:
        return
    cache: Dict[str, Dict[str, Any]] = st.session_state.get(STATE_WORKFLOW_CACHE, {})
    for key, snap in cache.items():
        if key.endswith(f"::{cur_thread}") or snap.get("thread_id") == cur_thread:
            snap_app = snap.get("application_id")
            if snap_app and applicant_id and snap_app != applicant_id:
                st.session_state[STATE_SELECTED_THREAD_ID] = None
            return


def store_workflow_snapshot(
    applicant_id: str,
    thread_id: str,
    payload: Dict[str, Any],
    *,
    queue_nav: bool = False,
) -> None:
    """Cache strictly allowlisted API workflow projection keyed by (applicant_id, thread_id)."""
    if not applicant_id or not thread_id or not isinstance(payload, dict):
        return
    sanitized = {k: v for k, v in payload.items() if k in _WORKFLOW_ALLOWLIST_KEYS}
    sanitized.setdefault("application_id", applicant_id)
    sanitized.setdefault("thread_id", thread_id)
    cache: Dict[str, Dict[str, Any]] = st.session_state.setdefault(
        STATE_WORKFLOW_CACHE, {}
    )
    cache[f"{applicant_id}::{thread_id}"] = sanitized
    st.session_state[STATE_SELECTED_APP_ID] = applicant_id
    st.session_state[STATE_SELECTED_THREAD_ID] = thread_id
    run_id = sanitized.get("run_id") or (
        (sanitized.get("thread") or {}).get("latest_run_id")
        if isinstance(sanitized.get("thread"), dict)
        else None
    )
    if run_id:
        st.session_state[STATE_SELECTED_RUN_ID] = run_id
    if queue_nav:
        st.session_state[STATE_PENDING_NAV_APP_ID] = applicant_id
        st.session_state[STATE_PENDING_NAV_THREAD_ID] = thread_id
        if run_id:
            st.session_state[STATE_PENDING_NAV_RUN_ID] = run_id


def get_workflow_snapshot(
    applicant_id: Optional[str], thread_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Return cached workflow snapshot strictly scoped to applicant_id/thread_id."""
    if not applicant_id:
        return None
    cache: Dict[str, Dict[str, Any]] = st.session_state.get(STATE_WORKFLOW_CACHE, {})
    if thread_id:
        return cache.get(f"{applicant_id}::{thread_id}")
    for key, snap in reversed(list(cache.items())):
        if key.startswith(f"{applicant_id}::"):
            return snap
    return None


def clear_workflow_cache(applicant_id: Optional[str] = None) -> None:
    """Clear workflow UI cache globally or for one applicant_id."""
    if applicant_id is None:
        st.session_state[STATE_WORKFLOW_CACHE] = {}
        st.session_state[STATE_SELECTED_THREAD_ID] = None
        return
    cache: Dict[str, Dict[str, Any]] = st.session_state.get(STATE_WORKFLOW_CACHE, {})
    for key in list(cache.keys()):
        if key.startswith(f"{applicant_id}::"):
            cache.pop(key, None)


def get_authenticated_ui_user(*, revalidate: bool = False) -> Optional[Any]:
    """Verify the session access token via FastAPI (/auth/me) in API mode or AuthService locally."""
    token = st.session_state.get(STATE_AUTH_ACCESS_TOKEN)
    if not token:
        st.session_state.pop(STATE_API_CURRENT_USER, None)
        return None

    if is_api_mode_enabled():
        cached = st.session_state.get(STATE_API_CURRENT_USER)
        if (
            not revalidate
            and isinstance(cached, tuple)
            and len(cached) == 2
            and cached[0] == str(token)
        ):
            return cached[1]
        client = build_ui_api_client()
        if client is None:
            return None
        try:
            from app.auth.models import UserPublic

            me_payload = client.get_me()
            user_obj = UserPublic.model_validate(me_payload)
            active_token = st.session_state.get(STATE_AUTH_ACCESS_TOKEN) or str(token)
            st.session_state[STATE_API_CURRENT_USER] = (str(active_token), user_obj)
            return user_obj
        except ApiClientError as exc:
            if exc.kind == "auth_error":
                clear_authenticated_ui_session()
            return None
        except Exception:
            return None

    try:
        from app.auth.service import AuthenticationError, AuthService

        auth = AuthService()
        return auth.get_current_user(str(token))
    except AuthenticationError:
        clear_authenticated_ui_session()
        return None
    except Exception:
        return None


def clear_authenticated_ui_session() -> None:
    """Discard credentials and case data before another user can sign in."""
    for key in (
        STATE_AUTH_ACCESS_TOKEN,
        STATE_AUTH_REFRESH_TOKEN,
        STATE_API_CURRENT_USER,
        STATE_WORKFLOW_CACHE,
        STATE_WORKFLOW_THREAD_DRAFTS,
        STATE_WORKFLOW_START_IN_PROGRESS,
        STATE_DOC_PREVIEW_CACHE,
        STATE_LIVE_ANALYSES,
        STATE_STAGED_UPLOADS,
        STATE_INTAKE_DRAFT,
        STATE_INTAKE_SEED_REF,
        STATE_INTAKE_WIZARD_STEP,
        STATE_LAST_SUBMISSION_RECEIPT,
        STATE_LAST_REVIEW_RECEIPT,
        STATE_SUBMITTED_HASHES,
        STATE_SUBMISSION_IN_PROGRESS,
        STATE_UPLOAD_COUNTER,
        STATE_PENDING_NAV_PAGE,
        STATE_PENDING_NAV_APP_ID,
        STATE_PENDING_NAV_RUN_ID,
        STATE_PENDING_NAV_THREAD_ID,
        STATE_PENDING_CLEAR_INTAKE,
        STATE_PENDING_GEN_APP_ID,
        STATE_PENDING_LOAD_INTAKE,
        STATE_PENDING_WIZARD_STEP,
    ):
        st.session_state.pop(key, None)
    for key in list(st.session_state):
        if key.startswith("intake_field_"):
            st.session_state.pop(key, None)
    st.session_state[STATE_SELECTED_APP_ID] = None
    st.session_state[STATE_SELECTED_THREAD_ID] = None
    st.session_state[STATE_SELECTED_RUN_ID] = None
    st.session_state[STATE_CURRENT_PAGE] = "Dashboard"


def logout_ui_session() -> None:
    """Revoke refresh tokens and clear UI session authentication and workflow caches."""
    if is_api_mode_enabled():
        token = st.session_state.get(STATE_AUTH_ACCESS_TOKEN)
        if token:
            try:
                client = build_ui_api_client()
                if client is not None:
                    client.logout()
            except Exception:
                pass
    else:
        user = get_authenticated_ui_user()
        if user is not None:
            try:
                from app.auth.service import AuthService

                AuthService().logout(user.user_id)
            except Exception:
                pass
    clear_authenticated_ui_session()
