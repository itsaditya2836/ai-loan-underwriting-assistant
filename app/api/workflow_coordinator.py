"""Authoritative backend coordinator for FastAPI workflow operations and unified review routing.

Shared by `/api/v1/workflows/*` and LangGraph-backed `POST /api/v1/reviews/submit` calls so
authentication, RBAC, Loan Officer ownership, Maker-Checker rules, concurrency locking,
retry-safe legacy synchronization, and privacy masking share a single code path.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status

from app.api.review_queue import (  # noqa: F401  (re-exported, audit F-22)
    _build_applicant_catalog_map,
    _matches_api_queue_filters,
    _safe_summary_to_run_record,
    build_unified_case_review_summary,
    build_unified_review_queue_response,
)
from app.api.routes import documents as documents_route
from app.api.workflow_schemas import (
    DocumentConflictResolutionRequest,
    SafeExecutionHistoryEntry,
    SafeReviewEventSummary,
    SafeTimelineEvent,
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
from app.api.workflow_summaries import (  # noqa: F401  (re-exported, audit F-22)
    _FINALIZED_THREAD_STATUSES,
    _SPECIALIST_DISPLAY_NAMES,
    _build_safe_advisories,
    _build_safe_document_package_summary,
    _build_safe_interrupt_summary,
    _build_safe_review_summary,
    _find_audit_run,
    _find_legacy_reviews_for_run,
    _find_submitted_application,
    _mask_person_name,
    _scrub_list,
    build_budget_summary_response,
    build_safe_state_summary,
    build_thread_summary,
    compute_legacy_sync_state,
)
from app.auth.models import User
from app.auth.permissions import (
    MakerCheckerError,
    Permission,
    check_permission,
    enforce_correction_requires_supervisor,
    enforce_not_self_review,
)
from app.database.workflow_store import (
    WorkflowThreadConflictError,
    claim_workflow_thread_for_recovery,
    get_workflow_thread,
    lock_workflow_start,
    pending_document_reconciliation,
    release_workflow_thread_resume_claim,
    resolve_sqlite_db_path,
)
from app.document_processing.dossier import DossierIntegrityError
from app.orchestration.langgraph_state import scrub_and_mask_sensitive_text
from app.orchestration.langgraph_workflow import (
    InvalidHumanReviewResumeError,
    WorkflowConflictError,
    WorkflowResumptionError,
)
from app.orchestration.legacy_projection import (
    LANGGRAPH_PIPELINE_VERSION,
)
from app.orchestration.orchestrator import UnderwritingOrchestrator
from app.orchestration.service import (
    UnderwritingWorkflowService,
    WorkflowExecutionResult,
)
from app.schemas.applicant import Applicant
from app.schemas.review import HumanReviewAction
from app.utils.helpers import get_logger

logger = get_logger(__name__)

ACTION_PERMISSION_MAP: Dict[HumanReviewAction, Permission] = {
    HumanReviewAction.START_REVIEW: Permission.REVIEW_SUBMIT_DECISION,
    HumanReviewAction.APPROVE: Permission.REVIEW_SUBMIT_DECISION,
    HumanReviewAction.REJECT: Permission.REVIEW_SUBMIT_DECISION,
    HumanReviewAction.RETURN_TO_PENDING: Permission.REVIEW_SUBMIT_DECISION,
    HumanReviewAction.REQUEST_ADDITIONAL_INFO: Permission.REVIEW_REQUEST_INFO,
    HumanReviewAction.RETURN_FOR_INVESTIGATION: Permission.REVIEW_RETURN_INVESTIGATION,
}

_ACTIVE_THREAD_STATUSES = frozenset(
    {
        "created",
        "intake_complete",
        "evaluating",
        "partial_complete",
        "awaiting_human_review",
        "escalated",
        "awaiting_additional_information",
        "resuming",
        "recovering",
        "running",
    }
)
_INFLIGHT_LOCK_STATUSES = frozenset({"resuming", "recovering"})


def _enforce_single_owner_if_scoped(
    user: User,
    *,
    thread_meta: Optional[Dict[str, Any]] = None,
    submitted_app: Optional[Dict[str, Any]] = None,
    resource_label: str = "workflow",
) -> None:
    """Enforce Loan Officer (non-VIEW_ALL) isolation across app and thread ownership."""
    if check_permission(user.role, Permission.APPLICANT_VIEW_ALL):
        return

    if submitted_app is not None:
        app_owner = submitted_app.get("submitted_by_user_id")
        if not app_owner or app_owner != user.user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Not authorized to access another user's or unattributed {resource_label}.",
            )

    if thread_meta is not None:
        thread_owner = thread_meta.get("initiated_by_user_id")
        if thread_owner != user.user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Not authorized to access another user's {resource_label}.",
            )


def _resolve_applicant_for_start(
    applicant_id: str,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> Tuple[Applicant, Optional[Dict[str, Any]]]:
    """Resolve Applicant solely from trusted DB or synthetic catalog records with fail-closed ownership."""
    has_view_all = check_permission(user.role, Permission.APPLICANT_VIEW_ALL)
    submitted = _find_submitted_application(applicant_id, workflow_service)
    if submitted is not None:
        if not has_view_all:
            owner_id = submitted.get("submitted_by_user_id")
            if not owner_id or owner_id != user.user_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Not authorized to initiate underwriting for an unattributed or another officer's application.",
                )
        return Applicant.model_validate(submitted), submitted

    loaded = UnderwritingOrchestrator().load_applicant(applicant_id)
    if loaded is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Applicant '{applicant_id}' not found.",
        )
    return loaded, None


def _resolve_safe_document_package_dir(applicant_id: str) -> Optional[str]:
    """Resolve durable applicant document directory safely without traversal."""
    base_real = os.path.realpath(documents_route.resolve_documents_base_dir())
    candidate = os.path.join(base_real, applicant_id)
    if os.path.realpath(candidate) != candidate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid applicant document directory.",
        )
    return candidate if os.path.isdir(candidate) else None


def resolve_owned_thread(
    thread_id: str,
    user: User,
    workflow_service: UnderwritingWorkflowService,
    *,
    resource_label: str = "workflow thread",
    allow_pending_reconciliation: bool = False,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Load persisted workflow thread metadata (404 if missing) and enforce LO ownership."""
    raw_thread = workflow_service.get_thread_metadata(thread_id=thread_id)
    if raw_thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow thread '{thread_id}' not found.",
        )
    thread_dict = dict(raw_thread)
    app_id = str(thread_dict.get("application_id") or "")
    submitted = (
        _find_submitted_application(app_id, workflow_service) if app_id else None
    )
    _enforce_single_owner_if_scoped(
        user,
        thread_meta=thread_dict,
        submitted_app=submitted,
        resource_label=resource_label,
    )
    if not allow_pending_reconciliation and pending_document_reconciliation(
        application_id=app_id, db_path=workflow_service.state_db_path
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Document reconciliation is pending. An authorized Checker must recover it.",
        )
    return thread_dict, submitted


def _build_execution_response(
    result: WorkflowExecutionResult,
    workflow_service: UnderwritingWorkflowService,
    *,
    projection_attempted: bool = False,
) -> WorkflowExecutionResponse:
    """Convert internal WorkflowExecutionResult into safe public API contract."""
    synced, recoverable, sync_status = compute_legacy_sync_state(
        workflow_service,
        run_id=result.run_id,
        workflow_status=result.status,
        case_state=result.case_state,
        explicit_legacy_run_id=result.legacy_run_id,
        projection_attempted=projection_attempted,
    )
    human_rev_status = (
        result.case_state.workflow.human_review_status.value
        if result.case_state is not None
        else "PENDING"
    )
    budget_resp: Optional[WorkflowBudgetSummaryResponse] = None
    if result.budget_summary:
        budget_resp = build_budget_summary_response(
            result.budget_summary, workflow_service
        )

    safe_err = (
        scrub_and_mask_sensitive_text(result.error_message)[:240]
        if result.error_message
        else None
    )

    return WorkflowExecutionResponse(
        application_id=result.application_id,
        thread_id=result.thread_id,
        run_id=result.run_id,
        status=result.status,
        human_review_status=human_rev_status,
        interrupted=bool(result.interrupted),
        human_review_required=True,
        final_loan_execution_authorized=False,
        interrupt_payload=_build_safe_interrupt_summary(result.interrupt_payload),
        state_summary=build_safe_state_summary(
            result.case_state,
            db_path=workflow_service.state_db_path,
            settings=workflow_service.settings,
        ),
        routing_decisions=_scrub_list(result.routing_decisions),
        budget_summary=budget_resp,
        initiated_by_user_id=result.initiated_by_user_id,
        initiated_by_username=result.initiated_by_username,
        initiated_by_role=result.initiated_by_role,
        legacy_projection_synced=synced,
        legacy_sync_recoverable=recoverable,
        legacy_sync_status=sync_status,
        legacy_run_id=result.legacy_run_id,
        parent_thread_id=(
            result.case_state.workflow.parent_thread_id
            if result.case_state is not None
            else None
        ),
        parent_run_id=(
            result.case_state.workflow.parent_run_id
            if result.case_state is not None
            else None
        ),
        parent_review_id=(
            result.case_state.workflow.parent_review_id
            if result.case_state is not None
            else None
        ),
        error_code=result.error_code,
        error_message=safe_err,
    )


_HTTP_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


def _map_resume_exception(exc: Exception) -> HTTPException:
    """Translate workflow resume/validation errors cleanly without leaking internal state."""
    if isinstance(exc, DossierIntegrityError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error_code": exc.code, "message": str(exc)},
        )
    safe_detail = scrub_and_mask_sensitive_text(str(exc))[:300]
    if isinstance(exc, WorkflowConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=safe_detail)
    if isinstance(exc, InvalidHumanReviewResumeError):
        lower = safe_detail.lower()
        if any(
            marker in lower
            for marker in (
                "permission",
                "authorized",
                "maker-checker",
                "supervisor",
                "authenticated",
                "active",
                "inactive",
                "locked",
                "forbidden",
                "own submission",
                "own workflow",
                "own underwriting",
            )
        ):
            return HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=safe_detail
            )
        return HTTPException(status_code=_HTTP_422, detail=safe_detail)
    if isinstance(exc, WorkflowResumptionError):
        lower = safe_detail.lower()
        if (
            "unknown" in lower
            or "not found" in lower
            or "no persisted checkpoint" in lower
        ):
            return HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=safe_detail
            )
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=safe_detail)
    logger.error("Unexpected workflow resume error: %s", safe_detail)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Workflow review execution failed safely.",
    )


# ---------------------------------------------------------------------------
# Authoritative Coordinators
# ---------------------------------------------------------------------------


def coordinate_workflow_start(
    *,
    applicant_id: str,
    body: WorkflowStartRequest,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> WorkflowExecutionResponse:
    """Validate ownership/duplicate starts and invoke LangGraph workflow synchronously."""
    applicant_model, submitted = _resolve_applicant_for_start(
        applicant_id, user, workflow_service
    )
    target_thread = body.thread_id or f"thread:{applicant_id}"
    package_dir = _resolve_safe_document_package_dir(applicant_id)

    try:
        db_path = workflow_service.state_db_path or resolve_sqlite_db_path(
            settings=workflow_service.settings
        )
        with lock_workflow_start(db_path, applicant_id, target_thread):
            if (
                workflow_service.get_thread_metadata(thread_id=target_thread)
                is not None
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Workflow thread '{target_thread}' already exists.",
                )
            existing_threads = workflow_service.list_threads(
                application_id=applicant_id, limit=50
            )
            if any(
                row.get("workflow_status") in _ACTIVE_THREAD_STATUSES
                for row in existing_threads
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"An active or paused workflow already exists for application '{applicant_id}'.",
                )
            if submitted is not None:
                # Read the editable profile again while updates are excluded.
                applicant_model, _ = _resolve_applicant_for_start(
                    applicant_id, user, workflow_service
                )
            result = workflow_service.start_workflow(
                application_id=applicant_id,
                applicant=applicant_model,
                package_dir=package_dir,
                thread_id=target_thread,
                interrupt_on_review=body.interrupt_on_review,
                use_existing_documents=body.use_existing_documents,
                initiator_user=user,
                raise_on_error=True,
            )
    except WorkflowThreadConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except (DossierIntegrityError, WorkflowConflictError) as exc:
        raise _map_resume_exception(exc) from None
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "Workflow start failed safely (applicant_id=%s, user_id=%s): %s",
            applicant_id,
            user.user_id,
            scrub_and_mask_sensitive_text(str(exc)),
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Workflow execution failed safely due to a backend or provider error.",
        )

    if result.status == "failed":
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Workflow execution failed safely.",
        )

    attempted = not result.interrupted and result.status not in (
        "awaiting_human_review",
        "failed",
    )
    return _build_execution_response(
        result, workflow_service, projection_attempted=attempted
    )


def coordinate_workflow_list_threads(
    *,
    user: User,
    workflow_service: UnderwritingWorkflowService,
    application_id: Optional[str] = None,
    workflow_status: Optional[str] = None,
    human_review_status: Optional[str] = None,
    limit: int = 100,
) -> WorkflowThreadListResponse:
    """List workflow threads with strict Loan Officer application & initiator isolation."""
    has_view_all = check_permission(user.role, Permission.APPLICANT_VIEW_ALL)
    scoped_initiator: Optional[str] = None

    if not has_view_all:
        scoped_initiator = user.user_id
        if application_id:
            submitted = _find_submitted_application(application_id, workflow_service)
            if (
                submitted is not None
                and submitted.get("submitted_by_user_id")
                and submitted["submitted_by_user_id"] != user.user_id
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Not authorized to list workflows for another officer's application.",
                )

    rows = workflow_service.list_threads(
        application_id=application_id,
        initiated_by_user_id=scoped_initiator,
        workflow_status=workflow_status,
        human_review_status=human_review_status,
        limit=limit,
    )

    visible_rows: List[Dict[str, Any]] = []
    for row in rows:
        if not has_view_all:
            if row.get("initiated_by_user_id") != user.user_id:
                continue
            app_id = str(row.get("application_id") or "")
            sub = _find_submitted_application(app_id, workflow_service)
            if sub and sub.get("submitted_by_user_id") != user.user_id:
                continue
        visible_rows.append(row)

    summaries = [
        build_thread_summary(r, workflow_service=workflow_service) for r in visible_rows
    ]
    return WorkflowThreadListResponse(
        threads=summaries, total=len(summaries), limit=limit
    )


def coordinate_workflow_state(
    *,
    thread_id: str,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> WorkflowStateResponse:
    """Return privacy-masked state & lifecycle summary for an authorized workflow thread."""
    thread_meta, _sub = resolve_owned_thread(
        thread_id, user, workflow_service, resource_label="workflow thread"
    )
    case_state = workflow_service.get_workflow_state(thread_id=thread_id)
    synced, recoverable, sync_status = compute_legacy_sync_state(
        workflow_service,
        run_id=thread_meta.get("latest_run_id"),
        workflow_status=str(thread_meta.get("workflow_status") or ""),
        case_state=case_state,
    )
    return WorkflowStateResponse(
        thread=build_thread_summary(thread_meta, workflow_service=workflow_service),
        state_summary=build_safe_state_summary(
            case_state,
            db_path=workflow_service.state_db_path,
            settings=workflow_service.settings,
        ),
        human_review_required=True,
        final_loan_execution_authorized=False,
        legacy_projection_synced=synced,
        legacy_sync_recoverable=recoverable,
        legacy_sync_status=sync_status,
    )


def coordinate_workflow_history(
    *,
    thread_id: str,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> WorkflowHistoryResponse:
    """Return masked agent execution history and chronological review/execution timeline."""
    thread_meta, _sub = resolve_owned_thread(
        thread_id, user, workflow_service, resource_label="workflow execution history"
    )
    app_id = str(thread_meta.get("application_id") or "")
    raw_exec_rows = workflow_service.get_execution_history(thread_id=thread_id)
    case_state = workflow_service.get_workflow_state(thread_id=thread_id)

    exec_entries: List[SafeExecutionHistoryEntry] = []
    timeline: List[SafeTimelineEvent] = []

    for row in raw_exec_rows:
        routing_safe = (
            scrub_and_mask_sensitive_text(str(row["routing_decision"]))
            if row.get("routing_decision")
            else None
        )
        err_safe = (
            scrub_and_mask_sensitive_text(str(row["error_message"]))
            if row.get("error_message")
            else None
        )
        entry = SafeExecutionHistoryEntry(
            execution_id=str(row.get("execution_id") or ""),
            run_id=row.get("run_id"),
            node_name=row.get("node_name"),
            agent_id=str(row.get("agent_id") or ""),
            attempt_number=int(row.get("attempt_number") or 1),
            status=str(row.get("status") or ""),
            provider=row.get("provider"),
            model=row.get("model"),
            fallback_used=bool(row.get("fallback_used", False)),
            input_tokens=row.get("input_tokens"),
            output_tokens=row.get("output_tokens"),
            total_tokens=row.get("total_tokens"),
            estimated_cost_usd=row.get("estimated_cost_usd"),
            cost_basis=str(row.get("cost_basis") or "UNAVAILABLE"),
            duration_ms=row.get("duration_ms"),
            routing_decision=routing_safe,
            provider_audit=row.get("provider_audit"),
            error_code=row.get("error_code"),
            error_message=err_safe,
            started_at=row.get("started_at"),
            completed_at=row.get("completed_at"),
            created_at=row.get("created_at"),
        )
        exec_entries.append(entry)
        timeline.append(
            SafeTimelineEvent(
                event_type="EXECUTION",
                timestamp=entry.completed_at or entry.created_at or entry.started_at,
                actor=entry.agent_id,
                status=entry.status,
                summary=f"Node '{entry.node_name or entry.agent_id}' -> {entry.status}",
                details=entry.routing_decision or entry.error_message,
            )
        )

    seen_review_ids: set[str] = set()
    if case_state is not None:
        for ev in case_state.workflow.human_review_events:
            seen_review_ids.add(ev.review_id)
            safe_rev = _build_safe_review_summary(ev)
            timeline.append(
                SafeTimelineEvent(
                    event_type="HUMAN_REVIEW",
                    timestamp=safe_rev.review_timestamp,
                    actor=safe_rev.reviewer_id,
                    status=safe_rev.new_review_status,
                    summary=f"Human review '{safe_rev.action}' -> {safe_rev.new_review_status}",
                    details=safe_rev.decision_reason,
                )
            )

    run_id = thread_meta.get("latest_run_id")
    if run_id:
        for rev in _find_legacy_reviews_for_run(str(run_id), workflow_service):
            rid = str(rev.get("review_id") or "")
            if rid in seen_review_ids:
                continue
            safe_rev = _build_safe_review_summary(rev)
            timeline.append(
                SafeTimelineEvent(
                    event_type="HUMAN_REVIEW",
                    timestamp=safe_rev.review_timestamp,
                    actor=safe_rev.reviewer_id,
                    status=safe_rev.new_review_status,
                    summary=f"Human review '{safe_rev.action}' -> {safe_rev.new_review_status}",
                    details=safe_rev.decision_reason,
                )
            )

    timeline.sort(key=lambda item: item.timestamp or "")

    return WorkflowHistoryResponse(
        thread_id=str(thread_meta["thread_id"]),
        application_id=app_id,
        latest_run_id=run_id,
        workflow_status=str(thread_meta["workflow_status"]),
        human_review_status=str(thread_meta["human_review_status"]),
        execution_events=exec_entries,
        timeline_events=timeline,
    )


def coordinate_workflow_budget(
    *,
    applicant_id: str,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> WorkflowBudgetSummaryResponse:
    """Return credential-free LLM budget telemetry for an authorized applicant."""
    submitted = _find_submitted_application(applicant_id, workflow_service)
    threads = workflow_service.list_threads(application_id=applicant_id, limit=50)
    catalog_applicant = (
        UnderwritingOrchestrator().load_applicant(applicant_id)
        if submitted is None and not threads
        else None
    )

    if submitted is None and not threads and catalog_applicant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Applicant '{applicant_id}' not found.",
        )

    if not check_permission(user.role, Permission.APPLICANT_VIEW_ALL):
        _enforce_single_owner_if_scoped(
            user,
            submitted_app=submitted,
            thread_meta=threads[0] if threads else None,
            resource_label="applicant budget summary",
        )
        if any(t.get("initiated_by_user_id") != user.user_id for t in threads):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to view another officer's workflow budget.",
            )

    raw_budget = workflow_service.get_budget_summary(application_id=applicant_id)
    return build_budget_summary_response(raw_budget, workflow_service)


def coordinate_workflow_review(
    *,
    thread_id: str,
    body: WorkflowResumeRequest,
    user: User,
    workflow_service: UnderwritingWorkflowService,
    expected_application_id: Optional[str] = None,
) -> Tuple[WorkflowExecutionResponse, Optional[SafeReviewEventSummary]]:
    """Single authoritative backend coordinator for resuming workflows via human review."""
    thread_meta = workflow_service.get_thread_metadata(thread_id=thread_id)
    if thread_meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow thread '{thread_id}' not found.",
        )
    app_id = str(thread_meta.get("application_id") or "")
    if expected_application_id is not None and expected_application_id != app_id:
        raise HTTPException(
            status_code=_HTTP_422,
            detail=(
                f"Review application_id '{expected_application_id}' does not match "
                f"workflow thread application '{app_id}'."
            ),
        )

    required_perm = ACTION_PERMISSION_MAP[body.action]
    if not check_permission(user.role, required_perm):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Permission '{required_perm.value}' required for action '{body.action.value}'."
            ),
        )

    if body.is_correction:
        try:
            enforce_correction_requires_supervisor(user.role)
        except MakerCheckerError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=scrub_and_mask_sensitive_text(str(exc)),
            )

    # Cross-check Maker-Checker against FastAPI application/audit DBs AND thread initiator
    submitted = _find_submitted_application(app_id, workflow_service)
    run_id = str(thread_meta.get("latest_run_id") or "")
    run_row = _find_audit_run(run_id, workflow_service)
    maker_checks = (
        (
            thread_meta.get("initiated_by_user_id"),
            "review their own workflow initiation",
        ),
        (
            submitted.get("submitted_by_user_id") if submitted else None,
            "approve or review their own submitted application",
        ),
        (
            run_row.get("initiated_by_user_id") if run_row else None,
            "review their own underwriting submission",
        ),
    )
    for owner_id, op_desc in maker_checks:
        try:
            enforce_not_self_review(user.user_id, owner_id, operation=op_desc)
        except MakerCheckerError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=scrub_and_mask_sensitive_text(str(exc)),
            )

    review_payload: Dict[str, Any] = {
        "application_id": app_id,
        "action": body.action.value,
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

    try:
        result = workflow_service.resume_workflow(
            thread_id=thread_id,
            review_submission=review_payload,
            reviewer_user=user,
            sync_legacy_projection=True,
            raise_on_error=True,
        )
    except (
        DossierIntegrityError,
        InvalidHumanReviewResumeError,
        WorkflowConflictError,
        WorkflowResumptionError,
    ) as exc:
        raise _map_resume_exception(exc) from exc
    except Exception as exc:
        logger.error(
            "Unexpected error resuming workflow '%s': %s",
            thread_id,
            scrub_and_mask_sensitive_text(str(exc)),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Workflow review resume failed safely.",
        )

    attempted = (
        not result.interrupted
        and result.status not in ("awaiting_human_review", "failed")
    ) or (
        bool(result.case_state and result.case_state.workflow.human_review_events)
        and result.status in ("escalated", "awaiting_additional_information")
    )
    response = _build_execution_response(
        result, workflow_service, projection_attempted=attempted
    )
    latest_event: Optional[SafeReviewEventSummary] = None
    if result.case_state and result.case_state.workflow.human_review_events:
        latest_event = _build_safe_review_summary(
            result.case_state.workflow.human_review_events[-1]
        )
    return response, latest_event


def coordinate_workflow_correction(
    *,
    thread_id: str,
    body: WorkflowCorrectionRequest | WorkflowResumeRequest,
    user: User,
    workflow_service: UnderwritingWorkflowService,
    expected_application_id: Optional[str] = None,
) -> Tuple[WorkflowExecutionResponse, Optional[SafeReviewEventSummary]]:
    """Create an auditable linked correction workflow for a finalized review decision."""
    thread_meta = workflow_service.get_thread_metadata(thread_id=thread_id)
    if thread_meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow thread '{thread_id}' not found.",
        )
    app_id = str(thread_meta.get("application_id") or "")
    if expected_application_id is not None and expected_application_id != app_id:
        raise HTTPException(
            status_code=_HTTP_422,
            detail=(
                f"Correction application_id '{expected_application_id}' does not match "
                f"workflow thread application '{app_id}'."
            ),
        )

    required_perm = ACTION_PERMISSION_MAP[body.action]
    if not check_permission(user.role, required_perm) or not check_permission(
        user.role, Permission.REVIEW_CORRECT_DECISION
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Permissions '{Permission.REVIEW_CORRECT_DECISION.value}' and "
                f"'{required_perm.value}' are required for linked decision corrections."
            ),
        )
    try:
        enforce_correction_requires_supervisor(user.role)
    except MakerCheckerError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=scrub_and_mask_sensitive_text(str(exc)),
        )

    submitted = _find_submitted_application(app_id, workflow_service)
    run_id = str(thread_meta.get("latest_run_id") or "")
    run_row = _find_audit_run(run_id, workflow_service)
    for owner_id, op_desc in (
        (
            thread_meta.get("initiated_by_user_id"),
            "review their own workflow initiation",
        ),
        (
            submitted.get("submitted_by_user_id") if submitted else None,
            "approve or review their own submitted application",
        ),
        (
            run_row.get("initiated_by_user_id") if run_row else None,
            "review their own underwriting submission",
        ),
    ):
        try:
            enforce_not_self_review(user.user_id, owner_id, operation=op_desc)
        except MakerCheckerError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=scrub_and_mask_sensitive_text(str(exc)),
            )

    corr_payload: Dict[str, Any] = {
        "application_id": app_id,
        "action": body.action.value,
        "decision_reason": body.decision_reason,
        "comments": body.comments,
        "additional_info_request": body.additional_info_request,
        "additional_info_response": body.additional_info_response,
        "investigation_instructions": body.investigation_instructions,
        "is_correction": True,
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
    try:
        result = workflow_service.correct_workflow(
            parent_thread_id=thread_id,
            correction_submission=corr_payload,
            reviewer_user=user,
            sync_legacy_projection=True,
            raise_on_error=True,
        )
    except (
        DossierIntegrityError,
        InvalidHumanReviewResumeError,
        WorkflowConflictError,
        WorkflowResumptionError,
    ) as exc:
        raise _map_resume_exception(exc) from exc
    except Exception as exc:
        logger.error(
            "Unexpected error creating linked correction for '%s': %s",
            thread_id,
            scrub_and_mask_sensitive_text(str(exc)),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Linked workflow correction failed safely.",
        )

    attempted = not result.interrupted and result.status not in (
        "awaiting_human_review",
        "failed",
    )
    response = _build_execution_response(
        result, workflow_service, projection_attempted=attempted
    )
    latest_event: Optional[SafeReviewEventSummary] = None
    if result.case_state and result.case_state.workflow.human_review_events:
        latest_event = _build_safe_review_summary(
            result.case_state.workflow.human_review_events[-1]
        )
    return response, latest_event


def coordinate_workflow_reprocess(
    *,
    thread_id: str,
    body: WorkflowReprocessRequest,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> WorkflowExecutionResponse:
    """Safely reprocess uploaded supplementary evidence on an active/paused workflow thread."""
    if not (
        check_permission(user.role, Permission.UNDERWRITING_INITIATE)
        or check_permission(user.role, Permission.REVIEW_SUBMIT_DECISION)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User lacks permission to reprocess supplementary workflow documents.",
        )

    thread_meta, _sub = resolve_owned_thread(
        thread_id,
        user,
        workflow_service,
        resource_label="supplementary document reprocessing",
    )
    cur_wf = str(thread_meta.get("workflow_status") or "")
    cur_rev = str(thread_meta.get("human_review_status") or "PENDING")
    if cur_wf in _FINALIZED_THREAD_STATUSES or cur_rev in ("APPROVED", "REJECTED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Workflow thread '{thread_id}' is finalized ('{cur_wf}' / '{cur_rev}') "
                "and cannot reprocess supplementary documents."
            ),
        )
    if cur_wf in _INFLIGHT_LOCK_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Workflow thread '{thread_id}' already has an active '{cur_wf}' operation.",
        )

    try:
        result = workflow_service.reprocess_supplementary_documents(
            thread_id=thread_id,
            actor_user=user,
            return_to_pending=bool(body.return_to_pending),
            reason=body.reason,
            sync_legacy_projection=True,
            raise_on_error=True,
        )
    except (
        DossierIntegrityError,
        InvalidHumanReviewResumeError,
        WorkflowConflictError,
        WorkflowResumptionError,
    ) as exc:
        raise _map_resume_exception(exc) from exc
    except Exception as exc:
        logger.error(
            "Unexpected error reprocessing supplementary documents for '%s': %s",
            thread_id,
            scrub_and_mask_sensitive_text(str(exc)),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Supplementary document reprocessing failed safely.",
        )

    return _build_execution_response(
        result, workflow_service, projection_attempted=True
    )


def coordinate_workflow_resolve_conflict(
    *,
    thread_id: str,
    body: DocumentConflictResolutionRequest,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> WorkflowExecutionResponse:
    """Authorized Underwriter/Supervisor action reconciling a historical document conflict."""
    if not check_permission(user.role, Permission.REVIEW_SUBMIT_DECISION):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Permission '{Permission.REVIEW_SUBMIT_DECISION.value}' required to "
                "reconcile historical document conflicts."
            ),
        )
    if not body.confirmed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit confirmation (`confirmed=true`) is required to resolve a document conflict.",
        )

    thread_meta, _sub = resolve_owned_thread(
        thread_id,
        user,
        workflow_service,
        resource_label="document conflict reconciliation",
        allow_pending_reconciliation=True,
    )
    app_id = str(thread_meta.get("application_id") or "")
    cur_wf = str(thread_meta.get("workflow_status") or "")
    cur_rev = str(thread_meta.get("human_review_status") or "PENDING")
    if cur_wf in _FINALIZED_THREAD_STATUSES or cur_rev in ("APPROVED", "REJECTED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Workflow thread '{thread_id}' is finalized ('{cur_wf}' / '{cur_rev}') "
                "and cannot resolve document conflicts."
            ),
        )
    if cur_wf in _INFLIGHT_LOCK_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Workflow thread '{thread_id}' already has an active '{cur_wf}' operation.",
        )

    submitted = _find_submitted_application(app_id, workflow_service)
    run_id = str(thread_meta.get("latest_run_id") or "")
    run_row = _find_audit_run(run_id, workflow_service)
    for owner_id, op_desc in (
        (
            thread_meta.get("initiated_by_user_id"),
            "reconcile conflicts on their own workflow initiation",
        ),
        (
            submitted.get("submitted_by_user_id") if submitted else None,
            "reconcile conflicts on their own submitted application",
        ),
        (
            run_row.get("initiated_by_user_id") if run_row else None,
            "reconcile conflicts on their own underwriting submission",
        ),
    ):
        try:
            enforce_not_self_review(user.user_id, owner_id, operation=op_desc)
        except MakerCheckerError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=scrub_and_mask_sensitive_text(str(exc)),
            )

    try:
        result = workflow_service.reconcile_document_conflict(
            thread_id=thread_id,
            superseded_filename=body.superseded_filename,
            corrective_filename=body.corrective_filename,
            field_ids=body.field_ids,
            reason=body.reason,
            actor_user=user,
            return_to_pending=bool(body.return_to_pending),
            sync_legacy_projection=True,
            raise_on_error=True,
        )
    except (
        DossierIntegrityError,
        InvalidHumanReviewResumeError,
        WorkflowConflictError,
        WorkflowResumptionError,
    ) as exc:
        raise _map_resume_exception(exc) from exc
    except Exception as exc:
        logger.error(
            "Unexpected error reconciling document conflict for '%s': %s",
            thread_id,
            scrub_and_mask_sensitive_text(str(exc)),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document reconciliation request failed. An operation may be pending. Check workflow status before retrying.",
        )

    return _build_execution_response(
        result, workflow_service, projection_attempted=True
    )


def coordinate_workflow_recover(
    *,
    thread_id: str,
    user: User,
    workflow_service: UnderwritingWorkflowService,
) -> WorkflowExecutionResponse:
    """Safely recover an eligible workflow thread or retry pending legacy audit projection."""
    thread_meta, _sub = resolve_owned_thread(
        thread_id,
        user,
        workflow_service,
        resource_label="workflow recovery",
        allow_pending_reconciliation=True,
    )
    cur_wf = str(thread_meta.get("workflow_status") or "")
    cur_rev = str(thread_meta.get("human_review_status") or "PENDING")
    db_path = workflow_service.state_db_path

    operation = pending_document_reconciliation(
        application_id=thread_meta["application_id"], db_path=db_path
    )
    if operation is not None:
        if not check_permission(user.role, Permission.REVIEW_SUBMIT_DECISION):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Document reconciliation recovery requires Checker permission.",
            )
        try:
            result = workflow_service.recover_workflow(
                thread_id=thread_id, reconciliation_actor=user, raise_on_error=True
            )
        except (
            DossierIntegrityError,
            InvalidHumanReviewResumeError,
            WorkflowResumptionError,
        ) as exc:
            raise _map_resume_exception(exc) from exc
        except Exception as exc:
            logger.error(
                "Document reconciliation recovery stopped for '%s'.", thread_id
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Document reconciliation recovery stopped. Check workflow status before retrying.",
            ) from exc
        return _build_execution_response(
            result, workflow_service, projection_attempted=True
        )

    if cur_wf in _INFLIGHT_LOCK_STATUSES:
        # Persisted claims can survive a process exit. The checkpoint worker
        # holds a kernel lock for the entire ordinary resume/recovery operation.
        try:
            result = workflow_service.recover_workflow(
                thread_id=thread_id, restore_abandoned_claim=True, raise_on_error=True
            )
        except (
            DossierIntegrityError,
            WorkflowConflictError,
            WorkflowResumptionError,
        ) as exc:
            raise _map_resume_exception(exc) from exc
        except Exception as exc:
            logger.error(
                "Interrupted recovery failed safely for thread '%s'.", thread_id
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Workflow recovery failed safely.",
            ) from exc
        return _build_execution_response(
            result,
            workflow_service,
            projection_attempted=not result.interrupted
            and result.status not in ("awaiting_human_review", "failed"),
        )

    # A recorded human decision can precede the last graph checkpoint.
    finalized = cur_wf in _FINALIZED_THREAD_STATUSES
    if finalized and not workflow_service.has_pending_execution(thread_id=thread_id):
        current_state = workflow_service.get_workflow_state(thread_id=thread_id)
        synced, recoverable, _ = compute_legacy_sync_state(
            workflow_service,
            run_id=thread_meta.get("latest_run_id"),
            workflow_status=cur_wf,
            case_state=current_state,
        )
        if synced or not recoverable:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Workflow thread '{thread_id}' is already finalized ('{cur_wf}') "
                    "and does not require recovery."
                ),
            )
        try:
            claim_workflow_thread_for_recovery(
                thread_id=thread_id,
                allowed_statuses={cur_wf},
                db_path=db_path,
                settings=workflow_service.settings,
            )
        except WorkflowThreadConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=scrub_and_mask_sensitive_text(str(exc)),
            ) from exc

        try:
            legacy_id = workflow_service.sync_legacy_projection(
                thread_id=thread_id, include_interrupted=False
            )
            release_workflow_thread_resume_claim(
                thread_id=thread_id,
                workflow_status=cur_wf,
                human_review_status=cur_rev,
                db_path=db_path,
                settings=workflow_service.settings,
            )
            if not legacy_id:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Legacy audit projection retry failed safely.",
                )
            recovered_result = workflow_service.recover_workflow(
                thread_id=thread_id,
                sync_legacy_projection=False,
                raise_on_error=True,
            ).model_copy(update={"legacy_run_id": legacy_id})
            return _build_execution_response(
                recovered_result, workflow_service, projection_attempted=True
            )
        except HTTPException:
            release_workflow_thread_resume_claim(
                thread_id=thread_id,
                workflow_status=cur_wf,
                human_review_status=cur_rev,
                db_path=db_path,
                settings=workflow_service.settings,
            )
            raise
        except Exception as exc:
            release_workflow_thread_resume_claim(
                thread_id=thread_id,
                workflow_status=cur_wf,
                human_review_status=cur_rev,
                db_path=db_path,
                settings=workflow_service.settings,
            )
            logger.error(
                "Legacy projection recovery failed for '%s': %s",
                thread_id,
                scrub_and_mask_sensitive_text(str(exc)),
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Legacy audit projection retry failed safely.",
            )

    try:
        claimed = claim_workflow_thread_for_recovery(
            thread_id=thread_id,
            allowed_statuses={cur_wf} if finalized else None,
            db_path=db_path,
            settings=workflow_service.settings,
        )
    except WorkflowThreadConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=scrub_and_mask_sensitive_text(str(exc)),
        ) from exc

    if claimed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow thread '{thread_id}' not found.",
        )

    prior_rev = str(claimed.get("human_review_status") or cur_rev)
    try:
        res = workflow_service.recover_workflow(
            thread_id=thread_id,
            sync_legacy_projection=True,
            raise_on_error=True,
        )
        restored_wf = (
            "awaiting_human_review"
            if res.interrupted
            else (res.status or str(claimed.get("workflow_status") or cur_wf))
        )
        release_workflow_thread_resume_claim(
            thread_id=thread_id,
            workflow_status=restored_wf,
            human_review_status=(
                res.case_state.workflow.human_review_status.value
                if res.case_state is not None
                else prior_rev
            ),
            db_path=db_path,
            settings=workflow_service.settings,
        )
        attempted = not res.interrupted and res.status not in (
            "awaiting_human_review",
            "failed",
        )
        return _build_execution_response(
            res, workflow_service, projection_attempted=attempted
        )
    except (
        DossierIntegrityError,
        WorkflowConflictError,
        WorkflowResumptionError,
    ) as exc:
        release_workflow_thread_resume_claim(
            thread_id=thread_id,
            workflow_status=cur_wf,
            human_review_status=prior_rev,
            db_path=db_path,
            settings=workflow_service.settings,
        )
        raise _map_resume_exception(exc) from exc
    except Exception as exc:
        release_workflow_thread_resume_claim(
            thread_id=thread_id,
            workflow_status=cur_wf,
            human_review_status=prior_rev,
            db_path=db_path,
            settings=workflow_service.settings,
        )
        logger.error(
            "Workflow recovery failed safely for '%s': %s",
            thread_id,
            scrub_and_mask_sensitive_text(str(exc)),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Workflow recovery failed safely.",
        )


def resolve_workflow_thread_for_legacy_review(
    source_run_id: str,
    workflow_service: UnderwritingWorkflowService,
) -> Optional[Dict[str, Any]]:
    """Determine if a legacy review submission's source_run_id targets a LangGraph workflow."""
    from app.database.workflow_store import get_workflow_thread_by_run_id

    thread_meta = get_workflow_thread_by_run_id(
        source_run_id,
        db_path=workflow_service.state_db_path,
        settings=workflow_service.settings,
    )
    if thread_meta is not None:
        return thread_meta

    run_row = _find_audit_run(source_run_id, workflow_service)
    if run_row is not None:
        snapshot = run_row.get("details_snapshot") or {}
        if isinstance(snapshot, str):
            import json

            try:
                snapshot = json.loads(snapshot)
            except Exception:
                snapshot = {}
        pipeline_ver = str(run_row.get("pipeline_version") or "")
        snap_tid = (
            snapshot.get("workflow_thread_id") if isinstance(snapshot, dict) else None
        )
        if snap_tid:
            resolved = get_workflow_thread(
                str(snap_tid),
                db_path=workflow_service.state_db_path,
                settings=workflow_service.settings,
            )
            if resolved is not None:
                return resolved
        if pipeline_ver == LANGGRAPH_PIPELINE_VERSION:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Associated LangGraph workflow thread for run '{source_run_id}' not found.",
            )
    return None


__all__ = [
    "ACTION_PERMISSION_MAP",
    "build_unified_case_review_summary",
    "build_unified_review_queue_response",
    "coordinate_workflow_budget",
    "coordinate_workflow_correction",
    "coordinate_workflow_history",
    "coordinate_workflow_list_threads",
    "coordinate_workflow_recover",
    "coordinate_workflow_review",
    "coordinate_workflow_start",
    "coordinate_workflow_state",
    "resolve_owned_thread",
    "resolve_workflow_thread_for_legacy_review",
]
