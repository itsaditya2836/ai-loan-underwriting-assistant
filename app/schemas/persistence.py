"""SQLite persistence & atomic cost-accounting contracts for future Phase 2D.

NOTE: These Pydantic records define the target serialization contracts so Phase 2D
can persist snapshots, agent execution lineage, and atomic budget reservations in
SQLite alongside existing `underwriting_runs` and `human_review_events` tables.
Phase 2B defines these contracts only without introducing database migrations.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.llm.schemas import WorkflowProviderAudit


class BudgetReservationStatus(str, Enum):
    """Lifecycle states for atomic SQLite pre-call cost reservation & settlement."""

    RESERVED = "RESERVED"
    SETTLED = "SETTLED"
    RELEASED = "RELEASED"
    FAILED = "FAILED"
    ABANDONED = "ABANDONED"


class CaseStateSnapshotRecord(BaseModel):
    """Serializable row contract for storing versioned LoanCaseState snapshots in SQLite."""

    model_config = ConfigDict(extra="forbid")

    snapshot_id: str = Field(default_factory=lambda: f"SNP-{uuid.uuid4().hex[:12]}")
    case_id: str
    application_id: str
    thread_id: Optional[str] = None
    run_id: Optional[str] = None
    checkpoint_id: Optional[str] = None
    schema_version: str
    state_version: int = Field(default=1, ge=1)
    workflow_status: str
    state_json: str = Field(..., min_length=2)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AgentExecutionAuditRecord(BaseModel):
    """Append-only row contract mapping agent execution telemetry to persistent SQLite table."""

    model_config = ConfigDict(extra="forbid")

    audit_id: str = Field(default_factory=lambda: f"AUD-{uuid.uuid4().hex[:12]}")
    execution_id: str
    case_id: str
    application_id: str
    run_id: Optional[str] = None
    thread_id: Optional[str] = None
    node_name: Optional[str] = None
    agent_id: str
    attempt_number: int = Field(default=1, ge=1)
    status: str
    provider: Optional[str] = None
    model: Optional[str] = None
    fallback_used: bool = False
    input_tokens: Optional[int] = Field(default=None, ge=0)
    output_tokens: Optional[int] = Field(default=None, ge=0)
    total_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    cost_basis: Literal[
        "PROVIDER_REPORTED_TOKENS",
        "CONSERVATIVE_ESTIMATE",
        "WORST_CASE_ESTIMATE",
        "UNAVAILABLE",
    ] = "UNAVAILABLE"
    duration_ms: Optional[float] = Field(default=None, ge=0.0)
    routing_decision: Optional[str] = None
    provider_audit: Optional[WorkflowProviderAudit] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class BudgetReservationRecord(BaseModel):
    """Atomic pre-flight reservation & post-call settlement contract for persistent SQLite ledger.

    Designed for SQLite `BEGIN IMMEDIATE` transactions across concurrent threads/workers:
    1. Reserve worst-case cost & increment call count atomically before calling provider.
    2. Settle actual provider-reported or conservative estimated token cost, releasing excess.
    3. Prevent duplicate reservations and duplicate settlement via idempotency keys.
    """

    model_config = ConfigDict(extra="forbid")

    reservation_id: str = Field(default_factory=lambda: f"RES-{uuid.uuid4().hex[:12]}")
    idempotency_key: str = Field(
        default_factory=lambda: f"IDEMP-{uuid.uuid4().hex[:16]}"
    )
    application_id: str
    run_id: Optional[str] = None
    execution_id: Optional[str] = None
    provider: str
    model: str
    estimated_input_tokens: Optional[int] = Field(default=None, ge=0)
    estimated_output_tokens: Optional[int] = Field(default=None, ge=0)
    actual_input_tokens: Optional[int] = Field(default=None, ge=0)
    actual_output_tokens: Optional[int] = Field(default=None, ge=0)
    actual_total_tokens: Optional[int] = Field(default=None, ge=0)
    reserved_cost_usd: float = Field(..., ge=0.0)
    settled_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    cost_basis: Literal[
        "PROVIDER_REPORTED_TOKENS",
        "CONSERVATIVE_ESTIMATE",
        "WORST_CASE_ESTIMATE",
        "UNAVAILABLE",
    ] = "WORST_CASE_ESTIMATE"
    status: BudgetReservationStatus = BudgetReservationStatus.RESERVED
    is_fallback: bool = False
    error_code: Optional[str] = None
    settlement_idempotency_key: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    settled_at: Optional[datetime] = None
