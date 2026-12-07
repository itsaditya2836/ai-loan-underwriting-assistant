"""Human review queue and decision submission API routes.

Integrates with existing app.review.service and enforces:
- Authenticated reviewer identity (derived from token, never client-supplied).
- RBAC permission checks for review operations.
- Maker-Checker: supervisor-only corrections, no self-review of submitted apps or runs.
- Optimistic concurrency via expected_previous_status + atomic DB transaction lock.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.dependencies import get_workflow_service, require_any_permission
from app.api.workflow_coordinator import (
    _FINALIZED_THREAD_STATUSES,
    ACTION_PERMISSION_MAP,
    build_unified_case_review_summary,
    build_unified_review_queue_response,
    coordinate_workflow_correction,
    coordinate_workflow_review,
    resolve_workflow_thread_for_legacy_review,
)
from app.api.workflow_schemas import WorkflowResumeRequest
from app.auth.models import User
from app.auth.permissions import (
    MakerCheckerError,
    Permission,
    check_permission,
    enforce_correction_requires_supervisor,
    enforce_not_self_review,
)
from app.database.applications import get_submitted_application
from app.database.audit import get_audit_run_by_id
from app.database.reviews import get_review_history_for_run
from app.database.workflow_store import pending_document_reconciliation
from app.orchestration.service import UnderwritingWorkflowService
from app.review.service import submit_human_review_safe
from app.schemas.review import (
    HumanReviewAction,
    ReviewStatus,
    normalize_verified_fields,
)
from app.utils.helpers import get_logger

logger = get_logger(__name__)

router = APIRouter()


class ReviewSubmissionRequest(BaseModel):
    """API request body for submitting a human review decision.

    Note: reviewer identity fields (reviewer_id, reviewer_user_id, reviewer_role)
    are forbidden in client requests and derived solely from the validated token.
    """

    model_config = ConfigDict(extra="forbid")

    source_run_id: str = Field(..., min_length=1)
    application_id: str = Field(..., min_length=1)
    action: HumanReviewAction
    decision_reason: str = Field(..., min_length=5, max_length=500)
    comments: Optional[str] = Field(default=None, max_length=2000)
    additional_info_request: Optional[str] = Field(default=None, max_length=1000)
    additional_info_response: Optional[str] = Field(default=None, max_length=1000)
    investigation_instructions: Optional[str] = Field(default=None, max_length=1000)
    is_correction: bool = False
    parent_review_id: Optional[str] = None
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


@router.get("/queue", response_model=Dict[str, Any])
async def get_review_queue(
    application_id: Optional[str] = Query(default=None),
    ai_recommendation: Optional[str] = Query(default=None),
    pipeline_status: Optional[str] = Query(default=None),
    risk_category: Optional[str] = Query(default=None),
    review_status: ReviewStatus | Literal["ALL", "NEEDS_HUMAN_ACTION"] | None = Query(
        default=None
    ),
    reviewer_user_id: Optional[str] = Query(default=None, min_length=1, max_length=128),
    assignment: Literal["ASSIGNED", "UNASSIGNED"] | None = Query(default=None),
    start_date: Optional[date] = Query(default=None),
    end_date: Optional[date] = Query(default=None),
    limit: Optional[int] = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(
        require_any_permission(
            Permission.REVIEW_VIEW_ASSIGNED, Permission.REVIEW_VIEW_ALL
        )
    ),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> Dict[str, Any]:
    """Retrieve the human review queue combining legacy runs and paused/escalated LangGraph threads."""
    has_view_all = check_permission(user.role, Permission.REVIEW_VIEW_ALL)
    return build_unified_review_queue_response(
        workflow_service=workflow_service,
        application_id=application_id,
        ai_recommendation=ai_recommendation,
        pipeline_status=pipeline_status,
        risk_category=risk_category,
        review_status=review_status,
        reviewer_user_id=reviewer_user_id,
        assignment=assignment,
        start_date=start_date.isoformat() if start_date else None,
        end_date=end_date.isoformat() if end_date else None,
        include_finalized=has_view_all,
        limit=limit,
        offset=offset,
    )


@router.get("/case/{application_id}", response_model=Dict[str, Any])
async def get_case_summary(
    application_id: str,
    run_id: Optional[str] = Query(default=None),
    _user: User = Depends(
        require_any_permission(
            Permission.REVIEW_VIEW_ASSIGNED,
            Permission.REVIEW_VIEW_ALL,
            Permission.AUDIT_VIEW_ALL,
        )
    ),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> Dict[str, Any]:
    """Get the unified review summary for a specific application."""
    return build_unified_case_review_summary(
        application_id=application_id,
        run_id=run_id,
        workflow_service=workflow_service,
    )


@router.post("/submit", response_model=Dict[str, Any])
def submit_review(
    body: ReviewSubmissionRequest,
    user: User = Depends(
        require_any_permission(
            Permission.REVIEW_SUBMIT_DECISION,
            Permission.REVIEW_REQUEST_INFO,
            Permission.REVIEW_RETURN_INVESTIGATION,
        )
    ),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> Dict[str, Any]:
    """Submit a human review decision using authoritative token identity.

    Routes LangGraph-backed runs through the authoritative workflow review coordinator
    while preserving legacy deterministic run review handling unchanged.
    """
    required_perm = ACTION_PERMISSION_MAP[body.action]
    if not check_permission(user.role, required_perm):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Permission '{required_perm.value}' required for action '{body.action.value}'.",
        )

    # Maker-Checker: corrections require Supervisor/Admin
    if body.is_correction:
        try:
            enforce_correction_requires_supervisor(user.role)
        except MakerCheckerError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            )

    # Unify LangGraph-backed review coordination when source_run_id belongs to a workflow
    workflow_thread = resolve_workflow_thread_for_legacy_review(
        body.source_run_id, workflow_service
    )
    if workflow_thread is not None:
        resume_req = WorkflowResumeRequest(
            action=body.action,
            decision_reason=body.decision_reason,
            comments=body.comments,
            additional_info_request=body.additional_info_request,
            additional_info_response=body.additional_info_response,
            investigation_instructions=body.investigation_instructions,
            is_correction=body.is_correction,
            parent_review_id=body.parent_review_id,
            correction_explanation=body.correction_explanation,
            expected_previous_status=body.expected_previous_status,
            verified_fields=body.verified_fields,
            confirmed=body.confirmed,
        )
        wf_status_str = str(workflow_thread.get("workflow_status") or "")
        wf_rev_str = str(workflow_thread.get("human_review_status") or "")
        if (
            body.is_correction
            and wf_status_str in _FINALIZED_THREAD_STATUSES
            and wf_rev_str in (ReviewStatus.APPROVED.value, ReviewStatus.REJECTED.value)
        ):
            exec_resp, latest_event = coordinate_workflow_correction(
                thread_id=str(workflow_thread["thread_id"]),
                body=resume_req,
                user=user,
                workflow_service=workflow_service,
                expected_application_id=body.application_id,
            )
        else:
            exec_resp, latest_event = coordinate_workflow_review(
                thread_id=str(workflow_thread["thread_id"]),
                body=resume_req,
                user=user,
                workflow_service=workflow_service,
                expected_application_id=body.application_id,
            )

        event_payload: Optional[Dict[str, Any]] = None
        if exec_resp.legacy_projection_synced and exec_resp.run_id:
            try:
                rows = (
                    get_review_history_for_run(
                        exec_resp.run_id, db_path=workflow_service.state_db_path
                    )
                    if workflow_service.state_db_path
                    else get_review_history_for_run(exec_resp.run_id)
                )
            except Exception:
                rows = []
            if rows:
                event_payload = rows[0]
        if event_payload is None and latest_event is not None:
            event_payload = latest_event.model_dump()

        logger.info(
            "Unified LangGraph review submitted by user_id=%s (role=%s) for run '%s': action=%s sync=%s",
            user.user_id,
            user.role.value,
            body.source_run_id,
            body.action.value,
            exec_resp.legacy_sync_status,
        )
        return {
            "saved": True,
            "duplicate_blocked": False,
            "conflict": False,
            "event": event_payload,
            "error": None,
            "source_mode": "langgraph",
            "thread_id": exec_resp.thread_id,
            "run_id": exec_resp.run_id,
            "workflow_status": exec_resp.status,
            "human_review_status": exec_resp.human_review_status,
            "interrupted": exec_resp.interrupted,
            "legacy_projection_synced": exec_resp.legacy_projection_synced,
            "legacy_sync_recoverable": exec_resp.legacy_sync_recoverable,
            "legacy_sync_status": exec_resp.legacy_sync_status,
            "legacy_run_id": exec_resp.legacy_run_id,
        }

    # Maker-Checker: cannot review/approve own submitted application or underwriting run
    run_row = get_audit_run_by_id(body.source_run_id)
    if run_row:
        snapshot = run_row.get("details_snapshot") or {}
        run_initiator_id = run_row.get("initiated_by_user_id") or snapshot.get(
            "initiated_by_user_id"
        )
        try:
            enforce_not_self_review(
                user.user_id,
                run_initiator_id,
                operation="review their own underwriting submission",
            )
        except MakerCheckerError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            )

    app_row = get_submitted_application(body.application_id)
    if app_row:
        app_submitter_id = app_row.get("submitted_by_user_id")
        try:
            enforce_not_self_review(
                user.user_id,
                app_submitter_id,
                operation="approve or review their own submitted application",
            )
        except MakerCheckerError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            )

    if pending_document_reconciliation(
        application_id=body.application_id, db_path=workflow_service.state_db_path
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Document reconciliation is pending for this application.",
        )

    # Build submission payload with AUTHORITATIVE token identity (never trust client)
    submission_payload = {
        "source_run_id": body.source_run_id,
        "application_id": body.application_id,
        "action": body.action.value,
        "reviewer_id": f"{user.username} ({user.user_id})",
        "reviewer_user_id": user.user_id,
        "reviewer_username": user.username,
        "reviewer_role": user.role.value,
        "decision_reason": body.decision_reason,
        "comments": body.comments,
        "additional_info_request": body.additional_info_request,
        "additional_info_response": body.additional_info_response,
        "investigation_instructions": body.investigation_instructions,
        "is_correction": body.is_correction,
        "parent_review_id": body.parent_review_id,
        "correction_explanation": body.correction_explanation,
        "expected_previous_status": (
            body.expected_previous_status.value
            if body.expected_previous_status is not None
            else None
        ),
        "verified_fields": body.verified_fields,
        "confirmed": body.confirmed,
    }

    result = submit_human_review_safe(submission_payload)

    if not result.get("saved"):
        error_msg = result.get("error", "Unknown error")
        if result.get("duplicate_blocked") or result.get("conflict"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=error_msg,
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error_msg,
        )

    logger.info(
        "Human review submitted by '%s' (user_id=%s, role=%s) for run '%s': action=%s",
        user.username,
        user.user_id,
        user.role.value,
        body.source_run_id,
        body.action.value,
    )

    return result


@router.get("/history/{run_id}", response_model=List[Dict[str, Any]])
async def get_review_history(
    run_id: str,
    _user: User = Depends(
        require_any_permission(
            Permission.REVIEW_VIEW_ASSIGNED,
            Permission.REVIEW_VIEW_ALL,
            Permission.AUDIT_VIEW_ALL,
        )
    ),
) -> List[Dict[str, Any]]:
    """Get the review history for a specific underwriting run."""
    return get_review_history_for_run(run_id)
