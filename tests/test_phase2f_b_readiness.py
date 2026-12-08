"""Phase 2F-B targeted remediation & product-readiness regression suite."""

from __future__ import annotations

import shutil
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app.api import dependencies as api_deps
from app.api.main import app as fastapi_app
from app.api.routes import documents as documents_route
from app.api.workflow_schemas import SafeAdvisorySummaryItem
from app.auth.models import Role, UserCreate
from app.database import init_db
from app.database.engine import reset_engine
from app.schemas.applicant import Applicant
from app.ui import api_client as ui_api_client
from app.ui import components as ui_components
from app.ui.views_results import (
    _context_from_workflow_state,
    workflow_ctx_to_run_record,
)
from app.ui.views_review import _workflow_thread_to_queue_item
from config.settings import get_settings
from tests.dossier_fixtures import copy_dossier_with_reference, enroll_fixture_dossiers

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_f2b_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DB, LangGraph checkpoints, uploaded docs, and API mode."""
    db_file = (tmp_path / "f2b.db").resolve()
    cp_file = (tmp_path / "f2b_cp.db").resolve()
    docs_dir = (tmp_path / "f2b_docs").resolve()
    docs_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(cp_file))
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    monkeypatch.setenv("GROQ_ENABLED", "false")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("WORKFLOW_INTERRUPT_ON_REVIEW", "true")
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(docs_dir))
    monkeypatch.setattr(documents_route, "DOCUMENTS_BASE_DIR", str(docs_dir))

    get_settings.cache_clear()
    reset_engine()
    api_deps.reset_auth_service()
    api_deps.reset_workflow_service()
    init_db()

    auth = api_deps.get_auth_service()
    auth.init_tables()
    for uname, role in (
        ("f2b_officer", Role.LOAN_OFFICER),
        ("f2b_uw", Role.UNDERWRITER),
        ("f2b_sup", Role.SUPERVISOR),
        ("f2b_admin", Role.ADMINISTRATOR),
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

    yield {"db_file": db_file, "cp_file": cp_file, "docs_dir": docs_dir}

    monkeypatch.setattr(ui_api_client, "_CUSTOM_CLIENT_FACTORY", None)
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.delenv("STREAMLIT_AUTH_REQUIRED", raising=False)
    api_deps.reset_workflow_service()
    api_deps.reset_auth_service()
    reset_engine()
    get_settings.cache_clear()


def _applicant_payload(app_id: str, **overrides: Any) -> Dict[str, Any]:
    base = Applicant(
        applicant_id=app_id,
        name="Harish Chauhan",
        age=28,
        employment_type="Salaried",
        employment_years=3.5,
        monthly_income=60000.0,
        existing_emi=8000.0,
        loan_amount=400000.0,
        loan_tenure=48,
        credit_score=745,
        bank_balance=250000.0,
        monthly_expenses=18000.0,
        number_of_dependents=2,
    ).model_dump(mode="json")
    base.update(overrides)
    return base


# ==============================================================================
# SUB-STAGE A (P0-A / F-2FA-01): PAUSED WORKFLOW PROJECTIONS & FRAUD UI STATES
# ==============================================================================


def test_p0a_paused_workflow_state_summary_exposes_masked_domain_outputs_and_privacy(
    isolated_f2b_env,
):
    """API state_summary on paused thread includes masked eligibility/risk/fraud/docs/advisories."""
    docs_dir = isolated_f2b_env["docs_dir"]
    app_id = "APP-F2B-PAUSED-01"
    shutil.copytree(
        PROJECT_ROOT / "data" / "documents" / "APP0001",
        docs_dir / app_id,
        dirs_exist_ok=True,
    )
    enroll_fixture_dossiers(docs_dir / app_id)

    with TestClient(fastapi_app) as tc:
        tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}
        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(app_id),
                headers=hdr,
            ).status_code
            == 201
        )
        start_resp = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-f2b-paused-01"},
            headers=hdr,
        )
        assert start_resp.status_code == 201, start_resp.text
        body = start_resp.json()
        summary = body["state_summary"]

        assert summary["eligibility"] is not None
        assert summary["eligibility"]["rule_results"]
        assert summary["risk"] is not None
        assert summary["risk"]["risk_category"]
        assert summary["fraud"] is not None
        assert summary["fraud"]["available"] is True
        assert summary["document_package"] is not None
        assert len(summary["document_package"]["documents_found"]) >= 3
        assert summary["reasons"]
        assert summary["agent_execution_details"]

        # Verify SafeDocumentPackageSummary masks raw PAN / account numbers
        serialized = start_resp.text
        assert "raw_text" not in serialized
        for doc in summary["document_package"]["documents_found"]:
            assert "/" not in str(doc.get("filename", ""))
            for fname, fmeta in (doc.get("extracted_fields") or {}).items():
                if fname in {"pan_number", "account_number"} and fmeta.get("value"):
                    assert "*" in str(fmeta["value"]) or "X" in str(fmeta["value"])


def test_p0a_safe_advisory_item_schema_and_normalization():
    """SafeAdvisorySummaryItem exposes canonical agent_id/specialist_name/summary keys."""
    canonical = SafeAdvisorySummaryItem(
        agent_id="risk_agent",
        specialist_name="Credit Risk Agent",
        status="ADVISORY",
        summary="Stable income ratio observed.",
    )
    assert canonical.agent_id == "risk_agent"
    assert canonical.specialist_name == "Credit Risk Agent"
    assert canonical.summary == "Stable income ratio observed."

    legacy = SafeAdvisorySummaryItem.model_validate(
        {
            "section": "decision_agent",
            "agent_name": "Decision Narrative",
            "text": "Escalate to human review.",
        }
    )
    assert legacy.agent_id == "decision_agent"
    assert legacy.specialist_name == "Decision Narrative"
    assert legacy.summary == "Escalate to human review."


def test_p0a_context_and_queue_helpers_preserve_paused_details_and_fraud_states():
    """Shared context & queue helpers never fabricate empty clean fraud on missing/unavailable output."""
    unavail_ctx = _context_from_workflow_state(
        {
            "thread": {"thread_id": "wf-1", "workflow_status": "awaiting_human_review"},
            "state_summary": {"recommendation": "MANUAL_REVIEW"},
        }
    )
    assert unavail_ctx["anomaly"] is None
    assert unavail_ctx["document_package"]["documents_found"] == []

    incomplete_ctx = _context_from_workflow_state(
        {
            "thread": {"thread_id": "wf-2", "workflow_status": "partial_complete"},
            "state_summary": {
                "recommendation": "MANUAL_REVIEW",
                "documents_missing": ["bank_statement"],
                "fraud": {
                    "available": True,
                    "status": "PARTIAL",
                    "severity": "NONE",
                    "flags": [],
                    "missing_evidence": ["bank_statement"],
                },
                "eligibility": {
                    "status": "ELIGIBLE",
                    "rule_results": [
                        {"rule_id": "R1", "rule_name": "Age", "status": "PASS"}
                    ],
                },
                "risk": {
                    "risk_category": "LOW_RISK",
                    "risk_score": 15.0,
                    "protective_factors": ["High score"],
                    "risk_factors": [],
                },
                "document_package": {
                    "processing_status": "partial",
                    "documents_found": [
                        {
                            "document_id": "D1",
                            "filename": "pan.pdf",
                            "document_type": "pan_card",
                        }
                    ],
                    "documents_missing": ["bank_statement"],
                },
                "reasons": [
                    {"title": "Missing Docs", "description": "Need bank statement"}
                ],
                "agent_statuses": {"document_agent": "completed"},
            },
        }
    )
    assert incomplete_ctx["anomaly"] is not None
    assert incomplete_ctx["anomaly"]["status"] == "PARTIAL"
    assert incomplete_ctx["eligibility"]["rule_results"][0]["rule_id"] == "R1"
    assert (
        incomplete_ctx["document_package"]["documents_found"][0]["filename"]
        == "pan.pdf"
    )
    assert incomplete_ctx["agent_statuses"]["document_agent"]["status"] == "completed"

    q_item = _workflow_thread_to_queue_item(
        {
            "thread_id": "wf-2",
            "application_id": "APP-X",
            "workflow_status": "partial_complete",
        },
        {
            "thread": {
                "thread_id": "wf-2",
                "application_id": "APP-X",
                "workflow_status": "partial_complete",
            },
            "state_summary": {
                "recommendation": "MANUAL_REVIEW",
                "eligibility": incomplete_ctx["eligibility"],
                "risk": incomplete_ctx["risk"],
                "fraud": incomplete_ctx["anomaly"],
                "document_package": incomplete_ctx["document_package"],
                "reasons": incomplete_ctx["reasons"],
            },
        },
    )
    snap = q_item["run_record"]["details_snapshot"]
    assert snap["eligibility"]["rule_results"][0]["rule_id"] == "R1"
    assert snap["risk"]["protective_factors"] == ["High score"]
    assert snap["document_package"]["documents_found"][0]["filename"] == "pan.pdf"
    run_rec = workflow_ctx_to_run_record(
        incomplete_ctx, {"thread_id": "wf-2", "application_id": "APP-X"}
    )
    assert run_rec["documents_missing_count"] == 1


def test_p0a_fraud_four_state_panel_distinction(monkeypatch: pytest.MonkeyPatch):
    """render_fraud_assessment_panel strictly separates Clean, Incomplete, Flagged, and Unavailable."""
    events = []

    class _MockSt:
        @staticmethod
        def markdown(txt, **_kw):
            events.append(("markdown", txt))

        @staticmethod
        def caption(txt):
            events.append(("caption", txt))

        @staticmethod
        def info(txt):
            events.append(("info", txt))

        @staticmethod
        def success(txt):
            events.append(("success", txt))

    monkeypatch.setattr(ui_components, "st", _MockSt)
    monkeypatch.setattr(
        ui_components,
        "render_kv_grid",
        lambda items, columns=3: events.append(("kv", items)),
    )
    monkeypatch.setattr(
        ui_components, "render_banking_table", lambda **kw: events.append(("table", kw))
    )
    monkeypatch.setattr(
        ui_components,
        "render_alert_box",
        lambda title, msg, variant="info": events.append(
            ("alert", variant, title, msg)
        ),
    )

    # 1. Unavailable
    events.clear()
    ui_components.render_fraud_assessment_panel(
        {"available": False, "severity": "UNAVAILABLE"}
    )
    assert (
        "alert",
        "danger",
        "Fraud Assessment Unavailable",
        "FraudAnomalyAgent output is unavailable; never treated as clean.",
    ) in events

    # 2. Incomplete (never green!)
    events.clear()
    ui_components.render_fraud_assessment_panel(
        {
            "available": True,
            "status": "PARTIAL",
            "severity": "NONE",
            "flags": [],
            "missing_evidence": ["bank_statement"],
        }
    )
    assert any(e[0] == "alert" and e[2] == "Fraud Screening Incomplete" for e in events)
    assert not any(e[0] == "success" for e in events)

    # 3. Flagged + non-proof caption
    events.clear()
    ui_components.render_fraud_assessment_panel(
        {
            "available": True,
            "status": "ANOMALY_FLAGGED",
            "severity": "HIGH",
            "flags": [
                {
                    "rule_id": "ANOM-INC-001",
                    "anomaly_type": "INCOME_MISMATCH",
                    "severity": "HIGH",
                    "observed_value": "10000",
                    "expected_value": "50000",
                    "description": "Mismatch",
                }
            ],
        }
    )
    assert any(e[0] == "table" for e in events)
    assert any(e[0] == "caption" and "NOT proof of fraud" in e[1] for e in events)

    # 4. Clean (complete & verified)
    events.clear()
    ui_components.render_fraud_assessment_panel(
        {
            "available": True,
            "status": "CLEAN",
            "severity": "NONE",
            "flags": [],
            "missing_evidence": [],
        }
    )
    assert any(
        e[0] == "success" and "complete available documents" in e[1] for e in events
    )


def test_p0a_ui_paused_workflow_renders_truthfully_across_all_views(
    isolated_f2b_env, monkeypatch: pytest.MonkeyPatch
):
    """End-to-end AppTest verifies paused LangGraph workflow populates Results, Docs, Workspace, Review & Attribution."""
    docs_dir = isolated_f2b_env["docs_dir"]
    app_id = "APP-F2B-UI-01"
    shutil.copytree(
        PROJECT_ROOT / "data" / "documents" / "APP0001",
        docs_dir / app_id,
        dirs_exist_ok=True,
    )
    enroll_fixture_dossiers(docs_dir / app_id)
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(
                    app_id,
                    name="Harish Chauhan",
                    age=24,
                    employment_years=1.2,
                    monthly_income=37500.0,
                    existing_emi=16000.0,
                    loan_amount=500000.0,
                    loan_tenure=60,
                    credit_score=584,
                    bank_balance=140000.0,
                    monthly_expenses=13500.0,
                    number_of_dependents=3,
                ),
                headers=lo_hdr,
            ).status_code
            == 201
        )
        r_start = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-f2b-ui-01"},
            headers=lo_hdr,
        )
        assert r_start.status_code == 201, r_start.text
        assert r_start.json()["legacy_run_id"] is None
        assert not r_start.json()["legacy_projection_synced"]
        r_state = tc.get(
            "/api/v1/workflows/threads/wf-f2b-ui-01", headers=lo_hdr
        ).json()
        assert not r_state["legacy_projection_synced"]
        assert (
            tc.get(
                "/api/v1/audit/runs",
                params={"application_id": app_id},
                headers=lo_hdr,
            ).json()
            == []
        )

        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("f2b_sup")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        at.session_state["ui_selected_application_id"] = app_id
        at.session_state["ui_selected_thread_id"] = "wf-f2b-ui-01"

        # 1. Underwriting Results view
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Underwriting Results").run(
            timeout=25
        )
        assert not at.exception
        results_text = " ".join(
            str(x.value)
            for x in [*at.markdown, *at.info, *at.warning, *at.caption, *at.success]
        )
        assert "LangGraph Checkpoint Active: Thread `wf-f2b-ui-01`" in results_text
        assert "Audit persistence unavailable" not in results_text
        assert "Local session attribution active" not in results_text
        assert "FastAPI JWT/RBAC session active" not in results_text
        assert {"Workflow and audit", "Evaluation details"} <= {
            expander.label for expander in at.expander
        }
        assert (
            "No cross-document anomalies detected among complete available documents"
            in results_text
        )

        # 2. Document Review view (must find processed docs even without audit_runs)
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Document Review").run(
            timeout=25
        )
        assert not at.exception
        doc_text = " ".join(
            str(x.value) for x in [*at.markdown, *at.info, *at.warning, *at.caption]
        )
        assert "No Document Package Processed Yet" not in doc_text
        assert "identity_proof" in doc_text
        assert "bank_statement" in doc_text
        assert "salary_slip" in doc_text

        # 3. Application Details / Workspace view (must render paused doc count, recommendation)
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Application Details").run(
            timeout=25
        )
        assert not at.exception
        ws_text = " ".join(
            str(x.value) for x in [*at.markdown, *at.info, *at.warning, *at.caption]
        )
        assert "Verified (Complete)" in ws_text or "Processed" in ws_text
        assert "No underwriting run recorded yet" not in ws_text

        # 4. Underwriter Review Queue view
        at.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        at.selectbox(key="rq_selected_case_id").set_value(app_id).run(timeout=20)
        assert not at.exception
        rev_text = " ".join(
            str(x.value)
            for x in [*at.markdown, *at.info, *at.warning, *at.caption, *at.success]
        )
        assert "Eligibility Policy Rule Provenance" in rev_text
        assert "Extracted Document Evidence (Masked)" in rev_text


# ==============================================================================
# SUB-STAGE B (P0-B / F-2FA-03): FRAUD PROFILE PRESERVATION & MULTI-DOC FIELDS
# ==============================================================================


def test_p0b_detector_preserves_applicant_profile_including_zero_values():
    """CrossDocumentAnomalyDetector must never overwrite Applicant profile with loan_application.pdf."""
    from app.fraud.detectors import CrossDocumentAnomalyDetector
    from app.schemas.applicant import (
        ClassifiedDocument,
        DocumentPackageResult,
        ExtractedField,
    )

    profile = Applicant(
        applicant_id="APP-S4-UNIT",
        name="Priya Nair",
        age=31,
        employment_type="Salaried",
        employment_years=5.0,
        monthly_income=80000.0,
        existing_emi=0.0,
        loan_amount=400000.0,
        loan_tenure=36,
        credit_score=760,
        bank_balance=300000.0,
        monthly_expenses=20000.0,
        number_of_dependents=1,
    )
    pkg = DocumentPackageResult(
        applicant_id="APP-S4-UNIT",
        package_dir="data/documents/APP-S4-UNIT",
        processing_status="completed",
        documents_found=[
            ClassifiedDocument(
                document_id="doc_app",
                file_path="data/documents/APP-S4-UNIT/loan_application.pdf",
                document_type="loan_application",
                classification_confidence=0.95,
                classification_evidence="Matched filename",
                extracted_fields={
                    "applicant_name": ExtractedField(
                        field_name="applicant_name",
                        value="Harish Chauhan",
                        source_document="loan_application.pdf",
                        confidence=0.95,
                        evidence="Name: Harish Chauhan",
                    ),
                    "monthly_income": ExtractedField(
                        field_name="monthly_income",
                        value=37500.0,
                        source_document="loan_application.pdf",
                        confidence=0.95,
                        evidence="Monthly Income: 37500",
                    ),
                    "existing_emi": ExtractedField(
                        field_name="existing_emi",
                        value=16000.0,
                        source_document="loan_application.pdf",
                        confidence=0.95,
                        evidence="Existing EMI: 16000",
                    ),
                },
            ),
            ClassifiedDocument(
                document_id="doc_sal",
                file_path="data/documents/APP-S4-UNIT/salary_slip.pdf",
                document_type="salary_slip",
                classification_confidence=0.95,
                classification_evidence="Matched filename",
                extracted_fields={
                    "employee_name": ExtractedField(
                        field_name="employee_name",
                        value="Harish Chauhan",
                        source_document="salary_slip.pdf",
                        confidence=0.95,
                        evidence="Employee Name: Harish Chauhan",
                    ),
                    "net_salary": ExtractedField(
                        field_name="net_salary",
                        value=37500.0,
                        source_document="salary_slip.pdf",
                        confidence=0.95,
                        evidence="Net Salary: 37500",
                    ),
                },
            ),
            ClassifiedDocument(
                document_id="doc_bank",
                file_path="data/documents/APP-S4-UNIT/bank_statement.pdf",
                document_type="bank_statement",
                classification_confidence=0.95,
                classification_evidence="Matched filename",
                extracted_fields={
                    "account_holder": ExtractedField(
                        field_name="account_holder",
                        value="Harish Chauhan",
                        source_document="bank_statement.pdf",
                        confidence=0.95,
                        evidence="Account Holder: Harish Chauhan",
                    ),
                    "salary_credit": ExtractedField(
                        field_name="salary_credit",
                        value=37500.0,
                        source_document="bank_statement.pdf",
                        confidence=0.95,
                        evidence="Salary Credit: 37500",
                    ),
                    "emi_debit": ExtractedField(
                        field_name="emi_debit",
                        value=16000.0,
                        source_document="bank_statement.pdf",
                        confidence=0.95,
                        evidence="EMI Debit: 16000",
                    ),
                    "closing_balance": ExtractedField(
                        field_name="closing_balance",
                        value=140000.0,
                        source_document="bank_statement.pdf",
                        confidence=0.95,
                        evidence="Closing Balance: 140000",
                    ),
                },
            ),
        ],
    )

    detector = CrossDocumentAnomalyDetector()
    _, declared, _, _, _ = detector._extract_context(pkg, applicant_profile=profile)
    assert declared["name"] == "Priya Nair"
    assert declared["monthly_income"] == 80000.0
    assert declared["existing_emi"] == 0.0
    assert declared["bank_balance"] == 300000.0

    res = detector.detect_anomalies(pkg, applicant_profile=profile)
    rule_ids = {f.rule_id for f in res.flags}
    assert "ANOM-ID-001" in rule_ids
    assert "ANOM-INC-001" in rule_ids
    assert "ANOM-FIN-001" in rule_ids
    assert "ANOM-FIN-002" in rule_ids


def test_p0b_multi_doc_same_key_reconstruction_preserves_distinct_values():
    """Per-document extracted_fields survive LoanCaseState serialization and reconstruction."""
    from app.agents.base import reconstruct_document_package_from_state
    from app.api.workflow_coordinator import _build_safe_document_package_summary
    from app.schemas.agent_contracts import CaseIdentity
    from app.schemas.applicant import (
        ClassifiedDocument,
        DocumentPackageResult,
        ExtractedField,
    )
    from app.schemas.case_state import DocumentProcessingState, LoanCaseState

    f_app = ExtractedField(
        field_name="applicant_name",
        value="Alice Applicant",
        source_document="loan_application.pdf",
        confidence=0.9,
        evidence="Applicant Name: Alice Applicant",
    )
    f_id = ExtractedField(
        field_name="applicant_name",
        value="Bob Identity",
        source_document="identity_proof.pdf",
        confidence=0.9,
        evidence="Name: Bob Identity",
    )
    pkg = DocumentPackageResult(
        applicant_id="APP-MULTIDOC-1",
        package_dir="data/documents/APP-MULTIDOC-1",
        processing_status="completed",
        documents_found=[
            ClassifiedDocument(
                document_id="doc_app",
                file_path="loan_application.pdf",
                document_type="loan_application",
                classification_confidence=0.9,
                classification_evidence="Matched filename",
                extracted_fields={"applicant_name": f_app},
            ),
            ClassifiedDocument(
                document_id="doc_id",
                file_path="identity_proof.pdf",
                document_type="identity_proof",
                classification_confidence=0.9,
                classification_evidence="Matched filename",
                extracted_fields={"applicant_name": f_id},
            ),
        ],
        all_extracted_fields={
            "applicant_name": f_app,
            "identity_proof_applicant_name": f_id,
        },
    )

    doc_state = DocumentProcessingState.from_document_package_result(pkg)
    assert (
        doc_state.document_references[0].extracted_fields["applicant_name"].value
        == "Alice Applicant"
    )
    assert (
        doc_state.document_references[1].extracted_fields["applicant_name"].value
        == "Bob Identity"
    )

    reconstructed, orphans = reconstruct_document_package_from_state(
        "APP-MULTIDOC-1", doc_state
    )
    assert orphans == {}
    by_id = {d.document_id: d for d in reconstructed.documents_found}
    assert (
        by_id["doc_app"].extracted_fields["applicant_name"].value == "Alice Applicant"
    )
    assert by_id["doc_id"].extracted_fields["applicant_name"].value == "Bob Identity"

    case_state = LoanCaseState(
        identity=CaseIdentity(
            application_id="APP-MULTIDOC-1",
            applicant_id="APP-MULTIDOC-1",
            case_id="CASE-MULTIDOC-1",
        ),
        documents=doc_state,
    )
    safe_pkg = _build_safe_document_package_summary(case_state)
    assert safe_pkg is not None
    safe_by_id = {d.document_id: d for d in safe_pkg.documents_found}
    assert (
        safe_by_id["doc_app"].extracted_fields["applicant_name"].value
        == "Alice Applicant"
    )
    assert (
        safe_by_id["doc_id"].extracted_fields["applicant_name"].value == "Bob Identity"
    )


def test_p0b_e2e_scenario_s4_detects_forged_package_while_clean_case_stays_clean(
    isolated_f2b_env,
):
    """S4: Submitting APP0001 docs under mismatched Priya Nair profile fires ANOM-ID-001 & ANOM-INC-001; genuine Harish Chauhan stays clean."""
    docs_dir = isolated_f2b_env["docs_dir"]
    forged_id = "APP-F2B-S4-FORGED"
    clean_id = "APP-F2B-S4-CLEAN"
    shutil.copytree(
        PROJECT_ROOT / "data" / "documents" / "APP0001",
        docs_dir / forged_id,
        dirs_exist_ok=True,
    )
    enroll_fixture_dossiers(docs_dir / forged_id)
    shutil.copytree(
        PROJECT_ROOT / "data" / "documents" / "APP0001",
        docs_dir / clean_id,
        dirs_exist_ok=True,
    )
    enroll_fixture_dossiers(docs_dir / clean_id)

    with TestClient(fastapi_app) as tc:
        tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}

        # 1. Forged S4: Priya Nair declaring INR 80k income with APP0001 PDFs
        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(
                    forged_id,
                    name="Priya Nair",
                    age=32,
                    monthly_income=80000.0,
                    existing_emi=5000.0,
                    bank_balance=300000.0,
                ),
                headers=hdr,
            ).status_code
            == 201
        )
        r_forged = tc.post(
            f"/api/v1/workflows/applications/{forged_id}/start",
            json={"thread_id": "wf-f2b-s4-forged"},
            headers=hdr,
        )
        assert r_forged.status_code == 201, r_forged.text
        f_sum = r_forged.json()["state_summary"]
        assert f_sum["fraud_severity"] in {"MEDIUM", "HIGH"}
        flag_ids = {fl["rule_id"] for fl in f_sum["fraud"]["flags"]}
        assert "ANOM-ID-001" in flag_ids
        assert "ANOM-INC-001" in flag_ids

        # 2. Genuine matching profile: Harish Chauhan with APP0001 PDFs stays CLEAN
        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(
                    clean_id,
                    name="Harish Chauhan",
                    age=24,
                    employment_years=1.2,
                    monthly_income=37500.0,
                    existing_emi=16000.0,
                    loan_amount=500000.0,
                    loan_tenure=60,
                    credit_score=584,
                    bank_balance=140000.0,
                    monthly_expenses=13500.0,
                    number_of_dependents=3,
                ),
                headers=hdr,
            ).status_code
            == 201
        )
        r_clean = tc.post(
            f"/api/v1/workflows/applications/{clean_id}/start",
            json={"thread_id": "wf-f2b-s4-clean"},
            headers=hdr,
        )
        assert r_clean.status_code == 201, r_clean.text
        c_sum = r_clean.json()["state_summary"]
        assert c_sum["fraud"]["available"] is True
        assert c_sum["fraud"]["severity"] == "NONE"
        assert c_sum["fraud"]["flags"] == []


# ==============================================================================
# SUB-STAGE C (P0-C / F-2FA-09): REVIEW QUEUE SELECTOR, RECOVERY BANNER & RBAC
# ==============================================================================


def test_p0c_healthy_paused_workflow_suppresses_recovery_notice_and_underwriter_hides_run_buttons(
    isolated_f2b_env, monkeypatch: pytest.MonkeyPatch
):
    """Underwriter sees no Run/Re-evaluate buttons and healthy paused workflows never show recovery warnings."""
    docs_dir = isolated_f2b_env["docs_dir"]
    app_id = "APP-F2B-P0C-01"
    shutil.copytree(
        PROJECT_ROOT / "data" / "documents" / "APP0001",
        docs_dir / app_id,
        dirs_exist_ok=True,
    )
    enroll_fixture_dossiers(docs_dir / app_id)
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(
                    app_id,
                    name="Harish Chauhan",
                    age=24,
                    employment_years=1.2,
                    monthly_income=37500.0,
                    existing_emi=16000.0,
                    loan_amount=500000.0,
                    loan_tenure=60,
                    credit_score=584,
                    bank_balance=140000.0,
                    monthly_expenses=13500.0,
                    number_of_dependents=3,
                ),
                headers=lo_hdr,
            ).status_code
            == 201
        )
        r_start = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-f2b-p0c-01"},
            headers=lo_hdr,
        )
        assert r_start.status_code == 201, r_start.text
        threads_list = tc.get("/api/v1/workflows/threads", headers=lo_hdr).json()[
            "threads"
        ]
        assert threads_list[0]["legacy_sync_recoverable"] is False
        assert threads_list[0]["legacy_sync_status"] == "NOT_APPLICABLE"

        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("f2b_uw")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        at.session_state["ui_selected_application_id"] = app_id
        at.session_state["ui_selected_thread_id"] = "wf-f2b-p0c-01"

        # 1. Results page hides Run / Re-evaluate from UNDERWRITER
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Underwriting Results").run(
            timeout=25
        )
        assert not at.exception
        btn_keys_results = [b.key for b in at.button]
        assert "btn_run_from_results" not in btn_keys_results

        # 2. Application Details hides Re-run / Run Now from UNDERWRITER
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Application Details").run(
            timeout=25
        )
        assert not at.exception
        btn_keys_ws = [b.key for b in at.button]
        assert "ws_rerun_pipeline" not in btn_keys_ws
        assert "details_run_now" not in btn_keys_ws

        # 3. Underwriter Review Queue shows NO spurious Workflow Sync / Recovery Notice
        at.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        assert not at.exception
        rq_text = " ".join(
            str(x.value) for x in [*at.markdown, *at.info, *at.warning, *at.caption]
        )
        assert "Workflow Sync / Recovery Notice" not in rq_text


def test_p0c_multi_thread_parent_and_correction_distinguishable_in_review_selector(
    isolated_f2b_env, monkeypatch: pytest.MonkeyPatch
):
    """Parent finalized thread and pending correction child are uniquely selectable and show child PENDING metadata."""
    docs_dir = isolated_f2b_env["docs_dir"]
    app_id = "APP-F2B-CORR-01"
    shutil.copytree(
        PROJECT_ROOT / "data" / "documents" / "APP0001",
        docs_dir / app_id,
        dirs_exist_ok=True,
    )
    enroll_fixture_dossiers(docs_dir / app_id)
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        uw_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_uw", "password": "StrongPassword!1"},
        ).json()["access_token"]
        uw_hdr = {"Authorization": f"Bearer {uw_tok}"}
        sup_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_sup", "password": "StrongPassword!1"},
        ).json()["access_token"]
        sup_hdr = {"Authorization": f"Bearer {sup_tok}"}

        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(
                    app_id,
                    name="Harish Chauhan",
                    age=24,
                    employment_years=1.2,
                    monthly_income=37500.0,
                    existing_emi=16000.0,
                    loan_amount=500000.0,
                    loan_tenure=60,
                    credit_score=584,
                    bank_balance=140000.0,
                    monthly_expenses=13500.0,
                    number_of_dependents=3,
                ),
                headers=lo_hdr,
            ).status_code
            == 201
        )
        r_start = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-f2b-parent-1"},
            headers=lo_hdr,
        )
        assert r_start.status_code == 201, r_start.text
        r_rev = tc.post(
            "/api/v1/workflows/threads/wf-f2b-parent-1/resume",
            json={
                "action": "APPROVE",
                "decision_reason": "Initial approval for test parent decision",
                "confirmed": True,
            },
            headers=uw_hdr,
        )
        assert r_rev.status_code == 200, r_rev.text
        parent_rev_id = r_rev.json()["state_summary"]["review_history"][-1]["review_id"]

        # Start Supervisor linked correction returning for additional info so child remains active
        r_corr = tc.post(
            "/api/v1/workflows/threads/wf-f2b-parent-1/correct",
            json={
                "action": "REQUEST_ADDITIONAL_INFO",
                "decision_reason": "Supervisor reopened case for additional verification",
                "parent_review_id": parent_rev_id,
                "correction_explanation": "Need additional income verification documents",
                "additional_info_request": "Provide latest 6-month salary statement",
                "confirmed": True,
            },
            headers=sup_hdr,
        )
        assert r_corr.status_code == 200 or r_corr.status_code == 201, r_corr.text
        corr_tid = r_corr.json()["thread_id"]

        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("f2b_sup")
        at.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        at.session_state["ui_selected_application_id"] = app_id

        at.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        assert not at.exception
        # Default queue view should focus active child correction thread, NOT parent APPROVED thread!
        rq_text_pending = " ".join(
            str(x.value) for x in [*at.markdown, *at.info, *at.warning, *at.caption]
        )
        assert corr_tid in rq_text_pending
        assert "ADDITIONAL_INFO_REQUESTED" in rq_text_pending
        assert f"Thread `{corr_tid}`" in rq_text_pending

        # Also start a second thread after approving correction to verify 2 queue rows for same app_id stay distinct under ALL
        r_res_corr = tc.post(
            f"/api/v1/workflows/threads/{corr_tid}/resume",
            json={
                "action": "RETURN_TO_PENDING",
                "decision_reason": "Info received for review",
                "additional_info_response": "Salary slips attached",
                "confirmed": True,
            },
            headers=uw_hdr,
        )
        assert r_res_corr.status_code == 200, r_res_corr.text
        r_fin_corr = tc.post(
            f"/api/v1/workflows/threads/{corr_tid}/resume",
            json={
                "action": "APPROVE",
                "decision_reason": "Verified after correction",
                "confirmed": True,
            },
            headers=uw_hdr,
        )
        assert r_fin_corr.status_code == 200, r_fin_corr.text
        r_second = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-f2b-recheck-2"},
            headers=lo_hdr,
        )
        assert r_second.status_code == 201, r_second.text

        at2 = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        at2.text_input(key="ui_login_username").set_value("f2b_sup")
        at2.text_input(key="ui_login_password").set_value("StrongPassword!1")
        at2.button(key="ui_btn_sign_in").click().run(timeout=20)
        at2.session_state["ui_selected_application_id"] = app_id
        at2.sidebar.radio(key="sidebar_nav_radio").set_value(
            "Underwriter Review Queue"
        ).run(timeout=25)
        at2.selectbox(key="rq_filter_rev_status").set_value("ALL").run(timeout=20)
        assert not at2.exception
        selector = at2.selectbox(key="rq_selected_case_id")
        assert len(selector.options) >= 2
        assert len(set(selector.options)) == len(selector.options)
        assert any("wf-f2b-recheck-2" in str(opt) for opt in selector.options)


# ==============================================================================
# SUB-STAGE D (P1-A & P1-B / F-2FA-04 & F-2FA-05): DOCUMENTS & START SECURITY
# ==============================================================================


def test_p1ab_documents_fail_closed_and_409_dossier_protection(isolated_f2b_env):
    """Fail-closed 404/403 on documents endpoints and 409 lock after workflow start/finalization."""
    from app.database.applications import create_submitted_application

    docs_dir = isolated_f2b_env["docs_dir"]
    sample_pdf = (
        PROJECT_ROOT / "data" / "documents" / "APP0002" / "loan_application.pdf"
    ).read_bytes()

    with TestClient(fastapi_app) as tc:
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        uw_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_uw", "password": "StrongPassword!1"},
        ).json()["access_token"]
        uw_hdr = {"Authorization": f"Bearer {uw_tok}"}

        # 1. Nonexistent applicant -> 404 on upload & list, no disk dir created
        r_404_up = tc.post(
            "/api/v1/applicants/APP-NONEXISTENT/documents",
            files=[("files", ("loan_application.pdf", sample_pdf, "application/pdf"))],
            headers=lo_hdr,
        )
        assert r_404_up.status_code == 404
        assert not (docs_dir / "APP-NONEXISTENT").exists()
        assert (
            tc.get(
                "/api/v1/applicants/APP-NONEXISTENT/documents", headers=lo_hdr
            ).status_code
            == 404
        )

        # 2. Unattributed DB applicant & synthetic unsubmitted app -> LO 403 fail-closed
        create_submitted_application(
            Applicant.model_validate(_applicant_payload("APP-UNATTR-DOC")),
            submitted_by_user_id=None,
        )
        assert (
            tc.post(
                "/api/v1/applicants/APP-UNATTR-DOC/documents",
                files=[
                    ("files", ("loan_application.pdf", sample_pdf, "application/pdf"))
                ],
                headers=lo_hdr,
            ).status_code
            == 403
        )
        assert (
            tc.get(
                "/api/v1/applicants/APP-UNATTR-DOC/documents", headers=lo_hdr
            ).status_code
            == 403
        )
        assert (
            tc.post(
                "/api/v1/applicants/APP0001/documents",
                files=[("files", ("extra.pdf", sample_pdf, "application/pdf"))],
                headers=lo_hdr,
            ).status_code
            == 403
        )

        # 3. Owned app: upload succeeds pre-start, locks (409) when active, allows append during escalation, locks on finalize
        owned_id = "APP-P1A-LOCK"
        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(owned_id, name="Harish Chauhan"),
                headers=lo_hdr,
            ).status_code
            == 201
        )
        assert (
            tc.post(
                f"/api/v1/applicants/{owned_id}/documents",
                files=[
                    ("files", ("loan_application.pdf", sample_pdf, "application/pdf"))
                ],
                headers=lo_hdr,
            ).status_code
            == 201
        )

        r_start = tc.post(
            f"/api/v1/workflows/applications/{owned_id}/start",
            json={"thread_id": "wf-p1a-lock-1", "use_existing_documents": True},
            headers=lo_hdr,
        )
        assert r_start.status_code == 201

        # Paused awaiting_human_review -> locked (409)
        assert (
            tc.post(
                f"/api/v1/applicants/{owned_id}/documents",
                files=[("files", ("tamper.pdf", sample_pdf, "application/pdf"))],
                headers=lo_hdr,
            ).status_code
            == 409
        )

        # Escalate -> supplementary upload OK, overwrite original blocked (409)
        assert (
            tc.post(
                "/api/v1/workflows/threads/wf-p1a-lock-1/resume",
                json={
                    "action": "REQUEST_ADDITIONAL_INFO",
                    "decision_reason": "Need additional salary proof",
                    "additional_info_request": "Upload additional salary slip",
                    "confirmed": True,
                },
                headers=uw_hdr,
            ).status_code
            == 200
        )
        assert (
            tc.post(
                f"/api/v1/applicants/{owned_id}/documents",
                files=[
                    ("files", ("loan_application.pdf", sample_pdf, "application/pdf"))
                ],
                headers=lo_hdr,
            ).status_code
            == 409
        )
        assert (
            tc.post(
                f"/api/v1/applicants/{owned_id}/documents",
                files=[
                    (
                        "files",
                        ("supplementary_proof.pdf", sample_pdf, "application/pdf"),
                    )
                ],
                headers=lo_hdr,
            ).status_code
            == 201
        )

        # Return to pending and finalize -> locked (409)
        assert (
            tc.post(
                "/api/v1/workflows/threads/wf-p1a-lock-1/resume",
                json={
                    "action": "RETURN_TO_PENDING",
                    "decision_reason": "Uploaded supplementary proof",
                    "additional_info_response": "Attached supplementary_proof.pdf",
                    "confirmed": True,
                },
                headers=uw_hdr,
            ).status_code
            == 200
        )
        assert (
            tc.post(
                "/api/v1/workflows/threads/wf-p1a-lock-1/resume",
                json={
                    "action": "APPROVE",
                    "decision_reason": "Approved after additional proof review",
                    "confirmed": True,
                },
                headers=uw_hdr,
            ).status_code
            == 200
        )
        assert (
            tc.post(
                f"/api/v1/applicants/{owned_id}/documents",
                files=[("files", ("post_approval.pdf", sample_pdf, "application/pdf"))],
                headers=lo_hdr,
            ).status_code
            == 409
        )


def test_p1ab_unattributed_workflow_start_rejected_before_budget_and_checkpoint(
    isolated_f2b_env,
):
    """LOAN_OFFICER cannot start unattributed DB or synthetic unsubmitted applications (403, zero side effects)."""
    from app.database.applications import create_submitted_application

    with TestClient(fastapi_app) as tc:
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        admin_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_admin", "password": "StrongPassword!1"},
        ).json()["access_token"]
        admin_hdr = {"Authorization": f"Bearer {admin_tok}"}

        create_submitted_application(
            Applicant.model_validate(_applicant_payload("APP-UNATTR-START")),
            submitted_by_user_id=None,
        )

        # 1. LO denied on unattributed DB row AND missing app gets 404
        r_unattr = tc.post(
            "/api/v1/workflows/applications/APP-UNATTR-START/start",
            json={"thread_id": "wf-unattr-nope"},
            headers=lo_hdr,
        )
        assert r_unattr.status_code == 403

        r_404 = tc.post(
            "/api/v1/workflows/applications/APP-NO-SUCH-START/start",
            json={"thread_id": "wf-404-nope"},
            headers=lo_hdr,
        )
        assert r_404.status_code == 404

        # Zero checkpoint or budget side effects
        svc = api_deps.get_workflow_service()
        assert svc.get_thread_metadata(thread_id="wf-unattr-nope") is None
        assert svc.get_thread_metadata(thread_id="wf-404-nope") is None
        assert (
            svc.get_budget_summary(application_id="APP-UNATTR-START")["reservations"]
            == []
        )
        assert (
            svc.get_budget_summary(application_id="APP-NO-SUCH-START")["reservations"]
            == []
        )
        b_resp = tc.get(
            "/api/v1/workflows/applications/APP-UNATTR-START/budget",
            headers=admin_hdr,
        ).json()
        assert b_resp["budget_status"] == "NO_ACTIVITY"

        # 2. ADMIN (APPLICANT_VIEW_ALL) can still start unattributed DB / synthetic cases
        r_admin = tc.post(
            "/api/v1/workflows/applications/APP-UNATTR-START/start",
            json={"thread_id": "wf-admin-unattr-ok"},
            headers=admin_hdr,
        )
        assert r_admin.status_code == 201


# ==============================================================================
# SUB-STAGE E (P1-C & P1-D / F-2FA-06 & F-2FA-07): UNIFIED REVIEWS & VERIFIED FIELDS
# ==============================================================================


def test_p1cd_unified_reviews_queue_and_case_summary_include_paused_threads(
    isolated_f2b_env,
):
    """GET /reviews/queue & /reviews/case/{id} include paused and escalated LangGraph threads natively."""
    docs_dir = isolated_f2b_env["docs_dir"]
    app_id = "APP-F2B-UNIFIED-01"
    shutil.copytree(
        PROJECT_ROOT / "data" / "documents" / "APP0001",
        docs_dir / app_id,
        dirs_exist_ok=True,
    )
    enroll_fixture_dossiers(docs_dir / app_id)

    with TestClient(fastapi_app) as tc:
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        uw_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_uw", "password": "StrongPassword!1"},
        ).json()["access_token"]
        uw_hdr = {"Authorization": f"Bearer {uw_tok}"}

        assert (
            tc.post(
                "/api/v1/applicants",
                json=_applicant_payload(
                    app_id,
                    name="Harish Chauhan",
                    age=24,
                    employment_years=1.2,
                    monthly_income=37500.0,
                    existing_emi=16000.0,
                    loan_amount=500000.0,
                    loan_tenure=60,
                    credit_score=584,
                    bank_balance=140000.0,
                    monthly_expenses=13500.0,
                    number_of_dependents=3,
                ),
                headers=lo_hdr,
            ).status_code
            == 201
        )
        r_start = tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-f2b-unified-01"},
            headers=lo_hdr,
        )
        assert r_start.status_code == 201, r_start.text

        # Direct API call to /reviews/queue MUST see paused workflow with real name
        q_resp = tc.get("/api/v1/reviews/queue", headers=uw_hdr)
        assert q_resp.status_code == 200
        q_data = q_resp.json()
        assert q_data["total"] == 1
        item = q_data["queue"][0]
        assert item["applicant_id"] == app_id
        assert item["applicant_name"] == "Harish Chauhan"
        assert item["thread_id"] == "wf-f2b-unified-01"
        assert item["is_workflow_paused"] is True
        assert item["human_review_status"] == "PENDING"
        assert q_data["metrics"]["pending_reviews"] == 1

        # Direct API call to /reviews/case/{id} MUST return real AI rec & active thread
        case_resp = tc.get(f"/api/v1/reviews/case/{app_id}", headers=uw_hdr)
        assert case_resp.status_code == 200
        case_data = case_resp.json()
        assert case_data["ai_recommendation"] not in {None, "NOT_EVALUATED"}
        assert case_data["active_thread_id"] == "wf-f2b-unified-01"
        assert case_data["latest_run_id"] is not None
        assert case_data["workflow_status"] == "awaiting_human_review"

        # Escalate -> remains visible under ADDITIONAL_INFO_REQUESTED filter without duplicates
        assert (
            tc.post(
                "/api/v1/workflows/threads/wf-f2b-unified-01/resume",
                json={
                    "action": "REQUEST_ADDITIONAL_INFO",
                    "decision_reason": "Request latest statement verification",
                    "additional_info_request": "Submit verified employer letter",
                    "confirmed": True,
                },
                headers=uw_hdr,
            ).status_code
            == 200
        )
        q_esc = tc.get(
            "/api/v1/reviews/queue",
            params={"review_status": "ADDITIONAL_INFO_REQUESTED"},
            headers=uw_hdr,
        ).json()
        assert q_esc["total"] == 1
        assert q_esc["queue"][0]["thread_id"] == "wf-f2b-unified-01"


def test_p1cd_explicit_verified_fields_and_stale_incomplete_precedence(
    isolated_f2b_env,
):
    """Explicit verified_fields control HUMAN_VERIFIED without keyword hacks, and stale INCOMPLETE never blocks."""
    from app.orchestration.legacy_projection import _derive_document_verification_status
    from app.schemas.agent_contracts import AgentLifecycleStatus, CaseIdentity
    from app.schemas.case_state import (
        DecisionReasoningState,
        DocumentProcessingState,
        DocumentReferenceSummary,
        LoanCaseState,
        VerificationState,
        WorkflowMetadataState,
    )
    from app.schemas.review import HumanReviewAction, HumanReviewEvent, ReviewStatus

    docs_dir = isolated_f2b_env["docs_dir"]
    app_kw = "APP-F2B-VF-KW"
    app_explicit = "APP-F2B-VF-EXP"
    app_missing = "APP-F2B-VF-MISS"
    source = PROJECT_ROOT / "data" / "documents" / "APP0001"
    for aid in (app_kw, app_explicit):
        copy_dossier_with_reference(source, docs_dir / aid)
        enroll_fixture_dossiers(docs_dir / aid)
    copy_dossier_with_reference(
        source, docs_dir / app_missing, omit=("bank_statement.pdf",)
    )
    enroll_fixture_dossiers(docs_dir / app_missing)

    with TestClient(fastapi_app) as tc:
        lo_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_officer", "password": "StrongPassword!1"},
        ).json()["access_token"]
        lo_hdr = {"Authorization": f"Bearer {lo_tok}"}
        uw_tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_uw", "password": "StrongPassword!1"},
        ).json()["access_token"]
        uw_hdr = {"Authorization": f"Bearer {uw_tok}"}

        for aid in (app_kw, app_explicit, app_missing):
            assert (
                tc.post(
                    "/api/v1/applicants",
                    json=_applicant_payload(
                        aid,
                        name="Harish Chauhan",
                        age=24,
                        employment_years=1.2,
                        monthly_income=37500.0,
                        existing_emi=16000.0,
                        loan_amount=500000.0,
                        loan_tenure=60,
                        credit_score=584,
                        bank_balance=140000.0,
                        monthly_expenses=13500.0,
                        number_of_dependents=3,
                    ),
                    headers=lo_hdr,
                ).status_code
                == 201
            )

        assert (
            tc.post(
                f"/api/v1/workflows/applications/{app_kw}/start",
                json={"thread_id": "wf-vf-kw"},
                headers=lo_hdr,
            ).status_code
            == 201
        )
        # Unknown verified field rejected with 422
        assert (
            tc.post(
                "/api/v1/workflows/threads/wf-vf-kw/resume",
                json={
                    "action": "APPROVE",
                    "decision_reason": "Approved review with unknown field",
                    "verified_fields": ["rogue_field"],
                    "confirmed": True,
                },
                headers=uw_hdr,
            ).status_code
            == 422
        )

        # Explicit empty verified_fields=[] must NOT promote via keywords in prose!
        res_kw = tc.post(
            "/api/v1/workflows/threads/wf-vf-kw/resume",
            json={
                "action": "APPROVE",
                "decision_reason": "Verified all income, salary, bank balance and employer manually",
                "verified_fields": [],
                "confirmed": True,
            },
            headers=uw_hdr,
        )
        assert res_kw.status_code == 200, res_kw.text
        assert (
            res_kw.json()["state_summary"]["document_verification_status"]
            == "CONSISTENT"
        )

        # Explicit full verified_fields list promotes CONSISTENT -> HUMAN_VERIFIED even without keywords
        assert (
            tc.post(
                f"/api/v1/workflows/applications/{app_explicit}/start",
                json={"thread_id": "wf-vf-exp"},
                headers=lo_hdr,
            ).status_code
            == 201
        )
        res_exp = tc.post(
            "/api/v1/workflows/threads/wf-vf-exp/resume",
            json={
                "action": "APPROVE",
                "decision_reason": "Approved per underwriting review checklist",
                "verified_fields": [
                    "applicant_name",
                    "monthly_income",
                    "existing_emi",
                    "bank_balance",
                    "employer_name",
                    "credit_score",
                    "age",
                    "employment_type",
                    "employment_years",
                    "loan_amount",
                    "loan_tenure",
                ],
                "confirmed": True,
            },
            headers=uw_hdr,
        )
        assert res_exp.status_code == 200, res_exp.text
        assert (
            res_exp.json()["state_summary"]["document_verification_status"]
            == "HUMAN_VERIFIED"
        )

        # Missing required docs stays INCOMPLETE even with verified_fields on APPROVE
        assert (
            tc.post(
                f"/api/v1/workflows/applications/{app_missing}/start",
                json={"thread_id": "wf-vf-miss"},
                headers=lo_hdr,
            ).status_code
            == 201
        )
        res_miss = tc.post(
            "/api/v1/workflows/threads/wf-vf-miss/resume",
            json={
                "action": "APPROVE",
                "decision_reason": "Approved despite missing bank statement",
                "verified_fields": ["applicant_name", "monthly_income"],
                "confirmed": True,
            },
            headers=uw_hdr,
        )
        assert res_miss.status_code == 200, res_miss.text
        assert (
            res_miss.json()["state_summary"]["document_verification_status"]
            == "INCOMPLETE"
        )

    # Stale existing decision_reasoning.document_verification_status == INCOMPLETE must not block complete HUMAN_VERIFIED
    from app.schemas.decision import DecisionOutcome, DecisionReasoningResult

    stale_case = LoanCaseState(
        identity=CaseIdentity(
            application_id="APP-STALE-1",
            applicant_id="APP-STALE-1",
            case_id="CASE-STALE-1",
        ),
        documents=DocumentProcessingState(
            document_references=[
                DocumentReferenceSummary(
                    document_id="doc_1",
                    document_type="loan_application",
                    classification_confidence=0.95,
                )
            ],
            documents_missing=[],
            status=AgentLifecycleStatus.COMPLETED,
        ),
        verification=VerificationState(
            verified_fields={"applicant_name": "Harish"},
            verification_findings=[
                "[DETERMINISTIC | HUMAN_VERIFIED] applicant_name: Explicitly verified"
            ],
            status=AgentLifecycleStatus.COMPLETED,
        ),
        decision_reasoning=DecisionReasoningState(
            decision_result=DecisionReasoningResult(
                application_id="APP-STALE-1",
                applicant_id="APP-STALE-1",
                recommendation=DecisionOutcome.MANUAL_REVIEW,
                confidence=70.0,
                document_verification_status="INCOMPLETE",
            ),
            status=AgentLifecycleStatus.COMPLETED,
        ),
        workflow=WorkflowMetadataState(
            human_review_events=[
                HumanReviewEvent(
                    review_id="REV-1",
                    source_run_id="RUN-1",
                    application_id="APP-STALE-1",
                    applicant_id="APP-STALE-1",
                    original_ai_recommendation="MANUAL_REVIEW",
                    original_pipeline_status="SUCCESS",
                    action=HumanReviewAction.APPROVE,
                    human_decision="APPROVE",
                    reviewer_id="uw1",
                    reviewer_role="UNDERWRITER",
                    decision_reason="Verified completely",
                    previous_review_status=ReviewStatus.PENDING,
                    new_review_status=ReviewStatus.APPROVED,
                    submission_hash="h-stale-1",
                )
            ]
        ),
    )
    assert _derive_document_verification_status(stale_case) == "HUMAN_VERIFIED"


# ==============================================================================
# SUB-STAGE F (P1-E & P1-F / F-2FA-02, F-2FA-08, F-2FA-10): CONFIG & PATHS
# ==============================================================================


def test_p1ef_settings_defaults_enforce_auth_cost_cap_provider_and_docs_dir(
    monkeypatch: pytest.MonkeyPatch,
):
    """Settings defaults enforce auth, case cost budget cap, configurable provider, and centralized docs path."""
    for env_key in (
        "STREAMLIT_AUTH_REQUIRED",
        "LLM_MAX_ESTIMATED_COST_PER_CASE",
        "DEFAULT_LLM_PROVIDER",
        "DOCUMENTS_BASE_DIR",
    ):
        monkeypatch.delenv(env_key, raising=False)
    from config.settings import Settings

    s = Settings(_env_file=None)
    assert s.streamlit_auth_required is True
    assert s.is_streamlit_auth_enforced() is True
    assert s.llm_max_estimated_cost_per_case == 0.05
    assert s.default_llm_provider == "gemini"
    assert s.documents_base_dir == "data/documents"


def test_p1ef_default_streamlit_boot_enforces_login_and_api_mode_never_falls_back(
    isolated_f2b_env, monkeypatch: pytest.MonkeyPatch
):
    """Default Streamlit launch shows login gate; unreachable API_BASE_URL fails closed without standalone fallback."""
    monkeypatch.delenv("STREAMLIT_AUTH_REQUIRED", raising=False)
    monkeypatch.delenv("API_BASE_URL", raising=False)
    get_settings.cache_clear()

    # 1. Default standalone boot requires sign-in (does not bypass to unauthenticated Dashboard)
    at_default = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(
        timeout=20
    )
    assert not at_default.exception
    info_txt = " ".join(str(x.value) for x in at_default.info)
    assert "Authentication is required by default" in info_txt

    # 2. When API_BASE_URL is configured and unreachable after login, fail closed cleanly (no local fallback)
    def _down_client(**_kw):
        transport = httpx.MockTransport(
            lambda req: (_ for _ in ()).throw(
                httpx.ConnectError("Connection refused", request=req)
            )
        )
        return httpx.Client(transport=transport)

    import httpx

    monkeypatch.setenv("API_BASE_URL", "http://127.0.0.1:59999")
    get_settings.cache_clear()
    monkeypatch.setattr(ui_api_client, "_CUSTOM_CLIENT_FACTORY", _down_client)

    at_api = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
    assert not at_api.exception
    api_info = " ".join(str(x.value) for x in at_api.info)
    assert "Connected FastAPI Backend Mode is active" in api_info


def test_p1ef_documents_base_dir_env_controls_upload_and_workflow_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Setting DOCUMENTS_BASE_DIR env var redirects uploads and workflow ingestion without patching routes."""
    custom_docs = (tmp_path / "env_docs_root").resolve()
    db_file = (tmp_path / "env_docs.db").resolve()
    cp_file = (tmp_path / "env_docs_cp.db").resolve()

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(cp_file))
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(custom_docs))
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    monkeypatch.setenv("GROQ_ENABLED", "false")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
    monkeypatch.setattr(
        documents_route,
        "DOCUMENTS_BASE_DIR",
        documents_route._DEFAULT_DOCUMENTS_BASE_DIR,
    )

    get_settings.cache_clear()
    reset_engine()
    api_deps.reset_auth_service()
    api_deps.reset_workflow_service()
    init_db()

    try:
        auth = api_deps.get_auth_service()
        auth.init_tables()
        auth.create_user(
            UserCreate(
                username="env_lo",
                full_name="Env Loan Officer",
                email="env_lo@example.com",
                password="StrongPassword!1",
                role=Role.LOAN_OFFICER,
            )
        )
        assert documents_route.resolve_documents_base_dir() == str(custom_docs)

        sample_pdf = (
            PROJECT_ROOT / "data" / "documents" / "APP0001" / "loan_application.pdf"
        ).read_bytes()
        with TestClient(fastapi_app) as tc:
            tok = tc.post(
                "/api/v1/auth/login",
                json={"username": "env_lo", "password": "StrongPassword!1"},
            ).json()["access_token"]
            hdr = {"Authorization": f"Bearer {tok}"}

            app_id = "APP-ENV-DOCS-01"
            assert (
                tc.post(
                    "/api/v1/applicants",
                    json=_applicant_payload(app_id, name="Harish Chauhan"),
                    headers=hdr,
                ).status_code
                == 201
            )
            r_up = tc.post(
                f"/api/v1/applicants/{app_id}/documents",
                files=[
                    ("files", ("loan_application.pdf", sample_pdf, "application/pdf"))
                ],
                headers=hdr,
            )
            assert r_up.status_code == 201, r_up.text
            assert (custom_docs / app_id / "loan_application.pdf").is_file()
            assert not (PROJECT_ROOT / "data" / "documents" / app_id).exists()

            r_list = tc.get(f"/api/v1/applicants/{app_id}/documents", headers=hdr)
            assert r_list.status_code == 200
            assert len(r_list.json()) == 1

            r_start = tc.post(
                f"/api/v1/workflows/applications/{app_id}/start",
                json={"thread_id": "wf-env-docs-01", "use_existing_documents": True},
                headers=hdr,
            )
            assert r_start.status_code == 201, r_start.text
            docs_found = r_start.json()["state_summary"]["document_package"][
                "documents_found"
            ]
            assert len(docs_found) == 1
    finally:
        api_deps.reset_workflow_service()
        api_deps.reset_auth_service()
        reset_engine()
        get_settings.cache_clear()


# ==============================================================================
# Sub-stage G (F-2FA-11): Clean-Case Status Distinction & Audit Human Decision
# ==============================================================================


def test_p2_clean_case_status_display_and_variant_distinction():
    """Clean paused cases show 'Awaiting Human Verification', never misleading 'Partial'."""
    from app.ui.components import (
        format_pipeline_status_display,
        is_clean_awaiting_verification,
        status_variant_for,
    )

    clean_paused = {
        "pipeline_status": "PARTIAL_SUCCESS",
        "documents_missing_count": 0,
        "document_verification_status": "CONSISTENT",
        "agent_statuses": {"eligibility_agent": "SUCCESS", "risk_agent": "SUCCESS"},
        "human_review_status": "PENDING",
        "latest_human_decision": None,
    }
    assert is_clean_awaiting_verification(clean_paused) is True
    assert format_pipeline_status_display(clean_paused) == "Awaiting Human Verification"
    assert status_variant_for("Awaiting Human Verification") == "info"

    clean_finalized = {
        **clean_paused,
        "latest_human_decision": "APPROVED",
        "human_review_status": "APPROVED",
    }
    assert is_clean_awaiting_verification(clean_finalized) is False
    assert format_pipeline_status_display(clean_finalized) == "Completed"

    missing_docs_partial = {
        "pipeline_status": "PARTIAL_SUCCESS",
        "documents_missing_count": 2,
        "human_review_status": "PENDING",
    }
    assert is_clean_awaiting_verification(missing_docs_partial) is False
    assert format_pipeline_status_display(missing_docs_partial) == "Partial"

    incomplete_doc_ver = {
        "pipeline_status": "PARTIAL_SUCCESS",
        "documents_missing_count": 0,
        "document_verification_status": "INCOMPLETE",
        "human_review_status": "PENDING",
    }
    assert is_clean_awaiting_verification(incomplete_doc_ver) is False
    assert format_pipeline_status_display(incomplete_doc_ver) == "Partial"

    failed_agent_partial = {
        "pipeline_status": "PARTIAL_SUCCESS",
        "documents_missing_count": 0,
        "agent_statuses": {"risk_agent": {"status": "FAILED"}},
    }
    assert is_clean_awaiting_verification(failed_agent_partial) is False
    assert format_pipeline_status_display(failed_agent_partial) == "Partial"


def test_p2_audit_runs_and_api_project_latest_human_decision(isolated_f2b_env):
    """get_audit_runs and /api/v1/audit/runs project per-run latest_human_decision."""
    from fastapi.testclient import TestClient

    from app.database.audit import (
        get_audit_run_by_id,
        get_audit_runs,
        init_audit_table,
        save_underwriting_run,
    )
    from app.database.reviews import init_reviews_table, insert_human_review_event
    from app.schemas.decision import (
        DecisionOutcome,
        DecisionReason,
        DecisionReasoningResult,
    )
    from app.schemas.underwriting import (
        OrchestrationStatus,
        UnderwritingAnalysisResult,
    )

    init_audit_table()
    init_reviews_table()

    analysis = UnderwritingAnalysisResult(
        application_id="APP0003",
        applicant_id="APP0003",
        orchestration_status=OrchestrationStatus.PARTIAL_SUCCESS,
    )
    decision = DecisionReasoningResult(
        application_id="APP0003",
        applicant_id="APP0003",
        recommendation=DecisionOutcome.MANUAL_REVIEW,
        confidence=88.0,
        risk_category="LOW",
        risk_score=18.5,
        eligibility_status="ELIGIBLE",
        document_verification_status="CONSISTENT",
        fraud_status="CLEAN",
        reasons=[
            DecisionReason(
                code="DEC-REV-001",
                category="REVIEW",
                severity="INFO",
                description="Human verification required.",
                evidence="Clean documents awaiting verification.",
                source_agent="DecisionAgent",
            )
        ],
        summary="Clean low-risk application awaiting human verification.",
    )

    run_reviewed = save_underwriting_run(
        analysis, decision, execution_time_ms=42.0, run_id="RUN-APP0003-REV1"
    )
    run_pending = save_underwriting_run(
        analysis, decision, execution_time_ms=38.0, run_id="RUN-APP0003-PEND2"
    )
    insert_human_review_event(
        {
            "source_run_id": run_reviewed,
            "application_id": "APP0003",
            "applicant_id": "APP0003",
            "original_ai_recommendation": "MANUAL_REVIEW",
            "original_pipeline_status": "PARTIAL_SUCCESS",
            "action": "APPROVE",
            "human_decision": "APPROVED",
            "reviewer_id": "uw_test_1",
            "decision_reason": "Clean verified income and identity documents.",
            "previous_review_status": "PENDING",
            "new_review_status": "APPROVED",
            "submission_hash": "hash-p2-rev1",
        }
    )

    by_id_rev = get_audit_run_by_id(run_reviewed)
    by_id_pend = get_audit_run_by_id(run_pending)
    assert by_id_rev is not None and by_id_pend is not None
    assert by_id_rev["latest_human_decision"] == "APPROVED"
    assert by_id_rev["human_review_status"] == "APPROVED"
    assert by_id_pend["latest_human_decision"] is None
    assert by_id_pend["human_review_status"] == "PENDING"

    with TestClient(fastapi_app) as tc:
        tok = tc.post(
            "/api/v1/auth/login",
            json={"username": "f2b_uw", "password": "StrongPassword!1"},
        ).json()["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}
        resp = tc.get("/api/v1/audit/runs?application_id=APP0003", headers=hdr)
        assert resp.status_code == 200, resp.text
        rows_by_id = {r["run_id"]: r for r in resp.json()}
        assert rows_by_id[run_reviewed]["latest_human_decision"] == "APPROVED"
        assert rows_by_id[run_reviewed]["human_review_status"] == "APPROVED"
        assert rows_by_id[run_pending]["latest_human_decision"] is None
        assert rows_by_id[run_pending]["human_review_status"] == "PENDING"

    runs_local = {r["run_id"]: r for r in get_audit_runs(application_id="APP0003")}
    assert runs_local[run_reviewed]["latest_human_decision"] == "APPROVED"
    assert runs_local[run_pending]["latest_human_decision"] is None
