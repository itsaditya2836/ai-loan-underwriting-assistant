"""FastAPI workflow orchestration routes under `/api/v1/workflows`.

All handlers are intentionally synchronous `def` endpoints so FastAPI executes blocking
OCR, ML scoring, SQLite checkpointing, and provider SDK calls inside its worker threadpool.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Depends, Query, status

from app.api.dependencies import (
    get_workflow_service,
    require_any_permission,
    require_permission,
    sanitize_applicant_id,
    sanitize_thread_id,
)
from app.api.workflow_coordinator import (
    coordinate_workflow_budget,
    coordinate_workflow_correction,
    coordinate_workflow_history,
    coordinate_workflow_list_threads,
    coordinate_workflow_recover,
    coordinate_workflow_reprocess,
    coordinate_workflow_resolve_conflict,
    coordinate_workflow_review,
    coordinate_workflow_start,
    coordinate_workflow_state,
)
from app.api.workflow_schemas import (
    DocumentConflictResolutionRequest,
    WorkflowBudgetSummaryResponse,
    WorkflowCorrectionRequest,
    WorkflowExecutionResponse,
    WorkflowHistoryResponse,
    WorkflowReprocessRequest,
    WorkflowResumeRequest,
    WorkflowStartRequest,
    WorkflowStateResponse,
    WorkflowThreadListResponse,
)
from app.auth.models import User
from app.auth.permissions import Permission
from app.orchestration.service import UnderwritingWorkflowService

router = APIRouter()


@router.post(
    "/applications/{applicant_id}/start",
    response_model=WorkflowExecutionResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_workflow(
    applicant_id: str,
    body: WorkflowStartRequest = Body(default_factory=WorkflowStartRequest),
    user: User = Depends(require_permission(Permission.UNDERWRITING_INITIATE)),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowExecutionResponse:
    """Start a persistent LangGraph underwriting workflow from trusted DB records."""
    safe_app_id = sanitize_applicant_id(applicant_id)
    return coordinate_workflow_start(
        applicant_id=safe_app_id,
        body=body,
        user=user,
        workflow_service=workflow_service,
    )


@router.get("/threads", response_model=WorkflowThreadListResponse)
def list_workflow_threads_endpoint(
    application_id: Optional[str] = Query(default=None),
    workflow_status: Optional[str] = Query(default=None, max_length=64),
    human_review_status: Optional[str] = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
    user: User = Depends(
        require_any_permission(
            Permission.APPLICANT_VIEW_OWN, Permission.APPLICANT_VIEW_ALL
        )
    ),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowThreadListResponse:
    """List persisted workflow threads scoped cleanly by caller RBAC and ownership."""
    safe_app_id = (
        sanitize_applicant_id(application_id) if application_id is not None else None
    )
    return coordinate_workflow_list_threads(
        user=user,
        workflow_service=workflow_service,
        application_id=safe_app_id,
        workflow_status=workflow_status,
        human_review_status=human_review_status,
        limit=limit,
    )


@router.get("/threads/{thread_id}", response_model=WorkflowStateResponse)
def get_workflow_state_endpoint(
    thread_id: str,
    user: User = Depends(require_permission(Permission.UNDERWRITING_VIEW_RESULTS)),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowStateResponse:
    """Return a masked, allowlisted state summary for an authorized workflow thread."""
    safe_thread_id = sanitize_thread_id(thread_id)
    return coordinate_workflow_state(
        thread_id=safe_thread_id,
        user=user,
        workflow_service=workflow_service,
    )


@router.get("/threads/{thread_id}/history", response_model=WorkflowHistoryResponse)
def get_workflow_history_endpoint(
    thread_id: str,
    user: User = Depends(
        require_any_permission(Permission.AUDIT_VIEW_ALL, Permission.AUDIT_VIEW_OWN)
    ),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowHistoryResponse:
    """Return masked agent execution history and timeline events without prompts/secrets."""
    safe_thread_id = sanitize_thread_id(thread_id)
    return coordinate_workflow_history(
        thread_id=safe_thread_id,
        user=user,
        workflow_service=workflow_service,
    )


@router.get(
    "/applications/{applicant_id}/budget",
    response_model=WorkflowBudgetSummaryResponse,
)
def get_workflow_budget_endpoint(
    applicant_id: str,
    user: User = Depends(require_permission(Permission.UNDERWRITING_VIEW_RESULTS)),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowBudgetSummaryResponse:
    """Return credential-free LLM budget usage telemetry for an authorized applicant."""
    safe_app_id = sanitize_applicant_id(applicant_id)
    return coordinate_workflow_budget(
        applicant_id=safe_app_id,
        user=user,
        workflow_service=workflow_service,
    )


@router.post("/threads/{thread_id}/resume", response_model=WorkflowExecutionResponse)
def resume_workflow_endpoint(
    thread_id: str,
    body: WorkflowResumeRequest,
    user: User = Depends(
        require_any_permission(
            Permission.REVIEW_SUBMIT_DECISION,
            Permission.REVIEW_REQUEST_INFO,
            Permission.REVIEW_RETURN_INVESTIGATION,
        )
    ),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowExecutionResponse:
    """Resume an interrupted workflow thread using authoritative JWT reviewer identity."""
    safe_thread_id = sanitize_thread_id(thread_id)
    exec_response, _latest_event = coordinate_workflow_review(
        thread_id=safe_thread_id,
        body=body,
        user=user,
        workflow_service=workflow_service,
    )
    return exec_response


@router.post("/threads/{thread_id}/correct", response_model=WorkflowExecutionResponse)
def correct_workflow_endpoint(
    thread_id: str,
    body: WorkflowCorrectionRequest,
    user: User = Depends(require_permission(Permission.REVIEW_CORRECT_DECISION)),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowExecutionResponse:
    """Create an auditable linked correction workflow referencing a finalized decision."""
    safe_thread_id = sanitize_thread_id(thread_id)
    exec_response, _latest_event = coordinate_workflow_correction(
        thread_id=safe_thread_id,
        body=body,
        user=user,
        workflow_service=workflow_service,
    )
    return exec_response


@router.post("/threads/{thread_id}/reprocess", response_model=WorkflowExecutionResponse)
def reprocess_workflow_endpoint(
    thread_id: str,
    body: WorkflowReprocessRequest = Body(default_factory=WorkflowReprocessRequest),
    user: User = Depends(
        require_any_permission(
            Permission.UNDERWRITING_INITIATE,
            Permission.REVIEW_SUBMIT_DECISION,
        )
    ),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowExecutionResponse:
    """Incrementally OCR/extract newly uploaded supplementary documents and re-run affected stages."""
    safe_thread_id = sanitize_thread_id(thread_id)
    return coordinate_workflow_reprocess(
        thread_id=safe_thread_id,
        body=body,
        user=user,
        workflow_service=workflow_service,
    )


@router.post(
    "/threads/{thread_id}/conflicts/resolve",
    response_model=WorkflowExecutionResponse,
)
def resolve_workflow_conflict_endpoint(
    thread_id: str,
    body: DocumentConflictResolutionRequest,
    user: User = Depends(require_permission(Permission.REVIEW_SUBMIT_DECISION)),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowExecutionResponse:
    """Authorized Underwriter/Supervisor endpoint reconciling a historical document conflict."""
    safe_thread_id = sanitize_thread_id(thread_id)
    return coordinate_workflow_resolve_conflict(
        thread_id=safe_thread_id,
        body=body,
        user=user,
        workflow_service=workflow_service,
    )


@router.post("/threads/{thread_id}/recover", response_model=WorkflowExecutionResponse)
def recover_workflow_endpoint(
    thread_id: str,
    user: User = Depends(
        require_any_permission(
            Permission.UNDERWRITING_INITIATE,
            Permission.REVIEW_SUBMIT_DECISION,
            Permission.REVIEW_VIEW_ALL,
        )
    ),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> WorkflowExecutionResponse:
    """Safely recover a recoverable workflow thread or retry unsynced legacy projection."""
    safe_thread_id = sanitize_thread_id(thread_id)
    return coordinate_workflow_recover(
        thread_id=safe_thread_id,
        user=user,
        workflow_service=workflow_service,
    )


__all__ = ["router"]
