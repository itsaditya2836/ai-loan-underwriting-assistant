"""Phase 1 acceptance tests: decision correctness (audit F-01, F-02, F-05, F-09,
F-10, F-12, F-13, F-28).

The central test is an adversarial matrix: for every one of the 13 fields the
decision depends on, a declared-versus-document mismatch beyond tolerance must
produce a verification discrepancy and must never reach APPROVE. Formatting-only
variants must never produce a CONFLICT. All tests run offline (LLM disabled).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import pytest

from app.agents import (
    CreditRiskAgent,
    ExtractionEvaluationAgent,
    FinancialAnalysisAgent,
    FraudInvestigationAgent,
    UnderwritingDecisionAgent,
    VerificationAgent,
)
from app.agents.decision_agent import (
    AIUnderwritingRecommendation,
    UnderwritingDecisionPayload,
)
from app.agents.verification_agent import VerificationPayload, VerificationStatus
from app.decision.rules import DecisionRulesEngine
from app.document_processing.document_package import (
    aggregate_fields_with_reconciliation,
)
from app.document_processing.field_comparator import (
    ComparisonOutcome,
    FieldComparator,
)
from app.document_processing.verification_status import assess_document_verification
from app.eligibility.evaluator import EligibilityEvaluator
from app.eligibility.policy import BENCHMARK_ANNUAL_INTEREST_RATE, EligibilityPolicy
from app.eligibility.rules import evaluate_max_post_loan_dti
from app.risk.feature_contract import DEFAULT_ANNUAL_INTEREST_RATE
from app.schemas import (
    Applicant,
    CaseIdentity,
    ClassifiedDocument,
    DocumentPackageResult,
    DocumentProcessingState,
    EligibilityStatus,
    ExtractedField,
    LoanCaseState,
)
from app.schemas.applicant import RiskLevel, RiskResult, RuleStatus
from app.schemas.decision import DecisionOutcome
from app.schemas.underwriting import (
    AgentExecutionStatus,
    AgentStatus,
    OrchestrationStatus,
    UnderwritingAnalysisResult,
)
from app.utils.finance import amortized_emi
from config.settings import get_settings

# ---------------------------------------------------------------------------
# Fixtures and builders
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _offline_isolated(tmp_path, monkeypatch):
    """Isolate the LLM budget DB and keep every provider disabled."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'phase1_budget.db'}")
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    monkeypatch.setenv("GROQ_ENABLED", "false")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


DECLARED_AGE = 33
NAME = "Ananya Deshmukh"
ADDRESS = "Flat 4B, 12 MG Road, Pune 411001"


def _dob_for_age(age: int) -> str:
    """DOB on 1 January, so completed age equals ``age`` on any day of the year."""
    return date(date.today().year - age, 1, 1).strftime("%d/%m/%Y")


def _applicant(**overrides: Any) -> Applicant:
    base = dict(
        applicant_id="APP7101",
        name=NAME,
        age=DECLARED_AGE,
        employment_type="Salaried",
        employment_years=6.0,
        monthly_income=120000.0,
        existing_emi=10000.0,
        loan_amount=500000.0,
        loan_tenure=36,
        credit_score=785,
        bank_balance=350000.0,
        monthly_expenses=25000.0,
        number_of_dependents=1,
    )
    base.update(overrides)
    return Applicant(**base)


def _clean_documents(app: Applicant) -> Dict[str, Dict[str, Any]]:
    """Four-document package that agrees with ``app`` on all 13 fields."""
    return {
        "loan_application": {
            "applicant_name": app.name,
            "age": app.age,
            "employment_type": "SALARIED",
            "employer_name": "Deshmukh Analytics Pvt Ltd",
            "employment_years": app.employment_years,
            "monthly_income": app.monthly_income,
            "existing_emi": app.existing_emi,
            "bank_balance": app.bank_balance,
            "credit_score": app.credit_score,
            "loan_amount": app.loan_amount,
            "loan_tenure": app.loan_tenure,
            "address": ADDRESS,
        },
        "identity_proof": {
            "applicant_name": app.name,
            "dob": _dob_for_age(app.age),
            "address": ADDRESS,
        },
        "salary_slip": {
            "employee_name": app.name,
            "employer_name": "Deshmukh Analytics Pvt Ltd",
            "net_salary": app.monthly_income,
        },
        "bank_statement": {
            "account_holder": app.name,
            "closing_balance": app.bank_balance,
            "emi_debit": app.existing_emi,
        },
    }


def _classified(documents: Dict[str, Dict[str, Any]]) -> List[ClassifiedDocument]:
    classified: List[ClassifiedDocument] = []
    for doc_type, fields in documents.items():
        filename = f"{doc_type}.pdf"
        classified.append(
            ClassifiedDocument(
                document_id=filename,
                file_path=f"/tmp/{filename}",
                document_type=doc_type,
                classification_confidence=0.95,
                classification_evidence=doc_type.upper(),
                extracted_fields={
                    name: ExtractedField(
                        field_name=name,
                        value=value,
                        confidence=0.95,
                        source_document=filename,
                        page_number=1,
                        evidence=f"{name}: {value}",
                    )
                    for name, value in fields.items()
                },
            )
        )
    return classified


def _package_conflicts(documents: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Field conflicts the package aggregation layer reports for ``documents``."""
    return aggregate_fields_with_reconciliation(_classified(documents))[1]


def _state(
    app: Applicant,
    documents: Dict[str, Dict[str, Any]],
    *,
    missing: Optional[List[str]] = None,
) -> LoanCaseState:
    classified = _classified(documents)
    aggregated, conflicts, _ = aggregate_fields_with_reconciliation(classified)
    package = DocumentPackageResult(
        applicant_id=app.applicant_id,
        package_dir="/tmp",
        documents_found=classified,
        documents_missing=list(missing or []),
        is_complete=not missing,
        all_extracted_fields=aggregated,
        field_conflicts=conflicts,
    )
    return LoanCaseState(
        identity=CaseIdentity(
            application_id=app.applicant_id, applicant_id=app.applicant_id
        ),
        applicant_profile=app,
        documents=DocumentProcessingState.from_document_package_result(package),
    )


def _run_pipeline(
    state: LoanCaseState,
) -> Tuple[LoanCaseState, UnderwritingDecisionPayload, VerificationPayload]:
    cur, _ = ExtractionEvaluationAgent(enable_llm=False).execute_on_state(state)
    cur, ver_out = VerificationAgent(enable_llm=False).execute_on_state(cur)
    cur, _ = FinancialAnalysisAgent(enable_llm=False).execute_on_state(cur)
    cur, _ = FraudInvestigationAgent(enable_llm=False).execute_on_state(cur)
    cur, _ = CreditRiskAgent(enable_llm=False).execute_on_state(cur)
    cur, dec_out = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(cur)
    return (
        cur,
        UnderwritingDecisionPayload.model_validate(dec_out.findings),
        VerificationPayload.model_validate(ver_out.findings),
    )


def _verification_status(state: LoanCaseState) -> str:
    from app.agents.base import reconstruct_document_package_from_state

    pkg, _ = reconstruct_document_package_from_state(
        state.identity.applicant_id, state.documents
    )
    return assess_document_verification(pkg, state.verification)


def _assert_never_approved(state: LoanCaseState, payload: UnderwritingDecisionPayload):
    assert payload.decision_result is not None
    assert payload.decision_result.recommendation != DecisionOutcome.APPROVE
    assert payload.ai_recommendation != AIUnderwritingRecommendation.RECOMMEND_APPROVAL
    # Human review stays mandatory and the AI never authorizes execution.
    assert payload.human_review_required is True
    assert payload.final_loan_execution_authorized is False
    assert state.decision_reasoning.human_review_required is True
    assert state.decision_reasoning.final_loan_execution_authorized is False


# ---------------------------------------------------------------------------
# Baseline: the clean package is approvable, so the matrix is meaningful
# ---------------------------------------------------------------------------


def test_clean_baseline_is_consistent_and_approvable():
    app = _applicant()
    state, payload, ver = _run_pipeline(_state(app, _clean_documents(app)))

    assert ver.discrepancies == []
    assert _verification_status(state) == "CONSISTENT"
    checked = {
        f.field_id
        for f in ver.findings
        if f.finding_status == VerificationStatus.CONSISTENT
    }
    assert {
        "applicant_name",
        "monthly_income",
        "existing_emi",
        "bank_balance",
        "employer_name",
        "credit_score",
        "age",
        "dob",
        "employment_type",
        "employment_years",
        "loan_amount",
        "loan_tenure",
        "address",
    } <= checked
    assert payload.decision_result.recommendation == DecisionOutcome.APPROVE
    assert payload.eligibility_outcome.assessment_scope == "PROFILE_ONLY"
    assert payload.documentary_eligibility_outcome.assessment_scope == "DOCUMENTARY"
    assert payload.documentary_eligibility_outcome.status == EligibilityStatus.ELIGIBLE
    assert payload.human_review_required is True
    assert payload.final_loan_execution_authorized is False


def test_credit_score_agreement_is_labelled_self_declared():
    app = _applicant()
    _, _, ver = _run_pipeline(_state(app, _clean_documents(app)))
    credit = next(f for f in ver.findings if f.field_id == "credit_score")
    assert credit.finding_status == VerificationStatus.CONSISTENT
    assert "self-declared" in credit.explanation
    assert "unverified" in credit.explanation


# ---------------------------------------------------------------------------
# Adversarial matrix: 13 fields, each mismatched beyond tolerance (F-02, F-28)
# ---------------------------------------------------------------------------

MISMATCH_MATRIX = [
    ("applicant_name", "identity_proof", "applicant_name", "Rohan Verma"),
    ("monthly_income", "salary_slip", "net_salary", 60000.0),
    ("existing_emi", "bank_statement", "emi_debit", 25000.0),
    ("bank_balance", "bank_statement", "closing_balance", 50000.0),
    ("employer_name", "salary_slip", "employer_name", "Zenith Trading Corp"),
    ("credit_score", "loan_application", "credit_score", 640),
    ("age", "loan_application", "age", 45),
    ("dob", "identity_proof", "dob", _dob_for_age(50)),
    ("employment_type", "loan_application", "employment_type", "Self-Employed"),
    ("employment_years", "loan_application", "employment_years", 1.0),
    ("loan_amount", "loan_application", "loan_amount", 900000.0),
    ("loan_tenure", "loan_application", "loan_tenure", 60),
    ("address", "identity_proof", "address", "221 Park Street, Kolkata 700016"),
]


def test_matrix_covers_thirteen_decision_fields():
    assert len({row[0] for row in MISMATCH_MATRIX}) == 13


@pytest.mark.parametrize(
    ("field_id", "doc_type", "doc_field", "bad_value"),
    MISMATCH_MATRIX,
    ids=[row[0] for row in MISMATCH_MATRIX],
)
def test_mismatch_beyond_tolerance_yields_discrepancy_and_never_approve(
    field_id, doc_type, doc_field, bad_value
):
    app = _applicant()
    documents = _clean_documents(app)
    documents[doc_type][doc_field] = bad_value
    state, payload, ver = _run_pipeline(_state(app, documents))

    flagged = {d["field_id"] for d in ver.discrepancies}
    assert field_id in flagged, f"{field_id} mismatch produced no discrepancy"
    finding = next(
        f
        for f in ver.findings
        if f.field_id == field_id and f.origin == "DETERMINISTIC"
    )
    assert finding.finding_status == VerificationStatus.INCONSISTENT
    assert finding.comparison_outcome == ComparisonOutcome.CONFLICT.value
    assert _verification_status(state) == "CONFLICT"
    _assert_never_approved(state, payload)


@pytest.mark.parametrize(
    ("doc_field", "value"),
    [("age", DECLARED_AGE + 1), ("age", DECLARED_AGE - 1), ("employment_years", 7.0)],
)
def test_within_tolerance_values_are_not_discrepancies(doc_field, value):
    app = _applicant()
    documents = _clean_documents(app)
    documents["loan_application"][doc_field] = value
    _, _, ver = _run_pipeline(_state(app, documents))
    assert doc_field not in {d["field_id"] for d in ver.discrepancies}
    finding = next(f for f in ver.findings if f.field_id == doc_field)
    assert finding.comparison_outcome == ComparisonOutcome.WITHIN_TOLERANCE.value


@pytest.mark.parametrize(
    ("doc_field", "value"),
    [("credit_score", 786), ("loan_tenure", 37), ("loan_amount", 500002.0)],
)
def test_exact_fields_flag_the_smallest_mismatch(doc_field, value):
    app = _applicant()
    documents = _clean_documents(app)
    documents["loan_application"][doc_field] = value
    _, _, ver = _run_pipeline(_state(app, documents))
    assert doc_field in {d["field_id"] for d in ver.discrepancies}


# ---------------------------------------------------------------------------
# Formatting-only variants never yield CONFLICT (F-05)
# ---------------------------------------------------------------------------

FORMATTING_VARIANTS = [
    ("employer_name", "ACME Fintech Private Limited", "Acme FinTech Pvt Ltd"),
    ("employer_name", "Acme FinTech Pvt. Ltd.", "ACME FINTECH LIMITED"),
    ("applicant_name", "Arjun Kumar Sharma", "SHARMA, Arjun K."),
    ("applicant_name", "Mr. Arjun Sharma", "arjun sharma"),
    ("employee_name", "A. K. Sharma", "Arjun Kumar Sharma"),
    ("monthly_income", "85,000.00", 85000),
    ("net_salary", "INR 85,000", 85000.0),
    ("existing_emi", "5,000/-", 5000),
    ("employment_type", "SALARIED", "Salaried"),
    ("employment_type", "SELF_EMPLOYED", "Self-Employed"),
    ("dob", "1992-03-15", "15/03/1992"),
    ("dob", "15-Mar-1992", "15 March 1992"),
    (
        "address",
        "12, MG Rd., Bengaluru 560001",
        "12 Mahatma Gandhi Road Bangalore 560001",
    ),
    ("address", "Flat 4B, 12 MG Road, Pune 411001", "FLAT 4B 12 MG ROAD PUNE 411001"),
]


@pytest.mark.parametrize(("field", "a", "b"), FORMATTING_VARIANTS)
def test_comparator_formatting_variants_are_not_conflicts(field, a, b):
    result = FieldComparator().compare(field, a, b)
    assert result.outcome is not ComparisonOutcome.CONFLICT, result
    assert result.outcome in (
        ComparisonOutcome.MATCH,
        ComparisonOutcome.FORMATTING_VARIANCE,
    )


@pytest.mark.parametrize(
    ("field", "a", "b"),
    [
        ("employer_name", "Acme FinTech Pvt Ltd", "Zenith Trading Corp"),
        ("applicant_name", "Arjun Sharma", "Rohan Verma"),
        ("applicant_name", "A. B.", "Arun Bose"),
        ("address", "12 MG Road Pune 411001", "12 MG Road Pune 411002"),
        ("employment_type", "Salaried", "Business Owner"),
        ("dob", "15/03/1992", "15/03/1982"),
    ],
)
def test_comparator_real_differences_are_conflicts(field, a, b):
    assert FieldComparator().compare(field, a, b).outcome is ComparisonOutcome.CONFLICT


def test_package_layer_and_verification_agree_on_entity_suffix_probe():
    """Audit F-05 probe: form says 'Private Limited', payslip says 'Pvt Ltd'."""
    app = _applicant()
    documents = _clean_documents(app)
    documents["loan_application"]["employer_name"] = "ACME Fintech Private Limited"
    documents["salary_slip"]["employer_name"] = "Acme FinTech Pvt Ltd"
    assert _package_conflicts(documents) == {}

    state, payload, ver = _run_pipeline(_state(app, documents))
    assert "employer_name" not in {d["field_id"] for d in ver.discrepancies}
    employer = next(f for f in ver.findings if f.field_id == "employer_name")
    assert employer.finding_status == VerificationStatus.CONSISTENT
    assert employer.comparison_outcome == ComparisonOutcome.FORMATTING_VARIANCE.value
    assert _verification_status(state) == "CONSISTENT"
    assert payload.decision_result.recommendation == DecisionOutcome.APPROVE


def test_formatting_variants_across_full_package_raise_no_conflict():
    app = _applicant(name="Arjun Kumar Sharma", employment_type="SALARIED")
    documents = _clean_documents(app)
    documents["identity_proof"]["applicant_name"] = "SHARMA, Arjun K."
    documents["salary_slip"]["employee_name"] = "Mr. Arjun Kumar Sharma"
    documents["loan_application"]["employment_type"] = "Salaried"
    documents["identity_proof"]["address"] = "Flat 4B 12 Mahatma Gandhi Rd, Pune 411001"
    state, _, ver = _run_pipeline(_state(app, documents))
    assert ver.discrepancies == []
    assert _package_conflicts(documents) == {}
    assert _verification_status(state) == "CONSISTENT"


# ---------------------------------------------------------------------------
# Affordability is enforced by policy (F-01)
# ---------------------------------------------------------------------------


def _probe_applicant(**overrides: Any) -> Applicant:
    base = dict(
        applicant_id="APP7199",
        name="Probe Applicant",
        age=30,
        employment_type="SALARIED",
        employment_years=5.0,
        monthly_income=60000.0,
        existing_emi=0.0,
        loan_amount=4000000.0,
        loan_tenure=36,
        credit_score=790,
        bank_balance=100000.0,
        monthly_expenses=15000.0,
        number_of_dependents=0,
    )
    base.update(overrides)
    return Applicant(**base)


def test_217_percent_probe_is_ineligible_by_policy_rule():
    result = EligibilityEvaluator().evaluate_applicant(
        _probe_applicant(), profile_only=True
    )
    assert result.status == EligibilityStatus.INELIGIBLE
    assert {"MAX_POST_LOAN_DTI", "REQUESTED_AMOUNT_WITHIN_CAPACITY"} <= set(
        result.rules_failed
    )
    assert result.post_loan_dti_ratio == pytest.approx(216.68, abs=0.05)
    assert result.proposed_emi == pytest.approx(130009.77, abs=1.0)
    assert result.max_eligible_amount == pytest.approx(1107609.0, rel=1e-3)
    # The existing-obligation DTI is still reported, separately labelled.
    assert result.dti_ratio == 0.0
    existing = next(r for r in result.rule_results if r.rule_id == "MAX_DTI_RATIO")
    assert existing.rule_name == "Existing-Obligation DTI Cap"


@pytest.mark.parametrize("ml_tier", [RiskLevel.LOW, RiskLevel.MEDIUM])
def test_217_percent_probe_rejects_from_policy_even_with_permissive_ml(ml_tier):
    """The block must come from policy, not from the Random Forest tier."""
    elig = EligibilityEvaluator().evaluate_applicant(
        _probe_applicant(), profile_only=True
    )
    ok = AgentExecutionStatus(agent_name="x", status=AgentStatus.SUCCESS)
    analysis = UnderwritingAnalysisResult(
        application_id="APP7199",
        applicant_id="APP7199",
        orchestration_status=OrchestrationStatus.SUCCESS,
        eligibility_result=elig,
        risk_result=RiskResult(
            applicant_id="APP7199",
            risk_score=20.0,
            risk_category=ml_tier,
            method="ml",
        ),
        agent_statuses={"risk_agent": ok, "eligibility_agent": ok},
    )
    outcome, reasons, *_ = DecisionRulesEngine().evaluate_decision(analysis)
    assert outcome in (DecisionOutcome.REJECT, DecisionOutcome.MANUAL_REVIEW)
    assert outcome == DecisionOutcome.REJECT
    elig_reason = next(r for r in reasons if r.code == "DEC-ELIG-001")
    assert "Post-Loan FOIR" in elig_reason.description
    assert not any(r.code.startswith("DEC-RISK") for r in reasons)


def test_217_percent_probe_through_connected_agents_never_approves():
    app = _probe_applicant()
    docs = _clean_documents(app)
    state, payload, _ = _run_pipeline(_state(app, docs))
    assert payload.eligibility_outcome.status == EligibilityStatus.INELIGIBLE
    assert payload.decision_result.recommendation in (
        DecisionOutcome.REJECT,
        DecisionOutcome.MANUAL_REVIEW,
    )
    codes = {r.code for r in payload.decision_result.reasons}
    assert codes & {"DEC-ELIG-001", "DEC-ELIG-005"}
    _assert_never_approved(state, payload)


def _foir_applicant(target_pct: float) -> Applicant:
    income, loan, tenure = 100000.0, 300000.0, 36
    new_emi = amortized_emi(loan, BENCHMARK_ANNUAL_INTEREST_RATE, tenure)
    existing = round(income * target_pct / 100.0 - new_emi, 2)
    return _probe_applicant(
        monthly_income=income,
        existing_emi=existing,
        loan_amount=loan,
        loan_tenure=tenure,
    )


@pytest.mark.parametrize(
    ("target", "expected"),
    [(59.9, RuleStatus.PASS), (60.0, RuleStatus.PASS), (60.1, RuleStatus.FAIL)],
)
def test_post_loan_foir_boundaries(target, expected):
    result = EligibilityEvaluator().evaluate_applicant(
        _foir_applicant(target), profile_only=True
    )
    rule = next(r for r in result.rule_results if r.rule_id == "MAX_POST_LOAN_DTI")
    assert result.post_loan_dti_ratio == pytest.approx(target, abs=0.01)
    assert rule.status == expected


def test_post_loan_rule_unit_boundaries():
    policy = EligibilityPolicy()
    assert evaluate_max_post_loan_dti(60.0, 1.0, policy).status == RuleStatus.PASS
    assert evaluate_max_post_loan_dti(60.01, 1.0, policy).status == RuleStatus.FAIL
    assert (
        evaluate_max_post_loan_dti(None, None, policy).status
        == RuleStatus.REVIEW_REQUIRED
    )


def test_loan_just_above_capacity_fails_and_at_capacity_passes():
    evaluator = EligibilityEvaluator()
    base = _probe_applicant(monthly_income=100000.0, loan_amount=100000.0)
    capacity = evaluator.evaluate_applicant(base, profile_only=True).max_eligible_amount
    at_cap = evaluator.evaluate_applicant(
        base.model_copy(update={"loan_amount": capacity}), profile_only=True
    )
    above = evaluator.evaluate_applicant(
        base.model_copy(update={"loan_amount": capacity + 1000.0}), profile_only=True
    )
    rule_at = next(
        r
        for r in at_cap.rule_results
        if r.rule_id == "REQUESTED_AMOUNT_WITHIN_CAPACITY"
    )
    rule_above = next(
        r for r in above.rule_results if r.rule_id == "REQUESTED_AMOUNT_WITHIN_CAPACITY"
    )
    assert rule_at.status == RuleStatus.PASS
    assert rule_above.status == RuleStatus.FAIL
    assert above.status == EligibilityStatus.INELIGIBLE


def test_negative_disposable_income_is_a_blocking_reason():
    # FOIR ~22% passes, but declared expenses push disposable income negative.
    app = _applicant(monthly_expenses=100000.0)
    state, payload, _ = _run_pipeline(_state(app, _clean_documents(app)))
    assert payload.eligibility_outcome.status == EligibilityStatus.ELIGIBLE
    assert payload.decision_result.recommendation == DecisionOutcome.MANUAL_REVIEW
    assert "DEC-FIN-001" in {r.code for r in payload.decision_result.reasons}
    _assert_never_approved(state, payload)


# ---------------------------------------------------------------------------
# Declared versus documentary eligibility (F-09)
# ---------------------------------------------------------------------------


def test_declared_and_documentary_eligibility_are_two_labelled_results():
    # Declared INR 1.2 lakh is eligible; the payslip's INR 25,000 is not
    # (below minimum income and post-loan FOIR far above the cap).
    app = _applicant()
    documents = _clean_documents(app)
    documents["salary_slip"]["net_salary"] = 25000.0
    state, payload, _ = _run_pipeline(_state(app, documents))

    declared = payload.eligibility_outcome
    documentary = payload.documentary_eligibility_outcome
    assert declared.assessment_scope == "PROFILE_ONLY"
    assert declared.status == EligibilityStatus.ELIGIBLE
    assert documentary.assessment_scope == "DOCUMENTARY"
    assert documentary.status == EligibilityStatus.INELIGIBLE
    assert "salary_slip.pdf" in documentary.remarks
    assert payload.eligibility_basis == (
        "Eligible on declared data, ineligible on documentary data."
    )
    # Persisted beside, never over, the declared result.
    assert state.decision_reasoning.eligibility_outcome.status == (
        EligibilityStatus.ELIGIBLE
    )
    assert state.decision_reasoning.documentary_eligibility_outcome.status == (
        EligibilityStatus.INELIGIBLE
    )
    _assert_never_approved(state, payload)


def test_documentary_ineligibility_alone_blocks_approval():
    """No verification discrepancy, yet documentary data fails policy.

    Declared FOIR is 59.5%. The bank statement shows EMI debits INR 1,851 higher,
    inside the INR 2,000 verification tolerance, which takes documentary FOIR
    above the 60% cap. Declared eligibility must not carry the approval.
    """
    income, loan, tenure = 100000.0, 300000.0, 36
    new_emi = amortized_emi(loan, BENCHMARK_ANNUAL_INTEREST_RATE, tenure)
    declared_emi = round(income * 0.595 - new_emi, 2)
    app = _applicant(
        monthly_income=income,
        existing_emi=declared_emi,
        loan_amount=loan,
        loan_tenure=tenure,
        monthly_expenses=20000.0,
    )
    documents = _clean_documents(app)
    documents["bank_statement"]["emi_debit"] = declared_emi + 1851.0
    state, payload, ver = _run_pipeline(_state(app, documents))

    assert ver.discrepancies == []
    assert payload.eligibility_outcome.status == EligibilityStatus.ELIGIBLE
    assert payload.documentary_eligibility_outcome.status == (
        EligibilityStatus.INELIGIBLE
    )
    assert "MAX_POST_LOAN_DTI" in payload.documentary_eligibility_outcome.rules_failed
    assert payload.decision_result.recommendation == DecisionOutcome.MANUAL_REVIEW
    assert "DEC-ELIG-006" in {r.code for r in payload.decision_result.reasons}
    _assert_never_approved(state, payload)


# ---------------------------------------------------------------------------
# Evidence gaps outrank INELIGIBLE built on unverified data (F-10 decision)
# ---------------------------------------------------------------------------


def _ineligible_analysis(
    app: Applicant,
    *,
    discrepancies: Optional[List[str]] = None,
    unavailable: Optional[List[str]] = None,
) -> UnderwritingAnalysisResult:
    ok = AgentExecutionStatus(agent_name="x", status=AgentStatus.SUCCESS)
    return UnderwritingAnalysisResult(
        application_id=app.applicant_id,
        applicant_id=app.applicant_id,
        orchestration_status=OrchestrationStatus.SUCCESS,
        eligibility_result=EligibilityEvaluator().evaluate_applicant(
            app, profile_only=True
        ),
        verification_discrepancies=list(discrepancies or []),
        unverifiable_fields=list(unavailable or []),
        risk_result=RiskResult(
            applicant_id=app.applicant_id,
            risk_score=30.0,
            risk_category=RiskLevel.MEDIUM,
            method="ml",
        ),
        agent_statuses={"risk_agent": ok, "eligibility_agent": ok},
    )


def test_ineligible_on_conflicting_credit_score_becomes_manual_review():
    app = _applicant(credit_score=600)  # fails MIN_CREDIT_SCORE on declared data
    outcome, reasons, *_ = DecisionRulesEngine().evaluate_decision(
        _ineligible_analysis(app, discrepancies=["credit_score"])
    )
    assert outcome == DecisionOutcome.MANUAL_REVIEW
    assert reasons[0].code == "DEC-ELIG-005"
    assert "credit_score" in reasons[0].description


def test_ineligible_on_consistent_inputs_still_rejects():
    app = _applicant(credit_score=600)
    outcome, reasons, *_ = DecisionRulesEngine().evaluate_decision(
        _ineligible_analysis(app)
    )
    assert outcome == DecisionOutcome.REJECT
    assert reasons[0].code == "DEC-ELIG-001"


def test_one_consistent_failing_rule_keeps_rejection():
    app = _applicant(credit_score=600, age=70)  # credit conflicting, age consistent
    outcome, _, *_ = DecisionRulesEngine().evaluate_decision(
        _ineligible_analysis(app, discrepancies=["credit_score"])
    )
    assert outcome == DecisionOutcome.REJECT


def test_missing_emi_evidence_cannot_cure_an_affordability_failure():
    outcome, _, *_ = DecisionRulesEngine().evaluate_decision(
        _ineligible_analysis(_probe_applicant(), unavailable=["existing_emi"])
    )
    assert outcome == DecisionOutcome.REJECT


def test_conflicting_income_on_affordability_failure_becomes_manual_review():
    outcome, reasons, *_ = DecisionRulesEngine().evaluate_decision(
        _ineligible_analysis(_probe_applicant(), discrepancies=["monthly_income"])
    )
    assert outcome == DecisionOutcome.MANUAL_REVIEW
    assert reasons[0].code == "DEC-ELIG-005"


def test_declared_failure_contradicted_by_documents_is_reviewed_end_to_end():
    # Declared credit 600 fails policy; the document says 760.
    app = _applicant(credit_score=600)
    documents = _clean_documents(app)
    documents["loan_application"]["credit_score"] = 760
    state, payload, _ = _run_pipeline(_state(app, documents))
    assert payload.eligibility_outcome.status == EligibilityStatus.INELIGIBLE
    assert payload.decision_result.recommendation == DecisionOutcome.MANUAL_REVIEW
    assert payload.ai_recommendation != AIUnderwritingRecommendation.RECOMMEND_REJECTION
    assert "DEC-ELIG-005" in {r.code for r in payload.decision_result.reasons}
    _assert_never_approved(state, payload)


# ---------------------------------------------------------------------------
# Consistent UNAVAILABLE findings (F-13)
# ---------------------------------------------------------------------------


def test_missing_bank_statement_emits_unavailable_findings():
    app = _applicant()
    documents = _clean_documents(app)
    documents.pop("bank_statement")
    documents["loan_application"].pop("existing_emi")
    documents["loan_application"].pop("bank_balance")
    state, payload, ver = _run_pipeline(
        _state(app, documents, missing=["bank_statement"])
    )
    by_field = {f.field_id: f for f in ver.findings}
    for field in ("existing_emi", "bank_balance"):
        assert by_field[field].finding_status == VerificationStatus.UNAVAILABLE
        assert by_field[field].human_review_required is True
    assert any("undisclosed" in q for q in ver.unresolved_questions)
    _assert_never_approved(state, payload)


def test_every_checked_field_reports_a_finding_when_documents_are_empty():
    app = _applicant()
    documents = {"loan_application": {"applicant_name": app.name}}
    _, _, ver = _run_pipeline(_state(app, documents))
    reported = {f.field_id for f in ver.findings if f.origin == "DETERMINISTIC"}
    for field in (
        "monthly_income",
        "existing_emi",
        "bank_balance",
        "employer_name",
        "credit_score",
        "age",
        "dob",
        "employment_type",
        "employment_years",
        "loan_amount",
        "loan_tenure",
        "address",
    ):
        assert field in reported, f"{field} was skipped silently"


# ---------------------------------------------------------------------------
# Thresholds read from policy (F-12)
# ---------------------------------------------------------------------------


def test_benchmark_rate_has_a_single_source():
    assert DEFAULT_ANNUAL_INTEREST_RATE == BENCHMARK_ANNUAL_INTEREST_RATE
    assert EligibilityPolicy().benchmark_annual_interest_rate == (
        BENCHMARK_ANNUAL_INTEREST_RATE
    )


def test_financial_agent_and_evaluator_follow_policy_overrides():
    policy = EligibilityPolicy(
        max_post_loan_dti_ratio=20.0, benchmark_annual_interest_rate=0.12
    )
    agent = FinancialAnalysisAgent(enable_llm=False, eligibility_policy=policy)
    assert agent.dti_concern_threshold == 20.0
    assert agent.annual_interest_rate == 0.12

    app = _applicant()
    strict = EligibilityEvaluator(policy).evaluate_applicant(app, profile_only=True)
    default = EligibilityEvaluator().evaluate_applicant(app, profile_only=True)
    assert strict.proposed_emi > default.proposed_emi
    assert "MAX_POST_LOAN_DTI" in strict.rules_failed
    assert "MAX_POST_LOAN_DTI" not in default.rules_failed
