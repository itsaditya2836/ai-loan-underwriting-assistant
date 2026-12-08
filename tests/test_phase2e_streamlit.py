"""Phase 2E-B3 tests for FastAPI UI client and Streamlit-to-LangGraph integration."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app.api import dependencies as api_deps
from app.api.main import app as fastapi_app
from app.api.routes import documents as documents_route
from app.auth.models import Role, UserCreate
from app.database import init_db
from app.schemas.applicant import Applicant
from app.ui import api_client as ui_api_client
from app.ui.api_client import ApiClientError, UnderwritingApiClient
from config.settings import get_settings
from tests.dossier_fixtures import copy_dossier_with_reference, enroll_fixture_dossiers

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_api_streamlit_env(tmp_path, monkeypatch):
    """Configure isolated SQLite DB, LangGraph checkpoints, and API mode for Streamlit tests."""
    db_file = tmp_path / "phase2e_b3_ui.db"
    cp_file = tmp_path / "phase2e_b3_checkpoints.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(cp_file))
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    monkeypatch.setenv("GROQ_ENABLED", "false")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("WORKFLOW_INTERRUPT_ON_REVIEW", "true")
    get_settings.cache_clear()
    api_deps.reset_auth_service()
    api_deps.reset_workflow_service()
    init_db()

    auth = api_deps.get_auth_service()
    auth.init_tables()
    for uname, role in (
        ("b3_officer", Role.LOAN_OFFICER),
        ("b3_uw", Role.UNDERWRITER),
        ("b3_sup", Role.SUPERVISOR),
        ("b3_admin", Role.ADMINISTRATOR),
    ):
        auth.create_user(
            UserCreate(
                username=uname,
                full_name=f"User {uname}",
                email=f"{uname}@example.com",
                password="StrongPassword!1",
                role=role,
            )
        )

    yield {"db_file": db_file, "cp_file": cp_file}

    monkeypatch.setattr(ui_api_client, "_CUSTOM_CLIENT_FACTORY", None)
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.delenv("STREAMLIT_AUTH_REQUIRED", raising=False)
    api_deps.reset_workflow_service()
    api_deps.reset_auth_service()
    get_settings.cache_clear()


# ==============================================================================
# 1. API CLIENT UNIT TESTS (ERROR HANDLING, REDACTION, REFRESH, NO RETRIES)
# ==============================================================================


def test_api_client_validates_base_url_and_scrubs_tokens():
    """Verify URL validation and redaction of Bearer tokens and raw JWT strings."""
    with pytest.raises(ValueError, match="http:// or https://"):
        UnderwritingApiClient("ftp://invalid-host")

    secret_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1MSJ9.supersecretvalue123"

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={
                "detail": f"Denied with header Bearer {secret_jwt} and token {secret_jwt}"
            },
        )

    transport = httpx.MockTransport(_handler)
    client = UnderwritingApiClient(
        "http://backend.local",
        access_token=secret_jwt,
        client_factory=lambda **kw: httpx.Client(transport=transport, **kw),
    )

    with pytest.raises(ApiClientError) as exc_info:
        client.get_me()

    err = exc_info.value
    assert err.kind == "forbidden"
    assert err.status_code == 403
    assert secret_jwt not in err.message
    assert "[REDACTED]" in err.message


def test_api_client_401_refreshes_once_and_clears_on_invalid_refresh():
    """Verify 401 triggers single token refresh + replay, and clears session when refresh fails."""
    calls: list[str] = []
    updated_pairs: list[tuple[str, str]] = []
    invalidated: list[bool] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method}:{request.url.path}")
        if request.url.path == "/api/v1/auth/refresh":
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh-access-token",
                    "refresh_token": "fresh-refresh-token",
                    "token_type": "bearer",
                },
            )
        auth_header = request.headers.get("Authorization", "")
        if auth_header == "Bearer expired-access":
            return httpx.Response(401, json={"detail": "Access token expired"})
        return httpx.Response(200, json={"username": "u_ok"})

    transport = httpx.MockTransport(_handler)
    client = UnderwritingApiClient(
        "http://backend.local",
        access_token="expired-access",
        refresh_token="valid-refresh",
        on_tokens_updated=lambda a, r: updated_pairs.append((a, r)),
        on_auth_invalidated=lambda: invalidated.append(True),
        client_factory=lambda **kw: httpx.Client(transport=transport, **kw),
    )

    me = client.get_me()
    assert me["username"] == "u_ok"
    assert updated_pairs == [("fresh-access-token", "fresh-refresh-token")]
    assert not invalidated
    assert calls == [
        "GET:/api/v1/auth/me",
        "POST:/api/v1/auth/refresh",
        "GET:/api/v1/auth/me",
    ]

    # When refresh also returns 401, auth is invalidated immediately
    def _fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "Expired or revoked"})

    client_fail = UnderwritingApiClient(
        "http://backend.local",
        access_token="expired-access",
        refresh_token="bad-refresh",
        on_auth_invalidated=lambda: invalidated.append(True),
        client_factory=lambda **kw: httpx.Client(
            transport=httpx.MockTransport(_fail_handler), **kw
        ),
    )
    with pytest.raises(ApiClientError) as exc_info:
        client_fail.get_me()
    assert exc_info.value.kind == "auth_error"
    assert invalidated == [True]


def test_api_client_timeout_connection_and_no_nonidempotent_post_retry():
    """Verify timeout/connection failures surface cleanly and POSTs never auto-retry."""
    post_attempts = 0

    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_attempts
        post_attempts += 1
        raise httpx.ReadTimeout("Simulated slow workflow start", request=request)

    client_to = UnderwritingApiClient(
        "http://backend.local",
        access_token="tok-123456",
        client_factory=lambda **kw: httpx.Client(
            transport=httpx.MockTransport(_timeout_handler), **kw
        ),
    )
    with pytest.raises(ApiClientError) as exc_timeout:
        client_to.start_workflow("APP-TIMEOUT")
    assert exc_timeout.value.kind == "timeout"
    assert exc_timeout.value.retryable is False
    assert post_attempts == 1

    conn_attempts = 0

    def _conn_handler(request: httpx.Request) -> httpx.Response:
        nonlocal conn_attempts
        conn_attempts += 1
        raise httpx.ConnectError("Connection refused", request=request)

    client_conn = UnderwritingApiClient(
        "http://backend.local",
        access_token="tok-123456",
        client_factory=lambda **kw: httpx.Client(
            transport=httpx.MockTransport(_conn_handler), **kw
        ),
    )
    with pytest.raises(ApiClientError) as exc_conn:
        client_conn.submit_review({"application_id": "APP-1"})
    assert exc_conn.value.kind == "connection_error"
    assert conn_attempts == 1


def test_api_client_error_taxonomy_and_fastapi_detail_parsing():
    """Verify 404, 409, 422 Pydantic list, and 503 structured error parsing."""
    responses = iter(
        [
            httpx.Response(404, json={"detail": "Thread missing"}),
            httpx.Response(409, json={"detail": "Workflow already active"}),
            httpx.Response(
                422,
                json={
                    "detail": [{"loc": ["body", "decision_reason"], "msg": "too short"}]
                },
            ),
            httpx.Response(
                503,
                json={"detail": {"error_code": "DB_DOWN", "message": "Store offline"}},
            ),
        ]
    )
    client = UnderwritingApiClient(
        "http://backend.local",
        access_token="tok-123456",
        client_factory=lambda **kw: httpx.Client(
            transport=httpx.MockTransport(lambda _r: next(responses)), **kw
        ),
    )

    for expected_kind, expected_code, fn in (
        ("not_found", None, lambda: client.get_thread_state("wf-x")),
        ("conflict", None, lambda: client.start_workflow("APP-1")),
        ("validation_error", None, lambda: client.submit_review({})),
        ("unavailable", "DB_DOWN", lambda: client.list_threads()),
    ):
        with pytest.raises(ApiClientError) as exc_info:
            fn()
        assert exc_info.value.kind == expected_kind
        assert exc_info.value.error_code == expected_code


# ==============================================================================
# 2. STREAMLIT APPTEST INTEGRATION AGAINST FASTAPI + LANGGRAPH
# ==============================================================================


def test_api_mode_requires_authentication_and_blocks_local_fallback(
    isolated_api_streamlit_env, monkeypatch
):
    """When API_BASE_URL is configured, unauthenticated users see sign-in gate with no local fallback."""
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        assert not at.exception
        assert any("Connected FastAPI Backend Mode" in str(i.value) for i in at.info)

        # Sign in as Loan Officer via /api/v1/auth/login
        at.text_input(key="ui_login_username").set_value("b3_officer")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        assert not at.exception
        assert "ui_auth_access_token" in at.session_state


def test_api_mode_intake_workflow_start_results_and_409_conflict(
    isolated_api_streamlit_env, monkeypatch
):
    """Loan Officer submits via API -> persistent LangGraph run -> hybrid results -> 409 refresh & app-switch clearing."""
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("b3_officer")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        assert not at.exception

        # Navigate to New Application wizard
        at.sidebar.radio(key="sidebar_nav_radio").set_value("New Application").run(
            timeout=20
        )
        at.text_input(key="intake_field_applicant_id").set_value("APP-API-UI-101")
        at.text_input(key="intake_field_name").set_value("Rohan Kulkarni")
        at.button(key="wizard_next_1").click().run(timeout=20)
        at.button(key="wizard_next_2").click().run(timeout=20)
        at.button(key="wizard_next_3").click().run(timeout=20)
        at.button(key="btn_submit_underwriting").click().run(timeout=30)
        assert not at.exception

        receipt = at.session_state["ui_last_submission_receipt"]
        assert receipt is not None
        assert receipt["applicant_id"] == "APP-API-UI-101"
        thread_id = receipt["thread_id"]
        assert thread_id
        assert at.session_state["ui_selected_thread_id"] == thread_id

        # Arbitrary rerun must NEVER create a duplicate workflow thread
        at.run(timeout=20)
        assert not at.exception
        svc = api_deps.get_workflow_service()
        threads_for_app = svc.list_threads(application_id="APP-API-UI-101")
        assert len(threads_for_app) == 1

        # Navigate across Applications, Application Details, and Underwriting Results
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Applications").run(
            timeout=20
        )
        assert not at.exception

        at.sidebar.radio(key="sidebar_nav_radio").set_value("Underwriting Results").run(
            timeout=25
        )
        assert not at.exception
        all_markdown = " ".join(str(m.value) for m in at.markdown)
        assert thread_id in all_markdown
        # Execution must explicitly show human approval is still required
        assert (
            "No (Human Sign-Off Required)"
            in " ".join(str(m.value) for m in [*at.markdown, *at.caption, *at.text])
            or "Execution Authorized" in all_markdown
        )

        # Test 409 Conflict handling when /start hits an active thread conflict
        original_start = UnderwritingApiClient.start_workflow

        def _conflict_start(self, applicant_id: str, **kwargs: Any) -> Dict[str, Any]:
            raise ApiClientError(
                f"Active workflow thread '{thread_id}' already exists.",
                status_code=409,
                kind="conflict",
            )

        monkeypatch.setattr(UnderwritingApiClient, "start_workflow", _conflict_start)
        at.button(key="btn_run_from_results").click().run(timeout=20)
        assert not at.exception
        assert len(svc.list_threads(application_id="APP-API-UI-101")) == 1
        assert any(
            "Showing the evaluation already in progress." in str(i.value)
            for i in at.info
        )
        monkeypatch.setattr(UnderwritingApiClient, "start_workflow", original_start)

        # Switching selected application must clear stale thread context
        at.selectbox(key="results_app_selector").set_value("APP0001").run(timeout=20)
        assert not at.exception
        assert at.session_state["ui_selected_app_id"] == "APP0001"
        assert at.session_state["ui_selected_thread_id"] is None


def test_api_mode_unified_review_conflict_and_sync_recovery(
    isolated_api_streamlit_env, monkeypatch
):
    """Underwriter reviews workflow run, handles 409 conflict & Maker-Checker, and recovers PENDING_SYNC."""
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        # Loan Officer starts workflow via API cleanly
        login_lo = tc.post(
            "/api/v1/auth/login",
            json={"username": "b3_officer", "password": "StrongPassword!1"},
        ).json()
        lo_headers = {"Authorization": f"Bearer {login_lo['access_token']}"}
        applicant_payload = Applicant(
            applicant_id="APP-API-REV-01",
            name="Meera Krishnan",
            age=35,
            employment_type="Salaried",
            employment_years=7.0,
            monthly_income=110000.0,
            existing_emi=5000.0,
            loan_amount=400000.0,
            loan_tenure=36,
            credit_score=775,
            bank_balance=250000.0,
        ).model_dump(mode="json")
        assert (
            tc.post(
                "/api/v1/applicants", json=applicant_payload, headers=lo_headers
            ).status_code
            == 201
        )
        start_resp = tc.post(
            "/api/v1/workflows/applications/APP-API-REV-01/start",
            json={"thread_id": "wf-rev-ui-01"},
            headers=lo_headers,
        )
        assert start_resp.status_code == 201
        start_data = start_resp.json()
        run_id = start_data["legacy_run_id"] or start_data["run_id"]

        # Start a second workflow and submit review while legacy projection transiently fails -> PENDING_RETRY
        assert (
            tc.post(
                "/api/v1/applicants",
                json={**applicant_payload, "applicant_id": "APP-API-SYNC-02"},
                headers=lo_headers,
            ).status_code
            == 201
        )
        sync_start = tc.post(
            "/api/v1/workflows/applications/APP-API-SYNC-02/start",
            json={"thread_id": "wf-sync-recover-02"},
            headers=lo_headers,
        )
        assert sync_start.status_code == 201
        login_sup = tc.post(
            "/api/v1/auth/login",
            json={"username": "b3_sup", "password": "StrongPassword!1"},
        ).json()
        sup_headers = {"Authorization": f"Bearer {login_sup['access_token']}"}
        with monkeypatch.context() as mp:
            mp.setattr(
                "app.orchestration.service.persist_legacy_audit_projection",
                MagicMock(side_effect=RuntimeError("Transient DB lock")),
            )
            sync_resume = tc.post(
                "/api/v1/workflows/threads/wf-sync-recover-02/resume",
                json={
                    "action": "APPROVE",
                    "decision_reason": "Supervisor approval during transient legacy outage",
                    "confirmed": True,
                },
                headers=sup_headers,
            )
            assert sync_resume.status_code == 200, sync_resume.text
            sync_data = sync_resume.json()
            assert sync_data["legacy_projection_synced"] is False
            assert sync_data["legacy_sync_recoverable"] is True
            assert sync_data["legacy_sync_status"] == "PENDING_RETRY"

        # Sign in as Underwriter in Streamlit AppTest
        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("b3_uw")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        assert not at.exception

        # Open APP-API-SYNC-02 in Underwriting Results -> verify PENDING_RETRY alert & recover via UI button
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Underwriting Results").run(
            timeout=25
        )
        at.selectbox(key="results_app_selector").set_value("APP-API-SYNC-02").run(
            timeout=25
        )
        assert not at.exception
        at.button(key="results_recover_sync_wf-sync-recover-02").click().run(timeout=25)
        assert not at.exception
        assert (
            tc.get(
                "/api/v1/workflows/threads/wf-sync-recover-02", headers=sup_headers
            ).json()["legacy_projection_synced"]
            is True
        )

        # Simulate stale 409 conflict when submitting review with outdated state before final approval
        def _conflict_submit(self, payload: Dict[str, Any]) -> Dict[str, Any]:
            raise ApiClientError(
                "Optimistic concurrency conflict: expected_previous_status='PENDING' does not match 'IN_REVIEW'.",
                status_code=409,
                kind="conflict",
            )

        orig_submit = UnderwritingApiClient.submit_review
        at.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        assert not at.exception
        at.selectbox(key="rq_selected_case_id").set_value("APP-API-REV-01").run(
            timeout=20
        )
        at.selectbox(key=f"rq_action_{run_id}").set_value("Approve")
        at.text_input(key=f"rq_reason_{run_id}").set_value(
            "Concurrent stale retry attempt"
        )
        at.checkbox(key=f"rq_confirm_{run_id}").set_value(True)
        at.run(timeout=20)
        monkeypatch.setattr(UnderwritingApiClient, "submit_review", _conflict_submit)
        at.button(key=f"rq_btn_submit_{run_id}").click().run(timeout=20)
        assert not at.exception
        assert any(
            "409" in str(e.value) for e in [*at.warning, *at.error, *at.markdown]
        )

        # Restore real submit_review and complete review on APP-API-REV-01 via /api/v1/reviews/submit
        monkeypatch.setattr(UnderwritingApiClient, "submit_review", orig_submit)
        at.button(key=f"rq_btn_submit_{run_id}").click().run(timeout=25)
        assert not at.exception

        rec_receipt = at.session_state["ui_last_review_receipt"]
        assert rec_receipt is not None
        assert rec_receipt["human_decision"] == "APPROVE"
        assert rec_receipt.get("_workflow_meta", {}).get("thread_id") == "wf-rev-ui-01"
        assert (
            rec_receipt.get("_workflow_meta", {}).get("workflow_status")
            == "human_reviewed"
        )


def test_api_mode_backend_unavailable_fails_explicitly_without_local_fallback(
    isolated_api_streamlit_env, monkeypatch
):
    """When FastAPI is unreachable, Streamlit shows explicit error and never falls back to local DB/pipeline."""
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    def _down_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/me":
            return httpx.Response(
                200,
                json={
                    "user_id": "u-down",
                    "username": "b3_officer",
                    "full_name": "Officer Down",
                    "email": "o@example.com",
                    "role": "LOAN_OFFICER",
                    "is_active": True,
                    "is_locked": False,
                    "last_login_at": None,
                },
            )
        raise httpx.ConnectError("Backend API offline", request=request)

    transport = httpx.MockTransport(_down_handler)
    monkeypatch.setattr(
        ui_api_client,
        "_CUSTOM_CLIENT_FACTORY",
        lambda **kw: httpx.Client(transport=transport, **kw),
    )

    at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py"))
    at.session_state["ui_auth_access_token"] = "signed-in-token"
    at.session_state["ui_auth_refresh_token"] = "refresh-token"
    at.run(timeout=20)
    assert not at.exception
    rendered_alerts = " ".join(
        str(x.value) for x in [*at.error, *at.warning, *at.markdown]
    )
    assert "Backend API Unavailable" in rendered_alerts
    assert "Unable to connect to backend API" in rendered_alerts


def test_api_mode_displays_additional_info_escalation_notice(
    isolated_api_streamlit_env, monkeypatch
):
    """C2-C UI: Escalated ADDITIONAL_INFO_REQUESTED workflow shows explicit notice and resumes via follow-up."""
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "b3_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        app_payload = Applicant(
            applicant_id="APP-UI-ESC-01",
            name="Nisha Verma",
            age=30,
            employment_type="Salaried",
            employment_years=4.0,
            monthly_income=95000.0,
            existing_emi=5000.0,
            loan_amount=350000.0,
            loan_tenure=36,
            credit_score=760,
            bank_balance=180000.0,
        ).model_dump(mode="json")
        assert (
            tc.post("/api/v1/applicants", json=app_payload, headers=lo_hdr).status_code
            == 201
        )
        st_resp = tc.post(
            "/api/v1/workflows/applications/APP-UI-ESC-01/start",
            json={"thread_id": "wf-ui-esc-01"},
            headers=lo_hdr,
        )
        assert st_resp.status_code == 201
        run_id = st_resp.json()["legacy_run_id"] or st_resp.json()["run_id"]

        uw_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "b3_uw", "password": "StrongPassword!1"},
        ).json()["access_token"]
        uw_hdr = {"Authorization": f"Bearer {uw_tok}"}
        esc_resp = tc.post(
            "/api/v1/workflows/threads/wf-ui-esc-01/resume",
            json={
                "action": "REQUEST_ADDITIONAL_INFO",
                "additional_info_request": "Submit verified Form 16 before approval.",
                "decision_reason": "Need verified Form 16 tax filing.",
                "confirmed": True,
            },
            headers=uw_hdr,
        )
        assert esc_resp.status_code == 200
        assert esc_resp.json()["interrupted"] is True
        assert esc_resp.json()["status"] == "escalated"

        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("b3_sup")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        at.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        at.selectbox(key="rq_selected_case_id").set_value("APP-UI-ESC-01").run(
            timeout=20
        )
        assert not at.exception
        all_ui_text = " ".join(
            str(x.value) for x in [*at.warning, *at.info, *at.markdown]
        )
        assert "Additional Information Required" in all_ui_text
        assert "Submit verified Form 16 before approval." in all_ui_text

        at.text_input(key=f"rq_return_notes_{run_id}").set_value(
            "Form 16 uploaded and verified against employer TDS."
        )
        at.button(key=f"rq_btn_return_pending_{run_id}").click().run(timeout=25)
        assert not at.exception
        resumed = tc.get(
            "/api/v1/workflows/threads/wf-ui-esc-01", headers=uw_hdr
        ).json()
        assert resumed["thread"]["workflow_status"] == "awaiting_human_review"
        assert resumed["thread"]["human_review_status"] == "PENDING"
        assert resumed["state_summary"]["additional_info_evidence_count"] == 1


def test_c2d_ui_displays_consistent_semantics_notices_in_results_and_review(
    isolated_api_streamlit_env, monkeypatch, tmp_path
):
    """C2-D (F-03) UI: Clean package reports CONSISTENT and shows explicit non-verification banner in Results & Review."""
    docs_root = tmp_path / "c2d_docs"
    app_id = "APP-C2D-UI-01"
    copy_dossier_with_reference(
        PROJECT_ROOT / "data" / "documents" / "APP0001", docs_root / app_id
    )
    enroll_fixture_dossiers(docs_root / app_id)
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(docs_root))
    monkeypatch.setattr(documents_route, "DOCUMENTS_BASE_DIR", str(docs_root))
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "b3_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        app_payload = Applicant(
            applicant_id=app_id,
            name="Harish Chauhan",
            age=24,
            employment_type="Salaried",
            employment_years=1.2,
            monthly_income=37500.0,
            existing_emi=16000.0,
            loan_amount=500000.0,
            loan_tenure=60,
            credit_score=584,
            bank_balance=140000.0,
            monthly_expenses=13500.0,
            number_of_dependents=3,
        ).model_dump(mode="json")
        assert (
            tc.post("/api/v1/applicants", json=app_payload, headers=lo_hdr).status_code
            == 201
        )
        r_start = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-c2d-ui-01"},
            headers=lo_hdr,
        )
        assert r_start.status_code == 201, r_start.text
        assert (
            r_start.json()["state_summary"]["document_verification_status"]
            == "CONSISTENT"
        )

        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("b3_sup")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        at.session_state["ui_selected_application_id"] = app_id
        at.session_state["ui_selected_thread_id"] = "wf-c2d-ui-01"

        # 1. Underwriting Results view renders CONSISTENT != HUMAN_VERIFIED notice
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Underwriting Results").run(
            timeout=25
        )
        assert not at.exception
        results_text = " ".join(
            str(x.value) for x in [*at.markdown, *at.info, *at.warning]
        )
        assert (
            "Verification Semantics Notice (CONSISTENT != HUMAN_VERIFIED)"
            in results_text
        )

        # 2. Underwriter Review Queue view renders CONSISTENT != HUMAN_VERIFIED notice
        at.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        at.selectbox(key="rq_selected_case_id").set_value(app_id).run(timeout=20)
        assert not at.exception
        review_text = " ".join(
            str(x.value) for x in [*at.markdown, *at.info, *at.warning, *at.caption]
        )
        assert (
            "Verification Semantics Notice (CONSISTENT != HUMAN_VERIFIED)"
            in review_text
        )
        assert (
            "CONSISTENT reflects agreement across available sources only" in review_text
        )


@pytest.mark.parametrize("end_session", ["revoked", "logout"])
def test_connected_session_end_clears_cached_case_and_draft(
    isolated_api_streamlit_env, tmp_path, monkeypatch, end_session
):
    from app.ui import state

    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(tmp_path / "docs"))
    get_settings.cache_clear()
    with TestClient(fastapi_app) as api:
        http_events = []

        class RecordingClient:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def request(self, method, url, **kwargs):
                http_events.append((method, url))
                return api.request(method, url, **kwargs)

        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_: RecordingClient()
        )

        at = AppTest.from_file(str(PROJECT_ROOT / "app/main.py")).run(timeout=15)

        def sign_in(username):
            at.text_input(key="ui_login_username").set_value(username)
            at.text_input(key="ui_login_password").set_value("StrongPassword!1")
            at.button(key="ui_btn_sign_in").click().run(timeout=15)

        def session_value(key):
            return at.session_state[key] if key in at.session_state else None

        sign_in("b3_officer")
        assert not at.exception
        old_access = at.session_state[state.STATE_AUTH_ACCESS_TOKEN]
        old_refresh = at.session_state[state.STATE_AUTH_REFRESH_TOKEN]
        at.session_state[state.STATE_SELECTED_APP_ID] = "APP-P5-PRIOR-OWNER"
        at.session_state[state.STATE_SELECTED_THREAD_ID] = "p5-prior-thread"
        at.session_state[state.STATE_WORKFLOW_CACHE] = {
            "APP-P5-PRIOR-OWNER::p5-prior-thread": {"run_id": "PRIOR-OWNER-RUN"}
        }
        at.session_state[state.STATE_LIVE_ANALYSES] = {
            "APP-P5-PRIOR-OWNER": {"private": True}
        }
        at.session_state[state.STATE_INTAKE_DRAFT] = {
            "name": "Prior Synthetic Applicant"
        }
        at.session_state[state.STATE_STAGED_UPLOADS] = [
            {"filename": "prior-synthetic.pdf"}
        ]
        at.session_state[state.STATE_DOC_PREVIEW_CACHE] = {
            "prior": b"private synthetic pdf"
        }
        at.session_state[state.STATE_PENDING_NAV_APP_ID] = "APP-P5-PRIOR-OWNER"

        if end_session == "revoked":
            credentials = api.post(
                "/api/v1/auth/login",
                json={
                    "username": "b3_admin",
                    "password": "StrongPassword!1",
                },
            ).json()
            user = api_deps.get_auth_service().get_user_by_username("b3_officer")
            assert (
                api.delete(
                    f"/api/v1/users/{user.user_id}",
                    headers={"Authorization": f"Bearer {credentials['access_token']}"},
                ).status_code
                == 204
            )
            http_events.clear()
            at.run(timeout=15)
            assert not any(path == "/api/v1/applicants" for _, path in http_events)
        else:
            http_events.clear()
            at.button(key="ui_btn_sign_out").click().run(timeout=15)
            assert ("POST", "/api/v1/auth/logout") in http_events

        assert not at.exception
        assert "ui_btn_sign_in" in {button.key for button in at.button}
        assert not session_value(state.STATE_AUTH_ACCESS_TOKEN)
        assert not session_value(state.STATE_AUTH_REFRESH_TOKEN)
        for key in (
            state.STATE_SELECTED_APP_ID,
            state.STATE_SELECTED_THREAD_ID,
            state.STATE_WORKFLOW_CACHE,
            state.STATE_LIVE_ANALYSES,
            state.STATE_STAGED_UPLOADS,
            state.STATE_DOC_PREVIEW_CACHE,
            state.STATE_PENDING_NAV_APP_ID,
        ):
            assert not session_value(key), key
        assert (session_value(state.STATE_INTAKE_DRAFT) or {}).get(
            "name"
        ) != "Prior Synthetic Applicant"
        assert (
            api.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {old_access}"}
            ).status_code
            == 401
        )
        assert (
            api.post(
                "/api/v1/auth/refresh", json={"refresh_token": old_refresh}
            ).status_code
            == 401
        )

        sign_in("b3_uw")
        assert not at.exception
        assert not session_value(state.STATE_WORKFLOW_CACHE)
        assert not session_value(state.STATE_STAGED_UPLOADS)
        rendered = "\n".join(str(item.value) for item in at.markdown)
        assert (
            "APP-P5-PRIOR-OWNER" not in rendered
            and "Prior Synthetic Applicant" not in rendered
        )


@pytest.mark.parametrize(
    "malformed",
    [None, [], {"access_token": []}, {"access_token": "access", "refresh_token": " "}],
)
def test_invalid_refresh_payload_invalidates_session_without_replaying(malformed):
    attempts, invalidated = [], []

    def handler(request):
        attempts.append(request.url.path)
        if request.url.path == "/api/v1/auth/refresh":
            return httpx.Response(200, json=malformed)
        return httpx.Response(401, json={"detail": "Session expired"})

    client = UnderwritingApiClient(
        "http://testserver",
        access_token="old-access",
        refresh_token="old-refresh",
        client_factory=lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
        on_auth_invalidated=lambda: invalidated.append(True),
    )
    with pytest.raises(ApiClientError) as failure:
        client.get_me()
    assert failure.value.status_code == 401
    assert invalidated == [True]
    assert attempts == ["/api/v1/auth/me", "/api/v1/auth/refresh"]


def test_connected_administration_portfolio_and_filtered_review_client(
    isolated_api_streamlit_env, tmp_path, monkeypatch
):
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(tmp_path / "docs"))
    get_settings.cache_clear()
    with TestClient(fastapi_app) as api:

        class RecordingClient:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def request(self, method, url, **kwargs):
                events.append((method, url))
                return api.request(method, url, **kwargs)

        events = []
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_: RecordingClient()
        )

        def session(user):
            client = UnderwritingApiClient(
                "http://testserver", client_factory=lambda **_: nullcontext(api)
            )
            client.access_token = client.login(user, "StrongPassword!1")["access_token"]
            return client

        administrator = session("b3_admin")
        officer = session("b3_officer")
        checker = session("b3_uw")
        applicant_id = "APP-P5-ADMIN-PORTFOLIO"
        application = Applicant(
            applicant_id=applicant_id,
            name="Synthetic Portfolio Applicant",
            age=35,
            employment_type="Salaried",
            employment_years=5,
            monthly_income=85_000,
            loan_amount=350_000,
            loan_tenure=36,
            credit_score=760,
        )
        officer.create_applicant(application.model_dump(mode="json"))
        thread = "p5-admin-portfolio"
        started = api.post(
            f"/api/v1/workflows/applications/{applicant_id}/start",
            headers={"Authorization": f"Bearer {officer.access_token}"},
            json={"thread_id": thread},
        )
        assert started.status_code == 201 and started.json()["interrupted"]
        outcome = checker.resume_thread(
            thread,
            {
                "action": "REJECT",
                "decision_reason": "Independent synthetic review completed.",
                "confirmed": True,
            },
        )
        assert outcome["human_review_status"] == "REJECTED"

        (review,) = administrator.list_audit_reviews(
            application_id_prefix=applicant_id,
            new_review_status="REJECTED",
            limit=10,
        )
        assert (review["application_id"], review["reviewer_user_id"]) == (
            applicant_id,
            checker.get_me()["user_id"],
        )
        assert (
            administrator.list_audit_reviews(application_id_prefix="NO-SUCH-PREFIX")
            == []
        )
        assert sum(row["total_runs"] for row in administrator.get_audit_trends()) == 1
        for method in (officer.list_users, officer.get_audit_trends):
            with pytest.raises(ApiClientError) as denied:
                method()
            assert denied.value.status_code == 403

        at = AppTest.from_file(str(PROJECT_ROOT / "app/main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("b3_admin")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        for page, expected_calls in (
            ("Portfolio", {"/api/v1/audit/summary", "/api/v1/audit/trends"}),
            (
                "Controls & Administration",
                {"/api/v1/integrations/status", "/api/v1/users"},
            ),
        ):
            events.clear()
            at.sidebar.radio(key="sidebar_nav_radio").set_value(page).run(timeout=20)
            assert not at.exception
            assert expected_calls.issubset(
                {path for method, path in events if method == "GET"}
            )
        text = "\n".join(str(item.value) for item in at.markdown)
        assert "b3_officer" in text and "b3_uw" in text
        assert (
            "Controls &amp; Administration" in text
            or "Controls & Administration" in text
        )


def test_session_helpers_scope_workflow_cache_and_staging():
    script = """
import streamlit as st
from app.ui.state import (
    STATE_STAGED_UPLOADS, clear_workflow_cache, get_staged_uploads,
    get_workflow_snapshot, init_session_state, store_workflow_snapshot,
)
init_session_state()
store_workflow_snapshot("APP-A", "thread-a", {"run_id": "first"})
store_workflow_snapshot("APP-B", "thread-b", {"run_id": "second"})
st.session_state[STATE_STAGED_UPLOADS] = [{"filename": "synthetic.pdf"}]
returned = get_staged_uploads()
returned.clear()
assert len(get_staged_uploads()) == 1
assert get_workflow_snapshot("APP-B", "thread-a") is None
assert get_workflow_snapshot("APP-A", "thread-a")["run_id"] == "first"
clear_workflow_cache("APP-A")
assert get_workflow_snapshot("APP-A") is None
assert get_workflow_snapshot("APP-B")["run_id"] == "second"
clear_workflow_cache()
assert get_workflow_snapshot("APP-B") is None
"""
    finished = AppTest.from_string(script).run(timeout=10)
    assert not finished.exception


def test_stage_one_frontend_is_a_renderable_historical_shell():
    at = AppTest.from_file(str(PROJECT_ROOT / "frontend/streamlit_app.py")).run(
        timeout=10
    )
    assert not at.exception
    assert len(at.tabs) == 5
    assert any("Stage 1" in str(item.value) for item in at.caption)
    assert all(element.disabled for element in at.sidebar.selectbox)
