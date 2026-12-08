"""Connected regressions from the Loan Officer manual acceptance audit."""

import json
import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app.agents.verification_agent import (
    DiscrepancyCategory,
    VerificationAgent,
    VerificationFinding,
    VerificationSeverity,
    VerificationStatus,
)
from app.api.main import create_app
from app.document_processing.extractor import DocumentExtractor
from app.document_processing.security import DEFAULT_MAX_FILE_SIZE_BYTES
from app.orchestration.service import get_workflow_service, reset_workflow_service
from app.ui import api_client as ui_api_client
from app.ui import services as ui_services
from app.ui.services import validate_uploaded_pdf
from app.ui.state import (
    STATE_INTAKE_DRAFT,
    STATE_INTAKE_WIZARD_STEP,
    STATE_STAGED_UPLOADS,
)
from config.settings import get_settings
from tests.test_phase3c_remediation import (
    _applicant_payload,
    _create_pdf,
    _hdr,
    _seed_users_and_login,
)
from tests.test_phase3c_remediation import _isolate_phase3c as _isolate_phase3c

ROOT = Path(__file__).resolve().parents[1]
ARJUN_ID = "APP-20261208-9059"


def _catalogue_applicant(case_id):
    catalogue = json.loads((ROOT / "data/synthetic_data/applicants.json").read_text())
    return next(record for record in catalogue if record["applicant_id"] == case_id)


def _generated_reference_fixture(tmp_path, reference=ARJUN_ID):
    copied = os.environ.get("ACCEPTANCE_REPRO_SOURCE")
    if copied and reference == ARJUN_ID:
        source = Path(copied)
        return json.loads((source / "applicant.json").read_text()), source

    source = tmp_path / "generated-reference"
    name = "Arjun Sharma"
    documents = {
        "loan_application.pdf": [
            "SYNTHETIC LOAN APPLICATION FORM",
            f"Applicant ID: {reference}",
            f"Full Name: {name}",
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
        "identity_proof.pdf": [
            "SYNTHETIC IDENTITY VERIFICATION RECORD",
            f"Applicant ID: {reference}",
            "Synthetic ID Ref: SYN-ID-02451",
            f"Full Legal Name: {name}",
        ],
        "bank_statement.pdf": [
            "ACCOUNT STATEMENT FOR SOFTWARE EVALUATION",
            f"Applicant ID: {reference}",
            f"Account Holder: {name}",
            "Account Number: SYN-ACC-9081",
            "Statement Period: 01-Oct-2026 to 31-Oct-2026",
            "Closing Balance: INR 240,000.00",
            "RECURRING LOAN EMI AUTO-DEBIT 5,000.00",
        ],
        "salary_slip.pdf": [
            "PAYSLIP FOR THE MONTH OF OCTOBER 2026",
            f"Identifier: EMP-{reference}",
            f"Employee Name: {name}",
            "Employer Name: Acme FinTech Pvt Ltd",
            "Total Gross Earnings: 95,000.00",
            "NET SALARY PAYABLE: INR 85,000.00",
        ],
    }
    for filename, lines in documents.items():
        _create_pdf(source / filename, lines)
    return _applicant_payload(reference, name=name), source


def _connected_case(client, headers, applicant, source):
    get_workflow_service(enable_llm=False, force_recreate=True)
    case_id = applicant["applicant_id"]
    created = client.post("/api/v1/applicants", json=applicant, headers=headers)
    assert created.status_code == 201, created.text
    uploaded = client.post(
        f"/api/v1/applicants/{case_id}/documents",
        headers=headers,
        files=[
            ("files", (pdf.name, pdf.read_bytes(), "application/pdf"))
            for pdf in sorted(source.glob("*.pdf"))
        ],
    )
    assert uploaded.status_code == 201, uploaded.text
    started = client.post(
        f"/api/v1/workflows/applications/{case_id}/start",
        headers=headers,
        json={"thread_id": f"wf-acceptance-{case_id}"},
    )
    assert started.status_code == 201, started.text
    thread_id = started.json()["thread_id"]
    reset_workflow_service()
    projected = client.get(f"/api/v1/workflows/threads/{thread_id}", headers=headers)
    assert projected.status_code == 200, projected.text
    state = get_workflow_service().get_workflow_state(thread_id=thread_id)
    assert state is not None
    return state, projected.json()["state_summary"]


def test_generated_reference_survives_connected_document_underwriting(
    _isolate_phase3c, tmp_path
):
    applicant, source = _generated_reference_fixture(tmp_path)
    with TestClient(create_app()) as client:
        headers = _hdr(_seed_users_and_login(client)["lo1"])
        state, summary = _connected_case(client, headers, applicant, source)
    documents = state.documents
    decision = state.decision_reasoning.decision_result
    assert len(documents.document_references) == 4
    assert documents.processing_status == "completed"
    assert not documents.documents_missing
    assert "applicant_id" not in documents.extracted_fields
    assert any(
        ref.extracted_fields["applicant_id"].value == ARJUN_ID
        for ref in documents.document_references
        if "applicant_id" in ref.extracted_fields
    )
    assert (
        "applicant_id"
        not in documents.extraction_validation_results["extraction_evaluation"][
            "missing_critical_fields"
        ]
    )
    assert summary["document_package"]["is_complete"]
    assert not any(
        item["conflict_id"] == "CONFLICT-ELIG-DOC"
        for item in decision.consistency_conflicts
    )
    assert decision.document_verification_status == "CONSISTENT"
    assert (
        summary["document_verification_status"] == decision.document_verification_status
    )
    assert summary["human_review_required"]
    assert not summary["final_loan_execution_authorized"]
    assert not summary["proof_of_fraud_claimed"]


@pytest.mark.parametrize(
    (
        "case_id",
        "eligibility",
        "verification",
        "recommendation",
        "blocking",
        "complete",
    ),
    [
        ("APP0001", "INELIGIBLE", "CONSISTENT", "REJECT", False, True),
        ("APP0002", "ELIGIBLE", "CONSISTENT", "APPROVE", False, True),
        ("APP0026", "ELIGIBLE", "CONSISTENT", "MANUAL_REVIEW", False, True),
        ("APP0006", "ELIGIBLE", "CONFLICT", "MANUAL_REVIEW", True, False),
        ("APP0011", "ELIGIBLE", "CONFLICT", "MANUAL_REVIEW", True, False),
        # Phase 1 (F-01): the declared post-loan FOIR of ~99.6% breaches the
        # 60% policy cap. The missing bank statement can only reveal further
        # obligations, so the policy REJECT stands rather than MANUAL_REVIEW.
        ("APP0016", "INELIGIBLE", "INCOMPLETE", "REJECT", False, False),
    ],
)
def test_catalogue_diagnostic_cases_through_connected_workflow(
    _isolate_phase3c,
    case_id,
    eligibility,
    verification,
    recommendation,
    blocking,
    complete,
):
    with TestClient(create_app()) as client:
        headers = _hdr(_seed_users_and_login(client)["lo1"])
        state, summary = _connected_case(
            client,
            headers,
            _catalogue_applicant(case_id),
            ROOT / "data/documents" / case_id,
        )
    decision = state.decision_reasoning.decision_result
    assert summary["eligibility"]["assessment_scope"] == "PROFILE_ONLY"
    assert decision.eligibility_status == eligibility
    assert decision.document_verification_status == verification
    assert summary["document_verification_status"] == verification
    assert decision.recommendation == recommendation
    assert state.workflow.human_review_status == "PENDING"
    assert not summary["final_loan_execution_authorized"]
    assert not summary["proof_of_fraud_claimed"]
    conflicts = [
        c
        for c in summary["consistency_conflicts"]
        if c["conflict_id"] == "CONFLICT-ELIG-DOC"
    ]
    assert bool(conflicts) is blocking
    assert summary["document_package"]["is_complete"] is complete
    if case_id == "APP0016":
        assert summary["document_package"]["documents_missing"] == ["bank_statement"]
        assert any(
            r.code == "DEC-ELIG-001" and "Post-Loan FOIR" in r.description
            for r in decision.reasons
        )
    if case_id in {"APP0006", "APP0011"}:
        field = "monthly_income" if case_id == "APP0006" else "applicant_name"
        assert field in conflicts[0]["details"]["verification_discrepancies"]


@pytest.mark.parametrize(
    ("family", "line", "reference"),
    [
        ("loan_application", "Applicant ID: APP-20261208-9A5F", "APP-20261208-9A5F"),
        ("identity_proof", "Applicant ID: APP-12AB34CD", "APP-12AB34CD"),
        ("address_proof", "Applicant Reference ID: Maker_India-42", "Maker_India-42"),
        ("employment_proof", "Applicant ID: Retail_2026-01", "Retail_2026-01"),
        ("salary_slip", "Identifier: EMP-APP-20261208-9A5F", "APP-20261208-9A5F"),
        ("income_statement", "Identifier: EMP-APP0006", "APP0006"),
        ("bank_statement", "Account Number: SYN-ACC-9041-APP0002-82", "APP0002"),
        ("loan_application", "Application ID: APP-REQ-APP0002-2026", "APP0002"),
        ("identity_proof", "Synthetic ID Ref: SYN-ID-APP0002-10747", "APP0002"),
        ("unknown", "Reference APP-12AB34CD supplied", "APP-12AB34CD"),
    ],
)
def test_reference_extraction_preserves_a_complete_token(family, line, reference):
    fields, _ = DocumentExtractor().extract_fields_with_diagnostics(
        line, family, filename="source.pdf"
    )
    extracted = fields["applicant_id"]
    assert extracted.value == reference
    assert extracted.evidence in line
    assert reference in extracted.evidence
    assert extracted.source_document == "source.pdf"
    assert extracted.page_number == 1


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("Other reference: ZX-003", None),
        ("Applicant ID: APP0001@example.test", "invalid"),
        ("Applicant ID: APP-20261208-ABCD-suffix", "invalid"),
        ("Applicant ID: APP-20261208-Z123", "invalid"),
        ("Applicant ID: APP0001\nApplicant ID: APP0002", "ambiguous"),
    ],
)
def test_bad_references_remain_distinguishable(text, status):
    fields, diagnostics = DocumentExtractor().extract_fields_with_diagnostics(
        text, "loan_application"
    )
    assert "applicant_id" not in fields
    assert diagnostics.get("applicant_id", {}).get("validation_status") == status


def test_wizard_fallback_reference_survives_connected_intake(
    _isolate_phase3c, tmp_path, monkeypatch
):
    date_prefix = ui_services.datetime.now(ui_services.timezone.utc).strftime("%Y%m%d")
    monkeypatch.setattr(
        ui_services,
        "load_applicant_catalog",
        lambda: [{"applicant_id": f"APP-{date_prefix}-ABCD"}],
    )
    with monkeypatch.context() as generator:
        generator.setattr(
            ui_services.uuid, "uuid4", lambda: SimpleNamespace(hex="abcd1234")
        )
        reference = ui_services.generate_applicant_reference()
    assert reference == "APP-ABCD1234"
    applicant, directory = _generated_reference_fixture(tmp_path, reference)
    with TestClient(create_app()) as client:
        state, summary = _connected_case(
            client, _hdr(_seed_users_and_login(client)["lo1"]), applicant, directory
        )
    assert state.identity.application_id == reference
    assert summary["document_verification_status"] == "CONSISTENT"


@pytest.mark.parametrize(
    ("identity_text", "document_name", "verification"),
    [
        ("Applicant ID: APP-20261208-9A5F", "Arjun Sharma", "CONSISTENT"),
        ("Applicant ID: APP-20261208-Z123", "Arjun Sharma", "CONSISTENT"),
        ("Applicant ID: APP0001\nApplicant ID: APP0002", "Arjun Sharma", "CONSISTENT"),
        ("", "Arjun Sharma", "CONSISTENT"),
        ("Applicant ID: APP-20261208-9A5F", "Meera Gupta", "CONFLICT"),
    ],
)
def test_document_references_do_not_drive_the_stored_decision(
    _isolate_phase3c, tmp_path, monkeypatch, identity_text, document_name, verification
):
    monkeypatch.delenv("ACCEPTANCE_REPRO_SOURCE", raising=False)
    profile, directory = _generated_reference_fixture(tmp_path)
    profile["applicant_id"] = "APP-OFFICER-CASE"
    _create_pdf(
        directory / "identity_proof.pdf",
        [
            "SYNTHETIC IDENTITY VERIFICATION RECORD",
            *identity_text.splitlines(),
            "Synthetic ID Ref: SYN-ID-02451",
            f"Full Legal Name: {document_name}",
        ],
    )
    with TestClient(create_app()) as client:
        state, summary = _connected_case(
            client, _hdr(_seed_users_and_login(client)["lo1"]), profile, directory
        )
    assert state.identity.application_id == "APP-OFFICER-CASE"
    assert (
        state.decision_reasoning.decision_result.document_verification_status
        == verification
    )
    assert summary["document_verification_status"] == verification
    assert summary["document_package"]["required_categories_present"]
    assert not summary["document_package"]["invalid_fields"]
    assert not summary["document_package"]["ambiguous_fields"]
    assert "applicant_id" not in summary["document_package"]["field_conflicts"]
    conflicts = {item["conflict_id"] for item in summary["consistency_conflicts"]}
    assert "VER-APPLICANT_ID" not in conflicts
    assert ("VER-APPLICANT_NAME" in conflicts) == (verification == "CONFLICT")
    assert summary["human_review_required"]


def test_wizard_accepts_pdfs_with_a_different_reference(
    _isolate_phase3c, tmp_path, monkeypatch
):
    monkeypatch.delenv("ACCEPTANCE_REPRO_SOURCE", raising=False)
    profile, directory = _generated_reference_fixture(tmp_path)
    draft_reference = "APP-20261208-15B3"
    with TestClient(create_app()) as client:
        _seed_users_and_login(client)
        monkeypatch.setenv("API_BASE_URL", "http://testserver")
        monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
        monkeypatch.setattr(
            ui_api_client,
            "_CUSTOM_CLIENT_FACTORY",
            lambda **kwargs: nullcontext(client),
        )
        get_settings.cache_clear()
        at = AppTest.from_file(str(ROOT / "app/main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("lo1")
        at.text_input(key="ui_login_password").set_value("lo1_pass!123")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        at.sidebar.radio(key="sidebar_nav_radio").set_value("New Application").run(
            timeout=20
        )
        at.session_state[STATE_INTAKE_DRAFT] = profile | {
            "applicant_id": draft_reference
        }
        at.session_state[STATE_INTAKE_WIZARD_STEP] = 4
        at.session_state[STATE_STAGED_UPLOADS] = [
            validate_uploaded_pdf(pdf.name, pdf.read_bytes())
            for pdf in sorted(directory.glob("*.pdf"))
        ]
        at.run(timeout=20)
        assert not at.exception
        assert all(
            "Applicant reference mismatch" not in str(node.value)
            for node in at.markdown
        )
        assert at.button(key="btn_submit_underwriting")


def test_pending_case_can_refresh_old_reference_conflict_with_the_same_pdfs(
    _isolate_phase3c, tmp_path, monkeypatch
):
    profile, directory = _generated_reference_fixture(tmp_path)
    original = VerificationAgent._run_deterministic_verification

    def simulate_old_reference_check(self, **kwargs):
        output = original(self, **kwargs)
        message = (
            "The applicant reference in the evidence differs from the application."
        )
        output[0].append(
            VerificationFinding(
                field_id="applicant_id",
                finding_status=VerificationStatus.INCONSISTENT,
                discrepancy_category=DiscrepancyCategory.IDENTITY,
                severity=VerificationSeverity.HIGH,
                origin="DETERMINISTIC",
                explanation=message,
                human_review_required=True,
            )
        )
        output[3].append({"field_id": "applicant_id", "explanation": message})
        output[4].append(message)
        return output

    with TestClient(create_app()) as client:
        tokens = _seed_users_and_login(client)
        headers = _hdr(tokens["lo1"])
        with monkeypatch.context() as old_policy:
            old_policy.setattr(
                VerificationAgent,
                "_run_deterministic_verification",
                simulate_old_reference_check,
            )
            _, summary = _connected_case(client, headers, profile, directory)
        assert summary["document_verification_status"] == "CONFLICT"

        monkeypatch.setenv("API_BASE_URL", "http://testserver")
        monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
        monkeypatch.setattr(
            ui_api_client,
            "_CUSTOM_CLIENT_FACTORY",
            lambda **kwargs: nullcontext(client),
        )
        get_settings.cache_clear()
        at = AppTest.from_file(str(ROOT / "app/main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value("lo1")
        at.text_input(key="ui_login_password").set_value("lo1_pass!123")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Underwriting Results").run(
            timeout=20
        )
        at.selectbox(key="results_app_selector").select(ARJUN_ID).run(timeout=20)
        refresh_key = f"results_refresh_reference_{ARJUN_ID}"
        at.button(key=refresh_key).click().run(timeout=20)
        assert not at.exception
        assert refresh_key not in {button.key for button in at.button}
        assert any("Evaluation refreshed" in node.value for node in at.info)
        assert {"Workflow and audit", "Evaluation details"} <= {
            expander.label for expander in at.expander
        }

        thread_id = f"wf-acceptance-{ARJUN_ID}"
        updated = client.get(f"/api/v1/workflows/threads/{thread_id}", headers=headers)
        assert updated.status_code == 200
        data = updated.json()
        assert data["state_summary"]["document_verification_status"] == "CONSISTENT"
        assert data["state_summary"]["reprocessed_documents_count"] == 0
        assert data["thread"]["human_review_status"] == "PENDING"
        assert not data["final_loan_execution_authorized"]


def test_upload_limit_matches_intake_and_api(_isolate_phase3c, tmp_path):
    case_id = "APP-SIZE-CHECK"
    source = _create_pdf(
        tmp_path / "size.pdf", ["Synthetic loan application form"]
    ).read_bytes()
    with TestClient(create_app()) as client:
        headers = _hdr(_seed_users_and_login(client)["lo1"])
        created = client.post(
            "/api/v1/applicants", headers=headers, json=_applicant_payload(case_id)
        )
        assert created.status_code == 201
        for offset, accepted in [(-1, True), (0, True), (1, False)]:
            size = DEFAULT_MAX_FILE_SIZE_BYTES + offset
            pdf = source + b" " * (size - len(source))
            filename = f"size-{size}.pdf"
            validated = validate_uploaded_pdf(filename, pdf)
            response = client.post(
                f"/api/v1/applicants/{case_id}/documents",
                headers=headers,
                files={"files": (filename, pdf, "application/pdf")},
            )
            assert (validated["status"] == "VALID") is accepted
            assert (response.status_code == 201) is accepted
            if not accepted:
                assert "25 MiB" in str(validated)
                assert "25 MiB" in response.text


@pytest.mark.parametrize("username", ["lo1", "uw1", "sup1", "admin1"])
def test_connected_role_aware_review_navigation(
    _isolate_phase3c, tmp_path, monkeypatch, username
):
    profile, directory = _generated_reference_fixture(tmp_path)
    with TestClient(create_app()) as client:
        tokens = _seed_users_and_login(client)
        _connected_case(client, _hdr(tokens["lo1"]), profile, directory)
        monkeypatch.setenv("API_BASE_URL", "http://testserver")
        monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
        monkeypatch.setattr(
            ui_api_client,
            "_CUSTOM_CLIENT_FACTORY",
            lambda **kwargs: nullcontext(client),
        )
        get_settings.cache_clear()
        at = AppTest.from_file(str(ROOT / "app/main.py")).run(timeout=20)
        at.text_input(key="ui_login_username").set_value(username)
        at.text_input(key="ui_login_password").set_value(f"{username}_pass!123")
        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        at.sidebar.radio(key="sidebar_nav_radio").set_value("Underwriting Results").run(
            timeout=20
        )
        at.selectbox(key="results_app_selector").select(ARJUN_ID).run(timeout=20)
        assert not at.exception
        markup = "\n".join(str(node.value) for node in at.markdown)
        assert "Awaiting human review" in markup
        assert "Not Run" not in markup
        at.button(key=f"results_goto_review_queue_{ARJUN_ID}").click().run(timeout=20)
        assert not at.exception
        expected = (
            "Application Details" if username == "lo1" else "Underwriter Review Queue"
        )
        assert at.sidebar.radio(key="sidebar_nav_radio").value == expected
        if username == "lo1":
            at.sidebar.radio(key="sidebar_nav_radio").set_value("Document Review").run(
                timeout=20
            )
            assert "docs_goto_upload" not in {button.key for button in at.button}
            assert not at.exception
            at.sidebar.radio(key="sidebar_nav_radio").set_value("New Application").run(
                timeout=20
            )
            at.session_state[STATE_INTAKE_WIZARD_STEP] = 3
            at.run(timeout=20)
            upload = at.get("file_uploader")[0].proto
            assert upload.max_upload_size_mb == 25
            assert "25 MiB" in upload.label
