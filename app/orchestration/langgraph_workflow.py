"""Phase 2D Central Orchestrator Agent powered by LangGraph + SQLite checkpointing.

Coordinates all specialist stages via typed `StateGraph(UnderwritingGraphState)`:
1. initialize_case -> 2. document_intake -> 3. extraction_evaluation
-> conditional parallel fan-out -> [verification | fraud_investigation | financial_analysis]
-> specialist_join -> credit_risk -> underwriting_decision
-> conditional human-review interrupt / selective post-review re-verification -> finalize_workflow.

Maintains single shared ProviderManager with atomic SQLite budget reservations,
strict msgpack checkpoint serialization, and immutable audit trails.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from app.agents.base import sanitize_untrusted_text
from app.agents.decision_agent import UnderwritingDecisionAgent
from app.agents.document_agent import DocumentIntakeAgent
from app.agents.extraction_eval_agent import ExtractionEvaluationAgent
from app.agents.financial_agent import FinancialAnalysisAgent
from app.agents.fraud_agent import FraudInvestigationAgent
from app.agents.risk_agent import CreditRiskAgent
from app.agents.verification_agent import (
    _AUTHORIZED_HUMAN_VERIFICATION_ROLES,
    VerificationAgent,
)
from app.auth.models import Role, User
from app.auth.permissions import (
    MakerCheckerError,
    Permission,
    check_permission,
    enforce_correction_requires_supervisor,
    enforce_not_self_review,
)
from app.database.applications import get_submitted_application
from app.database.audit import get_audit_run_by_id
from app.database.reconciliation_store import (
    ReconciliationAuthorityError,
    begin_reconciliation_dispatch,
    complete_reconciliation,
    get_matching_reconciliation,
    lock_reconciliation,
    prepare_reconciliation,
)
from app.database.reviews import (
    find_duplicate_review_submission,
    get_correction_by_parent_review_id,
    get_human_review_by_id,
    insert_human_review_event,
)
from app.database.workflow_store import (
    WorkflowThreadConflictError,
    claim_linked_correction_slot,
    claim_workflow_thread_for_resume,
    get_agent_execution_audit_history,
    get_latest_case_state_snapshot,
    get_unincorporated_application_documents,
    get_workflow_thread,
    init_phase2d_tables,
    list_application_documents,
    list_workflow_threads,
    lock_workflow_progress,
    mark_application_documents_processed,
    open_sqlite_connection,
    pending_document_reconciliation,
    release_linked_correction_slot,
    release_workflow_thread_resume_claim,
    resolve_checkpoint_db_path,
    resolve_sqlite_db_path,
    run_begin_immediate,
    save_agent_execution_audit,
    save_case_state_snapshot,
    upsert_workflow_thread,
)
from app.document_processing.applicant_reference import has_legacy_reference_diagnostics
from app.document_processing.document_package import (
    aggregate_fields_with_reconciliation,
)
from app.document_processing.dossier import (
    DossierIntegrityError,
    bind_snapshot_provenance,
    dossier_directory,
    verified_dossier,
)
from app.document_processing.security import (
    sanitize_processing_error,
)
from app.llm.exceptions import (
    CostLimitExceededError,
    InvalidAPIKeyError,
    MissingAPIKeyError,
    UnsupportedModelError,
    UnsupportedProviderError,
    scrub_sensitive_text,
)
from app.llm.provider_manager import ProviderManager
from app.llm.schemas import SpecialistProviderRoute, WorkflowProviderAudit
from app.orchestration.consistency import validate_document_output
from app.orchestration.langgraph_state import (
    UnderwritingGraphState,
    build_checkpoint_serializer,
    build_workflow_delta,
    graph_state_to_loan_case_state,
    loan_case_state_to_graph_state,
    scrub_and_mask_sensitive_text,
)
from app.orchestration.legacy_projection import _derive_document_verification_status
from app.review.service import validate_review_transition
from app.schemas import (
    AgentExecutionAuditRecord,
    AgentExecutionMetadata,
    AgentIdentifier,
    AgentLifecycleStatus,
    AgentOutputContract,
    Applicant,
    CaseIdentity,
    CaseWorkflowStatus,
    DocumentPackageResult,
    DocumentProcessingState,
    EvidenceReference,
    EvidenceSourceType,
    HumanReviewAction,
    HumanReviewEvent,
    HumanReviewSubmission,
    LoanCaseState,
    WorkflowMetadataState,
    validate_workflow_status_transition,
)
from app.schemas.case_state import expand_reconciled_fields
from app.schemas.review import ACTION_TO_TARGET_STATUS, ReviewStatus
from app.utils.helpers import get_logger
from config.settings import RETIRED_LLM_PROVIDER, Settings, get_settings

logger = get_logger(__name__)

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


class LangGraphUnderwritingOrchestrator:
    """Central Orchestrator Agent executing the 7-agent workflow via LangGraph + SQLite."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        provider_manager: Optional[ProviderManager] = None,
        enable_llm: bool = True,
        document_agent: Optional[DocumentIntakeAgent] = None,
        extraction_agent: Optional[ExtractionEvaluationAgent] = None,
        verification_agent: Optional[VerificationAgent] = None,
        fraud_agent: Optional[FraudInvestigationAgent] = None,
        financial_agent: Optional[FinancialAnalysisAgent] = None,
        credit_risk_agent: Optional[CreditRiskAgent] = None,
        decision_agent: Optional[UnderwritingDecisionAgent] = None,
        applicants_data_path: Optional[str] = None,
        documents_dir: Optional[str] = None,
        checkpoint_db_path: Optional[str] = None,
        state_db_path: Optional[str] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.enable_llm = enable_llm
        self.state_db_path = state_db_path or resolve_sqlite_db_path(
            settings=self.settings
        )
        self.checkpoint_db_path = checkpoint_db_path or resolve_checkpoint_db_path(
            settings=self.settings
        )
        init_phase2d_tables(db_path=self.state_db_path)

        # Single shared ProviderManager across all 6 specialist hybrid agents
        self.provider_manager = provider_manager or ProviderManager(
            settings=self.settings,
            budget_db_path=self.state_db_path,
        )

        self.applicants_data_path = applicants_data_path or os.path.join(
            "data", "synthetic_data", "applicants.json"
        )
        self._documents_dir_override = documents_dir
        self._explicit_settings = settings

        self.document_agent = document_agent or DocumentIntakeAgent()
        self.extraction_agent = extraction_agent or ExtractionEvaluationAgent(
            provider_manager=self.provider_manager, enable_llm=enable_llm
        )
        self.verification_agent = verification_agent or VerificationAgent(
            provider_manager=self.provider_manager, enable_llm=enable_llm
        )
        self.fraud_agent = fraud_agent or FraudInvestigationAgent(
            provider_manager=self.provider_manager, enable_llm=enable_llm
        )
        self.financial_agent = financial_agent or FinancialAnalysisAgent(
            provider_manager=self.provider_manager, enable_llm=enable_llm
        )
        self.credit_risk_agent = credit_risk_agent or CreditRiskAgent(
            provider_manager=self.provider_manager, enable_llm=enable_llm
        )
        self.decision_agent = decision_agent or UnderwritingDecisionAgent(
            provider_manager=self.provider_manager, enable_llm=enable_llm
        )

        # Guarantee all injected hybrid agents share the runtime ProviderManager when unset
        for agent in (
            self.extraction_agent,
            self.verification_agent,
            self.fraud_agent,
            self.financial_agent,
            self.credit_risk_agent,
            self.decision_agent,
        ):
            if getattr(agent, "provider_manager", None) is None:
                agent.provider_manager = self.provider_manager

        self._graph_builder = self._build_graph()

    @property
    def documents_dir(self) -> str:
        """Resolve configured documents root directory cleanly across tests and deployments."""
        if self._documents_dir_override:
            return self._documents_dir_override
        if (
            self._explicit_settings is not None
            and self._explicit_settings.documents_base_dir != "data/documents"
        ):
            return self._explicit_settings.documents_base_dir
        return get_settings().documents_base_dir

    @documents_dir.setter
    def documents_dir(self, value: Optional[str]) -> None:
        self._documents_dir_override = value

    @property
    def shared_provider_manager(self) -> ProviderManager:
        """Expose the single shared ProviderManager injected across all agents."""
        return self.provider_manager

    @contextmanager
    def _checkpointer_scope(self) -> Iterator[SqliteSaver]:
        conn = open_sqlite_connection(self.checkpoint_db_path)
        try:
            cp = SqliteSaver(conn, serde=build_checkpoint_serializer())
            cp.setup()
            yield cp
        finally:
            conn.close()

    @contextmanager
    def _advancing_checkpoint(self, thread_id: str) -> Iterator[SqliteSaver]:
        with ExitStack() as scopes:
            try:
                scopes.enter_context(
                    lock_workflow_progress(self.checkpoint_db_path, thread_id)
                )
            except WorkflowThreadConflictError as exc:
                raise WorkflowConflictError(str(exc)) from exc
            yield scopes.enter_context(self._checkpointer_scope())

    @staticmethod
    def _pending_review_resume(checkpointer: SqliteSaver, snapshot) -> Optional[dict]:
        if not snapshot.interrupts:
            return None
        checkpoint = checkpointer.get_tuple(snapshot.config)
        if checkpoint is None:
            return None
        for _, channel, payload in checkpoint.pending_writes or ():
            if channel != "__resume__":
                continue
            if (
                isinstance(payload, dict)
                and payload.get("_trusted_server_auth") is True
                and payload.get("_prepared_review_identity")
            ):
                return payload
            raise WorkflowConflictError(
                "This interrupted operation lacks durable authorization. Authorized inspection is required."
            )
        return None

    def _load_applicant_from_dataset(self, application_id: str) -> Optional[Applicant]:
        if not os.path.exists(self.applicants_data_path):
            return None
        try:
            with open(self.applicants_data_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return None
        records = (
            raw
            if isinstance(raw, list)
            else list(raw.values()) if isinstance(raw, dict) else []
        )
        for item in records:
            if isinstance(item, dict) and item.get("applicant_id") == application_id:
                try:
                    return Applicant.model_validate(item)
                except ValidationError:
                    return None
        return None

    def _already_executed_in_run(
        self, *, run_id: str, thread_id: str, node_name: str, agent_id: str
    ) -> bool:
        """Check durable audit records to prevent accidental duplicate execution after crash recovery."""
        rows = get_agent_execution_audit_history(
            run_id=run_id, thread_id=thread_id, db_path=self.state_db_path
        )
        return any(
            r.get("agent_id") == agent_id
            and r.get("node_name") == node_name
            and r.get("status")
            in (
                AgentLifecycleStatus.COMPLETED.value,
                AgentLifecycleStatus.PARTIAL.value,
                AgentLifecycleStatus.REQUIRES_REVIEW.value,
            )
            for r in rows
        )

    def _audit_node_execution(
        self,
        *,
        case_state: LoanCaseState,
        run_id: str,
        thread_id: str,
        node_name: str,
        agent_id: str,
        attempt_number: int,
        meta: Optional[AgentExecutionMetadata],
        status: AgentLifecycleStatus,
        routing_decision: Optional[str] = None,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
        idempotent: bool = False,
        operation_id: Optional[str] = None,
    ) -> None:
        exec_id = meta.execution_id if meta else f"EXE-{uuid.uuid4().hex[:12]}"
        cost_basis = "UNAVAILABLE"
        if meta and (meta.input_tokens is not None or meta.output_tokens is not None):
            cost_basis = "PROVIDER_REPORTED_TOKENS"
        elif meta and meta.estimated_cost_usd is not None:
            cost_basis = "WORST_CASE_ESTIMATE"
        advisory = meta.advisory_call if meta else None
        if advisory and advisory.cost_basis:
            cost_basis = advisory.cost_basis
        plan = case_state.workflow.provider_routing
        route = plan.specialists.get(agent_id) if plan else None
        provider_audit = None
        if advisory or route or (plan and node_name == "initialize_case"):
            provider_audit = WorkflowProviderAudit(
                profile=plan.profile if plan else None,
                plan=plan if node_name == "initialize_case" else None,
                route=route,
                advisory=advisory,
            )

        identity = (
            {
                "audit_id": str(
                    uuid.uuid5(
                        uuid.NAMESPACE_OID,
                        json.dumps(
                            [
                                thread_id,
                                run_id,
                                node_name,
                                agent_id,
                                attempt_number,
                                operation_id,
                            ]
                        ),
                    )
                )
            }
            if idempotent
            else {}
        )
        save_agent_execution_audit(
            AgentExecutionAuditRecord(
                **identity,
                execution_id=exec_id,
                case_id=case_state.identity.case_id,
                application_id=case_state.identity.application_id,
                run_id=run_id,
                thread_id=thread_id,
                node_name=node_name,
                agent_id=agent_id,
                attempt_number=attempt_number,
                status=status.value,
                provider=meta.provider if meta else None,
                model=meta.model if meta else None,
                fallback_used=bool(meta.fallback_used) if meta else False,
                input_tokens=meta.input_tokens if meta else None,
                output_tokens=meta.output_tokens if meta else None,
                total_tokens=meta.total_tokens if meta else None,
                estimated_cost_usd=meta.estimated_cost_usd if meta else None,
                cost_basis=cost_basis,
                duration_ms=meta.duration_ms if meta else None,
                routing_decision=routing_decision,
                provider_audit=provider_audit,
                error_code=(meta.error_code if meta else None) or error_code,
                error_message=(meta.error_message if meta else None) or error_message,
                started_at=meta.started_at if meta else None,
                completed_at=meta.completed_at if meta else None,
            ),
            db_path=self.state_db_path,
            idempotent=idempotent,
        )

    def _persist_snapshot_safe(
        self,
        case_state: LoanCaseState,
        *,
        run_id: str,
        thread_id: str,
        current_node: str,
        interrupt_reason: Optional[str] = None,
        initiated_by_user_id: Optional[str] = None,
        initiated_by_username: Optional[str] = None,
        initiated_by_role: Optional[str] = None,
        connection: Optional[sqlite3.Connection] = None,
    ) -> None:
        if connection is None and pending_document_reconciliation(
            application_id=case_state.identity.application_id,
            db_path=self.state_db_path,
        ):
            return

        if self.settings.workflow_persist_snapshots:
            rec = case_state.to_snapshot_record()
            rec.thread_id = thread_id
            rec.run_id = run_id
            save_case_state_snapshot(
                rec, db_path=self.state_db_path, connection=connection
            )

        upsert_workflow_thread(
            thread_id=thread_id,
            case_id=case_state.identity.case_id,
            application_id=case_state.identity.application_id,
            latest_run_id=run_id,
            workflow_status=case_state.workflow.workflow_status.value,
            human_review_status=case_state.workflow.human_review_status.value,
            current_node=current_node,
            interrupt_reason=interrupt_reason,
            checkpoint_db_path=self.checkpoint_db_path,
            initiated_by_user_id=initiated_by_user_id,
            initiated_by_username=initiated_by_username,
            initiated_by_role=initiated_by_role,
            db_path=self.state_db_path,
            connection=connection,
        )

    # ------------------------------------------------------------------
    # Graph Nodes
    # ------------------------------------------------------------------

    def _node_initialize_case(self, state: UnderwritingGraphState) -> Dict[str, Any]:
        started_at = datetime.now(timezone.utc)
        start_perf = time.perf_counter()
        case_state = graph_state_to_loan_case_state(state)
        app_id = case_state.identity.application_id
        run_id = state.get("run_id") or f"RUN-{uuid.uuid4().hex[:12]}"
        thread_id = state.get("thread_id") or f"thread:{app_id}"

        applicant = case_state.applicant_profile
        errors = list(case_state.workflow.errors)
        if applicant is None:
            applicant = self._load_applicant_from_dataset(app_id)
            if applicant is None:
                msg = f"Applicant profile not found for application '{app_id}'."
                if msg not in errors:
                    errors.append(msg)

        provider_routing = self.provider_manager.workflow_routing()
        uniform_routes = set(provider_routing.specialists.values())
        uniform_route = next(iter(uniform_routes)) if len(uniform_routes) == 1 else None
        active_provider = uniform_route.provider if uniform_route else None
        active_model = uniform_route.model if uniform_route else None
        duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
        completed_at = datetime.now(timezone.utc)

        orch_meta = AgentExecutionMetadata(
            agent_id=AgentIdentifier.ORCHESTRATOR,
            status=(
                AgentLifecycleStatus.COMPLETED
                if applicant is not None
                else AgentLifecycleStatus.PARTIAL
            ),
            attempt_number=1,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            provider=active_provider,
            model=active_model,
        )
        wf_delta = WorkflowMetadataState(
            workflow_status=CaseWorkflowStatus.EVALUATING,
            state_version=case_state.workflow.state_version + 1,
            agent_execution_statuses={AgentIdentifier.ORCHESTRATOR.value: orch_meta},
            execution_history=[orch_meta],
            errors=errors,
            provider=active_provider,
            model=active_model,
            provider_routing=provider_routing,
            started_at=case_state.workflow.started_at,
            updated_at=completed_at,
        )

        # Record durable workflow start & thread metadata
        hydrated = case_state.model_copy(
            update={"applicant_profile": applicant, "workflow": wf_delta}
        )
        self._audit_node_execution(
            case_state=hydrated,
            run_id=run_id,
            thread_id=thread_id,
            node_name="initialize_case",
            agent_id=AgentIdentifier.ORCHESTRATOR.value,
            attempt_number=1,
            meta=orch_meta,
            status=orch_meta.status,
            routing_decision="workflow_started",
        )
        self._persist_snapshot_safe(
            hydrated,
            run_id=run_id,
            thread_id=thread_id,
            current_node="initialize_case",
            initiated_by_user_id=state.get("initiated_by_user_id"),
            initiated_by_username=state.get("initiated_by_username"),
            initiated_by_role=state.get("initiated_by_role"),
        )

        return {
            "applicant_profile": applicant,
            "workflow": wf_delta,
            "run_id": run_id,
            "thread_id": thread_id,
            "routing_decisions": ["initialize_case->document_intake"],
        }

    def _node_document_intake(self, state: UnderwritingGraphState) -> Dict[str, Any]:
        case_state = graph_state_to_loan_case_state(state)
        app_id = case_state.identity.application_id
        run_id = state["run_id"]
        thread_id = state["thread_id"]
        started_at = datetime.now(timezone.utc)
        start_perf = time.perf_counter()

        # Respect pre-populated document state when caller explicitly provided it
        if (
            state.get("use_existing_documents")
            and (
                case_state.documents.document_references
                or case_state.documents.documents_missing
            )
            and not state.get("package_dir")
        ):
            duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
            meta = AgentExecutionMetadata(
                agent_id=AgentIdentifier.EXTRACTION_EVALUATION,
                status=case_state.documents.status,
                attempt_number=1,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=duration_ms,
            )
            self._audit_node_execution(
                case_state=case_state,
                run_id=run_id,
                thread_id=thread_id,
                node_name="document_intake",
                agent_id="document_intake",
                attempt_number=1,
                meta=meta,
                status=AgentLifecycleStatus.COMPLETED,
                routing_decision="prehydrated_documents_preserved",
            )
            return {
                "documents": case_state.documents,
                "routing_decisions": [
                    "document_intake:prehydrated->extraction_evaluation"
                ],
            }

        doc_dir = str(self._dossier_path(app_id, state.get("package_dir")))
        try:
            with verified_dossier(Path(doc_dir), app_id, self.state_db_path) as (
                snapshot,
                existing_manifest,
            ):
                raw_pkg = bind_snapshot_provenance(
                    self.document_agent.process_package(
                        applicant_id=app_id, package_dir=snapshot
                    ),
                    snapshot,
                    doc_dir,
                )
            origin_by_filename = {
                str(r.get("filename")): str(r.get("origin_type") or "ORIGINAL")
                for r in existing_manifest
                if r.get("filename")
            }
            pkg = validate_document_output(raw_pkg, app_id)
            doc_state = DocumentProcessingState.from_document_package_result(pkg)
            if origin_by_filename:
                updated_refs = [
                    r.model_copy(
                        update={
                            "origin_type": origin_by_filename.get(
                                str(r.filename or r.document_id),
                                r.origin_type or "ORIGINAL",
                            )
                        }
                    )
                    for r in doc_state.document_references
                ]
                doc_state = doc_state.model_copy(
                    update={"document_references": updated_refs}
                )
            intake_status = (
                AgentLifecycleStatus.FAILED
                if pkg.processing_status == "failed"
                else doc_state.status
            )
            err_msg = (
                "; ".join(
                    sanitize_processing_error(e, known_paths=[doc_dir])
                    for e in pkg.processing_errors
                )
                if pkg.processing_errors
                else None
            )
        except DossierIntegrityError:
            self._fail_document_start(thread_id, case_state)
            raise
        except Exception as exc:
            existing_manifest = []
            err_msg = scrub_sensitive_text(
                sanitize_processing_error(exc, known_paths=[doc_dir])
            )
            pkg = DocumentPackageResult(
                applicant_id=app_id,
                package_dir=doc_dir,
                documents_found=[],
                documents_missing=[],
                is_complete=False,
                processing_status="failed",
                processing_errors=[err_msg],
            )
            doc_state = DocumentProcessingState.from_document_package_result(pkg)
            intake_status = AgentLifecycleStatus.FAILED

        duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
        completed_at = datetime.now(timezone.utc)
        classified_names = {
            os.path.basename(str(cd.file_path or cd.document_id))
            for cd in pkg.documents_found
        }
        dup_docs_intake = [
            {
                "filename": str(d.get("duplicate_file") or ""),
                "duplicate_of": str(d.get("original_file") or "existing document"),
                "sha256": d.get("sha256"),
            }
            for d in (pkg.duplicate_documents or [])
            if isinstance(d, dict) and d.get("duplicate_file")
        ]
        dup_names = {d["filename"] for d in dup_docs_intake}
        failed_docs_intake: List[Dict[str, Any]] = []
        if os.path.isdir(doc_dir) and pkg.processing_errors:
            for fname in sorted(os.listdir(doc_dir)):
                if (
                    fname.lower().endswith(".pdf")
                    and fname not in classified_names
                    and fname not in dup_names
                ):
                    matched_err = next(
                        (e for e in pkg.processing_errors if fname in e),
                        None,
                    )
                    if matched_err:
                        failed_docs_intake.append(
                            {
                                "filename": fname,
                                "error": sanitize_processing_error(
                                    matched_err, filename=fname, known_paths=[doc_dir]
                                ),
                            }
                        )
        self._sync_manifest_for_package(
            application_id=app_id,
            package_dir=doc_dir,
            pkg=pkg,
            doc_state=doc_state,
            run_id=run_id,
            thread_id=thread_id,
            incorporated_at=completed_at.isoformat(),
            failed_documents=failed_docs_intake,
            duplicate_documents=dup_docs_intake,
        )
        wf_status = (
            CaseWorkflowStatus.PARTIAL_COMPLETE
            if doc_state.documents_missing
            or intake_status == AgentLifecycleStatus.FAILED
            else CaseWorkflowStatus.INTAKE_COMPLETE
        )
        intake_meta = AgentExecutionMetadata(
            agent_id=AgentIdentifier.ORCHESTRATOR,
            status=intake_status,
            attempt_number=1,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            error_code=(
                "INTAKE_FAILED"
                if intake_status == AgentLifecycleStatus.FAILED
                else None
            ),
            error_message=err_msg,
        )
        wf_delta = WorkflowMetadataState(
            workflow_status=wf_status,
            state_version=case_state.workflow.state_version + 1,
            errors=(
                [err_msg]
                if err_msg and intake_status == AgentLifecycleStatus.FAILED
                else []
            ),
            started_at=case_state.workflow.started_at,
            updated_at=completed_at,
        )
        self._audit_node_execution(
            case_state=case_state,
            run_id=run_id,
            thread_id=thread_id,
            node_name="document_intake",
            agent_id="document_intake",
            attempt_number=1,
            meta=intake_meta,
            status=intake_status,
            routing_decision=f"documents_missing={len(doc_state.documents_missing)}",
            error_code=intake_meta.error_code,
            error_message=err_msg,
        )
        return {
            "documents": doc_state,
            "workflow": wf_delta,
            "routing_decisions": [
                f"document_intake:{intake_status.value}->extraction_evaluation"
            ],
        }

    def _sync_manifest_for_package(
        self,
        *,
        application_id: str,
        package_dir: str,
        pkg: DocumentPackageResult,
        doc_state: DocumentProcessingState,
        run_id: str,
        thread_id: str,
        incorporated_at: str,
        failed_documents: Optional[Sequence[Dict[str, Any]]] = None,
        duplicate_documents: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> None:
        """Keep application_documents manifest synchronized with processed/failed/duplicate files."""
        try:
            existing_rows = list_application_documents(
                application_id, db_path=self.state_db_path
            )
            by_name = {
                str(r.get("filename")): r for r in existing_rows if r.get("filename")
            }
            ref_by_name = {
                str(r.filename or r.document_id): r
                for r in doc_state.document_references
            }
            classified_by_name = {
                os.path.basename(str(cd.file_path or cd.document_id)): cd
                for cd in pkg.documents_found
            }
            failed_map = {
                str(item.get("filename")): sanitize_processing_error(
                    item.get("error") or "Extraction failed",
                    filename=str(item.get("filename")),
                    known_paths=[package_dir],
                )
                for item in (failed_documents or [])
                if item.get("filename")
            }
            dup_map = {
                str(item.get("filename")): item
                for item in (duplicate_documents or [])
                if item.get("filename")
            }

            candidate_names = (
                set(ref_by_name.keys())
                | set(classified_by_name.keys())
                | set(failed_map.keys())
                | set(dup_map.keys())
            )

            updates: List[Dict[str, Any]] = []
            for fname in sorted(candidate_names & by_name.keys()):
                ref = ref_by_name.get(fname)
                cd = classified_by_name.get(fname)

                if fname in dup_map:
                    dup_info = dup_map[fname]
                    orig_ref_name = str(
                        dup_info.get("duplicate_of") or "existing document"
                    )
                    updates.append(
                        {
                            "filename": fname,
                            "processing_status": "DUPLICATE_SKIPPED",
                            "processing_error": f"Duplicate binary content matching '{orig_ref_name}'.",
                            "document_type": (
                                str(cd.document_type) if cd is not None else "duplicate"
                            ),
                            "classification_status": (
                                cd.classification_status
                                if cd is not None
                                else "SKIPPED"
                            ),
                            "incorporated_at": incorporated_at,
                        }
                    )
                elif fname in failed_map:
                    updates.append(
                        {
                            "filename": fname,
                            "processing_status": "FAILED",
                            "processing_error": failed_map[fname],
                            "document_type": (
                                str(cd.document_type) if cd is not None else None
                            ),
                            "classification_status": (
                                cd.classification_status if cd is not None else "FAILED"
                            ),
                            "incorporated_at": incorporated_at,
                        }
                    )
                elif ref is not None or cd is not None:
                    updates.append(
                        {
                            "filename": fname,
                            "processing_status": "PROCESSED",
                            "processing_error": None,
                            "document_type": (
                                str(cd.document_type)
                                if cd is not None
                                else (str(ref.document_type) if ref else None)
                            ),
                            "classification_status": (
                                cd.classification_status
                                if cd is not None
                                else (
                                    ref.classification_status if ref else "CLASSIFIED"
                                )
                            ),
                            "classification_confidence": (
                                cd.classification_confidence
                                if cd is not None
                                else (ref.classification_confidence if ref else None)
                            ),
                            "incorporated_at": incorporated_at,
                        }
                    )

            if updates:
                mark_application_documents_processed(
                    application_id,
                    updates,
                    run_id=run_id,
                    thread_id=thread_id,
                    db_path=self.state_db_path,
                )
        except Exception as exc:
            logger.warning(
                "Manifest sync skipped/partial for '%s': %s", application_id, exc
            )

    def _detect_unincorporated_documents(
        self,
        *,
        case_state: LoanCaseState,
    ) -> Dict[str, Any]:
        """Use committed, unincorporated manifest records to schedule reprocessing."""
        app_id = case_state.identity.application_id
        rows = get_unincorporated_application_documents(
            app_id, db_path=self.state_db_path
        )
        return {"has_unincorporated": bool(rows)}

    def _dossier_path(self, application_id: str, package_dir: Optional[str]) -> Path:
        expected = dossier_directory(self.documents_dir, application_id)
        if package_dir is not None and Path(os.path.abspath(package_dir)) != expected:
            raise DossierIntegrityError(
                "The dossier location does not belong to this application."
            )
        return expected

    @staticmethod
    def _verify_checkpoint_references(
        case_state: LoanCaseState, manifest: list[dict]
    ) -> None:
        by_name = {row["filename"]: row["sha256"] for row in manifest}
        for reference in case_state.documents.document_references:
            if (
                not reference.filename
                or by_name.get(reference.filename) != reference.content_sha256
            ):
                raise DossierIntegrityError(
                    "A checkpoint references evidence that is not in the committed dossier. "
                    "Reconcile historical evidence before continuing."
                )

    def _verify_persisted_dossier(
        self,
        case_state: LoanCaseState,
        graph_state: dict,
        *,
        reconciliation_id: Optional[str] = None,
    ) -> None:
        app_id = case_state.identity.application_id
        directory = self._dossier_path(app_id, graph_state.get("package_dir"))
        with verified_dossier(
            directory, app_id, self.state_db_path, reconciliation_id=reconciliation_id
        ) as (_, manifest):
            if reconciliation_id is None:
                for row in manifest:
                    fields = set(row.get("superseded_fields") or ())
                    if not fields:
                        continue
                    recorded = {
                        field
                        for resolution in case_state.verification.resolved_conflicts
                        if resolution.get("superseded_sha256") == row["sha256"]
                        and resolution.get("superseded_filename") == row["filename"]
                        and resolution.get("corrective_filename")
                        == row["superseded_by_filename"]
                        and resolution.get("reviewer_user_id")
                        for field in resolution.get("reconciled_fields", ())
                    }
                    if not fields.issubset(recorded):
                        raise WorkflowConflictError(
                            "Document supersession does not match the checkpoint. Authorized inspection is required."
                        )
            # A trusted Python caller can supply typed prehydrated input without a persisted
            # PDF package. Public API requests do not accept typed initial state.
            if not graph_state.get("use_existing_documents") or graph_state.get(
                "package_dir"
            ):
                self._verify_checkpoint_references(case_state, manifest)

    def _fail_document_start(self, thread_id: str, case_state: LoanCaseState) -> None:
        """Expose a failed intake without leaving an active thread on a new start."""
        thread = get_workflow_thread(thread_id, db_path=self.state_db_path)
        if thread and str(thread["workflow_status"]).lower() == "evaluating":
            upsert_workflow_thread(
                thread_id=thread_id,
                case_id=case_state.identity.case_id,
                application_id=case_state.identity.application_id,
                latest_run_id=str(thread["latest_run_id"]),
                workflow_status="failed",
                human_review_status=str(thread["human_review_status"]),
                db_path=self.state_db_path,
            )

    def _node_supplementary_intake(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        """Incrementally ingest, OCR/extract, and register newly uploaded supplementary evidence."""
        case_state = graph_state_to_loan_case_state(state)
        app_id = case_state.identity.application_id
        run_id = state["run_id"]
        thread_id = state["thread_id"]
        started_at = datetime.now(timezone.utc)
        start_perf = time.perf_counter()

        doc_dir = str(self._dossier_path(app_id, state.get("package_dir")))
        with verified_dossier(Path(doc_dir), app_id, self.state_db_path) as (
            snapshot,
            manifest_rows,
        ):
            origin_by_filename = {
                row["filename"]: row["origin_type"] for row in manifest_rows
            }
            manifest_by_name = {row["filename"]: row for row in manifest_rows}
            superseded_rules = {
                row["filename"]: {
                    "sha256": row["sha256"],
                    "fields": row["superseded_fields"],
                    "superseded_by": row["superseded_by_filename"],
                }
                for row in manifest_rows
                if row.get("superseded_fields")
            }
            self._verify_checkpoint_references(case_state, manifest_rows)
            raw_pkg, telemetry = self.document_agent.process_supplementary_package(
                applicant_id=app_id,
                package_dir=snapshot,
                existing_doc_state=case_state.documents,
                origin_by_filename=origin_by_filename,
                superseded_rules=superseded_rules or None,
            )
            raw_pkg = bind_snapshot_provenance(raw_pkg, snapshot, doc_dir)
        pkg = validate_document_output(raw_pkg, app_id)
        new_doc_state = DocumentProcessingState.from_document_package_result(pkg)
        synced_refs = []
        for r in new_doc_state.document_references:
            r_name = str(r.filename or r.document_id)
            m_row = manifest_by_name.get(r_name) or {}
            s_fields = list(m_row.get("superseded_fields") or [])
            s_sha = str(m_row.get("sha256") or "")
            use_sup = bool(s_fields) and (
                not s_sha or not r.content_sha256 or s_sha == r.content_sha256
            )
            synced_refs.append(
                r.model_copy(
                    update={
                        "origin_type": origin_by_filename.get(
                            r_name,
                            r.origin_type or "ORIGINAL",
                        ),
                        "superseded_by_filename": (
                            m_row.get("superseded_by_filename") if use_sup else None
                        ),
                        "superseded_fields": s_fields if use_sup else [],
                        "superseded_at": (
                            m_row.get("superseded_at") if use_sup else None
                        ),
                    }
                )
            )
        hist_resolved = list(telemetry.get("historical_resolved_conflicts") or [])
        ext_val_updated = dict(new_doc_state.extraction_validation_results or {})
        if hist_resolved:
            ext_val_updated["historical_resolved_conflicts"] = hist_resolved
        new_doc_state = new_doc_state.model_copy(
            update={
                "document_references": synced_refs,
                "extraction_validation_results": ext_val_updated,
            }
        )

        reprocess_at = datetime.now(timezone.utc)
        reprocess_iso = reprocess_at.isoformat()
        duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)

        newly_processed = list(telemetry.get("newly_processed_files") or [])
        manifest_updates = list(telemetry.get("manifest_updates") or [])
        failed_docs: List[Dict[str, Any]] = [
            {
                "filename": str(u.get("filename")),
                "error": sanitize_processing_error(
                    u.get("processing_error") or "Extraction failed",
                    filename=str(u.get("filename")),
                    known_paths=[doc_dir],
                ),
            }
            for u in manifest_updates
            if str(u.get("processing_status") or "").upper() == "FAILED"
            and u.get("filename")
        ]
        if not failed_docs and telemetry.get("failed_files"):
            err_summary = (
                "; ".join(
                    sanitize_processing_error(e, known_paths=[doc_dir])
                    for e in pkg.processing_errors
                )
                or "Extraction failed"
            )
            failed_docs = [
                {"filename": str(fn), "error": err_summary}
                for fn in telemetry.get("failed_files", [])
            ]

        dup_docs_raw = list(pkg.duplicate_documents or [])
        duplicate_docs: List[Dict[str, Any]] = []
        seen_dups: set[str] = set()
        for item in dup_docs_raw:
            if isinstance(item, dict):
                df = str(item.get("duplicate_file") or item.get("filename") or "")
                if df and df not in seen_dups:
                    seen_dups.add(df)
                    duplicate_docs.append(
                        {
                            "filename": df,
                            "duplicate_of": str(
                                item.get("original_file")
                                or item.get("duplicate_of")
                                or "existing document"
                            ),
                            "sha256": item.get("sha256"),
                        }
                    )
        for u in manifest_updates:
            if str(u.get("processing_status") or "").upper() == "DUPLICATE_SKIPPED":
                df = str(u.get("filename") or "")
                if df and df not in seen_dups:
                    seen_dups.add(df)
                    duplicate_docs.append(
                        {
                            "filename": df,
                            "duplicate_of": str(
                                u.get("processing_error") or "existing document"
                            ),
                            "sha256": u.get("sha256"),
                        }
                    )
        pkg_changed = (
            bool(telemetry.get("package_changed"))
            or bool(newly_processed)
            or bool(failed_docs)
        )

        self._sync_manifest_for_package(
            application_id=app_id,
            package_dir=doc_dir,
            pkg=pkg,
            doc_state=new_doc_state,
            run_id=run_id,
            thread_id=thread_id,
            incorporated_at=reprocess_iso,
            failed_documents=failed_docs,
            duplicate_documents=duplicate_docs,
        )

        # Re-evaluate saved cases that used the former PDF reference checks.
        reference_refresh = has_legacy_reference_diagnostics(
            case_state.documents.extraction_validation_results or {}
        ) or any(
            finding.get("field_id") == "applicant_id"
            for finding in case_state.verification.discrepancies
        )
        affected: List[str] = []
        if pkg_changed or reference_refresh:
            affected.extend(
                ["extraction_evaluation", "verification", "fraud_investigation"]
            )
            financial_doc_types = {
                "BANK_STATEMENT",
                "SALARY_SLIP",
                "PAYSLIP",
                "TAX_RETURN",
                "ITR",
                "EMPLOYMENT_LETTER",
                "APPLICATION_FORM",
            }
            financial_field_names = {
                "monthly_income",
                "declared_monthly_income",
                "existing_emi",
                "declared_existing_emi",
                "bank_balance",
                "declared_bank_balance",
                "employment_type",
                "employment_years",
            }
            new_name_set = set(newly_processed)
            financial_doc_arrived = any(
                (
                    os.path.basename(str(cd.file_path or cd.document_id))
                    in new_name_set
                    and (
                        str(cd.document_type or "").upper() in financial_doc_types
                        or any(
                            k in financial_field_names
                            for k in cd.extracted_fields.keys()
                        )
                    )
                )
                for cd in pkg.documents_found
            )
            missing_changed = set(new_doc_state.documents_missing) != set(
                case_state.documents.documents_missing
            )
            prev_conflicts = (
                case_state.documents.extraction_validation_results or {}
            ).get("field_conflicts") or {}
            new_conflicts = (new_doc_state.extraction_validation_results or {}).get(
                "field_conflicts"
            ) or {}
            conflicts_changed = set(prev_conflicts.keys()) != set(new_conflicts.keys())
            if (
                reference_refresh
                or financial_doc_arrived
                or missing_changed
                or conflicts_changed
                or case_state.financial_analysis.status
                != AgentLifecycleStatus.COMPLETED
            ):
                affected.extend(["financial_analysis", "credit_risk"])
            affected.append("underwriting_decision")

        # Never auto-inherit prior human field verifications when new evidence arrived
        updated_ver = (
            case_state.verification.model_copy(update={"verified_fields": {}})
            if pkg_changed
            else case_state.verification
        )

        new_ev_entries: List[Dict[str, Any]] = []
        for fname in newly_processed:
            new_ev_entries.append(
                {
                    "application_id": app_id,
                    "thread_id": thread_id,
                    "run_id": run_id,
                    "filename": fname,
                    "origin_type": origin_by_filename.get(fname, "SUPPLEMENTARY"),
                    "processing_status": "PROCESSED",
                    "reprocessed_at": reprocess_iso,
                }
            )
        for item in failed_docs:
            new_ev_entries.append(
                {
                    "application_id": app_id,
                    "thread_id": thread_id,
                    "run_id": run_id,
                    "filename": item.get("filename"),
                    "origin_type": "SUPPLEMENTARY",
                    "processing_status": "FAILED",
                    "error": item.get("error"),
                    "reprocessed_at": reprocess_iso,
                }
            )
        for item in duplicate_docs:
            new_ev_entries.append(
                {
                    "application_id": app_id,
                    "thread_id": thread_id,
                    "run_id": run_id,
                    "filename": item.get("filename"),
                    "origin_type": "SUPPLEMENTARY",
                    "processing_status": "DUPLICATE_SKIPPED",
                    "duplicate_of": item.get("duplicate_of"),
                    "reprocessed_at": reprocess_iso,
                }
            )

        supp_meta = AgentExecutionMetadata(
            execution_id=f"EXE-{uuid.uuid5(uuid.NAMESPACE_OID, json.dumps([thread_id, run_id, 'supplementary_intake'])).hex}",
            agent_id=AgentIdentifier.ORCHESTRATOR,
            status=(
                AgentLifecycleStatus.FAILED
                if (failed_docs or pkg.processing_status == "failed")
                else AgentLifecycleStatus.COMPLETED
            ),
            attempt_number=1,
            started_at=started_at,
            completed_at=reprocess_at,
            duration_ms=duration_ms,
            error_code="EXTRACTION_FAILED" if failed_docs else None,
            error_message=(
                "; ".join(str(x.get("error") or "") for x in failed_docs)
                if failed_docs
                else None
            ),
        )
        wf_delta = WorkflowMetadataState(
            workflow_status=CaseWorkflowStatus.EVALUATING,
            state_version=case_state.workflow.state_version + 1,
            agent_execution_statuses={"supplementary_intake": supp_meta},
            execution_history=[supp_meta],
            human_review_status=case_state.workflow.human_review_status,
            additional_info_evidence=new_ev_entries,
            last_supplementary_reprocess_at=(
                reprocess_at
                if pkg_changed
                else case_state.workflow.last_supplementary_reprocess_at
            ),
            last_transition_reason="reprocessing_cycle:supplementary_intake",
            started_at=case_state.workflow.started_at,
            updated_at=reprocess_at,
        )

        # Explicit lifecycle audit events for supplementary document processing & extraction
        self._audit_node_execution(
            case_state=case_state.model_copy(
                update={"documents": new_doc_state, "workflow": wf_delta}
            ),
            run_id=run_id,
            thread_id=thread_id,
            node_name="supplementary_intake",
            agent_id="supplementary_document_processing",
            attempt_number=1,
            meta=supp_meta,
            status=supp_meta.status,
            routing_decision=f"supplementary_document_processing:new={len(newly_processed)},dup={len(duplicate_docs)},fail={len(failed_docs)}",
            idempotent=True,
            error_code=supp_meta.error_code,
            error_message=supp_meta.error_message,
        )
        ext_event_name = (
            "extraction_failed"
            if (failed_docs or pkg.processing_status == "failed")
            else "extraction_completed"
        )
        self._audit_node_execution(
            case_state=case_state.model_copy(
                update={"documents": new_doc_state, "workflow": wf_delta}
            ),
            run_id=run_id,
            thread_id=thread_id,
            node_name="supplementary_intake",
            agent_id=ext_event_name,
            attempt_number=1,
            meta=supp_meta,
            status=(
                AgentLifecycleStatus.FAILED
                if ext_event_name == "extraction_failed"
                else AgentLifecycleStatus.COMPLETED
            ),
            routing_decision=f"{ext_event_name}:affected={','.join(affected) or 'none'}",
            idempotent=True,
            error_code=supp_meta.error_code,
            error_message=supp_meta.error_message,
        )
        self._persist_snapshot_safe(
            case_state.model_copy(
                update={
                    "documents": new_doc_state,
                    "verification": updated_ver,
                    "workflow": wf_delta,
                }
            ),
            run_id=run_id,
            thread_id=thread_id,
            current_node="supplementary_intake",
            initiated_by_user_id=state.get("initiated_by_user_id"),
            initiated_by_username=state.get("initiated_by_username"),
            initiated_by_role=state.get("initiated_by_role"),
        )
        return {
            "documents": new_doc_state,
            "verification": updated_ver,
            "workflow": wf_delta,
            "reprocess_affected_agents": affected,
            "supplementary_reprocess_at": reprocess_iso,
            "supplementary_reprocess_requested": False,
            "routing_decisions": [
                f"supplementary_intake:new={len(newly_processed)},dup={len(duplicate_docs)},fail={len(failed_docs)}->extraction_evaluation"
            ],
        }

    def _preserve_unaffected_step(
        self,
        *,
        state: UnderwritingGraphState,
        node_name: str,
        agent_id: AgentIdentifier,
        section_attr: str,
    ) -> Optional[Dict[str, Any]]:
        """Skip redundant agent re-execution during selective supplementary reprocessing."""
        affected = state.get("reprocess_affected_agents")
        if affected is None or node_name in affected:
            return None
        case_state = graph_state_to_loan_case_state(state)
        cur_section = getattr(case_state, section_attr)
        sec_status = getattr(cur_section, "investigation_status", None) or getattr(
            cur_section, "status", None
        )
        if sec_status == AgentLifecycleStatus.PENDING:
            return None
        now = datetime.now(timezone.utc)
        pres_meta = AgentExecutionMetadata(
            agent_id=agent_id,
            status=(
                sec_status
                if isinstance(sec_status, AgentLifecycleStatus)
                else AgentLifecycleStatus.COMPLETED
            ),
            attempt_number=1,
            started_at=now,
            completed_at=now,
            duration_ms=0.0,
        )
        self._audit_node_execution(
            case_state=case_state,
            run_id=state["run_id"],
            thread_id=state["thread_id"],
            node_name=node_name,
            agent_id=agent_id.value,
            attempt_number=1,
            meta=pres_meta,
            status=pres_meta.status,
            routing_decision=f"{node_name}:selective_preserve:unaffected_by_new_evidence",
        )
        return {
            "routing_decisions": [
                f"{node_name}:selective_preserve:unaffected_by_new_evidence"
            ]
        }

    def _specialist_routing_context(
        self, case_state: LoanCaseState, agent: AgentIdentifier
    ) -> dict:
        workflow = case_state.workflow
        plan = workflow.provider_routing
        manager = self.provider_manager
        allow_fallback = False
        error = None
        if plan is None:
            # Older checkpoints have only the initial Orchestrator attribution.
            initial = workflow.agent_execution_statuses.get(
                AgentIdentifier.ORCHESTRATOR.value
            )
            provider = initial.provider if initial else None
            model = initial.model if initial else None
            if (
                provider == RETIRED_LLM_PROVIDER
                or workflow.provider == RETIRED_LLM_PROVIDER
            ):
                provider, model = RETIRED_LLM_PROVIDER, None
            route = SpecialistProviderRoute(provider=provider, model=model)
        else:
            route = plan.specialists.get(agent.value, SpecialistProviderRoute())
            if plan.profile == "mixed":
                error = next(
                    (
                        issue.value
                        for item in dict.fromkeys(plan.specialists.values())
                        if (issue := manager.routing_error(item, plan))
                    ),
                    None,
                )
            elif (
                route.provider == "gemini"
                and plan.gemini_credential_slot
                not in (None, manager.settings.gemini_credential_slot)
            ) or (
                route.provider == "groq"
                and plan.groq_reasoning_effort
                not in (None, manager.settings.groq_reasoning_effort)
            ):
                error = "ROUTING_UNAVAILABLE"
            if plan.fallback and plan.fallback == manager.configured_fallback_route():
                allow_fallback = manager.routing_error(plan.fallback, plan) is None
        if route.provider != RETIRED_LLM_PROVIDER and (
            not route.provider or not route.model
        ):
            error = "ROUTING_UNAVAILABLE"
        return {
            "routing_pinned": True,
            "provider": route.provider,
            "model": route.model,
            "allow_fallback": allow_fallback,
            "routing_error": error,
        }

    def _run_hybrid_agent_step(
        self,
        *,
        state: UnderwritingGraphState,
        node_name: str,
        agent: Any,
        section_attr: str,
        allow_duplicate_in_same_run: bool = False,
    ) -> Dict[str, Any]:
        case_state = graph_state_to_loan_case_state(state)
        agent_id: AgentIdentifier = agent.agent_id
        run_id = state["run_id"]
        thread_id = state["thread_id"]

        operation = pending_document_reconciliation(
            application_id=case_state.identity.application_id,
            db_path=self.state_db_path,
        )
        recovering = (
            operation is not None
            and operation["stage"] == "RECOVERING"
            and json.loads(operation["payload_json"])["recon_run_id"] == run_id
        )
        if (
            not recovering
            and not allow_duplicate_in_same_run
            and self._already_executed_in_run(
                run_id=run_id,
                thread_id=thread_id,
                node_name=node_name,
                agent_id=agent_id.value,
            )
        ):
            logger.info(
                "Skipping duplicate execution of '%s' (%s) already completed in run '%s'.",
                node_name,
                agent_id.value,
                run_id,
            )
            return {
                "routing_decisions": [f"{node_name}:recovered_cached_result"],
            }

        max_attempts = 1 + max(0, int(self.settings.workflow_max_retries))
        started_at = datetime.now(timezone.utc)
        start_perf = time.perf_counter()
        last_exc: Optional[Exception] = None
        attempt_used = 1

        for attempt in range(1, max_attempts + 1):
            attempt_used = attempt
            try:
                contract = agent.build_input_contract(case_state)
                contract.execution_context = dict(contract.execution_context or {})
                contract.execution_context["run_id"] = run_id
                contract.execution_context.update(
                    self._specialist_routing_context(case_state, agent_id)
                )
                if recovering:
                    contract.execution_context["routing_error"] = "ROUTING_UNAVAILABLE"
                output: AgentOutputContract = agent.run(contract)
                updated_state = agent.apply_to_state(case_state, output)

                duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
                completed_at = datetime.now(timezone.utc)
                meta = updated_state.workflow.agent_execution_statuses.get(
                    agent_id.value
                )
                if meta is not None:
                    meta.started_at = started_at
                    meta.completed_at = completed_at
                    meta.duration_ms = duration_ms
                    meta.attempt_number = attempt
                    if meta.fallback_used:
                        updated_state.workflow.fallback_events.append(
                            {
                                "agent_id": agent_id.value,
                                "provider": meta.provider,
                                "model": meta.model,
                                "execution_id": meta.execution_id,
                                "timestamp": completed_at.isoformat(),
                            }
                        )
                if attempt > 1:
                    updated_state.workflow.retries_by_agent[agent_id.value] = (
                        attempt - 1
                    )

                wf_delta = build_workflow_delta(
                    updated_state, agent_key=agent_id.value, status=output.status
                )
                self._audit_node_execution(
                    case_state=updated_state,
                    run_id=run_id,
                    thread_id=thread_id,
                    node_name=node_name,
                    agent_id=agent_id.value,
                    attempt_number=attempt,
                    meta=meta,
                    status=output.status,
                    routing_decision=f"{node_name}:{output.status.value}",
                )
                return {
                    section_attr: getattr(updated_state, section_attr),
                    "workflow": wf_delta,
                    "routing_decisions": [f"{node_name}:{output.status.value}"],
                }
            except Exception as exc:
                last_exc = exc
                if isinstance(exc, _NON_RETRYABLE_EXC) or attempt >= max_attempts:
                    break
                time.sleep(min(0.25, 0.05 * attempt))

        # Execution failed: NEVER mark completed; record authentic FAILED section + audit
        assert last_exc is not None
        safe_err = scrub_sensitive_text(str(last_exc))
        duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
        completed_at = datetime.now(timezone.utc)
        fail_meta = AgentExecutionMetadata(
            agent_id=agent_id,
            status=AgentLifecycleStatus.FAILED,
            attempt_number=attempt_used,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            error_code=type(last_exc).__name__,
            error_message=safe_err,
        )
        section_copy = getattr(case_state, section_attr).model_copy(deep=True)
        if hasattr(section_copy, "investigation_status"):
            section_copy.investigation_status = AgentLifecycleStatus.FAILED
            section_copy.unresolved_concerns = [
                *section_copy.unresolved_concerns,
                f"Fraud investigation failed ({type(last_exc).__name__}): {safe_err}",
            ]
        elif hasattr(section_copy, "status"):
            section_copy.status = AgentLifecycleStatus.FAILED
        if hasattr(section_copy, "unresolved_questions"):
            section_copy.unresolved_questions = [
                *section_copy.unresolved_questions,
                f"Agent failure ({type(last_exc).__name__}): {safe_err}",
            ]
        if hasattr(section_copy, "human_review_required"):
            section_copy.human_review_required = True
        if hasattr(section_copy, "final_loan_execution_authorized"):
            section_copy.final_loan_execution_authorized = False

        wf_delta = WorkflowMetadataState(
            workflow_status=CaseWorkflowStatus.PARTIAL_COMPLETE,
            state_version=case_state.workflow.state_version + 1,
            agent_execution_statuses={agent_id.value: fail_meta},
            execution_history=[fail_meta],
            errors=[f"{agent_id.value}: {safe_err}"],
            retries_by_agent=(
                {agent_id.value: attempt_used - 1} if attempt_used > 1 else {}
            ),
            started_at=case_state.workflow.started_at,
            updated_at=completed_at,
        )
        self._audit_node_execution(
            case_state=case_state,
            run_id=run_id,
            thread_id=thread_id,
            node_name=node_name,
            agent_id=agent_id.value,
            attempt_number=attempt_used,
            meta=fail_meta,
            status=AgentLifecycleStatus.FAILED,
            routing_decision=f"{node_name}:failed",
            error_code=type(last_exc).__name__,
            error_message=safe_err,
        )
        return {
            section_attr: section_copy,
            "workflow": wf_delta,
            "routing_decisions": [f"{node_name}:failed"],
        }

    def _node_extraction_evaluation(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        preserved = self._preserve_unaffected_step(
            state=state,
            node_name="extraction_evaluation",
            agent_id=AgentIdentifier.EXTRACTION_EVALUATION,
            section_attr="documents",
        )
        if preserved is not None:
            return preserved
        return self._run_hybrid_agent_step(
            state=state,
            node_name="extraction_evaluation",
            agent=self.extraction_agent,
            section_attr="documents",
        )

    def _route_after_extraction_eval(self, state: UnderwritingGraphState) -> List[str]:
        """Explicitly classify extraction state and fan out to independent parallel specialists."""
        docs = state["documents"]
        val_res = docs.extraction_validation_results or {}
        has_conflicts = bool(val_res.get("field_conflicts"))
        has_invalid = bool(
            val_res.get("invalid_fields") or val_res.get("ambiguous_fields")
        )
        missing_docs = bool(docs.documents_missing)

        route_tags: List[str] = []
        if missing_docs:
            route_tags.append("missing_mandatory_documents")
        if has_invalid or docs.status in (
            AgentLifecycleStatus.FAILED,
            AgentLifecycleStatus.PARTIAL,
            AgentLifecycleStatus.REQUIRES_REVIEW,
        ):
            route_tags.append("incomplete_or_invalid_extraction")
        if has_conflicts:
            route_tags.append("conflicting_fields")
        if not route_tags:
            route_tags.append("clean_extraction")

        logger.info(
            "Routing after extraction evaluation for '%s': %s -> parallel [verification, fraud_investigation, financial_analysis]",
            state["identity"].application_id,
            ",".join(route_tags),
        )
        return ["verification", "fraud_investigation", "financial_analysis"]

    def _node_verification(self, state: UnderwritingGraphState) -> Dict[str, Any]:
        preserved = self._preserve_unaffected_step(
            state=state,
            node_name="verification",
            agent_id=AgentIdentifier.VERIFICATION,
            section_attr="verification",
        )
        if preserved is not None:
            return preserved
        return self._run_hybrid_agent_step(
            state=state,
            node_name="verification",
            agent=self.verification_agent,
            section_attr="verification",
        )

    def _node_fraud_investigation(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        preserved = self._preserve_unaffected_step(
            state=state,
            node_name="fraud_investigation",
            agent_id=AgentIdentifier.FRAUD_INVESTIGATION,
            section_attr="fraud_investigation",
        )
        if preserved is not None:
            return preserved
        return self._run_hybrid_agent_step(
            state=state,
            node_name="fraud_investigation",
            agent=self.fraud_agent,
            section_attr="fraud_investigation",
        )

    def _node_financial_analysis(self, state: UnderwritingGraphState) -> Dict[str, Any]:
        preserved = self._preserve_unaffected_step(
            state=state,
            node_name="financial_analysis",
            agent_id=AgentIdentifier.FINANCIAL_ANALYSIS,
            section_attr="financial_analysis",
        )
        if preserved is not None:
            return preserved
        return self._run_hybrid_agent_step(
            state=state,
            node_name="financial_analysis",
            agent=self.financial_agent,
            section_attr="financial_analysis",
        )

    def _node_specialist_join(self, state: UnderwritingGraphState) -> Dict[str, Any]:
        """Join parallel specialist outputs, record condition flags, and persist checkpoint snapshot."""
        case_state = graph_state_to_loan_case_state(state)
        run_id = state["run_id"]
        thread_id = state["thread_id"]

        reasons: List[str] = []
        if case_state.documents.documents_missing:
            reasons.append("route_cond:missing_documents")
        val_res = case_state.documents.extraction_validation_results or {}
        if val_res.get("field_conflicts") or val_res.get("invalid_fields"):
            reasons.append("route_cond:extraction_conflicts_or_invalid")
        if case_state.verification.discrepancies:
            reasons.append("route_cond:verification_discrepancies")
        if case_state.fraud_investigation.anomaly_indicators:
            reasons.append(
                f"route_cond:fraud_indicators({case_state.fraud_investigation.severity.value})"
            )
        if case_state.financial_analysis.status != AgentLifecycleStatus.COMPLETED:
            reasons.append(
                f"route_cond:financial_{case_state.financial_analysis.status.value}"
            )
        if (
            case_state.verification.status == AgentLifecycleStatus.FAILED
            or case_state.fraud_investigation.investigation_status
            == AgentLifecycleStatus.FAILED
            or case_state.financial_analysis.status == AgentLifecycleStatus.FAILED
        ):
            reasons.append("route_cond:specialist_failure_detected")

        self._persist_snapshot_safe(
            case_state,
            run_id=run_id,
            thread_id=thread_id,
            current_node="specialist_join",
            initiated_by_user_id=state.get("initiated_by_user_id"),
            initiated_by_username=state.get("initiated_by_username"),
            initiated_by_role=state.get("initiated_by_role"),
        )
        join_update: Dict[str, Any] = {
            "routing_decisions": [
                f"specialist_join->credit_risk[{','.join(reasons) or 'nominal'}]"
            ],
        }
        affected = state.get("reprocess_affected_agents")
        if affected is not None:
            updated_affected = list(affected)
            if (
                bool(case_state.verification.discrepancies)
                or case_state.fraud_investigation.severity.value in ("MEDIUM", "HIGH")
                or case_state.credit_risk.status != AgentLifecycleStatus.COMPLETED
            ) and "credit_risk" not in updated_affected:
                updated_affected.append("credit_risk")
            if updated_affected != affected:
                join_update["reprocess_affected_agents"] = updated_affected
        return join_update

    def _node_credit_risk(self, state: UnderwritingGraphState) -> Dict[str, Any]:
        preserved = self._preserve_unaffected_step(
            state=state,
            node_name="credit_risk",
            agent_id=AgentIdentifier.CREDIT_RISK,
            section_attr="credit_risk",
        )
        if preserved is not None:
            return preserved
        return self._run_hybrid_agent_step(
            state=state,
            node_name="credit_risk",
            agent=self.credit_risk_agent,
            section_attr="credit_risk",
        )

    def _node_underwriting_decision(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        preserved = self._preserve_unaffected_step(
            state=state,
            node_name="underwriting_decision",
            agent_id=self.decision_agent.agent_id,
            section_attr="decision_reasoning",
        )
        if preserved is not None:
            return preserved
        return self._run_hybrid_agent_step(
            state=state,
            node_name="underwriting_decision",
            agent=self.decision_agent,
            section_attr="decision_reasoning",
            allow_duplicate_in_same_run=(
                bool(state.get("last_review_action"))
                or state.get("reprocess_affected_agents") is not None
            ),
        )

    def _route_after_decision(self, state: UnderwritingGraphState) -> str:
        """Route explicitly to human review interrupt or workflow finalization."""
        last_action = state.get("last_review_action")
        if last_action in (
            HumanReviewAction.APPROVE.value,
            HumanReviewAction.REJECT.value,
        ):
            return "finalize_workflow"

        if not state.get("interrupt_on_review", True):
            return "finalize_workflow"

        return "human_review_interrupt"

    @staticmethod
    def _waiting_workflow_status(case_state: LoanCaseState) -> CaseWorkflowStatus:
        """Return paused interrupt workflow status distinguishing escalation waits."""
        rev_st = case_state.workflow.human_review_status
        if rev_st in (
            ReviewStatus.ADDITIONAL_INFO_REQUESTED,
            ReviewStatus.INVESTIGATION_REQUIRED,
        ):
            return CaseWorkflowStatus.ESCALATED
        if (
            case_state.workflow.workflow_status
            == CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION
        ):
            return CaseWorkflowStatus.ESCALATED
        return CaseWorkflowStatus.AWAITING_HUMAN_REVIEW

    @staticmethod
    def _latest_escalation_context(
        case_state: LoanCaseState,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Extract latest non-empty additional-info request and investigation instructions."""
        add_req: Optional[str] = None
        inv_instr: Optional[str] = None
        if (
            case_state.workflow.human_review_status
            == ReviewStatus.ADDITIONAL_INFO_REQUESTED
        ):
            for ev in reversed(case_state.workflow.human_review_events):
                if ev.additional_info_request:
                    add_req = ev.additional_info_request
                    break
        if (
            case_state.workflow.human_review_status
            == ReviewStatus.INVESTIGATION_REQUIRED
        ):
            for ev in reversed(case_state.workflow.human_review_events):
                if ev.investigation_instructions:
                    inv_instr = ev.investigation_instructions
                    break
        return add_req, inv_instr

    def _node_human_review_interrupt(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        """Persist review checkpoint, pause via LangGraph interrupt(), and validate authorized resume."""
        case_state = graph_state_to_loan_case_state(state)
        run_id = state["run_id"]
        thread_id = state["thread_id"]
        app_id = case_state.identity.application_id

        dec = case_state.decision_reasoning
        ai_rec_cond = next(
            (
                c.split("=", 1)[1]
                for c in dec.conditions
                if c.startswith("AI_RECOMMENDATION=")
            ),
            dec.recommendation.value if dec.recommendation else "MANUAL_REVIEW",
        )
        waiting_wf_status = self._waiting_workflow_status(case_state)
        latest_add_req, latest_inv_instr = self._latest_escalation_context(case_state)
        cur_rev_status = case_state.workflow.human_review_status
        esc_substatus = (
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION.value
            if cur_rev_status == ReviewStatus.ADDITIONAL_INFO_REQUESTED
            else (
                "investigation_required"
                if cur_rev_status == ReviewStatus.INVESTIGATION_REQUIRED
                else None
            )
        )
        interrupt_payload = {
            "application_id": app_id,
            "case_id": case_state.identity.case_id,
            "thread_id": thread_id,
            "run_id": run_id,
            "workflow_status": waiting_wf_status.value,
            "human_review_status": cur_rev_status.value,
            "escalation_substatus": esc_substatus,
            "ai_recommendation": ai_rec_cond,
            "core_decision": dec.recommendation.value if dec.recommendation else None,
            "human_review_required": True,
            "final_loan_execution_authorized": False,
            "proof_of_fraud_claimed": False,
            "additional_info_request": latest_add_req,
            "investigation_instructions": latest_inv_instr,
            "outstanding_review_requirements": list(
                dec.outstanding_review_requirements
            ),
            "discrepancies": list(case_state.verification.discrepancies),
            "fraud_concerns": list(case_state.fraud_investigation.unresolved_concerns),
            "missing_documents": list(case_state.documents.documents_missing),
        }

        awaiting_wf = case_state.workflow.model_copy(
            update={
                "workflow_status": waiting_wf_status,
                "human_review_required": True,
                "last_transition_reason": esc_substatus or waiting_wf_status.value,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        # During resume() or recover(), never overwrite an active in-flight lock.
        existing_thread = get_workflow_thread(thread_id, db_path=self.state_db_path)
        if not existing_thread or existing_thread.get("workflow_status") not in (
            "resuming",
            "recovering",
        ):
            interrupt_reason = (
                latest_add_req
                or latest_inv_instr
                or "; ".join(dec.outstanding_review_requirements[:3])
                or "Human underwriter review required"
            )
            self._persist_snapshot_safe(
                case_state.model_copy(update={"workflow": awaiting_wf}),
                run_id=run_id,
                thread_id=thread_id,
                current_node="human_review_interrupt",
                interrupt_reason=interrupt_reason,
                initiated_by_user_id=state.get("initiated_by_user_id"),
                initiated_by_username=state.get("initiated_by_username"),
                initiated_by_role=state.get("initiated_by_role"),
            )

        # LangGraph suspends execution durably until Command(resume=...) is provided
        resume_data = interrupt(interrupt_payload)

        if (
            isinstance(resume_data, dict)
            and resume_data.get("_trusted_reprocess_trigger")
            and str(resume_data.get("action") or "").upper()
            == "SUPPLEMENTARY_REPROCESS"
        ):
            reprocess_run_id = str(resume_data.get("reprocess_run_id") or run_id)
            return_to_pending = bool(resume_data.get("return_to_pending", False))
            target_rev_status = case_state.workflow.human_review_status
            if return_to_pending and target_rev_status in (
                ReviewStatus.ADDITIONAL_INFO_REQUESTED,
                ReviewStatus.INVESTIGATION_REQUIRED,
            ):
                validate_review_transition(target_rev_status, ReviewStatus.PENDING)
                target_rev_status = ReviewStatus.PENDING

            now_utc = datetime.now(timezone.utc)
            sync_wf = case_state.workflow.model_copy(
                update={
                    "workflow_status": CaseWorkflowStatus.EVALUATING,
                    "state_version": case_state.workflow.state_version + 1,
                    "human_review_required": True,
                    "human_review_status": target_rev_status,
                    "last_transition_reason": (
                        "reprocessing_cycle:reset_to_pending"
                        if return_to_pending
                        else "reprocessing_cycle:supplementary_reprocess"
                    ),
                    "updated_at": now_utc,
                }
            )
            sync_state = case_state.model_copy(update={"workflow": sync_wf})
            sync_meta = AgentExecutionMetadata(
                agent_id=AgentIdentifier.ORCHESTRATOR,
                status=AgentLifecycleStatus.COMPLETED,
                attempt_number=1,
                started_at=now_utc,
                completed_at=now_utc,
            )
            self._audit_node_execution(
                case_state=sync_state,
                run_id=reprocess_run_id,
                thread_id=thread_id,
                node_name="human_review_interrupt",
                agent_id="workflow_synchronization",
                attempt_number=1,
                meta=sync_meta,
                status=AgentLifecycleStatus.COMPLETED,
                routing_decision=f"workflow_synchronization:supplementary_reprocess->run={reprocess_run_id}",
            )
            self._persist_snapshot_safe(
                sync_state,
                run_id=reprocess_run_id,
                thread_id=thread_id,
                current_node="human_review_interrupt",
                interrupt_reason=str(
                    resume_data.get("reason") or "Supplementary document reprocessing"
                ),
                initiated_by_user_id=state.get("initiated_by_user_id"),
                initiated_by_username=state.get("initiated_by_username"),
                initiated_by_role=state.get("initiated_by_role"),
            )
            return {
                "run_id": reprocess_run_id,
                "workflow": sync_wf,
                "last_review_action": "SUPPLEMENTARY_REPROCESS",
                "reprocess_preserve_review_status": not return_to_pending,
                "supplementary_reprocess_requested": True,
                "routing_decisions": [
                    "human_review_resumed:SUPPLEMENTARY_REPROCESS->supplementary_intake"
                ],
            }

        if (
            isinstance(resume_data, dict)
            and resume_data.get("_trusted_conflict_resolution_trigger")
            and str(resume_data.get("action") or "").upper() == "CONFLICT_RESOLUTION"
        ):
            recon_run_id = str(resume_data.get("recon_run_id") or run_id)
            return_to_pending = bool(resume_data.get("return_to_pending", False))
            target_rev_status = case_state.workflow.human_review_status
            if return_to_pending and target_rev_status in (
                ReviewStatus.ADDITIONAL_INFO_REQUESTED,
                ReviewStatus.INVESTIGATION_REQUIRED,
            ):
                validate_review_transition(target_rev_status, ReviewStatus.PENDING)
                target_rev_status = ReviewStatus.PENDING

            sup_name = str(resume_data.get("superseded_filename") or "")
            sup_sha = str(resume_data.get("superseded_sha256") or "")
            corr_name = str(resume_data.get("corrective_filename") or "")
            rec_fields = list(resume_data.get("reconciled_fields") or [])
            res_entry = dict(resume_data.get("resolution_entry") or {})
            sup_ts = str(
                res_entry.get("timestamp") or datetime.now(timezone.utc).isoformat()
            )

            updated_refs: List[Any] = []
            superseded_rules_map: Dict[str, Dict[str, Any]] = {}
            for ref in case_state.documents.document_references:
                r_name = os.path.basename(str(ref.filename or ref.document_id or ""))
                r_sha = str(ref.content_sha256 or "")
                new_ref = ref
                if r_name == sup_name and (
                    not sup_sha or not r_sha or r_sha == sup_sha
                ):
                    merged_sf = list(
                        dict.fromkeys([*list(ref.superseded_fields or []), *rec_fields])
                    )
                    new_ref = ref.model_copy(
                        update={
                            "superseded_by_filename": corr_name,
                            "superseded_fields": merged_sf,
                            "superseded_at": sup_ts,
                        }
                    )
                if new_ref.superseded_fields and r_name:
                    superseded_rules_map[r_name] = {
                        "sha256": str(new_ref.content_sha256 or ""),
                        "fields": list(new_ref.superseded_fields),
                        "superseded_by": new_ref.superseded_by_filename,
                    }
                updated_refs.append(new_ref)

            active_agg_fields, active_conflicts, hist_resolved = (
                aggregate_fields_with_reconciliation(
                    updated_refs, superseded_rules=superseded_rules_map
                )
            )
            ext_val_cur = dict(case_state.documents.extraction_validation_results or {})
            ext_val_cur["field_conflicts"] = active_conflicts
            ext_val_cur["historical_resolved_conflicts"] = hist_resolved
            has_mat_issues = bool(
                ext_val_cur.get("invalid_fields")
                or ext_val_cur.get("ambiguous_fields")
                or active_conflicts
                or ext_val_cur.get("unclassified_documents")
                or (ext_val_cur.get("package_metadata") or {}).get("processing_errors")
                or case_state.documents.processing_status == "completed_with_errors"
                or any(
                    ref.classification_status in ("UNCLASSIFIED", "AMBIGUOUS")
                    for ref in updated_refs
                )
            )
            new_doc_lifecycle = (
                AgentLifecycleStatus.FAILED
                if case_state.documents.processing_status == "failed"
                else (
                    AgentLifecycleStatus.REQUIRES_REVIEW
                    if has_mat_issues
                    else (
                        AgentLifecycleStatus.PARTIAL
                        if case_state.documents.documents_missing
                        else AgentLifecycleStatus.COMPLETED
                    )
                )
            )
            new_doc_state = case_state.documents.model_copy(
                update={
                    "document_references": updated_refs,
                    "extracted_fields": active_agg_fields,
                    "extraction_validation_results": ext_val_cur,
                    "status": new_doc_lifecycle,
                }
            )
            updated_resolved = [
                *list(case_state.verification.resolved_conflicts or []),
                res_entry,
            ]
            updated_ver = case_state.verification.model_copy(
                update={
                    "resolved_conflicts": updated_resolved,
                    "verified_fields": {},
                }
            )

            now_utc = datetime.now(timezone.utc)
            sync_wf = case_state.workflow.model_copy(
                update={
                    "workflow_status": CaseWorkflowStatus.EVALUATING,
                    "state_version": case_state.workflow.state_version + 1,
                    "human_review_required": True,
                    "human_review_status": target_rev_status,
                    "last_transition_reason": (
                        "reprocessing_cycle:conflict_reconciliation:reset_to_pending"
                        if return_to_pending
                        else "conflict_reconciliation:resolved"
                    ),
                    "updated_at": now_utc,
                }
            )
            return {
                "run_id": recon_run_id,
                "documents": new_doc_state,
                "verification": updated_ver,
                "workflow": sync_wf,
                "last_review_action": "CONFLICT_RESOLUTION",
                "reprocess_preserve_review_status": not return_to_pending,
                "reprocess_affected_agents": [
                    "extraction_evaluation",
                    "verification",
                    "fraud_investigation",
                    "financial_analysis",
                    "credit_risk",
                    "underwriting_decision",
                ],
                "routing_decisions": [
                    f"human_review_resumed:CONFLICT_RESOLUTION({','.join(rec_fields)})->extraction_evaluation"
                ],
            }

        review_event, next_wf_status = self._validate_and_build_human_review_event(
            case_state=case_state,
            resume_data=resume_data,
            run_id=run_id,
            thread_id=thread_id,
            state_initiated_by_user_id=state.get("initiated_by_user_id"),
            use_prepared_identity=True,
        )
        validate_workflow_status_transition(waiting_wf_status, next_wf_status)

        all_events = [*case_state.workflow.human_review_events, review_event]
        updated_add_info_ev = list(case_state.workflow.additional_info_evidence)
        updated_verification = self._apply_explicit_verified_fields(
            case_state=case_state,
            review_event=review_event,
            verification=case_state.verification,
        )
        if review_event.additional_info_response:
            ev_entry = {
                "application_id": app_id,
                "thread_id": thread_id,
                "review_id": review_event.review_id,
                "recorded_by": review_event.reviewer_username
                or review_event.reviewer_id,
                "response_summary": review_event.additional_info_response,
                "recorded_at": review_event.review_timestamp.isoformat(),
                "verified": False,
            }
            updated_add_info_ev.append(ev_entry)
            new_ev_ref = EvidenceReference(
                evidence_id=f"EV-INFO-{review_event.review_id}",
                source_type=EvidenceSourceType.ORIGINAL_DOCUMENT,
                source_document="applicant_additional_info_followup",
                document_id=review_event.review_id,
                field_or_section="additional_info_response",
                extracted_value_ref=review_event.additional_info_response[:240],
                extraction_method="human",
                verification_status="unverified",
            )
            updated_verification = updated_verification.model_copy(
                update={
                    "evidence_references": [
                        *updated_verification.evidence_references,
                        new_ev_ref,
                    ]
                }
            )

        # Ensure investigation requests never assert proof of fraud or authorize disbursement
        updated_fraud = case_state.fraud_investigation.model_copy(
            update={"proof_of_fraud_claimed": False}
        )

        next_reason = (
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION.value
            if review_event.action == HumanReviewAction.REQUEST_ADDITIONAL_INFO
            else (
                "investigation_required"
                if review_event.action == HumanReviewAction.RETURN_FOR_INVESTIGATION
                else (
                    "approved"
                    if review_event.action == HumanReviewAction.APPROVE
                    else (
                        "rejected"
                        if review_event.action == HumanReviewAction.REJECT
                        else review_event.action.value.lower()
                    )
                )
            )
        )
        updated_wf = case_state.workflow.model_copy(
            update={
                "workflow_status": next_wf_status,
                "state_version": case_state.workflow.state_version + 1,
                "human_review_required": True,
                "human_review_status": review_event.new_review_status,
                "human_review_events": all_events,
                "additional_info_evidence": updated_add_info_ev,
                "last_transition_reason": next_reason,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        resumed_state = case_state.model_copy(
            update={
                "workflow": updated_wf,
                "verification": updated_verification,
                "fraud_investigation": updated_fraud,
            }
        )
        self._persist_snapshot_safe(
            resumed_state,
            run_id=run_id,
            thread_id=thread_id,
            current_node="human_review_interrupt",
            interrupt_reason=(
                review_event.additional_info_request
                or review_event.investigation_instructions
                or (
                    "Human underwriter review required"
                    if next_wf_status != CaseWorkflowStatus.HUMAN_REVIEWED
                    else None
                )
            ),
            initiated_by_user_id=state.get("initiated_by_user_id"),
            initiated_by_username=state.get("initiated_by_username"),
            initiated_by_role=state.get("initiated_by_role"),
        )
        self._audit_node_execution(
            case_state=resumed_state,
            run_id=run_id,
            thread_id=thread_id,
            node_name="human_review_interrupt",
            agent_id=AgentIdentifier.ORCHESTRATOR.value,
            attempt_number=1,
            meta=None,
            status=AgentLifecycleStatus.COMPLETED,
            routing_decision=f"human_review:{review_event.action.value}->{review_event.new_review_status.value}",
            idempotent=True,
            operation_id=review_event.review_id,
        )
        # Optionally mirror into Stage 6 `human_review_events` table when legacy/projected run exists
        try:
            if (
                get_audit_run_by_id(run_id, db_path=self.state_db_path) is not None
                and find_duplicate_review_submission(
                    review_event.submission_hash, db_path=self.state_db_path
                )
                is None
            ):
                insert_human_review_event(
                    review_event.model_dump(mode="json"),
                    db_path=self.state_db_path,
                )
        except Exception as exc:
            logger.warning(
                "Skipping legacy human_review_events mirror for '%s': %s", run_id, exc
            )

        if (
            review_event.action == HumanReviewAction.RETURN_TO_PENDING
            and self._detect_unincorporated_documents(case_state=resumed_state)[
                "has_unincorporated"
            ]
        ):
            review_key = hashlib.sha256(review_event.review_id.encode()).hexdigest()[
                :16
            ]
            reprocess_run_id = f"RUN-{app_id}-{review_key}"
            reproc_wf = updated_wf.model_copy(
                update={
                    "workflow_status": CaseWorkflowStatus.EVALUATING,
                    "last_transition_reason": "reprocessing_cycle:return_to_pending",
                    "updated_at": datetime.now(timezone.utc),
                }
            )
            reproc_state = resumed_state.model_copy(update={"workflow": reproc_wf})
            sync_meta = AgentExecutionMetadata(
                agent_id=AgentIdentifier.ORCHESTRATOR,
                status=AgentLifecycleStatus.COMPLETED,
                attempt_number=1,
            )
            self._audit_node_execution(
                case_state=reproc_state,
                run_id=reprocess_run_id,
                thread_id=thread_id,
                node_name="human_review_interrupt",
                agent_id="workflow_synchronization",
                attempt_number=1,
                meta=sync_meta,
                status=AgentLifecycleStatus.COMPLETED,
                routing_decision=f"workflow_synchronization:return_to_pending_with_supplementary->run={reprocess_run_id}",
                idempotent=True,
            )
            self._persist_snapshot_safe(
                reproc_state,
                run_id=reprocess_run_id,
                thread_id=thread_id,
                current_node="human_review_interrupt",
                interrupt_reason="Reprocessing supplementary evidence on RETURN_TO_PENDING",
                initiated_by_user_id=state.get("initiated_by_user_id"),
                initiated_by_username=state.get("initiated_by_username"),
                initiated_by_role=state.get("initiated_by_role"),
            )
            return {
                "run_id": reprocess_run_id,
                "verification": updated_verification,
                "fraud_investigation": updated_fraud,
                "workflow": reproc_wf,
                "last_review_action": review_event.action.value,
                "review_interrupt_payload": interrupt_payload,
                "reprocess_preserve_review_status": False,
                "supplementary_reprocess_requested": True,
                "routing_decisions": [
                    f"human_review_resumed:{review_event.action.value}->supplementary_intake"
                ],
            }

        return {
            "verification": updated_verification,
            "fraud_investigation": updated_fraud,
            "workflow": updated_wf,
            "last_review_action": review_event.action.value,
            "review_interrupt_payload": interrupt_payload,
            "routing_decisions": [f"human_review_resumed:{review_event.action.value}"],
        }

    def _existing_legacy_tables(self) -> set[str]:
        conn = open_sqlite_connection(self.state_db_path)
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
            return {str(r[0]) for r in rows}
        finally:
            conn.close()

    @staticmethod
    def _resolve_authenticated_reviewer(
        reviewer_user: Optional[User],
    ) -> Tuple[str, str, Role]:
        """Validate authenticated server-side reviewer identity without trusting request-body identity."""
        if reviewer_user is None:
            raise InvalidHumanReviewResumeError(
                "Authenticated reviewer user is required to resume a workflow; unauthenticated or request-body reviewer identity is rejected."
            )
        if not getattr(reviewer_user, "is_active", True) or getattr(
            reviewer_user, "is_locked", False
        ):
            raise InvalidHumanReviewResumeError(
                "Authenticated reviewer account is inactive or locked."
            )
        uid = str(getattr(reviewer_user, "user_id", "") or "").strip()
        uname = str(getattr(reviewer_user, "username", "") or "").strip()
        if not uid or not uname:
            raise InvalidHumanReviewResumeError(
                "Authenticated reviewer user is missing required user_id or username."
            )
        raw_role = getattr(reviewer_user, "role", None)
        try:
            role_enum = (
                raw_role
                if isinstance(raw_role, Role)
                else Role(str(raw_role or "").strip().upper())
            )
        except ValueError as exc:
            raise InvalidHumanReviewResumeError(
                f"Invalid reviewer role '{raw_role}'."
            ) from exc
        if role_enum.value not in _AUTHORIZED_HUMAN_VERIFICATION_ROLES:
            raise InvalidHumanReviewResumeError(
                f"Role '{role_enum.value}' is not authorized to perform human underwriting reviews."
            )
        return uid, uname, role_enum

    @staticmethod
    def _apply_explicit_verified_fields(
        *,
        case_state: LoanCaseState,
        review_event: HumanReviewEvent,
        verification: Any,
    ) -> Any:
        """Promote explicitly approved fields safely without allowing incomplete/inconsistent overclaim."""
        if (
            review_event.action != HumanReviewAction.APPROVE
            or not review_event.verified_fields
            or case_state.documents.documents_missing
        ):
            return verification
        val_res = case_state.documents.extraction_validation_results or {}
        if (
            val_res.get("invalid_fields")
            or val_res.get("ambiguous_fields")
            or val_res.get("unclassified_documents")
        ):
            return verification

        disc_fields = {
            str(d.get("field_id") or "").strip()
            for d in (verification.discrepancies or [])
            if isinstance(d, dict)
        }
        selected_set = set(review_event.verified_fields)
        verified_copy = dict(verification.verified_fields or {})
        updated_findings: List[str] = []
        matched_selected: set[str] = set()
        blocked_fields: set[str] = set()

        for entry in verification.verification_findings or []:
            text = str(entry)
            matched_fid: Optional[str] = None
            for fid in selected_set:
                if f"] {fid}:" in text:
                    matched_fid = fid
                    break
            if matched_fid is None:
                updated_findings.append(text)
                continue

            matched_selected.add(matched_fid)
            upper_pfx = text.split("]", 1)[0].upper()
            if (
                matched_fid in disc_fields
                or "INCONSISTENT" in upper_pfx
                or "UNAVAILABLE" in upper_pfx
                or "UNVERIFIED" in upper_pfx
            ):
                blocked_fields.add(matched_fid)
                updated_findings.append(text)
                continue

            if "CONSISTENT" in upper_pfx and "[DETERMINISTIC" in upper_pfx:
                updated_findings.append(text.replace("CONSISTENT", "HUMAN_VERIFIED", 1))
            else:
                updated_findings.append(text)

        changed = False
        app_prof = case_state.applicant_profile
        for fid in review_event.verified_fields:
            if fid in disc_fields or fid in blocked_fields:
                continue
            if fid not in matched_selected:
                updated_findings.append(
                    f"[DETERMINISTIC | HUMAN_VERIFIED] {fid}: Explicitly verified during authorized human review."
                )
            if app_prof is not None:
                attr_name = "name" if fid == "applicant_name" else fid
                val = getattr(app_prof, attr_name, None)
                verified_copy[fid] = val if val is not None else True
            else:
                verified_copy[fid] = True
            changed = True

        if not changed:
            return verification
        return verification.model_copy(
            update={
                "verified_fields": verified_copy,
                "verification_findings": updated_findings,
            }
        )

    def _validate_and_build_human_review_event(
        self,
        *,
        case_state: LoanCaseState,
        resume_data: Any,
        run_id: str,
        thread_id: Optional[str] = None,
        reviewer_user: Optional[User] = None,
        state_initiated_by_user_id: Optional[str] = None,
        use_prepared_identity: bool = False,
    ) -> Tuple[HumanReviewEvent, CaseWorkflowStatus]:
        """Strictly validate authenticated reviewer, permissions, Maker-Checker, concurrency, and transition."""
        if isinstance(resume_data, HumanReviewSubmission):
            raw = resume_data.model_dump()
        elif isinstance(resume_data, dict):
            raw = dict(resume_data)
        else:
            raise InvalidHumanReviewResumeError(
                "Human review resume requires an explicit authorized review payload; generic resume rejected."
            )

        if reviewer_user is not None:
            uid, uname, role_enum = self._resolve_authenticated_reviewer(reviewer_user)
            reviewer_id = f"{uname} ({uid})"
            role_norm = role_enum.value
        elif isinstance(resume_data, dict) and raw.get("_trusted_server_auth") is True:
            uid = str(raw.get("reviewer_user_id") or "").strip()
            uname = str(raw.get("reviewer_username") or "").strip()
            raw_role = raw.get("reviewer_role")
            try:
                role_enum = Role(str(raw_role or "").strip().upper())
            except ValueError as exc:
                raise InvalidHumanReviewResumeError(
                    f"Unauthorized reviewer role '{raw_role}'."
                ) from exc
            if (
                not uid
                or not uname
                or role_enum.value not in _AUTHORIZED_HUMAN_VERIFICATION_ROLES
            ):
                raise InvalidHumanReviewResumeError(
                    "Invalid server-authenticated reviewer context on workflow resume."
                )
            reviewer_id = f"{uname} ({uid})"
            role_norm = role_enum.value
        else:
            raise InvalidHumanReviewResumeError(
                "Authenticated reviewer user is required to resume a workflow; unauthenticated or request-body reviewer identity is rejected."
            )

        target_app_id = case_state.identity.application_id
        payload_app_id = str(raw.get("application_id") or target_app_id).strip()
        if payload_app_id != target_app_id:
            raise InvalidHumanReviewResumeError(
                f"Review payload application_id '{payload_app_id}' does not match '{target_app_id}'."
            )

        raw_action = raw.get("action")
        try:
            action = (
                raw_action
                if isinstance(raw_action, HumanReviewAction)
                else HumanReviewAction(str(raw_action or "").strip().upper())
            )
        except ValueError as exc:
            raise InvalidHumanReviewResumeError(
                f"Invalid human review action '{raw_action}'."
            ) from exc

        required_perm = _REVIEW_ACTION_PERMISSION_MAP[action]
        if not check_permission(role_enum, required_perm):
            raise InvalidHumanReviewResumeError(
                f"Permission '{required_perm.value}' required for action '{action.value}'. "
                f"Role '{role_norm}' is not authorized."
            )

        is_correction = bool(raw.get("is_correction", False))
        if is_correction:
            try:
                enforce_correction_requires_supervisor(role_enum)
            except MakerCheckerError as exc:
                raise InvalidHumanReviewResumeError(str(exc)) from exc

        reason = str(raw.get("decision_reason") or "").strip()
        if len(reason) < 5 or len(reason) > 500:
            raise InvalidHumanReviewResumeError(
                "Descriptive decision_reason (5–500 characters) is required."
            )

        add_info_req_raw = raw.get("additional_info_request")
        add_info_req = (
            str(add_info_req_raw).strip() if add_info_req_raw is not None else None
        )
        if action == HumanReviewAction.REQUEST_ADDITIONAL_INFO and (
            not add_info_req or len(add_info_req) < 5
        ):
            raise InvalidHumanReviewResumeError(
                "Requesting additional information requires a clear description (at least 5 characters)."
            )

        inv_instr_raw = raw.get("investigation_instructions")
        inv_instr = str(inv_instr_raw).strip() if inv_instr_raw is not None else None
        if action == HumanReviewAction.RETURN_FOR_INVESTIGATION and (
            not inv_instr or len(inv_instr) < 5
        ):
            raise InvalidHumanReviewResumeError(
                "Returning a case for investigation requires investigation instructions (at least 5 characters)."
            )

        requires_confirm = action in {
            HumanReviewAction.APPROVE,
            HumanReviewAction.REJECT,
            HumanReviewAction.REQUEST_ADDITIONAL_INFO,
            HumanReviewAction.RETURN_FOR_INVESTIGATION,
        }
        if "confirmed" in raw and requires_confirm and not bool(raw.get("confirmed")):
            raise InvalidHumanReviewResumeError(
                "Explicit confirmation is required before recording this review decision."
            )

        # Maker-Checker: reject self-review against workflow initiator, submitted application, and legacy run
        existing_tables = self._existing_legacy_tables()
        initiator_ids: List[Tuple[str, str]] = []
        if state_initiated_by_user_id:
            initiator_ids.append(
                (state_initiated_by_user_id, "review their own workflow initiation")
            )
        if thread_id:
            thread_row = get_workflow_thread(thread_id, db_path=self.state_db_path)
            if thread_row and thread_row.get("initiated_by_user_id"):
                initiator_ids.append(
                    (
                        str(thread_row["initiated_by_user_id"]),
                        "review their own workflow initiation",
                    )
                )
        if "submitted_applications" in existing_tables:
            app_row = get_submitted_application(
                target_app_id, db_path=self.state_db_path
            )
            if app_row and app_row.get("submitted_by_user_id"):
                initiator_ids.append(
                    (
                        str(app_row["submitted_by_user_id"]),
                        "approve or review their own submitted application",
                    )
                )
        if "underwriting_runs" in existing_tables and run_id:
            run_row = get_audit_run_by_id(run_id, db_path=self.state_db_path)
            if run_row and run_row.get("initiated_by_user_id"):
                initiator_ids.append(
                    (
                        str(run_row["initiated_by_user_id"]),
                        "review their own underwriting submission",
                    )
                )

        parent_review_id_raw = str(raw.get("parent_review_id") or "").strip() or None
        if is_correction:
            if not check_permission(role_enum, Permission.REVIEW_CORRECT_DECISION):
                raise InvalidHumanReviewResumeError(
                    f"Permission '{Permission.REVIEW_CORRECT_DECISION.value}' required for correction."
                )
            if parent_review_id_raw:
                parent_ev = next(
                    (
                        ev
                        for ev in case_state.workflow.human_review_events
                        if ev.review_id == parent_review_id_raw
                    ),
                    None,
                )
                parent_db_row = (
                    get_human_review_by_id(
                        parent_review_id_raw, db_path=self.state_db_path
                    )
                    if (parent_ev is None and "human_review_events" in existing_tables)
                    else None
                )
                if parent_ev is None and parent_db_row is None:
                    raise InvalidHumanReviewResumeError(
                        f"Referenced parent_review_id '{parent_review_id_raw}' not found for application '{target_app_id}'."
                    )
                if (
                    parent_db_row is not None
                    and str(parent_db_row.get("application_id") or "") != target_app_id
                ):
                    raise InvalidHumanReviewResumeError(
                        f"Referenced parent_review_id '{parent_review_id_raw}' belongs to another application."
                    )
                parent_rev_uid = (
                    parent_ev.reviewer_user_id
                    if parent_ev is not None
                    else parent_db_row.get("reviewer_user_id")  # type: ignore[union-attr]
                )
                if parent_rev_uid:
                    initiator_ids.append(
                        (
                            str(parent_rev_uid),
                            "authorize a correction of their own review decision",
                        )
                    )
                for prior_ev in case_state.workflow.human_review_events:
                    if (
                        prior_ev.new_review_status
                        in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
                        and prior_ev.reviewer_user_id
                    ):
                        initiator_ids.append(
                            (
                                str(prior_ev.reviewer_user_id),
                                "authorize a correction of their own finalized decision",
                            )
                        )

        for owner_uid, operation_desc in initiator_ids:
            try:
                enforce_not_self_review(uid, owner_uid, operation=operation_desc)
            except MakerCheckerError as exc:
                raise InvalidHumanReviewResumeError(str(exc)) from exc

        prev_status = case_state.workflow.human_review_status
        expected_prev_raw = raw.get("expected_previous_status")
        expected_prev: Optional[ReviewStatus] = None
        if expected_prev_raw is not None:
            try:
                expected_prev = (
                    expected_prev_raw
                    if isinstance(expected_prev_raw, ReviewStatus)
                    else ReviewStatus(str(expected_prev_raw).strip().upper())
                )
            except ValueError as exc:
                raise InvalidHumanReviewResumeError(
                    f"Invalid expected_previous_status '{expected_prev_raw}'."
                ) from exc

        reason_clean = scrub_and_mask_sensitive_text(reason)
        comments_clean = (
            scrub_and_mask_sensitive_text(str(raw["comments"]))
            if raw.get("comments")
            else None
        )
        add_info_req_clean = (
            scrub_and_mask_sensitive_text(add_info_req) if add_info_req else None
        )
        add_info_resp_clean = (
            scrub_and_mask_sensitive_text(str(raw["additional_info_response"]))
            if raw.get("additional_info_response")
            else None
        )
        inv_instr_clean = (
            scrub_and_mask_sensitive_text(inv_instr) if inv_instr else None
        )
        corr_expl_clean = (
            scrub_and_mask_sensitive_text(str(raw["correction_explanation"]))
            if raw.get("correction_explanation")
            else None
        )

        computed_hash = hashlib.sha256(
            json.dumps(
                {
                    "application_id": target_app_id,
                    "source_run_id": run_id,
                    "action": action.value,
                    "reviewer_user_id": uid,
                    "reviewer_role": role_norm,
                    "decision_reason": reason_clean,
                    "comments": comments_clean,
                    "additional_info_request": add_info_req_clean,
                    "additional_info_response": add_info_resp_clean,
                    "investigation_instructions": inv_instr_clean,
                    "previous_review_status": prev_status.value,
                    "is_correction": is_correction,
                    "parent_review_id": raw.get("parent_review_id"),
                    "correction_explanation": corr_expl_clean,
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        client_hash = str(raw.get("submission_hash") or "").strip() or None
        candidate_hashes = [computed_hash]
        if client_hash and client_hash != computed_hash:
            candidate_hashes.insert(0, client_hash)

        # Backend idempotency / duplicate submission protection runs BEFORE state transition
        # checks so identical double-submits fail cleanly with 409 Conflict instead of 422.
        if any(
            ev.submission_hash in candidate_hashes
            or (
                ev.new_review_status == prev_status
                and ev.action == action
                and (ev.reviewer_user_id or "") == uid
                and (ev.decision_reason or "") == (reason_clean or "")
                and (ev.comments or "") == (comments_clean or "")
                and (ev.additional_info_request or "") == (add_info_req_clean or "")
                and (ev.additional_info_response or "") == (add_info_resp_clean or "")
                and (ev.investigation_instructions or "") == (inv_instr_clean or "")
                and bool(ev.is_correction) == is_correction
                and (ev.parent_review_id or "") == (parent_review_id_raw or "")
                and (ev.correction_explanation or "") == (corr_expl_clean or "")
            )
            for ev in case_state.workflow.human_review_events
        ):
            raise WorkflowConflictError(
                f"Duplicate review submission blocked for thread '{thread_id or run_id}'."
            )
        prepared = (
            raw.get("_prepared_review_identity") if use_prepared_identity else None
        )
        if "human_review_events" in existing_tables:
            for candidate_hash in candidate_hashes:
                existing_dup = find_duplicate_review_submission(
                    candidate_hash, db_path=self.state_db_path
                )
                if existing_dup is not None and (
                    not prepared or existing_dup["review_id"] != prepared["review_id"]
                ):
                    raise WorkflowConflictError(
                        f"Duplicate review submission blocked: identical decision already recorded as '{existing_dup['review_id']}'."
                    )

        if is_correction and parent_review_id_raw:
            if any(
                ev.is_correction and ev.parent_review_id == parent_review_id_raw
                for ev in case_state.workflow.human_review_events
            ):
                raise WorkflowConflictError(
                    f"Duplicate correction blocked: parent review '{parent_review_id_raw}' already has a linked correction."
                )
            if "human_review_events" in existing_tables:
                existing_corr = get_correction_by_parent_review_id(
                    parent_review_id_raw, db_path=self.state_db_path
                )
                if existing_corr is not None:
                    raise WorkflowConflictError(
                        f"Duplicate correction blocked: parent review '{parent_review_id_raw}' already corrected by '{existing_corr['review_id']}'."
                    )

        # Optimistic concurrency guard on expected_previous_status
        if expected_prev is not None and expected_prev != prev_status:
            raise WorkflowConflictError(
                f"Stale review submission: expected previous status '{expected_prev.value}', "
                f"current status is '{prev_status.value}'."
            )

        target_status = ACTION_TO_TARGET_STATUS[action]
        try:
            validate_review_transition(
                previous_status=prev_status,
                target_status=target_status,
                is_correction=is_correction,
                parent_review_id=raw.get("parent_review_id"),
                correction_explanation=raw.get("correction_explanation"),
            )
        except InvalidHumanReviewResumeError:
            raise
        except Exception as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

        dec = case_state.decision_reasoning
        ai_rec = next(
            (
                c.split("=", 1)[1]
                for c in dec.conditions
                if c.startswith("AI_RECOMMENDATION=")
            ),
            dec.recommendation.value if dec.recommendation else "MANUAL_REVIEW",
        )
        human_dec = (
            "APPROVE"
            if action == HumanReviewAction.APPROVE
            else ("REJECT" if action == HumanReviewAction.REJECT else None)
        )

        sub_hash = client_hash or computed_hash

        try:
            from app.schemas.review import normalize_verified_fields

            validated_verified_fields = normalize_verified_fields(
                raw.get("verified_fields")
            )
        except Exception as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

        if validated_verified_fields and action != HumanReviewAction.APPROVE:
            raise InvalidHumanReviewResumeError(
                "verified_fields may only be supplied with an APPROVE decision."
            )

        event = HumanReviewEvent(
            review_id=(
                prepared["review_id"]
                if prepared
                else f"REV-{target_app_id}-{uuid.uuid4().hex[:8]}"
            ),
            source_run_id=str(raw.get("source_run_id") or run_id),
            application_id=target_app_id,
            applicant_id=case_state.identity.applicant_id,
            original_ai_recommendation=ai_rec,
            original_pipeline_status=case_state.workflow.workflow_status.value,
            action=action,
            human_decision=human_dec,
            reviewer_id=reviewer_id,
            reviewer_user_id=uid,
            reviewer_username=uname,
            reviewer_role=role_norm,
            decision_reason=reason_clean,
            comments=comments_clean,
            additional_info_request=add_info_req_clean,
            additional_info_response=add_info_resp_clean,
            investigation_instructions=inv_instr_clean,
            previous_review_status=prev_status,
            new_review_status=target_status,
            is_correction=is_correction,
            parent_review_id=raw.get("parent_review_id"),
            correction_explanation=corr_expl_clean,
            verified_fields=validated_verified_fields,
            submission_hash=sub_hash,
            review_timestamp=(
                datetime.fromisoformat(prepared["review_timestamp"])
                if prepared
                else datetime.now(timezone.utc)
            ),
        )

        next_wf_status = (
            CaseWorkflowStatus.HUMAN_REVIEWED
            if action in (HumanReviewAction.APPROVE, HumanReviewAction.REJECT)
            else (
                CaseWorkflowStatus.ESCALATED
                if action
                in (
                    HumanReviewAction.REQUEST_ADDITIONAL_INFO,
                    HumanReviewAction.RETURN_FOR_INVESTIGATION,
                )
                else CaseWorkflowStatus.AWAITING_HUMAN_REVIEW
            )
        )
        return event, next_wf_status

    def _route_after_human_review(self, state: UnderwritingGraphState) -> str:
        """Selectively run ONLY stages needed after an authorized review event."""
        action = state.get("last_review_action")
        if action == "CONFLICT_RESOLUTION":
            return "extraction_evaluation"
        if (
            state.get("supplementary_reprocess_requested")
            or action == "SUPPLEMENTARY_REPROCESS"
        ):
            return "supplementary_intake"
        if action == HumanReviewAction.APPROVE.value:
            return "post_review_verification"
        if action in (
            HumanReviewAction.START_REVIEW.value,
            HumanReviewAction.RETURN_TO_PENDING.value,
            HumanReviewAction.REQUEST_ADDITIONAL_INFO.value,
            HumanReviewAction.RETURN_FOR_INVESTIGATION.value,
        ):
            return "human_review_interrupt"
        return "finalize_workflow"

    def _node_post_review_verification(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        """Selectively re-run VerificationAgent after authorized human review without re-running intake/ML."""
        return self._run_hybrid_agent_step(
            state=state,
            node_name="post_review_verification",
            agent=self.verification_agent,
            section_attr="verification",
            allow_duplicate_in_same_run=True,
        )

    def _node_finalize_workflow(self, state: UnderwritingGraphState) -> Dict[str, Any]:
        """Persist final validated LoanCaseState snapshot, audit completion, and thread summary."""
        case_state = graph_state_to_loan_case_state(state)
        run_id = state["run_id"]
        thread_id = state["thread_id"]
        completed_at = datetime.now(timezone.utc)

        statuses = case_state.workflow.agent_execution_statuses
        any_failed = any(
            m.status == AgentLifecycleStatus.FAILED for m in statuses.values()
        )
        any_incomplete = any(
            m.status
            in (
                AgentLifecycleStatus.PENDING,
                AgentLifecycleStatus.PARTIAL,
                AgentLifecycleStatus.REQUIRES_REVIEW,
            )
            for m in statuses.values()
        )

        last_action = state.get("last_review_action")
        if last_action in (
            HumanReviewAction.APPROVE.value,
            HumanReviewAction.REJECT.value,
        ):
            terminal_status = CaseWorkflowStatus.HUMAN_REVIEWED
        elif last_action in (
            HumanReviewAction.REQUEST_ADDITIONAL_INFO.value,
            HumanReviewAction.RETURN_FOR_INVESTIGATION.value,
        ):
            terminal_status = CaseWorkflowStatus.ESCALATED
        elif any_failed and case_state.applicant_profile is None:
            terminal_status = CaseWorkflowStatus.FAILED
        elif any_failed or any_incomplete:
            terminal_status = CaseWorkflowStatus.AWAITING_HUMAN_REVIEW
        else:
            terminal_status = CaseWorkflowStatus.AWAITING_HUMAN_REVIEW

        wf_delta = case_state.workflow.model_copy(
            update={
                "workflow_status": terminal_status,
                "state_version": case_state.workflow.state_version + 1,
                "human_review_required": True,
                "human_review_status": case_state.workflow.human_review_status,
                "updated_at": completed_at,
                "completed_at": completed_at,
            }
        )
        final_dec = case_state.decision_reasoning.model_copy(
            update={
                "human_review_required": True,
                "final_loan_execution_authorized": False,
            }
        )
        final_state = case_state.model_copy(
            update={"workflow": wf_delta, "decision_reasoning": final_dec}
        )
        if final_dec.decision_result is not None:
            synced_doc_ver_status = _derive_document_verification_status(final_state)
            final_dec = final_dec.model_copy(
                update={
                    "decision_result": final_dec.decision_result.model_copy(
                        update={"document_verification_status": synced_doc_ver_status}
                    )
                }
            )
            final_state = final_state.model_copy(
                update={"decision_reasoning": final_dec}
            )

        fin_meta = AgentExecutionMetadata(
            agent_id=AgentIdentifier.ORCHESTRATOR,
            status=AgentLifecycleStatus.COMPLETED,
            completed_at=completed_at,
        )
        self._audit_node_execution(
            case_state=final_state,
            run_id=run_id,
            thread_id=thread_id,
            node_name="finalize_workflow",
            agent_id=AgentIdentifier.ORCHESTRATOR.value,
            attempt_number=1,
            meta=fin_meta,
            status=AgentLifecycleStatus.COMPLETED,
            routing_decision=f"finalize:{terminal_status.value}",
        )
        self._persist_snapshot_safe(
            final_state,
            run_id=run_id,
            thread_id=thread_id,
            current_node="finalize_workflow",
            initiated_by_user_id=state.get("initiated_by_user_id"),
            initiated_by_username=state.get("initiated_by_username"),
            initiated_by_role=state.get("initiated_by_role"),
        )
        return {
            "decision_reasoning": final_dec,
            "workflow": wf_delta,
            "routing_decisions": [f"finalize_workflow:{terminal_status.value}"],
        }

    # ------------------------------------------------------------------
    # Graph Construction & Compilation
    # ------------------------------------------------------------------

    def _build_graph(self) -> StateGraph:
        builder = StateGraph(UnderwritingGraphState)
        builder.add_node("initialize_case", self._node_initialize_case)
        builder.add_node("document_intake", self._node_document_intake)
        builder.add_node("supplementary_intake", self._node_supplementary_intake)
        builder.add_node("extraction_evaluation", self._node_extraction_evaluation)
        builder.add_node("verification", self._node_verification)
        builder.add_node("fraud_investigation", self._node_fraud_investigation)
        builder.add_node("financial_analysis", self._node_financial_analysis)
        builder.add_node("specialist_join", self._node_specialist_join)
        builder.add_node("credit_risk", self._node_credit_risk)
        builder.add_node("underwriting_decision", self._node_underwriting_decision)
        builder.add_node("human_review_interrupt", self._node_human_review_interrupt)
        builder.add_node(
            "post_review_verification", self._node_post_review_verification
        )
        builder.add_node("finalize_workflow", self._node_finalize_workflow)

        builder.add_edge(START, "initialize_case")
        builder.add_edge("initialize_case", "document_intake")
        builder.add_edge("document_intake", "extraction_evaluation")
        builder.add_conditional_edges(
            "extraction_evaluation",
            self._route_after_extraction_eval,
            ["verification", "fraud_investigation", "financial_analysis"],
        )
        builder.add_edge(
            ["verification", "fraud_investigation", "financial_analysis"],
            "specialist_join",
        )
        builder.add_edge("specialist_join", "credit_risk")
        builder.add_edge("credit_risk", "underwriting_decision")
        builder.add_conditional_edges(
            "underwriting_decision",
            self._route_after_decision,
            {
                "human_review_interrupt": "human_review_interrupt",
                "finalize_workflow": "finalize_workflow",
            },
        )
        builder.add_conditional_edges(
            "human_review_interrupt",
            self._route_after_human_review,
            {
                "supplementary_intake": "supplementary_intake",
                "extraction_evaluation": "extraction_evaluation",
                "post_review_verification": "post_review_verification",
                "human_review_interrupt": "human_review_interrupt",
                "finalize_workflow": "finalize_workflow",
            },
        )
        builder.add_edge("supplementary_intake", "extraction_evaluation")
        builder.add_edge("post_review_verification", "underwriting_decision")
        builder.add_edge("finalize_workflow", END)
        return builder

    # ------------------------------------------------------------------
    # Execution, Resume & Recovery Entry Points
    # ------------------------------------------------------------------

    def start(
        self,
        *,
        application_id: str,
        applicant: Optional[Applicant] = None,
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
    ) -> Dict[str, Any]:
        """Start (or create checkpointed) LangGraph workflow execution for a loan application."""
        resolved_uid = initiated_by_user_id
        resolved_uname = initiated_by_username
        resolved_urole = initiated_by_role
        if initiator_user is not None:
            resolved_uid = (
                str(getattr(initiator_user, "user_id", "") or "").strip() or None
            )
            resolved_uname = (
                str(getattr(initiator_user, "username", "") or "").strip() or None
            )
            raw_r = getattr(initiator_user, "role", None)
            resolved_urole = (
                raw_r.value
                if isinstance(raw_r, Role)
                else (str(raw_r).strip().upper() if raw_r else None)
            )

        resolved_thread = thread_id or f"thread:{application_id}"
        resolved_run = run_id or f"RUN-{uuid.uuid4().hex[:12]}"
        do_interrupt = (
            self.settings.workflow_interrupt_on_review
            if interrupt_on_review is None
            else bool(interrupt_on_review)
        )
        if initial_state is not None:
            base_state = initial_state.model_copy(deep=True)
            if applicant is not None:
                base_state.applicant_profile = applicant.model_copy(deep=True)
            use_existing = (
                True if use_existing_documents is None else bool(use_existing_documents)
            )
        else:
            base_state = LoanCaseState(
                identity=CaseIdentity(
                    application_id=application_id,
                    applicant_id=(
                        applicant.applicant_id if applicant else application_id
                    ),
                ),
                applicant_profile=(
                    applicant.model_copy(deep=True) if applicant is not None else None
                ),
            )
            use_existing = False

        if use_existing and base_state.identity.application_id != application_id:
            raise DossierIntegrityError(
                "The supplied case state belongs to another application."
            )
        self._dossier_path(application_id, package_dir)

        graph_in = loan_case_state_to_graph_state(
            base_state,
            run_id=resolved_run,
            thread_id=resolved_thread,
            package_dir=package_dir,
            use_existing_documents=use_existing,
            interrupt_on_review=do_interrupt,
            initiated_by_user_id=resolved_uid,
            initiated_by_username=resolved_uname,
            initiated_by_role=resolved_urole,
        )
        cfg = {"configurable": {"thread_id": resolved_thread}}
        with self._advancing_checkpoint(resolved_thread) as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            raw_out = app.invoke(graph_in, cfg)

        return self._format_execution_result(
            raw_out=raw_out,
            thread_id=resolved_thread,
            run_id=resolved_run,
        )

    def resume(
        self,
        *,
        thread_id: str,
        review_submission: HumanReviewSubmission | Dict[str, Any],
        reviewer_user: Optional[User] = None,
    ) -> Dict[str, Any]:
        """Resume an interrupted LangGraph workflow from SQLite checkpoint after authorized review."""
        uid, uname, role_enum = self._resolve_authenticated_reviewer(reviewer_user)
        raw_sub: Dict[str, Any] = (
            review_submission.model_dump()
            if isinstance(review_submission, HumanReviewSubmission)
            else (
                dict(review_submission) if isinstance(review_submission, dict) else {}
            )
        )
        if not isinstance(review_submission, (HumanReviewSubmission, dict)):
            raise InvalidHumanReviewResumeError(
                "Human review resume requires an explicit authorized review payload; generic resume rejected."
            )

        expected_prev_raw = raw_sub.get("expected_previous_status")
        expected_prev_str: Optional[str] = None
        if expected_prev_raw is not None:
            try:
                expected_prev_str = (
                    expected_prev_raw.value
                    if isinstance(expected_prev_raw, ReviewStatus)
                    else ReviewStatus(str(expected_prev_raw).strip().upper()).value
                )
            except ValueError as exc:
                raise InvalidHumanReviewResumeError(
                    f"Invalid expected_previous_status '{expected_prev_raw}'."
                ) from exc

        cfg = {"configurable": {"thread_id": thread_id}}
        with self._advancing_checkpoint(thread_id) as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            snap = app.get_state(cfg)
            if snap is None or not snap.values:
                raise WorkflowResumptionError(
                    f"No persisted checkpoint found for thread '{thread_id}'."
                )
            if not snap.interrupts:
                raise WorkflowResumptionError(
                    f"Workflow thread '{thread_id}' is not paused at a human-review interrupt."
                )
            if self._pending_review_resume(cp, snap) is not None:
                raise WorkflowConflictError(
                    "An authorized review is already pending. Use workflow recovery."
                )

            current_state = graph_state_to_loan_case_state(snap.values)
            current_run_id = str(snap.values.get("run_id") or "")
            # Validate permissions, Maker-Checker, and payload rules before claiming thread
            self._validate_and_build_human_review_event(
                case_state=current_state,
                resume_data=raw_sub,
                run_id=current_run_id,
                thread_id=thread_id,
                reviewer_user=reviewer_user,
                state_initiated_by_user_id=snap.values.get("initiated_by_user_id"),
            )

            try:
                claimed_row = claim_workflow_thread_for_resume(
                    thread_id=thread_id,
                    expected_human_review_status=expected_prev_str,
                    db_path=self.state_db_path,
                )
            except WorkflowThreadConflictError as exc:
                raise WorkflowConflictError(str(exc)) from exc

            prior_rev_status = (
                str(claimed_row.get("human_review_status"))
                if claimed_row
                else current_state.workflow.human_review_status.value
            )
            try:
                fresh_snap = app.get_state(cfg)
                if (
                    fresh_snap is None
                    or not fresh_snap.values
                    or not fresh_snap.interrupts
                ):
                    raise WorkflowConflictError(
                        f"Workflow thread '{thread_id}' is no longer paused at a human-review interrupt."
                    )
                fresh_state = graph_state_to_loan_case_state(fresh_snap.values)
                fresh_run_id = str(fresh_snap.values.get("run_id") or "")
                self._verify_persisted_dossier(fresh_state, fresh_snap.values)
                # Re-validate against latest claimed state and strip client-supplied identity fields
                prepared_review, _ = self._validate_and_build_human_review_event(
                    case_state=fresh_state,
                    resume_data=raw_sub,
                    run_id=fresh_run_id,
                    thread_id=thread_id,
                    reviewer_user=reviewer_user,
                    state_initiated_by_user_id=fresh_snap.values.get(
                        "initiated_by_user_id"
                    ),
                )
                sanitized_payload = dict(raw_sub)
                sanitized_payload["_trusted_server_auth"] = True
                sanitized_payload["_prepared_review_identity"] = {
                    "review_id": prepared_review.review_id,
                    "review_timestamp": prepared_review.review_timestamp.isoformat(),
                }
                sanitized_payload["reviewer_id"] = f"{uname} ({uid})"
                sanitized_payload["reviewer_user_id"] = uid
                sanitized_payload["reviewer_username"] = uname
                sanitized_payload["reviewer_role"] = role_enum.value
                raw_out = app.invoke(
                    Command(resume=sanitized_payload), cfg, durability="sync"
                )
            except Exception:
                if claimed_row is not None:
                    release_workflow_thread_resume_claim(
                        thread_id=thread_id,
                        workflow_status=str(
                            claimed_row.get("workflow_status")
                            or "awaiting_human_review"
                        ),
                        human_review_status=prior_rev_status,
                        db_path=self.state_db_path,
                    )
                raise

        run_id = str(raw_out.get("run_id") or "")
        return self._format_execution_result(
            raw_out=raw_out,
            thread_id=thread_id,
            run_id=run_id,
        )

    def reprocess_supplementary_documents(
        self,
        *,
        thread_id: str,
        actor_user: Optional[User] = None,
        return_to_pending: bool = False,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Trigger incremental supplementary document OCR/extraction and downstream workflow cycle."""
        if actor_user is None:
            raise InvalidHumanReviewResumeError(
                "Authenticated user is required to reprocess supplementary documents."
            )
        if not getattr(actor_user, "is_active", True) or getattr(
            actor_user, "is_locked", False
        ):
            raise InvalidHumanReviewResumeError(
                "Inactive or locked user cannot trigger workflow reprocessing."
            )
        uid = str(actor_user.user_id)
        uname = str(actor_user.username)
        role_enum = actor_user.role
        has_review_perm = check_permission(role_enum, Permission.REVIEW_SUBMIT_DECISION)
        has_init_perm = check_permission(role_enum, Permission.UNDERWRITING_INITIATE)
        if not (has_review_perm or has_init_perm):
            raise InvalidHumanReviewResumeError(
                f"Role '{role_enum.value}' is not authorized to trigger supplementary document reprocessing."
            )

        cfg = {"configurable": {"thread_id": thread_id}}
        with self._advancing_checkpoint(thread_id) as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            snap = app.get_state(cfg)
            if snap is None or not snap.values:
                raise WorkflowResumptionError(
                    f"No persisted checkpoint found for thread '{thread_id}'."
                )
            if self._pending_review_resume(cp, snap) is not None:
                raise WorkflowConflictError(
                    "An authorized review is already pending. Use workflow recovery."
                )

            current_state = graph_state_to_loan_case_state(snap.values)
            cur_wf = current_state.workflow.workflow_status
            cur_rev = current_state.workflow.human_review_status
            if (
                cur_wf
                in (
                    CaseWorkflowStatus.HUMAN_REVIEWED,
                    CaseWorkflowStatus.APPROVED,
                    CaseWorkflowStatus.REJECTED,
                    CaseWorkflowStatus.CORRECTED,
                )
                or cur_rev in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
                or not snap.interrupts
            ):
                raise WorkflowConflictError(
                    f"Workflow thread '{thread_id}' is finalized or not paused for supplementary reprocessing "
                    f"(workflow_status={cur_wf.value}, human_review_status={cur_rev.value})."
                )

            if role_enum == Role.LOAN_OFFICER:
                owner_id = snap.values.get("initiated_by_user_id")
                if owner_id and owner_id != uid:
                    raise InvalidHumanReviewResumeError(
                        "Access denied: loan officers can only reprocess supplementary documents for their own cases."
                    )
            self._verify_persisted_dossier(current_state, snap.values)

            try:
                claimed_row = claim_workflow_thread_for_resume(
                    thread_id=thread_id,
                    expected_human_review_status=cur_rev.value,
                    db_path=self.state_db_path,
                )
            except WorkflowThreadConflictError as exc:
                raise WorkflowConflictError(str(exc)) from exc

            prior_wf_status = (
                str(claimed_row.get("workflow_status")) if claimed_row else cur_wf.value
            )
            prior_rev_status = (
                str(claimed_row.get("human_review_status"))
                if claimed_row
                else cur_rev.value
            )
            reprocess_run_id = (
                f"RUN-{current_state.identity.application_id}-{uuid.uuid4().hex[:8]}"
            )
            try:
                fresh_snap = app.get_state(cfg)
                if (
                    fresh_snap is None
                    or not fresh_snap.values
                    or not fresh_snap.interrupts
                ):
                    raise WorkflowConflictError(
                        f"Workflow thread '{thread_id}' is no longer paused at a review interrupt."
                    )
                reason_clean = sanitize_untrusted_text(
                    reason or "Supplementary document evidence reprocessed", 240
                )
                reprocess_payload = {
                    "_trusted_reprocess_trigger": True,
                    "action": "SUPPLEMENTARY_REPROCESS",
                    "return_to_pending": bool(return_to_pending),
                    "reason": reason_clean,
                    "triggered_by_user_id": uid,
                    "triggered_by_username": uname,
                    "triggered_by_role": role_enum.value,
                    "reprocess_run_id": reprocess_run_id,
                }
                raw_out = app.invoke(
                    Command(resume=reprocess_payload), cfg, durability="sync"
                )
            except Exception:
                if claimed_row is not None:
                    release_workflow_thread_resume_claim(
                        thread_id=thread_id,
                        workflow_status=prior_wf_status,
                        human_review_status=prior_rev_status,
                        db_path=self.state_db_path,
                    )
                raise

        run_id = str(raw_out.get("run_id") or reprocess_run_id)
        formatted = self._format_execution_result(
            raw_out=raw_out,
            thread_id=thread_id,
            run_id=run_id,
        )
        # Ensure thread metadata never stays stuck in transient "resuming" state
        res_state: LoanCaseState = formatted["case_state"]
        self._persist_snapshot_safe(
            res_state,
            run_id=run_id,
            thread_id=thread_id,
            current_node=(
                "human_review_interrupt"
                if formatted["interrupted"]
                else "finalize_workflow"
            ),
            interrupt_reason=(
                (formatted.get("interrupt_payload") or {}).get(
                    "additional_info_request"
                )
                or (formatted.get("interrupt_payload") or {}).get(
                    "investigation_instructions"
                )
                or "Paused awaiting human review after supplementary reprocessing"
                if formatted["interrupted"]
                else None
            ),
            initiated_by_user_id=raw_out.get("initiated_by_user_id"),
            initiated_by_username=raw_out.get("initiated_by_username"),
            initiated_by_role=raw_out.get("initiated_by_role"),
        )
        return formatted

    def reconcile_document_conflict(
        self,
        *,
        thread_id: str,
        superseded_filename: str,
        corrective_filename: str,
        field_ids: Sequence[str],
        reason: str,
        actor_user: Optional[User] = None,
        return_to_pending: bool = False,
    ) -> Dict[str, Any]:
        """Explicitly reconcile a historical document conflict without deleting original evidence."""
        uid, uname, role_enum = self._resolve_authenticated_reviewer(actor_user)
        if not check_permission(role_enum, Permission.REVIEW_SUBMIT_DECISION):
            raise InvalidHumanReviewResumeError(
                f"Role '{role_enum.value}' lacks '{Permission.REVIEW_SUBMIT_DECISION.value}' to reconcile document conflicts."
            )
        reason_clean = scrub_and_mask_sensitive_text(str(reason or "").strip())
        if len(reason_clean) < 5:
            raise InvalidHumanReviewResumeError(
                "A clear reconciliation reason (at least 5 characters) is required."
            )
        sup_name = os.path.basename(str(superseded_filename or "").strip())
        corr_name = os.path.basename(str(corrective_filename or "").strip())
        clean_fields = [str(f).strip() for f in (field_ids or []) if str(f).strip()]
        if not clean_fields or not sup_name or not corr_name or sup_name == corr_name:
            raise InvalidHumanReviewResumeError(
                "Distinct superseded/corrective filenames and at least one conflicting field_id are required."
            )

        thread = get_workflow_thread(thread_id, db_path=self.state_db_path)
        if thread is None:
            raise WorkflowResumptionError(
                "Reconciliation requires a persisted workflow thread."
            )
        app_id = thread["application_id"]
        cfg = {"configurable": {"thread_id": thread_id}}
        try:
            with (
                lock_reconciliation(self.state_db_path, app_id),
                self._checkpointer_scope() as cp,
            ):
                app = self._graph_builder.compile(checkpointer=cp)
                snap = app.get_state(cfg)
                if not snap.values:
                    raise WorkflowResumptionError(
                        "Reconciliation checkpoint is unavailable."
                    )
                current_state = graph_state_to_loan_case_state(snap.values)
                if current_state.identity.application_id != app_id:
                    raise WorkflowConflictError(
                        "Reconciliation thread ownership changed."
                    )

                request_key = hashlib.sha256(
                    json.dumps(
                        [
                            thread_id,
                            uid,
                            sup_name,
                            corr_name,
                            sorted(set(clean_fields)),
                            reason_clean,
                            bool(return_to_pending),
                        ]
                    ).encode()
                ).hexdigest()
                matching = get_matching_reconciliation(self.state_db_path, request_key)
                if matching and matching["stage"] == "COMPLETE":
                    raise WorkflowConflictError(
                        f"Document reconciliation {matching['operation_id']} is already complete."
                    )
                if pending_document_reconciliation(
                    application_id=app_id, db_path=self.state_db_path
                ):
                    raise WorkflowConflictError(
                        "Document reconciliation is pending. Use workflow recovery."
                    )
                operation = self._prepare_conflict_reconciliation(
                    snap=snap,
                    app_id=app_id,
                    thread_id=thread_id,
                    uid=uid,
                    uname=uname,
                    role_enum=role_enum,
                    sup_name=sup_name,
                    corr_name=corr_name,
                    clean_fields=clean_fields,
                    reason_clean=reason_clean,
                    return_to_pending=return_to_pending,
                    request_key=request_key,
                )
                return self._advance_conflict_reconciliation(
                    app, cfg, operation, uid, recovering=False
                )
        except WorkflowThreadConflictError as exc:
            raise WorkflowConflictError(str(exc)) from exc
        except ReconciliationAuthorityError as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

    def _prepare_conflict_reconciliation(
        self,
        *,
        snap,
        app_id,
        thread_id,
        uid,
        uname,
        role_enum,
        sup_name,
        corr_name,
        clean_fields,
        reason_clean,
        return_to_pending,
        request_key,
    ):
        current_state = graph_state_to_loan_case_state(snap.values)
        cur_wf = current_state.workflow.workflow_status
        cur_rev = current_state.workflow.human_review_status
        if (
            cur_wf
            in (
                CaseWorkflowStatus.HUMAN_REVIEWED,
                CaseWorkflowStatus.APPROVED,
                CaseWorkflowStatus.REJECTED,
                CaseWorkflowStatus.CORRECTED,
            )
            or cur_rev in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
            or not snap.interrupts
        ):
            raise WorkflowConflictError(
                f"Workflow thread '{thread_id}' is finalized or not paused for conflict reconciliation."
            )

        # Maker-Checker: workflow/application initiator cannot resolve conflicts on own case
        submitted = get_submitted_application(app_id, db_path=self.state_db_path)
        for owner_id, op_desc in (
            (
                snap.values.get("initiated_by_user_id"),
                "reconcile conflicts on their own workflow initiation",
            ),
            (
                submitted.get("submitted_by_user_id") if submitted else None,
                "reconcile conflicts on their own submitted application",
            ),
        ):
            try:
                enforce_not_self_review(uid, owner_id, operation=op_desc)
            except MakerCheckerError as exc:
                raise InvalidHumanReviewResumeError(str(exc)) from exc

        manifest_rows = list_application_documents(app_id, db_path=self.state_db_path)
        by_name = {
            str(r.get("filename")): r for r in manifest_rows if r.get("filename")
        }
        sup_row = by_name.get(sup_name)
        corr_row = by_name.get(corr_name)
        if sup_row is None or corr_row is None:
            raise InvalidHumanReviewResumeError(
                f"Both '{sup_name}' and '{corr_name}' must exist in the persisted document manifest."
            )
        if str(corr_row.get("processing_status") or "").upper() != "PROCESSED":
            raise InvalidHumanReviewResumeError(
                f"Corrective document '{corr_name}' must be PROCESSED before resolving conflicts."
            )

        self._verify_persisted_dossier(current_state, snap.values)
        orig_sha = str(sup_row["sha256"])

        selected_hashes = {sup_name: orig_sha, corr_name: str(corr_row["sha256"])}
        fields_by_source = {}
        for reference in current_state.documents.document_references:
            if (
                reference.filename not in selected_hashes
                or reference.content_sha256 != selected_hashes[reference.filename]
            ):
                continue
            fields_by_source[reference.filename] = {
                name
                for key, extracted in reference.extracted_fields.items()
                if extracted.value is not None
                for name in (key, extracted.field_name)
            }
        for field_id in clean_fields:
            linked_fields = expand_reconciled_fields([field_id])
            if any(
                not linked_fields.intersection(fields_by_source.get(source, set()))
                for source in selected_hashes
            ):
                raise InvalidHumanReviewResumeError(
                    "Each reconciliation field must be supported by both selected documents."
                )

        for previous in current_state.verification.resolved_conflicts:
            if (
                previous.get("superseded_sha256") == orig_sha
                and previous.get("corrective_sha256") == corr_row["sha256"]
                and set(previous.get("reconciled_fields", ())) & set(clean_fields)
            ):
                raise WorkflowConflictError(
                    "These fields already have a recorded reconciliation for this evidence."
                )
        requested_fields = expand_reconciled_fields(clean_fields)
        if requested_fields.intersection(
            expand_reconciled_fields(corr_row.get("superseded_fields") or [])
        ):
            raise WorkflowConflictError(
                "Corrective evidence is already superseded for a requested field."
            )
        if requested_fields.intersection(
            expand_reconciled_fields(sup_row.get("superseded_fields") or [])
        ):
            raise WorkflowConflictError(
                "These fields already have a recorded reconciliation for this evidence."
            )
        if sup_row.get("superseded_by_filename") not in (None, "", corr_name):
            raise WorkflowConflictError(
                "This document already points to different corrective evidence."
            )
        checkpoint_id = snap.config["configurable"].get("checkpoint_id")
        if not checkpoint_id or len(snap.interrupts) != 1:
            raise WorkflowConflictError(
                "Reconciliation requires exactly one persisted review interrupt."
            )
        recon_run_id = f"RUN-{app_id}-{uuid.uuid4().hex[:8]}"
        operation_id = f"RECON-{uuid.uuid4().hex}"
        res_entry = {
            "resolution_id": operation_id,
            "case_id": current_state.identity.case_id,
            "application_id": app_id,
            "thread_id": thread_id,
            "run_id": recon_run_id,
            "field_id": clean_fields[0],
            "reconciled_fields": clean_fields,
            "superseded_filename": sup_name,
            "superseded_document_record_id": sup_row["document_record_id"],
            "superseded_sha256": orig_sha,
            "corrective_filename": corr_name,
            "corrective_document_record_id": corr_row["document_record_id"],
            "corrective_sha256": str(corr_row["sha256"]),
            "reviewer_user_id": uid,
            "reviewer_username": uname,
            "reviewer_role": role_enum.value,
            "action": "RESOLVE_DOCUMENT_CONFLICT",
            "reason": reason_clean,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        operation = {
            "operation_id": operation_id,
            "request_key": request_key,
            "anchor_checkpoint_id": checkpoint_id,
            "anchor_interrupt_id": snap.interrupts[0].id,
            "payload": {
                "_trusted_conflict_resolution_trigger": True,
                "action": "CONFLICT_RESOLUTION",
                "return_to_pending": bool(return_to_pending),
                "expected_review_status": (
                    ReviewStatus.PENDING.value
                    if return_to_pending
                    and cur_rev
                    in (
                        ReviewStatus.ADDITIONAL_INFO_REQUESTED,
                        ReviewStatus.INVESTIGATION_REQUIRED,
                    )
                    else cur_rev.value
                ),
                "superseded_filename": sup_name,
                "superseded_sha256": orig_sha,
                "corrective_filename": corr_name,
                "reconciled_fields": clean_fields,
                "resolution_entry": res_entry,
                "recon_run_id": recon_run_id,
            },
        }
        prepare_reconciliation(
            self.state_db_path, operation, snap.values["run_id"], cur_rev.value
        )
        return operation

    def _advance_conflict_reconciliation(
        self, app, cfg, operation: dict, actor_id: str, *, recovering: bool
    ) -> Dict[str, Any]:
        payload = operation["payload"]
        entry = payload["resolution_entry"]
        run_id = entry["run_id"]
        thread_id = entry["thread_id"]
        begin_reconciliation_dispatch(
            self.state_db_path, operation, actor_id, recovering=recovering
        )

        def inspect_checkpoint():
            snap = app.get_state(cfg)
            if not snap.values:
                raise WorkflowConflictError("Reconciliation checkpoint is unavailable.")
            checkpoint_id = snap.config["configurable"].get("checkpoint_id")
            state = graph_state_to_loan_case_state(snap.values)
            if state.identity.application_id != entry["application_id"]:
                raise WorkflowConflictError(
                    "Reconciliation checkpoint belongs to another case."
                )
            self._verify_persisted_dossier(
                state, snap.values, reconciliation_id=operation["operation_id"]
            )
            matches = [
                resolution
                for resolution in state.verification.resolved_conflicts
                if resolution.get("resolution_id") == operation["operation_id"]
            ]
            if matches and (matches != [entry] or snap.values.get("run_id") != run_id):
                raise WorkflowConflictError(
                    "Persisted reconciliation does not match its authorization."
                )
            return snap, checkpoint_id, bool(matches)

        snap, checkpoint_id, applied = inspect_checkpoint()
        if not applied:
            interrupt_id = operation["anchor_interrupt_id"]
            anchor = app.get_state(snap.config)
            if checkpoint_id != operation["anchor_checkpoint_id"] or [
                item.id for item in anchor.interrupts
            ] != [interrupt_id]:
                raise WorkflowConflictError(
                    "Reconciliation cannot establish the original review checkpoint."
                )
            command = (
                Command(resume={interrupt_id: payload}) if snap.interrupts else None
            )
            app.invoke(command, cfg, durability="sync")
        elif not snap.interrupts:
            # The live view may have consumed every task's pending writes without
            # a committed superstep. A normal continuation seals those writes.
            app.invoke(None, cfg, durability="sync")
        snap, checkpoint_id, applied = inspect_checkpoint()
        committed = app.get_state(snap.config)
        committed_state = graph_state_to_loan_case_state(committed.values)
        if (
            not applied
            or not checkpoint_id
            or len(snap.interrupts) != 1
            or snap.interrupts[0].id == operation["anchor_interrupt_id"]
            or entry not in committed_state.verification.resolved_conflicts
            or committed.values.get("run_id") != run_id
            or committed_state.workflow.human_review_status.value
            != payload["expected_review_status"]
            or committed_state.fraud_investigation.proof_of_fraud_claimed
            or committed_state.decision_reasoning.final_loan_execution_authorized
        ):
            raise WorkflowConflictError(
                "Reconciliation has not reached a durable human review checkpoint."
            )

        formatted = self._format_execution_result(
            raw_out={**snap.values, "__interrupt__": list(snap.interrupts)},
            thread_id=thread_id,
            run_id=run_id,
        )

        def persist_state(connection):
            self._persist_snapshot_safe(
                formatted["case_state"],
                run_id=run_id,
                thread_id=thread_id,
                current_node="human_review_interrupt",
                interrupt_reason="Paused awaiting human review after conflict reconciliation",
                initiated_by_user_id=snap.values.get("initiated_by_user_id"),
                initiated_by_username=snap.values.get("initiated_by_username"),
                initiated_by_role=snap.values.get("initiated_by_role"),
                connection=connection,
            )

        complete_reconciliation(
            self.state_db_path, operation, actor_id, checkpoint_id, persist_state
        )
        return formatted

    def recover_document_reconciliation(
        self, *, thread_id: str, actor_user: User
    ) -> Dict[str, Any]:
        actor_id, _, role = self._resolve_authenticated_reviewer(actor_user)
        if not check_permission(role, Permission.REVIEW_SUBMIT_DECISION):
            raise InvalidHumanReviewResumeError(
                "Reconciliation recovery requires Checker permission."
            )
        thread = get_workflow_thread(thread_id, db_path=self.state_db_path)
        if not thread:
            raise WorkflowResumptionError("Reconciliation thread is unavailable.")
        application_id = thread["application_id"]
        try:
            with (
                lock_reconciliation(self.state_db_path, application_id),
                self._checkpointer_scope() as cp,
            ):
                operation = pending_document_reconciliation(
                    application_id=application_id, db_path=self.state_db_path
                )
                if not operation or operation["thread_id"] != thread_id:
                    raise WorkflowConflictError(
                        "There is no pending reconciliation on this thread."
                    )
                operation["payload"] = json.loads(operation["payload_json"])
                app = self._graph_builder.compile(checkpointer=cp)
                cfg = {"configurable": {"thread_id": thread_id}}
                return self._advance_conflict_reconciliation(
                    app, cfg, operation, actor_id, recovering=True
                )
        except WorkflowThreadConflictError as exc:
            raise WorkflowConflictError(str(exc)) from exc
        except ReconciliationAuthorityError as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

    def execute_linked_correction(
        self,
        *,
        parent_thread_id: str,
        correction_submission: HumanReviewSubmission | Dict[str, Any],
        reviewer_user: Optional[User] = None,
        correction_thread_id: Optional[str] = None,
        correction_run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create an immutable, auditable linked correction workflow for a finalized decision.

        Original finalized checkpoints, workflow_threads, underwriting_runs, and
        human_review_events on `parent_thread_id` are never reopened or mutated.
        """
        uid, uname, role_enum = self._resolve_authenticated_reviewer(reviewer_user)
        try:
            enforce_correction_requires_supervisor(role_enum)
        except MakerCheckerError as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

        raw_sub: Dict[str, Any] = (
            correction_submission.model_dump()
            if isinstance(correction_submission, HumanReviewSubmission)
            else (
                dict(correction_submission)
                if isinstance(correction_submission, dict)
                else {}
            )
        )
        raw_sub["is_correction"] = True
        raw_sub["_trusted_server_auth"] = True
        raw_sub["reviewer_id"] = f"{uname} ({uid})"
        raw_sub["reviewer_user_id"] = uid
        raw_sub["reviewer_username"] = uname
        raw_sub["reviewer_role"] = role_enum.value

        if not bool(raw_sub.get("confirmed")):
            raise InvalidHumanReviewResumeError(
                "Explicit confirmation is required before recording a linked decision correction."
            )

        orig_cfg = {"configurable": {"thread_id": parent_thread_id}}
        with self._checkpointer_scope() as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            orig_snap = app.get_state(orig_cfg)
            if orig_snap is None or not orig_snap.values:
                raise WorkflowResumptionError(
                    f"No persisted checkpoint found for thread '{parent_thread_id}'."
                )
            orig_thread = get_workflow_thread(
                parent_thread_id, db_path=self.state_db_path
            )
            orig_state = graph_state_to_loan_case_state(orig_snap.values)
            orig_run_id = str(orig_snap.values.get("run_id") or "")
            finalized_wf = (
                CaseWorkflowStatus.HUMAN_REVIEWED,
                CaseWorkflowStatus.APPROVED,
                CaseWorkflowStatus.REJECTED,
                CaseWorkflowStatus.CORRECTED,
            )
            if (
                orig_snap.interrupts
                or orig_state.workflow.workflow_status not in finalized_wf
                or orig_state.workflow.human_review_status
                not in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
            ):
                raise WorkflowConflictError(
                    f"Workflow thread '{parent_thread_id}' is not finalized in APPROVED/REJECTED state; "
                    "submit review updates via /resume instead."
                )

            parent_review_id = str(raw_sub.get("parent_review_id") or "").strip()
            if not parent_review_id:
                raise InvalidHumanReviewResumeError(
                    "Linked decision correction requires parent_review_id referencing the prior review."
                )

            corr_tid = (
                correction_thread_id
                or f"{parent_thread_id}::corr-{uuid.uuid4().hex[:8]}"
            )
            corr_cfg = {"configurable": {"thread_id": corr_tid}}
            if cp.get_tuple(corr_cfg) is not None:
                raise WorkflowConflictError(
                    f"Linked correction checkpoint '{corr_tid}' already exists."
                )
            corr_rid = correction_run_id or f"RUN-CORR-{uuid.uuid4().hex[:10]}"

            corr_event, _ = self._validate_and_build_human_review_event(
                case_state=orig_state,
                resume_data=raw_sub,
                run_id=orig_run_id,
                thread_id=parent_thread_id,
                reviewer_user=reviewer_user,
                state_initiated_by_user_id=orig_snap.values.get("initiated_by_user_id"),
            )
            corr_event = corr_event.model_copy(
                update={
                    "source_run_id": corr_rid,
                    "original_pipeline_status": orig_state.workflow.workflow_status.value,
                }
            )

            self._verify_persisted_dossier(orig_state, orig_snap.values)

            # Atomically reserve linked-correction slot under BEGIN IMMEDIATE before checkpoint writes
            app_id = orig_state.identity.application_id
            orig_init_uid = orig_snap.values.get("initiated_by_user_id") or (
                orig_thread.get("initiated_by_user_id") if orig_thread else None
            )
            orig_init_uname = orig_snap.values.get("initiated_by_username") or (
                orig_thread.get("initiated_by_username") if orig_thread else None
            )
            orig_init_urole = orig_snap.values.get("initiated_by_role") or (
                orig_thread.get("initiated_by_role") if orig_thread else None
            )
            corr_reason_marker = f"Linked correction for thread={parent_thread_id} run={orig_run_id} review={parent_review_id}"
            try:
                claim_linked_correction_slot(
                    correction_thread_id=corr_tid,
                    case_id=orig_state.identity.case_id,
                    application_id=app_id,
                    correction_run_id=corr_rid,
                    parent_thread_id=parent_thread_id,
                    parent_review_id=parent_review_id,
                    human_review_status=corr_event.new_review_status.value,
                    interrupt_reason=corr_reason_marker,
                    checkpoint_db_path=self.checkpoint_db_path,
                    initiated_by_user_id=orig_init_uid,
                    initiated_by_username=orig_init_uname,
                    initiated_by_role=orig_init_urole,
                    db_path=self.state_db_path,
                )
            except WorkflowThreadConflictError as exc:
                raise WorkflowConflictError(str(exc)) from exc

            slot_persisted = False
            child_checkpoint_started = False
            try:
                # Check existing snapshots for duplicate parent_review_id as extra safeguard
                for existing_t in list_workflow_threads(
                    application_id=app_id, db_path=self.state_db_path
                ):
                    if str(existing_t.get("thread_id") or "") == corr_tid:
                        continue
                    t_snap = get_latest_case_state_snapshot(
                        thread_id=str(existing_t["thread_id"]),
                        db_path=self.state_db_path,
                    )
                    if t_snap is not None:
                        snap_state = LoanCaseState.from_json_str(t_snap.state_json)
                        if snap_state.workflow.parent_review_id == parent_review_id:
                            raise WorkflowConflictError(
                                f"Duplicate correction blocked: review '{parent_review_id}' already corrected by thread '{existing_t['thread_id']}'."
                            )

                now_utc = datetime.now(timezone.utc)
                is_terminal = corr_event.action in (
                    HumanReviewAction.APPROVE,
                    HumanReviewAction.REJECT,
                )
                corr_wf_status = (
                    CaseWorkflowStatus.CORRECTED
                    if is_terminal
                    else (
                        CaseWorkflowStatus.ESCALATED
                        if corr_event.action
                        in (
                            HumanReviewAction.REQUEST_ADDITIONAL_INFO,
                            HumanReviewAction.RETURN_FOR_INVESTIGATION,
                        )
                        else CaseWorkflowStatus.AWAITING_HUMAN_REVIEW
                    )
                )
                corr_events = [*orig_state.workflow.human_review_events, corr_event]
                corr_add_info_ev = list(orig_state.workflow.additional_info_evidence)
                corr_verification = self._apply_explicit_verified_fields(
                    case_state=orig_state,
                    review_event=corr_event,
                    verification=orig_state.verification.model_copy(deep=True),
                )
                if corr_event.additional_info_response:
                    corr_add_info_ev.append(
                        {
                            "application_id": app_id,
                            "thread_id": corr_tid,
                            "review_id": corr_event.review_id,
                            "recorded_by": corr_event.reviewer_username
                            or corr_event.reviewer_id,
                            "response_summary": corr_event.additional_info_response,
                            "recorded_at": corr_event.review_timestamp.isoformat(),
                            "verified": False,
                        }
                    )
                corr_dec = orig_state.decision_reasoning.model_copy(
                    update={
                        "human_review_required": True,
                        "final_loan_execution_authorized": False,
                    }
                )
                corr_fraud = orig_state.fraud_investigation.model_copy(
                    update={"proof_of_fraud_claimed": False}
                )
                corr_wf = orig_state.workflow.model_copy(
                    update={
                        "workflow_status": corr_wf_status,
                        "state_version": orig_state.workflow.state_version + 1,
                        "human_review_required": True,
                        "human_review_status": corr_event.new_review_status,
                        "human_review_events": corr_events,
                        "parent_thread_id": parent_thread_id,
                        "parent_run_id": orig_run_id,
                        "parent_review_id": parent_review_id,
                        "additional_info_evidence": corr_add_info_ev,
                        "last_transition_reason": f"linked_correction:{corr_event.action.value}",
                        "updated_at": now_utc,
                        "completed_at": now_utc if is_terminal else None,
                    }
                )
                corr_state = orig_state.model_copy(
                    update={
                        "workflow": corr_wf,
                        "decision_reasoning": corr_dec,
                        "verification": corr_verification,
                        "fraud_investigation": corr_fraud,
                    }
                )
                corr_graph_in = loan_case_state_to_graph_state(
                    corr_state,
                    run_id=corr_rid,
                    thread_id=corr_tid,
                    package_dir=orig_snap.values.get("package_dir"),
                    use_existing_documents=bool(
                        orig_snap.values.get("use_existing_documents")
                    ),
                    interrupt_on_review=True,
                    initiated_by_user_id=orig_init_uid,
                    initiated_by_username=orig_init_uname,
                    initiated_by_role=orig_init_urole,
                )
                corr_graph_in["last_review_action"] = corr_event.action.value
                corr_graph_in["routing_decisions"] = [
                    f"linked_correction:{parent_thread_id}->{corr_tid}"
                ]

                child_checkpoint_started = True
                if is_terminal:
                    app.update_state(
                        corr_cfg, corr_graph_in, as_node="finalize_workflow"
                    )
                    corr_snap = app.get_state(corr_cfg)
                    raw_out = dict(corr_snap.values)
                    node_label = "linked_correction"
                else:
                    app.update_state(
                        corr_cfg, corr_graph_in, as_node="underwriting_decision"
                    )
                    raw_out = app.invoke(None, corr_cfg)
                    node_label = "human_review_interrupt"

                run_begin_immediate(
                    self.state_db_path,
                    lambda connection: self._persist_snapshot_safe(
                        corr_state,
                        run_id=corr_rid,
                        thread_id=corr_tid,
                        current_node=node_label,
                        interrupt_reason=corr_reason_marker,
                        initiated_by_user_id=orig_init_uid,
                        initiated_by_username=orig_init_uname,
                        initiated_by_role=orig_init_urole,
                        connection=connection,
                    ),
                )
                slot_persisted = True
                self._audit_node_execution(
                    case_state=corr_state,
                    run_id=corr_rid,
                    thread_id=corr_tid,
                    node_name="linked_correction",
                    agent_id=AgentIdentifier.ORCHESTRATOR.value,
                    attempt_number=1,
                    meta=None,
                    status=AgentLifecycleStatus.COMPLETED,
                    routing_decision=f"linked_correction:{parent_thread_id}:{parent_review_id}->{corr_event.new_review_status.value}",
                )
            finally:
                if not slot_persisted:
                    uncommitted = get_workflow_thread(
                        corr_tid, db_path=self.state_db_path
                    )
                    if (
                        uncommitted is not None
                        and uncommitted["workflow_status"] == "correcting"
                    ):
                        if child_checkpoint_started:
                            cp.delete_thread(corr_tid)
                        release_linked_correction_slot(
                            correction_thread_id=corr_tid,
                            db_path=self.state_db_path,
                        )

        return self._format_execution_result(
            raw_out=raw_out,
            thread_id=corr_tid,
            run_id=corr_rid,
        )

    def recover(
        self, *, thread_id: str, restore_abandoned_claim: bool = False
    ) -> Dict[str, Any]:
        """Inspect and resume/recover an interrupted or crashed checkpointed workflow cleanly."""
        cfg = {"configurable": {"thread_id": thread_id}}
        with self._advancing_checkpoint(thread_id) as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            snap = app.get_state(cfg)
            if snap is None or not snap.values:
                raise WorkflowResumptionError(
                    f"Cannot recover unknown workflow thread '{thread_id}'."
                )
            state = graph_state_to_loan_case_state(snap.values)
            if pending_document_reconciliation(
                application_id=state.identity.application_id, db_path=self.state_db_path
            ):
                raise WorkflowConflictError(
                    "Document reconciliation requires authorized recovery."
                )
            # Completed tasks can have durable writes while the next checkpoint
            # is missing. LangGraph excludes those tasks from snap.next.
            saved_resume = self._pending_review_resume(cp, snap)
            if snap.interrupts or snap.tasks:
                self._verify_persisted_dossier(state, snap.values)
            if saved_resume is not None:
                raw_out = app.invoke(
                    Command(resume=saved_resume), cfg, durability="sync"
                )
            elif snap.interrupts:
                raw_out = {**snap.values, "__interrupt__": list(snap.interrupts)}
            elif not snap.tasks:
                raw_out = dict(snap.values)
            else:
                raw_out = app.invoke(None, cfg, durability="sync")
            result = self._format_execution_result(
                raw_out=raw_out,
                thread_id=thread_id,
                run_id=str(raw_out.get("run_id") or ""),
            )
            if restore_abandoned_claim:
                recovered = result["case_state"]
                workflow_status = (
                    self._waiting_workflow_status(recovered)
                    if result["interrupted"]
                    else recovered.workflow.workflow_status
                )
                release_workflow_thread_resume_claim(
                    thread_id=thread_id,
                    workflow_status=workflow_status.value,
                    human_review_status=recovered.workflow.human_review_status.value,
                    db_path=self.state_db_path,
                )
            return result

    def has_pending_execution(self, *, thread_id: str) -> bool:
        """Check for durable work that can advance without another review submission."""
        cfg = {"configurable": {"thread_id": thread_id}}
        with self._checkpointer_scope() as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            snap = app.get_state(cfg)
            return bool(snap and snap.tasks and not snap.interrupts)

    def get_state(self, *, thread_id: str) -> Optional[LoanCaseState]:
        """Retrieve current LoanCaseState from SQLite checkpoint (or latest snapshot)."""
        cfg = {"configurable": {"thread_id": thread_id}}
        with self._checkpointer_scope() as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            snap = app.get_state(cfg)
            if snap is not None and snap.values:
                case_state = graph_state_to_loan_case_state(snap.values)
                if pending_document_reconciliation(
                    application_id=case_state.identity.application_id,
                    db_path=self.state_db_path,
                ):
                    return None
                if snap.interrupts:
                    waiting_wf = self._waiting_workflow_status(case_state)
                    wf = case_state.workflow.model_copy(
                        update={
                            "workflow_status": waiting_wf,
                            "human_review_required": True,
                        }
                    )
                    case_state = case_state.model_copy(update={"workflow": wf})
                return case_state
        return None

    def get_checkpoint_history(self, *, thread_id: str) -> List[Dict[str, Any]]:
        """List saved checkpoint metadata chronologically for inspection without leaking secrets."""
        cfg = {"configurable": {"thread_id": thread_id}}
        with self._checkpointer_scope() as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            history: List[Dict[str, Any]] = []
            for snap in app.get_state_history(cfg):
                vals = snap.values or {}
                wf = vals.get("workflow")
                history.append(
                    {
                        "thread_id": thread_id,
                        "checkpoint_id": (
                            (snap.config.get("configurable") or {}).get("checkpoint_id")
                            if snap.config
                            else None
                        ),
                        "next_nodes": list(snap.next),
                        "interrupted": bool(snap.interrupts),
                        "workflow_status": (
                            wf.workflow_status.value
                            if isinstance(wf, WorkflowMetadataState)
                            else None
                        ),
                        "state_version": (
                            wf.state_version
                            if isinstance(wf, WorkflowMetadataState)
                            else None
                        ),
                        "created_at": snap.created_at,
                    }
                )
            return history

    def _format_execution_result(
        self,
        *,
        raw_out: Dict[str, Any],
        thread_id: str,
        run_id: str,
    ) -> Dict[str, Any]:
        case_state = graph_state_to_loan_case_state(raw_out)
        interrupts = raw_out.get("__interrupt__") or []
        if interrupts:
            waiting_wf = self._waiting_workflow_status(case_state)
            wf = case_state.workflow.model_copy(
                update={
                    "workflow_status": waiting_wf,
                    "human_review_required": True,
                }
            )
            case_state = case_state.model_copy(update={"workflow": wf})
        interrupt_val = (
            getattr(interrupts[0], "value", interrupts[0]) if interrupts else None
        )
        return {
            "thread_id": thread_id,
            "run_id": run_id or str(raw_out.get("run_id") or ""),
            "interrupted": bool(interrupts),
            "interrupt_payload": interrupt_val,
            "case_state": case_state,
            "routing_decisions": list(raw_out.get("routing_decisions") or []),
            "budget_summary": self.provider_manager.get_case_budget_summary(
                case_state.identity.application_id
            ),
        }

    def close(self) -> None:
        """Release cached provider adapter resources cleanly."""
        cache = getattr(self.provider_manager, "_adapter_cache", None)
        if isinstance(cache, dict):
            cache.clear()


__all__ = [
    "InvalidHumanReviewResumeError",
    "LangGraphUnderwritingOrchestrator",
    "WorkflowConflictError",
    "WorkflowResumptionError",
]
