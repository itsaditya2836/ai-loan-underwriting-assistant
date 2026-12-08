"""Pydantic schemas for multi-agent underwriting orchestration.

Defines structured data contracts for:
- AgentStatus: Lifecycle state of individual specialized agents.
- OrchestrationStatus: Overall completion state of the underwriting pipeline.
- AgentExecutionStatus: Execution telemetry and audit tracking per agent.
- UnderwritingAnalysisResult: Unified analytical synthesis of all agent findings
  prior to Stage 8 decisioning.
"""

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator

from app.schemas.anomaly import AnomalyResult
from app.schemas.applicant import (
    DocumentPackageResult,
    EligibilityResult,
    RiskResult,
)


class AgentStatus(str, Enum):
    """Execution state of an individual agent in the underwriting pipeline."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class OrchestrationStatus(str, Enum):
    """Aggregate lifecycle status of the underwriting pipeline."""

    SUCCESS = "SUCCESS"
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
    FAILED = "FAILED"


class AgentExecutionStatus(BaseModel):
    """Audit and telemetry record for an individual agent execution."""

    agent_name: str = Field(..., description="Identifier of the executing agent")
    status: AgentStatus = Field(
        default=AgentStatus.PENDING, description="Execution status"
    )
    success: Optional[bool] = Field(
        default=None,
        description="Standardized boolean completion state (True=SUCCESS, False=FAILED, None=pending/skipped)",
    )
    input_reference: Optional[str] = Field(
        default=None, description="Traceable reference to the input supplied to agent"
    )
    output_available: bool = Field(
        default=False,
        description="Explicit indicator distinguishing present output from missing/failed output",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Non-fatal warnings emitted during agent validation or execution",
    )
    evidence_references: List[str] = Field(
        default_factory=list,
        description="Traceable rule/document identifiers cited by the agent",
    )
    started_at: Optional[datetime] = Field(
        default=None, description="Timestamp when agent execution started"
    )
    completed_at: Optional[datetime] = Field(
        default=None, description="Timestamp when agent execution completed"
    )
    duration_ms: Optional[float] = Field(
        default=None, ge=0.0, description="Execution wall-clock time in milliseconds"
    )
    error: Optional[str] = Field(
        default=None, description="Error message or exception details if failed"
    )

    @model_validator(mode="after")
    def sync_success_state(self) -> "AgentExecutionStatus":
        """Ensure boolean success indicator remains aligned with AgentStatus."""
        if self.success is None:
            if self.status == AgentStatus.SUCCESS:
                self.success = True
            elif self.status == AgentStatus.FAILED:
                self.success = False
        return self


class UnderwritingAnalysisResult(BaseModel):
    """Unified analytical output from the Stage 7 Multi-Agent Orchestrator.

    Aggregates analytical findings from Document Intelligence, Underwriting
    Eligibility, Risk Assessment, and Fraud & Anomaly Detection agents.
    Strictly separates analysis from final loan decisioning (reserved for Stage 8).
    """

    application_id: str = Field(
        ..., description="Unique application or applicant identifier"
    )
    applicant_id: str = Field(..., description="Identifier of the loan applicant")
    orchestration_status: OrchestrationStatus = Field(
        ..., description="Overall pipeline status: SUCCESS, PARTIAL_SUCCESS, or FAILED"
    )
    document_result: Optional[DocumentPackageResult] = Field(
        default=None, description="Stage 3 Document Intelligence intake findings"
    )
    document_verification_status: Optional[str] = None
    verification_discrepancies: List[str] = Field(default_factory=list)
    unverifiable_fields: List[str] = Field(
        default_factory=list,
        description=(
            "Fields for which Verification found no documentary evidence (UNAVAILABLE)"
        ),
    )
    eligibility_result: Optional[EligibilityResult] = Field(
        default=None, description="Stage 4 Underwriting Eligibility policy outcomes"
    )
    documentary_eligibility_result: Optional[EligibilityResult] = Field(
        default=None,
        description=(
            "Eligibility re-evaluated with documentary values substituted for declared "
            "ones where available (scope DOCUMENTARY); never overwrites the declared result"
        ),
    )
    financial_blocking_concerns: List[str] = Field(
        default_factory=list,
        description=(
            "Severe affordability concerns from Financial Analysis that block approval"
        ),
    )
    missing_evidence: List[str] = Field(
        default_factory=list,
        description=(
            "Required documents or inputs absent from the case (makes the "
            "recommendation INSUFFICIENT_INFORMATION)"
        ),
    )
    failed_specialists: List[str] = Field(
        default_factory=list,
        description="Specialist stages whose execution failed (no usable output)",
    )
    incomplete_specialists: List[str] = Field(
        default_factory=list,
        description="Specialist stages that ran but need completion or review",
    )
    fraud_concerns: List[str] = Field(
        default_factory=list,
        description="Unresolved fraud-investigation concerns (indicators, not proof)",
    )
    orphan_fields: List[str] = Field(
        default_factory=list,
        description="Extracted fields with no matching document reference",
    )
    risk_result: Optional[RiskResult] = Field(
        default=None, description="Stage 5 Financial and credit risk assessment"
    )
    anomaly_result: Optional[AnomalyResult] = Field(
        default=None,
        description="Stage 6 Cross-document anomaly and discrepancy findings",
    )
    agent_statuses: Dict[str, AgentExecutionStatus] = Field(
        default_factory=dict,
        description="Telemetry and execution status mapping for each agent",
    )
    validation_warnings: List[str] = Field(
        default_factory=list,
        description="Applicant-level and pipeline data validation warnings",
    )
    consistency_conflicts: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Unresolved contradictions detected across analytical agent outputs",
    )
    has_unresolved_conflicts: bool = Field(
        default=False,
        description="True when material cross-agent contradictions exist",
    )
    authoritative_sources: Dict[str, str] = Field(
        default_factory=dict,
        description="Authoritative source agent mapping by analytical domain",
    )
    audit_run_id: Optional[str] = Field(
        default=None,
        description="Unique audit run ID when persisted by orchestrator",
    )
    audit_persisted: bool = Field(
        default=False,
        description="True only when audit record persistence succeeded",
    )
    audit_persistence_error: Optional[str] = Field(
        default=None,
        description="Recorded error message if audit persistence failed",
    )
    pipeline_started_at: Optional[datetime] = Field(
        default=None, description="Timestamp when pipeline orchestration commenced"
    )
    pipeline_completed_at: Optional[datetime] = Field(
        default=None, description="Timestamp when pipeline orchestration finished"
    )
    total_duration_ms: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="Total pipeline execution duration in milliseconds",
    )
    pipeline_version: str = Field(
        default="pipeline_v1",
        description="Version identifier of the orchestrator pipeline specification",
    )
    error_message: Optional[str] = Field(
        default=None, description="High-level error explanation if pipeline failed"
    )
    summary: Optional[str] = Field(
        default=None,
        description="Executive analytical summary of findings across all executed agents",
    )

    @model_validator(mode="before")
    @classmethod
    def sync_ids(cls, data: Any) -> Any:
        """Ensure applicant_id and application_id remain synchronized."""
        if isinstance(data, dict):
            if "application_id" in data and "applicant_id" not in data:
                data["applicant_id"] = data["application_id"]
            elif "applicant_id" in data and "application_id" not in data:
                data["application_id"] = data["applicant_id"]
        return data


__all__ = [
    "AgentStatus",
    "OrchestrationStatus",
    "AgentExecutionStatus",
    "UnderwritingAnalysisResult",
]
