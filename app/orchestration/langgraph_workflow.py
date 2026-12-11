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

import json
import os
import sqlite3
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from pydantic import ValidationError

from app.agents.decision_agent import UnderwritingDecisionAgent
from app.agents.document_agent import DocumentIntakeAgent
from app.agents.extraction_eval_agent import ExtractionEvaluationAgent
from app.agents.financial_agent import FinancialAnalysisAgent
from app.agents.fraud_agent import FraudInvestigationAgent
from app.agents.risk_agent import CreditRiskAgent
from app.agents.verification_agent import (
    VerificationAgent,
)
from app.auth.models import Role, User
from app.database.workflow_store import (
    WorkflowThreadConflictError,
    claim_workflow_thread_for_resume,
    get_agent_execution_audit_history,
    init_phase2d_tables,
    lock_workflow_progress,
    open_sqlite_connection,
    pending_document_reconciliation,
    release_workflow_thread_resume_claim,
    resolve_checkpoint_db_path,
    resolve_sqlite_db_path,
    save_agent_execution_audit,
    save_case_state_snapshot,
    upsert_workflow_thread,
)
from app.document_processing.dossier import (
    DossierIntegrityError,
)
from app.llm.exceptions import (
    scrub_sensitive_text,
)
from app.llm.provider_manager import ProviderManager
from app.llm.schemas import SpecialistProviderRoute, WorkflowProviderAudit
from app.orchestration.langgraph_common import (  # noqa: F401  (re-exported)
    _NON_RETRYABLE_EXC,
    _REVIEW_ACTION_PERMISSION_MAP,
    InvalidHumanReviewResumeError,
    WorkflowConflictError,
    WorkflowResumptionError,
)
from app.orchestration.langgraph_intake import DocumentIntakeMixin
from app.orchestration.langgraph_reconciliation import ReconciliationMixin
from app.orchestration.langgraph_review import HumanReviewMixin
from app.orchestration.langgraph_state import (
    UnderwritingGraphState,
    build_checkpoint_serializer,
    build_workflow_delta,
    graph_state_to_loan_case_state,
    loan_case_state_to_graph_state,
)
from app.orchestration.legacy_projection import _derive_document_verification_status
from app.schemas import (
    AgentExecutionAuditRecord,
    AgentExecutionMetadata,
    AgentIdentifier,
    AgentLifecycleStatus,
    AgentOutputContract,
    Applicant,
    CaseIdentity,
    CaseWorkflowStatus,
    HumanReviewAction,
    HumanReviewSubmission,
    LoanCaseState,
    WorkflowMetadataState,
)
from app.schemas.review import ReviewStatus
from app.utils.helpers import get_logger
from config.settings import RETIRED_LLM_PROVIDER, Settings, get_settings

logger = get_logger(__name__)


class LangGraphUnderwritingOrchestrator(
    DocumentIntakeMixin, HumanReviewMixin, ReconciliationMixin
):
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
            else list(raw.values())
            if isinstance(raw, dict)
            else []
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
