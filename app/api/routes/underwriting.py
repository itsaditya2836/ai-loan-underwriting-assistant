"""Underwriting pipeline execution and result retrieval API routes.

`POST /api/v1/underwriting/{applicant_id}/run` delegates directly to the shared
Phase 2E LangGraph `UnderwritingWorkflowService` so all underwriting execution
goes through one persistent, budget-safe, interruptible workflow engine.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status

from app.api.dependencies import (
    get_workflow_service,
    require_permission,
    sanitize_applicant_id,
)
from app.api.workflow_coordinator import (
    build_safe_state_summary,
    coordinate_workflow_start,
)
from app.api.workflow_schemas import WorkflowStartRequest
from app.auth.models import Role, User
from app.auth.permissions import Permission
from app.database.applications import get_submitted_application
from app.database.audit import get_audit_run_by_id
from app.database.workflow_store import get_workflow_thread_by_run_id
from app.orchestration.service import UnderwritingWorkflowService
from app.utils.helpers import get_logger

logger = get_logger(__name__)

router = APIRouter()


@router.post(
    "/{applicant_id}/run",
    response_model=Dict[str, Any],
    status_code=status.HTTP_201_CREATED,
    deprecated=True,
)
def run_underwriting(
    applicant_id: str,
    response: Response,
    user: User = Depends(require_permission(Permission.UNDERWRITING_INITIATE)),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> Dict[str, Any]:
    """Deprecated compatibility route delegating exclusively to LangGraph workflow execution."""
    safe_app_id = sanitize_applicant_id(applicant_id)
    logger.warning(
        "Deprecated endpoint POST /api/v1/underwriting/%s/run invoked by '%s'; "
        "delegating to LangGraph workflow orchestration.",
        safe_app_id,
        user.username,
    )

    try:
        wf_resp = coordinate_workflow_start(
            applicant_id=safe_app_id,
            body=WorkflowStartRequest(interrupt_on_review=True),
            user=user,
            workflow_service=workflow_service,
        )
    except HTTPException as exc:
        if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Internal underwriting execution error.",
            ) from exc
        raise

    response.headers["Deprecation"] = "true"
    response.headers["X-Deprecated-Endpoint"] = (
        f"Use POST /api/v1/workflows/applications/{safe_app_id}/start"
    )
    response.headers["Warning"] = (
        '299 - "Deprecated endpoint; delegates to LangGraph workflow orchestration."'
    )

    summary = wf_resp.state_summary
    return {
        "applicant_id": safe_app_id,
        "run_id": wf_resp.run_id,
        "thread_id": wf_resp.thread_id,
        "workflow_status": wf_resp.status,
        "human_review_status": wf_resp.human_review_status,
        "interrupted": wf_resp.interrupted,
        "pipeline_status": "PARTIAL_SUCCESS" if wf_resp.interrupted else "SUCCESS",
        "recommendation": summary.recommendation,
        "confidence": summary.confidence_pct,
        "risk_category": summary.risk_category,
        "risk_score": summary.risk_score,
        "eligibility_status": summary.eligibility_status,
        "document_verification_status": summary.document_verification_status,
        "human_review_required": True,
        "final_loan_execution_authorized": False,
        "summary": (
            f"LangGraph workflow '{wf_resp.thread_id}' started for '{safe_app_id}' "
            f"(status={wf_resp.status}, recommendation={summary.recommendation}, "
            f"verification={summary.document_verification_status}; human review required)."
        ),
        "initiated_by": wf_resp.initiated_by_user_id or user.user_id,
        "initiated_by_username": wf_resp.initiated_by_username or user.username,
        "initiated_by_role": wf_resp.initiated_by_role or user.role.value,
        "deprecated": True,
        "deprecation_notice": (
            f"Deprecated route delegated to LangGraph workflow '{wf_resp.thread_id}'. "
            f"Prefer POST /api/v1/workflows/applications/{safe_app_id}/start."
        ),
    }


def _get_authorized_run(
    run_id: str,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> Dict[str, Any]:
    """Retrieve a run by ID from legacy audit or workflow state and enforce LO ownership."""
    run = get_audit_run_by_id(run_id)
    if run is not None:
        owner_id = str(run.get("initiated_by_user_id") or "").strip()
        if user.role == Role.LOAN_OFFICER and (
            not owner_id or owner_id != user.user_id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to inspect this underwriting run.",
            )
        return run

    thread_meta = get_workflow_thread_by_run_id(
        run_id, db_path=workflow_service.state_db_path
    )
    if thread_meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Underwriting run '{run_id}' not found.",
        )

    thread_owner = str(thread_meta.get("initiated_by_user_id") or "").strip()
    if user.role == Role.LOAN_OFFICER and (
        not thread_owner or thread_owner != user.user_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to inspect this underwriting run.",
        )

    app_id = str(thread_meta.get("application_id") or "")
    submitted: Optional[Dict[str, Any]] = None
    if app_id:
        submitted = (
            get_submitted_application(app_id, db_path=workflow_service.state_db_path)
            if workflow_service.state_db_path
            else get_submitted_application(app_id)
        )
    if submitted is not None and user.role == Role.LOAN_OFFICER:
        app_owner = str(submitted.get("submitted_by_user_id") or "").strip()
        if not app_owner or app_owner != user.user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to inspect this underwriting run.",
            )

    case_state = workflow_service.get_workflow_state(
        thread_id=str(thread_meta["thread_id"])
    )
    safe_summary = build_safe_state_summary(case_state)
    return {
        "run_id": run_id,
        "application_id": app_id,
        "thread_id": thread_meta["thread_id"],
        "workflow_status": thread_meta["workflow_status"],
        "human_review_status": thread_meta["human_review_status"],
        "pipeline_status": "PARTIAL_SUCCESS",
        "recommendation": safe_summary.recommendation,
        "confidence": safe_summary.confidence_pct,
        "risk_category": safe_summary.risk_category,
        "risk_score": safe_summary.risk_score,
        "eligibility_status": safe_summary.eligibility_status,
        "document_verification_status": safe_summary.document_verification_status,
        "human_review_required": True,
        "final_loan_execution_authorized": False,
        "initiated_by_user_id": thread_meta.get("initiated_by_user_id"),
        "initiated_by_username": thread_meta.get("initiated_by_username"),
        "initiated_by_role": thread_meta.get("initiated_by_role"),
        "timestamp": thread_meta.get("updated_at") or thread_meta.get("created_at"),
    }


@router.get("/{run_id}", response_model=Dict[str, Any])
def get_underwriting_result(
    run_id: str,
    user: User = Depends(require_permission(Permission.UNDERWRITING_VIEW_RESULTS)),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> Dict[str, Any]:
    """Retrieve a specific underwriting run or active LangGraph run summary."""
    return _get_authorized_run(run_id, user, workflow_service)


@router.get("/{run_id}/status", response_model=Dict[str, Any])
def get_underwriting_status(
    run_id: str,
    user: User = Depends(require_permission(Permission.UNDERWRITING_VIEW_RESULTS)),
    workflow_service: UnderwritingWorkflowService = Depends(get_workflow_service),
) -> Dict[str, Any]:
    """Get the pipeline status of a specific underwriting run."""
    run = _get_authorized_run(run_id, user, workflow_service)
    return {
        "run_id": run["run_id"],
        "application_id": run["application_id"],
        "pipeline_status": run["pipeline_status"],
        "workflow_status": run.get("workflow_status"),
        "recommendation": run["recommendation"],
        "timestamp": run["timestamp"],
    }
