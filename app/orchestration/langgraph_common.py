"""Shared definitions for the LangGraph orchestrator modules (audit F-22).

Exceptions, retry policy and review permissions used by
``langgraph_workflow`` and its mixin modules. Re-exported from
``app.orchestration.langgraph_workflow`` for existing imports.
"""

from __future__ import annotations

from typing import Dict

from pydantic import ValidationError

from app.auth.permissions import Permission
from app.llm.exceptions import (
    CostLimitExceededError,
    InvalidAPIKeyError,
    MissingAPIKeyError,
    UnsupportedModelError,
    UnsupportedProviderError,
)
from app.schemas import HumanReviewAction

_NON_RETRYABLE_EXC = (
    ValueError,
    TypeError,
    KeyError,
    ValidationError,
    CostLimitExceededError,
    UnsupportedModelError,
    UnsupportedProviderError,
    InvalidAPIKeyError,
    MissingAPIKeyError,
)


class InvalidHumanReviewResumeError(PermissionError):
    """Raised when an unauthorized or invalid human review payload attempts workflow resume."""


class WorkflowResumptionError(RuntimeError):
    """Raised when resuming or recovering a checkpointed workflow fails cleanly."""


class WorkflowConflictError(WorkflowResumptionError):
    """Raised on stale review status, duplicate submission, or concurrent resume conflict."""


_REVIEW_ACTION_PERMISSION_MAP: Dict[HumanReviewAction, Permission] = {
    HumanReviewAction.START_REVIEW: Permission.REVIEW_SUBMIT_DECISION,
    HumanReviewAction.APPROVE: Permission.REVIEW_SUBMIT_DECISION,
    HumanReviewAction.REJECT: Permission.REVIEW_SUBMIT_DECISION,
    HumanReviewAction.RETURN_TO_PENDING: Permission.REVIEW_SUBMIT_DECISION,
    HumanReviewAction.REQUEST_ADDITIONAL_INFO: Permission.REVIEW_REQUEST_INFO,
    HumanReviewAction.RETURN_FOR_INVESTIGATION: Permission.REVIEW_RETURN_INVESTIGATION,
}
