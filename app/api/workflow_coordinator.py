"""Authoritative backend coordinator for FastAPI workflow operations and unified review routing.

Shared by `/api/v1/workflows/*` and LangGraph-backed `POST /api/v1/reviews/submit` calls so
authentication, RBAC, Loan Officer ownership, Maker-Checker rules, concurrency locking,
retry-safe legacy synchronization, and privacy masking share a single code path.
"""

from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status

from app.agents.base import (
    reconstruct_document_package_from_state,
    resolve_document_fields_by_ref,
)
from app.api.routes import documents as documents_route
from app.api.workflow_schemas import (
    BudgetReservationSummaryResponse,
    DocumentConflictResolutionRequest,
    SafeAdvisorySummaryItem,
    SafeAnomalyFlagSummary,
    SafeCreditRiskSummary,
    SafeDocumentFieldSummary,
    SafeDocumentPackageSummary,
    SafeDocumentReferenceView,
    SafeEligibilityRuleSummary,
    SafeEligibilitySummary,
    SafeExecutionHistoryEntry,
    SafeFraudSummary,
    SafeInterruptSummary,
    SafeReviewEventSummary,
    SafeTimelineEvent,
    WorkflowBudgetSummaryResponse,
    WorkflowCorrectionRequest,
    WorkflowExecutionResponse,
    WorkflowHistoryResponse,
    WorkflowReprocessRequest,
    WorkflowResumeRequest,
    WorkflowSafeStateSummary,
    WorkflowStartRequest,
    WorkflowStateResponse,
    WorkflowThreadListResponse,
    WorkflowThreadSummaryResponse,
)
from app.auth.models import User
from app.auth.permissions import (
    MakerCheckerError,
    Permission,
    check_permission,
    enforce_correction_requires_supervisor,
    enforce_not_self_review,
)
from app.database.applications import get_submitted_application
from app.database.audit import (
    _SENSITIVE_FIELD_NAMES,
    _mask_field_display,
    get_audit_run_by_id,
)
from app.database.reviews import get_review_history_for_run
from app.database.workflow_store import (
    WorkflowThreadConflictError,
    claim_workflow_thread_for_recovery,
    get_workflow_thread,
    list_application_documents,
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
    _derive_document_verification_status,
    _scrub_dict_list,
    _scrub_value,
    confidence_to_pct,
)
from app.orchestration.orchestrator import UnderwritingOrchestrator
from app.orchestration.service import (
    UnderwritingWorkflowService,
    WorkflowExecutionResult,
)
from app.schemas.agent_contracts import AgentLifecycleStatus
from app.schemas.applicant import Applicant
from app.schemas.case_state import LoanCaseState
from app.schemas.provenance import EvidenceSourceType
from app.schemas.review import HumanReviewAction, ReviewStatus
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
_FINALIZED_THREAD_STATUSES = frozenset(
    {"human_reviewed", "approved", "rejected", "corrected", "completed"}
)
_INFLIGHT_LOCK_STATUSES = frozenset({"resuming", "recovering"})


def _mask_person_name(name: Optional[str]) -> Optional[str]:
    """Mask each token of a person name while preserving the leading character."""
    if not name:
        return None
    cleaned = scrub_and_mask_sensitive_text(str(name).strip())
    if not cleaned:
        return None
    masked_tokens: List[str] = []
    for token in cleaned.split():
        if len(token) <= 1:
            masked_tokens.append("*")
        elif len(token) == 2:
            masked_tokens.append(f"{token[0]}*")
        else:
            masked_tokens.append(f"{token[0]}{'*' * (len(token) - 1)}")
    return " ".join(masked_tokens)


def _scrub_list(items: Optional[List[Any]]) -> List[str]:
    return [scrub_and_mask_sensitive_text(str(item)) for item in (items or [])]


def _find_submitted_application(
    application_id: str, workflow_service: UnderwritingWorkflowService
) -> Optional[Dict[str, Any]]:
    submitted = get_submitted_application(application_id)
    if submitted is None and workflow_service.state_db_path:
        try:
            submitted = get_submitted_application(
                application_id, db_path=workflow_service.state_db_path
            )
        except Exception:
            submitted = None
    return submitted


def _find_audit_run(
    run_id: str, workflow_service: UnderwritingWorkflowService
) -> Optional[Dict[str, Any]]:
    if not run_id:
        return None
    run_row = get_audit_run_by_id(run_id)
    if run_row is None and workflow_service.state_db_path:
        try:
            run_row = get_audit_run_by_id(
                run_id, db_path=workflow_service.state_db_path
            )
        except Exception:
            run_row = None
    return run_row


def _find_legacy_reviews_for_run(
    run_id: str, workflow_service: UnderwritingWorkflowService
) -> List[Dict[str, Any]]:
    if not run_id:
        return []
    db_path = workflow_service.state_db_path
    try:
        rows = (
            get_review_history_for_run(run_id, db_path=db_path)
            if db_path
            else get_review_history_for_run(run_id)
        )
        if rows or not db_path:
            return rows
    except Exception:
        pass
    try:
        return get_review_history_for_run(run_id)
    except Exception:
        return []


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


def build_thread_summary(
    row: Dict[str, Any],
    *,
    workflow_service: Optional[UnderwritingWorkflowService] = None,
) -> WorkflowThreadSummaryResponse:
    """Convert raw workflow_threads dict into allowlisted, masked summary contract."""
    raw_reason = row.get("interrupt_reason")
    wf_status = str(row["workflow_status"])
    explicit_legacy_run = row.get("legacy_run_id")
    synced = bool(row.get("legacy_projection_synced"))
    sync_status = "SYNCED" if synced and explicit_legacy_run else "NOT_APPLICABLE"
    recoverable = False
    if workflow_service is not None:
        synced, recoverable, sync_status = compute_legacy_sync_state(
            workflow_service,
            run_id=row.get("latest_run_id"),
            workflow_status=wf_status,
            explicit_legacy_run_id=explicit_legacy_run,
        )
    return WorkflowThreadSummaryResponse(
        thread_id=str(row["thread_id"]),
        case_id=str(row["case_id"]),
        application_id=str(row["application_id"]),
        latest_run_id=row.get("latest_run_id"),
        workflow_status=wf_status,
        human_review_status=str(row["human_review_status"]),
        current_node=row.get("current_node"),
        interrupt_reason=(
            scrub_and_mask_sensitive_text(str(raw_reason)) if raw_reason else None
        ),
        initiated_by_user_id=row.get("initiated_by_user_id"),
        initiated_by_username=row.get("initiated_by_username"),
        initiated_by_role=row.get("initiated_by_role"),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
        parent_thread_id=row.get("parent_thread_id"),
        reconciliation_pending=bool(row.get("reconciliation_pending")),
        legacy_projection_synced=synced,
        legacy_sync_recoverable=recoverable,
        legacy_sync_status=sync_status,
    )


def build_budget_summary_response(
    raw_budget: Dict[str, Any],
    workflow_service: UnderwritingWorkflowService,
) -> WorkflowBudgetSummaryResponse:
    """Project raw SQLite budget telemetry into a credential-free API summary."""
    reservations_raw = list(raw_budget.get("reservations") or [])
    reservations: List[BudgetReservationSummaryResponse] = []
    total_in = 0
    total_out = 0
    total_tok = 0

    for item in reservations_raw:
        in_tok = item.get("actual_input_tokens")
        out_tok = item.get("actual_output_tokens")
        tot_tok = item.get("actual_total_tokens")
        if in_tok is not None:
            total_in += int(in_tok)
        if out_tok is not None:
            total_out += int(out_tok)
        if tot_tok is not None:
            total_tok += int(tot_tok)
        elif in_tok is not None or out_tok is not None:
            total_tok += int(in_tok or 0) + int(out_tok or 0)

        reservations.append(
            BudgetReservationSummaryResponse(
                reservation_id=str(item.get("reservation_id") or ""),
                provider=str(item.get("provider") or ""),
                model=str(item.get("model") or ""),
                status=str(item.get("status") or ""),
                is_fallback=bool(item.get("is_fallback", False)),
                estimated_input_tokens=item.get("estimated_input_tokens"),
                estimated_output_tokens=item.get("estimated_output_tokens"),
                actual_input_tokens=in_tok,
                actual_output_tokens=out_tok,
                actual_total_tokens=tot_tok,
                reserved_cost_usd=float(item.get("reserved_cost_usd") or 0.0),
                settled_cost_usd=(
                    float(item["settled_cost_usd"])
                    if item.get("settled_cost_usd") is not None
                    else None
                ),
                cost_basis=str(item.get("cost_basis") or "UNAVAILABLE"),
                error_code=item.get("error_code"),
                created_at=item.get("created_at"),
                settled_at=item.get("settled_at"),
            )
        )

    settings = workflow_service.settings
    active_calls = int(raw_budget.get("active_calls") or 0)
    committed_cost = float(raw_budget.get("committed_total_usd") or 0.0)
    max_calls = getattr(settings, "llm_max_calls_per_case", None)
    max_cost = getattr(settings, "llm_max_estimated_cost_per_case", None)

    if max_calls is not None and active_calls >= int(max_calls):
        budget_status = "CALL_LIMIT_REACHED"
    elif max_cost is not None and committed_cost >= float(max_cost):
        budget_status = "COST_LIMIT_REACHED"
    elif active_calls > 0:
        budget_status = "WITHIN_BUDGET"
    else:
        budget_status = "NO_ACTIVITY"

    return WorkflowBudgetSummaryResponse(
        application_id=str(raw_budget.get("application_id") or ""),
        active_calls=active_calls,
        total_input_tokens=total_in,
        total_output_tokens=total_out,
        total_tokens=total_tok,
        reserved_open_usd=float(raw_budget.get("reserved_open_usd") or 0.0),
        settled_total_usd=float(raw_budget.get("settled_total_usd") or 0.0),
        committed_total_usd=committed_cost,
        max_calls_per_case=max_calls,
        max_estimated_cost_per_case=max_cost,
        budget_status=budget_status,
        reservations=reservations,
    )


def _build_safe_interrupt_summary(
    raw: Optional[Dict[str, Any]],
) -> Optional[SafeInterruptSummary]:
    if not raw:
        return None
    return SafeInterruptSummary(
        application_id=str(raw.get("application_id") or ""),
        case_id=str(raw.get("case_id") or ""),
        thread_id=str(raw.get("thread_id") or ""),
        run_id=str(raw.get("run_id") or ""),
        workflow_status=raw.get("workflow_status"),
        human_review_status=raw.get("human_review_status"),
        escalation_substatus=raw.get("escalation_substatus"),
        ai_recommendation=raw.get("ai_recommendation"),
        core_decision=raw.get("core_decision"),
        human_review_required=True,
        final_loan_execution_authorized=False,
        proof_of_fraud_claimed=False,
        additional_info_request=(
            scrub_and_mask_sensitive_text(str(raw["additional_info_request"]))
            if raw.get("additional_info_request")
            else None
        ),
        investigation_instructions=(
            scrub_and_mask_sensitive_text(str(raw["investigation_instructions"]))
            if raw.get("investigation_instructions")
            else None
        ),
        outstanding_review_requirements=_scrub_list(
            raw.get("outstanding_review_requirements")
        ),
        discrepancies=_scrub_list(raw.get("discrepancies")),
        fraud_concerns=_scrub_list(raw.get("fraud_concerns")),
        missing_documents=[str(d) for d in (raw.get("missing_documents") or [])],
    )


def _build_safe_review_summary(ev: Any) -> SafeReviewEventSummary:
    if isinstance(ev, dict):
        return SafeReviewEventSummary(
            review_id=str(ev.get("review_id") or ""),
            source_run_id=str(ev.get("source_run_id") or ""),
            application_id=str(ev.get("application_id") or ""),
            action=str(ev.get("action") or ""),
            human_decision=ev.get("human_decision"),
            reviewer_id=str(ev.get("reviewer_id") or ""),
            reviewer_user_id=ev.get("reviewer_user_id"),
            reviewer_username=ev.get("reviewer_username"),
            reviewer_role=ev.get("reviewer_role"),
            previous_review_status=str(ev.get("previous_review_status") or "PENDING"),
            new_review_status=str(ev.get("new_review_status") or "PENDING"),
            decision_reason=scrub_and_mask_sensitive_text(
                str(ev.get("decision_reason") or "")
            ),
            comments=(
                scrub_and_mask_sensitive_text(str(ev["comments"]))
                if ev.get("comments")
                else None
            ),
            additional_info_request=(
                scrub_and_mask_sensitive_text(str(ev["additional_info_request"]))
                if ev.get("additional_info_request")
                else None
            ),
            additional_info_response=(
                scrub_and_mask_sensitive_text(str(ev["additional_info_response"]))
                if ev.get("additional_info_response")
                else None
            ),
            investigation_instructions=(
                scrub_and_mask_sensitive_text(str(ev["investigation_instructions"]))
                if ev.get("investigation_instructions")
                else None
            ),
            correction_explanation=(
                scrub_and_mask_sensitive_text(str(ev["correction_explanation"]))
                if ev.get("correction_explanation")
                else None
            ),
            is_correction=bool(ev.get("is_correction", False)),
            parent_review_id=ev.get("parent_review_id"),
            verified_fields=(
                list(ev.get("verified_fields"))
                if ev.get("verified_fields") is not None
                else None
            ),
            review_timestamp=(
                str(ev["review_timestamp"]) if ev.get("review_timestamp") else None
            ),
        )
    return SafeReviewEventSummary(
        review_id=ev.review_id,
        source_run_id=ev.source_run_id,
        application_id=ev.application_id,
        action=ev.action.value,
        human_decision=ev.human_decision,
        reviewer_id=ev.reviewer_id,
        reviewer_user_id=ev.reviewer_user_id,
        reviewer_username=ev.reviewer_username,
        reviewer_role=ev.reviewer_role,
        previous_review_status=ev.previous_review_status.value,
        new_review_status=ev.new_review_status.value,
        decision_reason=scrub_and_mask_sensitive_text(ev.decision_reason),
        comments=(scrub_and_mask_sensitive_text(ev.comments) if ev.comments else None),
        additional_info_request=(
            scrub_and_mask_sensitive_text(ev.additional_info_request)
            if ev.additional_info_request
            else None
        ),
        additional_info_response=(
            scrub_and_mask_sensitive_text(ev.additional_info_response)
            if ev.additional_info_response
            else None
        ),
        investigation_instructions=(
            scrub_and_mask_sensitive_text(ev.investigation_instructions)
            if ev.investigation_instructions
            else None
        ),
        correction_explanation=(
            scrub_and_mask_sensitive_text(ev.correction_explanation)
            if ev.correction_explanation
            else None
        ),
        is_correction=bool(ev.is_correction),
        parent_review_id=ev.parent_review_id,
        verified_fields=(
            list(ev.verified_fields) if ev.verified_fields is not None else None
        ),
        review_timestamp=(
            ev.review_timestamp.isoformat() if ev.review_timestamp else None
        ),
    )


_SPECIALIST_DISPLAY_NAMES: Dict[str, str] = {
    "document_intake": "Document Intake Agent",
    "extraction_evaluation": "Extraction Evaluation Agent",
    "verification": "Verification Agent",
    "financial_analysis": "Financial Analysis Agent",
    "fraud_investigation": "Fraud Investigation Agent",
    "credit_risk": "Credit Risk Agent",
    "underwriting_decision": "Underwriting Decision Agent",
}


def _build_safe_advisories(
    case_state: LoanCaseState,
) -> List[SafeAdvisorySummaryItem]:
    """Build non-authoritative specialist advisory list with unified schema."""
    statuses = case_state.workflow.agent_execution_statuses
    advisories: List[SafeAdvisorySummaryItem] = []

    def _add(
        agent_key: str, text: Optional[str], default_status: str = "ADVISORY"
    ) -> None:
        cleaned = scrub_and_mask_sensitive_text(str(text or "")).strip()
        if not cleaned:
            return
        meta = statuses.get(agent_key)
        if (
            meta
            and meta.advisory_call
            and not meta.advisory_call.structured_output_valid
        ):
            return
        st_label = meta.status.value.upper() if meta is not None else default_status
        advisories.append(
            SafeAdvisorySummaryItem(
                agent_id=agent_key,
                specialist_name=_SPECIALIST_DISPLAY_NAMES.get(
                    agent_key, agent_key.replace("_", " ").title()
                ),
                status=st_label,
                summary=cleaned[:420],
                source_type="LLM_INTERPRETATION",
                is_inference=True,
                fallback_used=bool(meta.fallback_used) if meta is not None else False,
            )
        )

    ext_val = case_state.documents.extraction_validation_results or {}
    if ext_val.get("llm_overall_assessment"):
        _add("extraction_evaluation", str(ext_val["llm_overall_assessment"]))

    ver_note = next(
        (
            item
            for item in case_state.verification.verification_findings
            if "LLM" in item or "interpretation" in item.lower()
        ),
        None,
    )
    if ver_note:
        _add("verification", ver_note)
    else:
        ver_llm = next(
            (
                ref.extracted_value_ref
                for ref in case_state.verification.evidence_references
                if ref.source_type == EvidenceSourceType.LLM_INTERPRETATION
                and ref.extracted_value_ref
            ),
            None,
        )
        _add("verification", ver_llm)

    fin_llm = next(
        (
            ref.extracted_value_ref
            for ref in case_state.financial_analysis.evidence_references
            if ref.source_type == EvidenceSourceType.LLM_INTERPRETATION
            and ref.extracted_value_ref
        ),
        None,
    )
    _add("financial_analysis", fin_llm)

    fraud_llm = next(
        (
            ref.extracted_value_ref
            for ref in case_state.fraud_investigation.supporting_evidence
            if ref.source_type == EvidenceSourceType.LLM_INTERPRETATION
            and ref.extracted_value_ref
        ),
        None,
    )
    _add("fraud_investigation", fraud_llm)

    risk_llm = next(
        (
            ref.extracted_value_ref
            for ref in reversed(case_state.credit_risk.evidence_references)
            if ref.source_type == EvidenceSourceType.LLM_INTERPRETATION
            and ref.field_or_section == "credit_risk_interpretation"
            and ref.extracted_value_ref
        ),
        None,
    )
    _add("credit_risk", risk_llm)

    dec_llm = next(
        (
            ref.extracted_value_ref
            for ref in case_state.decision_reasoning.evidence_references
            if ref.source_type == EvidenceSourceType.LLM_INTERPRETATION
            and ref.extracted_value_ref
        ),
        None,
    )
    _add("underwriting_decision", dec_llm)
    return advisories


def _build_safe_document_package_summary(
    case_state: LoanCaseState,
    *,
    manifest_rows: Optional[List[Dict[str, Any]]] = None,
) -> Optional[SafeDocumentPackageSummary]:
    """Project DocumentProcessingState safely without leaking raw OCR text or full paths."""
    docs_state = case_state.documents
    if (
        not docs_state.document_references
        and not docs_state.documents_missing
        and not docs_state.extracted_fields
        and docs_state.status == AgentLifecycleStatus.PENDING
        and not manifest_rows
    ):
        return None

    refs = list(docs_state.document_references)
    matched_raw, _ = resolve_document_fields_by_ref(docs_state)
    matched_fields: Dict[str, Dict[str, SafeDocumentFieldSummary]] = {
        ref.document_id: {} for ref in refs
    }
    for doc_id, fields_map in matched_raw.items():
        for fname, ef in sorted(fields_map.items()):
            src = str(ef.source_document or "").strip()
            masked_val = _mask_field_display(fname, ef.value, ef.masked_value)
            matched_fields[doc_id][fname] = SafeDocumentFieldSummary(
                field_name=fname,
                value=_scrub_value(masked_val),
                confidence=float(ef.confidence),
                source_document=os.path.basename(src) if src else doc_id,
                page_number=int(ef.page_number or 1),
                extraction_method=ef.extraction_method,
                validation_status=str(ef.validation_status or "valid"),
                validation_message=(
                    scrub_and_mask_sensitive_text(ef.validation_message)
                    if ef.validation_message
                    else None
                ),
            )

    manifest_by_name: Dict[str, Dict[str, Any]] = {}
    for row in manifest_rows or []:
        fname_m = str(row.get("filename") or "")
        if fname_m:
            manifest_by_name[fname_m] = row

    doc_views: List[SafeDocumentReferenceView] = []
    for ref in refs:
        fname = str(
            ref.filename or os.path.basename(ref.document_id) or ref.document_id
        )
        m_row = manifest_by_name.get(fname, {})
        origin_type = str(
            m_row.get("origin_type") or getattr(ref, "origin_type", None) or "ORIGINAL"
        )
        proc_st = str(m_row.get("processing_status") or "PROCESSED")
        is_inc = bool(m_row.get("incorporated_in_run_id")) if m_row else True
        doc_views.append(
            SafeDocumentReferenceView(
                document_id=ref.document_id,
                filename=fname,
                document_type=ref.document_type or "unknown",
                classification_confidence=float(ref.classification_confidence or 0.0),
                classification_status=str(ref.classification_status or "CLASSIFIED"),
                is_scanned=bool(ref.is_scanned),
                extraction_method=str(ref.extraction_method or "digital"),
                page_count=int(ref.page_count or 1),
                origin_type=origin_type,
                processing_status=proc_st,
                is_incorporated=is_inc,
                superseded_by_filename=(
                    m_row.get("superseded_by_filename")
                    or getattr(ref, "superseded_by_filename", None)
                ),
                superseded_fields=list(
                    m_row.get("superseded_fields")
                    or getattr(ref, "superseded_fields", [])
                    or []
                ),
                superseded_at=(
                    m_row.get("superseded_at") or getattr(ref, "superseded_at", None)
                ),
                extracted_fields=matched_fields.get(ref.document_id, {}),
            )
        )

    uninc_supp_cnt = sum(
        1
        for r in (manifest_rows or [])
        if str(r.get("origin_type") or "").upper() == "SUPPLEMENTARY"
        and (
            not r.get("incorporated_in_run_id")
            or str(r.get("processing_status") or "").upper() == "UPLOADED"
        )
    )

    val_res = docs_state.extraction_validation_results or {}
    pkg_meta = (
        val_res.get("package_metadata")
        if isinstance(val_res.get("package_metadata"), dict)
        else {}
    )
    unclassified_raw = val_res.get("unclassified_documents")
    if isinstance(unclassified_raw, dict):
        unclassified_list = [str(x) for x in (unclassified_raw.get("files") or [])]
    elif isinstance(unclassified_raw, list):
        unclassified_list = [str(x) for x in unclassified_raw]
    else:
        unclassified_list = []

    proc_status = str(docs_state.processing_status or "").strip().lower()
    if not proc_status:
        proc_status = (
            "failed"
            if docs_state.status == AgentLifecycleStatus.FAILED
            else ("partial" if docs_state.documents_missing else "completed")
        )

    package, _ = reconstruct_document_package_from_state(
        case_state.identity.applicant_id, docs_state
    )
    return SafeDocumentPackageSummary(
        processing_status=proc_status,
        is_complete=package.is_complete
        and _derive_document_verification_status(case_state) != "CONFLICT",
        required_categories_present=bool(refs) and not package.documents_missing,
        missing_critical_fields=package.missing_critical_fields,
        ocr_used=bool(pkg_meta.get("ocr_used") or any(d.is_scanned for d in doc_views)),
        unincorporated_supplementary_count=uninc_supp_cnt,
        expected_documents=[str(x) for x in (pkg_meta.get("expected_documents") or [])],
        documents_found=doc_views,
        documents_missing=list(docs_state.documents_missing),
        unclassified_documents=unclassified_list,
        duplicate_documents=[
            str(x) for x in (pkg_meta.get("duplicate_documents") or [])
        ],
        missing_fields=_scrub_value(dict(val_res.get("missing_fields") or {})),
        invalid_fields=_scrub_value(dict(val_res.get("invalid_fields") or {})),
        ambiguous_fields=_scrub_value(dict(val_res.get("ambiguous_fields") or {})),
        field_conflicts=_scrub_value(dict(val_res.get("field_conflicts") or {})),
        historical_resolved_conflicts=_scrub_dict_list(
            list(val_res.get("historical_resolved_conflicts") or [])
        ),
        processing_errors=_scrub_list(pkg_meta.get("processing_errors")),
        security_warnings=_scrub_list(pkg_meta.get("security_warnings")),
    )


def build_safe_state_summary(
    case_state: Optional[LoanCaseState],
    *,
    db_path: Optional[str] = None,
    settings: Optional[Any] = None,
) -> Optional[WorkflowSafeStateSummary]:
    """Project canonical LoanCaseState into a strictly allowlisted, masked summary."""
    if case_state is None:
        return None

    dec_state = case_state.decision_reasoning
    conf_pct = confidence_to_pct(dec_state.confidence)
    statuses = case_state.workflow.agent_execution_statuses

    fin_exec = statuses.get("financial_analysis")
    fin_failed = (
        case_state.financial_analysis.status == AgentLifecycleStatus.FAILED
        or (fin_exec is not None and fin_exec.status == AgentLifecycleStatus.FAILED)
    )
    elig_outcome = None if fin_failed else dec_state.eligibility_outcome
    elig_val: Optional[str] = (
        elig_outcome.status.value if elig_outcome is not None else None
    )
    safe_elig: Optional[SafeEligibilitySummary] = None
    if elig_outcome is not None:
        safe_elig = SafeEligibilitySummary(
            status=elig_outcome.status.value,
            assessment_scope=elig_outcome.assessment_scope,
            policy_version=elig_outcome.policy_version,
            max_eligible_amount=elig_outcome.max_eligible_amount,
            dti_ratio=elig_outcome.dti_ratio,
            rule_results=[
                SafeEligibilityRuleSummary(
                    rule_id=r.rule_id,
                    rule_name=r.rule_name,
                    status=r.status.value,
                    actual_value=(
                        scrub_and_mask_sensitive_text(str(r.actual_value))
                        if r.actual_value is not None
                        else None
                    ),
                    expected_value=(
                        scrub_and_mask_sensitive_text(str(r.expected_value))
                        if r.expected_value is not None
                        else None
                    ),
                    reason=(
                        scrub_and_mask_sensitive_text(str(r.reason))
                        if r.reason is not None
                        else None
                    ),
                )
                for r in elig_outcome.rule_results
                if elig_outcome.assessment_scope != "PROFILE_ONLY"
                or r.rule_id != "DOCUMENTS_COMPLETE"
            ],
        )

    risk_exec = statuses.get("credit_risk")
    risk_failed = case_state.credit_risk.status in (
        AgentLifecycleStatus.FAILED,
        AgentLifecycleStatus.SKIPPED,
    ) or (
        risk_exec is not None
        and risk_exec.status
        in (AgentLifecycleStatus.FAILED, AgentLifecycleStatus.SKIPPED)
    )
    risk_res = None if risk_failed else case_state.credit_risk.ml_risk_result
    risk_cat: Optional[str] = (
        None
        if risk_failed
        else (
            case_state.credit_risk.risk_category.value
            if case_state.credit_risk.risk_category
            else None
        )
    )
    risk_score: Optional[float] = (
        None if risk_failed else case_state.credit_risk.risk_score
    )
    safe_risk: Optional[SafeCreditRiskSummary] = None
    if not risk_failed and (risk_res is not None or risk_cat is not None):
        safe_risk = SafeCreditRiskSummary(
            risk_category=risk_cat
            or (risk_res.risk_category.value if risk_res else "UNAVAILABLE"),
            risk_score=risk_score,
            method=(risk_res.method if risk_res else None) or "ML_RANDOM_FOREST",
            model_version=case_state.credit_risk.model_version
            or (risk_res.model_version if risk_res else None),
            protective_factors=_scrub_list(
                risk_res.protective_factors if risk_res else []
            ),
            risk_factors=_scrub_list(risk_res.risk_factors if risk_res else []),
            feature_importance=dict(risk_res.feature_importance) if risk_res else {},
        )

    fraud_state = case_state.fraud_investigation
    fraud_exec = statuses.get("fraud_investigation")
    fraud_failed_or_missing = (
        fraud_state.investigation_status
        in (
            AgentLifecycleStatus.FAILED,
            AgentLifecycleStatus.SKIPPED,
            AgentLifecycleStatus.PENDING,
        )
        or (
            fraud_exec is not None
            and fraud_exec.status
            in (
                AgentLifecycleStatus.FAILED,
                AgentLifecycleStatus.SKIPPED,
                AgentLifecycleStatus.PENDING,
            )
        )
        or fraud_state.anomaly_result is None
    )
    if fraud_failed_or_missing:
        safe_fraud = SafeFraudSummary(
            available=False,
            status=(
                fraud_exec.status.value.upper()
                if fraud_exec is not None
                and fraud_exec.status
                in (AgentLifecycleStatus.FAILED, AgentLifecycleStatus.SKIPPED)
                else fraud_state.investigation_status.value.upper()
            ),
            severity="UNAVAILABLE",
            anomaly_score=None,
            has_anomalies=False,
            proof_of_fraud_claimed=False,
            flags=[],
            missing_evidence=[],
            unresolved_concerns=_scrub_list(fraud_state.unresolved_concerns),
        )
        fraud_sev_str = "UNAVAILABLE"
    else:
        anom_res = fraud_state.anomaly_result
        anom_flags = list(anom_res.flags or fraud_state.anomaly_indicators)
        raw_score = anom_res.anomaly_score
        safe_score = (
            round(float(raw_score), 2)
            if raw_score is not None and math.isfinite(float(raw_score))
            else 0.0
        )
        safe_fraud = SafeFraudSummary(
            available=True,
            status=fraud_state.investigation_status.value.upper(),
            severity=anom_res.severity.value,
            anomaly_score=safe_score,
            has_anomalies=bool(anom_res.has_anomalies or anom_flags),
            proof_of_fraud_claimed=False,
            flags=[
                SafeAnomalyFlagSummary(
                    rule_id=str(f.rule_id),
                    anomaly_type=str(f.anomaly_type),
                    severity=f.severity.value,
                    description=scrub_and_mask_sensitive_text(str(f.description)),
                    expected_value=(
                        scrub_and_mask_sensitive_text(str(f.expected_value))
                        if f.expected_value is not None
                        else None
                    ),
                    observed_value=(
                        scrub_and_mask_sensitive_text(str(f.observed_value))
                        if f.observed_value is not None
                        else None
                    ),
                    source_documents=[
                        os.path.basename(str(s)) or str(s)
                        for s in (f.source_documents or [])
                    ],
                )
                for f in anom_flags
            ],
            missing_evidence=list(anom_res.missing_evidence),
            unresolved_concerns=_scrub_list(fraud_state.unresolved_concerns),
        )
        fraud_sev_str = anom_res.severity.value

    rec_val: Optional[str] = (
        dec_state.recommendation.value if dec_state.recommendation else None
    )

    masked_ids: Dict[str, str] = {}
    for fname, ef in sorted(case_state.documents.extracted_fields.items()):
        if fname.lower() in _SENSITIVE_FIELD_NAMES:
            masked_ids[fname] = _mask_field_display(fname, ef.value, ef.masked_value)

    advisories = _build_safe_advisories(case_state)
    dec_res = dec_state.decision_result
    reasons_out: List[Dict[str, Any]] = []
    for r in (dec_res.reasons if dec_res and dec_res.reasons else dec_state.reasons):
        reasons_out.append(
            {
                "code": str(r.code),
                "category": str(r.category),
                "severity": str(r.severity),
                "source_agent": str(r.source_agent),
                "description": scrub_and_mask_sensitive_text(str(r.description)),
            }
        )

    conflicts_out = _scrub_dict_list(dec_res.consistency_conflicts if dec_res else [])
    for disc in case_state.verification.discrepancies:
        if isinstance(disc, dict):
            field_id = str(disc.get("field_id") or "FIELD").upper()
            summary_line = {
                "conflict_id": f"VER-{field_id}",
                "severity": "BLOCKING",
                "description": scrub_and_mask_sensitive_text(
                    str(disc.get("explanation") or "")
                ),
                "sources": ["applicant_profile", "supporting_documents"],
                "authoritative_source": "verification",
            }
            if field_id == "APPLICANT_ID":
                summary_line["details"] = {
                    "affected_filenames": _scrub_list(
                        [
                            os.path.basename(str(source))
                            for source in disc.get("source_documents") or []
                        ]
                    )
                }
            if summary_line["description"] and all(
                c.get("description") != summary_line["description"]
                for c in conflicts_out
            ):
                conflicts_out.append(summary_line)

    exec_details: Dict[str, Dict[str, Any]] = {}
    for k, m in sorted(statuses.items()):
        exec_details[k] = {
            "agent_name": _SPECIALIST_DISPLAY_NAMES.get(k, k),
            "status": m.status.value,
            "output_available": m.status
            not in (
                AgentLifecycleStatus.FAILED,
                AgentLifecycleStatus.SKIPPED,
                AgentLifecycleStatus.PENDING,
            ),
            "duration_ms": m.duration_ms,
            "error": (
                scrub_and_mask_sensitive_text(m.error_message)
                .replace("<", "[")
                .replace(">", "]")
                if m.error_message
                else None
            ),
        }

    applicant_name = (
        case_state.applicant_profile.name if case_state.applicant_profile else None
    )

    latest_rev_ev = (
        case_state.workflow.human_review_events[-1]
        if case_state.workflow.human_review_events
        else None
    )
    add_info_req_safe: Optional[str] = None
    inv_instr_safe: Optional[str] = None
    if (
        case_state.workflow.human_review_status.value == "ADDITIONAL_INFO_REQUESTED"
        and latest_rev_ev is not None
        and latest_rev_ev.additional_info_request
    ):
        add_info_req_safe = scrub_and_mask_sensitive_text(
            latest_rev_ev.additional_info_request
        )
    if (
        case_state.workflow.human_review_status.value == "INVESTIGATION_REQUIRED"
        and latest_rev_ev is not None
        and latest_rev_ev.investigation_instructions
    ):
        inv_instr_safe = scrub_and_mask_sensitive_text(
            latest_rev_ev.investigation_instructions
        )

    esc_sub = (
        "awaiting_additional_information"
        if case_state.workflow.human_review_status.value == "ADDITIONAL_INFO_REQUESTED"
        else (
            "investigation_required"
            if case_state.workflow.human_review_status.value == "INVESTIGATION_REQUIRED"
            else case_state.workflow.last_transition_reason
        )
    )
    decision_outcome: Optional[str] = None
    if case_state.workflow.human_review_status.value == "APPROVED":
        decision_outcome = "approved"
    elif case_state.workflow.human_review_status.value == "REJECTED":
        decision_outcome = "rejected"

    manifest_rows: List[Dict[str, Any]] = []
    if db_path is not None or settings is not None:
        try:
            manifest_rows = list_application_documents(
                case_state.identity.application_id,
                db_path=db_path,
                settings=settings,
            )
        except Exception:
            manifest_rows = []
    doc_pkg_summary = _build_safe_document_package_summary(
        case_state, manifest_rows=manifest_rows
    )
    reprocessed_docs_cnt = sum(
        1
        for r in manifest_rows
        if str(r.get("origin_type") or "").upper() == "SUPPLEMENTARY"
        and bool(r.get("incorporated_in_run_id"))
    )

    raw_stress = (
        (case_state.financial_analysis.affordability_results or {}).get(
            "stressed_income_scenario"
        )
        if not fin_failed
        else None
    )
    safe_stress: Optional[Dict[str, Any]] = None
    if isinstance(raw_stress, dict):
        safe_stress = {
            "status": raw_stress.get("status"),
            "calculation_basis": raw_stress.get("calculation_basis"),
            "percentage_divergence": raw_stress.get("percentage_divergence"),
            "tolerance_pct": raw_stress.get("tolerance_pct"),
            "material_divergence": bool(raw_stress.get("material_divergence", False)),
            "declared_dti_ratio": raw_stress.get("declared_dti_ratio"),
            "stressed_dti_ratio": raw_stress.get("stressed_dti_ratio"),
            "source_documents": list(raw_stress.get("source_documents") or []),
            "evidence_ids": list(raw_stress.get("evidence_ids") or []),
            "limitations": _scrub_list(list(raw_stress.get("limitations") or [])),
            "human_review_required": bool(
                raw_stress.get("human_review_required", False)
            ),
        }
    if isinstance(safe_stress, dict) and safe_stress.get("human_review_required"):
        stress_desc = (
            f"Declared vs extracted salary divergence: declared DTI={safe_stress.get('declared_dti_ratio')}%, "
            f"stressed DTI={safe_stress.get('stressed_dti_ratio')}% "
            f"(divergence={safe_stress.get('percentage_divergence')}%)."
            if safe_stress.get("status") == "MATERIAL_DIVERGENCE"
            else "; ".join(str(x) for x in (safe_stress.get("limitations") or []))
        )
        if stress_desc and all(
            c.get("description") != stress_desc for c in conflicts_out
        ):
            conflicts_out.append(
                {
                    "conflict_id": "FIN-INCOME-DIVERGENCE",
                    "severity": "BLOCKING",
                    "description": scrub_and_mask_sensitive_text(stress_desc),
                    "sources": list(
                        safe_stress.get("source_documents") or ["salary_documents"]
                    ),
                    "authoritative_source": "financial_analysis",
                }
            )

    return WorkflowSafeStateSummary(
        application_id=case_state.identity.application_id,
        case_id=case_state.identity.case_id,
        pipeline_version=LANGGRAPH_PIPELINE_VERSION,
        workflow_status=case_state.workflow.workflow_status.value,
        human_review_status=case_state.workflow.human_review_status.value,
        human_review_required=True,
        final_loan_execution_authorized=False,
        state_version=int(case_state.workflow.state_version),
        applicant_name_masked=_mask_person_name(applicant_name),
        recommendation=rec_val,
        confidence_pct=conf_pct,
        eligibility_status=elig_val,
        risk_category=risk_cat,
        risk_score=risk_score,
        fraud_severity=fraud_sev_str,
        proof_of_fraud_claimed=False,
        document_verification_status=_derive_document_verification_status(case_state),
        documents_found_count=len(case_state.documents.document_references),
        documents_missing=list(case_state.documents.documents_missing),
        masked_identifiers=masked_ids,
        agent_statuses={k: m.status.value for k, m in sorted(statuses.items())},
        agent_execution_details=exec_details,
        eligibility=safe_elig,
        financial_dti_ratio=(
            case_state.financial_analysis.calculated_financial_ratios.get("dti_ratio")
            if not fin_failed
            else None
        ),
        risk=safe_risk,
        fraud=safe_fraud,
        document_package=doc_pkg_summary,
        stressed_income_scenario=safe_stress,
        consistency_conflicts=conflicts_out,
        resolved_conflicts=_scrub_dict_list(
            list(getattr(case_state.verification, "resolved_conflicts", []) or [])
        ),
        reasons=reasons_out,
        positive_factors=_scrub_list(dec_res.positive_factors if dec_res else []),
        negative_factors=_scrub_list(dec_res.negative_factors if dec_res else []),
        blocking_factors=_scrub_list(
            dec_res.blocking_factors if dec_res else case_state.workflow.errors
        ),
        outstanding_review_requirements=_scrub_list(
            dec_state.outstanding_review_requirements
        ),
        advisory_summaries=advisories,
        review_history=[
            _build_safe_review_summary(ev)
            for ev in case_state.workflow.human_review_events
        ],
        parent_thread_id=case_state.workflow.parent_thread_id,
        parent_run_id=case_state.workflow.parent_run_id,
        parent_review_id=case_state.workflow.parent_review_id,
        escalation_substatus=esc_sub,
        additional_info_request=add_info_req_safe,
        investigation_instructions=inv_instr_safe,
        additional_info_evidence_count=len(
            case_state.workflow.additional_info_evidence
        ),
        unincorporated_supplementary_count=(
            doc_pkg_summary.unincorporated_supplementary_count
            if doc_pkg_summary is not None
            else 0
        ),
        reprocessed_documents_count=reprocessed_docs_cnt,
        human_decision_outcome=decision_outcome,
        errors=_scrub_list(case_state.workflow.errors),
    )


def compute_legacy_sync_state(
    workflow_service: UnderwritingWorkflowService,
    *,
    run_id: Optional[str],
    workflow_status: str,
    case_state: Optional[LoanCaseState] = None,
    explicit_legacy_run_id: Optional[str] = None,
    projection_attempted: bool = False,
) -> Tuple[bool, bool, str]:
    """Return (legacy_projection_synced, legacy_sync_recoverable, legacy_sync_status)."""
    has_events = bool(case_state and case_state.workflow.human_review_events)
    is_final = workflow_status in _FINALIZED_THREAD_STATUSES
    is_escalated = workflow_status in (
        "escalated",
        "awaiting_additional_information",
    )

    if explicit_legacy_run_id:
        return True, False, "SYNCED"

    if projection_attempted and not explicit_legacy_run_id:
        if is_final or is_escalated:
            return False, True, "PENDING_RETRY"
        return False, False, "NOT_APPLICABLE"

    if not run_id or (not is_final and not is_escalated):
        return False, False, "NOT_APPLICABLE"

    audit_row = _find_audit_run(run_id, workflow_service)
    if audit_row is None:
        return False, True, "PENDING_RETRY"

    if has_events and case_state is not None:
        mirrored_ids = {
            r.get("review_id")
            for r in _find_legacy_reviews_for_run(run_id, workflow_service)
        }
        if any(
            ev.review_id not in mirrored_ids
            for ev in case_state.workflow.human_review_events
        ):
            return False, True, "PENDING_RETRY"

    return True, False, "SYNCED"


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


def _safe_summary_to_run_record(
    thr: Dict[str, Any],
    summary: Optional[WorkflowSafeStateSummary],
) -> Dict[str, Any]:
    """Project a workflow thread + safe state summary into review-queue compatible run_record."""
    wf_status = str(thr.get("workflow_status") or "")
    missing_docs = list(summary.documents_missing) if summary else []
    pipe_status = (
        "FAILED"
        if wf_status.lower() == "failed"
        else (
            "PARTIAL_SUCCESS"
            if wf_status.lower() == "partial_complete" or missing_docs
            else "SUCCESS"
        )
    )
    elig_dict = (
        summary.eligibility.model_dump() if summary and summary.eligibility else None
    )
    risk_dict = summary.risk.model_dump() if summary and summary.risk else None
    anom_dict: Optional[Dict[str, Any]] = None
    if summary and summary.fraud is not None:
        if summary.fraud.available and str(summary.fraud.severity).upper() not in {
            "UNAVAILABLE",
            "FAILED",
        }:
            anom_dict = summary.fraud.model_dump()
    doc_pkg_dict = (
        summary.document_package.model_dump()
        if summary and summary.document_package is not None
        else {"documents_found": [], "documents_missing": missing_docs}
    )
    return {
        "run_id": str(thr.get("latest_run_id") or thr.get("thread_id") or ""),
        "thread_id": str(thr.get("thread_id") or ""),
        "application_id": str(thr.get("application_id") or ""),
        "recommendation": str(
            (summary.recommendation if summary else None) or "MANUAL_REVIEW"
        ),
        "pipeline_status": pipe_status,
        "decision_confidence": float(
            (summary.confidence_pct if summary else None) or 0.0
        ),
        "eligibility_status": str(
            (summary.eligibility_status if summary else None) or "UNAVAILABLE"
        ),
        "risk_category": str(
            (summary.risk_category if summary else None) or "UNAVAILABLE"
        ),
        "risk_score": summary.risk_score if summary else None,
        "anomaly_severity": str(
            (summary.fraud_severity if summary else None) or "UNAVAILABLE"
        ),
        "documents_missing_count": len(missing_docs),
        "summary_narrative": (
            f"LangGraph workflow thread `{thr.get('thread_id')}` "
            f"(status: {wf_status or 'ACTIVE'}, human review: {thr.get('human_review_status', 'PENDING')})."
        ),
        "reasons": list(summary.reasons) if summary else [],
        "review_reasons": (
            list(summary.outstanding_review_requirements) if summary else []
        ),
        "consistency_conflicts": list(summary.consistency_conflicts) if summary else [],
        "positive_factors": list(summary.positive_factors) if summary else [],
        "negative_factors": list(summary.negative_factors) if summary else [],
        "blocking_factors": (
            list(summary.blocking_factors or summary.errors) if summary else []
        ),
        "initiated_by_user_id": thr.get("initiated_by_user_id"),
        "details_snapshot": {
            "eligibility": elig_dict,
            "risk": risk_dict,
            "anomaly": anom_dict,
            "fraud_status": str(
                (summary.fraud_severity if summary else None) or "UNAVAILABLE"
            ),
            "document_verification_status": str(
                (summary.document_verification_status if summary else None)
                or "UNVERIFIED"
            ),
            "document_package": doc_pkg_dict,
            "agent_execution_details": (
                dict(summary.agent_execution_details) if summary else {}
            ),
        },
    }


def _build_applicant_catalog_map() -> Dict[str, Dict[str, Any]]:
    """Build combined submitted + synthetic applicant lookup map without exposing secrets."""
    from app.database.applications import list_submitted_applications

    catalog: Dict[str, Dict[str, Any]] = {}
    try:
        from app.api.routes.applicants import _load_synthetic_catalog

        raw_synthetic = _load_synthetic_catalog()
        records = (
            raw_synthetic.values() if isinstance(raw_synthetic, dict) else raw_synthetic
        )
        for rec in records:
            if not isinstance(rec, dict):
                continue
            aid = rec.get("applicant_id")
            if aid:
                catalog[str(aid)] = rec
    except Exception as exc:
        logger.warning(
            "Failed to load synthetic applicant catalog for review queue: %s", exc
        )
    try:
        for rec in list_submitted_applications(limit=1000):
            if not isinstance(rec, dict):
                continue
            aid = rec.get("applicant_id")
            if aid:
                catalog[str(aid)] = rec
    except Exception as exc:
        logger.warning(
            "Failed to load submitted applications for review queue: %s", exc
        )
    return catalog


def _matches_api_queue_filters(
    item: Dict[str, Any],
    *,
    application_id: Optional[str],
    ai_recommendation: Optional[str],
    pipeline_status: Optional[str],
    risk_category: Optional[str],
    review_status: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
    include_finalized: bool,
) -> bool:
    rev_st = str(item.get("human_review_status") or ReviewStatus.PENDING.value)
    if not include_finalized and rev_st in {
        ReviewStatus.APPROVED.value,
        ReviewStatus.REJECTED.value,
    }:
        return False
    if application_id:
        needle = application_id.strip().lower()
        aid = str(item.get("applicant_id") or "").lower()
        aname = str(item.get("applicant_name") or "").lower()
        if needle not in aid and needle not in aname:
            return False
    if ai_recommendation and ai_recommendation != "ALL":
        if item.get("ai_recommendation") != ai_recommendation:
            return False
    if pipeline_status and pipeline_status != "ALL":
        if item.get("pipeline_status") != pipeline_status:
            return False
    if risk_category and risk_category != "ALL":
        if item.get("risk_category") != risk_category:
            return False
    if review_status and review_status != "ALL":
        if review_status == "NEEDS_HUMAN_ACTION":
            if rev_st not in {
                ReviewStatus.PENDING.value,
                ReviewStatus.IN_REVIEW.value,
                ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
                ReviewStatus.INVESTIGATION_REQUIRED.value,
            }:
                return False
        elif rev_st != review_status:
            return False
    sub_date = str(item.get("submission_timestamp") or "")[:10]
    if start_date and sub_date and sub_date < start_date:
        return False
    if end_date and sub_date and sub_date > end_date:
        return False
    return True


def build_unified_review_queue_response(
    *,
    workflow_service: UnderwritingWorkflowService,
    application_id: Optional[str] = None,
    ai_recommendation: Optional[str] = None,
    pipeline_status: Optional[str] = None,
    risk_category: Optional[str] = None,
    review_status: Optional[str] = None,
    reviewer_user_id: Optional[str] = None,
    assignment: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_finalized: bool = True,
    limit: Optional[int] = None,
    offset: int = 0,
) -> Dict[str, Any]:
    """Combine persisted legacy runs with paused/escalated/correction LangGraph threads cleanly."""
    from app.review.service import compute_review_queue_metrics, list_review_queue

    catalog_map = _build_applicant_catalog_map()
    legacy_items = list_review_queue(
        applicant_catalog_by_id=catalog_map,
        application_id_filter=application_id,
        ai_recommendation_filter=ai_recommendation,
        pipeline_status_filter=pipeline_status,
        risk_category_filter=risk_category,
        review_status_filter=review_status,
        start_date=start_date,
        end_date=end_date,
        include_finalized=include_finalized,
    )

    all_threads = workflow_service.list_threads(limit=500)
    threads_by_run: Dict[str, Dict[str, Any]] = {
        str(t["latest_run_id"]): t for t in all_threads if t.get("latest_run_id")
    }
    for item in legacy_items:
        linked_thr = threads_by_run.get(str(item.get("source_run_id") or ""))
        if linked_thr is not None:
            item.setdefault("thread_id", str(linked_thr["thread_id"]))
            item.setdefault(
                "workflow_status", str(linked_thr.get("workflow_status") or "")
            )
            item.setdefault("parent_thread_id", linked_thr.get("parent_thread_id"))

    queued_run_ids = {
        str(it.get("source_run_id") or "")
        for it in legacy_items
        if it.get("source_run_id")
    }
    queued_thread_ids = {
        str(it.get("thread_id") or "") for it in legacy_items if it.get("thread_id")
    }

    combined = list(legacy_items)
    for thr in all_threads:
        tid = str(thr.get("thread_id") or "")
        latest_rid = str(thr.get("latest_run_id") or "")
        if tid in queued_thread_ids or (latest_rid and latest_rid in queued_run_ids):
            continue
        wf_st = str(thr.get("workflow_status") or "").lower()
        rev_st = str(
            thr.get("human_review_status") or ReviewStatus.PENDING.value
        ).upper()
        is_open = wf_st in {
            "awaiting_human_review",
            "escalated",
            "awaiting_additional_information",
            "partial_complete",
        } or rev_st in {
            ReviewStatus.PENDING.value,
            ReviewStatus.IN_REVIEW.value,
            ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
            ReviewStatus.INVESTIGATION_REQUIRED.value,
        }
        if not is_open and not include_finalized:
            continue

        app_id = str(thr.get("application_id") or "")
        case_state = workflow_service.get_workflow_state(thread_id=tid)
        summary = build_safe_state_summary(case_state)
        run_record = _safe_summary_to_run_record(thr, summary)
        app_info = catalog_map.get(app_id, {})
        app_name = str(
            app_info.get("name")
            or (summary.applicant_name_masked if summary else None)
            or app_id
        )
        triggers = list(summary.outstanding_review_requirements) if summary else []
        if not triggers and wf_st == "awaiting_human_review":
            triggers = ["WORKFLOW_AWAITING_HUMAN_REVIEW"]
        rev_hist = list(summary.review_history) if summary else []
        latest_review = rev_hist[-1] if rev_hist else None
        hum_dec = (
            rev_hist[-1].human_decision
            if rev_hist
            else (summary.human_decision_outcome if summary else None)
        )
        wf_item: Dict[str, Any] = {
            "applicant_id": app_id,
            "applicant_name": app_name,
            "source_run_id": latest_rid or tid,
            "thread_id": tid,
            "parent_thread_id": thr.get("parent_thread_id"),
            "workflow_status": str(thr.get("workflow_status") or ""),
            "is_workflow_paused": wf_st
            in {
                "awaiting_human_review",
                "escalated",
                "awaiting_additional_information",
                "partial_complete",
            },
            "ai_recommendation": run_record["recommendation"],
            "pipeline_status": run_record["pipeline_status"],
            "risk_category": run_record["risk_category"],
            "risk_score": run_record["risk_score"],
            "attention_triggers": triggers,
            "human_review_status": rev_st,
            "human_decision": hum_dec,
            "latest_reviewer_id": latest_review.reviewer_id if latest_review else None,
            "latest_reviewer_user_id": (
                latest_review.reviewer_user_id if latest_review else None
            ),
            "latest_review_id": latest_review.review_id if latest_review else None,
            "submission_timestamp": str(
                thr.get("updated_at") or thr.get("created_at") or ""
            ),
            "run_record": run_record,
        }
        if _matches_api_queue_filters(
            wf_item,
            application_id=application_id,
            ai_recommendation=ai_recommendation,
            pipeline_status=pipeline_status,
            risk_category=risk_category,
            review_status=review_status,
            start_date=start_date,
            end_date=end_date,
            include_finalized=include_finalized,
        ):
            combined.append(wf_item)

    if reviewer_user_id:
        combined = [
            row
            for row in combined
            if row.get("latest_reviewer_user_id") == reviewer_user_id
        ]
    if assignment:
        combined = [
            row
            for row in combined
            if (
                bool(row.get("latest_reviewer_id"))
                and row["human_review_status"] != ReviewStatus.PENDING.value
            )
            == (assignment == "ASSIGNED")
        ]
    combined.sort(
        key=lambda row: (
            row.get("submission_timestamp") or "",
            row.get("source_run_id") or "",
        ),
        reverse=True,
    )
    metrics = compute_review_queue_metrics(combined)
    return {
        "queue": (
            combined[offset:] if limit is None else combined[offset : offset + limit]
        ),
        "metrics": metrics,
        "total": len(combined),
        "limit": limit,
        "offset": offset,
    }


def build_unified_case_review_summary(
    *,
    application_id: str,
    run_id: Optional[str],
    workflow_service: UnderwritingWorkflowService,
) -> Dict[str, Any]:
    """Return case review summary enriched with active/paused LangGraph workflow state."""
    from app.review.service import get_case_review_summary

    if pending_document_reconciliation(
        application_id=application_id, db_path=workflow_service.state_db_path
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Document reconciliation is pending. An authorized Checker must recover it.",
        )
    summary = get_case_review_summary(application_id, run_id=run_id)
    threads = workflow_service.list_threads(application_id=application_id, limit=25)
    if not threads:
        return summary

    target_thread: Optional[Dict[str, Any]] = None
    if run_id:
        target_thread = next(
            (
                t
                for t in threads
                if t.get("latest_run_id") == run_id or t.get("thread_id") == run_id
            ),
            None,
        )
    if target_thread is None:
        target_thread = next(
            (
                t
                for t in threads
                if str(t.get("workflow_status") or "").lower()
                in {
                    "awaiting_human_review",
                    "escalated",
                    "awaiting_additional_information",
                    "partial_complete",
                }
            ),
            threads[0],
        )

    wf_st = str(target_thread.get("workflow_status") or "").lower()
    is_active = wf_st in {
        "awaiting_human_review",
        "escalated",
        "awaiting_additional_information",
        "partial_complete",
    }
    needs_merge = (
        summary.get("ai_recommendation") in {None, "", "NOT_EVALUATED"}
        or is_active
        or not summary.get("source_run_id")
    )
    if not needs_merge:
        summary["active_thread_id"] = target_thread.get("thread_id")
        summary["workflow_status"] = target_thread.get("workflow_status")
        summary.setdefault("latest_run_id", summary.get("source_run_id"))
        return summary

    tid = str(target_thread["thread_id"])
    case_state = workflow_service.get_workflow_state(thread_id=tid)
    safe_sum = build_safe_state_summary(case_state)
    resolved_run_id = target_thread.get("latest_run_id") or summary.get("source_run_id")
    safe_reviews = [r.model_dump() for r in safe_sum.review_history] if safe_sum else []
    merged = dict(summary)
    merged["active_thread_id"] = tid
    merged["workflow_status"] = target_thread.get("workflow_status")
    merged["source_run_id"] = resolved_run_id
    merged["latest_run_id"] = resolved_run_id
    if safe_sum is not None and (
        merged.get("ai_recommendation") in {None, "", "NOT_EVALUATED"} or is_active
    ):
        merged["ai_recommendation"] = safe_sum.recommendation or merged.get(
            "ai_recommendation"
        )
    merged["human_review_status"] = str(
        target_thread.get("human_review_status")
        or merged.get("human_review_status")
        or ReviewStatus.PENDING.value
    )
    if safe_reviews and not merged.get("application_review_history"):
        merged["application_review_history"] = safe_reviews
    if safe_reviews and not merged.get("latest_review"):
        merged["latest_review"] = safe_reviews[-1]
    return merged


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
