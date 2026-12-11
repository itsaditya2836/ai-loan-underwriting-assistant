"""Strictly typed, allowlisted Pydantic request and response contracts for Workflow API routes."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.llm.schemas import WorkflowProviderAudit
from app.schemas.review import (
    HumanReviewAction,
    ReviewStatus,
    normalize_verified_fields,
)

_SAFE_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class WorkflowStartRequest(BaseModel):
    """Client request payload for initiating a LangGraph underwriting workflow."""

    model_config = ConfigDict(extra="forbid")

    thread_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    interrupt_on_review: Optional[bool] = None
    use_existing_documents: Optional[bool] = None

    @field_validator("thread_id")
    @classmethod
    def _validate_thread_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if (
            not cleaned
            or ".." in cleaned
            or "/" in cleaned
            or "\\" in cleaned
            or not _SAFE_THREAD_ID_RE.fullmatch(cleaned)
        ):
            raise ValueError("Invalid workflow thread_id format.")
        return cleaned


class WorkflowResumeRequest(BaseModel):
    """Client request payload for resuming a human-review interrupted workflow.

    Reviewer identity fields (reviewer_id, reviewer_user_id, reviewer_username,
    reviewer_role) are forbidden on input and derived exclusively from the JWT user.
    """

    model_config = ConfigDict(extra="forbid")

    action: HumanReviewAction
    decision_reason: str = Field(..., min_length=5, max_length=500)
    comments: Optional[str] = Field(default=None, max_length=2000)
    additional_info_request: Optional[str] = Field(default=None, max_length=1000)
    additional_info_response: Optional[str] = Field(default=None, max_length=1000)
    investigation_instructions: Optional[str] = Field(default=None, max_length=1000)
    is_correction: bool = False
    parent_review_id: Optional[str] = Field(default=None, max_length=128)
    correction_explanation: Optional[str] = Field(default=None, max_length=500)
    expected_previous_status: Optional[ReviewStatus] = None
    verified_fields: Optional[List[str]] = Field(default=None)
    confirmed: bool = False

    @field_validator("verified_fields")
    @classmethod
    def _validate_verified_fields(
        cls, value: Optional[List[str]]
    ) -> Optional[List[str]]:
        return normalize_verified_fields(value)


class WorkflowReprocessRequest(BaseModel):
    """Client request payload to reprocess uploaded supplementary documents on a paused thread."""

    model_config = ConfigDict(extra="forbid")

    return_to_pending: bool = False
    reason: Optional[str] = Field(default=None, max_length=500)


class DocumentConflictResolutionRequest(BaseModel):
    """Authorized Underwriter/Supervisor request to reconcile a historical document conflict."""

    model_config = ConfigDict(extra="forbid")

    superseded_filename: str = Field(..., min_length=1, max_length=255)
    corrective_filename: str = Field(..., min_length=1, max_length=255)
    field_ids: List[str] = Field(..., min_length=1)
    reason: str = Field(..., min_length=5, max_length=1000)
    return_to_pending: bool = False
    confirmed: bool = False

    @field_validator("superseded_filename", "corrective_filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or ".." in cleaned or "/" in cleaned or "\\" in cleaned:
            raise ValueError("Invalid document filename.")
        return cleaned

    @field_validator("field_ids")
    @classmethod
    def _validate_field_ids(cls, value: List[str]) -> List[str]:
        cleaned = [str(v or "").strip() for v in value if str(v or "").strip()]
        if not cleaned:
            raise ValueError("At least one conflicting field_id is required.")
        return list(dict.fromkeys(cleaned))

    @model_validator(mode="after")
    def _validate_distinct_docs(self) -> "DocumentConflictResolutionRequest":
        if self.superseded_filename == self.corrective_filename:
            raise ValueError(
                "superseded_filename and corrective_filename must refer to distinct documents."
            )
        return self

    reason: Optional[str] = Field(default=None, max_length=500)


class WorkflowCorrectionRequest(BaseModel):
    """Supervisor/Administrator request payload for an auditable linked correction."""

    model_config = ConfigDict(extra="forbid")

    action: HumanReviewAction
    decision_reason: str = Field(..., min_length=5, max_length=500)
    parent_review_id: str = Field(..., min_length=1, max_length=128)
    correction_explanation: str = Field(..., min_length=5, max_length=500)
    comments: Optional[str] = Field(default=None, max_length=2000)
    additional_info_request: Optional[str] = Field(default=None, max_length=1000)
    additional_info_response: Optional[str] = Field(default=None, max_length=1000)
    investigation_instructions: Optional[str] = Field(default=None, max_length=1000)
    expected_previous_status: Optional[ReviewStatus] = None
    verified_fields: Optional[List[str]] = Field(default=None)
    confirmed: bool = False

    @field_validator("verified_fields")
    @classmethod
    def _validate_corr_verified_fields(
        cls, value: Optional[List[str]]
    ) -> Optional[List[str]]:
        return normalize_verified_fields(value)


class WorkflowThreadSummaryResponse(BaseModel):
    """Privacy-safe metadata projection for a workflow thread (excludes checkpoint paths/blobs)."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    case_id: str
    application_id: str
    latest_run_id: Optional[str] = None
    workflow_status: str
    human_review_status: str
    current_node: Optional[str] = None
    interrupt_reason: Optional[str] = None
    initiated_by_user_id: Optional[str] = None
    initiated_by_username: Optional[str] = None
    initiated_by_role: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    parent_thread_id: Optional[str] = None
    reconciliation_pending: bool = False
    legacy_projection_synced: bool = False
    legacy_sync_recoverable: bool = False
    legacy_sync_status: str = "NOT_APPLICABLE"


class WorkflowThreadListResponse(BaseModel):
    """Scoped listing of workflow thread summaries."""

    model_config = ConfigDict(extra="forbid")

    threads: List[WorkflowThreadSummaryResponse] = Field(default_factory=list)
    total: int
    limit: int


class BudgetReservationSummaryResponse(BaseModel):
    """Allowlisted budget ledger row excluding provider credentials or raw prompts."""

    model_config = ConfigDict(extra="forbid")

    reservation_id: str
    provider: str
    model: str
    status: str
    is_fallback: bool = False
    estimated_input_tokens: Optional[int] = None
    estimated_output_tokens: Optional[int] = None
    actual_input_tokens: Optional[int] = None
    actual_output_tokens: Optional[int] = None
    actual_total_tokens: Optional[int] = None
    reserved_cost_usd: float = 0.0
    settled_cost_usd: Optional[float] = None
    cost_basis: str = "UNAVAILABLE"
    error_code: Optional[str] = None
    created_at: Optional[str] = None
    settled_at: Optional[str] = None


class WorkflowBudgetSummaryResponse(BaseModel):
    """Safe per-application LLM budget telemetry without sensitive configuration."""

    model_config = ConfigDict(extra="forbid")

    application_id: str
    active_calls: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_tokens: int = 0
    reserved_open_usd: float = 0.0
    settled_total_usd: float = 0.0
    committed_total_usd: float = 0.0
    max_calls_per_case: Optional[int] = None
    max_estimated_cost_per_case: Optional[float] = None
    budget_status: str = "NO_ACTIVITY"
    reservations: List[BudgetReservationSummaryResponse] = Field(default_factory=list)


class SafeInterruptSummary(BaseModel):
    """Allowlisted human-review interrupt payload summary."""

    model_config = ConfigDict(extra="forbid")

    application_id: str
    case_id: str
    thread_id: str
    run_id: str
    workflow_status: Optional[str] = None
    human_review_status: Optional[str] = None
    escalation_substatus: Optional[str] = None
    ai_recommendation: Optional[str] = None
    core_decision: Optional[str] = None
    human_review_required: bool = True
    final_loan_execution_authorized: bool = False
    proof_of_fraud_claimed: bool = False
    additional_info_request: Optional[str] = None
    investigation_instructions: Optional[str] = None
    outstanding_review_requirements: List[str] = Field(default_factory=list)
    discrepancies: List[str] = Field(default_factory=list)
    fraud_concerns: List[str] = Field(default_factory=list)
    missing_documents: List[str] = Field(default_factory=list)


class SafeReviewEventSummary(BaseModel):
    """Privacy-masked human review event entry safe for workflow API responses."""

    model_config = ConfigDict(extra="forbid")

    review_id: str
    source_run_id: str
    application_id: str
    action: str
    human_decision: Optional[str] = None
    reviewer_id: str
    reviewer_user_id: Optional[str] = None
    reviewer_username: Optional[str] = None
    reviewer_role: Optional[str] = None
    previous_review_status: str
    new_review_status: str
    decision_reason: str
    comments: Optional[str] = None
    additional_info_request: Optional[str] = None
    additional_info_response: Optional[str] = None
    investigation_instructions: Optional[str] = None
    correction_explanation: Optional[str] = None
    is_correction: bool = False
    parent_review_id: Optional[str] = None
    verified_fields: Optional[List[str]] = None
    review_timestamp: Optional[str] = None


class SafeAdvisorySummaryItem(BaseModel):
    """Consistent non-authoritative specialist LLM advisory projection."""

    model_config = ConfigDict(extra="forbid")

    agent_id: str
    specialist_name: str
    status: str = "ADVISORY"
    summary: str
    source_type: str = "LLM_INTERPRETATION"
    is_inference: bool = True
    fallback_used: bool = False

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy_keys(cls, data: Any) -> Any:
        if isinstance(data, dict) and (
            "section" in data or "text" in data or "agent_name" in data
        ):
            out = dict(data)
            agent_id = str(
                out.pop("agent_id", None)
                or out.pop("section", None)
                or out.get("agent_name")
                or "specialist"
            )
            out["agent_id"] = agent_id
            out.setdefault(
                "specialist_name",
                str(out.pop("agent_name", None) or agent_id.replace("_", " ").title()),
            )
            out.setdefault(
                "summary",
                str(
                    out.pop("summary", None)
                    or out.pop("text", None)
                    or out.pop("narrative", None)
                    or out.pop("advisory_note", None)
                    or "—"
                ),
            )
            return out
        return data


class SafeEligibilityRuleSummary(BaseModel):
    """Privacy-safe deterministic eligibility rule outcome."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    rule_name: str
    status: str
    actual_value: Optional[str] = None
    expected_value: Optional[str] = None
    reason: Optional[str] = None


class SafeEligibilitySummary(BaseModel):
    """Privacy-safe eligibility evaluation summary from authoritative state."""

    model_config = ConfigDict(extra="forbid")

    status: str
    assessment_scope: Optional[str] = None
    policy_version: Optional[str] = None
    max_eligible_amount: Optional[float] = None
    dti_ratio: Optional[float] = None
    post_loan_dti_ratio: Optional[float] = None
    rule_results: List[SafeEligibilityRuleSummary] = Field(default_factory=list)
    documentary_status: Optional[str] = None
    documentary_dti_ratio: Optional[float] = None
    documentary_post_loan_dti_ratio: Optional[float] = None
    documentary_rules_failed: List[str] = Field(default_factory=list)
    basis_statement: Optional[str] = None


class SafeCreditRiskSummary(BaseModel):
    """Privacy-safe ML credit risk assessment preserving exact model outputs."""

    model_config = ConfigDict(extra="forbid")

    risk_category: str
    risk_score: Optional[float] = None
    method: Optional[str] = None
    model_version: Optional[str] = None
    protective_factors: List[str] = Field(default_factory=list)
    risk_factors: List[str] = Field(default_factory=list)
    feature_importance: Dict[str, float] = Field(default_factory=dict)
    local_attributions: Dict[str, float] = Field(default_factory=dict)
    counterfactuals: List[str] = Field(default_factory=list)
    documentary_basis: Optional[Dict[str, Any]] = None


class SafeAnomalyFlagSummary(BaseModel):
    """Privacy-safe cross-document anomaly flag without raw document dumps."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    anomaly_type: str
    severity: str
    description: str
    expected_value: Optional[str] = None
    observed_value: Optional[str] = None
    source_documents: List[str] = Field(default_factory=list)


class SafeFraudSummary(BaseModel):
    """Privacy-safe fraud investigation state distinguishing clean vs incomplete vs unavailable."""

    model_config = ConfigDict(extra="forbid")

    available: bool = False
    status: str = "UNAVAILABLE"
    severity: str = "UNAVAILABLE"
    anomaly_score: Optional[float] = None
    has_anomalies: bool = False
    proof_of_fraud_claimed: bool = False
    flags: List[SafeAnomalyFlagSummary] = Field(default_factory=list)
    missing_evidence: List[str] = Field(default_factory=list)
    unresolved_concerns: List[str] = Field(default_factory=list)


class SafeDocumentFieldSummary(BaseModel):
    """Privacy-safe masked field extraction metadata (never exposes unmasked sensitive values)."""

    model_config = ConfigDict(extra="forbid")

    field_name: str
    value: Optional[Any] = None
    confidence: float = 0.0
    source_document: Optional[str] = None
    page_number: int = 1
    extraction_method: Optional[str] = None
    validation_status: str = "valid"
    validation_message: Optional[str] = None


class SafeDocumentReferenceView(BaseModel):
    """Privacy-safe processed document metadata excluding full file paths and raw OCR text."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    filename: str
    document_type: str
    classification_confidence: float = 0.0
    classification_status: str = "CLASSIFIED"
    is_scanned: bool = False
    extraction_method: str = "digital"
    page_count: int = 1
    origin_type: str = "ORIGINAL"
    processing_status: str = "PROCESSED"
    is_incorporated: bool = True
    superseded_by_filename: Optional[str] = None
    superseded_fields: List[str] = Field(default_factory=list)
    superseded_at: Optional[str] = None
    extracted_fields: Dict[str, SafeDocumentFieldSummary] = Field(default_factory=dict)


class SafeDocumentPackageSummary(BaseModel):
    """Privacy-safe document package completeness and classification summary."""

    model_config = ConfigDict(extra="forbid")

    processing_status: str = "completed"
    is_complete: bool = False
    required_categories_present: bool = False
    missing_critical_fields: List[str] = Field(default_factory=list)
    ocr_used: bool = False
    unincorporated_supplementary_count: int = 0
    expected_documents: List[str] = Field(default_factory=list)
    documents_found: List[SafeDocumentReferenceView] = Field(default_factory=list)
    documents_missing: List[str] = Field(default_factory=list)
    unclassified_documents: List[str] = Field(default_factory=list)
    duplicate_documents: List[str] = Field(default_factory=list)
    missing_fields: Dict[str, List[str]] = Field(default_factory=dict)
    invalid_fields: Dict[str, Any] = Field(default_factory=dict)
    ambiguous_fields: Dict[str, Any] = Field(default_factory=dict)
    field_conflicts: Dict[str, Any] = Field(default_factory=dict)
    historical_resolved_conflicts: List[Dict[str, Any]] = Field(default_factory=list)
    processing_errors: List[str] = Field(default_factory=list)
    security_warnings: List[str] = Field(default_factory=list)


class WorkflowSafeStateSummary(BaseModel):
    """Strictly allowlisted, privacy-masked projection of workflow state (no raw LoanCaseState)."""

    model_config = ConfigDict(extra="forbid")

    application_id: str
    case_id: str
    pipeline_version: str = "langgraph_v1"
    workflow_status: str
    human_review_status: str
    human_review_required: bool = True
    final_loan_execution_authorized: bool = False
    state_version: int = 1
    applicant_name_masked: Optional[str] = None
    recommendation: Optional[str] = None
    confidence_pct: Optional[float] = None
    eligibility_status: Optional[str] = None
    risk_category: Optional[str] = None
    risk_score: Optional[float] = None
    fraud_severity: Optional[str] = None
    proof_of_fraud_claimed: bool = False
    document_verification_status: str = "UNVERIFIED"
    documents_found_count: int = 0
    documents_missing: List[str] = Field(default_factory=list)
    masked_identifiers: Dict[str, str] = Field(default_factory=dict)
    agent_statuses: Dict[str, str] = Field(default_factory=dict)
    agent_execution_details: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    eligibility: Optional[SafeEligibilitySummary] = None
    financial_dti_ratio: Optional[float] = None
    risk: Optional[SafeCreditRiskSummary] = None
    fraud: Optional[SafeFraudSummary] = None
    document_package: Optional[SafeDocumentPackageSummary] = None
    stressed_income_scenario: Optional[Dict[str, Any]] = None
    consistency_conflicts: List[Dict[str, Any]] = Field(default_factory=list)
    resolved_conflicts: List[Dict[str, Any]] = Field(default_factory=list)
    reasons: List[Dict[str, Any]] = Field(default_factory=list)
    positive_factors: List[str] = Field(default_factory=list)
    negative_factors: List[str] = Field(default_factory=list)
    blocking_factors: List[str] = Field(default_factory=list)
    outstanding_review_requirements: List[str] = Field(default_factory=list)
    advisory_summaries: List[SafeAdvisorySummaryItem] = Field(default_factory=list)
    ai_case_summary: Optional[str] = None
    ai_case_summary_status: Optional[str] = None
    ai_case_summary_model: Optional[str] = None
    review_history: List[SafeReviewEventSummary] = Field(default_factory=list)
    parent_thread_id: Optional[str] = None
    parent_run_id: Optional[str] = None
    parent_review_id: Optional[str] = None
    escalation_substatus: Optional[str] = None
    additional_info_request: Optional[str] = None
    investigation_instructions: Optional[str] = None
    additional_info_evidence_count: int = 0
    unincorporated_supplementary_count: int = 0
    reprocessed_documents_count: int = 0
    human_decision_outcome: Optional[str] = None
    errors: List[str] = Field(default_factory=list)


class WorkflowExecutionResponse(BaseModel):
    """Structured workflow API response for start, resume, and recover operations."""

    model_config = ConfigDict(extra="forbid")

    application_id: str
    thread_id: str
    run_id: str
    status: str
    human_review_status: str = "PENDING"
    interrupted: bool = False
    human_review_required: bool = True
    final_loan_execution_authorized: bool = False
    interrupt_payload: Optional[SafeInterruptSummary] = None
    state_summary: Optional[WorkflowSafeStateSummary] = None
    routing_decisions: List[str] = Field(default_factory=list)
    budget_summary: Optional[WorkflowBudgetSummaryResponse] = None
    initiated_by_user_id: Optional[str] = None
    initiated_by_username: Optional[str] = None
    initiated_by_role: Optional[str] = None
    legacy_projection_synced: bool = False
    legacy_sync_recoverable: bool = False
    legacy_sync_status: str = "NOT_APPLICABLE"
    legacy_run_id: Optional[str] = None
    parent_thread_id: Optional[str] = None
    parent_run_id: Optional[str] = None
    parent_review_id: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


class WorkflowStateResponse(BaseModel):
    """Response contract for inspecting a persisted workflow thread state safely."""

    model_config = ConfigDict(extra="forbid")

    thread: WorkflowThreadSummaryResponse
    state_summary: Optional[WorkflowSafeStateSummary] = None
    human_review_required: bool = True
    final_loan_execution_authorized: bool = False
    legacy_projection_synced: bool = False
    legacy_sync_recoverable: bool = False
    legacy_sync_status: str = "NOT_APPLICABLE"


class SafeExecutionHistoryEntry(BaseModel):
    """Privacy-safe execution audit row (excludes prompts, responses, and checkpoints)."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    run_id: Optional[str] = None
    node_name: Optional[str] = None
    agent_id: str
    attempt_number: int = 1
    status: str
    provider: Optional[str] = None
    model: Optional[str] = None
    fallback_used: bool = False
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    estimated_cost_usd: Optional[float] = None
    cost_basis: str = "UNAVAILABLE"
    duration_ms: Optional[float] = None
    routing_decision: Optional[str] = None
    provider_audit: Optional[WorkflowProviderAudit] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    created_at: Optional[str] = None


class SafeTimelineEvent(BaseModel):
    """Combined chronological execution or human-review timeline event."""

    model_config = ConfigDict(extra="forbid")

    event_type: str
    timestamp: Optional[str] = None
    actor: Optional[str] = None
    status: str
    summary: str
    details: Optional[str] = None


class WorkflowHistoryResponse(BaseModel):
    """Response contract for workflow thread execution history and timeline events."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    application_id: str
    latest_run_id: Optional[str] = None
    workflow_status: str
    human_review_status: str
    execution_events: List[SafeExecutionHistoryEntry] = Field(default_factory=list)
    timeline_events: List[SafeTimelineEvent] = Field(default_factory=list)


__all__ = [
    "BudgetReservationSummaryResponse",
    "DocumentConflictResolutionRequest",
    "SafeAdvisorySummaryItem",
    "SafeAnomalyFlagSummary",
    "SafeCreditRiskSummary",
    "SafeDocumentFieldSummary",
    "SafeDocumentPackageSummary",
    "SafeDocumentReferenceView",
    "SafeEligibilityRuleSummary",
    "SafeEligibilitySummary",
    "SafeExecutionHistoryEntry",
    "SafeFraudSummary",
    "SafeInterruptSummary",
    "SafeReviewEventSummary",
    "SafeTimelineEvent",
    "WorkflowBudgetSummaryResponse",
    "WorkflowCorrectionRequest",
    "WorkflowExecutionResponse",
    "WorkflowHistoryResponse",
    "WorkflowResumeRequest",
    "WorkflowSafeStateSummary",
    "WorkflowStartRequest",
    "WorkflowStateResponse",
    "WorkflowThreadListResponse",
    "WorkflowThreadSummaryResponse",
]
