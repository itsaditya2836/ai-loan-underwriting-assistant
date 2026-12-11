"""Privacy-safe workflow summaries built for the API (split from workflow_coordinator, audit F-22)."""

from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional, Tuple

from app.agents.base import (
    reconstruct_document_package_from_state,
    resolve_document_fields_by_ref,
)
from app.api.workflow_schemas import (
    BudgetReservationSummaryResponse,
    SafeAdvisorySummaryItem,
    SafeAnomalyFlagSummary,
    SafeCreditRiskSummary,
    SafeDocumentFieldSummary,
    SafeDocumentPackageSummary,
    SafeDocumentReferenceView,
    SafeEligibilityRuleSummary,
    SafeEligibilitySummary,
    SafeFraudSummary,
    SafeInterruptSummary,
    SafeReviewEventSummary,
    WorkflowBudgetSummaryResponse,
    WorkflowSafeStateSummary,
    WorkflowThreadSummaryResponse,
)
from app.database.applications import get_submitted_application
from app.database.audit import (
    _SENSITIVE_FIELD_NAMES,
    _mask_field_display,
    get_audit_run_by_id,
)
from app.database.reviews import get_review_history_for_run
from app.database.workflow_store import (
    list_application_documents,
)
from app.llm.exceptions import LLMErrorCode
from app.orchestration.langgraph_state import scrub_and_mask_sensitive_text
from app.orchestration.legacy_projection import (
    LANGGRAPH_PIPELINE_VERSION,
    _derive_document_verification_status,
    _scrub_dict_list,
    _scrub_value,
    confidence_to_pct,
)
from app.orchestration.service import (
    UnderwritingWorkflowService,
)
from app.schemas.agent_contracts import AgentLifecycleStatus
from app.schemas.case_state import LoanCaseState
from app.schemas.provenance import EvidenceSourceType
from app.utils.helpers import get_logger

logger = get_logger("app.api.workflow_coordinator")


_FINALIZED_THREAD_STATUSES = frozenset(
    {"human_reviewed", "approved", "rejected", "corrected", "completed"}
)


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


_LLM_ERROR_CODES = frozenset(code.value for code in LLMErrorCode)


def _advisory_call_status(meta: Any) -> Optional[str]:
    """ANSWERED, FAILED or None (the agent made no AI advisory call)."""
    call = getattr(meta, "advisory_call", None)
    if call is None:
        # A provider error raised before any response (budget cap, disabled
        # provider) leaves no call audit, only an LLM error code.
        code = getattr(meta, "error_code", None)
        return "FAILED" if code in _LLM_ERROR_CODES else None
    if call.structured_output_valid and not call.degraded:
        return "ANSWERED"
    return "FAILED"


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
            post_loan_dti_ratio=elig_outcome.post_loan_dti_ratio,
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
        doc_outcome = dec_state.documentary_eligibility_outcome
        if doc_outcome is not None:
            safe_elig.documentary_status = doc_outcome.status.value
            safe_elig.documentary_dti_ratio = doc_outcome.dti_ratio
            safe_elig.documentary_post_loan_dti_ratio = doc_outcome.post_loan_dti_ratio
            safe_elig.documentary_rules_failed = list(doc_outcome.rules_failed or [])
        if dec_state.eligibility_basis:
            safe_elig.basis_statement = scrub_and_mask_sensitive_text(
                dec_state.eligibility_basis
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
            local_attributions=dict(risk_res.local_attributions) if risk_res else {},
            counterfactuals=_scrub_list(risk_res.counterfactuals if risk_res else []),
            documentary_basis=(
                dict(risk_res.documentary_basis)
                if risk_res and risk_res.documentary_basis
                else None
            ),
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
    for r in dec_res.reasons if dec_res and dec_res.reasons else dec_state.reasons:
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

    dec_meta = statuses.get("underwriting_decision")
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
            # What the agent's AI advisory call did: None when it made none.
            "llm_status": _advisory_call_status(m),
            "llm_provider": m.provider if m.advisory_call else None,
            "llm_model": (
                (m.advisory_call.returned_model or m.model) if m.advisory_call else None
            ),
            "llm_fallback_used": bool(m.fallback_used) if m.advisory_call else False,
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
        ai_case_summary=(
            scrub_and_mask_sensitive_text(dec_state.ai_case_summary).strip() or None
            if dec_state.ai_case_summary
            else None
        ),
        ai_case_summary_status=dec_state.ai_case_summary_status,
        ai_case_summary_model=(
            (dec_meta.advisory_call.returned_model or dec_meta.model)
            if dec_meta is not None and dec_meta.advisory_call is not None
            else None
        ),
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
