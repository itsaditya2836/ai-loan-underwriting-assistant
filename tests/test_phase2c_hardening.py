"""Phase 2C Final Hardening tests: document reconstruction, specialist status, verification auth, and integrity."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from app.agents import (
    CreditRiskAgent,
    DecisionReasoningAgent,
    EligibilityAgent,
    ExtractionEvaluationAgent,
    FinancialAnalysisAgent,
    FraudAnomalyAgent,
    FraudInvestigationAgent,
    RiskAgent,
    UnderwritingDecisionAgent,
    VerificationAgent,
)
from app.agents.base import reconstruct_document_package_from_state
from app.agents.decision_agent import (
    AIUnderwritingRecommendation,
    UnderwritingDecisionPayload,
)
from app.agents.extraction_eval_agent import ExtractionEvaluationPayload
from app.agents.financial_agent import FinancialAnalysisPayload
from app.agents.fraud_agent import FraudInvestigationPayload
from app.agents.risk_agent import CreditRiskPayload
from app.agents.verification_agent import VerificationPayload, VerificationStatus
from app.schemas import (
    AgentExecutionMetadata,
    AgentIdentifier,
    AgentLifecycleStatus,
    Applicant,
    CaseIdentity,
    ClassifiedDocument,
    DecisionOutcome,
    DocumentPackageResult,
    DocumentProcessingState,
    ExtractedField,
    HumanReviewAction,
    HumanReviewEvent,
    LoanCaseState,
    ReviewStatus,
)
from config.settings import Settings, get_settings


@pytest.fixture(autouse=True)
def _isolate_budget_db(tmp_path, monkeypatch):
    """Isolate per-test SQLite LLM budget DB so reservations never leak across tests."""
    db_url = f"sqlite:///{tmp_path / 'llm_budget_test.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    try:
        yield
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def _make_gemini_response(json_text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=json_text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=40, candidates_token_count=25, total_token_count=65
        ),
    )


def _mock_provider_manager(fake_client: MagicMock):
    from app.llm import GeminiProvider, ProviderManager

    settings = Settings(
        _env_file=None,
        default_llm_provider="gemini",
        gemini_enabled=True,
        gemini_api_key="AIzaFakeKey1234567890",
        gemini_model="gemini-3.1-flash-lite",
        groq_enabled=False,
        llm_fallback_enabled=False,
        llm_max_retries=0,
    )
    return ProviderManager(
        settings=settings,
        adapter_factories={
            "gemini": lambda _p, m, t: GeminiProvider(
                api_key=settings.gemini_api_key,
                model_name=m,
                timeout_seconds=t,
                client=fake_client,
            )
        },
    )


def _sample_applicant(app_id: str = "APP8001") -> Applicant:
    return Applicant(
        applicant_id=app_id,
        name="Meera Krishnan",
        age=35,
        employment_type="Salaried",
        employment_years=8.0,
        monthly_income=130000.0,
        existing_emi=10000.0,
        loan_amount=500000.0,
        loan_tenure=36,
        credit_score=790,
        bank_balance=400000.0,
        monthly_expenses=30000.0,
        number_of_dependents=1,
    )


def _full_consistent_fields(app: Applicant) -> dict[str, ExtractedField]:
    return {
        "applicant_id": ExtractedField(
            field_name="applicant_id",
            value=app.applicant_id,
            confidence=0.98,
            source_document="loan_application.pdf",
            page_number=1,
            evidence=f"ID: {app.applicant_id}",
        ),
        "age": ExtractedField(
            field_name="age",
            value=app.age,
            confidence=0.96,
            source_document="identity_proof.pdf",
            page_number=1,
            evidence=f"Age: {app.age}",
        ),
        "applicant_name": ExtractedField(
            field_name="applicant_name",
            value=app.name,
            confidence=0.97,
            source_document="identity_proof.pdf",
            page_number=1,
            evidence=f"Name: {app.name}",
        ),
        "employment_type": ExtractedField(
            field_name="employment_type",
            value=app.employment_type,
            confidence=0.95,
            source_document="employment_proof.pdf",
            page_number=1,
            evidence=f"Type: {app.employment_type}",
        ),
        "loan_amount": ExtractedField(
            field_name="loan_amount",
            value=app.loan_amount,
            confidence=0.97,
            source_document="loan_application.pdf",
            page_number=1,
            evidence=f"Amount: {app.loan_amount}",
        ),
        "loan_tenure": ExtractedField(
            field_name="loan_tenure",
            value=app.loan_tenure,
            confidence=0.97,
            source_document="loan_application.pdf",
            page_number=1,
            evidence=f"Tenure: {app.loan_tenure}",
        ),
        "credit_score": ExtractedField(
            field_name="credit_score",
            value=app.credit_score,
            confidence=0.96,
            source_document="credit_report.pdf",
            page_number=1,
            evidence=f"Score: {app.credit_score}",
        ),
        "net_salary": ExtractedField(
            field_name="net_salary",
            value=app.monthly_income,
            confidence=0.95,
            source_document="salary_slip.pdf",
            page_number=1,
            evidence=f"Net Salary: {app.monthly_income}",
        ),
        "monthly_income": ExtractedField(
            field_name="monthly_income",
            value=app.monthly_income,
            confidence=0.94,
            source_document="bank_statement.pdf",
            page_number=1,
            evidence=f"Credit: {app.monthly_income}",
        ),
        "closing_balance": ExtractedField(
            field_name="closing_balance",
            value=app.bank_balance,
            confidence=0.94,
            source_document="bank_statement.pdf",
            page_number=2,
            evidence=f"Closing: {app.bank_balance}",
        ),
        "emi_debit": ExtractedField(
            field_name="emi_debit",
            value=app.existing_emi,
            confidence=0.93,
            source_document="bank_statement.pdf",
            page_number=2,
            evidence=f"EMI: {app.existing_emi}",
        ),
    }


def _clean_package(app: Applicant, **pkg_overrides) -> DocumentPackageResult:
    fields = _full_consistent_fields(app)
    docs_by_id: dict[str, ClassifiedDocument] = {}
    for fname, ef in fields.items():
        if ef.source_document not in docs_by_id:
            docs_by_id[ef.source_document] = ClassifiedDocument(
                document_id=ef.source_document,
                file_path=f"/tmp/{ef.source_document}",
                document_type=ef.source_document.replace(".pdf", ""),
                classification_confidence=0.94,
                classification_evidence=f"EVIDENCE_{ef.source_document.upper()}",
                extracted_fields={},
            )
        docs_by_id[ef.source_document].extracted_fields[fname] = ef

    kwargs = {
        "applicant_id": app.applicant_id,
        "package_dir": "/tmp/pkg",
        "documents_found": list(docs_by_id.values()),
        "documents_missing": [],
        "expected_documents": list({d.document_type for d in docs_by_id.values()}),
        "is_complete": True,
        "processing_status": "completed",
        "all_extracted_fields": fields,
    }
    kwargs.update(pkg_overrides)
    return DocumentPackageResult(**kwargs)


def _state_from_pkg(app: Applicant, pkg: DocumentPackageResult) -> LoanCaseState:
    return LoanCaseState(
        identity=CaseIdentity(
            application_id=app.applicant_id, applicant_id=app.applicant_id
        ),
        applicant_profile=app,
        documents=DocumentProcessingState.from_document_package_result(pkg),
    )


def _run_all_upstream(state: LoanCaseState) -> LoanCaseState:
    cur, _ = ExtractionEvaluationAgent(enable_llm=False).execute_on_state(state)
    cur, _ = VerificationAgent(enable_llm=False).execute_on_state(cur)
    cur, _ = FinancialAnalysisAgent(enable_llm=False).execute_on_state(cur)
    cur, _ = FraudInvestigationAgent(enable_llm=False).execute_on_state(cur)
    cur, _ = CreditRiskAgent(enable_llm=False).execute_on_state(cur)
    return cur


# ---------------------------------------------------------------------------
# Document Reconstruction Hardening Tests (Cases 1 - 8)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("override_key", "override_val", "expected_msg_substr"),
    [
        (
            "invalid_fields",
            {"salary_slip.pdf": [{"field_name": "net_salary", "reason": "Negative"}]},
            "invalid fields",
        ),
        (
            "ambiguous_fields",
            {
                "bank_statement.pdf": [
                    {"field_name": "closing_balance", "reason": "Multiple"}
                ]
            },
            "ambiguous fields",
        ),
        (
            "field_conflicts",
            {"monthly_income": [{"source": "salary_slip.pdf", "value": 45000}]},
            "conflicting document fields",
        ),
        (
            "unclassified_documents",
            ["mystery_scan.pdf"],
            "unclassified files",
        ),
    ],
)
def test_validation_errors_and_unclassified_survive_reconstruction_and_block_completed(
    override_key: str, override_val: object, expected_msg_substr: str
) -> None:
    app = _sample_applicant()
    # Even when Stage 3 left processing_status="completed" and is_complete=True,
    # material validation issues MUST prevent COMPLETED and survive into CoreDecisionReasoningAgent.
    pkg = _clean_package(
        app,
        processing_status="completed",
        is_complete=True,
        **{override_key: override_val},
    )
    state = _state_from_pkg(app, pkg)

    # Case 5: COMPLETED must never be assigned when validation errors remain
    assert state.documents.status == AgentLifecycleStatus.REQUIRES_REVIEW

    # Round-trip JSON through LoanCaseState serialization and reconstruct
    restored = LoanCaseState.from_json_str(state.to_json_str())
    reconstructed, orphans = reconstruct_document_package_from_state(
        app.applicant_id, restored.documents
    )
    assert orphans == {}
    assert getattr(reconstructed, override_key) == override_val
    assert reconstructed.is_complete is False

    # Downstream decision cannot treat the package as verified or APPROVE
    upstream = _run_all_upstream(restored)
    _, out = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(upstream)
    payload = UnderwritingDecisionPayload.model_validate(out.findings)
    assert payload.decision_result is not None
    assert payload.decision_result.recommendation == DecisionOutcome.MANUAL_REVIEW
    expected_status = "CONFLICT" if override_key == "field_conflicts" else "UNVERIFIED"
    assert payload.decision_result.document_verification_status == expected_status
    assert (
        payload.ai_recommendation
        == AIUnderwritingRecommendation.RECOMMEND_MANUAL_REVIEW
    )
    assert any(expected_msg_substr in r.description.lower() for r in payload.reasons)
    assert payload.human_review_required is True
    assert payload.final_loan_execution_authorized is False


def test_zero_classification_confidence_and_provenance_preserved() -> None:
    app = _sample_applicant()
    pkg = _clean_package(app)
    # Set explicit 0.0 confidence and UNCLASSIFIED status on one doc + custom evidence on another
    pkg.documents_found[0].classification_confidence = 0.0
    pkg.documents_found[0].classification_status = "UNCLASSIFIED"
    pkg.documents_found[0].classification_evidence = ""
    pkg.documents_found[1].classification_evidence = "ORIGINAL_GOVT_ID_HEADER"

    state = _state_from_pkg(app, pkg)
    assert state.documents.status == AgentLifecycleStatus.REQUIRES_REVIEW

    reconstructed, _ = reconstruct_document_package_from_state(
        app.applicant_id, state.documents
    )
    # 0.0 MUST stay 0.0 (never inflated to 0.9), and original evidence is untouched
    doc0 = reconstructed.documents_found[0]
    doc1 = reconstructed.documents_found[1]
    assert doc0.classification_confidence == 0.0
    assert doc0.classification_evidence == ""
    assert doc1.classification_evidence == "ORIGINAL_GOVT_ID_HEADER"
    assert doc0.document_id in reconstructed.unclassified_documents
    assert doc0.is_reconstructed is True
    assert doc0.reconstruction_source == "LoanCaseState.documents.document_references"
    assert "RECONSTRUCTED_FROM_LOAN_CASE_STATE" in doc0.classification_signals
    assert reconstructed.is_reconstructed is True
    assert reconstructed.package_dir == "reconstructed://loan_case_state"


def test_orphan_fields_cannot_fabricate_documents_and_reconstructed_not_verified() -> (
    None
):
    app = _sample_applicant()
    pkg = _clean_package(app)
    state = _state_from_pkg(app, pkg)

    # Inject an orphan field referencing a document that was NEVER in document_references
    state.documents.extracted_fields["bonus_income"] = ExtractedField(
        field_name="bonus_income",
        value=25000.0,
        confidence=0.99,
        source_document="ghost_bonus_letter.pdf",
        page_number=1,
        evidence="Bonus: 25000",
    )

    reconstructed, orphans = reconstruct_document_package_from_state(
        app.applicant_id, state.documents
    )
    assert "bonus_income" in orphans
    assert all(
        d.document_id != "ghost_bonus_letter.pdf" for d in reconstructed.documents_found
    )
    assert reconstructed.is_complete is False

    # Also run full decision pipeline and ensure:
    # 1) No ghost ClassifiedDocument fabricated
    # 2) Positive factors do NOT claim "mandatory supporting document(s) verified" for reconstructed docs
    # 3) Orphan field triggers manual review and is retained in payload.unresolved_orphan_fields
    upstream = _run_all_upstream(state)
    _, out = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(upstream)
    payload = UnderwritingDecisionPayload.model_validate(out.findings)
    assert any(
        o["field_name"] == "bonus_income" for o in payload.unresolved_orphan_fields
    )
    assert (
        payload.ai_recommendation
        == AIUnderwritingRecommendation.RECOMMEND_MANUAL_REVIEW
    )
    assert payload.decision_result is not None
    assert payload.decision_result.recommendation == DecisionOutcome.MANUAL_REVIEW
    assert not any(
        "mandatory supporting document(s) verified" in pf.lower()
        for pf in payload.positive_findings
    )

    # Clean reconstructed docs without orphans also must NOT falsely claim verified originals
    clean_state = _run_all_upstream(_state_from_pkg(app, _clean_package(app)))
    _, clean_out = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(
        clean_state
    )
    clean_payload = UnderwritingDecisionPayload.model_validate(clean_out.findings)
    assert not any(
        "mandatory supporting document(s) verified" in pf.lower()
        for pf in clean_payload.positive_findings
    )


# ---------------------------------------------------------------------------
# Specialist Execution Status & Legacy Compatibility Tests (Cases 9 - 12)
# ---------------------------------------------------------------------------


def test_failed_workflow_execution_overrides_stale_completed_section() -> None:
    app = _sample_applicant()
    state = _run_all_upstream(_state_from_pkg(app, _clean_package(app)))

    # Sanity: domain section still says COMPLETED and has valid ml_risk_result from run 1
    assert state.credit_risk.status == AgentLifecycleStatus.COMPLETED
    assert state.credit_risk.ml_risk_result is not None

    # Now simulate a retry failure recorded only in workflow.agent_execution_statuses
    state.workflow.agent_execution_statuses[AgentIdentifier.CREDIT_RISK.value] = (
        AgentExecutionMetadata(
            agent_id=AgentIdentifier.CREDIT_RISK,
            status=AgentLifecycleStatus.FAILED,
            error_message="Retry crashed while reloading feature artifact",
        )
    )

    updated, out = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(state)
    payload = UnderwritingDecisionPayload.model_validate(out.findings)
    assert "credit_risk:failed" in payload.incomplete_specialist_agents
    assert (
        payload.ai_recommendation
        == AIUnderwritingRecommendation.INSUFFICIENT_INFORMATION
    )
    assert payload.credit_risk_summary is None
    assert payload.decision_result is not None
    assert payload.decision_result.recommendation == DecisionOutcome.MANUAL_REVIEW
    assert payload.decision_result.agent_statuses.get("risk_agent") == "FAILED"
    assert updated.decision_reasoning.human_review_required is True
    assert updated.decision_reasoning.final_loan_execution_authorized is False


@pytest.mark.parametrize(
    "status_under_test",
    [
        AgentLifecycleStatus.PARTIAL,
        AgentLifecycleStatus.REQUIRES_REVIEW,
        AgentLifecycleStatus.SKIPPED,
        AgentLifecycleStatus.PENDING,
    ],
)
def test_partial_requires_review_skipped_pending_block_silent_approval(
    status_under_test: AgentLifecycleStatus,
) -> None:
    app = _sample_applicant()
    state = _run_all_upstream(_state_from_pkg(app, _clean_package(app)))
    state.workflow.agent_execution_statuses[
        AgentIdentifier.FINANCIAL_ANALYSIS.value
    ] = AgentExecutionMetadata(
        agent_id=AgentIdentifier.FINANCIAL_ANALYSIS,
        status=status_under_test,
    )

    _, out = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(state)
    payload = UnderwritingDecisionPayload.model_validate(out.findings)
    assert any(
        item == f"financial_analysis:{status_under_test.value}"
        for item in payload.incomplete_specialist_agents
    )
    assert payload.ai_recommendation != AIUnderwritingRecommendation.RECOMMEND_APPROVAL
    assert payload.decision_result is not None
    assert payload.decision_result.recommendation != DecisionOutcome.APPROVE


def test_missing_execution_record_not_assumed_success_and_legacy_compat() -> None:
    app = _sample_applicant()
    state = _run_all_upstream(_state_from_pkg(app, _clean_package(app)))

    # Domain section appears COMPLETED, but workflow execution telemetry is absent
    state.workflow.agent_execution_statuses.pop(AgentIdentifier.CREDIT_RISK.value, None)

    _, out = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(state)
    payload = UnderwritingDecisionPayload.model_validate(out.findings)
    assert (
        "credit_risk:missing_execution_record" in payload.incomplete_specialist_agents
    )
    assert payload.ai_recommendation != AIUnderwritingRecommendation.RECOMMEND_APPROVAL
    assert payload.decision_result is not None
    assert payload.decision_result.recommendation == DecisionOutcome.MANUAL_REVIEW
    assert payload.decision_result.agent_statuses.get("risk_agent") == "PENDING"
    assert any(
        "missing workflow execution telemetry" in req.lower()
        for req in payload.outstanding_human_review_requirements
    )

    # Legacy deterministic agents & facades remain compatible (Case 12 & 20)
    elig = EligibilityAgent().evaluate(app)
    risk = RiskAgent().assess(app)
    anom = FraudAnomalyAgent().detect(_clean_package(app), applicant_profile=app)
    legacy_dec = DecisionReasoningAgent().decide(
        app, elig, risk, anom, _clean_package(app)
    )
    assert legacy_dec.human_review_required is True


# ---------------------------------------------------------------------------
# Human Verification Authorization & Mixed State Tests (Cases 13 - 17)
# ---------------------------------------------------------------------------


def _review_event(
    *,
    app_id: str,
    reviewer_role: str | None,
    reason: str = "Verified KYC applicant_name and government ID.",
    reviewer_id: str = "UW-201",
    action: HumanReviewAction = HumanReviewAction.APPROVE,
) -> HumanReviewEvent:
    return HumanReviewEvent(
        review_id="REV-ROLE-TEST",
        source_run_id="RUN-1",
        application_id=app_id,
        applicant_id=app_id,
        original_ai_recommendation="APPROVE",
        original_pipeline_status="SUCCESS",
        action=action,
        human_decision="APPROVE" if action == HumanReviewAction.APPROVE else None,
        reviewer_id=reviewer_id,
        reviewer_role=reviewer_role,
        decision_reason=reason,
        previous_review_status=ReviewStatus.IN_REVIEW,
        new_review_status=ReviewStatus.APPROVED,
        submission_hash="hash-role",
        review_timestamp=datetime.now(timezone.utc),
    )


@pytest.mark.parametrize("bad_role", [None, "", "   ", "LOAN_OFFICER", "APPLICANT"])
def test_missing_empty_or_unauthorized_reviewer_role_cannot_verify_field(
    bad_role: str | None,
) -> None:
    app = _sample_applicant()
    state = _state_from_pkg(app, _clean_package(app))
    state.workflow.human_review_events.append(
        _review_event(app_id=app.applicant_id, reviewer_role=bad_role)
    )

    updated, out = VerificationAgent(enable_llm=False).execute_on_state(state)
    payload = VerificationPayload.model_validate(out.findings)
    assert updated.verification.verified_fields == {}
    assert all(
        f.finding_status != VerificationStatus.HUMAN_VERIFIED for f in payload.findings
    )


def test_mixed_verification_retains_consistent_requirements_without_reverify_verified() -> (
    None
):
    app = _sample_applicant()
    state = _state_from_pkg(app, _clean_package(app))
    # Properly authorized UNDERWRITER verifies ONLY applicant_name / identity
    state.workflow.human_review_events.append(
        _review_event(
            app_id=app.applicant_id,
            reviewer_role="UNDERWRITER",
            reason="Verified KYC applicant_name against passport.",
        )
    )

    cur, _ = ExtractionEvaluationAgent(enable_llm=False).execute_on_state(state)
    cur, ver_out = VerificationAgent(enable_llm=False).execute_on_state(cur)
    ver_payload = VerificationPayload.model_validate(ver_out.findings)
    by_field = {f.field_id: f for f in ver_payload.findings}

    # Case 17: Authorized field-level verification works selectively
    assert (
        by_field["applicant_name"].finding_status == VerificationStatus.HUMAN_VERIFIED
    )
    assert by_field["monthly_income"].finding_status == VerificationStatus.CONSISTENT
    assert cur.verification.verified_fields == {"applicant_name": app.name}

    cur, _ = FinancialAnalysisAgent(enable_llm=False).execute_on_state(cur)
    cur, _ = FraudInvestigationAgent(enable_llm=False).execute_on_state(cur)
    cur, _ = CreditRiskAgent(enable_llm=False).execute_on_state(cur)

    _, dec_out = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(cur)
    dec_payload = UnderwritingDecisionPayload.model_validate(dec_out.findings)

    # Case 16: CONSISTENT requirements must remain for bank_balance, existing_emi, monthly_income
    # while NOT requesting re-verification of already HUMAN_VERIFIED applicant_name
    consistent_reqs = [
        req
        for req in dec_payload.outstanding_human_review_requirements
        if "CONSISTENT" in req
    ]
    assert len(consistent_reqs) == 1
    req_text = consistent_reqs[0]
    assert "monthly_income" in req_text
    assert "existing_emi" in req_text
    assert "bank_balance" in req_text
    assert "applicant_name" not in req_text
    assert dec_payload.human_review_required is True
    assert dec_payload.final_loan_execution_authorized is False


# ---------------------------------------------------------------------------
# Additional Integrity Tests (Cases 18 - 20)
# ---------------------------------------------------------------------------


def test_financial_confidence_recognizes_bank_balance_and_forbids_extra_payload_fields() -> (
    None
):
    app = _sample_applicant()
    # Replace closing_balance with bank_balance only
    fields = _full_consistent_fields(app)
    bal = fields.pop("closing_balance")
    fields["bank_balance"] = ExtractedField(
        field_name="bank_balance",
        value=bal.value,
        confidence=bal.confidence,
        source_document="bank_statement.pdf",
        page_number=2,
        evidence="Bank Balance: 400000",
    )
    pkg = _clean_package(app, all_extracted_fields=fields)
    for d in pkg.documents_found:
        if d.document_id == "bank_statement.pdf":
            d.extracted_fields.pop("closing_balance", None)
            d.extracted_fields["bank_balance"] = fields["bank_balance"]

    state = _state_from_pkg(app, pkg)
    _, out = FinancialAnalysisAgent(enable_llm=False).execute_on_state(state)
    assert out.confidence is not None
    assert out.confidence.value == 1.0

    # Extra="forbid" enforced consistently across all 6 specialist payload models
    for payload_cls, min_kwargs in [
        (ExtractionEvaluationPayload, {}),
        (VerificationPayload, {}),
        (FinancialAnalysisPayload, {}),
        (FraudInvestigationPayload, {}),
        (CreditRiskPayload, {}),
        (
            UnderwritingDecisionPayload,
            {"ai_recommendation": AIUnderwritingRecommendation.RECOMMEND_MANUAL_REVIEW},
        ),
    ]:
        with pytest.raises(ValidationError):
            payload_cls(**min_kwargs, unexpected_extra_field="boom")


def test_no_duplicate_evidence_references_and_aligned_document_matching() -> None:
    app = _sample_applicant()
    fields = _full_consistent_fields(app)
    pkg = _clean_package(app, all_extracted_fields=fields)
    # Give bank_statement a non-filename document_id ("DOC-BANK-1") to verify aligned matching
    for d in pkg.documents_found:
        if d.document_id == "bank_statement.pdf":
            d.document_id = "DOC-BANK-1"
            d.document_type = "bank_statement"

    state = _state_from_pkg(app, pkg)
    fraud_pkg = FraudInvestigationAgent._build_package_target(
        app.applicant_id, state.documents
    )
    dec_pkg, orphans = reconstruct_document_package_from_state(
        app.applicant_id, state.documents
    )
    assert orphans == {}
    bank_fraud = next(
        d for d in fraud_pkg.documents_found if d.document_id == "DOC-BANK-1"
    )
    bank_dec = next(d for d in dec_pkg.documents_found if d.document_id == "DOC-BANK-1")
    assert sorted(bank_fraud.extracted_fields.keys()) == sorted(
        bank_dec.extracted_fields.keys()
    )
    assert "closing_balance" in bank_dec.extracted_fields

    # Run all 6 agents with mocked Gemini returning already-existing evidence IDs
    s1, ext_out = ExtractionEvaluationAgent(enable_llm=False).execute_on_state(state)
    s2, ver_out = VerificationAgent(enable_llm=False).execute_on_state(s1)
    s3, fin_out = FinancialAnalysisAgent(enable_llm=False).execute_on_state(s2)
    s4, fraud_out = FraudInvestigationAgent(enable_llm=False).execute_on_state(s3)

    known_risk_id = s3.financial_analysis.evidence_references[0].evidence_id
    fake_risk_client = MagicMock()
    fake_risk_client.models.generate_content.return_value = _make_gemini_response(
        f'{{"underwriter_explanation":"Risk drivers reviewed.",'
        f'"verification_recommendations":[],"uncertainty_summary":"",'
        f'"referenced_evidence_ids":["{known_risk_id}"]}}'
    )
    s5, risk_out = CreditRiskAgent(
        provider_manager=_mock_provider_manager(fake_risk_client), enable_llm=True
    ).execute_on_state(s4)

    known_dec_id = s5.credit_risk.evidence_references[0].evidence_id
    fake_dec_client = MagicMock()
    fake_dec_client.models.generate_content.return_value = _make_gemini_response(
        f'{{"executive_summary":"Summary aligned with specialist findings.",'
        f'"cross_agent_conflicts":[],"underwriter_questions":[],'
        f'"referenced_evidence_ids":["{known_dec_id}","{known_risk_id}"]}}'
    )
    _, dec_out = UnderwritingDecisionAgent(
        provider_manager=_mock_provider_manager(fake_dec_client), enable_llm=True
    ).execute_on_state(s5)

    for label, out_contract in [
        ("extraction", ext_out),
        ("verification", ver_out),
        ("financial", fin_out),
        ("fraud", fraud_out),
        ("credit_risk", risk_out),
        ("decision", dec_out),
    ]:
        ids = [ref.evidence_id for ref in out_contract.evidence_references]
        assert len(ids) == len(set(ids)), f"Duplicate evidence IDs in {label}"
