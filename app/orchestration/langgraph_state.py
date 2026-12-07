"""Typed LangGraph state contract, deterministic parallel reducers, and strict msgpack serializer.

Uses existing Pydantic `LoanCaseState` (schema v2.0.0) as the canonical shared state model
without introducing a competing state format or persisting raw PDF text, prompts, or secrets.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Annotated, Any, Dict, List, Optional, Tuple, TypedDict

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

import app.schemas as schemas_pkg
from app.document_processing.security import (
    mask_sensitive_text,
    strip_filesystem_paths,
)
from app.llm.exceptions import scrub_sensitive_text
from app.schemas import (
    AgentExecutionMetadata,
    AgentLifecycleStatus,
    Applicant,
    CaseIdentity,
    CaseWorkflowStatus,
    CreditRiskState,
    DecisionReasoningState,
    DocumentProcessingState,
    FinancialAnalysisState,
    FraudInvestigationState,
    HumanReviewEvent,
    LoanCaseState,
    VerificationState,
    WorkflowMetadataState,
)
from app.schemas.review import ReviewStatus

_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b")


def scrub_and_mask_sensitive_text(text: Optional[str]) -> str:
    """Redact API keys, Bearer tokens, paths, SSNs, emails, phones, and account/ID digits."""
    if not text:
        return ""
    cleaned = scrub_sensitive_text(str(text))
    cleaned = strip_filesystem_paths(cleaned)
    cleaned = _SSN_RE.sub(lambda m: f"***-**-{m.group(0)[-4:]}", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    return mask_sensitive_text(cleaned)


def _merge_str_list(left: Optional[List[str]], right: Optional[List[str]]) -> List[str]:
    """Deterministically concatenate and deduplicate string lists in encounter order."""
    merged: List[str] = []
    seen: set[str] = set()
    for seq in (left or [], right or []):
        for item in seq:
            s = str(item)
            if s not in seen:
                seen.add(s)
                merged.append(s)
    return merged


def _merge_optional_str(left: Optional[str], right: Optional[str]) -> Optional[str]:
    """Deterministic last-non-empty merge for correlation scalars on parallel fan-out."""
    return right if right is not None else left


def _merge_workflow_metadata(
    left: Optional[WorkflowMetadataState], right: Optional[WorkflowMetadataState]
) -> WorkflowMetadataState:
    """Safely merge concurrent specialist WorkflowMetadataState deltas without losing telemetry.

    - Preserves per-agent `agent_execution_statuses` without parallel branches clobbering siblings.
    - Deduplicates append-only `execution_history` entries by `(execution_id, agent_id, attempt_number)`.
    - Accumulates `errors`, `fallback_events`, and `human_review_events` deterministically.
    - Enforces human_review_required=True and advances `state_version` cleanly.
    """
    if left is None and right is None:
        return WorkflowMetadataState()
    if left is None:
        assert right is not None
        return right.model_copy(deep=True)
    if right is None:
        return left.model_copy(deep=True)

    merged_statuses: Dict[str, AgentExecutionMetadata] = dict(
        left.agent_execution_statuses
    )
    for agent_key, meta in right.agent_execution_statuses.items():
        prev = merged_statuses.get(agent_key)
        if prev is None:
            merged_statuses[agent_key] = meta.model_copy(deep=True)
            continue
        # Prefer newer timestamp/execution_id or higher attempt on same key
        prev_ts = prev.completed_at or prev.started_at
        new_ts = meta.completed_at or meta.started_at
        if (
            meta.execution_id != prev.execution_id
            or meta.attempt_number >= prev.attempt_number
            or (new_ts is not None and (prev_ts is None or new_ts >= prev_ts))
        ):
            merged_statuses[agent_key] = meta.model_copy(deep=True)

    history_by_key: Dict[Tuple[str, str, int], AgentExecutionMetadata] = {}
    ordered_hist_keys: List[Tuple[str, str, int]] = []
    for rec in [*left.execution_history, *right.execution_history]:
        hkey = (rec.execution_id, rec.agent_id.value, int(rec.attempt_number))
        if hkey not in history_by_key:
            ordered_hist_keys.append(hkey)
        history_by_key[hkey] = rec.model_copy(deep=True)
    merged_history = [history_by_key[k] for k in ordered_hist_keys]

    merged_errors = _merge_str_list(left.errors, right.errors)

    merged_retries: Dict[str, int] = dict(left.retries_by_agent)
    for k, cnt in right.retries_by_agent.items():
        merged_retries[k] = max(int(merged_retries.get(k, 0)), int(cnt))

    seen_fb: set[str] = set()
    merged_fallbacks: List[Dict[str, Any]] = []
    for ev in [*left.fallback_events, *right.fallback_events]:
        sig = str(sorted(ev.items()))
        if sig not in seen_fb:
            seen_fb.add(sig)
            merged_fallbacks.append(dict(ev))

    left_review_ids = {rev.review_id for rev in left.human_review_events}
    new_review_added = any(
        rev.review_id not in left_review_ids for rev in right.human_review_events
    )

    review_by_id: Dict[str, HumanReviewEvent] = {}
    ordered_rev_ids: List[str] = []
    for rev in [*left.human_review_events, *right.human_review_events]:
        if rev.review_id not in review_by_id:
            ordered_rev_ids.append(rev.review_id)
        review_by_id[rev.review_id] = rev.model_copy(deep=True)
    merged_reviews = [review_by_id[rid] for rid in ordered_rev_ids]

    wf_status_rank = {
        CaseWorkflowStatus.CREATED: 0,
        CaseWorkflowStatus.INTAKE_COMPLETE: 1,
        CaseWorkflowStatus.EVALUATING: 2,
        CaseWorkflowStatus.PARTIAL_COMPLETE: 3,
        CaseWorkflowStatus.AWAITING_HUMAN_REVIEW: 4,
        CaseWorkflowStatus.ESCALATED: 5,
        CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION: 5,
        CaseWorkflowStatus.HUMAN_REVIEWED: 6,
        CaseWorkflowStatus.APPROVED: 6,
        CaseWorkflowStatus.REJECTED: 6,
        CaseWorkflowStatus.CORRECTED: 7,
        CaseWorkflowStatus.FAILED: 8,
    }
    if new_review_added or right.workflow_status == CaseWorkflowStatus.CORRECTED:
        wf_status = right.workflow_status
        rev_status = right.human_review_status
    elif "reprocessing_cycle" in str(right.last_transition_reason or ""):
        wf_status = right.workflow_status
        rev_status = (
            right.human_review_status
            if (
                right.human_review_status != ReviewStatus.PENDING
                or "reset_to_pending" in str(right.last_transition_reason or "")
                or "return_to_pending" in str(right.last_transition_reason or "")
            )
            else left.human_review_status
        )
    else:
        wf_status = (
            right.workflow_status
            if wf_status_rank.get(right.workflow_status, 0)
            >= wf_status_rank.get(left.workflow_status, 0)
            else left.workflow_status
        )
        rev_status = (
            right.human_review_status
            if right.human_review_status != ReviewStatus.PENDING
            else left.human_review_status
        )

    merged_corr_threads = _merge_str_list(
        left.correction_thread_ids, right.correction_thread_ids
    )
    seen_ev_sig: set[str] = set()
    merged_add_evidence: List[Dict[str, Any]] = []
    for item in [*left.additional_info_evidence, *right.additional_info_evidence]:
        sig = str(sorted(item.items()))
        if sig not in seen_ev_sig:
            seen_ev_sig.add(sig)
            merged_add_evidence.append(dict(item))

    next_version = max(left.state_version, right.state_version)
    if right.agent_execution_statuses or right.execution_history or new_review_added:
        next_version = max(next_version, left.state_version + 1)

    supp_candidates = [
        dt
        for dt in (
            left.last_supplementary_reprocess_at,
            right.last_supplementary_reprocess_at,
        )
        if dt is not None
    ]
    merged_supp_at = max(supp_candidates) if supp_candidates else None

    return WorkflowMetadataState(
        workflow_status=wf_status,
        state_version=next_version,
        agent_execution_statuses=merged_statuses,
        execution_history=merged_history,
        errors=merged_errors,
        retries_by_agent=merged_retries,
        provider=right.provider or left.provider,
        model=right.model or left.model,
        provider_routing=right.provider_routing or left.provider_routing,
        fallback_events=merged_fallbacks,
        human_review_required=True,
        human_review_status=rev_status,
        human_review_events=merged_reviews,
        parent_thread_id=right.parent_thread_id or left.parent_thread_id,
        parent_run_id=right.parent_run_id or left.parent_run_id,
        parent_review_id=right.parent_review_id or left.parent_review_id,
        correction_thread_ids=merged_corr_threads,
        additional_info_evidence=merged_add_evidence,
        last_supplementary_reprocess_at=merged_supp_at,
        last_transition_reason=right.last_transition_reason
        or left.last_transition_reason,
        started_at=min(left.started_at, right.started_at),
        updated_at=datetime.now(timezone.utc),
        completed_at=right.completed_at or left.completed_at,
    )


class UnderwritingGraphState(TypedDict, total=False):
    """Typed LangGraph state wrapping canonical LoanCaseState sections with parallel-safe reducers.

    Invariant: Parallel branches update ONLY their own domain key + reduced `workflow`/`routing_decisions`,
    making concurrent mutation of sibling domain sections structurally impossible in LangGraph.
    """

    identity: CaseIdentity
    applicant_profile: Optional[Applicant]
    documents: DocumentProcessingState
    verification: VerificationState
    financial_analysis: FinancialAnalysisState
    fraud_investigation: FraudInvestigationState
    credit_risk: CreditRiskState
    decision_reasoning: DecisionReasoningState
    workflow: Annotated[WorkflowMetadataState, _merge_workflow_metadata]

    # Orchestration correlation & routing controls (non-duplicative metadata)
    run_id: str
    thread_id: str
    package_dir: Optional[str]
    use_existing_documents: bool
    interrupt_on_review: bool
    initiated_by_user_id: Annotated[Optional[str], _merge_optional_str]
    initiated_by_username: Annotated[Optional[str], _merge_optional_str]
    initiated_by_role: Annotated[Optional[str], _merge_optional_str]
    last_review_action: Optional[str]
    review_interrupt_payload: Optional[Dict[str, Any]]
    reprocess_affected_agents: Optional[List[str]]
    supplementary_reprocess_at: Optional[str]
    reprocess_preserve_review_status: bool
    supplementary_reprocess_requested: bool
    routing_decisions: Annotated[List[str], _merge_str_list]


def _clean_optional_str(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    cleaned = str(val).strip()
    return cleaned if cleaned else None


def loan_case_state_to_graph_state(
    state: LoanCaseState,
    *,
    run_id: str,
    thread_id: str,
    package_dir: Optional[str] = None,
    use_existing_documents: bool = False,
    interrupt_on_review: bool = True,
    initiated_by_user_id: Optional[str] = None,
    initiated_by_username: Optional[str] = None,
    initiated_by_role: Optional[str] = None,
) -> UnderwritingGraphState:
    """Convert canonical Pydantic LoanCaseState into typed LangGraph state."""
    norm_role = _clean_optional_str(initiated_by_role)
    if norm_role is not None:
        norm_role = norm_role.upper()
    return UnderwritingGraphState(
        identity=state.identity.model_copy(deep=True),
        applicant_profile=(
            state.applicant_profile.model_copy(deep=True)
            if state.applicant_profile is not None
            else None
        ),
        documents=state.documents.model_copy(deep=True),
        verification=state.verification.model_copy(deep=True),
        financial_analysis=state.financial_analysis.model_copy(deep=True),
        fraud_investigation=state.fraud_investigation.model_copy(deep=True),
        credit_risk=state.credit_risk.model_copy(deep=True),
        decision_reasoning=state.decision_reasoning.model_copy(deep=True),
        workflow=state.workflow.model_copy(deep=True),
        run_id=run_id,
        thread_id=thread_id,
        package_dir=package_dir,
        use_existing_documents=use_existing_documents,
        interrupt_on_review=interrupt_on_review,
        initiated_by_user_id=_clean_optional_str(initiated_by_user_id),
        initiated_by_username=_clean_optional_str(initiated_by_username),
        initiated_by_role=norm_role,
        last_review_action=None,
        review_interrupt_payload=None,
        reprocess_affected_agents=None,
        supplementary_reprocess_at=None,
        reprocess_preserve_review_status=False,
        supplementary_reprocess_requested=False,
        routing_decisions=[],
    )


def graph_state_to_loan_case_state(
    graph_state: UnderwritingGraphState,
) -> LoanCaseState:
    """Reassemble and strictly validate canonical LoanCaseState from LangGraph channels."""
    return LoanCaseState(
        identity=graph_state["identity"],
        applicant_profile=graph_state.get("applicant_profile"),
        documents=graph_state.get("documents", DocumentProcessingState()),
        verification=graph_state.get("verification", VerificationState()),
        financial_analysis=graph_state.get(
            "financial_analysis", FinancialAnalysisState()
        ),
        fraud_investigation=graph_state.get(
            "fraud_investigation", FraudInvestigationState()
        ),
        credit_risk=graph_state.get("credit_risk", CreditRiskState()),
        decision_reasoning=graph_state.get(
            "decision_reasoning", DecisionReasoningState()
        ),
        workflow=graph_state.get("workflow", WorkflowMetadataState()),
    )


def build_workflow_delta(
    updated: LoanCaseState,
    *,
    agent_key: str,
    status: Optional[AgentLifecycleStatus] = None,
) -> WorkflowMetadataState:
    """Extract only the owning agent's execution metadata into a clean workflow reducer delta."""
    meta = updated.workflow.agent_execution_statuses.get(agent_key)
    statuses = {agent_key: meta} if meta is not None else {}
    history = [meta] if meta is not None else []
    errors = list(updated.workflow.errors)
    if status == AgentLifecycleStatus.FAILED and meta and meta.error_message:
        if meta.error_message not in errors:
            errors.append(meta.error_message)

    return WorkflowMetadataState(
        workflow_status=updated.workflow.workflow_status,
        state_version=updated.workflow.state_version,
        agent_execution_statuses=statuses,
        execution_history=history,
        errors=errors,
        retries_by_agent=dict(updated.workflow.retries_by_agent),
        provider=meta.provider if meta and meta.provider else updated.workflow.provider,
        model=meta.model if meta and meta.model else updated.workflow.model,
        fallback_events=list(updated.workflow.fallback_events),
        human_review_required=True,
        human_review_status=updated.workflow.human_review_status,
        human_review_events=list(updated.workflow.human_review_events),
        parent_thread_id=updated.workflow.parent_thread_id,
        parent_run_id=updated.workflow.parent_run_id,
        parent_review_id=updated.workflow.parent_review_id,
        correction_thread_ids=list(updated.workflow.correction_thread_ids),
        additional_info_evidence=list(updated.workflow.additional_info_evidence),
        last_supplementary_reprocess_at=updated.workflow.last_supplementary_reprocess_at,
        last_transition_reason=updated.workflow.last_transition_reason,
        started_at=updated.workflow.started_at,
        updated_at=datetime.now(timezone.utc),
        completed_at=updated.workflow.completed_at,
    )


def build_allowed_msgpack_modules() -> List[Tuple[str, str]]:
    """Collect explicit `(module, class_name)` allowlist for strict LangGraph SqliteSaver serde."""
    schema_modules = (
        schemas_pkg.agent_contracts,
        schemas_pkg.anomaly,
        schemas_pkg.applicant,
        schemas_pkg.case_state,
        schemas_pkg.decision,
        schemas_pkg.persistence,
        schemas_pkg.provenance,
        schemas_pkg.review,
        schemas_pkg.underwriting,
    )
    allowed: List[Tuple[str, str]] = []
    seen: set[Tuple[str, str]] = set()
    for mod in schema_modules:
        for attr in dir(mod):
            obj = getattr(mod, attr)
            if isinstance(obj, type):
                pair = (obj.__module__, obj.__name__)
                if pair not in seen:
                    seen.add(pair)
                    allowed.append(pair)
    return sorted(allowed)


def build_checkpoint_serializer() -> JsonPlusSerializer:
    """Create strict msgpack JsonPlusSerializer allowlisting only canonical app.schemas types."""
    return JsonPlusSerializer(allowed_msgpack_modules=build_allowed_msgpack_modules())


__all__ = [
    "UnderwritingGraphState",
    "build_allowed_msgpack_modules",
    "build_checkpoint_serializer",
    "build_workflow_delta",
    "graph_state_to_loan_case_state",
    "loan_case_state_to_graph_state",
]
