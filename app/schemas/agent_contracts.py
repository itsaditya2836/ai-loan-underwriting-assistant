"""Shared base input, output, status-transition, and execution contracts for the 7 agents."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Set

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.llm.exceptions import scrub_sensitive_text
from app.llm.schemas import AdvisoryCallAudit
from app.schemas.provenance import ConfidenceAssessment, EvidenceReference

LOAN_CASE_STATE_SCHEMA_VERSION = "2.0.0"


class AgentIdentifier(str, Enum):
    """Canonical identifiers for the seven agents in the target architecture."""

    ORCHESTRATOR = "orchestrator"
    EXTRACTION_EVALUATION = "extraction_evaluation"
    VERIFICATION = "verification"
    FRAUD_INVESTIGATION = "fraud_investigation"
    FINANCIAL_ANALYSIS = "financial_analysis"
    CREDIT_RISK = "credit_risk"
    UNDERWRITING_DECISION = "underwriting_decision"


class AgentLifecycleStatus(str, Enum):
    """Normalized execution statuses shared across deterministic and LLM-backed agents."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"
    REQUIRES_REVIEW = "requires_review"


ALLOWED_AGENT_STATUS_TRANSITIONS: Dict[
    AgentLifecycleStatus, Set[AgentLifecycleStatus]
] = {
    AgentLifecycleStatus.PENDING: {
        AgentLifecycleStatus.RUNNING,
        AgentLifecycleStatus.SKIPPED,
        AgentLifecycleStatus.FAILED,
    },
    AgentLifecycleStatus.RUNNING: {
        AgentLifecycleStatus.COMPLETED,
        AgentLifecycleStatus.PARTIAL,
        AgentLifecycleStatus.FAILED,
        AgentLifecycleStatus.REQUIRES_REVIEW,
    },
    AgentLifecycleStatus.PARTIAL: {
        AgentLifecycleStatus.RUNNING,
        AgentLifecycleStatus.COMPLETED,
        AgentLifecycleStatus.REQUIRES_REVIEW,
        AgentLifecycleStatus.FAILED,
    },
    AgentLifecycleStatus.REQUIRES_REVIEW: {
        AgentLifecycleStatus.RUNNING,
        AgentLifecycleStatus.COMPLETED,
        AgentLifecycleStatus.FAILED,
    },
    AgentLifecycleStatus.FAILED: {
        AgentLifecycleStatus.RUNNING,  # bounded retry allowed by orchestrator
        AgentLifecycleStatus.REQUIRES_REVIEW,
    },
    AgentLifecycleStatus.COMPLETED: {
        AgentLifecycleStatus.RUNNING,  # bounded re-investigation requested by orchestrator
    },
    AgentLifecycleStatus.SKIPPED: set(),
}


def validate_agent_status_transition(
    previous: AgentLifecycleStatus, target: AgentLifecycleStatus
) -> AgentLifecycleStatus:
    """Validate legal lifecycle state transitions for an agent execution."""
    if previous == target:
        return target
    allowed = ALLOWED_AGENT_STATUS_TRANSITIONS.get(previous, set())
    if target not in allowed:
        raise ValueError(
            f"Invalid agent status transition from '{previous.value}' to '{target.value}'."
        )
    return target


class CaseIdentity(BaseModel):
    """Immutable case-level identity and schema version header."""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(
        default_factory=lambda: f"CASE-{uuid.uuid4().hex[:12].upper()}"
    )
    application_id: str = Field(..., min_length=1)
    applicant_id: str = Field(..., min_length=1)
    schema_version: str = Field(default=LOAN_CASE_STATE_SCHEMA_VERSION)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def _validate_identity_and_version(self) -> "CaseIdentity":
        parts = self.schema_version.strip().split(".")
        if len(parts) < 2 or not parts[0].isdigit() or int(parts[0]) != 2:
            raise ValueError(
                f"Incompatible LoanCaseState schema_version '{self.schema_version}'; expected major version 2.x."
            )
        if not self.application_id.strip() or not self.applicant_id.strip():
            raise ValueError("application_id and applicant_id must be non-empty.")
        return self


class AgentExecutionMetadata(BaseModel):
    """Execution telemetry and provider/model metadata for one agent invocation."""

    model_config = ConfigDict(extra="forbid")

    agent_id: AgentIdentifier
    execution_id: str = Field(default_factory=lambda: f"EXE-{uuid.uuid4().hex[:12]}")
    status: AgentLifecycleStatus = AgentLifecycleStatus.PENDING
    attempt_number: int = Field(default=1, ge=1)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    duration_ms: Optional[float] = Field(default=None, ge=0.0)
    provider: Optional[str] = None
    model: Optional[str] = None
    fallback_used: bool = False
    input_tokens: Optional[int] = Field(default=None, ge=0)
    output_tokens: Optional[int] = Field(default=None, ge=0)
    total_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    advisory_call: Optional[AdvisoryCallAudit] = None

    @model_validator(mode="after")
    def _scrub_errors(self) -> "AgentExecutionMetadata":
        if self.error_message is not None:
            self.error_message = scrub_sensitive_text(self.error_message)
        return self


class AgentInputContract(BaseModel):
    """Scoped, read-only input envelope passed by Orchestrator to a specialized agent."""

    model_config = ConfigDict(extra="forbid")

    identity: CaseIdentity
    state_sections: Dict[str, Any] = Field(
        default_factory=dict,
        description="Subset of LoanCaseState relevant to the invoked agent",
    )
    available_evidence: List[EvidenceReference] = Field(default_factory=list)
    required_output_schema: str = Field(
        ...,
        min_length=1,
        description="Target Pydantic output schema/class identifier",
    )
    execution_context: Dict[str, Any] = Field(
        default_factory=dict,
        description="Configured provider, model, remaining case call/budget allowance, attempt index",
    )


class AgentOutputContract(BaseModel):
    """Normalized output envelope returned by an agent to update LoanCaseState."""

    model_config = ConfigDict(extra="forbid")

    agent_id: AgentIdentifier
    execution_id: str = Field(default_factory=lambda: f"EXE-{uuid.uuid4().hex[:12]}")
    status: AgentLifecycleStatus
    findings: Dict[str, Any] = Field(default_factory=dict)
    evidence_references: List[EvidenceReference] = Field(default_factory=list)
    confidence: Optional[ConfidenceAssessment] = None
    uncertainty_notes: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    provider_metadata: Optional[AgentExecutionMetadata] = None

    @model_validator(mode="after")
    def _validate_status_consistency(self) -> "AgentOutputContract":
        if self.status == AgentLifecycleStatus.FAILED and not self.errors:
            raise ValueError(
                "AgentOutputContract with status 'failed' must include at least one entry in errors."
            )
        self.warnings = [scrub_sensitive_text(w) for w in self.warnings]
        self.errors = [scrub_sensitive_text(e) for e in self.errors]
        self.uncertainty_notes = [
            scrub_sensitive_text(n) for n in self.uncertainty_notes
        ]
        return self
