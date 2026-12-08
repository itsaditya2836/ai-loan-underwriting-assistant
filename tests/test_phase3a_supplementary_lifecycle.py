"""Phase 3A Supplementary Document Lifecycle Completion regression tests (16 focused scenarios)."""

from __future__ import annotations

import io
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen import canvas
from streamlit.testing.v1 import AppTest

from app.agents.verification_agent import VerificationAgent
from app.api import dependencies as api_deps
from app.api.dependencies import reset_auth_service, reset_workflow_service
from app.api.main import create_app
from app.api.routes import documents as documents_route
from app.auth.models import Role, UserCreate
from app.database.engine import reset_engine
from app.database.workflow_store import (
    get_agent_execution_audit_history,
    list_application_documents,
)
from app.document_processing.document_package import DocumentPackageProcessor
from app.llm import ProviderManager
from app.orchestration.langgraph_workflow import (
    LangGraphUnderwritingOrchestrator,
)
from app.orchestration.legacy_projection import _derive_document_verification_status
from app.schemas import (
    CaseIdentity,
    DocumentProcessingState,
    ExtractedField,
    HumanReviewAction,
    HumanReviewEvent,
    LoanCaseState,
    ReviewStatus,
    VerificationState,
    WorkflowMetadataState,
)
from app.schemas.case_state import DocumentReferenceSummary
from app.ui import api_client as ui_api_client
from config.settings import get_settings
from tests.ocr_support import requires_tesseract
from tests.ui_nav import nav_to

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolate_phase3a(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DB, checkpoints, uploaded docs, and singletons per test."""
    db_file = (tmp_path / "phase3a.db").resolve()
    cp_file = (tmp_path / "phase3a_cp.db").resolve()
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
    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path))
    y = 780
    for line in lines:
        c.drawString(50, y, line)
        y -= 18
    c.save()
    return path


def _create_scanned_salary_pdf(path: Path, *, net_salary: str = "85,000.00") -> Path:
    """Create a genuine image-only scanned salary slip PDF triggering Tesseract OCR."""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    img = Image.new("RGB", (1100, 420), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=22)
    draw.text(
        (40, 40), "PAYSLIP FOR THE MONTH OF NOVEMBER 2026", fill="black", font=font
    )
    draw.text((40, 95), "Employer: Acme FinTech Pvt Ltd", fill="black", font=font)
    draw.text((40, 145), "Employee Name: Aarav Sharma", fill="black", font=font)
    draw.text((40, 195), "Basic Salary: 65,000.00", fill="black", font=font)
    draw.text(
        (40, 250), f"NET SALARY PAYABLE: INR {net_salary}", fill="black", font=font
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    doc.new_page().insert_image(pymupdf.Rect(50, 50, 540, 270), stream=buf.getvalue())
    doc.save(str(path))
    doc.close()
    return path


def _applicant_payload(app_id: str, **overrides: Any) -> Dict[str, Any]:
    base = {
        "applicant_id": app_id,
        "name": "Aarav Sharma",
        "age": 34,
        "employment_type": "salaried",
        "employer_name": "Acme FinTech Pvt Ltd",
        "employment_years": 6.0,
        "monthly_income": 85000.0,
        "other_income": 0.0,
        "existing_emi": 10000.0,
        "monthly_expenses": 20000.0,
        "number_of_dependents": 1,
        "bank_balance": 350000.0,
        "loan_amount": 500000.0,
        "loan_tenure": 36,
        "loan_purpose": "home_renovation",
        "credit_score": 760,
        "pan_number": "ABCDE1234F",
        "city": "Bengaluru",
        "state": "Karnataka",
        "residential_status": "Owned",
    }
    base.update(overrides)
    return base


def _setup_users(tc: TestClient) -> Dict[str, Any]:
    auth = api_deps.get_auth_service()
    auth.init_tables()
    users: Dict[str, Any] = {}
    headers: Dict[str, Dict[str, str]] = {}
    for key, uname, role in (
        ("lo1", "p3a_lo1", Role.LOAN_OFFICER),
        ("lo2", "p3a_lo2", Role.LOAN_OFFICER),
        ("uw1", "p3a_uw1", Role.UNDERWRITER),
        ("sup1", "p3a_sup1", Role.SUPERVISOR),
        ("admin", "p3a_admin", Role.ADMINISTRATOR),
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
        users[key] = u
        login = tc.post(
            "/api/v1/auth/login",
            json={"username": uname, "password": "StrongPassword!1"},
        )
        assert login.status_code == 200, login.text
        headers[key] = {"Authorization": f"Bearer {login.json()['access_token']}"}
    return {"users": users, "headers": headers}


def _bootstrap_escalated_case(
    tc: TestClient,
    docs_dir: Path,
    *,
    app_id: str,
    thread_id: str,
    action: str = "REQUEST_ADDITIONAL_INFO",
    extra_original_pdf: bool = False,
) -> Dict[str, Any]:
    uinfo = _setup_users(tc)
    h = uinfo["headers"]

    res_app = tc.post(
        "/api/v1/applicants", json=_applicant_payload(app_id), headers=h["lo1"]
    )
    assert res_app.status_code == 201, res_app.text

    app_pdf = _create_pdf(
        docs_dir / f"{app_id}_orig_app.pdf",
        [
            "LOAN APPLICATION FORM",
            f"Applicant ID: {app_id}",
            "Applicant Name: Aarav Sharma",
            "Employer: Acme FinTech Pvt Ltd",
            "Monthly Income: INR 85,000",
            "Existing EMI: INR 10,000",
            "Bank Balance: INR 350,000",
            "Requested Amount: INR 500,000",
        ],
    )
    files_payload = [
        ("files", ("loan_application.pdf", app_pdf.read_bytes(), "application/pdf"))
    ]
    if extra_original_pdf:
        kyc_pdf = _create_pdf(
            docs_dir / f"{app_id}_orig_kyc.pdf",
            [
                "IDENTITY VERIFICATION - KYC",
                "Applicant Name: Aarav Sharma",
                "PAN: ABCDE1234F",
            ],
        )
        files_payload.append(
            ("files", ("identity_kyc.pdf", kyc_pdf.read_bytes(), "application/pdf"))
        )

    up = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=files_payload,
        headers=h["lo1"],
    )
    assert up.status_code == 201, up.text

    start = tc.post(
        f"/api/v1/workflows/applications/{app_id}/start",
        json={"thread_id": thread_id, "interrupt_on_review": True},
        headers=h["lo1"],
    )
    assert start.status_code == 201, start.text

    rev_body: Dict[str, Any] = {
        "action": action,
        "decision_reason": "Missing supplementary proof before final decision.",
        "confirmed": True,
    }
    if action == "REQUEST_ADDITIONAL_INFO":
        rev_body["additional_info_request"] = (
            "Please upload latest salary slip and bank statement."
        )
    elif action == "RETURN_FOR_INVESTIGATION":
        rev_body["investigation_instructions"] = "Verify employer and bank liquidity."

    esc = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/resume",
        json=rev_body,
        headers=h["uw1"],
    )
    assert esc.status_code == 200, esc.text
    return {
        "headers": h,
        "users": uinfo["users"],
        "start": start.json(),
        "esc": esc.json(),
    }


def test_p3a_01_upload_persists_manifest_and_audit_when_escalated(tmp_path: Path):
    """1. Uploading supplementary documents during escalation persists manifest + upload audit."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-01"
    thread_id = "wf-p3a-01"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    supp_pdf = _create_pdf(
        tmp_path / "salary_supp.pdf",
        [
            "SALARY SLIP NOVEMBER 2026",
            "Applicant Name: Aarav Sharma",
            "Employer: Acme FinTech Pvt Ltd",
            "Net Salary Payable: INR 85,000",
        ],
    )
    up = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            (
                "files",
                ("salary_slip_followup.pdf", supp_pdf.read_bytes(), "application/pdf"),
            )
        ],
        headers=h["lo1"],
    )
    assert up.status_code == 201, up.text
    body = up.json()
    assert body["files"][0]["origin_type"] == "SUPPLEMENTARY"
    assert body["files"][0]["processing_status"] == "UPLOADED"
    assert body["origin_type"] == "SUPPLEMENTARY"

    manifest = list_application_documents(app_id)
    by_name = {m["filename"]: m for m in manifest}
    assert "loan_application.pdf" in by_name
    assert by_name["loan_application.pdf"]["origin_type"] == "ORIGINAL"
    assert by_name["loan_application.pdf"]["incorporated_in_run_id"] is not None

    assert "salary_slip_followup.pdf" in by_name
    supp_row = by_name["salary_slip_followup.pdf"]
    assert supp_row["origin_type"] == "SUPPLEMENTARY"
    assert supp_row["processing_status"] == "UPLOADED"
    assert supp_row["uploaded_by_username"] == "p3a_lo1"
    assert supp_row["source_thread_id"] == thread_id
    assert supp_row["incorporated_in_run_id"] is None

    audits = get_agent_execution_audit_history(application_id=app_id)
    assert any(
        a["node_name"] == "supplementary_document_upload"
        or a["agent_id"] == "supplementary_document_upload"
        for a in audits
    )


def test_p3a_02_unauthorized_supplementary_upload_rejected(tmp_path: Path):
    """2. Unauthorized user or wrong-owner LO cannot upload supplementary documents."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-02"
    thread_id = "wf-p3a-02"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    supp_pdf = _create_pdf(
        tmp_path / "unauth.pdf", ["BANK STATEMENT", "Closing Balance: 350000"]
    )
    file_tup = [
        ("files", ("bank_stmt_followup.pdf", supp_pdf.read_bytes(), "application/pdf"))
    ]

    # Unauthenticated -> 401
    unauth = tc.post(f"/api/v1/applicants/{app_id}/documents", files=file_tup)
    assert unauth.status_code == 401

    # Other Loan Officer -> 403
    lo2_resp = tc.post(
        f"/api/v1/applicants/{app_id}/documents", files=file_tup, headers=h["lo2"]
    )
    assert lo2_resp.status_code == 403

    # Reviewer (no upload/create permission) -> 403
    uw_resp = tc.post(
        f"/api/v1/applicants/{app_id}/documents", files=file_tup, headers=h["uw1"]
    )
    assert uw_resp.status_code == 403

    manifest = list_application_documents(app_id)
    assert all(m["filename"] != "bank_stmt_followup.pdf" for m in manifest)


def test_p3a_03_duplicate_filename_and_binary_sha256_handling(tmp_path: Path):
    """3. Filename overwrite raises 409; renamed exact binary copy is flagged DUPLICATE_SKIPPED."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-03"
    thread_id = "wf-p3a-03"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    orig_bytes = (tmp_path / f"{app_id}_orig_app.pdf").read_bytes()
    # Overwrite original filename -> 409
    overwrite = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("loan_application.pdf", orig_bytes, "application/pdf"))],
        headers=h["lo1"],
    )
    assert overwrite.status_code == 409

    # Exact binary duplicate uploaded under a distinct name
    dup_upload = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("loan_application_copy.pdf", orig_bytes, "application/pdf"))],
        headers=h["lo1"],
    )
    assert dup_upload.status_code == 201, dup_upload.text
    assert dup_upload.json()["files"][0]["duplicate_of"] == "loan_application.pdf"

    reproc = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False, "reason": "Duplicate binary check"},
        headers=h["lo1"],
    )
    assert reproc.status_code == 200, reproc.text

    manifest = {m["filename"]: m for m in list_application_documents(app_id)}
    assert (
        manifest["loan_application_copy.pdf"]["processing_status"]
        == "DUPLICATE_SKIPPED"
    )
    assert manifest["loan_application_copy.pdf"]["incorporated_in_run_id"] is not None


def test_p3a_04_upload_and_reprocess_after_finalized_decision_rejected_409(
    tmp_path: Path,
):
    """4. Uploads and reprocessing fail closed with 409 once finalized (APPROVED/REJECTED)."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-04"
    thread_id = "wf-p3a-04"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    # Return to pending and finalize APPROVE
    ret = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/resume",
        json={
            "action": "RETURN_TO_PENDING",
            "decision_reason": "Ready for final review",
            "confirmed": True,
        },
        headers=h["uw1"],
    )
    assert ret.status_code == 200, ret.text
    fin = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/resume",
        json={
            "action": "APPROVE",
            "decision_reason": "All checks cleared cleanly",
            "confirmed": True,
        },
        headers=h["uw1"],
    )
    assert fin.status_code == 200, fin.text
    assert fin.json()["human_review_status"] == "APPROVED"

    late_pdf = _create_pdf(tmp_path / "late.pdf", ["LATE DOC"])
    up_late = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("late_supp.pdf", late_pdf.read_bytes(), "application/pdf"))],
        headers=h["lo1"],
    )
    assert up_late.status_code == 409

    reproc_late = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["uw1"],
    )
    assert reproc_late.status_code == 409


def test_p3a_05_list_documents_includes_original_and_supplementary_provenance(
    tmp_path: Path,
):
    """5. Document listing returns both original and supplementary metadata & incorporation flags."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-05"
    thread_id = "wf-p3a-05"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    supp = _create_pdf(
        tmp_path / "bank_supp.pdf",
        [
            "BANK ACCOUNT STATEMENT",
            "Account Holder: Aarav Sharma",
            "Closing Balance: INR 350,000",
        ],
    )
    tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            (
                "files",
                ("bank_statement_followup.pdf", supp.read_bytes(), "application/pdf"),
            )
        ],
        headers=h["lo1"],
    )

    before = tc.get(f"/api/v1/applicants/{app_id}/documents", headers=h["lo1"])
    assert before.status_code == 200
    before_map = {d["filename"]: d for d in before.json()}
    assert before_map["loan_application.pdf"]["origin_type"] == "ORIGINAL"
    assert before_map["loan_application.pdf"]["is_incorporated"] is True
    assert before_map["bank_statement_followup.pdf"]["origin_type"] == "SUPPLEMENTARY"
    assert before_map["bank_statement_followup.pdf"]["is_incorporated"] is False
    assert before_map["bank_statement_followup.pdf"]["processing_status"] == "UPLOADED"

    # Reprocess -> now incorporated
    rep = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["lo1"],
    )
    assert rep.status_code == 200, rep.text

    after = tc.get(f"/api/v1/applicants/{app_id}/documents", headers=h["uw1"])
    assert after.status_code == 200
    after_map = {d["filename"]: d for d in after.json()}
    assert after_map["bank_statement_followup.pdf"]["is_incorporated"] is True
    assert after_map["bank_statement_followup.pdf"]["processing_status"] == "PROCESSED"
    assert (
        after_map["bank_statement_followup.pdf"]["incorporated_in_run_id"] is not None
    )
    assert after_map["bank_statement_followup.pdf"]["sha256"]


@requires_tesseract
def test_p3a_06_incremental_ocr_and_extraction_processes_only_new_docs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """6. Incremental processor OCRs/extracts ONLY newly uploaded files without re-extracting originals."""
    pkg_dir = tmp_path / "APP-P3A-06"
    orig_pdf = _create_pdf(
        pkg_dir / "loan_application.pdf",
        [
            "LOAN APPLICATION FORM",
            "Applicant Name: Aarav Sharma",
            "Monthly Income: INR 85,000",
        ],
    )
    proc = DocumentPackageProcessor()
    initial_pkg = proc.process_package("APP-P3A-06", str(pkg_dir))
    existing_state = DocumentProcessingState.from_document_package_result(initial_pkg)
    assert orig_pdf.exists()

    # Add a genuine scanned supplementary salary slip that requires Tesseract OCR
    _create_scanned_salary_pdf(
        pkg_dir / "salary_slip_scanned.pdf", net_salary="85,000.00"
    )

    extracted_paths: List[str] = []
    ocr_paths: List[str] = []
    real_extract = proc.reader.read_pdf
    real_ocr = proc.ocr.ocr_pages

    def _spy_extract(file_path: str, *args: Any, **kwargs: Any):
        extracted_paths.append(os.path.basename(file_path))
        return real_extract(file_path, *args, **kwargs)

    def _spy_ocr(file_path: str, *args: Any, **kwargs: Any):
        ocr_paths.append(os.path.basename(file_path))
        return real_ocr(file_path, *args, **kwargs)

    monkeypatch.setattr(proc.reader, "read_pdf", _spy_extract)
    monkeypatch.setattr(proc.ocr, "ocr_pages", _spy_ocr)

    updated_pkg, telemetry = proc.process_supplementary_package(
        "APP-P3A-06",
        str(pkg_dir),
        existing_state,
        origin_by_filename={
            "loan_application.pdf": "ORIGINAL",
            "salary_slip_scanned.pdf": "SUPPLEMENTARY",
        },
    )
    assert "salary_slip_scanned.pdf" in extracted_paths
    assert "loan_application.pdf" not in extracted_paths
    assert "salary_slip_scanned.pdf" in ocr_paths
    assert "loan_application.pdf" not in ocr_paths
    assert telemetry["newly_processed_files"] == ["salary_slip_scanned.pdf"]
    assert telemetry["reused_files"] == ["loan_application.pdf"]
    assert updated_pkg.ocr_used is True
    assert updated_pkg.ocr_pages >= 1
    found_names = {
        os.path.basename(str(d.file_path or d.document_id))
        for d in updated_pkg.documents_found
    }
    assert {"loan_application.pdf", "salary_slip_scanned.pdf"}.issubset(found_names)


def test_p3a_07_updated_document_package_resolves_missing_and_preserves_originals(
    tmp_path: Path,
):
    """7. Reprocessing supplementary docs resolves missing categories and preserves originals."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-07"
    thread_id = "wf-p3a-07"
    ctx = _bootstrap_escalated_case(
        tc, tmp_path, app_id=app_id, thread_id=thread_id, extra_original_pdf=True
    )
    h = ctx["headers"]

    # Initially salary_slip & bank_statement are missing
    init_missing = set(
        ctx["start"]["state_summary"]["document_package"]["documents_missing"]
    )
    assert "salary_slip" in init_missing
    assert "bank_statement" in init_missing

    slip = _create_pdf(
        tmp_path / "slip.pdf",
        [
            "PAYSLIP FOR THE MONTH OF NOVEMBER 2026",
            "Applicant Name: Aarav Sharma",
            "Employer: Acme FinTech Pvt Ltd",
            "Net Salary Payable: INR 85,000",
        ],
    )
    stmt = _create_pdf(
        tmp_path / "stmt.pdf",
        [
            "BANK ACCOUNT STATEMENT",
            "Account Holder: Aarav Sharma",
            "Account No: XXXX1234",
            "Closing Balance: INR 350,000",
        ],
    )
    up = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("salary_slip_nov.pdf", slip.read_bytes(), "application/pdf")),
            ("files", ("bank_statement_nov.pdf", stmt.read_bytes(), "application/pdf")),
        ],
        headers=h["lo1"],
    )
    assert up.status_code == 201

    rep = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["lo1"],
    )
    assert rep.status_code == 200, rep.text
    pkg_sum = rep.json()["state_summary"]["document_package"]
    found_docs = {d["filename"]: d for d in pkg_sum["documents_found"]}
    assert "loan_application.pdf" in found_docs
    assert "identity_kyc.pdf" in found_docs
    assert "salary_slip_nov.pdf" in found_docs
    assert "bank_statement_nov.pdf" in found_docs
    assert found_docs["loan_application.pdf"]["origin_type"] == "ORIGINAL"
    assert found_docs["salary_slip_nov.pdf"]["origin_type"] == "SUPPLEMENTARY"
    assert "salary_slip" not in pkg_sum["documents_missing"]
    assert "bank_statement" not in pkg_sum["documents_missing"]


def test_p3a_08_workflow_reprocess_and_return_to_pending_incorporate_evidence(
    tmp_path: Path,
):
    """8. RETURN_TO_PENDING automatically triggers supplementary_intake if unincorporated docs exist."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-08"
    thread_id = "wf-p3a-08"
    ctx = _bootstrap_escalated_case(
        tc,
        tmp_path,
        app_id=app_id,
        thread_id=thread_id,
        action="RETURN_FOR_INVESTIGATION",
    )
    h = ctx["headers"]

    stmt = _create_pdf(
        tmp_path / "stmt_08.pdf",
        [
            "BANK ACCOUNT STATEMENT",
            "Account Holder: Aarav Sharma",
            "Closing Balance: INR 350,000",
        ],
    )
    up = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("bank_statement_inv.pdf", stmt.read_bytes(), "application/pdf"))
        ],
        headers=h["lo1"],
    )
    assert up.status_code == 201

    # Return directly via RETURN_TO_PENDING (without explicit /reprocess call)
    ret = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/resume",
        json={
            "action": "RETURN_TO_PENDING",
            "decision_reason": "Investigation statement uploaded",
            "additional_info_response": "Attached bank statement for verification.",
            "confirmed": True,
        },
        headers=h["uw1"],
    )
    assert ret.status_code == 200, ret.text
    rj = ret.json()
    assert rj["human_review_status"] == "PENDING"
    assert any("supplementary_intake" in str(r) for r in rj["routing_decisions"])
    found_names = {
        d["filename"]
        for d in rj["state_summary"]["document_package"]["documents_found"]
    }
    assert "bank_statement_inv.pdf" in found_names


def test_p3a_09_conflicting_supplementary_doc_creates_discrepancy_and_conflict(
    tmp_path: Path,
):
    """9. Conflicting income in supplementary salary slip is caught by verification -> CONFLICT."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-09"
    thread_id = "wf-p3a-09"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    # Declare 85,000 on application, supplementary payslip reports only 32,000!
    bad_slip = _create_pdf(
        tmp_path / "conflict_slip.pdf",
        [
            "PAYSLIP FOR THE MONTH OF NOVEMBER 2026",
            "Employee Name: Aarav Sharma",
            "Employer: Acme FinTech Pvt Ltd",
            "Net Salary Payable: INR 32,000",
        ],
    )
    up = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            (
                "files",
                ("salary_slip_mismatch.pdf", bad_slip.read_bytes(), "application/pdf"),
            )
        ],
        headers=h["lo1"],
    )
    assert up.status_code == 201

    rep = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": True, "reason": "Verify conflicting salary slip"},
        headers=h["uw1"],
    )
    assert rep.status_code == 200, rep.text
    summary = rep.json()["state_summary"]
    assert summary["document_verification_status"] == "CONFLICT"
    assert len(summary["consistency_conflicts"]) >= 1

    # Confirm underlying LoanCaseState verification discrepancies directly
    svc = api_deps.get_workflow_service()
    case_state = svc.get_workflow_state(thread_id=thread_id)
    assert case_state is not None
    assert any(
        d.get("field_id") == "monthly_income"
        for d in case_state.verification.discrepancies
    )


def test_p3a_10_fraud_and_financial_agents_receive_new_supplementary_evidence(
    tmp_path: Path,
):
    """10. Fraud and Financial Analysis agents re-execute with newly extracted supplementary evidence."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-10"
    thread_id = "wf-p3a-10"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    # Before reprocessing, salary_slip and bank_statement were missing -> fraud noted missing_evidence
    svc = api_deps.get_workflow_service()
    before_state = svc.get_workflow_state(thread_id=thread_id)
    assert before_state is not None
    before_missing = set(before_state.documents.documents_missing)
    assert "salary_slip" in before_missing

    # Upload both matching salary slip and bank statement -> both fraud + financial should re-run & update
    slip = _create_pdf(
        tmp_path / "fin_slip.pdf",
        [
            "PAYSLIP FOR NOVEMBER 2026",
            "Employee Name: Aarav Sharma",
            "Employer: Acme FinTech Pvt Ltd",
            "Net Salary Payable: INR 85,000",
        ],
    )
    stmt = _create_pdf(
        tmp_path / "fin_stmt.pdf",
        [
            "BANK ACCOUNT STATEMENT",
            "Account Holder: Aarav Sharma",
            "Closing Balance: INR 350,000",
        ],
    )
    kyc = _create_pdf(
        tmp_path / "fin_kyc.pdf",
        [
            "IDENTITY VERIFICATION RECORD",
            "SIMULATED CITIZEN RECORD",
            "IDENTITY DOCUMENT",
            "SYNTHETIC ID REF: ID-P3A-10",
            "FULL LEGAL NAME: Aarav Sharma",
            "REGISTERED CITY: Bengaluru",
            "VERIFICATION AGENCY: KYC Registry",
        ],
    )
    up_10 = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("salary_slip.pdf", slip.read_bytes(), "application/pdf")),
            ("files", ("bank_statement.pdf", stmt.read_bytes(), "application/pdf")),
            ("files", ("identity_kyc.pdf", kyc.read_bytes(), "application/pdf")),
        ],
        headers=h["lo1"],
    )
    assert up_10.status_code == 201, up_10.text
    rep = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["lo1"],
    )
    assert rep.status_code == 200, rep.text
    after_state = svc.get_workflow_state(thread_id=thread_id)
    assert after_state is not None
    assert after_state.documents.documents_missing == []
    assert after_state.financial_analysis.status.value in ("completed", "partial")
    assert (
        after_state.financial_analysis.calculated_financial_ratios.get("dti_ratio")
        is not None
    )
    assert after_state.decision_reasoning.eligibility_outcome is not None
    assert (
        after_state.financial_analysis.income_details.get("extracted_net_salary")
        == 85000.0
    )
    assert after_state.financial_analysis.income_details.get("bank_balance") == 350000.0
    # Anomaly missing_evidence cleared now that all required docs arrived
    assert after_state.fraud_investigation.anomaly_result is not None
    assert len(after_state.fraud_investigation.anomaly_result.missing_evidence) == 0


def test_p3a_11_human_verification_never_auto_inherited_across_reprocess():
    """11. Earlier human APPROVE / verified_fields never auto-verify new supplementary evidence."""
    t_old = datetime.now(timezone.utc) - timedelta(hours=2)
    t_supp = datetime.now(timezone.utc) - timedelta(minutes=5)

    old_approve = HumanReviewEvent(
        review_id="REV-OLD-001",
        source_run_id="RUN-OLD",
        application_id="APP-P3A-11",
        applicant_id="APP-P3A-11",
        original_ai_recommendation="APPROVE",
        original_pipeline_status="awaiting_human_review",
        action=HumanReviewAction.APPROVE,
        reviewer_id="uw1 (USR-1)",
        reviewer_username="uw1",
        reviewer_role="UNDERWRITER",
        decision_reason="Approved earlier docs cleanly.",
        previous_review_status=ReviewStatus.PENDING,
        new_review_status=ReviewStatus.APPROVED,
        verified_fields=["monthly_income", "bank_balance", "applicant_name"],
        submission_hash="a" * 64,
        review_timestamp=t_old,
    )
    supp_ref = DocumentReferenceSummary(
        document_id="salary_slip_followup.pdf",
        filename="salary_slip_followup.pdf",
        origin_type="SUPPLEMENTARY",
        document_type="salary_slip",
        classification_status="CLASSIFIED",
        classification_confidence=0.95,
        extracted_fields={
            "monthly_income": ExtractedField(
                field_name="monthly_income",
                value=85000.0,
                confidence=0.95,
                source_document="salary_slip_followup.pdf",
                page_number=1,
                extraction_method="digital",
                evidence="Net Salary Payable: INR 85,000",
                validation_status="valid",
            ),
            "applicant_name": ExtractedField(
                field_name="applicant_name",
                value="Aarav Sharma",
                confidence=0.95,
                source_document="salary_slip_followup.pdf",
                page_number=1,
                extraction_method="digital",
                evidence="Employee Name: Aarav Sharma",
                validation_status="valid",
            ),
        },
    )
    from app.schemas import Applicant

    applicant = Applicant.model_validate(_applicant_payload("APP-P3A-11"))
    state = LoanCaseState(
        identity=CaseIdentity(application_id="APP-P3A-11", applicant_id="APP-P3A-11"),
        applicant_profile=applicant,
        documents=DocumentProcessingState(
            document_references=[supp_ref],
            extracted_fields=dict(supp_ref.extracted_fields),
        ),
        verification=VerificationState(verified_fields={"monthly_income": 85000.0}),
        workflow=WorkflowMetadataState(
            human_review_events=[old_approve],
            last_supplementary_reprocess_at=t_supp,
            additional_info_evidence=[
                {
                    "filename": "salary_slip_followup.pdf",
                    "origin_type": "SUPPLEMENTARY",
                    "reprocessed_at": t_supp.isoformat(),
                }
            ],
        ),
    )

    ver_agent = VerificationAgent(enable_llm=False)
    res_state, _ = ver_agent.execute_on_state(state)
    # Pre-supplementary human verification MUST NOT be inherited!
    assert res_state.verification.verified_fields == {}
    assert not any(
        "HUMAN_VERIFIED" in str(entry)
        for entry in res_state.verification.verification_findings
    )
    assert any(
        "CONSISTENT" in str(entry)
        for entry in res_state.verification.verification_findings
    )
    derived = _derive_document_verification_status(res_state)
    assert derived != "HUMAN_VERIFIED"
    assert derived == "CONSISTENT"


def test_p3a_12_audit_events_persist_across_upload_sync_reprocess_and_failure(
    tmp_path: Path,
):
    """12. Audit records persist for upload, workflow sync, processing, extraction_completed, and extraction_failed."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-12"
    thread_id = "wf-p3a-12"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    # Valid supplementary PDF -> extraction_completed
    valid_supp = _create_pdf(
        tmp_path / "valid_stmt.pdf",
        [
            "BANK ACCOUNT STATEMENT",
            "Account Holder: Aarav Sharma",
            "Closing Balance: INR 350,000",
        ],
    )
    tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("valid_stmt.pdf", valid_supp.read_bytes(), "application/pdf"))
        ],
        headers=h["lo1"],
    )
    r1 = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["lo1"],
    )
    assert r1.status_code == 200, r1.text

    audits_ok = {
        k
        for a in get_agent_execution_audit_history(application_id=app_id)
        for k in (a.get("agent_id"), a.get("node_name"))
        if k
    }
    assert "supplementary_document_upload" in audits_ok
    assert "workflow_synchronization" in audits_ok
    assert "supplementary_document_processing" in audits_ok
    assert "extraction_completed" in audits_ok

    # Corrupt / malformed PDF bytes with PDF magic header -> rejected at upload (400),
    # while blank/unreadable supplementary PDF uploaded cleanly still fails extraction & logs extraction_failed
    corrupt_bytes = b"%PDF-1.4\n%corrupt_stream_not_readable\n%%EOF_BROKEN"
    up_bad = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("corrupt_supp.pdf", corrupt_bytes, "application/pdf"))],
        headers=h["lo1"],
    )
    assert up_bad.status_code == 400, up_bad.text

    blank_pdf = _create_pdf(tmp_path / "blank_unreadable_supp.pdf", ["   "])
    up_blank = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("corrupt_supp.pdf", blank_pdf.read_bytes(), "application/pdf"))
        ],
        headers=h["lo1"],
    )
    assert up_blank.status_code == 201, up_blank.text
    r2 = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["lo1"],
    )
    assert r2.status_code == 200, r2.text

    manifest = {m["filename"]: m for m in list_application_documents(app_id)}
    assert manifest["corrupt_supp.pdf"]["processing_status"] == "FAILED"
    assert manifest["corrupt_supp.pdf"]["processing_error"]
    audits_err = {
        k
        for a in get_agent_execution_audit_history(application_id=app_id)
        for k in (a.get("agent_id"), a.get("node_name"))
        if k
    }
    assert "extraction_failed" in audits_err


def test_p3a_13_crash_restart_recovery_after_supplementary_cycle(tmp_path: Path):
    """13. Reinstantiated orchestrator cleanly recovers after interruption during supplementary cycle."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-13"
    thread_id = "wf-p3a-13"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    supp = _create_pdf(
        tmp_path / "rec_slip.pdf",
        [
            "PAYSLIP FOR NOVEMBER 2026",
            "Employee Name: Aarav Sharma",
            "Employer: Acme FinTech Pvt Ltd",
            "Net Salary Payable: INR 85,000",
        ],
    )
    tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("rec_slip.pdf", supp.read_bytes(), "application/pdf"))],
        headers=h["lo1"],
    )
    rep = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["lo1"],
    )
    assert rep.status_code == 200

    # Simulate process restart with a brand new orchestrator bound to the same SQLite DBs
    settings = get_settings()
    pm = ProviderManager(settings=settings, budget_db_path=str(tmp_path / "phase3a.db"))
    fresh_orch = LangGraphUnderwritingOrchestrator(
        settings=settings,
        provider_manager=pm,
        checkpoint_db_path=str(tmp_path / "phase3a_cp.db"),
        state_db_path=str(tmp_path / "phase3a.db"),
        documents_dir=str(tmp_path / "docs"),
        enable_llm=False,
    )
    recovered = fresh_orch.recover(thread_id=thread_id)
    assert recovered["interrupted"] is True
    rec_state = recovered["case_state"]
    rec_names = {
        os.path.basename(str(r.filename or r.document_id))
        for r in rec_state.documents.document_references
    }
    assert "rec_slip.pdf" in rec_names

    # Finalize approval after recovery cleanly
    fin = fresh_orch.resume(
        thread_id=thread_id,
        review_submission={
            "action": "APPROVE",
            "decision_reason": "Approved cleanly after restart recovery",
            "confirmed": True,
        },
        reviewer_user=ctx["users"]["uw1"],
    )
    assert fin["case_state"].workflow.human_review_status == ReviewStatus.APPROVED


def test_p3a_14_document_review_and_results_ui_show_supplementary_and_reprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """14. Document Verification UI renders ORIGINAL & SUPPLEMENTARY docs and triggers reprocessing."""
    from sqlite3 import OperationalError

    from app.orchestration import langgraph_reconciliation

    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-14"
    thread_id = "wf-p3a-14"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    supp = _create_pdf(
        tmp_path / "ui_slip.pdf",
        [
            "PAYSLIP FOR NOVEMBER 2026",
            "Employee Name: Aarav Sharma",
            "Employer: Acme FinTech Pvt Ltd",
            "Net Salary Payable: INR 85,000",
        ],
    )
    up = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("ui_salary_slip.pdf", supp.read_bytes(), "application/pdf"))],
        headers=h["lo1"],
    )
    assert up.status_code == 201

    class _TestClientHttpAdapter:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> "_TestClientHttpAdapter":
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
            resp = tc.request(method, url, **kwargs)
            return httpx.Response(
                status_code=resp.status_code,
                content=resp.content,
                headers=dict(resp.headers),
                request=httpx.Request(method, f"http://testserver{url}"),
            )

    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
    monkeypatch.setattr(ui_api_client, "_CUSTOM_CLIENT_FACTORY", _TestClientHttpAdapter)
    get_settings.cache_clear()

    at = AppTest.from_file(str(PROJECT_ROOT / "app/main.py"), default_timeout=25).run(
        timeout=25
    )
    at.text_input(key="ui_login_username").set_value("p3a_lo1")
    at.text_input(key="ui_login_password").set_value("StrongPassword!1")
    at.button(key="ui_btn_sign_in").click().run(timeout=25)
    assert not at.exception

    at.session_state["selected_applicant_id"] = app_id
    at.session_state["selected_thread_id"] = thread_id
    nav_to(at, "Document Review").run(timeout=25)
    assert not at.exception

    # Warning alert & Reprocess button must be rendered when unincorporated supplementary docs exist
    markdown_text = "\n".join(str(m.value) for m in at.markdown)
    warning_text = "\n".join(str(w.value) for w in at.warning)
    combined_text = f"{warning_text}\n{markdown_text}"
    assert "Unincorporated" in combined_text or "Awaiting Reprocessing" in combined_text
    assert "ui_salary_slip.pdf" in combined_text
    assert "SUPPLEMENTARY" in combined_text
    assert "ORIGINAL" in combined_text

    reproc_btn = next(
        b for b in at.button if "Reprocess Supplementary Documents" in (b.label or "")
    )
    before = list_application_documents(app_id)

    def unavailable(**_kwargs):
        raise OperationalError("Synthetic application database claim unavailable")

    with monkeypatch.context() as failure:
        # Supplementary reprocessing lives in the reconciliation mixin (F-22).
        failure.setattr(
            langgraph_reconciliation, "claim_workflow_thread_for_resume", unavailable
        )
        reproc_btn.click().run(timeout=25)
    assert not at.exception
    alerts = "\n".join(str(item.value) for item in at.markdown)
    assert "Reprocessing Failed" in alerts
    assert "Synthetic application database claim unavailable" not in alerts
    assert list_application_documents(app_id) == before

    reproc_btn = next(b for b in at.button if b.key == reproc_btn.key)
    reproc_btn.click().run(timeout=25)
    assert not at.exception

    after_inv = {
        d["filename"]: d
        for d in tc.get(
            f"/api/v1/applicants/{app_id}/documents", headers=h["lo1"]
        ).json()
    }
    assert after_inv["ui_salary_slip.pdf"]["is_incorporated"] is True
    assert after_inv["ui_salary_slip.pdf"]["processing_status"] == "PROCESSED"
    assert all(b.key != reproc_btn.key for b in at.button)


def test_p3a_15_regression_original_workflow_without_supplementary_unchanged(
    tmp_path: Path,
):
    """15. Standard original-only workflow without supplementary uploads remains unchanged."""
    app = create_app()
    tc = TestClient(app)
    uinfo = _setup_users(tc)
    h = uinfo["headers"]
    app_id = "APP-P3A-15"
    thread_id = "wf-p3a-15"

    res_c = tc.post(
        "/api/v1/applicants", json=_applicant_payload(app_id), headers=h["lo1"]
    )
    assert res_c.status_code == 201, res_c.text
    app_pdf = _create_pdf(
        tmp_path / "orig_15.pdf",
        [
            "LOAN APPLICATION FORM",
            "Applicant Name: Aarav Sharma",
            "Monthly Income: INR 85,000",
        ],
    )
    tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("loan_application.pdf", app_pdf.read_bytes(), "application/pdf"))
        ],
        headers=h["lo1"],
    )
    start = tc.post(
        f"/api/v1/workflows/applications/{app_id}/start",
        json={"thread_id": thread_id, "interrupt_on_review": True},
        headers=h["lo1"],
    )
    assert start.status_code == 201
    sj = start.json()
    assert sj["state_summary"]["unincorporated_supplementary_count"] == 0
    assert sj["state_summary"]["reprocessed_documents_count"] == 0
    assert not any("supplementary_intake" in str(r) for r in sj["routing_decisions"])

    approve = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/resume",
        json={
            "action": "APPROVE",
            "decision_reason": "Clean original application",
            "confirmed": True,
        },
        headers=h["uw1"],
    )
    assert approve.status_code == 200
    assert approve.json()["human_review_status"] == "APPROVED"

    manifest = list_application_documents(app_id)
    assert len(manifest) == 1
    assert manifest[0]["origin_type"] == "ORIGINAL"
    assert manifest[0]["processing_status"] == "PROCESSED"


def test_p3a_16_reprocess_authorization_and_duplicate_selective_preserve(
    tmp_path: Path,
):
    """16. Wrong-owner LO rejected 403 on reprocess; duplicate-only reprocess preserves specialists."""
    app = create_app()
    tc = TestClient(app)
    app_id = "APP-P3A-16"
    thread_id = "wf-p3a-16"
    ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread_id)
    h = ctx["headers"]

    orig_bytes = (tmp_path / f"{app_id}_orig_app.pdf").read_bytes()
    tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("exact_dup_only.pdf", orig_bytes, "application/pdf"))],
        headers=h["lo1"],
    )

    # Wrong Loan Officer cannot reprocess
    deny = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["lo2"],
    )
    assert deny.status_code == 403

    # Authorized LO reprocesses exact duplicate -> selective preserve logged cleanly
    ok = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False},
        headers=h["lo1"],
    )
    assert ok.status_code == 200, ok.text
    routes = [str(r) for r in ok.json()["routing_decisions"]]
    assert any("supplementary_intake" in r for r in routes)
    assert any("selective_preserve" in r for r in routes)


@pytest.mark.parametrize(
    ("initial_profile", "restart_profile", "call_cap"),
    [
        ("gemini_only", "groq_only", 25),
        ("gemini_only", "groq_only", 1),
        ("mixed", None, 25),
        (None, "mixed", 25),
    ],
)
def test_degraded_advice_supplementary_restart_retains_routing_and_budget(
    tmp_path, _isolate_phase3a, initial_profile, restart_profile, call_cap
):
    from decimal import Decimal
    from types import SimpleNamespace

    from app.database.workflow_store import get_latest_case_state_snapshot
    from app.orchestration.service import UnderwritingWorkflowService
    from tests.test_phase2d_langgraph import (
        _make_manager,
        _make_schema_aware_gemini_client,
        _make_schema_aware_groq_client,
        _make_settings,
    )

    settings = _make_settings(
        tmp_path,
        db_name="phase3a.db",
        checkpoint_name="phase3a_cp.db",
        groq_enabled=True,
        max_calls=call_cap,
    ).model_copy(
        update={
            "documents_base_dir": str(_isolate_phase3a["docs_dir"]),
            "llm_provider_profile": initial_profile,
        }
    )
    failed_gemini = _make_schema_aware_gemini_client()
    failed_gemini.models.generate_content.side_effect = None
    failed_gemini.models.generate_content.return_value = SimpleNamespace(
        text="{not valid JSON", usage_metadata=None
    )
    first_groq = _make_schema_aware_groq_client()
    first = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=_make_manager(
            settings, gemini_client=failed_gemini, groq_client=first_groq
        ),
    )
    expected_original = (
        (1, 0) if call_cap == 1 else (2, 4) if initial_profile == "mixed" else (6, 0)
    )
    expected_supplement = (0, 0) if call_cap == 1 else expected_original
    expected_new = (
        (0, 0)
        if call_cap == 1
        else {"groq_only": (0, 6), "mixed": (2, 4), None: (6, 0)}[restart_profile]
    )
    application_id, thread = "APP-P5-CONNECTED", "p5-connected-original"
    start_path = f"/api/v1/workflows/applications/{application_id}/start"
    thread_path = f"/api/v1/workflows/threads/{thread}"
    docs_path = f"/api/v1/applicants/{application_id}/documents"
    first_app = create_app()
    first_app.dependency_overrides[api_deps.get_workflow_service] = lambda: first

    def assert_safe(state):
        assert state.workflow.human_review_required
        assert state.fraud_investigation.proof_of_fraud_claimed is False
        assert state.decision_reasoning.final_loan_execution_authorized is False

    def assert_accounted(ledger, gemini_calls, groq_calls):
        reservations = ledger["reservations"]
        assert ledger["active_calls"] == gemini_calls + groq_calls
        assert ledger["active_calls"] <= call_cap
        assert ledger["reserved_open_usd"] == 0
        assert len({row["idempotency_key"] for row in reservations}) == len(
            reservations
        )
        assert sum(row["provider"] == "gemini" for row in reservations) == gemini_calls
        assert sum(row["provider"] == "groq" for row in reservations) == groq_calls
        assert ledger["committed_total_usd"] == pytest.approx(
            sum(row["settled_cost_usd"] for row in reservations), abs=1e-8
        )
        assert (
            settings.llm_max_estimated_cost_per_case - ledger["committed_total_usd"] > 0
        )

    try:
        with TestClient(first_app) as tc:
            ctx = _bootstrap_escalated_case(
                tc,
                tmp_path,
                app_id=application_id,
                thread_id=thread,
                extra_original_pdf=True,
            )
            assert ctx["start"]["interrupted"]
            h = ctx["headers"]
            before = first.get_workflow_state(thread_id=thread)
            assert_safe(before)
            assert (
                before.workflow.human_review_status.value == "ADDITIONAL_INFO_REQUESTED"
            )
            financial = before.financial_analysis.calculated_financial_ratios
            rate = Decimal("0.105") / 12
            emi = round(Decimal(500_000) * rate / (1 - (1 + rate) ** -36), 2)
            assert before.financial_analysis.emi_obligations[
                "estimated_new_emi"
            ] == float(emi)
            assert financial["dti_ratio"] == float(
                round((emi + 10_000) * 100 / 85_000, 2)
            )
            assert any(
                "specialist_join->credit_risk" in route
                for route in ctx["start"]["routing_decisions"]
            )
            (request,) = before.workflow.human_review_events
            assert request.reviewer_user_id == ctx["users"]["uw1"].user_id
            assert (
                request.additional_info_request
                == "Please upload latest salary slip and bank statement."
            )
            initial_pin = before.workflow.provider_routing
            audits = first.get_execution_history(thread_id=thread)
            assert {
                "financial_analysis",
                "verification",
                "fraud_investigation",
                "credit_risk",
                "underwriting_decision",
            } <= {row["agent_id"] for row in audits}
            first_history = first.get_checkpoint_history(thread_id=thread)
            snapshot = get_latest_case_state_snapshot(application_id=application_id)
            assert snapshot and snapshot.thread_id == thread
            originals = {
                row["filename"]: row["sha256"]
                for row in list_application_documents(application_id)
            }
            assert set(originals) == {"loan_application.pdf", "identity_kyc.pdf"}
            first_ledger = first.get_budget_summary(application_id=application_id)
            first_gemini_calls = failed_gemini.models.generate_content.call_count
            first_groq_calls = first_groq.chat.completions.create.call_count
            assert (first_gemini_calls, first_groq_calls) == expected_original
            assert_accounted(first_ledger, first_gemini_calls, first_groq_calls)
            failed_rows = [
                row
                for row in first_ledger["reservations"]
                if row["provider"] == "gemini"
            ]
            for row in failed_rows:
                assert row["status"] == "FAILED"
                assert row["actual_total_tokens"] is None
                assert row["run_id"] == ctx["start"]["run_id"]
                assert row["cost_basis"] == "WORST_CASE_ESTIMATE"
                assert row["settled_cost_usd"] == row["reserved_cost_usd"] > 0
            assert any(
                row["error_code"] == "STRUCTURED_OUTPUT_VALIDATION_ERROR"
                and row["provider"] == "gemini"
                for row in audits
            )
            statement = _create_pdf(
                tmp_path / "new-statement.pdf",
                [
                    "BANK ACCOUNT STATEMENT",
                    "Account Holder: Aarav Sharma",
                    "Closing Balance: INR 350,000",
                ],
            )
            assert (
                tc.post(
                    docs_path,
                    files=[
                        (
                            "files",
                            (
                                "bank_statement.pdf",
                                statement.read_bytes(),
                                "application/pdf",
                            ),
                        )
                    ],
                    headers=h["lo1"],
                ).status_code
                == 201
            )
    finally:
        first.shutdown()

    changed = settings.model_copy(update={"llm_provider_profile": restart_profile})
    next_gemini = _make_schema_aware_gemini_client()
    next_groq = _make_schema_aware_groq_client()
    restarted = UnderwritingWorkflowService(
        settings=changed,
        provider_manager=_make_manager(
            changed, gemini_client=next_gemini, groq_client=next_groq
        ),
    )
    restarted_app = create_app()
    restarted_app.dependency_overrides[api_deps.get_workflow_service] = (
        lambda: restarted
    )
    try:
        with TestClient(restarted_app) as tc:
            assert restarted.get_workflow_state(thread_id=thread) == before
            assert (
                restarted.get_budget_summary(application_id=application_id)
                == first_ledger
            )
            blocked_start = tc.post(
                start_path, json={"thread_id": "would-duplicate"}, headers=h["lo1"]
            )
            assert blocked_start.status_code == 409
            response = tc.post(
                f"{thread_path}/reprocess",
                json={"return_to_pending": False},
                headers=h["lo1"],
            )
            assert response.status_code == 200, response.text
            after = restarted.get_workflow_state(thread_id=thread)
            assert_safe(after)
            assert after.workflow.provider_routing == initial_pin
            assert (
                after.workflow.human_review_status
                == before.workflow.human_review_status
            )
            assert (
                after.workflow.human_review_events
                == before.workflow.human_review_events
            )
            assert after.financial_analysis.calculated_financial_ratios == financial
            assert {
                ref.filename: ref.content_sha256
                for ref in after.documents.document_references
            }.items() >= originals.items()
            manifest = {
                row["filename"]: row
                for row in list_application_documents(application_id)
            }
            assert manifest["bank_statement.pdf"]["processing_status"] == "PROCESSED"
            assert manifest["bank_statement.pdf"]["origin_type"] == "SUPPLEMENTARY"
            assert {row["checkpoint_id"] for row in first_history} < {
                row["checkpoint_id"]
                for row in restarted.get_checkpoint_history(thread_id=thread)
            }
            after_audits = restarted.get_execution_history(thread_id=thread)
            assert all(row in after_audits for row in audits)
            supplemented = restarted.get_budget_summary(application_id=application_id)
            assert (
                supplemented["reservations"][: len(failed_rows) + first_groq_calls]
                == first_ledger["reservations"]
            )
            supplement_calls = (
                next_gemini.models.generate_content.call_count,
                next_groq.chat.completions.create.call_count,
            )
            assert_accounted(
                supplemented,
                first_gemini_calls + supplement_calls[0],
                first_groq_calls + supplement_calls[1],
            )
            assert supplement_calls == expected_supplement
            if call_cap == 1:
                assert supplemented == first_ledger
                assert any(
                    row["error_code"] == "COST_LIMIT_EXCEEDED"
                    for row in after_audits
                    if row not in audits
                )
            repeated = tc.post(
                f"{thread_path}/reprocess",
                json={"return_to_pending": False},
                headers=h["lo1"],
            )
            assert repeated.status_code == 200, repeated.text
            assert (
                restarted.get_budget_summary(application_id=application_id)
                == supplemented
            )
            assert supplement_calls == (
                next_gemini.models.generate_content.call_count,
                next_groq.chat.completions.create.call_count,
            )
            final = tc.post(
                f"{thread_path}/resume",
                json={
                    "action": "REJECT",
                    "decision_reason": "Synthetic review concluded.",
                    "confirmed": True,
                },
                headers=h["uw1"],
            )
            assert final.status_code == 200, final.text
            new_thread = "p5-connected-subsequent"
            new = tc.post(start_path, json={"thread_id": new_thread}, headers=h["lo1"])
            assert new.status_code == 201, new.text
            new_state = restarted.get_workflow_state(thread_id=new_thread)
            assert_safe(new_state)
            assert (
                new_state.workflow.provider_routing
                == restarted.orchestrator.provider_manager.workflow_routing()
            )
            new_ledger = restarted.get_budget_summary(application_id=application_id)
            assert (
                new_ledger["reservations"][: supplemented["active_calls"]]
                == supplemented["reservations"]
            )
            assert_accounted(
                new_ledger,
                first_gemini_calls + next_gemini.models.generate_content.call_count,
                first_groq_calls + next_groq.chat.completions.create.call_count,
            )
            new_rows = new_ledger["reservations"][supplemented["active_calls"] :]
            assert (
                tuple(
                    sum(row["provider"] == provider for row in new_rows)
                    for provider in ("gemini", "groq")
                )
                == expected_new
            )
            assert all(
                row["status"] == "SETTLED" and row["run_id"] == new.json()["run_id"]
                for row in new_rows
            )
            assert call_cap - new_ledger["active_calls"] == (
                call_cap - sum(expected_original + expected_supplement + expected_new)
            )
            assert new.json()["interrupted"]
    finally:
        restarted.shutdown()


@pytest.mark.parametrize("shared", ["application", "thread"])
def test_concurrent_workflow_start_admits_one_populated_case(
    shared, tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.api import workflow_coordinator

    app_id = "APP-P5-START-FIRST"
    other_app_id = "APP-P5-START-SECOND"
    thread_id = "p5-concurrent-start-first"
    gate = Barrier(2)
    resolve = workflow_coordinator._resolve_safe_document_package_dir

    def wait_for_both_requests(application_id):
        directory = resolve(application_id)
        gate.wait(timeout=15)
        return directory

    monkeypatch.setattr(
        workflow_coordinator,
        "_resolve_safe_document_package_dir",
        wait_for_both_requests,
    )
    with TestClient(create_app()) as tc:
        h = _setup_users(tc)["headers"]
        for assigned_id, officer in [(app_id, "lo1"), (other_app_id, "lo2")]:
            assert (
                tc.post(
                    "/api/v1/applicants",
                    json=_applicant_payload(assigned_id),
                    headers=h[officer],
                ).status_code
                == 201
            )
            pdf = _create_pdf(
                tmp_path / f"{assigned_id}.pdf",
                [
                    "LOAN APPLICATION FORM",
                    f"Applicant ID: {assigned_id}",
                    "Applicant Name: Aarav Sharma",
                    "Monthly Income: INR 85,000",
                ],
            )
            assert (
                tc.post(
                    f"/api/v1/applicants/{assigned_id}/documents",
                    files=[
                        (
                            "files",
                            (
                                "loan_application.pdf",
                                pdf.read_bytes(),
                                "application/pdf",
                            ),
                        )
                    ],
                    headers=h[officer],
                ).status_code
                == 201
            )

        def start(assigned_id, thread, officer):
            return tc.post(
                f"/api/v1/workflows/applications/{assigned_id}/start",
                json={"thread_id": thread},
                headers=h[officer],
            )

        assert start(other_app_id, "unauthorized", "lo1").status_code == 403
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(start, app_id, thread_id, "lo1")
            second = pool.submit(
                start,
                app_id if shared == "application" else other_app_id,
                "p5-concurrent-start-second" if shared == "application" else thread_id,
                "lo1" if shared == "application" else "lo2",
            )
            responses = [first.result(timeout=30), second.result(timeout=30)]
        assert sorted(r.status_code for r in responses) == [201, 409]
        winner = next(r.json() for r in responses if r.status_code == 201)
        assert winner["interrupted"]
        service = api_deps.get_workflow_service()
        records = service.list_threads(limit=10)
        assert [(row["thread_id"], row["application_id"]) for row in records] == [
            (winner["thread_id"], winner["application_id"])
        ]
        case = service.get_workflow_state(thread_id=winner["thread_id"])
        assert case.identity.application_id == winner["application_id"]
        assert case.decision_reasoning.final_loan_execution_authorized is False
        assert case.fraud_investigation.proof_of_fraud_claimed is False


def test_checkpoint_write_failure_during_supplementary_intake_recovers(
    tmp_path, monkeypatch
):
    from hashlib import sha256
    from sqlite3 import OperationalError
    from threading import Event

    from langgraph.checkpoint.sqlite import SqliteSaver

    # Manifest sync lives in the document-intake mixin (F-22).
    from app.orchestration import langgraph_intake

    application_id, thread = "APP-P5-SUPP-RECOVERY", "p5-supp-recovery"
    thread_path = f"/api/v1/workflows/threads/{thread}"
    filename = "bank_statement.pdf"
    with TestClient(create_app()) as tc:
        ctx = _bootstrap_escalated_case(
            tc, tmp_path, app_id=application_id, thread_id=thread
        )
        h = ctx["headers"]
        service = api_deps.get_workflow_service()
        before = service.get_workflow_state(thread_id=thread)
        original_manifest = list_application_documents(application_id)
        pdf = _create_pdf(
            tmp_path / filename,
            [
                "BANK ACCOUNT STATEMENT",
                "Account Holder: Aarav Sharma",
                "Closing Balance: INR 350,000",
            ],
        ).read_bytes()
        assert (
            tc.post(
                f"/api/v1/applicants/{application_id}/documents",
                files=[("files", (filename, pdf, "application/pdf"))],
                headers=h["lo1"],
            ).status_code
            == 201
        )

        manifest_updated, failed_checkpoint = Event(), Event()
        original_sync = langgraph_intake.mark_application_documents_processed
        original_put = SqliteSaver.put

        def mark_then_interrupt(app_id, updates, **kwargs):
            result = original_sync(app_id, updates, **kwargs)
            if any(row["filename"] == filename for row in updates):
                manifest_updated.set()
            return result

        def fail_put_once(self, *args, **kwargs):
            if manifest_updated.is_set() and not failed_checkpoint.is_set():
                failed_checkpoint.set()
                raise OperationalError(
                    "Synthetic supplementary checkpoint write outage"
                )
            return original_put(self, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(
                langgraph_intake,
                "mark_application_documents_processed",
                mark_then_interrupt,
            )
            patch.setattr(SqliteSaver, "put", fail_put_once)
            failed = tc.post(
                f"{thread_path}/reprocess",
                json={"return_to_pending": False},
                headers=h["lo1"],
            )
        assert failed_checkpoint.is_set()
        assert failed.status_code == 500, failed.text
        assert "checkpoint write outage" not in failed.text
        assert (
            service.get_workflow_state(
                thread_id=thread
            ).decision_reasoning.final_loan_execution_authorized
            is False
        )

    with TestClient(create_app()) as tc:
        assert tc.post(f"{thread_path}/recover", headers=h["lo2"]).status_code == 403
        recovered = tc.post(f"{thread_path}/recover", headers=h["uw1"])
        assert recovered.status_code == 200, recovered.text
        service = api_deps.get_workflow_service()
        after = service.get_workflow_state(thread_id=thread)
        assert recovered.json()["interrupted"]
        assert before.workflow.human_review_events == after.workflow.human_review_events
        assert before.financial_analysis.calculated_financial_ratios == (
            after.financial_analysis.calculated_financial_ratios
        )
        assert after.fraud_investigation.proof_of_fraud_claimed is False
        assert after.decision_reasoning.final_loan_execution_authorized is False
        refs = {
            ref.filename: ref.content_sha256
            for ref in after.documents.document_references
        }
        assert refs == {row["filename"]: row["sha256"] for row in original_manifest} | {
            filename: sha256(pdf).hexdigest()
        }
        manifest = {
            row["filename"]: row for row in list_application_documents(application_id)
        }
        assert manifest[filename]["processing_status"] == "PROCESSED"
        assert manifest[filename]["sha256"] == refs[filename]
        assert (
            service.get_budget_summary(application_id=application_id)["reservations"]
            == []
        )
        assert (
            len(
                [
                    row
                    for row in service.get_execution_history(thread_id=thread)
                    if row["agent_id"] == "supplementary_document_processing"
                ]
            )
            == 1
        )


@pytest.mark.parametrize(
    "condition", ["severe_blur", "cropped_amount", "sparse_rotated"]
)
@requires_tesseract
def test_difficult_supplementary_raster_preserves_financial_authority(
    condition, tmp_path, monkeypatch
):
    from decimal import Decimal
    from hashlib import sha256

    from PIL import ImageFilter

    from app.document_processing.ocr import OCRProcessor

    application_id, thread = "APP-P5-RASTER", "p5-difficult-raster"
    filename = "salary_slip.pdf"
    image = Image.new("L", (900, 210), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=36)
    prefix = "NET SALARY PAYABLE: INR "
    draw.text((30, 70), prefix + "72,000.00", fill=0, font=font)
    if condition == "cropped_amount":
        cut = round(30 + draw.textlength(prefix + "72,00", font=font))
        image = image.crop((0, 0, cut, image.height))
    elif condition == "severe_blur":
        image = image.filter(ImageFilter.GaussianBlur(11))
    else:
        image = image.rotate(90, expand=True, fillcolor=255)

    with io.BytesIO() as encoded, pymupdf.open() as doc:
        image.save(encoded, format="PNG")
        doc.new_page().insert_text(
            (50, 50),
            "PAYSLIP FOR THE MONTH OF NOVEMBER 2026\nEmployer: Acme FinTech Pvt Ltd"
            "\nEmployee Name: Aarav Sharma\nEmployee reference: SYN-73",
        )
        page = doc.new_page(width=image.width, height=image.height)
        page.insert_image(page.rect, stream=encoded.getvalue())
        contents = doc.tobytes()
    image.close()

    ocr_results = []
    original_ocr = OCRProcessor.ocr_pages

    def observe_ocr(self, path, **kwargs):
        results = original_ocr(self, path, **kwargs)
        if Path(path).name == filename:
            ocr_results.extend(results)
        return results

    monkeypatch.setattr(OCRProcessor, "ocr_pages", observe_ocr)
    with TestClient(create_app()) as tc:
        ctx = _bootstrap_escalated_case(
            tc, tmp_path, app_id=application_id, thread_id=thread
        )
        h = ctx["headers"]
        service = api_deps.get_workflow_service()
        before = service.get_workflow_state(thread_id=thread)
        assert (
            tc.post(
                f"/api/v1/applicants/{application_id}/documents",
                files=[("files", (filename, contents, "application/pdf"))],
                headers=h["lo1"],
            ).status_code
            == 201
        )
        response = tc.post(
            f"/api/v1/workflows/threads/{thread}/reprocess",
            json={"return_to_pending": False},
            headers=h["lo1"],
        )
        assert response.status_code == 200, response.text
        after = service.get_workflow_state(thread_id=thread)
        assert response.json()["interrupted"] and after.workflow.human_review_required
        assert after.fraud_investigation.proof_of_fraud_claimed is False
        assert after.decision_reasoning.final_loan_execution_authorized is False
        assert after.verification.verified_fields == {}
        assert (
            before.financial_analysis.calculated_financial_ratios
            == after.financial_analysis.calculated_financial_ratios
        )
        refs = {
            ref.filename: ref.content_sha256
            for ref in after.documents.document_references
        }
        assert refs[filename] == sha256(contents).hexdigest()
        assert (
            refs.items()
            >= {
                ref.filename: ref.content_sha256
                for ref in before.documents.document_references
            }.items()
        )
        assert ocr_results and all(result.page_number == 2 for result in ocr_results)
        assert all(result.success for result in ocr_results)
        observed = [result.text.strip() for result in ocr_results]
        print(f"Synthetic OCR {condition}: {observed!r}")
        stressed = after.financial_analysis.affordability_results[
            "stressed_income_scenario"
        ]
        if stressed["extracted_net_salary"] is None:
            assert stressed["stressed_dti_ratio"] is None
            assert after.decision_reasoning.human_review_required
        else:
            assert condition != "cropped_amount", observed
            assert stressed["extracted_net_salary"] == 72_000, observed
            obligations = Decimal(
                str(
                    after.financial_analysis.emi_obligations[
                        "total_monthly_obligations"
                    ]
                )
            )
            assert stressed["stressed_dti_ratio"] == float(
                round(obligations * 100 / 72_000, 2)
            )


@pytest.mark.parametrize("first_amount", ["85,000.00", "60,000.00"])
@requires_tesseract
def test_conflicting_scanned_salary_survives_upload_order_and_repeat(
    first_amount, tmp_path
):
    from hashlib import sha256

    application_id, thread = "APP-P5-OCR-ORDER", "p5-ocr-order"
    other_amount = "60,000.00" if first_amount == "85,000.00" else "85,000.00"
    with TestClient(create_app()) as tc:
        ctx = _bootstrap_escalated_case(
            tc, tmp_path, app_id=application_id, thread_id=thread
        )
        headers = ctx["headers"]["lo1"]
        service = api_deps.get_workflow_service()
        before = service.get_workflow_state(thread_id=thread)
        original_hashes = {
            ref.filename: ref.content_sha256
            for ref in before.documents.document_references
        }
        files = []
        for number, amount in enumerate((first_amount, other_amount), start=1):
            filename = f"salary_slip_{number}.pdf"
            content = _create_scanned_salary_pdf(
                tmp_path / filename, net_salary=amount
            ).read_bytes()
            files.append((filename, content))
        files.append(("repeat_payroll.pdf", files[0][1]))

        for number, (filename, content) in enumerate(files, start=1):
            uploaded = tc.post(
                f"/api/v1/applicants/{application_id}/documents",
                files=[("files", (filename, content, "application/pdf"))],
                headers=headers,
            )
            assert uploaded.status_code == 201, uploaded.text
            result = tc.post(
                f"/api/v1/workflows/threads/{thread}/reprocess",
                json={"return_to_pending": False},
                headers=headers,
            )
            assert result.status_code == 200, result.text
            state = service.get_workflow_state(thread_id=thread)
            scenario = state.financial_analysis.affordability_results[
                "stressed_income_scenario"
            ]
            if number == 1:
                assert scenario["extracted_net_salary"] == float(
                    first_amount.replace(",", "")
                )
            else:
                assert scenario["status"] == "AMBIGUOUS_CONFLICTING_EXTRACTED_INCOME"
                assert scenario["extracted_net_salary"] is None
                assert scenario["stressed_dti_ratio"] is None
                assert set(scenario["source_documents"]) == {
                    "salary_slip_1.pdf",
                    "salary_slip_2.pdf",
                }
                assert any(
                    item.get("field_id") == "monthly_income"
                    for item in state.verification.discrepancies
                )
            assert (
                state.financial_analysis.calculated_financial_ratios
                == before.financial_analysis.calculated_financial_ratios
            )
            assert (
                state.workflow.human_review_events
                == before.workflow.human_review_events
            )
            assert result.json()["interrupted"] and state.workflow.human_review_required
            assert state.fraud_investigation.proof_of_fraud_claimed is False
            assert state.decision_reasoning.final_loan_execution_authorized is False
        manifest = {
            row["filename"]: row for row in list_application_documents(application_id)
        }
        assert manifest[files[-1][0]]["processing_status"] == "DUPLICATE_SKIPPED"
        assert {
            name: row["sha256"] for name, row in manifest.items()
        } == original_hashes | {
            name: sha256(content).hexdigest() for name, content in files
        }


def test_populated_profile_cannot_change_while_workflow_starts(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from app.orchestration.service import UnderwritingWorkflowService

    application_id = "APP-P5-PROFILE-START"
    other_id = "APP-P5-PROFILE-AWAY"
    thread = "p5-profile-start"
    start_path = f"/api/v1/workflows/applications/{application_id}/start"
    profile_path = f"/api/v1/applicants/{application_id}"
    starting, proceed = Event(), Event()
    original = UnderwritingWorkflowService.start_workflow

    def pause_before_first_checkpoint(self, **kwargs):
        starting.set()
        assert proceed.wait(timeout=15)
        return original(self, **kwargs)

    monkeypatch.setattr(
        UnderwritingWorkflowService, "start_workflow", pause_before_first_checkpoint
    )
    with TestClient(create_app()) as tc:
        h = _setup_users(tc)["headers"]
        for app_id, officer in [(application_id, "lo1"), (other_id, "lo2")]:
            assert (
                tc.post(
                    "/api/v1/applicants",
                    json=_applicant_payload(app_id),
                    headers=h[officer],
                ).status_code
                == 201
            )

        with ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(
                tc.post, start_path, json={"thread_id": thread}, headers=h["lo1"]
            )
            try:
                assert starting.wait(timeout=15)
                own = tc.patch(
                    profile_path, json={"monthly_income": 83_000}, headers=h["lo1"]
                )
                other = tc.patch(
                    profile_path, json={"monthly_income": 81_000}, headers=h["lo2"]
                )
                unrelated = tc.patch(
                    f"/api/v1/applicants/{other_id}",
                    json={"monthly_income": 80_000},
                    headers=h["lo2"],
                )
            finally:
                proceed.set()
            assert request.result(timeout=30).status_code == 201

        assert (own.status_code, other.status_code, unrelated.status_code) == (
            409,
            403,
            200,
        )
        assert (
            tc.patch(
                profile_path, json={"monthly_income": 82_000}, headers=h["lo1"]
            ).status_code
            == 409
        )
        persisted = tc.get(profile_path, headers=h["lo1"])
        assert persisted.status_code == 200
        state = api_deps.get_workflow_service().get_workflow_state(thread_id=thread)
        assert (
            persisted.json()["monthly_income"]
            == state.applicant_profile.monthly_income
            == 85_000
        )
        assert (
            state.financial_analysis.affordability_results["monthly_income"] == 85_000
        )


@pytest.mark.parametrize("failure_point", ["verification_node", "checkpoint_write"])
def test_review_approval_survives_post_verification_failure(
    failure_point, tmp_path, monkeypatch
):
    from sqlite3 import OperationalError
    from threading import Event

    from langgraph.checkpoint.sqlite import SqliteSaver

    from app.database.reviews import get_review_history_for_run

    original_node = LangGraphUnderwritingOrchestrator._node_post_review_verification
    original_put = SqliteSaver.put
    at_post_verify, injected = Event(), Event()

    def verification(self, state):
        at_post_verify.set()
        if not injected.is_set() and failure_point == "verification_node":
            injected.set()
            raise OperationalError("Synthetic post-verification outage")
        return original_node(self, state)

    def checkpoint(self, *args, **kwargs):
        if (
            at_post_verify.is_set()
            and not injected.is_set()
            and failure_point == "checkpoint_write"
        ):
            injected.set()
            raise OperationalError("Synthetic post-verification checkpoint outage")
        return original_put(self, *args, **kwargs)

    monkeypatch.setattr(
        LangGraphUnderwritingOrchestrator,
        "_node_post_review_verification",
        verification,
    )
    monkeypatch.setattr(SqliteSaver, "put", checkpoint)
    application_id, thread = "APP-P5-POST-APPROVAL", "p5-post-approval"
    thread_path = f"/api/v1/workflows/threads/{thread}"
    approve = {
        "action": "APPROVE",
        "confirmed": True,
        "decision_reason": "Independent synthetic review complete.",
    }
    with TestClient(create_app()) as tc:
        ctx = _bootstrap_escalated_case(
            tc, tmp_path, app_id=application_id, thread_id=thread
        )
        h = ctx["headers"]
        assert (
            tc.post(
                f"{thread_path}/resume",
                json={
                    "action": "RETURN_TO_PENDING",
                    "confirmed": True,
                    "decision_reason": "Synthetic follow-up concluded.",
                },
                headers=h["uw1"],
            ).status_code
            == 200
        )
        before = api_deps.get_workflow_service().get_workflow_state(thread_id=thread)
        manifest = list_application_documents(application_id)
        assert (
            tc.post(f"{thread_path}/resume", json=approve, headers=h["lo1"]).status_code
            == 403
        )
        failed = tc.post(f"{thread_path}/resume", json=approve, headers=h["uw1"])
        assert injected.is_set()
        assert failed.status_code in (500, 503), failed.text
        assert "Synthetic post-verification" not in failed.text

    with TestClient(create_app()) as tc:
        recovered = tc.post(f"{thread_path}/recover", headers=h["uw1"])
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["human_review_status"] == "APPROVED"
        assert not recovered.json()["interrupted"]
        svc = api_deps.get_workflow_service()
        recovered_case = svc.get_workflow_state(thread_id=thread)
        assert recovered_case.workflow.workflow_status.value == "human_reviewed"
        assert (
            recovered_case.workflow.human_review_events[:-1]
            == before.workflow.human_review_events
        )
        applied = recovered_case.workflow.human_review_events[-1]
        assert applied.action.value == "APPROVE"
        assert applied.reviewer_user_id == ctx["users"]["uw1"].user_id
        assert (
            recovered_case.documents.document_references
            == before.documents.document_references
        )
        assert recovered_case.financial_analysis == before.financial_analysis
        assert (
            recovered_case.decision_reasoning.final_loan_execution_authorized is False
        )
        assert recovered_case.fraud_investigation.proof_of_fraud_claimed is False
        assert list_application_documents(application_id) == manifest
        assert (
            len(
                [
                    row
                    for row in svc.get_execution_history(thread_id=thread)
                    if row["node_name"] == "post_review_verification"
                ]
            )
            == 1
        )
        run_id = recovered.json()["run_id"]
        reviews = get_review_history_for_run(run_id)
        assert sum(row["action"] == "APPROVE" for row in reviews) == 1
        assert tc.post(f"{thread_path}/recover", headers=h["uw1"]).status_code == 409
        assert (
            tc.post(f"{thread_path}/resume", json=approve, headers=h["uw1"]).status_code
            == 409
        )
        assert svc.get_workflow_state(thread_id=thread) == recovered_case
        assert get_review_history_for_run(run_id) == reviews


def test_recovery_does_not_overlap_inflight_post_approval_verification(
    tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started, proceed = Event(), Event()
    original = LangGraphUnderwritingOrchestrator._node_post_review_verification

    def pause(self, state):
        if not started.is_set():
            started.set()
            assert proceed.wait(timeout=15)
        return original(self, state)

    monkeypatch.setattr(
        LangGraphUnderwritingOrchestrator, "_node_post_review_verification", pause
    )
    app_id, thread = "APP-P5-POST-APPROVAL-RACE", "p5-post-approval-race"
    url = f"/api/v1/workflows/threads/{thread}"
    with TestClient(create_app()) as tc:
        ctx = _bootstrap_escalated_case(tc, tmp_path, app_id=app_id, thread_id=thread)
        h = ctx["headers"]
        assert (
            tc.post(
                f"{url}/resume",
                json={
                    "action": "RETURN_TO_PENDING",
                    "confirmed": True,
                    "decision_reason": "Synthetic follow-up concluded.",
                },
                headers=h["uw1"],
            ).status_code
            == 200
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            approved = pool.submit(
                tc.post,
                f"{url}/resume",
                json={
                    "action": "APPROVE",
                    "confirmed": True,
                    "decision_reason": "Independent synthetic review complete.",
                },
                headers=h["uw1"],
            )
            try:
                assert started.wait(timeout=15)
                recover = tc.post(f"{url}/recover", headers=h["sup1"])
            finally:
                proceed.set()
            result = approved.result(timeout=30)
        assert recover.status_code == 409, recover.text
        assert (
            result.status_code == 200
            and result.json()["human_review_status"] == "APPROVED"
        )
        svc = api_deps.get_workflow_service()
        assert (
            sum(
                row["node_name"] == "post_review_verification"
                for row in svc.get_execution_history(thread_id=thread)
            )
            == 1
        )
        assert (
            sum(
                event.action.value == "APPROVE"
                for event in svc.get_workflow_state(
                    thread_id=thread
                ).workflow.human_review_events
            )
            == 1
        )


def _return_to_pending_service(workspace, *, restarted):
    from types import SimpleNamespace

    from app.orchestration.service import UnderwritingWorkflowService
    from tests.test_phase2d_langgraph import (
        _make_manager,
        _make_schema_aware_gemini_client,
        _make_schema_aware_groq_client,
        _make_settings,
    )

    settings = _make_settings(
        workspace,
        db_name="phase3a.db",
        checkpoint_name="phase3a_cp.db",
        groq_enabled=True,
        max_calls=25,
    ).model_copy(
        update={
            "documents_base_dir": str(workspace / "docs"),
            "llm_provider_profile": "gemini_only" if restarted else "mixed",
            "groq_enabled": not restarted,
        }
    )
    gemini, groq = _make_schema_aware_gemini_client(), _make_schema_aware_groq_client()
    if restarted:

        def forbidden(**_kwargs):
            (workspace / "resumed-provider-requests").touch()
            raise AssertionError("An unavailable mixed plan must not dispatch")

        gemini.models.generate_content.side_effect = forbidden
        groq.chat.completions.create.side_effect = forbidden
    else:
        gemini.models.generate_content.side_effect = None
        gemini.models.generate_content.return_value = SimpleNamespace(
            text="{invalid structured advice", usage_metadata=None
        )
    manager = _make_manager(settings, gemini_client=gemini, groq_client=groq)
    app = create_app()
    service = UnderwritingWorkflowService(settings=settings, provider_manager=manager)
    app.dependency_overrides[api_deps.get_workflow_service] = lambda: service
    return app, service


def _run_interrupted_return_to_pending(workspace, thread, boundary):
    from langgraph.checkpoint.sqlite import SqliteSaver

    from app.api import workflow_coordinator
    from app.orchestration import langgraph_workflow

    def terminate_after(original):
        def stop(*args, **kwargs):
            original(*args, **kwargs)
            os._exit(73)

        return stop

    def stop(*_args, **_kwargs):
        os._exit(73)

    workflow_class = LangGraphUnderwritingOrchestrator
    if boundary == "after_claim":
        langgraph_workflow.claim_workflow_thread_for_resume = terminate_after(
            langgraph_workflow.claim_workflow_thread_for_resume
        )
    elif boundary == "historical_review":
        from langgraph.graph.state import CompiledStateGraph
        from langgraph.types import Command

        invoke = CompiledStateGraph.invoke

        def invoke_without_identity(self, command, *args, **kwargs):
            if isinstance(command, Command) and isinstance(command.resume, dict):
                payload = dict(command.resume)
                payload.pop("_prepared_review_identity", None)
                command = Command(resume=payload)
            return invoke(self, command, *args, **kwargs)

        CompiledStateGraph.invoke = invoke_without_identity
        workflow_class._node_human_review_interrupt = terminate_after(
            workflow_class._node_human_review_interrupt
        )
    elif boundary == "recovery_specialist":
        put_writes = SqliteSaver.put_writes

        def stop_after_verification(self, config, writes, *args, **kwargs):
            result = put_writes(self, config, writes, *args, **kwargs)
            if any(channel == "verification" for channel, _ in writes):
                os._exit(73)
            return result

        SqliteSaver.put_writes = stop_after_verification
    elif boundary == "after_reviewer_writes":
        workflow_class._node_human_review_interrupt = terminate_after(
            workflow_class._node_human_review_interrupt
        )
    elif boundary == "before_intake":
        workflow_class._node_supplementary_intake = stop
    elif boundary == "after_intake":
        workflow_class._node_supplementary_intake = terminate_after(
            workflow_class._node_supplementary_intake
        )
    elif boundary == "checkpoint_write":
        save = SqliteSaver.put
        intake = workflow_class._node_supplementary_intake
        after_intake = False

        def track_intake(self, state):
            nonlocal after_intake
            result = intake(self, state)
            after_intake = True
            return result

        def checkpoint(self, *args, **kwargs):
            if after_intake:
                os._exit(73)
            return save(self, *args, **kwargs)

        workflow_class._node_supplementary_intake = track_intake
        SqliteSaver.put = checkpoint
    elif boundary == "before_review":
        review = workflow_class._node_human_review_interrupt

        def stop_before_review(self, state):
            if state.get("last_review_action") == "RETURN_TO_PENDING":
                os._exit(73)
            return review(self, state)

        workflow_class._node_human_review_interrupt = stop_before_review

    app, service = _return_to_pending_service(workspace, restarted=True)
    if boundary == "verified_evidence":
        agent = service.orchestrator.document_agent
        agent.process_supplementary_package = terminate_after(
            agent.process_supplementary_package
        )
    elif boundary == "before_ack":
        workflow_coordinator._build_execution_response = stop

    with TestClient(app) as tc:
        login = tc.post(
            "/api/v1/auth/login",
            json={
                "username": (
                    "p3a_sup1" if boundary == "recovery_specialist" else "p3a_uw1"
                ),
                "password": "StrongPassword!1",
            },
        )
        assert login.status_code == 200, login.text
        response = tc.post(
            f"/api/v1/workflows/threads/{thread}/{'recover' if boundary == 'recovery_specialist' else 'resume'}",
            json=(
                None
                if boundary == "recovery_specialist"
                else _return_to_pending_submission()
            ),
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
        raise AssertionError((boundary, response.status_code, response.text[:300]))


def _return_to_pending_submission():
    return {
        "action": "RETURN_TO_PENDING",
        "confirmed": True,
        "decision_reason": "Synthetic bank evidence has been submitted.",
        "additional_info_response": "Bank statement submitted for human review.",
    }


@pytest.mark.parametrize(
    "boundary",
    [
        "after_claim",
        "after_reviewer_writes",
        "historical_review",
        "recovery_specialist",
        "before_intake",
        "verified_evidence",
        "after_intake",
        "checkpoint_write",
        "before_review",
        "before_ack",
    ],
)
def test_interrupted_return_to_pending_with_disabled_pin(
    tmp_path, monkeypatch, boundary
):
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from hashlib import sha256
    from threading import Event

    from app.database.reviews import get_review_history_for_run

    app_id, thread = "APP-P5-RETURN-INTERRUPTED", "p5-return-interrupted"
    thread_path = f"/api/v1/workflows/threads/{thread}"
    app, service = _return_to_pending_service(tmp_path, restarted=False)
    try:
        with TestClient(app) as tc:
            ctx = _bootstrap_escalated_case(
                tc, tmp_path, app_id=app_id, thread_id=thread, extra_original_pdf=True
            )
            headers = ctx["headers"]
            prior = service.get_workflow_state(thread_id=thread)
            source_run = prior.workflow.human_review_events[-1].source_run_id
            prior_checkpoints = service.get_checkpoint_history(thread_id=thread)
            prior_rows = service.get_budget_summary(application_id=app_id)[
                "reservations"
            ]
            assert [
                (
                    provider,
                    status,
                    sum(
                        row["provider"] == provider and row["status"] == status
                        for row in prior_rows
                    ),
                )
                for provider, status in [("gemini", "FAILED"), ("groq", "SETTLED")]
            ] == [
                ("gemini", "FAILED", 2),
                ("groq", "SETTLED", 4),
            ]
            assert all(
                row["cost_basis"] == "WORST_CASE_ESTIMATE"
                and row["reserved_cost_usd"] == row["settled_cost_usd"] > 0
                for row in prior_rows
                if row["status"] == "FAILED"
            )
            assert prior.workflow.provider_routing.profile == "mixed"
            pdf = _create_pdf(
                tmp_path / "supplementary.pdf",
                [
                    "BANK ACCOUNT STATEMENT",
                    "Account Holder: Aarav Sharma",
                    "Closing Balance: INR 350,000",
                ],
            ).read_bytes()
            assert (
                tc.post(
                    f"/api/v1/applicants/{app_id}/documents",
                    files=[("files", ("bank_statement.pdf", pdf, "application/pdf"))],
                    headers=headers["lo1"],
                ).status_code
                == 201
            )
            expected_hashes = {
                ref.filename: ref.content_sha256
                for ref in prior.documents.document_references
            } | {"bank_statement.pdf": sha256(pdf).hexdigest()}
    finally:
        service.shutdown()

    def crash_worker(fault):
        process = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from pathlib import Path; from tests.test_phase3a_supplementary_lifecycle import _run_interrupted_return_to_pending; _run_interrupted_return_to_pending(Path(sys.argv[1]), *sys.argv[2:])",
                str(tmp_path),
                thread,
                fault,
            ],
            timeout=30,
            capture_output=True,
            text=True,
        )
        assert process.returncode == 73, (
            process.stdout[-1800:],
            process.stderr[-1800:],
        )

    if boundary == "recovery_specialist":
        crash_worker("before_intake")
    crash_worker(boundary)

    before_recovery_reviews = [
        row
        for row in get_review_history_for_run(source_run)
        if row["action"] == "RETURN_TO_PENDING"
    ]
    if boundary in ("after_reviewer_writes", "historical_review"):
        assert len(before_recovery_reviews) == 1

    entered, proceed = Event(), Event()
    if boundary == "before_intake":
        intake = LangGraphUnderwritingOrchestrator._node_supplementary_intake

        def wait_at_intake(self, state):
            entered.set()
            assert proceed.wait(timeout=15)
            return intake(self, state)

        monkeypatch.setattr(
            LangGraphUnderwritingOrchestrator,
            "_node_supplementary_intake",
            wait_at_intake,
        )

    app, recovered = _return_to_pending_service(tmp_path, restarted=True)
    try:
        with TestClient(app) as tc:
            assert (
                tc.post(f"{thread_path}/recover", headers=headers["lo2"]).status_code
                == 403
            )
            if boundary == "before_intake":
                with ThreadPoolExecutor(max_workers=1) as executor:
                    first = executor.submit(
                        tc.post, f"{thread_path}/recover", headers=headers["sup1"]
                    )
                    try:
                        assert entered.wait(timeout=10)
                        assert (
                            tc.post(
                                f"{thread_path}/recover", headers=headers["uw1"]
                            ).status_code
                            == 409
                        )
                    finally:
                        proceed.set()
                    result = first.result(timeout=20)
            else:
                result = tc.post(f"{thread_path}/recover", headers=headers["sup1"])
            if boundary == "historical_review":
                assert result.status_code == 409, result.text
                assert "authorized inspection" in result.text.lower()
                attempted_replacement = tc.post(
                    f"{thread_path}/resume",
                    json=_return_to_pending_submission()
                    | {
                        "decision_reason": "New submission cannot overwrite historical authorization."
                    },
                    headers=headers["sup1"],
                )
                assert (
                    attempted_replacement.status_code == 409
                ), attempted_replacement.text
                assert "authorized inspection" in attempted_replacement.text.lower()
                assert (
                    recovered.get_budget_summary(application_id=app_id)["reservations"]
                    == prior_rows
                )
                assert not (tmp_path / "resumed-provider-requests").exists()
                assert [
                    row
                    for row in get_review_history_for_run(source_run)
                    if row["action"] == "RETURN_TO_PENDING"
                ] == before_recovery_reviews
                observed = recovered.get_workflow_state(thread_id=thread)
                assert (
                    observed.workflow.human_review_events
                    == prior.workflow.human_review_events
                )
                assert (
                    observed.documents.document_references
                    == prior.documents.document_references
                )
                return
            assert result.status_code == 200, result.text
            if boundary == "after_claim":
                assert (
                    result.json()["human_review_status"] == "ADDITIONAL_INFO_REQUESTED"
                )
                result = tc.post(
                    f"{thread_path}/resume",
                    json=_return_to_pending_submission(),
                    headers=headers["uw1"],
                )
                assert result.status_code == 200, result.text
            assert result.json()["interrupted"]
            assert result.json()["human_review_status"] == "PENDING"
            current = recovered.get_workflow_state(thread_id=thread)
            assert current.workflow.provider_routing == prior.workflow.provider_routing
            assert current.workflow.human_review_required
            assert current.fraud_investigation.proof_of_fraud_claimed is False
            assert current.decision_reasoning.final_loan_execution_authorized is False
            assert (
                current.financial_analysis.calculated_financial_ratios
                == prior.financial_analysis.calculated_financial_ratios
            )
            assert (
                current.workflow.human_review_events[:-1]
                == prior.workflow.human_review_events
            )
            review = current.workflow.human_review_events[-1]
            assert review.action.value == "RETURN_TO_PENDING"
            assert review.reviewer_user_id == ctx["users"]["uw1"].user_id
            if before_recovery_reviews:
                assert [row["review_id"] for row in before_recovery_reviews] == [
                    review.review_id
                ]
            assert [
                row["review_id"]
                for row in get_review_history_for_run(source_run)
                if row["action"] == "RETURN_TO_PENDING"
            ] == [review.review_id]
            assert {
                ref.filename: ref.content_sha256
                for ref in current.documents.document_references
            } == expected_hashes
            manifest = {
                row["filename"]: row for row in list_application_documents(app_id)
            }
            assert manifest["bank_statement.pdf"]["processing_status"] == "PROCESSED"
            assert {
                name: row["sha256"] for name, row in manifest.items()
            } == expected_hashes
            assert {row["checkpoint_id"] for row in prior_checkpoints} < {
                row["checkpoint_id"]
                for row in recovered.get_checkpoint_history(thread_id=thread)
            }
            history = recovered.get_execution_history(thread_id=thread)
            assert (
                sum(
                    row["routing_decision"] == "human_review:RETURN_TO_PENDING->PENDING"
                    for row in history
                )
                == 1
            )
            assert (
                sum(
                    row["agent_id"] == "supplementary_document_processing"
                    for row in history
                )
                == 1
            )
            assert (
                sum(row["agent_id"] == "extraction_completed" for row in history) == 1
            )
            assert (
                sum(
                    row["node_name"] == "verification"
                    and row["run_id"] == result.json()["run_id"]
                    for row in history
                )
                == 1
            )
            assert any(
                row["error_code"] == "PROVIDER_DISABLED"
                and row["provider_audit"]["route"]["provider"] == "groq"
                for row in history
            )
            ledger = recovered.get_budget_summary(application_id=app_id)
            assert ledger["reservations"] == prior_rows
            assert ledger["active_calls"] == 6 and ledger["reserved_open_usd"] == 0
            assert not (tmp_path / "resumed-provider-requests").exists()
            checkpoints = recovered.get_checkpoint_history(thread_id=thread)
            assert (
                tc.post(f"{thread_path}/recover", headers=headers["sup1"]).status_code
                == 200
            )
            assert recovered.get_checkpoint_history(thread_id=thread) == checkpoints
            assert recovered.get_execution_history(thread_id=thread) == history
            assert recovered.get_budget_summary(application_id=app_id) == ledger
            assert not (tmp_path / "resumed-provider-requests").exists()
    finally:
        recovered.shutdown()


@pytest.mark.parametrize(
    ("mode", "expected_error", "budget_label"),
    [
        ("mixed_cap", "COST_LIMIT_EXCEEDED", "CALL_LIMIT_REACHED"),
        ("validation", "STRUCTURED_OUTPUT_VALIDATION_ERROR", "WITHIN_BUDGET"),
        ("timeout", "TIMEOUT", "WITHIN_BUDGET"),
        ("disabled", "PROVIDER_DISABLED", "NO_ACTIVITY"),
        ("missing_key", "MISSING_API_KEY", "NO_ACTIVITY"),
    ],
)
def test_connected_results_distinguish_provider_and_budget_outcomes(
    tmp_path, monkeypatch, mode, expected_error, budget_label
):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from app.llm import ProviderManager
    from app.orchestration.service import UnderwritingWorkflowService
    from tests.test_phase2d_langgraph import (
        _make_manager,
        _make_schema_aware_gemini_client,
        _make_schema_aware_groq_client,
        _make_settings,
    )

    mixed = mode == "mixed_cap"
    settings = _make_settings(
        tmp_path,
        db_name="phase3a.db",
        checkpoint_name="phase3a_cp.db",
        groq_enabled=mixed,
        max_calls=5 if mixed else 25,
    ).model_copy(
        update={
            "documents_base_dir": str(tmp_path / "docs"),
            "llm_provider_profile": "mixed" if mixed else "gemini_only",
        }
    )
    if mode == "disabled":
        settings = settings.model_copy(update={"gemini_enabled": False})
    elif mode == "missing_key":
        settings = settings.model_copy(update={"gemini_api_key": None})
    gemini, groq = _make_schema_aware_gemini_client(), _make_schema_aware_groq_client()
    if mode == "validation":
        gemini.models.generate_content.side_effect = None
        gemini.models.generate_content.return_value = SimpleNamespace(
            text="{synthetic invalid JSON", usage_metadata=None
        )
    elif mode == "timeout":
        gemini.models.generate_content.side_effect = TimeoutError("Synthetic timeout")

    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=(
            ProviderManager(settings=settings)
            if mode == "missing_key"
            else _make_manager(settings, gemini_client=gemini, groq_client=groq)
        ),
    )
    application_id, thread = "APP-P5-PROVIDER-UI", "p5-provider-ui"
    app = create_app()
    app.dependency_overrides[api_deps.get_workflow_service] = lambda: service
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
    get_settings.cache_clear()
    try:
        with TestClient(app) as tc:
            ctx = _bootstrap_escalated_case(
                tc, tmp_path, app_id=application_id, thread_id=thread
            )
            ledger = service.get_budget_summary(application_id=application_id)
            initial_calls = (
                gemini.models.generate_content.call_count,
                groq.chat.completions.create.call_count,
            )
            assert (
                tc.post(
                    f"/api/v1/workflows/threads/{thread}/recover",
                    headers=ctx["headers"]["sup1"],
                ).status_code
                == 200
            )
            audits = service.get_execution_history(thread_id=thread)
            assert any(row["error_code"] == expected_error for row in audits)
            monkeypatch.setattr(
                ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_: nullcontext(tc)
            )
            at = AppTest.from_file(str(PROJECT_ROOT / "app/main.py")).run(timeout=20)
            at.text_input(key="ui_login_username").set_value("p3a_uw1")
            at.text_input(key="ui_login_password").set_value("StrongPassword!1")
            at.button(key="ui_btn_sign_in").click().run(timeout=20)
            at.session_state["selected_applicant_id"] = application_id
            at.session_state["selected_thread_id"] = thread
            nav_to(at, "Underwriting Results").run(timeout=20)
            assert not at.exception
            text = "\n".join(str(item.value) for item in [*at.markdown, *at.caption])
            assert budget_label in text
            assert expected_error in text
            assert "Provider-reported tokens" in text
            assert "Open estimate (USD)" in text
            assert "Settled estimate (USD)" in text
            assert "Committed estimate (USD)" in text
            if mode in ("validation", "timeout"):
                assert "some usage unknown" in text
            assert "Synthetic invalid JSON" not in text
            assert "Human Sign-Off Required" in text
            if mixed:
                assert "Structured output validated" in text
                assert "groq / openai/gpt-oss-20b" in text
            else:
                assert (
                    "No LLM advisory narratives were generated for this thread." in text
                )
            at.button(key=f"results_refresh_wf_{application_id}_{thread}").click().run(
                timeout=20
            )
            assert not at.exception
            assert service.get_budget_summary(application_id=application_id) == ledger
            assert (
                gemini.models.generate_content.call_count,
                groq.chat.completions.create.call_count,
            ) == initial_calls
    finally:
        service.shutdown()
