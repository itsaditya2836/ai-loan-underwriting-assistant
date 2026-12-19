"""Phase 3C-B Targeted Security, Reliability & Financial Consistency Remediation tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pymupdf
import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas

from app.agents.financial_agent import (
    FinancialAnalysisAgent,
    FinancialAnalysisPayload,
    FinancialFindingCategory,
)
from app.agents.risk_agent import CreditRiskAgent, RiskAgent
from app.api.dependencies import (
    get_workflow_service,
    reset_auth_service,
    reset_workflow_service,
)
from app.api.main import create_app
from app.api.routes import documents as documents_route
from app.auth.models import Role, UserCreate
from app.database.engine import reset_engine
from app.database.workflow_store import list_application_documents
from app.document_processing.pdf_reader import PDFReader
from app.document_processing.security import (
    sanitize_processing_error,
    validate_pdf_file,
)
from app.ui import api_client as ui_api_client
from config.settings import get_settings
from tests.dossier_fixtures import enroll_fixture_dossiers
from tests.ui_nav import nav_to


@pytest.fixture(autouse=True)
def _isolate_phase3c(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DB, checkpoints, uploaded docs, and singletons per test."""
    db_file = (tmp_path / "phase3c.db").resolve()
    cp_file = (tmp_path / "phase3c_cp.db").resolve()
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
    yield {
        "db_file": db_file,
        "cp_file": cp_file,
        "docs_dir": docs_dir,
        "tmp_path": tmp_path,
    }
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
        "existing_emi": 5000.0,
        "monthly_expenses": 15000.0,
        "loan_amount": 350000.0,
        "loan_tenure": 36,
        "loan_purpose": "home_renovation",
        "credit_score": 760,
        "bank_balance": 240000.0,
        "cibil_history_years": 6.0,
        "past_defaults": 0,
        "co_applicant": False,
        "co_applicant_income": 0.0,
        "city": "Bengaluru",
        "state": "Karnataka",
    }
    base.update(overrides)
    return base


def _seed_users_and_login(tc: TestClient) -> Dict[str, str]:
    from app.api.dependencies import get_auth_service

    auth = get_auth_service()
    specs = [
        ("lo1", "lo1_pass!123", Role.LOAN_OFFICER),
        ("lo2", "lo2_pass!123", Role.LOAN_OFFICER),
        ("uw1", "uw1_pass!123", Role.UNDERWRITER),
        ("sup1", "sup1_pass!123", Role.SUPERVISOR),
        ("admin1", "admin1_pass!123", Role.ADMINISTRATOR),
    ]
    tokens: Dict[str, str] = {}
    for uname, pwd, role in specs:
        existing = auth.get_user_by_username(uname)
        if existing is None:
            auth.create_user(
                UserCreate(
                    username=uname,
                    email=f"{uname}@example.com",
                    full_name=uname.upper(),
                    role=role,
                    password=pwd,
                )
            )
        r = tc.post("/api/v1/auth/login", json={"username": uname, "password": pwd})
        assert r.status_code == 200, r.text
        tokens[uname] = r.json()["access_token"]
    return tokens


def _hdr(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_applicant_write_rejects_non_finite_amounts_without_side_effects():
    client = TestClient(create_app(), raise_server_exceptions=False)
    headers = _hdr(_seed_users_and_login(client)["lo1"])
    headers["Content-Type"] = "application/json"
    applicants = "/api/v1/applicants"
    app_id = "APP-P5-FINITE"
    applicant = f"{applicants}/{app_id}"
    payload = _applicant_payload(app_id)

    rejected = client.post(
        applicants,
        content=json.dumps(payload | {"monthly_income": "overflow"}).replace(
            '"overflow"', "1e309"
        ),
        headers=headers,
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["detail"][0]["loc"] == ["body", "monthly_income"]
    assert client.get(applicant, headers=headers).status_code == 404

    created = client.post(applicants, json=payload, headers=headers)
    assert created.status_code == 201, created.text
    rejected = client.patch(
        applicant, content='{"loan_amount": 1e309}', headers=headers
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["detail"][0]["loc"] == ["body", "loan_amount"]
    current = client.get(applicant, headers=headers)
    assert current.status_code == 200
    assert current.json()["loan_amount"] == payload["loan_amount"]


def test_request_validation_omits_submitted_credentials():
    client = TestClient(create_app())
    response = client.post(
        "/api/v1/auth/login",
        json={
            "username": "synthetic-validation",
            "password": {"value": "synthetic-test-value"},
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {
            "loc": ["body", "password"],
            "msg": "Input should be a valid string",
            "type": "string_type",
        }
    ]
    assert "synthetic-test-value" not in response.text


def _assert_no_internal_paths(text: str, forbidden_roots: List[str]) -> None:
    for root in forbidden_roots:
        if root:
            assert root not in text, f"Internal path root leaked: {root} in {text!r}"
    for marker in ("/private/", "/var/folders/", "/Users/", "/tmp/", "pytest-of-"):
        assert (
            marker not in text
        ), f"Forbidden path marker {marker!r} leaked in {text!r}"


# ==============================================================================
# Stage 1 — F-3CA-01: Sanitize filesystem paths in document-processing errors
# ==============================================================================


def test_f3ca01_sanitize_helper_and_pdf_validator_strip_paths(tmp_path: Path):
    """Sanitizer strips Unix/Windows paths and preserves filename and category."""
    msg = sanitize_processing_error(
        "Failed to open file '/private/var/folders/xy/T/pytest-of-u/docs/APP1/corrupt.pdf' as type pdf.",
        filename="corrupt.pdf",
    )
    assert "corrupt.pdf" in msg
    _assert_no_internal_paths(msg, [str(tmp_path)])
    assert "Failed to open" in msg

    win_msg = sanitize_processing_error(
        r"Error reading C:\Users\demo\AppData\Local\Temp\broken.pdf (MIME application/pdf)",
        filename="broken.pdf",
    )
    assert "broken.pdf" in win_msg
    assert "C:\\Users" not in win_msg
    assert "application/pdf" in win_msg

    # validate_pdf_file should not include full paths in validation errors
    bad_file = tmp_path / "missing_header.pdf"
    bad_file.write_bytes(b"NOT_A_PDF")
    with pytest.raises(Exception) as exc_info:
        validate_pdf_file(str(bad_file))
    err_str = str(exc_info.value)
    assert "missing_header.pdf" in err_str
    _assert_no_internal_paths(err_str, [str(tmp_path)])

    reader = PDFReader()
    corrupt_path = tmp_path / "corrupt_body.pdf"
    corrupt_path.write_bytes(b"%PDF-1.4\n%corrupt_stream\n%%EOF_BROKEN")
    info = reader.read_pdf(str(corrupt_path))
    assert info.error
    assert "corrupt_body.pdf" in info.error
    _assert_no_internal_paths(info.error, [str(tmp_path)])


def test_f3ca01_corrupt_pdf_errors_sanitized_across_manifest_history_and_inventory(
    tmp_path: Path,
):
    """Processing a corrupt PDF never persists or leaks server paths across APIs or manifest."""
    app = create_app()
    tc = TestClient(app)
    tokens = _seed_users_and_login(tc)

    app_id = "APP-F3CA-01"
    r_app = tc.post(
        "/api/v1/applicants",
        json=_applicant_payload(app_id),
        headers=_hdr(tokens["lo1"]),
    )
    assert r_app.status_code == 201, r_app.text

    # Seed valid core package so workflow can start and pause for supplementary/review
    valid_dir = tmp_path / "seed"
    loan_pdf = _create_pdf(
        valid_dir / "loan_application.pdf",
        [
            "LOAN APPLICATION FORM",
            "Applicant Name: Aarav Sharma",
            f"Applicant ID: {app_id}",
            "Monthly Income: INR 85,000",
            "Loan Amount: INR 350,000",
        ],
    )
    up_ok = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            (
                "files",
                ("loan_application.pdf", loan_pdf.read_bytes(), "application/pdf"),
            )
        ],
        headers=_hdr(tokens["lo1"]),
    )
    assert up_ok.status_code == 201, up_ok.text

    # Stage a corrupt PDF with %PDF- header directly in the applicant directory before processing
    docs_app_dir = (tmp_path / "docs" / app_id).resolve()
    docs_app_dir.mkdir(parents=True, exist_ok=True)
    (docs_app_dir / "corrupt_slip.pdf").write_bytes(
        b"%PDF-1.4\n%malformed_stream_not_openable\n%%EOF_BROKEN"
    )

    enroll_fixture_dossiers(docs_app_dir)
    r_start = tc.post(
        f"/api/v1/workflows/applications/{app_id}/start",
        json={"thread_id": "wf-f3ca-01"},
        headers=_hdr(tokens["lo1"]),
    )
    assert r_start.status_code == 201, r_start.text
    start_body = r_start.json()

    forbidden = [str(tmp_path), str(docs_app_dir), str(docs_app_dir.parent)]

    # 1. Manifest processing_error must retain filename + category without filesystem paths
    manifest = {m["filename"]: m for m in list_application_documents(app_id)}
    assert "corrupt_slip.pdf" in manifest
    manifest_err = str(manifest["corrupt_slip.pdf"].get("processing_error") or "")
    assert "corrupt_slip.pdf" in manifest_err
    _assert_no_internal_paths(manifest_err, forbidden)

    # 2. Document inventory API must expose sanitized processing_error
    r_inv = tc.get(
        f"/api/v1/applicants/{app_id}/documents",
        headers=_hdr(tokens["lo1"]),
    )
    assert r_inv.status_code == 200, r_inv.text
    inv_map = {item["filename"]: item for item in r_inv.json()}
    inv_err = str(inv_map["corrupt_slip.pdf"].get("processing_error") or "")
    assert "corrupt_slip.pdf" in inv_err
    _assert_no_internal_paths(inv_err, forbidden)

    # 3. Workflow history API must not leak server paths
    r_hist = tc.get(
        "/api/v1/workflows/threads/wf-f3ca-01/history",
        headers=_hdr(tokens["lo1"]),
    )
    assert r_hist.status_code == 200, r_hist.text
    _assert_no_internal_paths(r_hist.text, forbidden)

    # 4. Workflow state / document summary API must retain filename & error without paths
    r_state = tc.get(
        "/api/v1/workflows/threads/wf-f3ca-01",
        headers=_hdr(tokens["lo1"]),
    )
    assert r_state.status_code == 200, r_state.text
    summary = r_state.json()["state_summary"]
    proc_errs = summary["document_package"]["processing_errors"]
    assert proc_errs and any("corrupt_slip.pdf" in e for e in proc_errs)
    for err in proc_errs:
        _assert_no_internal_paths(err, forbidden)
    assert start_body["state_summary"]["document_package"]["processing_errors"]

    # 5. Supplementary reprocessing of another corrupt PDF also sanitizes errors end-to-end
    (docs_app_dir / "corrupt_supp_extra.pdf").write_bytes(
        b"%PDF-1.4\n%another_corrupt_stream\n%%EOF_BROKEN"
    )
    enroll_fixture_dossiers(docs_app_dir)
    r_rep = tc.post(
        "/api/v1/workflows/threads/wf-f3ca-01/reprocess",
        json={
            "return_to_pending": False,
            "reason": "Stage 1 supplementary corrupt check",
        },
        headers=_hdr(tokens["lo1"]),
    )
    assert r_rep.status_code == 200, r_rep.text
    _assert_no_internal_paths(r_rep.text, forbidden)
    manifest2 = {m["filename"]: m for m in list_application_documents(app_id)}
    supp_err = str(manifest2["corrupt_supp_extra.pdf"].get("processing_error") or "")
    assert "corrupt_supp_extra.pdf" in supp_err
    _assert_no_internal_paths(supp_err, forbidden)


# ==============================================================================
# Stage 2 — F-3CA-02: Harden document upload boundaries
# ==============================================================================


def test_f3ca02_bounded_streaming_size_limit_zero_byte_corrupt_and_encrypted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Upload enforces bounded streaming (413), exact limit acceptance, 0-byte, corrupt, and encrypted policy."""
    app = create_app()
    tc = TestClient(app)
    tokens = _seed_users_and_login(tc)

    app_id = "APP-F3CA-02A"
    assert (
        tc.post(
            "/api/v1/applicants",
            json=_applicant_payload(app_id),
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )

    valid_pdf = _create_pdf(
        tmp_path / "exact.pdf",
        [
            "LOAN APPLICATION FORM",
            "Applicant Name: Aarav Sharma",
            f"Applicant ID: {app_id}",
        ],
    )
    valid_bytes = valid_pdf.read_bytes()

    # Ownership check preserved: lo2 cannot upload to lo1's applicant
    assert (
        tc.post(
            f"/api/v1/applicants/{app_id}/documents",
            files=[("files", ("loan_application.pdf", valid_bytes, "application/pdf"))],
            headers=_hdr(tokens["lo2"]),
        ).status_code
        == 403
    )

    # Set tight size cap matching valid_bytes exactly -> exact-at-limit accepted cleanly
    monkeypatch.setattr(
        documents_route, "DEFAULT_MAX_FILE_SIZE_BYTES", len(valid_bytes)
    )
    monkeypatch.setattr(documents_route, "UPLOAD_STREAM_CHUNK_BYTES", 128)

    r_exact = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("exact_limit.pdf", valid_bytes, "application/pdf"))],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_exact.status_code == 201, r_exact.text

    # 1 byte over limit -> rejected with 413 without reading entire stream
    read_sizes: List[int] = []
    from starlette.datastructures import UploadFile as StarletteUploadFile

    orig_read = StarletteUploadFile.read

    async def _tracked_read(self, size: int = -1):
        chunk = await orig_read(self, size)
        read_sizes.append(len(chunk))
        return chunk

    monkeypatch.setattr(StarletteUploadFile, "read", _tracked_read)
    oversized_bytes = valid_bytes + (b"0" * 50000)
    r_over = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("too_big.pdf", oversized_bytes, "application/pdf"))],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_over.status_code == 413, r_over.text
    assert sum(read_sizes) <= len(valid_bytes) + 1
    assert not (tmp_path / "docs" / app_id / "too_big.pdf").exists()

    # Restore large limit for remaining checks
    monkeypatch.setattr(
        documents_route, "DEFAULT_MAX_FILE_SIZE_BYTES", 25 * 1024 * 1024
    )

    # Zero-byte PDF rejected (400)
    r_zero = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("zero.pdf", b"", "application/pdf"))],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_zero.status_code == 400
    assert not (tmp_path / "docs" / app_id / "zero.pdf").exists()

    # Corrupt %PDF- file rejected at upload time with no temp paths leaked
    r_corrupt = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            (
                "files",
                (
                    "corrupt_upload.pdf",
                    b"%PDF-1.4\n%malformed_stream\n%%EOF",
                    "application/pdf",
                ),
            )
        ],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_corrupt.status_code == 400
    _assert_no_internal_paths(r_corrupt.text, [str(tmp_path)])
    assert not (tmp_path / "docs" / app_id / "corrupt_upload.pdf").exists()

    # Zero-page PDF rejected at upload time
    zero_page_pdf = _create_pdf(tmp_path / "zero_pages.pdf", [])
    r_zpage = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("zero_pages.pdf", zero_page_pdf.read_bytes(), "application/pdf"))
        ],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_zpage.status_code == 400
    assert "0 pages" in r_zpage.text.lower()
    assert not (tmp_path / "docs" / app_id / "zero_pages.pdf").exists()

    # Password-protected/encrypted PDF rejected cleanly under existing policy
    enc_path = tmp_path / "enc.pdf"
    enc_doc = pymupdf.open()
    enc_doc.new_page().insert_text((72, 72), "Encrypted salary statement")
    enc_doc.save(
        str(enc_path),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        owner_pw="owner123",
        user_pw="user123",
    )
    enc_doc.close()
    r_enc = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("encrypted.pdf", enc_path.read_bytes(), "application/pdf"))],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_enc.status_code == 400
    assert "encrypted" in r_enc.text.lower() or "password" in r_enc.text.lower()
    assert not (tmp_path / "docs" / app_id / "encrypted.pdf").exists()

    # Manifest must only contain exact_limit.pdf
    manifest_names = {m["filename"] for m in list_application_documents(app_id)}
    assert manifest_names == {"exact_limit.pdf"}


def test_f3ca02_batch_atomicity_collision_409_and_in_batch_duplicates(tmp_path: Path):
    """Multi-file batch with collision (409) or duplicate filename (400) commits zero partial files/rows."""
    app = create_app()
    tc = TestClient(app)
    tokens = _seed_users_and_login(tc)

    app_id = "APP-F3CA-02B"
    assert (
        tc.post(
            "/api/v1/applicants",
            json=_applicant_payload(app_id),
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )

    p1 = _create_pdf(
        tmp_path / "loan_application.pdf",
        [
            "LOAN APPLICATION FORM",
            "Applicant Name: Aarav Sharma",
            f"Applicant ID: {app_id}",
        ],
    )
    p2 = _create_pdf(
        tmp_path / "supp_new.pdf",
        [
            "SALARY SLIP",
            "Employee Name: Aarav Sharma",
            "Net Salary Payable: INR 85,000",
        ],
    )

    # Duplicate normalized names within same batch -> 400 & zero files written
    r_dup_batch = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("my doc.pdf", p1.read_bytes(), "application/pdf")),
            ("files", ("my_doc.pdf", p2.read_bytes(), "application/pdf")),
        ],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_dup_batch.status_code == 400, r_dup_batch.text
    assert list_application_documents(app_id) == []
    assert not (tmp_path / "docs" / app_id / "my_doc.pdf").exists()

    # Upload initial doc, start workflow, escalate -> enter append-only escalation mode
    assert (
        tc.post(
            f"/api/v1/applicants/{app_id}/documents",
            files=[
                ("files", ("loan_application.pdf", p1.read_bytes(), "application/pdf"))
            ],
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )
    assert (
        tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": "wf-f3ca-02b"},
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )
    assert (
        tc.post(
            "/api/v1/workflows/threads/wf-f3ca-02b/resume",
            json={
                "action": "REQUEST_ADDITIONAL_INFO",
                "decision_reason": "Need salary slip",
                "additional_info_request": "Please upload salary slip",
                "confirmed": True,
            },
            headers=_hdr(tokens["uw1"]),
        ).status_code
        == 200
    )

    # Mixed batch [valid new file, colliding existing filename] -> 409 & ZERO partial writes!
    r_col = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            ("files", ("supp_new.pdf", p2.read_bytes(), "application/pdf")),
            ("files", ("loan_application.pdf", p1.read_bytes(), "application/pdf")),
        ],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_col.status_code == 409, r_col.text
    assert not (tmp_path / "docs" / app_id / "supp_new.pdf").exists()
    manifest_after_col = {m["filename"] for m in list_application_documents(app_id)}
    assert manifest_after_col == {"loan_application.pdf"}

    # Clean supplementary batch succeeds
    r_supp = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", ("supp_new.pdf", p2.read_bytes(), "application/pdf"))],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_supp.status_code == 201, r_supp.text
    assert r_supp.json()["origin_type"] == "SUPPLEMENTARY"

    # Finalize APPROVED -> subsequent upload rejected 409
    assert (
        tc.post(
            "/api/v1/workflows/threads/wf-f3ca-02b/resume",
            json={
                "action": "RETURN_TO_PENDING",
                "decision_reason": "Ready",
                "confirmed": True,
            },
            headers=_hdr(tokens["uw1"]),
        ).status_code
        == 200
    )
    assert (
        tc.post(
            "/api/v1/workflows/threads/wf-f3ca-02b/resume",
            json={
                "action": "APPROVE",
                "decision_reason": "Approved",
                "confirmed": True,
            },
            headers=_hdr(tokens["uw1"]),
        ).status_code
        == 200
    )
    p3 = _create_pdf(tmp_path / "after_final.pdf", ["LATE DOC"])
    assert (
        tc.post(
            f"/api/v1/applicants/{app_id}/documents",
            files=[("files", ("after_final.pdf", p3.read_bytes(), "application/pdf"))],
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 409
    )


# ==============================================================================
# Stage 3 — F-3CA-03: Financial divergence and stressed-DTI analysis
# ==============================================================================


def test_f3ca03_scenario_d_financial_divergence_end_to_end(tmp_path: Path):
    """Scenario D: FinancialAnalysis independently detects declared vs extracted income divergence."""
    from decimal import Decimal, localcontext

    from app.schemas import Applicant

    app = create_app()
    tc = TestClient(app)
    tokens = _seed_users_and_login(tc)

    app_id = "APP-F3CA-03D"
    payload = _applicant_payload(
        app_id,
        monthly_income=200000.0,
        existing_emi=5000.0,
        monthly_expenses=20000.0,
        loan_amount=400000.0,
        loan_tenure=36,
        credit_score=790,
        bank_balance=300000.0,
    )
    assert (
        tc.post(
            "/api/v1/applicants",
            json=payload,
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )

    seed_dir = tmp_path / "seed_d"
    docs = [
        (
            "loan_application.pdf",
            _create_pdf(
                seed_dir / "loan_application.pdf",
                [
                    "LOAN APPLICATION FORM",
                    "Applicant Name: Aarav Sharma",
                    f"Applicant ID: {app_id}",
                    "Employer: Acme FinTech Pvt Ltd",
                    "Monthly Income: INR 200,000",
                    "Existing EMI: INR 5,000",
                    "Loan Amount Requested: INR 400,000",
                ],
            ),
        ),
        (
            "identity_proof.pdf",
            _create_pdf(
                seed_dir / "identity_proof.pdf",
                [
                    "GOVERNMENT IDENTITY DOCUMENT",
                    "Full Name: Aarav Sharma",
                    "PAN Number: ABCDE1234F",
                ],
            ),
        ),
        (
            "salary_slip.pdf",
            _create_pdf(
                seed_dir / "salary_slip.pdf",
                [
                    "PAYSLIP FOR OCTOBER 2026",
                    "Employee Name: Aarav Sharma",
                    "Employer: Acme FinTech Pvt Ltd",
                    "Basic Salary: 25,000.00",
                    "Net Salary Payable: INR 35,000.00",
                ],
            ),
        ),
        (
            "bank_statement.pdf",
            _create_pdf(
                seed_dir / "bank_statement.pdf",
                [
                    "BANK ACCOUNT STATEMENT",
                    "Account Holder: Aarav Sharma",
                    "Closing Balance: INR 300,000.00",
                    "Monthly EMI Auto-Debit: INR 5,000.00",
                ],
            ),
        ),
    ]
    r_up = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[("files", (n, p.read_bytes(), "application/pdf")) for n, p in docs],
        headers=_hdr(tokens["lo1"]),
    )
    assert r_up.status_code == 201, r_up.text

    r_start = tc.post(
        f"/api/v1/workflows/applications/{app_id}/start",
        json={"thread_id": "wf-f3ca-03d"},
        headers=_hdr(tokens["lo1"]),
    )
    assert r_start.status_code == 201, r_start.text
    start_data = r_start.json()
    summary = start_data["state_summary"]

    # Retrieve canonical persisted LoanCaseState for exact internal agent assertions
    wf_svc = get_workflow_service()
    case_state = wf_svc.get_workflow_state(thread_id="wf-f3ca-03d")
    assert case_state is not None

    applicant_obj = Applicant.model_validate(payload)
    with localcontext() as context:
        context.prec = 40
        rate = Decimal("0.105") / 12
        principal = Decimal(400000)
        emi = principal * rate / (1 - (1 + rate) ** -36)
    new_emi = float(round(emi, 2))
    expected_declared_dti = round(((5000.0 + new_emi) / 200000.0) * 100.0, 2)
    expected_stressed_dti = round(((5000.0 + new_emi) / 35000.0) * 100.0, 2)

    # 1. Declared-income DTI remains preserved & unchanged
    from app.agents.eligibility_agent import EligibilityAgent

    baseline_elig = EligibilityAgent().evaluate(applicant_obj)
    assert case_state.financial_analysis.calculated_financial_ratios[
        "dti_ratio"
    ] == pytest.approx(expected_declared_dti, abs=0.05)
    assert summary["eligibility"]["dti_ratio"] == pytest.approx(
        baseline_elig.dti_ratio, abs=0.05
    )

    # 2. Extracted-income stressed DTI calculated independently & exposed clearly
    stress = case_state.financial_analysis.affordability_results[
        "stressed_income_scenario"
    ]
    assert stress["status"] == "MATERIAL_DIVERGENCE"
    assert stress["material_divergence"] is True
    assert stress["declared_monthly_income"] == 200000.0
    assert stress["extracted_net_salary"] == 35000.0
    assert stress["absolute_divergence_inr"] == 165000.0
    assert stress["percentage_divergence"] == pytest.approx(82.5, abs=0.1)
    assert stress["stressed_dti_ratio"] == pytest.approx(
        expected_stressed_dti, abs=0.05
    )
    assert "salary_slip.pdf" in stress["source_documents"]
    assert stress["evidence_ids"]
    assert stress["human_review_required"] is True
    assert summary["stressed_income_scenario"]["stressed_dti_ratio"] == pytest.approx(
        expected_stressed_dti, abs=0.05
    )

    # 3. Financial Analysis requires review independently of Verification
    assert case_state.financial_analysis.status.value == "requires_review"
    assert summary["agent_statuses"]["financial_analysis"] == "requires_review"

    # 4. Standalone unit proof: even with empty VerificationState, FinancialAnalysis flags divergence
    blank_ver_state = case_state.model_copy(
        update={
            "verification": case_state.verification.model_copy(
                update={"discrepancies": [], "unresolved_questions": []}
            )
        }
    )
    _, par_out = FinancialAnalysisAgent(enable_llm=False).execute_on_state(
        blank_ver_state
    )
    par_payload = FinancialAnalysisPayload.model_validate(par_out.findings)
    inconsistency_findings = [
        f
        for f in par_payload.findings
        if f.finding_category == FinancialFindingCategory.INCONSISTENCY
        and f.metric_id == "extracted_salary_comparison"
    ]
    assert par_out.status.value == "requires_review"
    assert len(inconsistency_findings) == 1
    assert inconsistency_findings[0].source_evidence_references
    assert inconsistency_findings[0].details is not None
    assert inconsistency_findings[0].details["stressed_dti_ratio"] == pytest.approx(
        expected_stressed_dti, abs=0.05
    )

    # 5. Credit Risk authoritative ML score & category remain untouched while stressed context exposed
    baseline_ml = RiskAgent(use_ml=True).assess(applicant_obj)
    assert case_state.credit_risk.risk_score == pytest.approx(
        baseline_ml.risk_score, abs=1e-6
    )
    assert case_state.credit_risk.risk_category == baseline_ml.risk_category
    assert case_state.credit_risk.confidence is not None
    assert any(
        "stressed" in note.lower()
        for note in case_state.credit_risk.confidence.uncertainty_notes
    )

    # 6. Underwriting never auto-approves & final_loan_execution_authorized stays False
    assert summary["recommendation"] != "RECOMMEND_APPROVAL"
    assert start_data["interrupted"] is True
    assert start_data["final_loan_execution_authorized"] is False
    assert summary["final_loan_execution_authorized"] is False


def test_f3ca03_missing_ambiguous_conflicting_and_matching_salary_scenarios():
    """Conservative handling of missing, ambiguous, conflicting, and matching extracted salaries."""
    from app.schemas import (
        Applicant,
        CaseIdentity,
        ClassifiedDocument,
        DocumentPackageResult,
        DocumentProcessingState,
        ExtractedField,
        LoanCaseState,
    )

    def _state_with_salary_fields(
        fields: Dict[str, ExtractedField], income: float = 85000.0
    ) -> LoanCaseState:
        docs = []
        for idx, (k, ef) in enumerate(fields.items()):
            docs.append(
                ClassifiedDocument(
                    document_id=f"DOC-{idx}",
                    file_path=f"/virtual/{ef.source_document}",
                    document_type="salary_slip",
                    classification_confidence=0.95,
                    classification_evidence="PAYSLIP",
                    extracted_fields={k: ef},
                )
            )
        pkg = DocumentPackageResult(
            applicant_id="APP-SAL-UNIT",
            package_dir="virtual://APP-SAL-UNIT",
            documents_found=docs,
            documents_missing=[],
            is_complete=bool(docs),
            all_extracted_fields=fields,
        )
        return LoanCaseState(
            identity=CaseIdentity(
                application_id="APP-SAL-UNIT", applicant_id="APP-SAL-UNIT"
            ),
            applicant_profile=Applicant(
                **_applicant_payload("APP-SAL-UNIT", monthly_income=income)
            ),
            documents=DocumentProcessingState.from_document_package_result(pkg),
        )

    agent = FinancialAnalysisAgent(enable_llm=False)

    # 1. Missing salary evidence -> UNAVAILABLE, no invented stressed DTI, COMPLETED
    st_missing = _state_with_salary_fields({})
    up_m, out_m = agent.execute_on_state(st_missing)
    stress_m = up_m.financial_analysis.affordability_results["stressed_income_scenario"]
    assert stress_m["status"] == "UNAVAILABLE"
    assert stress_m["stressed_dti_ratio"] is None
    assert stress_m["extracted_net_salary"] is None
    assert out_m.status.value == "completed"

    # 2. Ambiguous validation_status -> withheld conservatively & requires review
    st_amb = _state_with_salary_fields(
        {
            "net_salary": ExtractedField(
                field_name="net_salary",
                value=35000.0,
                confidence=0.55,
                source_document="salary_slip_amb.pdf",
                page_number=1,
                evidence="Net Salary: 35,000 / 53,000 ambiguous",
                validation_status="ambiguous",
            )
        }
    )
    up_a, out_a = agent.execute_on_state(st_amb)
    stress_a = up_a.financial_analysis.affordability_results["stressed_income_scenario"]
    assert stress_a["status"] == "UNRELIABLE_EXTRACTED_INCOME"
    assert stress_a["stressed_dti_ratio"] is None
    assert stress_a["human_review_required"] is True
    assert out_a.status.value == "requires_review"

    # 3. Conflicting multiple salary slips -> refuses to pick one arbitrarily, requires review
    st_conf = _state_with_salary_fields(
        {
            "salary_slip_net_salary": ExtractedField(
                field_name="net_salary",
                value=35000.0,
                confidence=0.95,
                source_document="slip_1.pdf",
                page_number=1,
                evidence="Net Salary Payable: INR 35,000.00",
                validation_status="valid",
            ),
            "salary_slip_2_net_salary": ExtractedField(
                field_name="net_salary",
                value=140000.0,
                confidence=0.95,
                source_document="slip_2.pdf",
                page_number=1,
                evidence="Net Salary Payable: INR 140,000.00",
                validation_status="valid",
            ),
        }
    )
    up_c, out_c = agent.execute_on_state(st_conf)
    stress_c = up_c.financial_analysis.affordability_results["stressed_income_scenario"]
    assert stress_c["status"] == "AMBIGUOUS_CONFLICTING_EXTRACTED_INCOME"
    assert stress_c["stressed_dti_ratio"] is None
    assert len(stress_c["conflicting_candidates"]) == 2
    assert out_c.status.value == "requires_review"

    # 4. Matching declared & extracted salary (85,000 vs 84,000 -> ~1.18% <= 15%)
    st_match = _state_with_salary_fields(
        {
            "net_salary": ExtractedField(
                field_name="net_salary",
                value=84000.0,
                confidence=0.96,
                source_document="salary_slip_match.pdf",
                page_number=1,
                evidence="Net Salary Payable: INR 84,000.00",
                validation_status="valid",
            )
        },
        income=85000.0,
    )
    up_ok, out_ok = agent.execute_on_state(st_match)
    stress_ok = up_ok.financial_analysis.affordability_results[
        "stressed_income_scenario"
    ]
    assert stress_ok["status"] == "CONSISTENT_WITHIN_TOLERANCE"
    assert stress_ok["material_divergence"] is False
    assert stress_ok["stressed_dti_ratio"] is not None
    assert stress_ok["human_review_required"] is False
    assert out_ok.status.value == "completed"

    # CreditRisk stays clean when stressed scenario is within tolerance
    _, risk_ok_out = CreditRiskAgent(enable_llm=False).execute_on_state(up_ok)
    assert (
        risk_ok_out.status.value != "requires_review"
        or up_ok.credit_risk.risk_score is None
    )


# ==============================================================================
# Stage 4 — F-3CA-04: Auditable historical document conflict reconciliation
# ==============================================================================


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "before_prepare",
        "after_prepare",
        "before_checkpoint",
        "checkpoint_put",
        "manifest_transaction",
        "before_completion",
        "after_completion",
        "process_exit",
        "ui_recovery",
        "evidence_changed",
        "reviewer_disabled",
        "provider_budget",
        "concurrent",
        "competing_checkers",
        "prejournal_partial",
        "retain_escalation",
        "invalid_corrective_field",
    ],
)
def test_f3ca04_scenario_b_auditable_historical_conflict_reconciliation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
):
    """Scenario B: Auditable Underwriter reconciliation preserves originals and keeps unrelated/new conflicts active."""
    import hashlib

    from app.database.workflow_store import get_agent_execution_audit_history

    app = create_app()
    tc = TestClient(app)
    tokens = _seed_users_and_login(tc)

    app_id = "APP0041"
    thread_id = "wf-f3ca-04b"
    assert (
        tc.post(
            "/api/v1/applicants",
            json=_applicant_payload(app_id),
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )

    seed_dir = tmp_path / "seed_b"
    # Initial salary_slip.pdf has conflicting Employee Name ("Rajesh Kumar") AND matching employer/salary
    slip1 = _create_pdf(
        seed_dir / "salary_slip.pdf",
        [
            "ACME FINTECH PVT LTD",
            "PAYSLIP FOR THE MONTH OF OCTOBER 2026",
            f"Identifier: EMP-{app_id}",
            "Employee Name: Rajesh Kumar",
            "Employer Name: Acme FinTech Pvt Ltd",
            "Total Gross Earnings: 95,000.00",
            "NET SALARY PAYABLE: INR 85,000.00",
        ],
    )
    orig_slip_bytes = slip1.read_bytes()
    orig_slip_sha = hashlib.sha256(orig_slip_bytes).hexdigest()

    init_docs = [
        (
            "loan_application.pdf",
            _create_pdf(
                seed_dir / "loan_application.pdf",
                [
                    "SYNTHETIC LOAN APPLICATION FORM",
                    f"Applicant ID: {app_id}",
                    "Full Name: Aarav Sharma",
                    "Gender / Age: Male / 34 Years",
                    "Employment Type: SALARIED",
                    "Employer / Business: Acme FinTech Pvt Ltd",
                    "Declared Monthly Income: INR 85,000.00",
                    "Existing Monthly EMI: INR 5,000.00",
                    "Declared Bank Balance: INR 240,000.00",
                    "Self-Reported Credit Score: 760",
                    "Requested Amount: INR 350,000.00",
                    "Requested Tenure: 36 Months",
                ],
            ),
        ),
        (
            "identity_proof.pdf",
            _create_pdf(
                seed_dir / "identity_proof.pdf",
                [
                    "SYNTHETIC IDENTITY VERIFICATION RECORD",
                    f"Synthetic ID Ref: SYN-ID-{app_id}-33737",
                    f"Applicant ID: {app_id}",
                    "Full Legal Name: Aarav Sharma",
                ],
            ),
        ),
        ("salary_slip.pdf", slip1),
        (
            "bank_statement.pdf",
            _create_pdf(
                seed_dir / "bank_statement.pdf",
                [
                    "ACCOUNT STATEMENT FOR SOFTWARE EVALUATION",
                    f"Applicant ID: {app_id}",
                    "Account Holder: Aarav Sharma",
                    "Account Number: SYN-ACC-9041-APP0041-82",
                    "Statement Period: 01-Oct-2026 to 31-Oct-2026",
                    "Closing Balance: INR 240,000.00",
                    "RECURRING LOAN EMI AUTO-DEBIT 5,000.00",
                ],
            ),
        ),
    ]
    assert (
        tc.post(
            f"/api/v1/applicants/{app_id}/documents",
            files=[
                ("files", (n, p.read_bytes(), "application/pdf")) for n, p in init_docs
            ],
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )

    # The corrected evidence must reach reconciliation under its own filename.
    collision = tc.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            (
                "files",
                ("salary_slip.pdf", init_docs[0][1].read_bytes(), "application/pdf"),
            )
        ],
        headers=_hdr(tokens["lo1"]),
    )
    assert collision.status_code == 409
    assert collision.json()["detail"]["error_code"] == "DOCUMENT_FILENAME_CONFLICT"
    assert (
        tmp_path / "docs" / app_id / "salary_slip.pdf"
    ).read_bytes() == orig_slip_bytes

    # 1-2. Start workflow -> Verification detects identity CONFLICT
    r_start = tc.post(
        f"/api/v1/workflows/applications/{app_id}/start",
        json={"thread_id": thread_id},
        headers=_hdr(tokens["lo1"]),
    )
    assert r_start.status_code == 201, r_start.text
    assert r_start.json()["state_summary"]["document_verification_status"] == "CONFLICT"

    # 3. Underwriter escalates for additional info / corrective evidence
    r_esc = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/resume",
        json={
            "action": "REQUEST_ADDITIONAL_INFO",
            "decision_reason": "Salary slip employee name mismatches KYC identity",
            "additional_info_request": "Please upload corrective salary slip with verified employee name",
            "confirmed": True,
        },
        headers=_hdr(tokens["uw1"]),
    )
    assert r_esc.status_code == 200, r_esc.text

    # 4-5. Loan Officer uploads corrective salary slip & reprocesses -> conflict stays CONFLICT automatically
    slip_corr = _create_pdf(
        seed_dir / "salary_slip_corrected.pdf",
        [
            "ACME FINTECH PVT LTD",
            "PAYSLIP FOR THE MONTH OF NOVEMBER 2026",
            f"Identifier: EMP-{app_id}",
            "Employee Name: Aarav Sharma",
            "Employer Name: Acme FinTech Pvt Ltd",
            "Total Gross Earnings: 95,000.00",
            "NET SALARY PAYABLE: INR 85,000.00",
        ],
    )
    assert (
        tc.post(
            f"/api/v1/applicants/{app_id}/documents",
            files=[
                (
                    "files",
                    (
                        "salary_slip_corrected.pdf",
                        slip_corr.read_bytes(),
                        "application/pdf",
                    ),
                )
            ],
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )
    r_rep = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False, "reason": "Corrective salary slip uploaded"},
        headers=_hdr(tokens["lo1"]),
    )
    assert r_rep.status_code == 200, r_rep.text
    assert r_rep.json()["state_summary"]["document_verification_status"] == "CONFLICT"

    # 6a. Loan Officer CANNOT authorize conflict resolution (403)
    r_lo_forbidden = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/conflicts/resolve",
        json={
            "superseded_filename": "salary_slip.pdf",
            "corrective_filename": "salary_slip_corrected.pdf",
            "field_ids": ["applicant_name"],
            "reason": "Officer attempting unauthorized resolution",
            "confirmed": True,
        },
        headers=_hdr(tokens["lo1"]),
    )
    assert r_lo_forbidden.status_code == 403

    # 6b. A durable request preserves the same authorization across recovery.
    import sqlite3

    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.graph.state import CompiledStateGraph

    from app.database import reconciliation_store
    from app.database.workflow_store import (
        get_latest_case_state_snapshot,
        open_sqlite_connection,
        reserve_llm_budget,
    )

    # Reconciliation persistence calls live in the reconciliation mixin (F-22).
    from app.orchestration import langgraph_reconciliation as langgraph_workflow

    url = f"/api/v1/workflows/threads/{thread_id}"
    return_to_pending = fault != "retain_escalation"
    expected_review = "PENDING" if return_to_pending else "ADDITIONAL_INFO_REQUESTED"
    body = {
        "superseded_filename": "salary_slip.pdf",
        "corrective_filename": "salary_slip_corrected.pdf",
        "field_ids": ["applicant_name"],
        "reason": "Verified corrective payslip matching government ID",
        "return_to_pending": return_to_pending,
        "confirmed": True,
    }
    service = get_workflow_service()
    database = service.orchestrator.state_db_path
    if fault == "competing_checkers":
        alternative = _create_pdf(
            seed_dir / "salary_slip_alternative.pdf",
            [
                "PAYSLIP FOR THE MONTH OF DECEMBER 2026",
                "Employee Name: Aarav Sharma",
                "Employer Name: Acme FinTech Pvt Ltd",
                "Net Salary Payable: INR 85,000.00",
            ],
        )
        assert (
            tc.post(
                f"/api/v1/applicants/{app_id}/documents",
                files=[
                    (
                        "files",
                        (alternative.name, alternative.read_bytes(), "application/pdf"),
                    )
                ],
                headers=_hdr(tokens["lo1"]),
            ).status_code
            == 201
        )
        assert (
            tc.post(
                f"{url}/reprocess",
                json={"return_to_pending": False},
                headers=_hdr(tokens["lo1"]),
            ).status_code
            == 200
        )
        original_documents = list_application_documents(app_id)

    def read_operation():
        from contextlib import closing

        with closing(open_sqlite_connection(database)) as conn:
            return conn.execute("SELECT * FROM document_reconciliations").fetchone()

    def checkpoint_resolutions():
        with service.orchestrator._checkpointer_scope() as checkpoint:
            graph = service.orchestrator._graph_builder.compile(checkpointer=checkpoint)
            state = graph.get_state({"configurable": {"thread_id": thread_id}})
            return state.values["verification"].resolved_conflicts

    if fault == "prejournal_partial":
        from app.database.workflow_store import record_document_conflict_supersession

        reviewer = tc.get("/api/v1/auth/me", headers=_hdr(tokens["uw1"])).json()
        record_document_conflict_supersession(
            application_id=app_id,
            superseded_filename=body["superseded_filename"],
            corrective_filename=body["corrective_filename"],
            reconciled_fields=body["field_ids"],
            reviewer_user_id=reviewer["user_id"],
            reviewer_username=reviewer["username"],
            reviewer_role=reviewer["role"],
            reason="Synthetic example of a pre-journal manifest-only update.",
            db_path=database,
        )
        manifest_before = list_application_documents(app_id)
        history_before = service.get_checkpoint_history(thread_id=thread_id)
        for action in ("/recover", "/resume"):
            response = tc.post(
                f"{url}{action}",
                headers=_hdr(tokens["sup1"]),
                json=(
                    {
                        "action": "RETURN_TO_PENDING",
                        "decision_reason": "Check old records.",
                        "confirmed": True,
                    }
                    if action == "/resume"
                    else None
                ),
            )
            assert response.status_code == 409, response.text
            assert "authorized inspection" in response.text.lower()
        assert list_application_documents(app_id) == manifest_before
        assert service.get_checkpoint_history(thread_id=thread_id) == history_before
        assert read_operation() is None and checkpoint_resolutions() == []
        return

    def fail(*args, **kwargs):
        raise OSError("synthetic persistence interruption")

    cases = {
        "before_prepare": (langgraph_workflow, "prepare_reconciliation"),
        "after_prepare": (langgraph_workflow, "begin_reconciliation_dispatch"),
        "before_checkpoint": (CompiledStateGraph, "invoke"),
        "process_exit": (CompiledStateGraph, "invoke"),
        "ui_recovery": (CompiledStateGraph, "invoke"),
        "evidence_changed": (CompiledStateGraph, "invoke"),
        "reviewer_disabled": (CompiledStateGraph, "invoke"),
        "provider_budget": (CompiledStateGraph, "invoke"),
        "before_completion": (langgraph_workflow, "complete_reconciliation"),
    }

    if fault == "invalid_corrective_field":
        rejected = tc.post(
            f"{url}/conflicts/resolve",
            json=body | {"field_ids": ["bank_balance"]},
            headers=_hdr(tokens["uw1"]),
        )
        assert rejected.status_code == 422, rejected.text
        assert read_operation() is None
        assert checkpoint_resolutions() == []
        assert all(
            not row["superseded_by_filename"]
            for row in list_application_documents(app_id)
        )

    with monkeypatch.context() as patch:
        if fault in cases:
            patch.setattr(*cases[fault], fail)
        elif fault == "checkpoint_put":
            put = SqliteSaver.put
            writes = 0

            def stop_during_checkpoint(self, *args, **kwargs):
                nonlocal writes
                writes += 1
                if writes == 3:
                    fail()
                return put(self, *args, **kwargs)

            patch.setattr(SqliteSaver, "put", stop_during_checkpoint)
        elif fault == "manifest_transaction":

            def stop_after_manifest(*args, **kwargs):
                assert (
                    kwargs["connection"]
                    .execute(
                        "SELECT superseded_by_filename FROM application_documents WHERE filename = 'salary_slip.pdf'"
                    )
                    .fetchone()[0]
                    == "salary_slip_corrected.pdf"
                )
                fail()

            patch.setattr(
                reconciliation_store, "save_agent_execution_audit", stop_after_manifest
            )
        elif fault == "after_completion":
            complete = langgraph_workflow.complete_reconciliation

            def lose_response(*args, **kwargs):
                complete(*args, **kwargs)
                fail()

            patch.setattr(langgraph_workflow, "complete_reconciliation", lose_response)
        elif fault == "concurrent":
            dispatch = langgraph_workflow.begin_reconciliation_dispatch

            def check_competing_requests(*args, **kwargs):
                for other in (body, body | {"reason": "Conflicting second decision"}):
                    assert (
                        tc.post(
                            f"{url}/conflicts/resolve",
                            json=other,
                            headers=_hdr(tokens["uw1"]),
                        ).status_code
                        == 409
                    )
                assert (
                    tc.post(f"{url}/recover", headers=_hdr(tokens["sup1"])).status_code
                    == 409
                )
                return dispatch(*args, **kwargs)

            patch.setattr(
                langgraph_workflow,
                "begin_reconciliation_dispatch",
                check_competing_requests,
            )
        elif fault == "competing_checkers":
            dispatch = langgraph_workflow.begin_reconciliation_dispatch

            def compete(*args, **kwargs):
                prepared = dict(read_operation())
                for other in (
                    body,
                    body | {"corrective_filename": alternative.name},
                    body | {"field_ids": ["applicant_name", "net_salary"]},
                    body | {"field_ids": ["net_salary"]},
                ):
                    response = tc.post(
                        f"{url}/conflicts/resolve",
                        json=other,
                        headers=_hdr(tokens["sup1"]),
                    )
                    assert response.status_code == 409, response.text
                refused_upload = tc.post(
                    f"/api/v1/applicants/{app_id}/documents",
                    files=[
                        (
                            "files",
                            (
                                "later_payroll.pdf",
                                alternative.read_bytes(),
                                "application/pdf",
                            ),
                        )
                    ],
                    headers=_hdr(tokens["lo1"]),
                )
                assert refused_upload.status_code == 409, refused_upload.text
                refused_review = tc.post(
                    f"{url}/resume",
                    json={
                        "action": "RETURN_TO_PENDING",
                        "confirmed": True,
                        "decision_reason": "Second Checker requests premature advancement.",
                    },
                    headers=_hdr(tokens["sup1"]),
                )
                assert refused_review.status_code == 409, refused_review.text
                assert (
                    tc.post(f"{url}/recover", headers=_hdr(tokens["sup1"])).status_code
                    == 409
                )
                assert dict(read_operation()) == prepared
                assert list_application_documents(app_id) == original_documents
                assert checkpoint_resolutions() == []
                return dispatch(*args, **kwargs)

            patch.setattr(langgraph_workflow, "begin_reconciliation_dispatch", compete)
        r_res = tc.post(
            f"{url}/conflicts/resolve", json=body, headers=_hdr(tokens["uw1"])
        )

    if fault not in {
        "none",
        "concurrent",
        "competing_checkers",
        "retain_escalation",
        "invalid_corrective_field",
    }:
        assert r_res.status_code == 500, r_res.text
        operation = read_operation()
        if fault == "before_prepare":
            assert operation is None
            assert not checkpoint_resolutions()
            r_res = tc.post(
                f"{url}/conflicts/resolve", json=body, headers=_hdr(tokens["uw1"])
            )
        elif fault == "after_completion":
            assert operation["stage"] == "COMPLETE"
            assert len(checkpoint_resolutions()) == 1
            r_res = tc.get(url, headers=_hdr(tokens["uw1"]))
        else:
            assert operation["stage"] in {"PREPARED", "ADVANCING"}
            assert not operation["checkpoint_id"]
            thread_list = tc.get(
                "/api/v1/workflows/threads", headers=_hdr(tokens["uw1"])
            )
            assert thread_list.status_code == 200
            assert next(
                t for t in thread_list.json()["threads"] if t["thread_id"] == thread_id
            )["reconciliation_pending"]
            assert (
                tc.post(
                    f"{url}/resume",
                    json={
                        "action": "APPROVE",
                        "decision_reason": "Synthetic pending review",
                        "confirmed": True,
                    },
                    headers=_hdr(tokens["uw1"]),
                ).status_code
                == 409
            )
            before = next(
                row
                for row in list_application_documents(app_id)
                if row["filename"] == "salary_slip.pdf"
            )
            assert before["superseded_by_filename"] is None
            if fault in {
                "after_prepare",
                "before_checkpoint",
                "process_exit",
                "evidence_changed",
                "reviewer_disabled",
            }:
                assert not checkpoint_resolutions()
            elif fault in {"before_completion", "manifest_transaction"}:
                assert len(checkpoint_resolutions()) == 1
            assert tc.get(url, headers=_hdr(tokens["uw1"])).status_code == 409
            folio_path = f"/api/v1/folio/thread/{thread_id}"
            checker = tc.get(folio_path, headers=_hdr(tokens["uw1"]))
            assert checker.status_code == 200, checker.text
            recovery_view = checker.json()
            assert recovery_view["reconciliation_pending"] is True
            assert recovery_view["can_recover_reconciliation"] is True
            assert not recovery_view["package"] and not recovery_view["actions"]
            officer = tc.get(folio_path, headers=_hdr(tokens["lo1"]))
            assert officer.status_code == 200, officer.text
            assert officer.json()["can_recover_reconciliation"] is False
            assert (
                tc.get(
                    f"/api/v1/applicants/{app_id}/documents",
                    headers=_hdr(tokens["uw1"]),
                ).status_code
                == 409
            )
            assert (
                tc.post(f"{url}/recover", headers=_hdr(tokens["lo1"])).status_code
                == 403
            )
            if fault == "evidence_changed":
                for filename in ("salary_slip.pdf", "salary_slip_corrected.pdf"):
                    path = tmp_path / "docs" / app_id / filename
                    original = path.read_bytes()
                    path.unlink()
                    assert (
                        tc.post(
                            f"{url}/recover", headers=_hdr(tokens["sup1"])
                        ).status_code
                        == 409
                    )
                    path.write_bytes(original + b"changed")
                    assert (
                        tc.post(
                            f"{url}/recover", headers=_hdr(tokens["sup1"])
                        ).status_code
                        == 409
                    )
                    path.write_bytes(original)
            elif fault == "reviewer_disabled":
                from contextlib import closing

                reviewer = json.loads(operation["payload_json"])["resolution_entry"][
                    "reviewer_user_id"
                ]
                with closing(sqlite3.connect(database)) as conn:
                    conn.execute(
                        "UPDATE users SET is_active = 0 WHERE user_id = ?", (reviewer,)
                    )
                    conn.commit()
                assert (
                    tc.post(f"{url}/recover", headers=_hdr(tokens["sup1"])).status_code
                    == 403
                )
                with closing(sqlite3.connect(database)) as conn:
                    conn.execute(
                        "UPDATE users SET is_active = 1 WHERE user_id = ?", (reviewer,)
                    )
                    conn.commit()
            elif fault == "process_exit":
                child = """
import os
import sys
from app.api.dependencies import get_auth_service, get_workflow_service
from app.orchestration import langgraph_reconciliation as langgraph_workflow
def stop(*args, **kwargs):
    os._exit(71)
langgraph_workflow.complete_reconciliation = stop
actor = get_auth_service().get_user_by_username("sup1")
get_workflow_service().recover_workflow(
    thread_id=sys.argv[1], reconciliation_actor=actor, raise_on_error=True
)
"""
                result = subprocess.run(
                    [sys.executable, "-c", child, thread_id], timeout=30
                )
                assert result.returncode == 71
                assert read_operation()["stage"] == "RECOVERING"
                assert len(checkpoint_resolutions()) == 1
            if fault == "ui_recovery":
                from contextlib import nullcontext

                from streamlit.testing.v1 import AppTest

                with monkeypatch.context() as ui:
                    ui.setenv("API_BASE_URL", "http://testserver")
                    ui.setenv("STREAMLIT_AUTH_REQUIRED", "true")
                    ui.setattr(
                        ui_api_client,
                        "_CUSTOM_CLIENT_FACTORY",
                        lambda **kwargs: nullcontext(tc),
                    )
                    get_settings.cache_clear()
                    at = AppTest.from_file(
                        str(Path(__file__).resolve().parents[1] / "app/main.py")
                    ).run(timeout=20)
                    at.text_input(key="ui_login_username").set_value("sup1")
                    at.text_input(key="ui_login_password").set_value("sup1_pass!123")
                    at.button(key="ui_btn_sign_in").click().run(timeout=20)
                    nav_to(at, "Underwriter Review Queue").run(timeout=20)
                    button_key = f"rq_recover_reconciliation_{thread_id}"
                    at.button(key=button_key).click().run(timeout=20)
                    assert not at.exception
                    assert button_key not in {button.key for button in at.button}
                    assert read_operation()["stage"] == "COMPLETE"
                get_settings.cache_clear()
                r_res = tc.get(url, headers=_hdr(tokens["uw1"]))
            elif fault == "provider_budget":
                from unittest.mock import Mock

                entry = json.loads(operation["payload_json"])["resolution_entry"]
                reservation, created = reserve_llm_budget(
                    db_path=database,
                    application_id=app_id,
                    provider="gemini",
                    model="gemini-3.1-flash-lite",
                    reserved_cost_usd=0.005,
                    max_calls_per_case=6,
                    max_cost_per_case=0.02,
                    idempotency_key="synthetic-uncertain-advisory",
                    run_id=entry["run_id"],
                )
                assert created
                with monkeypatch.context() as mocked:
                    runner = service.orchestrator.verification_agent
                    mocked.setattr(runner, "enable_llm", True)
                    dispatch = Mock(
                        side_effect=AssertionError(
                            "Recovery must not dispatch advisory requests"
                        )
                    )
                    mocked.setattr(
                        service.orchestrator.provider_manager,
                        "generate_structured",
                        dispatch,
                    )
                    original_run = runner.run
                    gate_checks = []

                    def check_advisory_gate(contract):
                        from pydantic import BaseModel

                        value, metadata, _ = runner._invoke_structured_llm(
                            input_contract=contract,
                            system_prompt="Describe the synthetic evidence.",
                            payload_dict={},
                            response_schema=BaseModel,
                        )
                        assert (
                            value is None
                            and metadata.error_code == "ROUTING_UNAVAILABLE"
                        )
                        gate_checks.append(metadata.advisory_call.degraded)
                        return original_run(contract)

                    mocked.setattr(runner, "run", check_advisory_gate)
                    r_res = tc.post(f"{url}/recover", headers=_hdr(tokens["sup1"]))
                    dispatch.assert_not_called()
                    assert gate_checks == [True]
                recorded = service.get_budget_summary(application_id=app_id)[
                    "reservations"
                ]
                assert len(recorded) == 1
                assert recorded[0]["reservation_id"] == reservation.reservation_id
                assert recorded[0]["status"] == "RESERVED"
            else:
                r_res = tc.post(f"{url}/recover", headers=_hdr(tokens["sup1"]))

    assert r_res.status_code == 200, r_res.text
    res_sum = r_res.json()["state_summary"]
    assert res_sum["human_review_status"] == expected_review
    assert res_sum["final_loan_execution_authorized"] is False
    assert res_sum["proof_of_fraud_claimed"] is False
    operation = read_operation()
    assert operation["stage"] == "COMPLETE" and operation["checkpoint_id"]
    assert [entry["resolution_id"] for entry in checkpoint_resolutions()] == [
        operation["operation_id"]
    ]
    if fault == "competing_checkers":
        documents_before = list_application_documents(app_id)
        for other in (
            body
            | {
                "superseded_filename": body["corrective_filename"],
                "corrective_filename": body["superseded_filename"],
            },
            body | {"corrective_filename": alternative.name},
        ):
            refused = tc.post(
                f"{url}/conflicts/resolve", json=other, headers=_hdr(tokens["sup1"])
            )
            assert refused.status_code == 409, refused.text
        assert list_application_documents(app_id) == documents_before
        assert [entry["resolution_id"] for entry in checkpoint_resolutions()] == [
            operation["operation_id"]
        ]
    snapshot = get_latest_case_state_snapshot(thread_id=thread_id, db_path=database)
    assert (
        snapshot is not None
        and snapshot.run_id == json.loads(operation["payload_json"])["recon_run_id"]
    )
    assert operation["operation_id"] in snapshot.state_json
    duplicate = tc.post(
        f"{url}/conflicts/resolve", json=body, headers=_hdr(tokens["uw1"])
    )
    assert duplicate.status_code == 409 and "already complete" in duplicate.text
    second = tc.post(
        f"{url}/conflicts/resolve",
        json=body | {"reason": "Repeating the same review action"},
        headers=_hdr(tokens["uw1"]),
    )
    assert (
        second.status_code == 409
        and "already have a recorded reconciliation" in second.text
    )

    if fault == "process_exit":
        for _ in range(2):
            repeated = tc.post(f"{url}/recover", headers=_hdr(tokens["sup1"]))
            assert repeated.status_code == 200
            assert (
                repeated.json()["run_id"]
                == json.loads(operation["payload_json"])["recon_run_id"]
            )
            assert read_operation()["checkpoint_id"] == operation["checkpoint_id"]
            assert len(checkpoint_resolutions()) == 1

    # Assertions on original & corrective docs, status transition, audit, and non-inheritance:
    # A. Original file bytes & SHA-256 unchanged
    disk_orig = (tmp_path / "docs" / app_id / "salary_slip.pdf").read_bytes()
    assert disk_orig == orig_slip_bytes
    assert hashlib.sha256(disk_orig).hexdigest() == orig_slip_sha
    manifest_after = {m["filename"]: m for m in list_application_documents(app_id)}
    assert manifest_after["salary_slip.pdf"]["sha256"] == orig_slip_sha
    assert (
        manifest_after["salary_slip.pdf"]["superseded_by_filename"]
        == "salary_slip_corrected.pdf"
    )
    assert manifest_after["salary_slip.pdf"]["superseded_fields"] == ["applicant_name"]
    assert "salary_slip_corrected.pdf" in manifest_after

    # B. Resolved historical conflict unblocks active verification status -> CONSISTENT (not HUMAN_VERIFIED)
    assert res_sum["document_verification_status"] == "CONSISTENT"
    assert res_sum["document_package"]["field_conflicts"] == {}
    assert res_sum["resolved_conflicts"]
    wf_svc = get_workflow_service()
    st_after = wf_svc.get_workflow_state(thread_id=thread_id)
    assert st_after is not None
    assert st_after.workflow.human_review_status.value == expected_review
    # Phase 3A human verification non-inheritance preserved
    assert st_after.verification.verified_fields == {}

    # C. Complete append-only audit event recorded
    audits = get_agent_execution_audit_history(application_id=app_id)
    recon_audits = [a for a in audits if a.get("agent_id") == "conflict_reconciliation"]
    assert len(recon_audits) == 1
    assert recon_audits[0]["status"] == "completed"
    assert (
        recon_audits[0]["run_id"]
        == json.loads(operation["payload_json"])["recon_run_id"]
    )
    recon_meta = json.loads(recon_audits[-1]["routing_decision"])
    assert recon_meta["application_id"] == app_id
    assert recon_meta["thread_id"] == thread_id
    assert recon_meta["field_id"] == "applicant_name"
    assert recon_meta["superseded_filename"] == "salary_slip.pdf"
    assert recon_meta["superseded_sha256"] == orig_slip_sha
    assert recon_meta["corrective_filename"] == "salary_slip_corrected.pdf"
    assert recon_meta["reviewer_username"] == "uw1"
    assert recon_meta["reviewer_role"] == "UNDERWRITER"
    assert "corrective payslip" in recon_meta["reason"]

    # D. Newly introduced conflicting document triggers CONFLICT again cleanly!
    if return_to_pending:
        reopen = tc.post(
            f"/api/v1/workflows/threads/{thread_id}/resume",
            json={
                "action": "REQUEST_ADDITIONAL_INFO",
                "decision_reason": "Reviewer needs evidence for the new pay period",
                "additional_info_request": "Please upload the December salary slip",
                "confirmed": True,
            },
            headers=_hdr(tokens["uw1"]),
        )
        assert reopen.status_code == 200, reopen.text
    slip_new_bad = _create_pdf(
        seed_dir / "salary_slip_new_bad.pdf",
        [
            "PAYSLIP FOR DECEMBER 2026",
            "Employee Name: Vikram Verma",
            "Employer: Acme FinTech Pvt Ltd",
            "Net Salary Payable: INR 85,000.00",
        ],
    )
    assert (
        tc.post(
            f"/api/v1/applicants/{app_id}/documents",
            files=[
                (
                    "files",
                    (
                        "salary_slip_new_bad.pdf",
                        slip_new_bad.read_bytes(),
                        "application/pdf",
                    ),
                )
            ],
            headers=_hdr(tokens["lo1"]),
        ).status_code
        == 201
    )
    r_rep_new = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/reprocess",
        json={"return_to_pending": False, "reason": "New slip added"},
        headers=_hdr(tokens["lo1"]),
    )
    assert r_rep_new.status_code == 200, r_rep_new.text
    assert (
        r_rep_new.json()["state_summary"]["document_verification_status"] == "CONFLICT"
    )


def test_f3ca04_unrelated_conflict_and_maker_checker_enforcement(tmp_path: Path):
    """Resolving one field does not silence an unrelated field conflict; Maker-Checker blocks initiator."""
    app = create_app()
    tc = TestClient(app)
    tokens = _seed_users_and_login(tc)

    # Create a case initiated by admin1 (Administrator) where Maker-Checker forbids admin1 from resolving it
    app_id = "APP-F3CA-04MC"
    thread_id = "wf-f3ca-04mc"
    assert (
        tc.post(
            "/api/v1/applicants",
            json=_applicant_payload(app_id, employer_name="Acme FinTech Pvt Ltd"),
            headers=_hdr(tokens["admin1"]),
        ).status_code
        == 201
    )
    seed_dir = tmp_path / "seed_mc"
    # salary_slip.pdf has BOTH wrong employee_name AND wrong employer_name
    slip_multi = _create_pdf(
        seed_dir / "salary_slip.pdf",
        [
            "TOTALLY DIFFERENT CORP",
            "PAYSLIP FOR THE MONTH OF OCTOBER 2026",
            f"Applicant ID: {app_id}",
            "Employee Name: Stranger Person",
            "Employer Name: Totally Different Corp",
            "Total Gross Earnings: 95,000.00",
            "NET SALARY PAYABLE: INR 85,000.00",
        ],
    )
    docs = [
        (
            "loan_application.pdf",
            _create_pdf(
                seed_dir / "loan_application.pdf",
                [
                    "SYNTHETIC LOAN APPLICATION FORM",
                    f"Applicant ID: {app_id}",
                    "Full Name: Aarav Sharma",
                    "Gender / Age: Male / 34 Years",
                    "Employment Type: SALARIED",
                    "Employer / Business: Acme FinTech Pvt Ltd",
                    "Declared Monthly Income: INR 85,000.00",
                    "Existing Monthly EMI: INR 5,000.00",
                    "Declared Bank Balance: INR 240,000.00",
                    "Self-Reported Credit Score: 760",
                    "Requested Amount: INR 350,000.00",
                    "Requested Tenure: 36 Months",
                ],
            ),
        ),
        (
            "identity_proof.pdf",
            _create_pdf(
                seed_dir / "identity_proof.pdf",
                [
                    "SYNTHETIC IDENTITY VERIFICATION RECORD",
                    f"Synthetic ID Ref: SYN-ID-{app_id}-33737",
                    f"Applicant ID: {app_id}",
                    "Full Legal Name: Aarav Sharma",
                ],
            ),
        ),
        ("salary_slip.pdf", slip_multi),
        (
            "bank_statement.pdf",
            _create_pdf(
                seed_dir / "bank_statement.pdf",
                [
                    "ACCOUNT STATEMENT FOR SOFTWARE EVALUATION",
                    f"Applicant ID: {app_id}",
                    "Account Holder: Aarav Sharma",
                    "Account Number: SYN-ACC-9041-APP0042-82",
                    "Statement Period: 01-Oct-2026 to 31-Oct-2026",
                    "Closing Balance: INR 240,000.00",
                ],
            ),
        ),
    ]
    assert (
        tc.post(
            f"/api/v1/applicants/{app_id}/documents",
            files=[("files", (n, p.read_bytes(), "application/pdf")) for n, p in docs],
            headers=_hdr(tokens["admin1"]),
        ).status_code
        == 201
    )
    assert (
        tc.post(
            f"/api/v1/workflows/applications/{app_id}/start",
            json={"thread_id": thread_id},
            headers=_hdr(tokens["admin1"]),
        ).status_code
        == 201
    )
    slip_fix_name_only = _create_pdf(
        seed_dir / "salary_slip_fix.pdf",
        [
            "ACME FINTECH PVT LTD",
            "PAYSLIP FOR THE MONTH OF NOVEMBER 2026",
            f"Applicant ID: {app_id}",
            "Employee Name: Aarav Sharma",
            "Employer Name: Acme FinTech Pvt Ltd",
            "Total Gross Earnings: 95,000.00",
            "NET SALARY PAYABLE: INR 85,000.00",
        ],
    )
    # Escalate as uw1, upload corrective doc as admin1 (owner), reprocess
    assert (
        tc.post(
            f"/api/v1/workflows/threads/{thread_id}/resume",
            json={
                "action": "REQUEST_ADDITIONAL_INFO",
                "decision_reason": "Need corrected slip",
                "additional_info_request": "Upload fixed slip",
                "confirmed": True,
            },
            headers=_hdr(tokens["uw1"]),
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
                        "salary_slip_fix.pdf",
                        slip_fix_name_only.read_bytes(),
                        "application/pdf",
                    ),
                )
            ],
            headers=_hdr(tokens["admin1"]),
        ).status_code
        == 201
    )
    assert (
        tc.post(
            f"/api/v1/workflows/threads/{thread_id}/reprocess",
            json={"return_to_pending": False},
            headers=_hdr(tokens["admin1"]),
        ).status_code
        == 200
    )

    # Maker-Checker blocks admin1 (application submitter & workflow initiator) from resolving conflict
    r_mc = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/conflicts/resolve",
        json={
            "superseded_filename": "salary_slip.pdf",
            "corrective_filename": "salary_slip_fix.pdf",
            "field_ids": ["applicant_name"],
            "reason": "Self-resolution attempt",
            "confirmed": True,
        },
        headers=_hdr(tokens["admin1"]),
    )
    assert r_mc.status_code == 403

    # Independent Underwriter uw1 resolves ONLY applicant_name; employer_name conflict MUST remain active!
    r_partial = tc.post(
        f"/api/v1/workflows/threads/{thread_id}/conflicts/resolve",
        json={
            "superseded_filename": "salary_slip.pdf",
            "corrective_filename": "salary_slip_fix.pdf",
            "field_ids": ["applicant_name"],
            "reason": "Resolved identity typo only",
            "confirmed": True,
        },
        headers=_hdr(tokens["uw1"]),
    )
    assert r_partial.status_code == 200, r_partial.text
    assert (
        r_partial.json()["state_summary"]["document_verification_status"] == "CONFLICT"
    )


def test_f3ca04_alembic_0006_upgrade_and_downgrade_isolated(tmp_path: Path):
    """Alembic 0006 upgrades cleanly from 0005 and preserves data across downgrade/re-upgrade."""
    import sqlite3

    from alembic.config import Config

    from alembic import command

    db_file = (tmp_path / "alembic_0006.db").resolve()
    project_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(project_root / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")

    command.upgrade(cfg, "0006_phase3c_conflict_reconciliation")
    conn = sqlite3.connect(str(db_file))
    try:
        cols = {
            r[1]
            for r in conn.execute(
                "PRAGMA table_info(application_documents);"
            ).fetchall()
        }
        assert "superseded_by_filename" in cols
        assert "superseded_fields_json" in cols
        assert "superseded_reason" in cols
    finally:
        conn.close()

    command.downgrade(cfg, "0005_phase3a_document_lifecycle")
    command.upgrade(cfg, "head")
    conn = sqlite3.connect(str(db_file))
    try:
        cols_after = {
            r[1]
            for r in conn.execute(
                "PRAGMA table_info(application_documents);"
            ).fetchall()
        }
        assert "superseded_by_filename" in cols_after
    finally:
        conn.close()


def test_independent_document_corrections_preserve_authority_in_both_upload_orders(
    tmp_path,
):
    import hashlib
    from contextlib import closing, nullcontext

    from app.database.workflow_store import open_sqlite_connection
    from app.ui.api_client import UnderwritingApiClient

    evidence = {
        "loan_application.pdf": [
            "SYNTHETIC LOAN APPLICATION FORM",
            "Full Name: Aarav Sharma",
            "Declared Monthly Income: INR 85,000.00",
            "Declared Bank Balance: INR 240,000.00",
        ],
        "identity_proof.pdf": [
            "SYNTHETIC IDENTITY VERIFICATION RECORD",
            "Full Legal Name: Aarav Sharma",
            "Synthetic ID Ref: SYN-ID-APP-DISTINCT-33737",
        ],
        "salary_slip.pdf": [
            "PAYSLIP FOR THE MONTH OF OCTOBER 2026",
            "Employee Name: Rajesh Kumar",
            "Employer Name: Acme FinTech Pvt Ltd",
            "NET SALARY PAYABLE: INR 85,000.00",
        ],
        "bank_statement.pdf": [
            "BANK ACCOUNT STATEMENT",
            "Account Holder: Aarav Sharma",
            "Closing Balance: INR 17,000.00",
        ],
        "salary_corrected.pdf": [
            "PAYSLIP FOR THE MONTH OF NOVEMBER 2026",
            "Employee Name: Aarav Sharma",
            "Employer Name: Acme FinTech Pvt Ltd",
            "NET SALARY PAYABLE: INR 85,000.00",
        ],
        "bank_corrected.pdf": [
            "BANK ACCOUNT STATEMENT",
            "Account Holder: Aarav Sharma",
            "Closing Balance: INR 240,000.00",
        ],
    }
    files = {
        name: _create_pdf(tmp_path / "fixtures" / name, lines).read_bytes()
        for name, lines in evidence.items()
    }
    hashes = {
        name: hashlib.sha256(content).hexdigest() for name, content in files.items()
    }
    corrections = (
        ("salary_slip.pdf", "salary_corrected.pdf", "applicant_name", "uw1"),
        ("bank_statement.pdf", "bank_corrected.pdf", "bank_balance", "sup1"),
    )
    expected_links = {
        source: (corrective, [field]) for source, corrective, field, _ in corrections
    }

    with TestClient(create_app()) as tc:
        tokens = _seed_users_and_login(tc)
        service = get_workflow_service()
        equivalent = []
        for index, upload_order in enumerate((corrections, corrections[::-1])):
            app_id, thread = f"APP-P5-DISTINCT-{index}", f"p5-distinct-{index}"
            app_path = f"/api/v1/applicants/{app_id}"
            thread_path = f"/api/v1/workflows/threads/{thread}"
            officer = _hdr(tokens["lo1"])
            assert (
                tc.post(
                    "/api/v1/applicants",
                    json=_applicant_payload(app_id),
                    headers=officer,
                ).status_code
                == 201
            )

            def upload(*names):
                result = tc.post(
                    f"{app_path}/documents",
                    files=[
                        ("files", (name, files[name], "application/pdf"))
                        for name in names
                    ],
                    headers=officer,
                )
                assert result.status_code == 201, result.text

            upload(
                "loan_application.pdf",
                "identity_proof.pdf",
                "salary_slip.pdf",
                "bank_statement.pdf",
            )
            start = tc.post(
                f"/api/v1/workflows/applications/{app_id}/start",
                json={"thread_id": thread},
                headers=officer,
            )
            assert start.status_code == 201, start.text
            prior = service.get_workflow_state(thread_id=thread)
            assert {"applicant_name", "bank_balance"} <= {
                item["field_id"] for item in prior.verification.discrepancies
            }
            assert start.json()["interrupted"]
            checker = UnderwritingApiClient(
                "http://testserver",
                access_token=tokens["uw1"],
                client_factory=lambda **_: nullcontext(tc),
            )
            asked = checker.resume_thread(
                thread,
                {
                    "action": "REQUEST_ADDITIONAL_INFO",
                    "decision_reason": "Two documentary disagreements.",
                    "additional_info_request": "Supply a corrected payslip and bank statement.",
                    "confirmed": True,
                },
            )
            assert asked["human_review_status"] == "ADDITIONAL_INFO_REQUESTED"

            for _, name, _, _ in upload_order:
                upload(name)
                result = tc.post(f"{thread_path}/reprocess", headers=officer, json={})
                assert result.status_code == 200, result.text
                assert (
                    result.json()["state_summary"]["document_verification_status"]
                    == "CONFLICT"
                )

            for number, (source, corrective, field, actor) in enumerate(corrections):
                body = {
                    "superseded_filename": source,
                    "corrective_filename": corrective,
                    "field_ids": [field],
                    "reason": f"Independent review of {field} evidence.",
                    "return_to_pending": number == 1,
                    "confirmed": True,
                }
                checker = UnderwritingApiClient(
                    "http://testserver",
                    access_token=tokens[actor],
                    client_factory=lambda **_: nullcontext(tc),
                )
                response = checker.resolve_document_conflict(thread, **body)
                assert response["human_review_status"] == (
                    "PENDING" if number else "ADDITIONAL_INFO_REQUESTED"
                )
                assert (
                    tc.post(
                        f"{thread_path}/conflicts/resolve",
                        json=body,
                        headers=_hdr(tokens[actor]),
                    ).status_code
                    == 409
                )
                partial = service.get_workflow_state(thread_id=thread)
                discrepancies = {
                    item["field_id"] for item in partial.verification.discrepancies
                }
                assert field not in discrepancies
                if number == 0:
                    assert "bank_balance" in discrepancies

            final = service.get_workflow_state(thread_id=thread)
            assert final.workflow.human_review_required
            assert final.fraud_investigation.proof_of_fraud_claimed is False
            assert final.decision_reasoning.final_loan_execution_authorized is False
            assert (
                final.financial_analysis.calculated_financial_ratios
                == prior.financial_analysis.calculated_financial_ratios
            )
            assert not final.verification.discrepancies
            assert (
                final.documents.extracted_fields["applicant_name"].value
                == "Aarav Sharma"
            )
            assert final.documents.extracted_fields["closing_balance"].value == 240_000
            manifest = {
                row["filename"]: row for row in list_application_documents(app_id)
            }
            assert {name: row["sha256"] for name, row in manifest.items()} == hashes
            assert {
                name: (row["superseded_by_filename"], row["superseded_fields"])
                for name, row in manifest.items()
                if row["superseded_by_filename"]
            } == expected_links

            with closing(
                open_sqlite_connection(service.orchestrator.state_db_path)
            ) as db:
                entries = db.execute(
                    "SELECT operation_id, stage, checkpoint_id, payload_json FROM document_reconciliations "
                    "WHERE application_id=? ORDER BY rowid",
                    (app_id,),
                ).fetchall()
            assert len(entries) == 2 and all(
                item["stage"] == "COMPLETE" and item["checkpoint_id"]
                for item in entries
            )
            checkpoint = {
                item["resolution_id"]: item
                for item in final.verification.resolved_conflicts
            }
            assert set(checkpoint) == {row["operation_id"] for row in entries}
            for row, (_, _, field, actor) in zip(entries, corrections):
                item = checkpoint[row["operation_id"]]
                assert item["reconciled_fields"] == [field]
                assert (
                    item["reviewer_user_id"]
                    == tc.get("/api/v1/auth/me", headers=_hdr(tokens[actor])).json()[
                        "user_id"
                    ]
                )
            audits = service.get_execution_history(thread_id=thread)
            assert (
                sum(row["agent_id"] == "conflict_reconciliation" for row in audits) == 2
            )
            equivalent.append(final.financial_analysis.calculated_financial_ratios)
        assert equivalent[0] == equivalent[1]
