"""Clean orchestration service layer for the Phase 2D LangGraph workflow."""

from __future__ import annotations

import logging
from threading import RLock
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from app.auth.models import User
from app.database.workflow_store import (
    get_agent_execution_audit_history,
    get_case_budget_summary,
    get_latest_case_state_snapshot,
    get_latest_workflow_thread_for_application,
    get_workflow_thread,
    list_workflow_threads,
)
from app.orchestration.langgraph_workflow import (
    InvalidHumanReviewResumeError,
    LangGraphUnderwritingOrchestrator,
    WorkflowConflictError,
    WorkflowResumptionError,
)
from app.orchestration.legacy_projection import persist_legacy_audit_projection
from app.schemas.case_state import LoanCaseState
from config.settings import Settings, get_settings

logger = logging.getLogger(__name__)


class WorkflowExecutionResult(BaseModel):
    """Structured response contract returned by UnderwritingWorkflowService."""

    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    application_id: str
    thread_id: str
    run_id: str
    status: str
    interrupted: bool = False
    interrupt_payload: Optional[Dict[str, Any]] = None
    case_state: Optional[LoanCaseState] = None
    routing_decisions: List[str] = Field(default_factory=list)
    budget_summary: Dict[str, Any] = Field(default_factory=dict)
    initiated_by_user_id: Optional[str] = None
    initiated_by_username: Optional[str] = None
    initiated_by_role: Optional[str] = None
    legacy_run_id: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


def _get_field(obj: Any, key: str) -> Any:
    """Safely extract a field from either a dict row or a Pydantic/object record."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _extract_application_id(
    case_state: Optional[LoanCaseState],
    fallback: Optional[str] = None,
) -> str:
    """Safely extract application_id from canonical LoanCaseState or fallback."""
    if case_state is not None:
        identity = getattr(case_state, "identity", None)
        if identity is not None and getattr(identity, "application_id", None):
            return str(identity.application_id)
        direct = getattr(case_state, "application_id", None)
        if direct:
            return str(direct)
    return str(fallback or "")


def _extract_workflow_status(
    case_state: Optional[LoanCaseState],
    *,
    interrupted: bool = False,
) -> str:
    """Convert canonical workflow status enum into a normalized lowercase string."""
    wf = getattr(case_state, "workflow", None) if case_state is not None else None
    status_obj = getattr(wf, "workflow_status", None) if wf is not None else None
    if status_obj is None and case_state is not None:
        status_obj = getattr(case_state, "workflow_status", None)
    raw = getattr(status_obj, "value", status_obj)
    raw_str = str(raw).strip() if raw is not None and str(raw).strip() else None

    if interrupted:
        if raw_str in ("escalated", "awaiting_additional_information"):
            return raw_str
        return "awaiting_human_review"
    if raw_str:
        return raw_str
    return "completed"


def _extract_case_state_from_snapshot(snapshot: Any) -> Optional[LoanCaseState]:
    """Reconstruct LoanCaseState from a persisted snapshot record if present."""
    if snapshot is None:
        return None
    for attr in ("case_state_json", "state_json", "state_payload", "case_state"):
        payload = getattr(snapshot, attr, None)
        if payload is not None:
            break
    else:
        payload = None
    if payload is None:
        return None
    if isinstance(payload, LoanCaseState):
        return payload
    if isinstance(payload, str):
        return LoanCaseState.model_validate_json(payload)
    if isinstance(payload, dict):
        return LoanCaseState.model_validate(payload)
    return None


class UnderwritingWorkflowService:
    """Application service facade over the LangGraph underwriting orchestrator."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        orchestrator: Optional[LangGraphUnderwritingOrchestrator] = None,
        provider_manager: Optional[Any] = None,
        enable_llm: bool = True,
        checkpoint_db_path: Optional[str] = None,
        state_db_path: Optional[str] = None,
        **orchestrator_kwargs: Any,
    ) -> None:
        """Initialize the workflow service and shared LangGraph orchestrator."""
        self.settings = settings or get_settings()
        self.checkpoint_db_path = checkpoint_db_path
        self.state_db_path = state_db_path
        if orchestrator is not None:
            self.orchestrator = orchestrator
        else:
            self.orchestrator = LangGraphUnderwritingOrchestrator(
                settings=self.settings,
                provider_manager=provider_manager,
                enable_llm=enable_llm,
                checkpoint_db_path=checkpoint_db_path,
                state_db_path=state_db_path,
                **orchestrator_kwargs,
            )

    @property
    def shared_provider_manager(self) -> Any:
        """Expose the single shared ProviderManager instance across all agents."""
        return self.orchestrator.shared_provider_manager

    def _build_success_result(
        self,
        raw: Dict[str, Any],
        *,
        fallback_application_id: Optional[str] = None,
    ) -> WorkflowExecutionResult:
        """Map raw orchestrator return data into WorkflowExecutionResult."""
        case_state: Optional[LoanCaseState] = raw.get("case_state")
        interrupted = bool(raw.get("interrupted", False))
        application_id = _extract_application_id(
            case_state, fallback=fallback_application_id
        )
        status_value = _extract_workflow_status(case_state, interrupted=interrupted)
        resolved_thread_id = str(raw.get("thread_id", ""))
        uid = raw.get("initiated_by_user_id")
        uname = raw.get("initiated_by_username")
        urole = raw.get("initiated_by_role")
        if resolved_thread_id and not uid:
            thread_meta = self.get_thread_metadata(thread_id=resolved_thread_id)
            if thread_meta is not None:
                uid = _get_field(thread_meta, "initiated_by_user_id")
                uname = uname or _get_field(thread_meta, "initiated_by_username")
                urole = urole or _get_field(thread_meta, "initiated_by_role")

        return WorkflowExecutionResult(
            application_id=application_id,
            thread_id=resolved_thread_id,
            run_id=str(raw.get("run_id", "")),
            status=status_value,
            interrupted=interrupted,
            interrupt_payload=raw.get("interrupt_payload"),
            case_state=case_state,
            routing_decisions=list(raw.get("routing_decisions") or []),
            budget_summary=dict(raw.get("budget_summary") or {}),
            initiated_by_user_id=uid,
            initiated_by_username=uname,
            initiated_by_role=urole,
        )

    def _build_failure_result(
        self,
        exc: Exception,
        *,
        application_id: Optional[str],
        thread_id: Optional[str],
        run_id: str = "",
    ) -> WorkflowExecutionResult:
        """Normalize an unexpected workflow failure while preserving partial state."""
        resolved_app_id = application_id or ""
        partial_state: Optional[LoanCaseState] = None

        if thread_id:
            try:
                partial_state = self.get_workflow_state(thread_id=thread_id)
            except Exception:
                partial_state = None
            if not resolved_app_id:
                thread_record = self.get_thread_metadata(thread_id=thread_id)
                if thread_record is not None:
                    resolved_app_id = str(
                        _get_field(thread_record, "application_id") or ""
                    )

        if partial_state is None and resolved_app_id:
            partial_state = self.get_workflow_state(application_id=resolved_app_id)

        if partial_state is not None and not resolved_app_id:
            resolved_app_id = _extract_application_id(partial_state)

        budget_summary: Dict[str, Any] = {}
        if resolved_app_id:
            try:
                budget_summary = self.get_budget_summary(application_id=resolved_app_id)
            except Exception:
                budget_summary = {}

        logger.error(
            "Workflow execution failed cleanly without losing partial snapshot "
            "(application_id=%s, thread_id=%s, error=%s: %s)",
            resolved_app_id or "unknown",
            thread_id or "unknown",
            type(exc).__name__,
            exc,
        )
        return WorkflowExecutionResult(
            application_id=resolved_app_id,
            thread_id=thread_id or "",
            run_id=run_id,
            status="failed",
            interrupted=False,
            interrupt_payload=None,
            case_state=partial_state,
            routing_decisions=[],
            budget_summary=budget_summary,
            error_code=type(exc).__name__,
            error_message=str(exc),
        )

    def _sync_legacy_projection_safe(
        self,
        result: WorkflowExecutionResult,
        *,
        include_interrupted: bool = False,
    ) -> Optional[str]:
        """Best-effort project workflow state to legacy audit tables without clobbering workflow."""
        if result.case_state is None or not result.run_id:
            return None
        has_review_events = bool(result.case_state.workflow.human_review_events)
        allow_escalated_sync = has_review_events and result.status in (
            "escalated",
            "awaiting_additional_information",
        )
        if (
            not include_interrupted
            and not allow_escalated_sync
            and (
                result.interrupted
                or result.status in ("awaiting_human_review", "failed")
            )
        ):
            return None
        try:
            exec_history: List[Dict[str, Any]] = []
            if result.thread_id:
                try:
                    rows = self.get_execution_history(thread_id=result.thread_id)
                    for row in rows:
                        if isinstance(row, dict):
                            exec_history.append(row)
                        elif hasattr(row, "model_dump"):
                            exec_history.append(row.model_dump())
                except Exception:
                    exec_history = []
            return persist_legacy_audit_projection(
                result.case_state,
                run_id=result.run_id,
                thread_id=result.thread_id or None,
                initiated_by_user_id=result.initiated_by_user_id,
                initiated_by_username=result.initiated_by_username,
                initiated_by_role=result.initiated_by_role,
                budget_summary=result.budget_summary or None,
                execution_history=exec_history or None,
                db_path=self.state_db_path,
            )
        except Exception as exc:
            logger.warning(
                "Non-fatal legacy audit projection failure "
                "(application_id=%s, run_id=%s, thread_id=%s): %s",
                result.application_id or "unknown",
                result.run_id,
                result.thread_id or "unknown",
                exc,
            )
            return None

    def start_workflow(
        self,
        *,
        application_id: str,
        applicant: Optional[Any] = None,
        initial_state: Optional[LoanCaseState] = None,
        package_dir: Optional[str] = None,
        thread_id: Optional[str] = None,
        run_id: Optional[str] = None,
        interrupt_on_review: Optional[bool] = None,
        use_existing_documents: Optional[bool] = None,
        initiator_user: Optional[User] = None,
        initiated_by_user_id: Optional[str] = None,
        initiated_by_username: Optional[str] = None,
        initiated_by_role: Optional[str] = None,
        sync_legacy_projection: bool = True,
        raise_on_error: bool = False,
    ) -> WorkflowExecutionResult:
        """Execute or interrupt a persistent LangGraph underwriting workflow."""
        try:
            raw = self.orchestrator.start(
                application_id=application_id,
                applicant=applicant,
                initial_state=initial_state,
                package_dir=package_dir,
                thread_id=thread_id,
                run_id=run_id,
                interrupt_on_review=interrupt_on_review,
                use_existing_documents=use_existing_documents,
                initiator_user=initiator_user,
                initiated_by_user_id=initiated_by_user_id,
                initiated_by_username=initiated_by_username,
                initiated_by_role=initiated_by_role,
            )
            result = self._build_success_result(
                raw, fallback_application_id=application_id
            )
            if sync_legacy_projection:
                legacy_run_id = self._sync_legacy_projection_safe(result)
                if legacy_run_id:
                    result = result.model_copy(update={"legacy_run_id": legacy_run_id})
            return result
        except Exception as exc:
            if raise_on_error:
                raise
            return self._build_failure_result(
                exc,
                application_id=application_id,
                thread_id=thread_id,
                run_id=run_id or "",
            )

    def resume_workflow(
        self,
        *,
        thread_id: str,
        review_submission: Union[Any, Dict[str, Any]],
        reviewer_user: Optional[User] = None,
        sync_legacy_projection: bool = True,
        raise_on_error: bool = False,
    ) -> WorkflowExecutionResult:
        """Resume an interrupted workflow after validated human review submission."""
        try:
            raw = self.orchestrator.resume(
                thread_id=thread_id,
                review_submission=review_submission,
                reviewer_user=reviewer_user,
            )
            result = self._build_success_result(raw)
            if sync_legacy_projection:
                legacy_run_id = self._sync_legacy_projection_safe(result)
                if legacy_run_id:
                    result = result.model_copy(update={"legacy_run_id": legacy_run_id})
            return result
        except (
            InvalidHumanReviewResumeError,
            WorkflowConflictError,
            WorkflowResumptionError,
        ):
            raise
        except Exception as exc:
            if raise_on_error:
                raise
            return self._build_failure_result(
                exc,
                application_id=None,
                thread_id=thread_id,
            )

    def correct_workflow(
        self,
        *,
        parent_thread_id: str,
        correction_submission: Union[Any, Dict[str, Any]],
        reviewer_user: Optional[User] = None,
        correction_thread_id: Optional[str] = None,
        correction_run_id: Optional[str] = None,
        sync_legacy_projection: bool = True,
        raise_on_error: bool = False,
    ) -> WorkflowExecutionResult:
        """Execute an auditable linked correction workflow referencing a finalized decision."""
        try:
            raw = self.orchestrator.execute_linked_correction(
                parent_thread_id=parent_thread_id,
                correction_submission=correction_submission,
                reviewer_user=reviewer_user,
                correction_thread_id=correction_thread_id,
                correction_run_id=correction_run_id,
            )
            result = self._build_success_result(raw)
            if sync_legacy_projection:
                legacy_run_id = self._sync_legacy_projection_safe(result)
                if legacy_run_id:
                    result = result.model_copy(update={"legacy_run_id": legacy_run_id})
            return result
        except (
            InvalidHumanReviewResumeError,
            WorkflowConflictError,
            WorkflowResumptionError,
        ):
            raise
        except Exception as exc:
            if raise_on_error:
                raise
            return self._build_failure_result(
                exc,
                application_id=None,
                thread_id=parent_thread_id,
            )

    def recover_workflow(
        self,
        *,
        thread_id: str,
        reconciliation_actor: Optional[User] = None,
        restore_abandoned_claim: bool = False,
        sync_legacy_projection: bool = True,
        raise_on_error: bool = False,
    ) -> WorkflowExecutionResult:
        """Recover and continue or inspect an interrupted/crashed workflow thread."""
        try:
            raw = (
                self.orchestrator.recover_document_reconciliation(
                    thread_id=thread_id, actor_user=reconciliation_actor
                )
                if reconciliation_actor is not None
                else self.orchestrator.recover(
                    thread_id=thread_id, restore_abandoned_claim=restore_abandoned_claim
                )
            )
            result = self._build_success_result(raw)
            if sync_legacy_projection:
                legacy_run_id = self._sync_legacy_projection_safe(result)
                if legacy_run_id:
                    result = result.model_copy(update={"legacy_run_id": legacy_run_id})
            return result
        except WorkflowResumptionError:
            raise
        except Exception as exc:
            if raise_on_error:
                raise
            return self._build_failure_result(
                exc,
                application_id=None,
                thread_id=thread_id,
            )

    def reprocess_supplementary_documents(
        self,
        *,
        thread_id: str,
        actor_user: Optional[User] = None,
        return_to_pending: bool = False,
        reason: Optional[str] = None,
        sync_legacy_projection: bool = True,
        raise_on_error: bool = False,
    ) -> WorkflowExecutionResult:
        """Execute incremental supplementary document processing & affected workflow stages."""
        try:
            raw = self.orchestrator.reprocess_supplementary_documents(
                thread_id=thread_id,
                actor_user=actor_user,
                return_to_pending=return_to_pending,
                reason=reason,
            )
            result = self._build_success_result(raw)
            if sync_legacy_projection:
                legacy_run_id = self._sync_legacy_projection_safe(result)
                if legacy_run_id:
                    result = result.model_copy(update={"legacy_run_id": legacy_run_id})
            return result
        except (
            InvalidHumanReviewResumeError,
            WorkflowConflictError,
            WorkflowResumptionError,
        ):
            raise
        except Exception as exc:
            if raise_on_error:
                raise
            return self._build_failure_result(
                exc,
                application_id=None,
                thread_id=thread_id,
            )

    def reconcile_document_conflict(
        self,
        *,
        thread_id: str,
        superseded_filename: str,
        corrective_filename: str,
        field_ids: List[str],
        reason: str,
        actor_user: Optional[User] = None,
        return_to_pending: bool = False,
        sync_legacy_projection: bool = True,
        raise_on_error: bool = False,
    ) -> WorkflowExecutionResult:
        """Reconcile an identified historical document conflict cleanly and re-evaluate downstream stages."""
        try:
            raw = self.orchestrator.reconcile_document_conflict(
                thread_id=thread_id,
                superseded_filename=superseded_filename,
                corrective_filename=corrective_filename,
                field_ids=field_ids,
                reason=reason,
                actor_user=actor_user,
                return_to_pending=return_to_pending,
            )
            result = self._build_success_result(raw)
            if sync_legacy_projection:
                legacy_run_id = self._sync_legacy_projection_safe(result)
                if legacy_run_id:
                    result = result.model_copy(update={"legacy_run_id": legacy_run_id})
            return result
        except (
            InvalidHumanReviewResumeError,
            WorkflowConflictError,
            WorkflowResumptionError,
        ):
            raise
        except Exception as exc:
            if raise_on_error:
                raise
            return self._build_failure_result(
                exc,
                application_id=None,
                thread_id=thread_id,
            )

    def sync_legacy_projection(
        self,
        *,
        thread_id: str,
        include_interrupted: bool = True,
    ) -> Optional[str]:
        """Explicitly mirror (or retry) a persisted workflow thread to legacy audit tables."""
        recovered = self.recover_workflow(
            thread_id=thread_id,
            sync_legacy_projection=False,
        )
        if recovered.case_state is None or not recovered.run_id:
            return None
        return self._sync_legacy_projection_safe(
            recovered, include_interrupted=include_interrupted
        )

    def list_threads(
        self,
        *,
        application_id: Optional[str] = None,
        initiated_by_user_id: Optional[str] = None,
        workflow_status: Optional[str] = None,
        human_review_status: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List persisted workflow threads ordered by most recently updated."""
        return list_workflow_threads(
            application_id=application_id,
            initiated_by_user_id=initiated_by_user_id,
            workflow_status=workflow_status,
            human_review_status=human_review_status,
            limit=limit,
            db_path=self.state_db_path,
            settings=self.settings,
        )

    def shutdown(self) -> None:
        """Cleanly release adapter/orchestrator resources owned by this service."""
        close_fn = getattr(self.orchestrator, "close", None)
        if callable(close_fn):
            close_fn()

    def get_workflow_state(
        self,
        *,
        thread_id: Optional[str] = None,
        application_id: Optional[str] = None,
    ) -> Optional[LoanCaseState]:
        """Return latest LoanCaseState from checkpoint storage or SQLite snapshots."""
        resolved_thread_id = thread_id
        if resolved_thread_id is None and application_id is not None:
            latest_thread = self.get_thread_metadata(application_id=application_id)
            if latest_thread is not None:
                resolved_thread_id = _get_field(latest_thread, "thread_id")

        if resolved_thread_id is not None:
            checkpoint_state = self.orchestrator.get_state(thread_id=resolved_thread_id)
            if checkpoint_state is not None:
                return checkpoint_state
            snapshot = get_latest_case_state_snapshot(
                thread_id=resolved_thread_id,
                db_path=self.state_db_path,
                settings=self.settings,
            )
            recovered = _extract_case_state_from_snapshot(snapshot)
            if recovered is not None:
                return recovered

        if application_id is not None:
            snapshot = get_latest_case_state_snapshot(
                application_id=application_id,
                db_path=self.state_db_path,
                settings=self.settings,
            )
            return _extract_case_state_from_snapshot(snapshot)
        return None

    def get_execution_history(
        self,
        *,
        application_id: Optional[str] = None,
        thread_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> List[Any]:
        """Return ordered specialist execution audit records from SQLite."""
        return get_agent_execution_audit_history(
            application_id=application_id,
            thread_id=thread_id,
            run_id=run_id,
            db_path=self.state_db_path,
            settings=self.settings,
        )

    def get_thread_metadata(
        self,
        *,
        thread_id: Optional[str] = None,
        application_id: Optional[str] = None,
    ) -> Optional[Any]:
        """Look up persistent workflow thread metadata by thread_id or application_id."""
        if thread_id is not None:
            return get_workflow_thread(
                thread_id,
                db_path=self.state_db_path,
                settings=self.settings,
            )
        if application_id is not None:
            return get_latest_workflow_thread_for_application(
                application_id,
                db_path=self.state_db_path,
                settings=self.settings,
            )
        return None

    def has_pending_execution(self, *, thread_id: str) -> bool:
        """Check whether recovery can advance the saved graph."""
        return self.orchestrator.has_pending_execution(thread_id=thread_id)

    def get_checkpoint_history(self, *, thread_id: str) -> List[Dict[str, Any]]:
        """Inspect persisted LangGraph checkpoint history for a thread."""
        return self.orchestrator.get_checkpoint_history(thread_id=thread_id)

    def get_budget_summary(self, *, application_id: str) -> Dict[str, Any]:
        """Fetch persistent SQLite LLM budget summary for an application."""
        return get_case_budget_summary(
            application_id,
            db_path=self.state_db_path,
            settings=self.settings,
        )


_WORKFLOW_SERVICE_LOCK = RLock()
_WORKFLOW_SERVICE_INSTANCE: Optional[UnderwritingWorkflowService] = None
_WORKFLOW_SERVICE_EXPLICIT: bool = False
_WORKFLOW_SERVICE_DB_URL: Optional[str] = None
_WORKFLOW_SERVICE_CP_PATH: Optional[str] = None


def get_workflow_service(
    *,
    settings: Optional[Settings] = None,
    enable_llm: Optional[bool] = None,
    checkpoint_db_path: Optional[str] = None,
    state_db_path: Optional[str] = None,
    force_recreate: bool = False,
) -> UnderwritingWorkflowService:
    """Return the thread-safe process-scoped UnderwritingWorkflowService instance."""
    global _WORKFLOW_SERVICE_INSTANCE, _WORKFLOW_SERVICE_EXPLICIT
    global _WORKFLOW_SERVICE_DB_URL, _WORKFLOW_SERVICE_CP_PATH
    with _WORKFLOW_SERVICE_LOCK:
        resolved_settings = settings or get_settings()
        if _WORKFLOW_SERVICE_INSTANCE is not None and not force_recreate:
            if _WORKFLOW_SERVICE_EXPLICIT:
                return _WORKFLOW_SERVICE_INSTANCE
            if (
                settings is None
                and checkpoint_db_path is None
                and state_db_path is None
                and _WORKFLOW_SERVICE_DB_URL == resolved_settings.database_url
                and _WORKFLOW_SERVICE_CP_PATH
                == resolved_settings.langgraph_checkpoint_db_path
            ):
                return _WORKFLOW_SERVICE_INSTANCE
            if (
                settings is not None
                and _WORKFLOW_SERVICE_DB_URL == resolved_settings.database_url
                and _WORKFLOW_SERVICE_CP_PATH
                == resolved_settings.langgraph_checkpoint_db_path
            ):
                return _WORKFLOW_SERVICE_INSTANCE
        if _WORKFLOW_SERVICE_INSTANCE is not None:
            try:
                _WORKFLOW_SERVICE_INSTANCE.shutdown()
            except Exception:
                pass
        resolved_enable_llm = True if enable_llm is None else bool(enable_llm)
        _WORKFLOW_SERVICE_INSTANCE = UnderwritingWorkflowService(
            settings=resolved_settings,
            enable_llm=resolved_enable_llm,
            checkpoint_db_path=checkpoint_db_path,
            state_db_path=state_db_path,
        )
        _WORKFLOW_SERVICE_EXPLICIT = False
        _WORKFLOW_SERVICE_DB_URL = resolved_settings.database_url
        _WORKFLOW_SERVICE_CP_PATH = resolved_settings.langgraph_checkpoint_db_path
        return _WORKFLOW_SERVICE_INSTANCE


def set_workflow_service(
    service: Optional[UnderwritingWorkflowService],
) -> Optional[UnderwritingWorkflowService]:
    """Inject or replace the process-scoped workflow service cleanly."""
    global _WORKFLOW_SERVICE_INSTANCE, _WORKFLOW_SERVICE_EXPLICIT
    global _WORKFLOW_SERVICE_DB_URL, _WORKFLOW_SERVICE_CP_PATH
    with _WORKFLOW_SERVICE_LOCK:
        previous = _WORKFLOW_SERVICE_INSTANCE
        if previous is not None and previous is not service:
            try:
                previous.shutdown()
            except Exception:
                pass
        _WORKFLOW_SERVICE_INSTANCE = service
        _WORKFLOW_SERVICE_EXPLICIT = service is not None
        _WORKFLOW_SERVICE_DB_URL = None
        _WORKFLOW_SERVICE_CP_PATH = None
        return _WORKFLOW_SERVICE_INSTANCE


def reset_workflow_service() -> None:
    """Shut down and clear the process-scoped workflow service cleanly."""
    global _WORKFLOW_SERVICE_INSTANCE, _WORKFLOW_SERVICE_EXPLICIT
    global _WORKFLOW_SERVICE_DB_URL, _WORKFLOW_SERVICE_CP_PATH
    with _WORKFLOW_SERVICE_LOCK:
        if _WORKFLOW_SERVICE_INSTANCE is not None:
            try:
                _WORKFLOW_SERVICE_INSTANCE.shutdown()
            finally:
                _WORKFLOW_SERVICE_INSTANCE = None
                _WORKFLOW_SERVICE_EXPLICIT = False
                _WORKFLOW_SERVICE_DB_URL = None
                _WORKFLOW_SERVICE_CP_PATH = None


__all__ = [
    "UnderwritingWorkflowService",
    "WorkflowExecutionResult",
    "get_workflow_service",
    "reset_workflow_service",
    "set_workflow_service",
]
