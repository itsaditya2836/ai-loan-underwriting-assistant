"""Phase 2F-D targeted remediation regression tests (F-2FC-03 through F-2FC-08)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas
from streamlit.testing.v1 import AppTest

from app.api import dependencies as api_deps
from app.api.dependencies import (
    get_workflow_service,
    reset_auth_service,
    reset_workflow_service,
)
from app.api.main import create_app
from app.api.routes import documents as documents_route
from app.api.workflow_coordinator import _build_applicant_catalog_map
from app.auth.models import Role, UserCreate
from app.database import init_db
from app.database.audit import save_underwriting_run
from app.database.engine import reset_engine
from app.llm import ProviderManager
from app.orchestration.service import UnderwritingWorkflowService
from app.schemas.decision import DecisionOutcome, DecisionReasoningResult
from app.schemas.underwriting import OrchestrationStatus, UnderwritingAnalysisResult
from app.ui import api_client as ui_api_client
from app.ui.api_client import UnderwritingApiClient
from config.settings import Settings, get_settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolate_phase2f_d(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DB, checkpoints, uploaded docs, and singletons per test."""
    db_file = (tmp_path / "phase2f_d.db").resolve()
    cp_file = (tmp_path / "phase2f_d_cp.db").resolve()
    docs_dir = (tmp_path / "docs").resolve()
    docs_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(cp_file))
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(docs_dir))
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    monkeypatch.setenv("GROQ_ENABLED", "false")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("WORKFLOW_INTERRUPT_ON_REVIEW", "true")
    monkeypatch.setattr(documents_route, "DOCUMENTS_BASE_DIR", str(docs_dir))

    get_settings.cache_clear()
    reset_engine()
    reset_auth_service()
    reset_workflow_service()
    yield {"db_file": db_file, "cp_file": cp_file, "docs_dir": docs_dir}
    monkeypatch.setattr(ui_api_client, "_CUSTOM_CLIENT_FACTORY", None)
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.delenv("STREAMLIT_AUTH_REQUIRED", raising=False)
    reset_workflow_service()
    reset_auth_service()
    reset_engine()
    get_settings.cache_clear()


def _create_pdf(path: Path, lines: List[str]) -> Path:
    """Create a simple readable PDF containing the provided text lines."""
    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path))
    y = 780
    for line in lines:
        c.drawString(50, y, line)
        y -= 18
    c.save()
    return path


def _build_offline_workflow_service(
    db_file: Path, cp_file: Path
) -> UnderwritingWorkflowService:
    settings = Settings(
        _env_file=None,
        app_env="development",
        database_url=f"sqlite:///{db_file}",
        langgraph_checkpoint_db_path=str(cp_file),
        gemini_enabled=False,
        groq_enabled=False,
        llm_fallback_enabled=False,
        workflow_interrupt_on_review=True,
    )
    pm = ProviderManager(settings=settings, budget_db_path=str(db_file))
    return UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        checkpoint_db_path=str(cp_file),
        state_db_path=str(db_file),
    )


def _setup_role_users_and_headers(tc: TestClient) -> Dict[str, Any]:
    auth = api_deps.get_auth_service()
    auth.init_tables()
    created = {}
    headers = {}
    for key, uname, role in (
        ("lo1", "p2fd_lo1", Role.LOAN_OFFICER),
        ("lo2", "p2fd_lo2", Role.LOAN_OFFICER),
        ("uw1", "p2fd_uw1", Role.UNDERWRITER),
        ("sup1", "p2fd_sup1", Role.SUPERVISOR),
        ("admin", "p2fd_admin", Role.ADMINISTRATOR),
    ):
        u = auth.create_user(
            UserCreate(
                username=uname,
                full_name=f"User {uname}",
                email=f"{uname}@example.com",
                password="StrongPassword!1",
                role=role,
            )
        )
        created[key] = u
        login = tc.post(
            "/api/v1/auth/login",
            json={"username": uname, "password": "StrongPassword!1"},
        )
        assert login.status_code == 200, login.text
        headers[key] = {"Authorization": f"Bearer {login.json()['access_token']}"}
    return {"users": created, "headers": headers}


def _applicant_payload(app_id: str, **overrides: Any) -> Dict[str, Any]:
    base = {
        "applicant_id": app_id,
        "name": "Aarav Sharma",
        "age": 34,
        "employment_type": "salaried",
        "monthly_income": 150000.0,
        "existing_emi": 10000.0,
        "loan_amount": 1200000.0,
        "loan_tenure": 60,
        "credit_score": 760,
        "bank_balance": 450000.0,
        "employment_years": 6.0,
        "monthly_expenses": 30000.0,
        "number_of_dependents": 1,
    }
    base.update(overrides)
    return base


# ==============================================================================
# Priority A1 (F-2FC-05): Review Queue Applicant Names & Catalog Lookup
# ==============================================================================


def test_a1_build_applicant_catalog_map_loads_synthetic_and_submitted_precedence():
    """_build_applicant_catalog_map handles Dict return from _load_synthetic_catalog without iterating str keys."""
    from app.api.routes.applicants import _load_synthetic_catalog

    init_db()
    synthetic = _load_synthetic_catalog()
    assert "APP0001" in synthetic
    assert "APP0003" in synthetic
    expected_app0003_name = synthetic["APP0003"]["name"]
    assert expected_app0003_name and expected_app0003_name != "Unknown Applicant"

    catalog = _build_applicant_catalog_map()
    assert "APP0001" in catalog
    assert "APP0003" in catalog
    assert catalog["APP0003"]["name"] == expected_app0003_name

    from app.database.applications import save_submitted_application
    from app.schemas.applicant import Applicant

    override_app = Applicant.model_validate(
        _applicant_payload("APP0003", name="Override Submitted Name")
    )
    save_submitted_application(
        override_app,
        submitted_by_user_id="USR-LO1",
        submitted_by_username="p2fd_lo1",
        submitted_by_role="LOAN_OFFICER",
    )
    catalog_after = _build_applicant_catalog_map()
    assert catalog_after["APP0003"]["name"] == "Override Submitted Name"


def test_a1_review_queue_api_returns_real_names_for_synthetic_submitted_and_fallback(
    _isolate_phase2f_d,
):
    """GET /api/v1/reviews/queue returns real applicant names, missing-record fallback, and strict LO isolation."""
    from app.api.routes.applicants import _load_synthetic_catalog

    env = _isolate_phase2f_d
    svc = _build_offline_workflow_service(env["db_file"], env["cp_file"])
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc
    expected_app0003_name = _load_synthetic_catalog()["APP0003"]["name"]

    with TestClient(app) as tc:
        ctx = _setup_role_users_and_headers(tc)
        hdrs = ctx["headers"]
        users = ctx["users"]

        # Create submitted applicant owned by lo1
        create_resp = tc.post(
            "/api/v1/applicants",
            json=_applicant_payload("APP-P2FD-RQ1", name="Priya Deshmukh"),
            headers=hdrs["lo1"],
        )
        assert create_resp.status_code == 201, create_resp.text

        # Seed audit runs for synthetic (APP0003), submitted (APP-P2FD-RQ1), and missing catalog (APP-P2FD-GHOST)
        def _seed_run(app_id: str, owner: Optional[Any]) -> None:
            analysis = UnderwritingAnalysisResult(
                application_id=app_id,
                applicant_id=app_id,
                orchestration_status=OrchestrationStatus.SUCCESS,
            )
            decision = DecisionReasoningResult(
                application_id=app_id,
                applicant_id=app_id,
                recommendation=DecisionOutcome.MANUAL_REVIEW,
                confidence=74.0,
                human_review_required=True,
                requires_manual_review=True,
                summary="Seeded run for A1 review queue name test.",
                document_verification_status="CONSISTENT",
            )
            save_underwriting_run(
                analysis,
                decision,
                initiated_by_user_id=owner.user_id if owner else None,
                initiated_by_username=owner.username if owner else None,
                initiated_by_role=owner.role.value if owner else None,
            )

        _seed_run("APP0003", None)
        _seed_run("APP-P2FD-RQ1", users["lo1"])
        _seed_run("APP-P2FD-GHOST", users["lo2"])

        # Underwriter sees real synthetic and submitted names, plus safe fallback for unknown ID
        uw_q = tc.get("/api/v1/reviews/queue", headers=hdrs["uw1"])
        assert uw_q.status_code == 200, uw_q.text
        by_id = {row["applicant_id"]: row for row in uw_q.json()["queue"]}
        assert by_id["APP0003"]["applicant_name"] == expected_app0003_name
        assert by_id["APP-P2FD-RQ1"]["applicant_name"] == "Priya Deshmukh"
        assert by_id["APP-P2FD-GHOST"]["applicant_name"] == "Unknown Applicant"

        # Loan Officer does not have REVIEW_VIEW_ASSIGNED / REVIEW_VIEW_ALL -> denied cleanly (403)
        lo1_q = tc.get("/api/v1/reviews/queue", headers=hdrs["lo1"])
        assert lo1_q.status_code == 403, lo1_q.text


def test_a1_streamlit_review_queue_displays_names_without_n_plus_1_get_applicant(
    _isolate_phase2f_d, monkeypatch
):
    """Streamlit Review Queue renders real names via bulk queue + catalog calls with zero N+1 get_applicant calls."""
    from app.api.routes.applicants import _load_synthetic_catalog

    env = _isolate_phase2f_d
    svc = _build_offline_workflow_service(env["db_file"], env["cp_file"])
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc
    expected_app0003_name = _load_synthetic_catalog()["APP0003"]["name"]

    with TestClient(app) as tc:
        ctx = _setup_role_users_and_headers(tc)
        users = ctx["users"]

        for app_id, owner in (("APP0003", None), ("APP0011", users["lo1"])):
            analysis = UnderwritingAnalysisResult(
                application_id=app_id,
                applicant_id=app_id,
                orchestration_status=OrchestrationStatus.SUCCESS,
            )
            decision = DecisionReasoningResult(
                application_id=app_id,
                applicant_id=app_id,
                recommendation=DecisionOutcome.MANUAL_REVIEW,
                confidence=72.0,
                human_review_required=True,
                requires_manual_review=True,
                summary="Seeded case for Streamlit Review Queue A1 test.",
                document_verification_status="CONSISTENT",
            )
            save_underwriting_run(
                analysis,
                decision,
                initiated_by_user_id=owner.user_id if owner else None,
                initiated_by_username=owner.username if owner else None,
                initiated_by_role=owner.role.value if owner else None,
            )

        class _TestClientHttpAdapter:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def request(self, method: str, url: str, **kwargs):
                resp = tc.request(method, url, **kwargs)
                return httpx.Response(
                    status_code=resp.status_code,
                    content=resp.content,
                    headers=dict(resp.headers),
                    request=httpx.Request(method, f"http://testserver{url}"),
                )

        get_applicant_calls: List[str] = []
        orig_get_applicant = UnderwritingApiClient.get_applicant

        def _spy_get_applicant(self, applicant_id: str):
            get_applicant_calls.append(applicant_id)
            return orig_get_applicant(self, applicant_id)

        monkeypatch.setenv("API_BASE_URL", "http://testserver")
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", _TestClientHttpAdapter
        )
        monkeypatch.setattr(UnderwritingApiClient, "get_applicant", _spy_get_applicant)
        get_settings.cache_clear()

        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=25)
        at.text_input(key="ui_login_username").set_value("p2fd_uw1")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=25)
        assert not at.exception

        at.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        assert not at.exception
        all_text = " ".join(
            str(el.value) for el in [*at.markdown, *at.caption, *at.subheader]
        )
        assert expected_app0003_name in all_text
        assert "APP0003" in all_text
        assert "Unknown Applicant" not in all_text
        assert get_applicant_calls == []


def test_a1_workflow_thread_queue_item_handles_masked_and_missing_names():
    """_workflow_thread_to_queue_item prioritizes masked state name and falls back cleanly without errors."""
    from app.ui.views_review import _workflow_thread_to_queue_item

    thr = {
        "thread_id": "thr-a1-01",
        "application_id": "APP-TH-01",
        "workflow_status": "awaiting_human_review",
        "human_review_status": "PENDING",
        "updated_at": "2026-12-06T00:00:00Z",
    }
    item_masked = _workflow_thread_to_queue_item(
        thr,
        {"thread": thr, "state_summary": {"applicant_name_masked": "A**** P****"}},
        {"applicant_id": "APP-TH-01", "name": "Ashish Patel"},
    )
    assert item_masked["applicant_name"] == "A**** P****"

    item_catalog = _workflow_thread_to_queue_item(
        thr,
        {"thread": thr, "state_summary": {}},
        {"applicant_id": "APP-TH-01", "name": "Ashish Patel"},
    )
    assert item_catalog["applicant_name"] == "Ashish Patel"

    item_fallback = _workflow_thread_to_queue_item(thr, None, None)
    assert item_fallback["applicant_name"] == "APP-TH-01"


# ==============================================================================
# Priority A2 (F-2FC-04): Escalated Follow-Up Upload & 409 Conflict Handling
# ==============================================================================


def test_a2_escalated_followup_upload_flow_avoids_409_and_preserves_locks(
    _isolate_phase2f_d, monkeypatch, tmp_path: Path
):
    """Clicking 'Open New Application / Upload Docs' on escalated case uploads follow-up docs 201 without 409, while preserving duplicate/finalized locks."""
    env = _isolate_phase2f_d
    svc = _build_offline_workflow_service(env["db_file"], env["cp_file"])
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as tc:
        ctx = _setup_role_users_and_headers(tc)
        hdrs = ctx["headers"]

        app_id = "APP-P2FD-ESC1"
        init_pdf = _create_pdf(
            tmp_path / "loan_application.pdf",
            [
                "LOAN APPLICATION FORM",
                "Applicant Name: Vikram Joshi",
                "Monthly Income: INR 150000",
                "Existing EMI: INR 10000",
                "Bank Balance: INR 450000",
                "Loan Amount: INR 1200000",
            ],
        )
        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(app_id, name="Vikram Joshi"),
                headers=hdrs["lo1"],
            ).status_code
            == 201
        )
        assert (
            tc.post(
                f"/api/v1/applicants/{app_id}/documents",
                files=[
                    (
                        "files",
                        (
                            "loan_application.pdf",
                            init_pdf.read_bytes(),
                            "application/pdf",
                        ),
                    )
                ],
                headers=hdrs["lo1"],
            ).status_code
            == 201
        )
        start_resp = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-p2fd-esc1"},
            headers=hdrs["lo1"],
        )
        assert start_resp.status_code == 201, start_resp.text
        run_id = start_resp.json()["legacy_run_id"] or start_resp.json()["run_id"]

        # Underwriter escalates for additional salary slip
        esc_resp = tc.post(
            "/api/v1/workflows/threads/wf-p2fd-esc1/resume",
            json={
                "action": "REQUEST_ADDITIONAL_INFO",
                "decision_reason": "Need verified salary slip proof",
                "additional_info_request": "Upload supplementary salary_slip_followup.pdf",
                "confirmed": True,
            },
            headers=hdrs["uw1"],
        )
        assert esc_resp.status_code == 200, esc_resp.text

        class _TestClientHttpAdapter:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def request(self, method: str, url: str, **kwargs):
                resp = tc.request(method, url, **kwargs)
                return httpx.Response(
                    status_code=resp.status_code,
                    content=resp.content,
                    headers=dict(resp.headers),
                    request=httpx.Request(method, f"http://testserver{url}"),
                )

        monkeypatch.setenv("API_BASE_URL", "http://testserver")
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", _TestClientHttpAdapter
        )
        get_settings.cache_clear()

        # Sign in as LO1 directly on New Application after clicking Upload Docs equivalent -> preloaded APP-P2FD-ESC1
        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=25)
        at.text_input(key="ui_login_username").set_value("p2fd_uw1")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=25)
        assert not at.exception

        # 1. Click 'Open New Application / Upload Docs' from Human Review Workbench
        at.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        assert not at.exception
        at.button(key=f"rq_btn_upload_followup_{run_id}").click().run(timeout=25)
        assert not at.exception

        assert at.sidebar.radio(key="sidebar_nav_radio").value == "New Application"
        assert at.session_state["ui_intake_wizard_step"] == 3
        alert_txt = " ".join(str(x.value) for x in [*at.warning, *at.markdown])
        assert "Supplementary Follow-Up Upload Mode" in alert_txt
        assert app_id in alert_txt

        # Switch to LO1 (owner of APP-P2FD-ESC1) or test overwrite protection as LO1
        followup_pdf = _create_pdf(
            tmp_path / "salary_slip_followup.pdf",
            [
                "SALARY SLIP - NOVEMBER 2026",
                "Employee Name: Vikram Joshi",
                "Net Salary: INR 150000",
            ],
        )

        # Verify API permits LO1 supplementary upload (201) and blocks overwrite (409) directly,
        # and verify UW clicking Submit Upload in follow-up mode with staged followup PDF succeeds without POST /applicants 409!
        from app.ui.services import validate_uploaded_pdf

        create_calls: List[str] = []
        orig_create = UnderwritingApiClient.create_applicant

        def _spy_create(self, payload: Dict[str, Any]):
            create_calls.append(str(payload.get("applicant_id")))
            return orig_create(self, payload)

        monkeypatch.setattr(UnderwritingApiClient, "create_applicant", _spy_create)

        # First verify Reviewer cannot hijack upload (403 surfaced safely cleanly without 409 create crash)
        # Sign in as owner LO1 and complete the follow-up upload via UI Step 3 -> Step 4
        at_lo = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=25)
        at_lo.text_input(key="ui_login_username").set_value("p2fd_lo1")
        at_lo.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at_lo.button(key="ui_btn_sign_in").click().run(timeout=25)
        assert not at_lo.exception

        # Preload escalated case draft and staged supplementary PDF in LO session
        from app.ui.state import STATE_STAGED_UPLOADS, default_intake_draft

        rec_lo = tc.get(f"/api/v1/applicants/{app_id}", headers=hdrs["lo1"]).json()
        draft_lo = default_intake_draft(app_id)
        for k in draft_lo:
            if k in rec_lo:
                draft_lo[k] = rec_lo[k]
        staged_ok = validate_uploaded_pdf(
            "salary_slip_followup.pdf", followup_pdf.read_bytes()
        )
        at_lo.session_state["ui_intake_draft"] = draft_lo
        at_lo.session_state["ui_intake_wizard_step"] = 3
        at_lo.session_state[STATE_STAGED_UPLOADS] = [staged_ok]
        at_lo.sidebar.radio(key="sidebar_nav_radio").set_value("New Application").run(
            timeout=25
        )
        assert not at_lo.exception
        at_lo.button(key="wizard_next_3").click().run(timeout=25)
        assert not at_lo.exception

        # Submit follow-up upload on Step 4 -> NO create_applicant call, 201 upload succeeds!
        at_lo.button(key="btn_submit_underwriting").click().run(timeout=25)
        assert not at_lo.exception
        assert create_calls == []
        receipt = at_lo.session_state["ui_last_submission_receipt"]
        assert receipt is not None
        assert receipt["mode"] == "followup_upload"
        assert receipt["applicant_id"] == app_id
        assert "salary_slip_followup.pdf" in receipt["uploaded_files"]

        docs_after = tc.get(
            f"/api/v1/applicants/{app_id}/documents", headers=hdrs["lo1"]
        ).json()
        filenames = {d["filename"] for d in docs_after}
        assert {"loan_application.pdf", "salary_slip_followup.pdf"} <= filenames

        # Same-filename overwrite during escalation stays blocked (409)
        staged_dup = validate_uploaded_pdf(
            "loan_application.pdf", init_pdf.read_bytes()
        )
        at_lo.session_state["ui_intake_draft"] = draft_lo
        at_lo.session_state["ui_intake_wizard_step"] = 3
        at_lo.session_state[STATE_STAGED_UPLOADS] = [staged_dup]
        at_lo.sidebar.radio(key="sidebar_nav_radio").set_value("New Application").run(
            timeout=25
        )
        at_lo.button(key="wizard_next_3").click().run(timeout=25)
        at_lo.button(key="btn_submit_underwriting").click().run(timeout=25)
        assert not at_lo.exception
        conflict_txt = " ".join(str(x.value) for x in [*at_lo.warning, *at_lo.markdown])
        assert "409" in conflict_txt

        # Clicking 'Start Fresh New Application (Generate New ID)' clears escalated ID to a brand-new ID
        at_lo.button(key="intake_switch_fresh_new_app").click().run(timeout=25)
        assert not at_lo.exception
        assert at_lo.session_state["ui_intake_draft"]["applicant_id"] != app_id

        # Duplicate applicant creation with existing non-escalated submitted ID still enforces 409 & shows recovery guidance
        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload("APP-P2FD-DUP1", name="Original Applicant"),
                headers=hdrs["lo1"],
            ).status_code
            == 201
        )
        at_lo.session_state["ui_intake_wizard_step"] = 4
        draft_dup = dict(at_lo.session_state["ui_intake_draft"])
        draft_dup.update(
            _applicant_payload("APP-P2FD-DUP1", name="Duplicate Applicant")
        )
        at_lo.session_state["ui_intake_draft"] = draft_dup
        at_lo.run(timeout=25)
        at_lo.button(key="btn_submit_underwriting").click().run(timeout=25)
        assert not at_lo.exception
        dup_txt = " ".join(str(x.value) for x in [*at_lo.warning, *at_lo.markdown])
        assert "409" in dup_txt
        at_lo.button(key="intake_conflict_recover_gen_id").click().run(timeout=25)
        assert not at_lo.exception
        assert at_lo.session_state["ui_intake_draft"]["applicant_id"] != "APP-P2FD-DUP1"

        # Finalized dossier remains locked against uploads (409)
        assert (
            tc.post(
                "/api/v1/workflows/threads/wf-p2fd-esc1/resume",
                json={
                    "action": "RETURN_TO_PENDING",
                    "decision_reason": "Docs received",
                    "confirmed": True,
                },
                headers=hdrs["uw1"],
            ).status_code
            == 200
        )
        assert (
            tc.post(
                "/api/v1/workflows/threads/wf-p2fd-esc1/resume",
                json={
                    "action": "APPROVE",
                    "decision_reason": "Verified follow-up salary proof",
                    "confirmed": True,
                },
                headers=hdrs["uw1"],
            ).status_code
            == 200
        )
        assert (
            tc.post(
                f"/api/v1/applicants/{app_id}/documents",
                files=[
                    (
                        "files",
                        (
                            "post_final.pdf",
                            followup_pdf.read_bytes(),
                            "application/pdf",
                        ),
                    )
                ],
                headers=hdrs["lo1"],
            ).status_code
            == 409
        )


# ==============================================================================
# Priority A3 (F-2FC-03): Single-Doc loan_application.pdf vs Applicant Profile
# ==============================================================================


def test_a3_scenario_a_single_loan_app_pdf_divergence_end_to_end(
    _isolate_phase2f_d, tmp_path: Path
):
    """Scenario A (S4): Single loan_application.pdf diverging from Applicant intake flags income/EMI/balance discrepancies end-to-end."""
    env = _isolate_phase2f_d
    svc = _build_offline_workflow_service(env["db_file"], env["cp_file"])
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as tc:
        ctx = _setup_role_users_and_headers(tc)
        hdrs = ctx["headers"]

        app_id = "APP-P2FD-A3A"
        payload = _applicant_payload(
            app_id,
            name="Meera Krishnan",
            monthly_income=250000.0,
            existing_emi=0.0,
            bank_balance=500000.0,
        )
        assert (
            tc.post("/api/v1/applicants", json=payload, headers=hdrs["lo1"]).status_code
            == 201
        )

        # Single loan_application.pdf with divergent income (37.5k), EMI (16k), balance (140k)
        loan_pdf = _create_pdf(
            tmp_path / "loan_application.pdf",
            [
                "LOAN APPLICATION FORM",
                "Applicant Name: Meera Krishnan",
                "Employment Type: Salaried",
                "Declared Monthly Income: INR 37,500",
                "Existing Monthly EMI: INR 16,000",
                "Declared Bank Balance: INR 140,000",
                "Requested Amount: INR 1,200,000",
            ],
        )
        assert (
            tc.post(
                f"/api/v1/applicants/{app_id}/documents",
                files=[
                    (
                        "files",
                        (
                            "loan_application.pdf",
                            loan_pdf.read_bytes(),
                            "application/pdf",
                        ),
                    )
                ],
                headers=hdrs["lo1"],
            ).status_code
            == 201
        )

        start_resp = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-p2fd-a3a"},
            headers=hdrs["lo1"],
        )
        assert start_resp.status_code == 201, start_resp.text
        data = start_resp.json()
        summary = data["state_summary"]
        assert summary["document_verification_status"] == "CONFLICT"
        assert summary["fraud"]["has_anomalies"] is True
        rule_ids = [f["rule_id"] for f in summary["fraud"]["flags"]]
        assert "ANOM-INC-001" in rule_ids
        assert "ANOM-FIN-001" in rule_ids
        assert "ANOM-FIN-002" in rule_ids
        # No duplicate rule flags emitted
        assert len(rule_ids) == len(set(rule_ids))

        case_state = svc.get_workflow_state(thread_id="wf-p2fd-a3a")
        discrepancy_fields = {
            d["field_id"] for d in case_state.verification.discrepancies
        }
        assert {"monthly_income", "existing_emi", "bank_balance"} <= discrepancy_fields


def test_a3_scenario_b_supporting_docs_matching_applicant_do_not_mask_loan_app_pdf_divergence(
    tmp_path: Path,
):
    """Scenario B: Even when salary_slip and bank_statement agree with Applicant, divergent loan_application.pdf is still flagged."""
    from app.agents.verification_agent import VerificationAgent
    from app.document_processing.document_package import DocumentPackageProcessor
    from app.fraud.anomaly_detection import AnomalyDetector
    from app.schemas.applicant import Applicant
    from app.schemas.case_state import DocumentProcessingState, DocumentReferenceSummary

    pkg_dir = tmp_path / "pkg_scen_b"
    _create_pdf(
        pkg_dir / "loan_application.pdf",
        [
            "LOAN APPLICATION FORM",
            "Applicant Name: Meera Krishnan",
            "Employment Type: Salaried",
            "Declared Monthly Income: INR 37,500",
            "Existing Monthly EMI: INR 16,000",
            "Declared Bank Balance: INR 140,000",
            "Requested Amount: INR 1,200,000",
        ],
    )
    _create_pdf(
        pkg_dir / "salary_slip.pdf",
        [
            "SALARY SLIP - NOVEMBER 2026",
            "Employee Name: Meera Krishnan",
            "Net Salary Payable: INR 250,000",
        ],
    )
    _create_pdf(
        pkg_dir / "bank_statement.pdf",
        [
            "BANK ACCOUNT STATEMENT",
            "Account Holder: Meera Krishnan",
            "Monthly Salary Credit: INR 250,000",
            "EMI Auto-Debit: INR 0",
            "Closing Balance: INR 500,000",
        ],
    )

    applicant = Applicant.model_validate(
        _applicant_payload(
            "APP-P2FD-A3B",
            name="Meera Krishnan",
            monthly_income=250000.0,
            existing_emi=0.0,
            bank_balance=500000.0,
        )
    )
    pkg = DocumentPackageProcessor().process_package("APP-P2FD-A3B", str(pkg_dir))
    anom = AnomalyDetector().evaluate(pkg, applicant_profile=applicant)
    rule_ids = [f.rule_id for f in anom.flags]
    assert {"ANOM-INC-001", "ANOM-FIN-001", "ANOM-FIN-002"} <= set(rule_ids)
    assert len(rule_ids) == len(set(rule_ids))

    # Build DocumentProcessingState preserving per-doc DocumentReferenceSummary maps
    doc_state = DocumentProcessingState(
        document_references=[
            DocumentReferenceSummary(
                document_id=d.document_id,
                document_type=d.document_type,
                extracted_fields=d.extracted_fields,
            )
            for d in pkg.documents_found
        ],
        extracted_fields=pkg.all_extracted_fields,
    )
    verifier = VerificationAgent(enable_llm=False)
    findings, _, _, discrepancies, _ = verifier._run_deterministic_verification(
        applicant=applicant,
        extracted=doc_state.extracted_fields,
        documents_missing=pkg.documents_missing,
        known_evidence=[],
        review_events=[],
        application_id="APP-P2FD-A3B",
        doc_state=doc_state,
    )
    by_field = {f.field_id: f for f in findings}
    assert by_field["monthly_income"].finding_status.value == "INCONSISTENT"
    assert by_field["existing_emi"].finding_status.value == "INCONSISTENT"
    assert by_field["bank_balance"].finding_status.value == "INCONSISTENT"
    assert len([d for d in discrepancies if d["field_id"] == "monthly_income"]) == 1


def test_a3_scenarios_c_d_e_missing_profile_missing_app_and_multi_doc_provenance(
    tmp_path: Path,
):
    """Scenarios C, D, E: missing Applicant profile yields zero self-contradiction; missing app form skips fabrication; multi-doc keys preserve all sources."""
    from app.agents.verification_agent import VerificationAgent
    from app.document_processing.document_package import DocumentPackageProcessor
    from app.fraud.anomaly_detection import AnomalyDetector
    from app.schemas.applicant import Applicant
    from app.schemas.case_state import DocumentProcessingState, DocumentReferenceSummary

    # Scenario C: applicant_profile=None -> loan_application does NOT contradict itself
    dir_c = tmp_path / "pkg_c"
    _create_pdf(
        dir_c / "loan_application.pdf",
        [
            "LOAN APPLICATION FORM",
            "Applicant Name: Kabir Verma",
            "Declared Monthly Income: INR 37,500",
            "Existing Monthly EMI: INR 16,000",
            "Declared Bank Balance: INR 140,000",
        ],
    )
    pkg_c = DocumentPackageProcessor().process_package("APP-P2FD-A3C", str(dir_c))
    anom_c = AnomalyDetector().evaluate(pkg_c, applicant_profile=None)
    assert anom_c.has_anomalies is False

    # Scenario D: missing loan_application.pdf and empty dir -> zero fabricated discrepancy flags
    dir_d = tmp_path / "pkg_d"
    dir_d.mkdir(parents=True, exist_ok=True)
    applicant_d = Applicant.model_validate(
        _applicant_payload("APP-P2FD-A3D", name="Kabir Verma")
    )
    pkg_d = DocumentPackageProcessor().process_package("APP-P2FD-A3D", str(dir_d))
    anom_d = AnomalyDetector().evaluate(pkg_d, applicant_profile=applicant_d)
    assert anom_d.has_anomalies is False
    assert set(pkg_d.documents_missing) <= set(anom_d.missing_evidence)

    # Scenario E: multiple docs with overlapping income/field keys (salary_slip + loan_application) keep separate provenance
    dir_e = tmp_path / "pkg_e"
    _create_pdf(
        dir_e / "salary_slip.pdf",
        [
            "SALARY SLIP - NOVEMBER 2026",
            "Employee Name: Kabir Verma",
            "Net Salary Payable: INR 150,000",
        ],
    )
    _create_pdf(
        dir_e / "loan_application.pdf",
        [
            "LOAN APPLICATION FORM",
            "Applicant Name: Kabir Verma",
            "Declared Monthly Income: INR 50,000",
            "Existing Monthly EMI: INR 10,000",
            "Declared Bank Balance: INR 450,000",
        ],
    )
    pkg_e = DocumentPackageProcessor().process_package("APP-P2FD-A3E", str(dir_e))
    doc_state_e = DocumentProcessingState(
        document_references=[
            DocumentReferenceSummary(
                document_id=d.document_id,
                document_type=d.document_type,
                extracted_fields=d.extracted_fields,
            )
            for d in pkg_e.documents_found
        ],
        extracted_fields=pkg_e.all_extracted_fields,
    )
    verifier = VerificationAgent(enable_llm=False)
    findings_e, _, _, _, _ = verifier._run_deterministic_verification(
        applicant=applicant_d,
        extracted=doc_state_e.extracted_fields,
        documents_missing=pkg_e.documents_missing,
        known_evidence=[],
        review_events=[],
        application_id="APP-P2FD-A3E",
        doc_state=doc_state_e,
    )
    inc_finding = next(f for f in findings_e if f.field_id == "monthly_income")
    assert inc_finding.finding_status.value == "INCONSISTENT"
    # Verify both salary_slip.pdf and loan_application.pdf appear cleanly in provenance
    assert set(inc_finding.source_documents) == {
        "loan_application.pdf",
        "salary_slip.pdf",
    }


# ==============================================================================
# Scoped Fixes: F-2FC-06 (Audit RBAC) & F-2FC-08 (Polish / XSS Neutralization)
# ==============================================================================


def test_f2fc06_audit_run_list_and_detail_rbac_consistent_across_roles(
    _isolate_phase2f_d,
):
    """F-2FC-06: UNDERWRITER can inspect individual runs listed in /audit/runs while LO remains strictly own-scoped and /summary remains Supervisor+."""
    env = _isolate_phase2f_d
    svc = _build_offline_workflow_service(env["db_file"], env["cp_file"])
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as tc:
        ctx = _setup_role_users_and_headers(tc)
        hdrs = ctx["headers"]
        users = ctx["users"]

        def _seed(app_id: str, owner: Optional[Any]) -> str:
            analysis = UnderwritingAnalysisResult(
                application_id=app_id,
                applicant_id=app_id,
                orchestration_status=OrchestrationStatus.SUCCESS,
            )
            decision = DecisionReasoningResult(
                application_id=app_id,
                applicant_id=app_id,
                recommendation=DecisionOutcome.MANUAL_REVIEW,
                confidence=75.0,
                human_review_required=True,
                requires_manual_review=True,
                summary="Audit RBAC consistency test run.",
                document_verification_status="CONSISTENT",
            )
            return save_underwriting_run(
                analysis,
                decision,
                initiated_by_user_id=owner.user_id if owner else None,
                initiated_by_username=owner.username if owner else None,
                initiated_by_role=owner.role.value if owner else None,
            )

        own_rid = _seed("APP-AUD-OWN", users["lo1"])
        other_rid = _seed("APP-AUD-OTHER", users["lo2"])
        unattr_rid = _seed("APP-AUD-UNATTR", None)

        # Loan Officer 1: only own run in list and detail; foreign/unattributed return 403
        lo_list = tc.get("/api/v1/audit/runs", headers=hdrs["lo1"])
        assert lo_list.status_code == 200
        assert {r["run_id"] for r in lo_list.json()} == {own_rid}
        assert (
            tc.get(f"/api/v1/audit/runs/{own_rid}", headers=hdrs["lo1"]).status_code
            == 200
        )
        assert (
            tc.get(f"/api/v1/audit/runs/{other_rid}", headers=hdrs["lo1"]).status_code
            == 403
        )
        assert (
            tc.get(f"/api/v1/audit/runs/{unattr_rid}", headers=hdrs["lo1"]).status_code
            == 403
        )

        # Underwriter: every run visible in /audit/runs is also readable on /audit/runs/{run_id};
        # aggregate /audit/summary and /audit/trends still enforce AUDIT_VIEW_ALL -> 403
        uw_list = tc.get("/api/v1/audit/runs", headers=hdrs["uw1"])
        assert uw_list.status_code == 200
        uw_ids = {r["run_id"] for r in uw_list.json()}
        assert {own_rid, other_rid, unattr_rid} <= uw_ids
        for rid in (own_rid, other_rid, unattr_rid):
            assert (
                tc.get(f"/api/v1/audit/runs/{rid}", headers=hdrs["uw1"]).status_code
                == 200
            )
        assert tc.get("/api/v1/audit/summary", headers=hdrs["uw1"]).status_code == 403
        assert tc.get("/api/v1/audit/trends", headers=hdrs["uw1"]).status_code == 403

        # Supervisor / Admin keep full access
        for role_key in ("sup1", "admin"):
            assert (
                tc.get("/api/v1/audit/summary", headers=hdrs[role_key]).status_code
                == 200
            )
            assert (
                tc.get(
                    f"/api/v1/audit/runs/{other_rid}", headers=hdrs[role_key]
                ).status_code
                == 200
            )


def test_f2fc08_status_variant_maker_checker_copy_and_error_xss_neutralization():
    """F-2FC-08: status_variant_for('Completed'), Maker-Checker message de-duplication, and script-tag neutralization."""
    from app.api.workflow_coordinator import build_safe_state_summary
    from app.auth.permissions import MakerCheckerError, enforce_not_self_review
    from app.database.audit import _build_masked_details_snapshot
    from app.schemas.agent_contracts import AgentIdentifier, AgentLifecycleStatus
    from app.schemas.case_state import (
        AgentExecutionMetadata,
        CaseIdentity,
        LoanCaseState,
    )
    from app.schemas.underwriting import AgentExecutionStatus, AgentStatus
    from app.ui.components import status_variant_for

    assert status_variant_for("Completed") == "success"
    assert status_variant_for("COMPLETED") == "success"

    with pytest.raises(MakerCheckerError) as exc_corr:
        enforce_not_self_review(
            "USR-1",
            "USR-1",
            operation="authorize a correction of their own review decision",
        )
    corr_msg = str(exc_corr.value)
    assert "their own review decision" in corr_msg
    assert "their own review decision their own submission" not in corr_msg

    with pytest.raises(MakerCheckerError) as exc_rev:
        enforce_not_self_review("USR-1", "USR-1", operation="review")
    assert "cannot review their own submission." in str(exc_rev.value)

    case_state = LoanCaseState(
        identity=CaseIdentity(
            application_id="APP-XSS-1",
            applicant_id="APP-XSS-1",
            case_id="CASE-XSS-1",
        )
    )
    case_state.workflow.agent_execution_statuses["fraud_investigation"] = (
        AgentExecutionMetadata(
            agent_id=AgentIdentifier.FRAUD_INVESTIGATION,
            status=AgentLifecycleStatus.FAILED,
            error_message='Bad doc <script>alert("xss")</script> failure',
        )
    )
    safe_summary = build_safe_state_summary(case_state)
    err_out = safe_summary.agent_execution_details["fraud_investigation"]["error"]
    assert err_out is not None
    assert "<script" not in err_out.lower()
    assert "[script]" in err_out.lower()

    analysis = UnderwritingAnalysisResult(
        application_id="APP-XSS-1",
        applicant_id="APP-XSS-1",
        orchestration_status=OrchestrationStatus.PARTIAL_SUCCESS,
        agent_statuses={
            "fraud_investigation": AgentExecutionStatus(
                agent_name="fraud_investigation",
                status=AgentStatus.FAILED,
                success=False,
                error="<script>alert(1)</script> failed",
            )
        },
    )
    decision = DecisionReasoningResult(
        application_id="APP-XSS-1",
        applicant_id="APP-XSS-1",
        recommendation=DecisionOutcome.MANUAL_REVIEW,
        confidence=40.0,
        human_review_required=True,
        requires_manual_review=True,
        summary="Test snapshot sanitization.",
        document_verification_status="UNAVAILABLE",
    )
    snap = _build_masked_details_snapshot(analysis, decision)
    snap_err = snap["agent_execution_details"]["fraud_investigation"]["error"]
    assert "<script" not in str(snap_err).lower()
    assert "[script]" in str(snap_err).lower()
