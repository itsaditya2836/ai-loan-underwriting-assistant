"""Phase 2B tests: Shared LoanCaseState, provenance, confidence, and agent contracts."""

from __future__ import annotations

import json
import sqlite3

import pytest
from pydantic import ValidationError

from app.schemas import (
    AgentExecutionAuditRecord,
    AgentExecutionMetadata,
    AgentIdentifier,
    AgentInputContract,
    AgentLifecycleStatus,
    AgentOutputContract,
    Applicant,
    BudgetReservationRecord,
    BudgetReservationStatus,
    CalibrationStatus,
    CaseIdentity,
    CaseWorkflowStatus,
    ClassifiedDocument,
    ConfidenceAssessment,
    ConfidenceScale,
    ConfidenceSource,
    CreditRiskState,
    DecisionOutcome,
    DecisionReasoningResult,
    DecisionReasoningState,
    DocumentPackageResult,
    DocumentProcessingState,
    EvidenceReference,
    EvidenceSourceType,
    ExtractedField,
    FraudInvestigationState,
    LoanCaseState,
    OrchestrationStatus,
    RiskLevel,
    RiskResult,
    UnderwritingAnalysisResult,
    validate_agent_status_transition,
)


def _sample_applicant(app_id: str = "APP9001") -> Applicant:
    return Applicant(
        applicant_id=app_id,
        name="Synthetic Applicant",
        age=32,
        employment_type="Salaried",
        employment_years=6.0,
        monthly_income=85000.0,
        existing_emi=10000.0,
        loan_amount=500000.0,
        loan_tenure=36,
        credit_score=765,
        bank_balance=250000.0,
    )


def test_loan_case_state_construction_and_json_roundtrip() -> None:
    app = _sample_applicant()
    state = LoanCaseState(
        identity=CaseIdentity(
            case_id="CASE-SYN-01",
            application_id="APP9001",
            applicant_id="APP9001",
        ),
        applicant_profile=app,
    )
    raw_json = state.to_json_str()
    restored = LoanCaseState.from_json_str(raw_json)
    assert restored.identity.case_id == "CASE-SYN-01"
    assert restored.identity.schema_version == "2.0.0"
    assert restored.applicant_profile is not None
    assert restored.applicant_profile.credit_score == 765
    assert restored.decision_reasoning.human_review_required is True
    assert restored.decision_reasoning.final_loan_execution_authorized is False


def test_schema_version_and_invalid_state_rejections() -> None:
    # Incompatible schema version rejected
    with pytest.raises(ValidationError):
        CaseIdentity(
            application_id="APP9001",
            applicant_id="APP9001",
            schema_version="1.0.0",
        )

    # Applicant ID mismatch rejected
    with pytest.raises(ValidationError):
        LoanCaseState(
            identity=CaseIdentity(application_id="APP9001", applicant_id="APP9001"),
            applicant_profile=_sample_applicant("OTHER_ID"),
        )

    # Anomalies cannot be marked as proof of fraud
    with pytest.raises(ValidationError):
        FraudInvestigationState(proof_of_fraud_claimed=True)

    # Decision reasoning cannot bypass human review or authorize execution
    with pytest.raises(ValidationError):
        DecisionReasoningState(human_review_required=False)
    with pytest.raises(ValidationError):
        DecisionReasoningState(final_loan_execution_authorized=True)

    # Credit risk score cannot contradict authoritative ML risk score
    ml_risk = RiskResult(
        applicant_id="APP9001",
        risk_score=22.5,
        risk_category=RiskLevel.LOW,
    )
    with pytest.raises(ValidationError):
        LoanCaseState(
            identity=CaseIdentity(application_id="APP9001", applicant_id="APP9001"),
            credit_risk=CreditRiskState(ml_risk_result=ml_risk, risk_score=80.0),
        )


def test_evidence_provenance_and_confidence_guardrails() -> None:
    # LLM interpretation cannot claim verified documentary status
    with pytest.raises(ValidationError):
        EvidenceReference(
            source_type=EvidenceSourceType.LLM_INTERPRETATION,
            field_or_section="monthly_income",
            verification_status="valid",
        )

    inferred_ev = EvidenceReference(
        source_type=EvidenceSourceType.LLM_INTERPRETATION,
        field_or_section="repayment_capacity",
        extracted_value_ref="Adequate buffer noted",
        verification_status="inferred",
    )
    assert inferred_ev.is_inference is True

    # LLM self-assessed confidence cannot claim CALIBRATED
    with pytest.raises(ValidationError):
        ConfidenceAssessment(
            value=0.92,
            scale=ConfidenceScale.UNIT_INTERVAL_0_1,
            source=ConfidenceSource.LLM_SELF_ASSESSED,
            calibration_status=CalibrationStatus.CALIBRATED,
        )

    valid_llm_conf = ConfidenceAssessment(
        value=0.85,
        scale=ConfidenceScale.UNIT_INTERVAL_0_1,
        source=ConfidenceSource.LLM_SELF_ASSESSED,
        calibration_status=CalibrationStatus.UNCALIBRATED_LLM_SELF_REPORT,
        uncertainty_notes=["Requires cross-check against bank statement credits."],
    )
    assert (
        valid_llm_conf.calibration_status
        == CalibrationStatus.UNCALIBRATED_LLM_SELF_REPORT
    )


def test_agent_contracts_partial_outputs_and_status_transitions() -> None:
    identity = CaseIdentity(application_id="APP9001", applicant_id="APP9001")
    inp = AgentInputContract(
        identity=identity,
        state_sections={"financial_analysis": {"monthly_income": 85000.0}},
        available_evidence=[],
        required_output_schema="AgentOutputContract",
        execution_context={"provider": "gemini", "model": "gemini-3.1-flash-lite"},
    )
    assert inp.execution_context["provider"] == "gemini"

    # Partial agent output works without forcing irrelevant fields
    partial_out = AgentOutputContract(
        agent_id=AgentIdentifier.VERIFICATION,
        status=AgentLifecycleStatus.PARTIAL,
        findings={"checked_fields": ["name", "monthly_income"]},
        uncertainty_notes=["Employer letter missing page 2."],
    )
    assert partial_out.status == AgentLifecycleStatus.PARTIAL

    # Failed status requires explicit error explanation
    with pytest.raises(ValidationError):
        AgentOutputContract(
            agent_id=AgentIdentifier.FRAUD_INVESTIGATION,
            status=AgentLifecycleStatus.FAILED,
            errors=[],
        )

    # Legal vs illegal lifecycle transitions
    assert (
        validate_agent_status_transition(
            AgentLifecycleStatus.PENDING, AgentLifecycleStatus.RUNNING
        )
        == AgentLifecycleStatus.RUNNING
    )
    assert (
        validate_agent_status_transition(
            AgentLifecycleStatus.RUNNING, AgentLifecycleStatus.REQUIRES_REVIEW
        )
        == AgentLifecycleStatus.REQUIRES_REVIEW
    )
    with pytest.raises(ValueError):
        validate_agent_status_transition(
            AgentLifecycleStatus.SKIPPED, AgentLifecycleStatus.COMPLETED
        )


def test_sensitive_info_scrubbing_and_raw_text_exclusion() -> None:
    doc = ClassifiedDocument(
        document_id="DOC-1",
        file_path="/tmp/synthetic/salary_slip.pdf",
        document_type="salary_slip",
        classification_confidence=0.95,
        classification_evidence="SALARY SLIP",
        raw_text="SECRET_RAW_FULL_PDF_BODY_DO_NOT_PERSIST",
        extracted_fields={
            "net_salary": ExtractedField(
                field_name="net_salary",
                value=85000.0,
                confidence=0.98,
                source_document="salary_slip.pdf",
                page_number=1,
                evidence="Net Salary: 85,000",
            )
        },
    )
    pkg = DocumentPackageResult(
        applicant_id="APP9001",
        package_dir="/tmp/synthetic",
        documents_found=[doc],
        is_complete=True,
        all_extracted_fields=doc.extracted_fields,
    )
    doc_state = DocumentProcessingState.from_document_package_result(pkg)
    serialized = json.dumps(doc_state.model_dump(mode="json"))
    assert "SECRET_RAW_FULL_PDF_BODY_DO_NOT_PERSIST" not in serialized
    assert len(doc_state.document_references) == 1
    assert doc_state.document_references[0].document_id == "DOC-1"

    # Secrets scrubbed automatically in metadata & evidence refs
    meta = AgentExecutionMetadata(
        agent_id=AgentIdentifier.FINANCIAL_ANALYSIS,
        status=AgentLifecycleStatus.FAILED,
        error_message="Call failed with AIzaFakeKeySecret1234567890",
    )
    assert "AIzaFakeKeySecret1234567890" not in (meta.error_message or "")


def test_bridge_from_existing_models_and_sqlite_snapshot_roundtrip() -> None:
    app = _sample_applicant("APP9002")
    analysis = UnderwritingAnalysisResult(
        application_id="APP9002",
        applicant_id="APP9002",
        orchestration_status=OrchestrationStatus.SUCCESS,
        risk_result=RiskResult(
            applicant_id="APP9002",
            risk_score=18.5,
            risk_category=RiskLevel.LOW,
            explanation="Strong bureau score and low DTI.",
        ),
    )
    decision = DecisionReasoningResult(
        application_id="APP9002",
        applicant_id="APP9002",
        recommendation=DecisionOutcome.APPROVE,
        confidence=90.0,
        summary="Meets all baseline policy criteria; pending human underwriter sign-off.",
    )
    state = LoanCaseState.from_analysis_result(
        analysis, decision=decision, applicant=app
    )
    assert state.workflow.workflow_status == CaseWorkflowStatus.AWAITING_HUMAN_REVIEW
    assert state.decision_reasoning.recommendation == DecisionOutcome.APPROVE
    assert state.decision_reasoning.human_review_required is True
    assert state.credit_risk.risk_score == 18.5

    # Verify SQLite persistence compatibility using in-memory SQLite + contracts
    snap = state.to_snapshot_record()
    audit_row = AgentExecutionAuditRecord(
        execution_id="EXE-1",
        case_id=state.identity.case_id,
        application_id=state.identity.application_id,
        agent_id=AgentIdentifier.CREDIT_RISK.value,
        status=AgentLifecycleStatus.COMPLETED.value,
        provider="gemini",
        model="gemini-3.1-flash-lite",
        estimated_cost_usd=0.00025,
        cost_basis="PROVIDER_REPORTED_TOKENS",
    )
    budget_row = BudgetReservationRecord(
        application_id="APP9002",
        provider="gemini",
        model="gemini-3.1-flash-lite",
        reserved_cost_usd=0.001,
        settled_cost_usd=0.00025,
        status=BudgetReservationStatus.SETTLED,
    )

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE snapshots (snapshot_id TEXT PRIMARY KEY, application_id TEXT, state_json TEXT)"
    )
    conn.execute(
        "INSERT INTO snapshots VALUES (?, ?, ?)",
        (snap.snapshot_id, snap.application_id, snap.state_json),
    )
    row = conn.execute(
        "SELECT state_json FROM snapshots WHERE snapshot_id = ?", (snap.snapshot_id,)
    ).fetchone()
    conn.close()

    reloaded_state = LoanCaseState.from_json_str(row[0])
    assert reloaded_state.identity.case_id == state.identity.case_id
    assert audit_row.cost_basis == "PROVIDER_REPORTED_TOKENS"
    assert budget_row.status == BudgetReservationStatus.SETTLED
