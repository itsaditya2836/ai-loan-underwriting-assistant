"""APP9605 live test: strong profile, financial-only document mismatches.

The recommendation (MANUAL_REVIEW) was right; these tests pin the display and
wording fixes made after the review of Aditya's screenshots.
"""

from __future__ import annotations

from app.agents.decision_agent import _risk_scores_line
from app.agents.risk_agent import CreditRiskAgent
from app.schemas.applicant import RiskResult
from app.ui.components import documentary_divergence, documentary_field_split
from app.ui.viewmodels import applicant_facts, reason_code_label, top_reasons
from tests.test_live_eval_fixes import workspace  # noqa: F401  (fixture)

_DOC_BASIS = {
    "scoring_basis": "DOCUMENTARY",
    "risk_score": 51.26,
    "risk_category": "MEDIUM",
    "score_delta": 18.27,
    "tier_changed": True,
    "tier_worse": True,
    "substituted_fields": {
        "monthly_income": "bank_statement.pdf",
        "existing_emi": "bank_statement.pdf",
        "bank_balance": "bank_statement.pdf",
        "credit_score": "unverified (set to training median)",
    },
    "documentary_values": {
        "monthly_income": 98000.0,
        "existing_emi": 21000.0,
        "bank_balance": 145000.0,
    },
    "note": (
        "Same model scored with documentary values; the unverified self-declared "
        "credit score (790) is held at the training median (706) because documents "
        "contradict declared income or EMI. Context for the reviewer, not authoritative."
    ),
}


def _reason(code: str, rule: str) -> dict:
    return {
        "code": code,
        "description": f"Cross-document discrepancy detected ({rule}): text.",
    }


# 1. repeated reason codes ---------------------------------------------------


def test_anomaly_reason_codes_name_their_flag():
    ctx = {
        "reasons": [
            _reason("DEC-ANOM-001", "ANOM-FIN-001"),
            _reason("DEC-ANOM-001", "ANOM-FIN-002"),
            _reason("DEC-ANOM-002", "ANOM-INC-001"),
        ]
    }
    codes = [code for code, _ in top_reasons(ctx)]
    assert codes == [
        "DEC-ANOM-001 · ANOM-FIN-001",
        "DEC-ANOM-001 · ANOM-FIN-002",
        "DEC-ANOM-002 · ANOM-INC-001",
    ]
    assert reason_code_label("DEC-ELIG-001", "(ANOM-FIN-001)") == "DEC-ELIG-001"


APP9605 = {
    "label": "Strong profile, financial document mismatches only",
    "expected": "MANUAL_REVIEW",
    "applicant": {
        "gender": "Female",
        "employment_type": "SALARIED",
        "city": "Pune",
        "applicant_id": "APP9605",
        "name": "Priya Kulkarni",
        "age": 34,
        "employer_name": "Synthetic Horizon Software Pvt Ltd",
        "employment_years": 8,
        "monthly_income": 125000.0,
        "existing_emi": 8000.0,
        "monthly_expenses": 30000.0,
        "loan_amount": 1500000.0,
        "loan_tenure": 60,
        "credit_score": 790,
        "bank_balance": 420000.0,
        "number_of_dependents": 1,
    },
    "documents": {
        "salary": {"income_override": 98000.0},
        "bank": {
            "salary_credit_override": 98000.0,
            "closing_balance_override": 145000.0,
            "emi_debit_override": 21000.0,
        },
    },
}


def test_app9605_end_to_end_reads_in_severity_order(workspace):  # noqa: F811
    from scripts import evaluate_three_applicants as three

    out = three.run_case("E", APP9605, workspace / "E", live=False)
    assert out["recommendation"] == "MANUAL_REVIEW"
    assert out["eligibility"] == "ELIGIBLE"
    assert [r["code"] for r in out["reasons"]] == [
        "DEC-ANOM-001",
        "DEC-ANOM-001",
        "DEC-ANOM-002",
    ]
    assert "ANOM-INC-001" in out["reasons"][-1]["text"]
    assert {d["field_id"] for d in out["discrepancies"]} == {
        "monthly_income",
        "existing_emi",
        "bank_balance",
    }
    stress = [r for r in out["outstanding_review"] if r.startswith("Income stress")]
    assert stress == [
        "Income stress test, post-loan FOIR (all EMIs including the new loan): "
        "32.19% on the declared income, 41.06% on the documented salary "
        "(income gap 21.6%)."
    ]


# 2. credit score is not a document mismatch ---------------------------------


def test_credit_score_is_not_listed_as_a_document_figure():
    fields, note = documentary_field_split(_DOC_BASIS)
    assert fields == ["bank balance", "existing EMI", "monthly income"]
    assert "(790)" in note and "(706)" in note
    ctx = {
        "eligibility": {"status": "ELIGIBLE", "documentary_status": "ELIGIBLE"},
        "eligibility_status": "ELIGIBLE",
        "risk_category": "LOW",
        "risk": {"documentary_basis": _DOC_BASIS},
    }
    banner = documentary_divergence(ctx)
    assert "credit_score" not in banner["text"]
    assert (
        "different figures for: bank balance, existing EMI, monthly income."
        in (banner["text"])
    )
    assert "training median (706)" in banner["text"]


# 3. strengths built on contradicted figures ---------------------------------


def test_strengths_using_contradicted_figures_are_not_credited():
    risk = RiskResult(
        applicant_id="APP9605",
        risk_score=33.0,
        protective_factors=[
            "Prime credit score (790) demonstrates excellent historical repayment discipline.",
            "Conservative loan-to-annual-income exposure (1.00x) limits overall financial leverage.",
            "High monthly earnings (INR 125,000.00) provides robust disposable cash flow capacity.",
            "Robust liquidity cushion (INR 420,000.00) provides over 10.4 months of debt service coverage.",
            "Established career tenure (8.0 years) reflects continuous earning stability.",
            "Salaried corporate employment provides predictable recurring monthly cash flows.",
            "Comfortable net disposable income (INR 54,759.15) after all living expenses and loan installments.",
        ],
    )
    agent = CreditRiskAgent(enable_llm=False)
    disputed = {
        "discrepancies": [
            {"field_id": "monthly_income"},
            {"field_id": "existing_emi"},
            {"field_id": "bank_balance"},
        ]
    }
    out = agent._qualify_income_stability(risk, disputed)
    assert out.protective_factors == [
        "Prime credit score (790) demonstrates excellent historical repayment discipline.",
        "Established career tenure (8.0 years) reflects continuous earning stability.",
    ]
    note = out.risk_factors[-1]
    assert note.startswith("Not credited as strengths: low loan-to-income exposure")
    assert "liquidity cushion" in note and "comfortable disposable income" in note
    assert "income, existing EMI, bank balance" in note
    assert out.risk_score == 33.0


def test_only_the_balance_strength_goes_when_only_the_balance_differs():
    risk = RiskResult(
        applicant_id="X",
        risk_score=30.0,
        protective_factors=[
            "High monthly earnings (INR 125,000.00) provides robust disposable cash flow capacity.",
            "Robust liquidity cushion (INR 420,000.00) provides over 10.4 months of debt service coverage.",
        ],
    )
    out = CreditRiskAgent(enable_llm=False)._qualify_income_stability(
        risk, {"discrepancies": [{"field_id": "bank_balance"}]}
    )
    assert [f[:12] for f in out.protective_factors] == ["High monthly"]
    assert "bank balance" in out.risk_factors[-1]


# 4. AI summary gets both risk scores ----------------------------------------


def test_summary_payload_carries_form_and_document_risk():
    risk = RiskResult(
        applicant_id="APP9605",
        risk_score=33.0,
        risk_category="LOW",
        documentary_basis=_DOC_BASIS,
    )
    line = _risk_scores_line({"credit_risk": {"ml_risk_result": risk.model_dump()}})
    # Documents lead, so the brief never calls the case low risk on the form.
    assert line.startswith("MEDIUM 51.3/100 on the document figures")
    assert line.endswith("LOW 33.0/100 on the form figures")
    no_doc = RiskResult(applicant_id="X", risk_score=20.0, risk_category="LOW")
    assert _risk_scores_line(
        {"credit_risk": {"ml_risk_result": no_doc.model_dump()}}
    ) == ("LOW 20.0/100 on the form figures")
    assert _risk_scores_line({}) == "Unavailable"


# 5. DTI labels ----------------------------------------------------------------


def test_summary_table_names_both_debt_ratios():
    record = {
        "monthly_income": 125000,
        "existing_emi": 8000,
        "bank_balance": 420000,
        "credit_score": 790,
        "employment_years": 8,
        "employment_type": "Salaried",
    }
    ctx = {
        "eligibility": {
            "dti_ratio": 6.4,
            "post_loan_dti_ratio": 32.19,
            "documentary_post_loan_dti_ratio": 54.33,
        },
        "risk": {"documentary_basis": _DOC_BASIS},
    }
    facts = {label: (form, doc) for label, form, doc in applicant_facts(record, ctx)}
    assert facts["Debt-to-income, existing EMIs only"] == ("6.4%", "21.4%")
    assert facts["Post-loan FOIR, all EMIs incl. this loan"] == ("32.2%", "54.3%")


# Layout A: summary strip --------------------------------------------------------


def test_reason_headline_keeps_the_first_clause():
    from app.ui.viewmodels import reason_headline

    text = (
        "Cross-document discrepancy detected (ANOM-FIN-001): Undisclosed debt "
        "liability detected: Bank statement ledger exhibits ongoing recurring "
        "loan EMI debits (INR 21,000.00)."
    )
    assert reason_headline(text) == "Undisclosed debt liability detected"
    assert reason_headline("Short reason.") == "Short reason"
    long = "x" * 200
    assert len(reason_headline(long, 40)) == 40


def test_summary_strip_leads_with_document_risk_when_it_differs():
    from app.ui.viewmodels import summary_strip

    ctx = {
        "eligibility_status": "ELIGIBLE",
        "eligibility": {
            "documentary_status": "ELIGIBLE",
            "rule_results": [{"status": "PASS"}] * 11,
        },
        "risk_category": "LOW",
        "risk_score": 33.0,
        "risk": {"documentary_basis": _DOC_BASIS},
    }
    divergence = documentary_divergence(ctx)
    strip = summary_strip(ctx, divergence)
    assert strip["policy"] == {
        "status": "ELIGIBLE",
        "sub": "All 11 rules pass · same on documents",
    }
    assert strip["risk"]["tier"] == "MEDIUM"
    assert strip["risk"]["score"] == 51.26
    assert strip["risk"]["sub"] == "On documents · form: Low 33.0"
    plain = summary_strip(
        {"eligibility_status": "ELIGIBLE", "risk_category": "LOW", "risk_score": 20.0}
    )
    assert plain["risk"] == {
        "tier": "LOW",
        "score": 20.0,
        "sub": "Model score on the form figures",
    }


def test_review_queue_triggers_are_short():
    from app.ui.views_review import _trigger_line

    triggers = [
        "Cross-document discrepancy detected (ANOM-FIN-001): Undisclosed debt "
        "liability detected: Bank statement ledger.",
        "Cross-document discrepancy detected (ANOM-FIN-002): Bank balance "
        "inconsistency detected: Declared bank balance.",
        "Income stress test, post-loan FOIR: 32% on the declared income.",
        "Anomaly indicators require human investigation.",
    ]
    assert _trigger_line(triggers) == (
        "Undisclosed debt liability detected · Bank balance inconsistency "
        "detected · Income stress test, post-loan FOIR · +1 more"
    )
    assert _trigger_line(["WORKFLOW_AWAITING_HUMAN_REVIEW"]).startswith("Workflow")
    assert _trigger_line([]) == "None"
