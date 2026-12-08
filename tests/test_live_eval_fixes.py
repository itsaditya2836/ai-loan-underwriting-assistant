"""Regression tests for the fixes found by the three-applicant live evaluation.

* Advisory outages never change the deterministic recommendation.
* LLM advice that is not grounded in the evidence is withheld.
* HIGH identity/income contradictions plus documentary ineligibility recommend decline.
* Self-declared-only fields are not reported as cross-source verified.
* The UI leads with documentary figures when they diverge from the declared ones.

The end-to-end cases reuse scripts/evaluate_three_applicants.py offline (no network).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from app.agents.advisory_grounding import grounding_issues, open_discrepancy_fields
from app.llm.exceptions import ServiceUnavailableError
from app.ui.components import documentary_divergence
from scripts import evaluate_three_applicants as three

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    import app.api.routes.documents as documents_route
    from config.settings import get_settings

    (tmp_path / "models").mkdir()
    for name in ("risk_model.joblib", "risk_model_metadata.json"):
        shutil.copyfile(ROOT / "models" / name, tmp_path / "models" / name)
    monkeypatch.chdir(tmp_path)
    for name in ("DATABASE_URL", "DOCUMENTS_BASE_DIR", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(
        documents_route, "DOCUMENTS_BASE_DIR", documents_route.DOCUMENTS_BASE_DIR
    )
    yield tmp_path.resolve()
    get_settings.cache_clear()


def _codes(result):
    return [reason["code"] for reason in result["reasons"]]


def _run(code, workspace, live=False):
    return three.run_case(code, three.CASES[code], workspace / code, live)


# --- End-to-end outcomes -----------------------------------------------------


def test_clean_applicant_is_recommended_for_approval(workspace):
    result = _run("A", workspace)
    assert result["recommendation"] == "APPROVE"
    assert not result["discrepancies"] and not result["fraud_flags"]
    assert any("Self-declared only" in r for r in result["outstanding_review"])
    assert not any(
        "credit_score" in r and "Cross-source agreement" in r
        for r in result["outstanding_review"]
    )


def test_single_income_mismatch_goes_to_manual_review(workspace):
    result = _run("B", workspace)
    assert result["recommendation"] == "MANUAL_REVIEW"
    assert [d["field_id"] for d in result["discrepancies"]] == ["monthly_income"]
    assert "DEC-ANOM-004" not in _codes(result)


def test_contradicted_and_documentarily_ineligible_applicant_is_declined(workspace):
    result = _run("C", workspace)
    assert result["recommendation"] == "REJECT"
    assert _codes(result)[0] == "DEC-ANOM-004"
    fields = {d["field_id"] for d in result["discrepancies"]}
    assert {
        "applicant_name",
        "monthly_income",
        "existing_emi",
        "bank_balance",
    } <= fields
    assert "INTEG-PLAUS-001" in {f["rule"] for f in result["fraud_flags"]}


def test_advisory_outage_does_not_change_the_recommendation(workspace, monkeypatch):
    from app.llm.gemini_provider import GeminiProvider

    def unavailable(self, *_args, **_kwargs):
        raise ServiceUnavailableError("gemini", "Synthetic outage", model="m")

    monkeypatch.setattr(GeminiProvider, "_invoke_structured", unavailable)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyntheticOutageKey0000")
    result = _run("A", workspace, live=True)
    assert result["llm_requests"], "advisory calls should have been attempted"
    assert all(not call["ok"] for call in result["llm_requests"])
    assert result["recommendation"] == "APPROVE"
    assert "DEC-SYS-003" not in _codes(result)
    assert all(row["status"] != "partial" for row in result["agents"].values())


# --- Grounding ---------------------------------------------------------------


def test_reassuring_advice_that_ignores_discrepancies_is_flagged():
    issues = grounding_issues(
        [
            "The applicant demonstrates consistent repayment behavior.",
            "No significant material uncertainty identified.",
        ],
        open_fields=["monthly_income", "existing_emi"],
    )
    text = " ".join(issues)
    assert "repayment history" in text
    assert "no material uncertainty" in text
    assert "does not mention the open discrepancies" in text


def test_grounded_advice_passes():
    assert (
        grounding_issues(
            ["Declared income is 25% above the payslip; confirm the salary."],
            open_fields=["monthly_income"],
        )
        == []
    )
    assert grounding_issues(["A bureau report confirms 790."], open_fields=[]) == [
        "it refers to a credit bureau report, which the system does not have"
    ]
    assert (
        grounding_issues(
            ["Verify the credit score against a bureau report."], open_fields=[]
        )
        == []
    )


def test_open_discrepancy_fields_deduplicates():
    assert open_discrepancy_fields(
        [{"field_id": "monthly_income"}, {"field_id": "monthly_income"}, {}]
    ) == ["monthly_income"]


# --- UI ----------------------------------------------------------------------


def test_divergence_banner_leads_with_documentary_figures():
    ctx = {
        "eligibility_status": "ELIGIBLE",
        "risk_category": "LOW",
        "eligibility": {
            "status": "ELIGIBLE",
            "documentary_status": "INELIGIBLE",
            "documentary_dti_ratio": 58.4,
            "documentary_rules_failed": ["MAX_DTI_RATIO"],
        },
        "risk": {
            "documentary_basis": {
                "risk_category": "MEDIUM",
                "risk_score": 47.0,
                "score_delta": 22.0,
                "substituted_fields": {"monthly_income": "bank_statement.pdf"},
            }
        },
    }
    view = documentary_divergence(ctx)
    assert view["doc_status"] == "INELIGIBLE" and view["doc_risk_category"] == "MEDIUM"
    assert "MAX_DTI_RATIO" in view["text"] and "monthly_income" in view["text"]


def test_no_banner_when_documents_agree():
    ctx = {
        "eligibility_status": "ELIGIBLE",
        "risk_category": "LOW",
        "eligibility": {"status": "ELIGIBLE", "documentary_status": "ELIGIBLE"},
        "risk": {
            "documentary_basis": {
                "risk_category": "LOW",
                "score_delta": 0.0,
                "substituted_fields": {},
            }
        },
    }
    assert documentary_divergence(ctx) is None
