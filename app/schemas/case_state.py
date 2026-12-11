"""Versioned, modular shared LoanCaseState for multi-agent underwriting coordination.

Composes all existing domain Pydantic models (Applicant, ExtractedField,
EligibilityResult, AnomalyResult, RiskResult, DecisionReasoningResult, HumanReviewEvent)
without duplicating business logic or persisting unnecessary raw document text.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.llm.schemas import WorkflowProviderRouting
from app.risk.contract_version import FEATURE_CONTRACT_VERSION
from app.schemas.agent_contracts import (
    AgentExecutionMetadata,
    AgentIdentifier,
    AgentLifecycleStatus,
    CaseIdentity,
)
from app.schemas.anomaly import AnomalyFlag, AnomalyResult, AnomalySeverity
from app.schemas.applicant import (
    Applicant,
    DocumentPackageResult,
    EligibilityResult,
    EligibilityRuleResult,
    ExtractedField,
    RiskLevel,
    RiskResult,
)
from app.schemas.decision import (
    DecisionOutcome,
    DecisionReason,
    DecisionReasoningResult,
)
from app.schemas.persistence import CaseStateSnapshotRecord
from app.schemas.provenance import (
    CalibrationStatus,
    ConfidenceAssessment,
    ConfidenceScale,
    ConfidenceSource,
    EvidenceReference,
    EvidenceSourceType,
)
from app.schemas.review import HumanReviewEvent, ReviewStatus
from app.schemas.underwriting import AgentStatus, UnderwritingAnalysisResult

_SAFE_THREAD_ID_CHARS = ""

RECONCILIATION_FIELD_GROUPS: Dict[str, FrozenSet[str]] = {
    "applicant_name": frozenset({"applicant_name", "employee_name", "account_holder"}),
    "employee_name": frozenset({"applicant_name", "employee_name", "account_holder"}),
    "account_holder": frozenset({"applicant_name", "employee_name", "account_holder"}),
    "monthly_income": frozenset(
        {
            "monthly_income",
            "declared_monthly_income",
            "net_salary",
            "net_income",
            "salary_credit",
        }
    ),
    "net_salary": frozenset(
        {
            "monthly_income",
            "declared_monthly_income",
            "net_salary",
            "net_income",
            "salary_credit",
        }
    ),
    "bank_balance": frozenset(
        {
            "bank_balance",
            "declared_bank_balance",
            "closing_balance",
            "account_balance",
        }
    ),
    "closing_balance": frozenset(
        {
            "bank_balance",
            "declared_bank_balance",
            "closing_balance",
            "account_balance",
        }
    ),
    "existing_emi": frozenset({"existing_emi", "declared_existing_emi", "emi_debit"}),
    "emi_debit": frozenset({"existing_emi", "declared_existing_emi", "emi_debit"}),
    "employer_name": frozenset({"employer_name", "business_name"}),
    "business_name": frozenset({"employer_name", "business_name"}),
}


def expand_reconciled_fields(field_names: Sequence[str]) -> Set[str]:
    """Expand reconciled field identifier(s) to their linked documentary field names."""
    expanded: Set[str] = set()
    for raw in field_names or ():
        key = str(raw or "").strip()
        if not key:
            continue
        expanded.add(key)
        group = RECONCILIATION_FIELD_GROUPS.get(key)
        if group:
            expanded.update(group)
    return expanded


class CaseWorkflowStatus(str, Enum):
    """Aggregate lifecycle state of a LoanCaseState instance."""

    CREATED = "created"
    INTAKE_COMPLETE = "intake_complete"
    EVALUATING = "evaluating"
    PARTIAL_COMPLETE = "partial_complete"
    AWAITING_HUMAN_REVIEW = "awaiting_human_review"
    ESCALATED = "escalated"
    AWAITING_ADDITIONAL_INFORMATION = "awaiting_additional_information"
    HUMAN_REVIEWED = "human_reviewed"
    APPROVED = "approved"
    REJECTED = "rejected"
    CORRECTED = "corrected"
    FAILED = "failed"


ALLOWED_WORKFLOW_TRANSITIONS: Dict[
    CaseWorkflowStatus, FrozenSet[CaseWorkflowStatus]
] = {
    CaseWorkflowStatus.CREATED: frozenset(
        {
            CaseWorkflowStatus.CREATED,
            CaseWorkflowStatus.INTAKE_COMPLETE,
            CaseWorkflowStatus.PARTIAL_COMPLETE,
            CaseWorkflowStatus.EVALUATING,
            CaseWorkflowStatus.FAILED,
        }
    ),
    CaseWorkflowStatus.INTAKE_COMPLETE: frozenset(
        {
            CaseWorkflowStatus.INTAKE_COMPLETE,
            CaseWorkflowStatus.EVALUATING,
            CaseWorkflowStatus.PARTIAL_COMPLETE,
            CaseWorkflowStatus.AWAITING_HUMAN_REVIEW,
            CaseWorkflowStatus.FAILED,
        }
    ),
    CaseWorkflowStatus.EVALUATING: frozenset(
        {
            CaseWorkflowStatus.EVALUATING,
            CaseWorkflowStatus.PARTIAL_COMPLETE,
            CaseWorkflowStatus.AWAITING_HUMAN_REVIEW,
            CaseWorkflowStatus.ESCALATED,
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION,
            CaseWorkflowStatus.HUMAN_REVIEWED,
            CaseWorkflowStatus.APPROVED,
            CaseWorkflowStatus.REJECTED,
            CaseWorkflowStatus.FAILED,
        }
    ),
    CaseWorkflowStatus.PARTIAL_COMPLETE: frozenset(
        {
            CaseWorkflowStatus.PARTIAL_COMPLETE,
            CaseWorkflowStatus.EVALUATING,
            CaseWorkflowStatus.AWAITING_HUMAN_REVIEW,
            CaseWorkflowStatus.ESCALATED,
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION,
            CaseWorkflowStatus.FAILED,
        }
    ),
    CaseWorkflowStatus.AWAITING_HUMAN_REVIEW: frozenset(
        {
            CaseWorkflowStatus.AWAITING_HUMAN_REVIEW,
            CaseWorkflowStatus.ESCALATED,
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION,
            CaseWorkflowStatus.HUMAN_REVIEWED,
            CaseWorkflowStatus.APPROVED,
            CaseWorkflowStatus.REJECTED,
            CaseWorkflowStatus.FAILED,
        }
    ),
    CaseWorkflowStatus.ESCALATED: frozenset(
        {
            CaseWorkflowStatus.ESCALATED,
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION,
            CaseWorkflowStatus.AWAITING_HUMAN_REVIEW,
            CaseWorkflowStatus.HUMAN_REVIEWED,
            CaseWorkflowStatus.APPROVED,
            CaseWorkflowStatus.REJECTED,
            CaseWorkflowStatus.FAILED,
        }
    ),
    CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION: frozenset(
        {
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION,
            CaseWorkflowStatus.ESCALATED,
            CaseWorkflowStatus.AWAITING_HUMAN_REVIEW,
            CaseWorkflowStatus.HUMAN_REVIEWED,
            CaseWorkflowStatus.APPROVED,
            CaseWorkflowStatus.REJECTED,
            CaseWorkflowStatus.FAILED,
        }
    ),
    # Terminal review states never mutate in-place; corrections spawn a linked CORRECTED thread.
    CaseWorkflowStatus.HUMAN_REVIEWED: frozenset({CaseWorkflowStatus.CORRECTED}),
    CaseWorkflowStatus.APPROVED: frozenset({CaseWorkflowStatus.CORRECTED}),
    CaseWorkflowStatus.REJECTED: frozenset({CaseWorkflowStatus.CORRECTED}),
    CaseWorkflowStatus.CORRECTED: frozenset({CaseWorkflowStatus.CORRECTED}),
    CaseWorkflowStatus.FAILED: frozenset({CaseWorkflowStatus.FAILED}),
}


def validate_workflow_status_transition(
    previous: CaseWorkflowStatus, target: CaseWorkflowStatus
) -> None:
    """Validate an explicit CaseWorkflowStatus state-machine transition."""
    allowed = ALLOWED_WORKFLOW_TRANSITIONS.get(previous, frozenset())
    if target not in allowed:
        raise ValueError(
            f"Invalid workflow transition '{previous.value}' -> '{target.value}'."
        )


class DocumentReferenceSummary(BaseModel):
    """Compact, raw-text-free metadata reference for an ingested document."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    document_type: str
    classification_status: str = "CLASSIFIED"
    classification_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    classification_evidence: str = ""
    extraction_method: str = "digital"
    is_scanned: bool = False
    page_count: int = Field(default=1, ge=1)
    content_sha256: Optional[str] = None
    filename: Optional[str] = None
    origin_type: Optional[str] = None
    superseded_by_filename: Optional[str] = None
    superseded_fields: List[str] = Field(default_factory=list)
    superseded_at: Optional[str] = None
    field_validations: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    extracted_fields: Dict[str, ExtractedField] = Field(default_factory=dict)
    pdf_forensics: Dict[str, Any] = Field(default_factory=dict)


class DocumentProcessingState(BaseModel):
    """Document intake, classification, extraction, and validation state slice."""

    model_config = ConfigDict(extra="forbid")

    document_references: List[DocumentReferenceSummary] = Field(default_factory=list)
    document_classifications: Dict[str, str] = Field(default_factory=dict)
    documents_missing: List[str] = Field(default_factory=list)
    extracted_fields: Dict[str, ExtractedField] = Field(default_factory=dict)
    extraction_validation_results: Dict[str, Any] = Field(default_factory=dict)
    extraction_confidence: Optional[ConfidenceAssessment] = None
    evidence_references: List[EvidenceReference] = Field(default_factory=list)
    processing_status: str = "pending"
    status: AgentLifecycleStatus = AgentLifecycleStatus.PENDING

    @classmethod
    def from_document_package_result(
        cls, pkg: DocumentPackageResult
    ) -> "DocumentProcessingState":
        """Construct compact DocumentProcessingState from Stage 3 DocumentPackageResult without raw_text."""
        from app.document_processing.security import sanitize_processing_error

        refs: List[DocumentReferenceSummary] = []
        classifications: Dict[str, str] = {}
        evidence_refs: List[EvidenceReference] = []
        confidences: List[float] = []

        for doc in pkg.documents_found:
            refs.append(
                DocumentReferenceSummary(
                    document_id=doc.document_id,
                    document_type=doc.document_type,
                    classification_status=doc.classification_status,
                    classification_confidence=doc.classification_confidence,
                    classification_evidence=doc.classification_evidence,
                    extraction_method=doc.extraction_method,
                    is_scanned=doc.is_scanned,
                    page_count=doc.page_count,
                    content_sha256=doc.content_sha256,
                    filename=(
                        os.path.basename(doc.file_path)
                        if getattr(doc, "file_path", None)
                        else None
                    ),
                    origin_type=(
                        getattr(doc, "reconstruction_source", None)
                        if getattr(doc, "reconstruction_source", None)
                        in {"ORIGINAL", "SUPPLEMENTARY"}
                        else None
                    ),
                    field_validations=doc.field_validations,
                    extracted_fields=dict(doc.extracted_fields),
                    pdf_forensics=dict(getattr(doc, "pdf_forensics", {}) or {}),
                )
            )
            classifications[doc.document_id] = doc.document_type

        for fname, field in sorted(pkg.all_extracted_fields.items()):
            confidences.append(float(field.confidence))
            src_type = (
                EvidenceSourceType.OCR_TEXT
                if "ocr" in field.extraction_method.lower()
                else EvidenceSourceType.ORIGINAL_DOCUMENT
            )
            evidence_refs.append(
                EvidenceReference(
                    source_type=src_type,
                    source_document=field.source_document,
                    page_number=field.page_number,
                    field_or_section=fname,
                    extracted_value_ref=str(
                        field.masked_value
                        if field.masked_value is not None
                        else field.value
                    ),
                    extraction_method=field.extraction_method,
                    verification_status=field.validation_status,
                    is_inference=False,
                )
            )

        avg_conf = (
            round(sum(confidences) / len(confidences), 4) if confidences else None
        )
        conf_obj = (
            ConfidenceAssessment(
                value=avg_conf,
                scale=(
                    ConfidenceScale.UNIT_INTERVAL_0_1
                    if avg_conf is not None
                    else ConfidenceScale.UNAVAILABLE
                ),
                source=ConfidenceSource.DETERMINISTIC_EXTRACTION,
                calibration_status=CalibrationStatus.UNCALIBRATED_HEURISTIC,
                explanation=(
                    f"Mean heuristic extraction confidence across {len(confidences)} field(s)."
                    if avg_conf is not None
                    else "No extracted fields available to compute extraction confidence."
                ),
            )
            if confidences or pkg.documents_found
            else None
        )

        has_material_validation_issues = bool(
            pkg.invalid_fields
            or pkg.ambiguous_fields
            or pkg.field_conflicts
            or pkg.unclassified_documents
            or pkg.processing_errors
            or pkg.processing_status == "completed_with_errors"
            or any(
                ref.classification_status in ("UNCLASSIFIED", "AMBIGUOUS")
                for ref in refs
            )
            or any(
                getattr(ef, "validation_status", "valid")
                in ("invalid", "ambiguous", "unverified")
                for ef in pkg.all_extracted_fields.values()
            )
        )
        lifecycle = (
            AgentLifecycleStatus.FAILED
            if pkg.processing_status == "failed"
            else (
                AgentLifecycleStatus.REQUIRES_REVIEW
                if has_material_validation_issues
                else (
                    AgentLifecycleStatus.PARTIAL
                    if not pkg.is_complete or pkg.documents_missing
                    else AgentLifecycleStatus.COMPLETED
                )
            )
        )

        return cls(
            document_references=refs,
            document_classifications=classifications,
            documents_missing=list(pkg.documents_missing),
            extracted_fields=dict(pkg.all_extracted_fields),
            extraction_validation_results={
                "missing_fields": dict(pkg.missing_fields),
                "invalid_fields": dict(pkg.invalid_fields),
                "ambiguous_fields": dict(pkg.ambiguous_fields),
                "field_conflicts": dict(pkg.field_conflicts),
                "unclassified_documents": list(pkg.unclassified_documents),
                "package_metadata": {
                    "package_dir": pkg.package_dir,
                    "expected_documents": list(pkg.expected_documents),
                    "ocr_used": bool(pkg.ocr_used),
                    "total_pages": int(pkg.total_pages),
                    "native_text_pages": int(pkg.native_text_pages),
                    "ocr_pages": int(pkg.ocr_pages),
                    "empty_pages": int(pkg.empty_pages),
                    "failed_pages": int(pkg.failed_pages),
                    "processing_errors": [
                        sanitize_processing_error(
                            err,
                            known_paths=[pkg.package_dir] if pkg.package_dir else None,
                        )
                        for err in pkg.processing_errors
                    ],
                },
            },
            extraction_confidence=conf_obj,
            evidence_references=evidence_refs,
            processing_status=pkg.processing_status,
            status=lifecycle,
        )


class VerificationState(BaseModel):
    """Cross-document verification state comparing declared vs documentary fields."""

    model_config = ConfigDict(extra="forbid")

    verified_fields: Dict[str, Any] = Field(default_factory=dict)
    discrepancies: List[Dict[str, Any]] = Field(default_factory=list)
    resolved_conflicts: List[Dict[str, Any]] = Field(default_factory=list)
    verification_findings: List[str] = Field(default_factory=list)
    unresolved_questions: List[str] = Field(default_factory=list)
    evidence_references: List[EvidenceReference] = Field(default_factory=list)
    confidence: Optional[ConfidenceAssessment] = None
    status: AgentLifecycleStatus = AgentLifecycleStatus.PENDING


class FinancialAnalysisState(BaseModel):
    """Financial profile and strictly deterministic ratio/affordability outcomes."""

    model_config = ConfigDict(extra="forbid")

    income_details: Dict[str, Any] = Field(default_factory=dict)
    employment_information: Dict[str, Any] = Field(default_factory=dict)
    existing_liabilities: Dict[str, Any] = Field(default_factory=dict)
    emi_obligations: Dict[str, Optional[float]] = Field(default_factory=dict)
    calculated_financial_ratios: Dict[str, Optional[float]] = Field(
        default_factory=dict
    )
    affordability_results: Dict[str, Any] = Field(default_factory=dict)
    deterministic_source_version: Optional[str] = None
    evidence_references: List[EvidenceReference] = Field(default_factory=list)
    confidence: Optional[ConfidenceAssessment] = None
    status: AgentLifecycleStatus = AgentLifecycleStatus.PENDING


class FraudInvestigationState(BaseModel):
    """Anomaly & investigation state (anomalies never represent proof of fraud)."""

    model_config = ConfigDict(extra="forbid")

    anomaly_indicators: List[AnomalyFlag] = Field(default_factory=list)
    supporting_evidence: List[EvidenceReference] = Field(default_factory=list)
    severity: AnomalySeverity = AnomalySeverity.NONE
    investigation_status: AgentLifecycleStatus = AgentLifecycleStatus.PENDING
    unresolved_concerns: List[str] = Field(default_factory=list)
    anomaly_result: Optional[AnomalyResult] = None
    confidence: Optional[ConfidenceAssessment] = None
    proof_of_fraud_claimed: bool = Field(
        default=False,
        description="Invariant: anomalies never constitute proof of fraud; must remain False.",
    )

    @model_validator(mode="after")
    def _reject_fraud_proof_claim(self) -> "FraudInvestigationState":
        if self.proof_of_fraud_claimed:
            raise ValueError(
                "Anomalies or heuristic mismatches must never be represented as proof of fraud."
            )
        return self


class CreditRiskState(BaseModel):
    """Credit risk state preserving existing RandomForest model & RiskFeatureContract."""

    model_config = ConfigDict(extra="forbid")

    ml_risk_result: Optional[RiskResult] = None
    risk_features: Dict[str, Optional[float]] = Field(default_factory=dict)
    risk_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    risk_category: Optional[RiskLevel] = None
    model_version: Optional[str] = None
    feature_contract_version: str = Field(default=FEATURE_CONTRACT_VERSION)
    risk_interpretation: Optional[str] = None
    evidence_references: List[EvidenceReference] = Field(default_factory=list)
    confidence: Optional[ConfidenceAssessment] = None
    status: AgentLifecycleStatus = AgentLifecycleStatus.PENDING


class DecisionReasoningState(BaseModel):
    """Underwriting policy synthesis (decision-support only; human underwriter authorizes)."""

    model_config = ConfigDict(extra="forbid")

    eligibility_outcome: Optional[EligibilityResult] = None
    documentary_eligibility_outcome: Optional[EligibilityResult] = Field(
        default=None,
        description="Eligibility on documentary values (scope DOCUMENTARY), kept beside the declared result",
    )
    eligibility_basis: Optional[str] = Field(
        default=None,
        description="Plain statement comparing declared and documentary eligibility",
    )
    policy_rule_outcomes: List[EligibilityRuleResult] = Field(default_factory=list)
    recommendation: Optional[DecisionOutcome] = None
    decision_result: Optional[DecisionReasoningResult] = None
    reasons: List[DecisionReason] = Field(default_factory=list)
    conditions: List[str] = Field(default_factory=list)
    outstanding_review_requirements: List[str] = Field(default_factory=list)
    human_review_required: bool = Field(
        default=True,
        description="Human-in-the-loop invariant: AI output always requires authorized human review.",
    )
    final_loan_execution_authorized: bool = Field(
        default=False,
        description="Invariant: AI agent state may never authorize or execute final loan disbursement.",
    )
    evidence_references: List[EvidenceReference] = Field(default_factory=list)
    confidence: Optional[ConfidenceAssessment] = None
    status: AgentLifecycleStatus = AgentLifecycleStatus.PENDING
    ai_case_summary: Optional[str] = Field(
        default=None,
        description="LLM-written case brief for the underwriter; advisory, never decision input",
    )
    ai_case_summary_status: Optional[str] = Field(
        default=None,
        description="GENERATED, DISABLED, UNAVAILABLE (provider call failed) or WITHHELD (ungrounded)",
    )

    @model_validator(mode="after")
    def _enforce_human_authority_invariant(self) -> "DecisionReasoningState":
        if not self.human_review_required:
            raise ValueError(
                "human_review_required must remain True; automated bypassing of human review is forbidden."
            )
        if self.final_loan_execution_authorized:
            raise ValueError(
                "AI decision reasoning cannot authorize or execute final loan approval."
            )
        return self


class WorkflowMetadataState(BaseModel):
    """Cross-agent lifecycle tracking, retries, provider telemetry, and human review status."""

    model_config = ConfigDict(extra="forbid")

    workflow_status: CaseWorkflowStatus = CaseWorkflowStatus.CREATED
    state_version: int = Field(default=1, ge=1)
    agent_execution_statuses: Dict[str, AgentExecutionMetadata] = Field(
        default_factory=dict
    )
    execution_history: List[AgentExecutionMetadata] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    retries_by_agent: Dict[str, int] = Field(default_factory=dict)
    provider: Optional[str] = None
    model: Optional[str] = None
    provider_routing: Optional[WorkflowProviderRouting] = None
    fallback_events: List[Dict[str, Any]] = Field(default_factory=list)
    human_review_required: bool = True
    human_review_status: ReviewStatus = ReviewStatus.PENDING
    human_review_events: List[HumanReviewEvent] = Field(default_factory=list)
    parent_thread_id: Optional[str] = None
    parent_run_id: Optional[str] = None
    parent_review_id: Optional[str] = None
    correction_thread_ids: List[str] = Field(default_factory=list)
    additional_info_evidence: List[Dict[str, Any]] = Field(default_factory=list)
    last_supplementary_reprocess_at: Optional[datetime] = None
    last_transition_reason: Optional[str] = None
    started_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: Optional[datetime] = None


class LoanCaseState(BaseModel):
    """Unified, versioned shared state contract passed cleanly across all 7 future agents."""

    model_config = ConfigDict(extra="forbid")

    identity: CaseIdentity
    applicant_profile: Optional[Applicant] = None
    documents: DocumentProcessingState = Field(default_factory=DocumentProcessingState)
    verification: VerificationState = Field(default_factory=VerificationState)
    financial_analysis: FinancialAnalysisState = Field(
        default_factory=FinancialAnalysisState
    )
    fraud_investigation: FraudInvestigationState = Field(
        default_factory=FraudInvestigationState
    )
    credit_risk: CreditRiskState = Field(default_factory=CreditRiskState)
    decision_reasoning: DecisionReasoningState = Field(
        default_factory=DecisionReasoningState
    )
    workflow: WorkflowMetadataState = Field(default_factory=WorkflowMetadataState)

    @model_validator(mode="after")
    def _validate_cross_section_consistency(self) -> "LoanCaseState":
        if (
            self.applicant_profile is not None
            and self.applicant_profile.applicant_id != self.identity.applicant_id
        ):
            raise ValueError(
                f"Applicant profile ID '{self.applicant_profile.applicant_id}' does not match "
                f"identity.applicant_id '{self.identity.applicant_id}'."
            )
        if not self.workflow.human_review_required:
            raise ValueError("workflow.human_review_required cannot be disabled.")
        if (
            self.credit_risk.ml_risk_result is not None
            and self.credit_risk.risk_score is not None
            and abs(
                float(self.credit_risk.ml_risk_result.risk_score)
                - float(self.credit_risk.risk_score)
            )
            > 1e-4
        ):
            raise ValueError(
                "credit_risk.risk_score diverges from ml_risk_result.risk_score; deterministic ML output is authoritative."
            )
        return self

    def to_json_dict(self) -> Dict[str, Any]:
        """Serialize LoanCaseState into strict JSON-compatible dictionary."""
        return self.model_dump(mode="json")

    def to_json_str(self) -> str:
        """Serialize LoanCaseState deterministically as compact JSON string."""
        return json.dumps(self.to_json_dict(), sort_keys=True)

    @classmethod
    def from_json_dict(cls, payload: Dict[str, Any]) -> "LoanCaseState":
        """Deserialize and validate LoanCaseState from dictionary."""
        return cls.model_validate(payload)

    @classmethod
    def from_json_str(cls, raw_json: str) -> "LoanCaseState":
        """Deserialize and validate LoanCaseState from JSON string."""
        return cls.model_validate_json(raw_json)

    def to_snapshot_record(self) -> CaseStateSnapshotRecord:
        """Wrap current state in a SQLite-compatible CaseStateSnapshotRecord."""
        return CaseStateSnapshotRecord(
            case_id=self.identity.case_id,
            application_id=self.identity.application_id,
            schema_version=self.identity.schema_version,
            state_version=self.workflow.state_version,
            workflow_status=self.workflow.workflow_status.value,
            state_json=self.to_json_str(),
        )

    @classmethod
    def from_analysis_result(
        cls,
        analysis: UnderwritingAnalysisResult,
        decision: Optional[DecisionReasoningResult] = None,
        applicant: Optional[Applicant] = None,
    ) -> "LoanCaseState":
        """Bridge existing deterministic UnderwritingAnalysisResult + DecisionReasoningResult into LoanCaseState."""
        identity = CaseIdentity(
            application_id=analysis.application_id,
            applicant_id=analysis.applicant_id,
        )

        doc_state = (
            DocumentProcessingState.from_document_package_result(
                analysis.document_result
            )
            if analysis.document_result is not None
            else DocumentProcessingState()
        )

        fin_ratios: Dict[str, Optional[float]] = {}
        fin_status = AgentLifecycleStatus.PENDING
        if analysis.eligibility_result is not None:
            fin_ratios["dti_ratio"] = analysis.eligibility_result.dti_ratio
            fin_ratios["max_eligible_amount"] = (
                analysis.eligibility_result.max_eligible_amount
            )
            fin_status = AgentLifecycleStatus.COMPLETED

        emp_info: Dict[str, Any] = {}
        income_info: Dict[str, Any] = {}
        liab_info: Dict[str, Any] = {}
        if applicant is not None:
            emp_info = {
                "employment_type": str(applicant.employment_type),
                "employment_years": applicant.employment_years,
            }
            income_info = {
                "monthly_income": applicant.monthly_income,
                "bank_balance": applicant.bank_balance,
            }
            liab_info = {"existing_emi": applicant.existing_emi}

        fin_state = FinancialAnalysisState(
            income_details=income_info,
            employment_information=emp_info,
            existing_liabilities=liab_info,
            calculated_financial_ratios=fin_ratios,
            deterministic_source_version=(
                analysis.eligibility_result.policy_version
                if analysis.eligibility_result
                else None
            ),
            status=fin_status,
        )

        anom = analysis.anomaly_result
        fraud_state = (
            FraudInvestigationState(
                anomaly_indicators=list(anom.flags),
                severity=anom.severity,
                investigation_status=AgentLifecycleStatus.COMPLETED,
                unresolved_concerns=[
                    f"Missing document: {m}" for m in anom.missing_evidence
                ],
                anomaly_result=anom,
            )
            if anom is not None
            else FraudInvestigationState()
        )

        risk = analysis.risk_result
        risk_state = (
            CreditRiskState(
                ml_risk_result=risk,
                risk_features=dict(risk.features_used),
                risk_score=risk.risk_score,
                risk_category=risk.risk_category,
                model_version=risk.model_version,
                risk_interpretation=risk.explanation,
                confidence=ConfidenceAssessment(
                    scale=ConfidenceScale.UNAVAILABLE,
                    source=ConfidenceSource.ML_MODEL_PREDICTION,
                    calibration_status=CalibrationStatus.EMPIRICAL_UNVERIFIED,
                    explanation=f"Deterministic risk model '{risk.method}' ({risk.model_version}).",
                ),
                status=AgentLifecycleStatus.COMPLETED,
            )
            if risk is not None
            else CreditRiskState()
        )

        dec_state = DecisionReasoningState(
            eligibility_outcome=analysis.eligibility_result,
            policy_rule_outcomes=(
                list(analysis.eligibility_result.rule_results)
                if analysis.eligibility_result
                else []
            ),
            recommendation=decision.recommendation if decision else None,
            decision_result=decision,
            reasons=list(decision.reasons) if decision else [],
            outstanding_review_requirements=(
                list(decision.review_reasons) if decision else []
            ),
            status=(
                AgentLifecycleStatus.REQUIRES_REVIEW
                if decision
                else AgentLifecycleStatus.PENDING
            ),
        )

        status_map: Dict[AgentStatus, AgentLifecycleStatus] = {
            AgentStatus.PENDING: AgentLifecycleStatus.PENDING,
            AgentStatus.RUNNING: AgentLifecycleStatus.RUNNING,
            AgentStatus.SUCCESS: AgentLifecycleStatus.COMPLETED,
            AgentStatus.FAILED: AgentLifecycleStatus.FAILED,
            AgentStatus.SKIPPED: AgentLifecycleStatus.SKIPPED,
        }
        agent_key_map = {
            "document_agent": AgentIdentifier.EXTRACTION_EVALUATION,
            "eligibility_agent": AgentIdentifier.FINANCIAL_ANALYSIS,
            "anomaly_agent": AgentIdentifier.FRAUD_INVESTIGATION,
            "risk_agent": AgentIdentifier.CREDIT_RISK,
            "decision_agent": AgentIdentifier.UNDERWRITING_DECISION,
        }
        exec_statuses: Dict[str, AgentExecutionMetadata] = {}
        for legacy_name, legacy_st in analysis.agent_statuses.items():
            mapped_id = agent_key_map.get(legacy_name, AgentIdentifier.ORCHESTRATOR)
            exec_statuses[legacy_name] = AgentExecutionMetadata(
                agent_id=mapped_id,
                status=status_map.get(legacy_st.status, AgentLifecycleStatus.PENDING),
                started_at=legacy_st.started_at,
                completed_at=legacy_st.completed_at,
                duration_ms=legacy_st.duration_ms,
                error_message=legacy_st.error,
            )

        wf_status = (
            CaseWorkflowStatus.FAILED
            if analysis.orchestration_status.value == "FAILED"
            else (
                CaseWorkflowStatus.AWAITING_HUMAN_REVIEW
                if decision is not None
                else CaseWorkflowStatus.PARTIAL_COMPLETE
            )
        )

        workflow = WorkflowMetadataState(
            workflow_status=wf_status,
            agent_execution_statuses=exec_statuses,
            errors=([analysis.error_message] if analysis.error_message else []),
            started_at=analysis.pipeline_started_at or datetime.now(timezone.utc),
            completed_at=analysis.pipeline_completed_at,
        )

        return cls(
            identity=identity,
            applicant_profile=applicant,
            documents=doc_state,
            financial_analysis=fin_state,
            fraud_investigation=fraud_state,
            credit_risk=risk_state,
            decision_reasoning=dec_state,
            workflow=workflow,
        )
