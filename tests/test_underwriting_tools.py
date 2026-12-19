"""Tests for the Case page underwriting tools.

1. "Why this verdict" explainer built from recorded attributions.
2. Document viewer: field mismatch flags and the server-side page preview.
3. What-if simulator: same engines as the agents, baseline reproduces the run.
4. Officer override of the AI verdict: reason rule on every write path.
5. PDF decision report.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Dict

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.database import init_db
from app.database.audit import save_underwriting_run
from app.decision.decision_agent import DecisionReasoningAgent
from app.decision.explainer import DOCUMENTS_FACTOR_ID, explain_verdict
from app.decision.what_if import Scenario, compare, evaluate_scenario
from app.document_processing.field_mismatch import count_flags, document_field_rows
from app.document_processing.page_preview import (
    DocumentPreviewError,
    render_page,
    resolve_document_path,
)
from app.eligibility.evaluator import EligibilityEvaluator
from app.orchestration.orchestrator import UnderwritingOrchestrator
from app.reports.decision_report import build_decision_report, report_filename
from app.review.override import (
    OVERRIDE_MIN_REASON_LENGTH,
    OverrideReasonError,
    annotate_review_event,
    is_ai_override,
    validate_override_reason,
)
from app.review.service import (
    InvalidReviewSubmissionError,
    submit_human_review,
)
from app.schemas.applicant import Applicant
from app.ui.case_tools import factor_bars_html, fields_table_html, override_target
from config.settings import get_settings
from tests.dossier_fixtures import enroll_catalogue

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_PDF = ROOT / "data" / "documents" / "APP0002" / "loan_application.pdf"

RECORD = {
    "applicant_id": "APP9605",
    "name": "Priya Kulkarni",
    "age": 34,
    "employment_type": "Salaried",
    "employment_years": 8.0,
    "monthly_income": 125000.0,
    "existing_emi": 8000.0,
    "loan_amount": 1500000.0,
    "loan_tenure": 60,
    "credit_score": 790,
    "bank_balance": 420000.0,
    "monthly_expenses": 30000.0,
    "number_of_dependents": 1,
}

# Shape of a recorded case context (values from the APP9605 demo run).
CTX = {
    "application_id": "APP9605",
    "run_id": "RUN-test",
    "recommendation": "MANUAL_REVIEW",
    "risk_score": 32.99,
    "risk_category": "LOW",
    "eligibility_status": "ELIGIBLE",
    "document_verification_status": "CONFLICT",
    "fraud_status": "HIGH",
    "blocking_factors": [
        "Cross-document discrepancy (ANOM-INC-001): Income discrepancy detected.",
    ],
    "positive_factors": ["All profile eligibility criteria satisfied."],
    "consistency_conflicts": [
        {
            "conflict_id": "VER-MONTHLY_INCOME",
            "severity": "BLOCKING",
            "description": "Declared monthly income (125,000.00) differs beyond 15% "
            "tolerance from: APP9605_bank_statement.pdf=98,000.00 (diff=21.6%); "
            "APP9605_salary_slip.pdf=98,000.00 (diff=21.6%).",
        },
        {
            "conflict_id": "VER-APPLICANT_NAME",
            "severity": "BLOCKING",
            "description": "Declared name diverged from: APP9605_salary_slip.pdf.",
        },
    ],
    "risk": {
        "method": "ML_RANDOM_FOREST",
        "risk_score": 32.99,
        "risk_category": "LOW",
        "local_attributions": {
            "credit_score": -12.05,
            "loan_amount": -0.6,
            "existing_emi": 0.54,
            "dti_ratio": 0.52,
            "monthly_income": 0.01,
        },
        "documentary_basis": {
            "risk_score": 51.26,
            "risk_category": "MEDIUM",
            "score_delta": 18.27,
            "substituted_fields": {
                "monthly_income": "APP9605_bank_statement.pdf",
                "credit_score": "unverified (set to training median)",
            },
            "documentary_values": {"monthly_income": 98000.0},
        },
    },
    "eligibility": {
        "post_loan_dti_ratio": 32.19,
        "max_eligible_amount": 3117163.42,
        "rule_results": [
            {
                "rule_id": "MIN_AGE",
                "rule_name": "Minimum Age Requirement",
                "status": "PASS",
                "actual_value": "34 years",
                "expected_value": ">= 21 years",
            },
            {
                "rule_id": "MAX_POST_LOAN_DTI",
                "rule_name": "Post-Loan FOIR Cap",
                "status": "FAIL",
                "actual_value": "71%",
                "expected_value": "<= 60%",
            },
        ],
    },
    "document_package": {
        "invalid_fields": {},
        "ambiguous_fields": {},
        "field_conflicts": {},
        "documents_found": [
            {
                "filename": "APP9605_salary_slip.pdf",
                "document_type": "salary_slip",
                "page_count": 1,
                "extracted_fields": {
                    "net_salary": {"field_name": "net_salary", "value": "98000.0"},
                    "employee_name": {
                        "field_name": "employee_name",
                        "value": "Priya K",
                    },
                    "designation": {"field_name": "designation", "value": "Analyst"},
                },
            },
            {
                "filename": "APP9605_loan_application.pdf",
                "document_type": "loan_application",
                "extracted_fields": {
                    "monthly_income": {
                        "field_name": "monthly_income",
                        "value": "125000.0",
                    }
                },
            },
            {
                "filename": "APP9605_identity_proof.pdf",
                "document_type": "identity_proof",
                "extracted_fields": {
                    "applicant_name": {
                        "field_name": "applicant_name",
                        "value": "Priya Kulkarni",
                    }
                },
            },
        ],
    },
}


# ---------------------------------------------------------------------------
# 1. Why this verdict
# ---------------------------------------------------------------------------


def test_explainer_uses_recorded_attributions_and_documentary_delta():
    exp = explain_verdict(CTX)
    assert exp is not None
    by_id = {f.factor_id: f for f in exp.factors}
    # Values come straight from the run; noise below 0.05 points is dropped.
    assert by_id["credit_score"].points == -12.05
    assert by_id["credit_score"].direction == "lowers risk"
    assert "monthly_income" not in by_id
    doc = by_id[DOCUMENTS_FACTOR_ID]
    assert doc.points == 18.27 and doc.source == "documents"
    assert "monthly income" in doc.detail
    # Largest effect first.
    assert [f.factor_id for f in exp.factors][:2] == [
        DOCUMENTS_FACTOR_ID,
        "credit_score",
    ]


def test_explainer_verdict_drivers_list_blocking_factors_and_failed_rules():
    exp = explain_verdict(CTX)
    assert exp.verdict_drivers[0].startswith("Cross-document discrepancy")
    assert any("Post-Loan FOIR Cap" in d for d in exp.verdict_drivers)
    # Field conflicts restate the blocking factors, so they are not repeated.
    assert not any("tolerance" in d for d in exp.verdict_drivers)
    assert exp.supporting == ["All profile eligibility criteria satisfied."]


def test_explainer_falls_back_to_conflicts_and_notes_missing_attributions():
    ctx = {
        "recommendation": "REJECT",
        "risk": {"method": "BASELINE_WEIGHTED"},
        "consistency_conflicts": CTX["consistency_conflicts"],
    }
    exp = explain_verdict(ctx)
    assert exp.factors == [] and "baseline" in exp.note
    assert any("tolerance" in d for d in exp.verdict_drivers)
    assert explain_verdict(None) is None


def test_factor_bars_html_scales_to_largest_and_escapes():
    exp = explain_verdict(CTX)
    html = factor_bars_html(exp)
    assert "width:50.0%" in html  # the largest bar fills its half
    assert html.count('class="uwt-row"') == len(exp.factors)
    assert "<script" not in factor_bars_html(
        explain_verdict(
            {"risk": {"local_attributions": {"<script>x": 3.0}}, "recommendation": "X"}
        )
    )


# ---------------------------------------------------------------------------
# 2. Document viewer
# ---------------------------------------------------------------------------


def test_field_rows_flag_only_fields_the_verifier_contradicted_in_that_file():
    pkg = CTX["document_package"]
    slip, form, ident = pkg["documents_found"]
    rows = {
        r["field"]: r
        for r in document_field_rows(slip, RECORD, CTX["consistency_conflicts"], pkg)
    }
    assert rows["net_salary"]["status"] == "mismatch"
    assert rows["net_salary"]["form_value"] == "₹125,000"
    assert rows["employee_name"]["status"] == "mismatch"
    assert rows["employee_name"]["form_value"] == "Priya Kulkarni"
    assert rows["designation"]["status"] == "ok"
    # Flagged rows come first.
    ordered = document_field_rows(slip, RECORD, CTX["consistency_conflicts"], pkg)
    assert ordered[-1]["field"] == "designation"
    # The form repeats the declaration; the identity proof is not named.
    assert (
        count_flags(
            document_field_rows(form, RECORD, CTX["consistency_conflicts"], pkg)
        )
        == 0
    )
    assert (
        count_flags(
            document_field_rows(ident, RECORD, CTX["consistency_conflicts"], pkg)
        )
        == 0
    )


def test_field_rows_report_invalid_fields_and_table_marks_them_red():
    doc = {
        "filename": "a.pdf",
        "extracted_fields": {
            "closing_balance": {
                "value": "-5",
                "validation_status": "invalid",
                "validation_message": "Negative",
            }
        },
    }
    rows = document_field_rows(doc, RECORD, [], {"invalid_fields": {}})
    assert rows[0]["status"] == "invalid" and rows[0]["note"] == "Negative"
    html = fields_table_html(rows)
    assert 'class="bad"' in html and "₹-5" in html


def test_page_preview_renders_png_and_refuses_paths_outside_the_folder(tmp_path):
    folder = tmp_path / "APP1"
    folder.mkdir()
    (folder / "doc.pdf").write_bytes(SAMPLE_PDF.read_bytes())
    path = resolve_document_path(str(tmp_path), "APP1", "doc.pdf")
    preview = render_page(path, 1)
    assert preview.png.startswith(b"\x89PNG") and preview.page_count >= 1
    for bad in ("../APP1/doc.pdf", "doc.txt", ".hidden.pdf", "missing.pdf"):
        with pytest.raises(DocumentPreviewError):
            resolve_document_path(str(tmp_path), "APP1", bad)
    os.symlink(SAMPLE_PDF, folder / "link.pdf")
    with pytest.raises(DocumentPreviewError):
        resolve_document_path(str(tmp_path), "APP1", "link.pdf")
    with pytest.raises(DocumentPreviewError):
        render_page(path, 99)


# ---------------------------------------------------------------------------
# 3. What-if simulator
# ---------------------------------------------------------------------------


def test_what_if_baseline_reproduces_the_agents_eligibility_and_risk():
    base = evaluate_scenario(RECORD)
    elig = EligibilityEvaluator().evaluate_applicant(
        Applicant.model_validate(RECORD), profile_only=True
    )
    assert base.post_loan_foir == round(elig.post_loan_dti_ratio, 2)
    assert base.emi == round(elig.proposed_emi, 2)
    assert base.risk_method == "ML_RANDOM_FOREST"
    assert base.risk_score == 32.99  # the score recorded for this applicant's run


def test_what_if_lower_income_raises_foir_and_can_fail_policy():
    cmp = compare(
        RECORD, Scenario(loan_amount=3_000_000, loan_tenure=36, monthly_income=60_000)
    )
    assert cmp.changed
    assert cmp.scenario.emi > cmp.baseline.emi
    assert cmp.foir_delta > 0 and cmp.scenario.over_foir_cap
    assert cmp.scenario.eligibility_status == "INELIGIBLE"
    assert "MAX_POST_LOAN_DTI" in cmp.scenario.rules_failed
    same = compare(RECORD, Scenario(1_500_000, 60, 125_000))
    assert not same.changed and same.risk_delta == 0 and same.emi_delta == 0


def test_what_if_rejects_out_of_range_inputs():
    with pytest.raises(ValueError):
        evaluate_scenario(RECORD, Scenario(1_000_000, 2, 100_000))
    with pytest.raises(ValueError):
        evaluate_scenario(RECORD, Scenario(0, 60, 100_000))


# ---------------------------------------------------------------------------
# 4. Override the AI verdict
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ai,human,expected",
    [
        ("REJECT", "APPROVE", True),
        ("APPROVE", "REJECT", True),
        ("RECOMMEND_REJECTION", "APPROVE", True),  # LangGraph vocabulary
        ("RECOMMEND_APPROVAL", "REJECT", True),
        ("REJECT", "REJECT", False),
        ("MANUAL_REVIEW", "APPROVE", False),
        ("RECOMMEND_MANUAL_REVIEW", "REJECT", False),
        ("REJECT", None, False),
    ],
)
def test_is_ai_override(ai, human, expected):
    assert is_ai_override(ai, human) is expected
    assert (
        annotate_review_event(
            {"original_ai_recommendation": ai, "human_decision": human}
        )["is_ai_override"]
        is expected
    )


def test_override_reason_rule():
    short = "x" * (OVERRIDE_MIN_REASON_LENGTH - 1)
    with pytest.raises(OverrideReasonError):
        validate_override_reason("REJECT", "APPROVE", short)
    with pytest.raises(OverrideReasonError):
        validate_override_reason("RECOMMEND_APPROVAL", "REJECT", "   " + short + "   ")
    validate_override_reason("REJECT", "APPROVE", "y" * OVERRIDE_MIN_REASON_LENGTH)
    # Not an override: the normal 5-character minimum applies elsewhere.
    validate_override_reason("REJECT", "REJECT", "ok ok")
    validate_override_reason("MANUAL_REVIEW", "APPROVE", "ok ok")
    validate_override_reason("REJECT", "START_REVIEW", "ok ok")
    assert override_target("RECOMMEND_REJECTION") == "APPROVE"
    assert override_target("MANUAL_REVIEW") is None


@pytest.fixture
def review_db(tmp_path, monkeypatch):
    db_file = tmp_path / "override.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "false")
    get_settings.cache_clear()
    init_db()
    enroll_catalogue(db_file)
    yield db_file
    get_settings.cache_clear()


def _seed_run(app_id: str) -> tuple[str, str]:
    analysis = UnderwritingOrchestrator().process(app_id)
    decision = DecisionReasoningAgent().evaluate(analysis)
    return (
        save_underwriting_run(analysis, decision, execution_time_ms=1.0),
        decision.recommendation.value,
    )


def test_review_service_requires_reason_for_override_and_records_it(review_db):
    run_id, ai = _seed_run("APP0002")
    assert ai == "APPROVE"
    base = {
        "source_run_id": run_id,
        "application_id": "APP0002",
        "action": "REJECT",
        "reviewer_id": "uw_test",
        "confirmed": True,
    }
    with pytest.raises(InvalidReviewSubmissionError, match="overrides the AI"):
        submit_human_review({**base, "decision_reason": "Too risky"})
    saved = submit_human_review(
        {**base, "decision_reason": "Employer letter shows a pending layoff notice."}
    )
    assert saved["human_decision"] == "REJECT"
    assert saved["original_ai_recommendation"] == "APPROVE"
    assert saved["is_ai_override"] is True


def test_review_service_keeps_short_reasons_for_agreeing_decisions(review_db):
    run_id, ai = _seed_run("APP0002")
    saved = submit_human_review(
        {
            "source_run_id": run_id,
            "application_id": "APP0002",
            "action": "APPROVE",
            "reviewer_id": "uw_test",
            "decision_reason": "Agree",
            "confirmed": True,
        }
    )
    assert saved["is_ai_override"] is False


# ---------------------------------------------------------------------------
# 2b. Page preview API (RBAC)
# ---------------------------------------------------------------------------


@pytest.fixture
def api(tmp_path, monkeypatch):
    from app.api.dependencies import reset_auth_service, reset_workflow_service
    from app.api.routes import documents as docs_route
    from app.auth.service import reset_engine

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'api.db'}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(tmp_path / "ck.db"))
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(tmp_path / "docs"))
    monkeypatch.setattr(docs_route, "DOCUMENTS_BASE_DIR", str(tmp_path / "docs"))
    get_settings.cache_clear()
    reset_engine()
    reset_auth_service()
    reset_workflow_service()
    from app.api.main import create_app

    client = TestClient(create_app())
    yield client
    get_settings.cache_clear()
    reset_engine()
    reset_workflow_service()
    reset_auth_service()


def _token(client: TestClient, admin: str, username: str, role: str) -> str:
    h = {"Authorization": f"Bearer {admin}"}
    r = client.post(
        "/api/v1/users",
        json={
            "username": username,
            "full_name": username,
            "email": f"{username}@example.com",
            "password": "StrongPass123!",
            "role": role,
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    r = client.post(
        "/api/v1/auth/login", json={"username": username, "password": "StrongPass123!"}
    )
    return r.json()["access_token"]


def test_document_page_api_renders_png_with_document_access_rules(api):
    from app.api.dependencies import get_auth_service

    get_auth_service().seed_default_admin()
    admin = api.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": get_settings().default_admin_password},
    ).json()["access_token"]
    officer = _token(api, admin, "off_a", "LOAN_OFFICER")
    other = _token(api, admin, "off_b", "LOAN_OFFICER")
    uw = _token(api, admin, "uw_a", "UNDERWRITER")
    H = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731

    app_id = "APP-PREVIEW-1"
    payload: Dict = {**RECORD, "applicant_id": app_id}
    payload.pop("monthly_expenses")
    payload.pop("number_of_dependents")
    assert (
        api.post("/api/v1/applicants", json=payload, headers=H(officer)).status_code
        == 201
    )
    up = api.post(
        f"/api/v1/applicants/{app_id}/documents",
        files=[
            (
                "files",
                ("loan_application.pdf", SAMPLE_PDF.read_bytes(), "application/pdf"),
            )
        ],
        headers=H(officer),
    )
    assert up.status_code == 201, up.text

    url = f"/api/v1/applicants/{app_id}/documents/loan_application.pdf/pages/1"
    for token in (officer, uw):
        r = api.get(url, headers=H(token))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["page"] == 1 and body["page_count"] >= 1
        assert base64.b64decode(body["image_png_base64"]).startswith(b"\x89PNG")
    assert api.get(url, headers=H(other)).status_code == 403
    assert api.get(url).status_code == 401
    assert (
        api.get(url.replace("/pages/1", "/pages/9"), headers=H(uw)).status_code == 404
    )
    bad = f"/api/v1/applicants/{app_id}/documents/..%2F..%2Fsecret.pdf/pages/1"
    assert api.get(bad, headers=H(uw)).status_code == 404


# ---------------------------------------------------------------------------
# 5. PDF decision report
# ---------------------------------------------------------------------------


def test_decision_report_pdf_contains_the_case_explanation_and_override():
    summary = {
        "human_decision": "APPROVE",
        "human_review_status": "APPROVED",
        "application_review_history": [
            {
                "review_timestamp": "2026-12-13T19:40:00+00:00",
                "reviewer_username": "uw_a",
                "reviewer_role": "UNDERWRITER",
                "action": "APPROVE",
                "human_decision": "APPROVE",
                "original_ai_recommendation": "RECOMMEND_REJECTION",
                "decision_reason": "Salary letter confirms the declared income.",
            }
        ],
    }
    ctx = {**CTX, "recommendation": "REJECT"}
    pdf = build_decision_report(
        record=RECORD, ctx=ctx, case_summary=summary, generated_by="uw_a (Underwriter)"
    )
    assert pdf.startswith(b"%PDF")
    text = "".join(page.get_text() for page in pymupdf.open(stream=pdf, filetype="pdf"))
    for expected in (
        "Underwriting decision report",
        "APP9605",
        "Why this verdict",
        "Document mismatches",
        "Credit score (self-declared)",
        "+18.3",
        "Post-Loan FOIR Cap",
        "Form vs documents",
        "INR 98,000",
        "(overrides the AI)",
        "Approve (override)",
        "Salary letter confirms the declared income.",
        "uw_a (Underwriter)",
    ):
        assert expected in text, expected
    assert report_filename("APP/../9605") == "decision-report-APP9605.pdf"


def test_decision_report_without_review_or_attributions():
    ctx = {"application_id": "APP1", "recommendation": "MANUAL_REVIEW", "risk": {}}
    pdf = build_decision_report(record={"applicant_id": "APP1"}, ctx=ctx)
    text = "".join(p.get_text() for p in pymupdf.open(stream=pdf, filetype="pdf"))
    assert "No human review recorded yet." in text
    assert "No per-applicant attributions" in text


# ---------------------------------------------------------------------------
# Case page (Streamlit AppTest, local mode)
# ---------------------------------------------------------------------------


def test_case_page_shows_tools_and_records_an_override(review_db):
    from streamlit.testing.v1 import AppTest

    from app.database.applications import save_submitted_application
    from app.database.reviews import get_human_review_events
    from app.ui.state import STATE_CURRENT_PAGE
    from tests.ui_nav import open_case

    run_id, ai = _seed_run("APP0002")
    assert ai == "APPROVE"
    record = UnderwritingOrchestrator().load_applicant("APP0002")
    save_submitted_application(
        applicant=record, application_status="UNDERWRITTEN", latest_run_id=run_id
    )

    at = AppTest.from_file(str(ROOT / "app" / "main.py")).run(timeout=30)
    assert not at.exception
    at.session_state[STATE_CURRENT_PAGE] = "Application Details"
    open_case(at, "APP0002").run(timeout=30)
    assert not at.exception
    markdown = " ".join(str(m.value) for m in at.markdown)
    for title in ("Why this verdict", "Document viewer", "What-if simulator"):
        assert title in markdown, title
    assert "Override the AI verdict" in markdown

    # What-if: lowering income recomputes without touching the case.
    at.slider(key="uwt_wi_APP0002_income").set_value(20000).run(timeout=30)
    assert not at.exception
    assert "Ineligible" in " ".join(str(m.value) for m in at.markdown)
    at.button(key="uwt_wi_APP0002_reset").click().run(timeout=30)
    assert not at.exception
    assert at.slider(key="uwt_wi_APP0002_income").value == int(record.monthly_income)

    key = f"uwt_ovr_APP0002_{run_id}"
    at.text_area(key=f"{key}_reason").set_value("Too short")
    at.checkbox(key=f"{key}_confirm").set_value(True).run(timeout=30)
    assert at.button(key=f"{key}_submit").disabled
    at.text_area(key=f"{key}_reason").set_value(
        "Employer confirmed a pending layoff notice for the applicant."
    ).run(timeout=30)
    at.button(key=f"{key}_submit").click().run(timeout=30)
    assert not at.exception
    events = get_human_review_events(source_run_id=run_id)
    assert len(events) == 1
    assert events[0]["human_decision"] == "REJECT"
    assert events[0]["original_ai_recommendation"] == "APPROVE"
    assert events[0]["is_ai_override"] is True
    assert "AI override" in (events[0]["comments"] or "")
