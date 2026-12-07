"""Legacy audit & UI projection bridge for Phase 2D LangGraph workflows.

Translates canonical `LoanCaseState` outputs into compatible representations for
`underwriting_runs` and UI result contexts without modifying `LoanCaseState`,
bypassing append-only triggers, leaking secrets/unmasked PII, or misrepresenting
LLM interpretations as deterministic/human-verified facts.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.agents.verification_agent import _AUTHORIZED_HUMAN_VERIFICATION_ROLES
from app.database.audit import (
    _build_masked_details_snapshot,
    _mask_field_display,
    get_audit_run_by_id,
    save_underwriting_run,
)
from app.database.reviews import (
    find_duplicate_review_submission,
    get_human_review_by_id,
    get_latest_review_for_run,
    insert_human_review_event,
)
from app.orchestration.langgraph_state import scrub_and_mask_sensitive_text
from app.schemas import (
    AgentLifecycleStatus,
    AgentStatus,
    AnomalyResult,
    CaseWorkflowStatus,
    ClassifiedDocument,
    DecisionOutcome,
    DecisionReason,
    DecisionReasoningResult,
    DocumentPackageResult,
    ExtractedField,
    HumanReviewAction,
    LoanCaseState,
    OrchestrationStatus,
    UnderwritingAnalysisResult,
)
from app.schemas.decision import DecisionReasoningResult as _DecisionModel
from app.utils.helpers import get_logger

logger = get_logger(__name__)

LANGGRAPH_PIPELINE_VERSION = "langgraph_v1"

_LIFECYCLE_TO_LEGACY_STATUS: Dict[AgentLifecycleStatus, AgentStatus] = {
    AgentLifecycleStatus.PENDING: AgentStatus.PENDING,
    AgentLifecycleStatus.RUNNING: AgentStatus.RUNNING,
    AgentLifecycleStatus.COMPLETED: AgentStatus.SUCCESS,
    AgentLifecycleStatus.PARTIAL: AgentStatus.SUCCESS,
    AgentLifecycleStatus.REQUIRES_REVIEW: AgentStatus.SUCCESS,
    AgentLifecycleStatus.FAILED: AgentStatus.FAILED,
    AgentLifecycleStatus.SKIPPED: AgentStatus.SKIPPED,
}


_scrub_and_mask = scrub_and_mask_sensitive_text


def _scrub_list(items: Optional[List[str]]) -> List[str]:
    return [_scrub_and_mask(str(item)) for item in (items or [])]


def _scrub_value(val: Any) -> Any:
    if isinstance(val, str):
        return _scrub_and_mask(val)
    if isinstance(val, dict):
        return {k: _scrub_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_scrub_value(v) for v in val]
    return val


def _scrub_dict_list(items: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    return [
        (
            _scrub_value(item)
            if isinstance(item, dict)
            else {"summary": _scrub_and_mask(str(item))}
        )
        for item in (items or [])
    ]


def confidence_to_pct(confidence: Any) -> Optional[float]:
    """Safely convert ConfidenceAssessment into a clamped [0, 100] percentage or None."""
    if confidence is None:
        return None
    val = getattr(confidence, "value", None)
    if val is None or isinstance(val, bool):
        return None
    try:
        numeric = float(val)
    except (TypeError, ValueError):
        return None
    scale = getattr(confidence, "scale", None)
    scale_str = str(getattr(scale, "value", scale) or "")
    if scale_str == "0_to_1" or (scale_str == "" and numeric <= 1.0):
        numeric *= 100.0
    return max(0.0, min(100.0, round(numeric, 2)))


def _derive_duration_ms(case_state: LoanCaseState) -> float:
    started = case_state.workflow.started_at
    completed = case_state.workflow.completed_at or case_state.workflow.updated_at
    if started is not None and completed is not None:
        diff = (completed - started).total_seconds() * 1000.0
        if diff >= 0.0:
            return round(diff, 2)
    return 0.0


def _derive_orchestration_status(case_state: LoanCaseState) -> OrchestrationStatus:
    statuses = case_state.workflow.agent_execution_statuses
    any_failed = any(m.status == AgentLifecycleStatus.FAILED for m in statuses.values())
    any_partial = any(
        m.status == AgentLifecycleStatus.PARTIAL for m in statuses.values()
    )
    wf_status = case_state.workflow.workflow_status

    if wf_status == CaseWorkflowStatus.FAILED or (
        any_failed and case_state.decision_reasoning.recommendation is None
    ):
        return OrchestrationStatus.FAILED
    if (
        wf_status == CaseWorkflowStatus.PARTIAL_COMPLETE
        or bool(case_state.documents.documents_missing)
        or any_failed
        or any_partial
    ):
        return OrchestrationStatus.PARTIAL_SUCCESS
    return OrchestrationStatus.SUCCESS


def _build_masked_document_package(
    case_state: LoanCaseState,
) -> Optional[DocumentPackageResult]:
    docs_state = case_state.documents
    if (
        not docs_state.document_references
        and not docs_state.documents_missing
        and not docs_state.extracted_fields
    ):
        return None

    masked_all_fields: Dict[str, ExtractedField] = {}
    fields_by_doc: Dict[str, Dict[str, ExtractedField]] = {}
    for fname, ef in sorted(docs_state.extracted_fields.items()):
        masked_val = _mask_field_display(fname, ef.value, ef.masked_value)
        safe_ev = _scrub_and_mask(ef.evidence)
        masked_ef = ef.model_copy(
            update={
                "value": masked_val,
                "masked_value": masked_val,
                "evidence": safe_ev,
                "validation_message": (
                    _scrub_and_mask(ef.validation_message)
                    if ef.validation_message
                    else None
                ),
            }
        )
        masked_all_fields[fname] = masked_ef
        fields_by_doc.setdefault(ef.source_document, {})[fname] = masked_ef

    docs_found: List[ClassifiedDocument] = []
    for ref in docs_state.document_references:
        doc_fields = dict(fields_by_doc.get(ref.document_id, {}))
        docs_found.append(
            ClassifiedDocument(
                document_id=ref.document_id,
                file_path=ref.document_id,
                document_type=ref.document_type,
                classification_confidence=float(ref.classification_confidence),
                classification_evidence=_scrub_and_mask(ref.classification_evidence),
                classification_status=ref.classification_status,
                is_scanned=bool(ref.is_scanned),
                extraction_method=ref.extraction_method,
                page_count=int(ref.page_count),
                content_sha256=ref.content_sha256,
                extracted_fields=doc_fields,
                field_validations=dict(ref.field_validations),
                is_reconstructed=True,
                reconstruction_source="langgraph_projection",
            )
        )

    proc_status = str(docs_state.processing_status or "").strip().lower()
    if not proc_status:
        if docs_state.status == AgentLifecycleStatus.FAILED:
            proc_status = "failed"
        elif docs_state.documents_missing:
            proc_status = "partial"
        else:
            proc_status = "completed"

    return DocumentPackageResult(
        applicant_id=case_state.identity.applicant_id,
        package_dir=f"langgraph://{case_state.identity.application_id}",
        documents_found=docs_found,
        documents_missing=list(docs_state.documents_missing),
        expected_documents=[],
        is_complete=not bool(docs_state.documents_missing),
        processing_status=proc_status,
        all_extracted_fields=masked_all_fields,
        is_reconstructed=True,
        reconstruction_source="langgraph_projection",
    )


_DET_FINDING_STATUS_RE = re.compile(r"^\[DETERMINISTIC\s*\|\s*([A-Z_]+)\]")


def _derive_document_verification_status(case_state: LoanCaseState) -> str:
    """Derive live document verification status without overclaiming human verification."""
    existing_dec = case_state.decision_reasoning.decision_result
    existing_dec_status = (
        str(existing_dec.document_verification_status or "").strip().upper()
        if existing_dec is not None
        else ""
    )

    docs_state = case_state.documents
    ver_state = case_state.verification
    ext_val = docs_state.extraction_validation_results or {}
    proc_errs = [str(e).lower() for e in (ext_val.get("processing_errors") or [])]

    det_statuses: List[str] = []
    for entry in ver_state.verification_findings:
        m = _DET_FINDING_STATUS_RE.match(str(entry).strip())
        if m:
            det_statuses.append(m.group(1).strip().upper())

    # 1. Cross-source discrepancies / field conflicts fail loudly as CONFLICT
    if (
        ver_state.discrepancies
        or any(st == "INCONSISTENT" for st in det_statuses)
        or bool(ext_val.get("field_conflicts"))
    ):
        return "CONFLICT"

    # 2. OCR failures, unreadable packages, or unavailable evidence -> UNAVAILABLE
    has_ocr_or_read_failure = (
        docs_state.processing_status in ("failed", "unavailable")
        or docs_state.status
        in (AgentLifecycleStatus.FAILED, AgentLifecycleStatus.SKIPPED)
        or existing_dec_status in ("FAILED", "UNAVAILABLE")
        or (
            int(ext_val.get("failed_pages") or 0) > 0
            and not docs_state.extracted_fields
        )
        or any(
            tok in err_txt
            for err_txt in proc_errs
            for tok in ("ocr", "unreadable", "corrupt", "failed")
        )
        or (
            not docs_state.document_references
            and not docs_state.extracted_fields
            and not docs_state.documents_missing
            and not det_statuses
        )
        or (
            bool(det_statuses)
            and all(st == "UNAVAILABLE" for st in det_statuses)
            and not docs_state.documents_missing
        )
    )
    if has_ocr_or_read_failure:
        return "UNAVAILABLE"

    # 3. Genuine missing required documents always keep status INCOMPLETE
    if docs_state.documents_missing:
        return "INCOMPLETE"

    # 4. Extraction validation defects or unclassified files -> UNVERIFIED
    if (
        ext_val.get("invalid_fields")
        or ext_val.get("ambiguous_fields")
        or ext_val.get("unclassified_documents")
        or existing_dec_status == "UNVERIFIED"
        or any(st == "UNVERIFIED" for st in det_statuses)
    ):
        return "UNVERIFIED"

    # 5. HUMAN_VERIFIED requires explicit authorized human APPROVE AND complete deterministic verification
    supp_cutoffs: List[datetime] = []
    if case_state.workflow.last_supplementary_reprocess_at is not None:
        dt_top = case_state.workflow.last_supplementary_reprocess_at
        supp_cutoffs.append(
            dt_top.replace(tzinfo=timezone.utc)
            if dt_top.tzinfo is None
            else dt_top.astimezone(timezone.utc)
        )
    for item in case_state.workflow.additional_info_evidence or []:
        if not isinstance(item, dict):
            continue
        for key in (
            "reprocessed_at",
            "supplementary_reprocessed_at",
            "uploaded_at",
            "timestamp",
        ):
            raw_ts = item.get(key)
            if raw_ts:
                try:
                    dt_item = datetime.fromisoformat(
                        str(raw_ts).strip().replace("Z", "+00:00")
                    )
                    supp_cutoffs.append(
                        dt_item.replace(tzinfo=timezone.utc)
                        if dt_item.tzinfo is None
                        else dt_item.astimezone(timezone.utc)
                    )
                except Exception:
                    pass
    supplementary_cutoff = max(supp_cutoffs) if supp_cutoffs else None

    def _is_post_supplementary_approval(ev: Any) -> bool:
        if ev.action != HumanReviewAction.APPROVE:
            return False
        if not bool(str(ev.reviewer_id or "").strip()):
            return False
        if (
            str(ev.reviewer_role or "").strip().upper()
            not in _AUTHORIZED_HUMAN_VERIFICATION_ROLES
        ):
            return False
        if supplementary_cutoff is None:
            return True
        ev_ts = ev.review_timestamp
        if ev_ts is None:
            return False
        ev_utc = (
            ev_ts.replace(tzinfo=timezone.utc)
            if ev_ts.tzinfo is None
            else ev_ts.astimezone(timezone.utc)
        )
        return ev_utc > supplementary_cutoff

    has_authorized_approval = any(
        _is_post_supplementary_approval(ev)
        for ev in case_state.workflow.human_review_events
    )
    if (
        has_authorized_approval
        and (
            bool(ver_state.verified_fields)
            or any(st == "HUMAN_VERIFIED" for st in det_statuses)
        )
        and not ver_state.unresolved_questions
        and not any(
            st in ("CONSISTENT", "INCONSISTENT", "UNVERIFIED", "UNAVAILABLE")
            for st in det_statuses
        )
    ):
        return "HUMAN_VERIFIED"

    # 6. Automated cross-source agreement (including legacy "VERIFIED") -> CONSISTENT
    if (
        any(st in ("CONSISTENT", "HUMAN_VERIFIED") for st in det_statuses)
        or existing_dec_status in ("CONSISTENT", "VERIFIED")
        or bool(docs_state.document_references)
    ):
        return "CONSISTENT"

    if existing_dec_status == "INCOMPLETE":
        return "INCOMPLETE"

    return "UNVERIFIED"


def _build_projection_metadata(
    case_state: LoanCaseState,
    *,
    run_id: str,
    thread_id: Optional[str],
    pipeline_version: str,
    initiated_by_user_id: Optional[str],
    initiated_by_username: Optional[str],
    initiated_by_role: Optional[str],
    budget_summary: Optional[Dict[str, Any]],
    execution_history: Optional[List[Dict[str, Any]]],
) -> Dict[str, Any]:
    ev_refs = [
        {
            "evidence_id": ev.evidence_id,
            "source_type": ev.source_type.value,
            "document_id": ev.document_id or ev.source_document,
            "field_or_section": ev.field_or_section,
            "verification_status": ev.verification_status,
            "is_inference": bool(ev.is_inference),
        }
        for sym_list in (
            case_state.documents.evidence_references,
            case_state.verification.evidence_references,
            case_state.financial_analysis.evidence_references,
            case_state.fraud_investigation.supporting_evidence,
            case_state.credit_risk.evidence_references,
            case_state.decision_reasoning.evidence_references,
        )
        for ev in sym_list
    ]

    llm_advisory_notes = [
        {
            "section": sec,
            "text": _scrub_and_mask(txt),
            "source_type": "LLM_INTERPRETATION",
            "is_inference": True,
        }
        for sec, txt in (
            (
                "verification",
                next(
                    (
                        item
                        for item in case_state.verification.verification_findings
                        if "LLM" in item or "interpretation" in item.lower()
                    ),
                    None,
                ),
            ),
            ("credit_risk", case_state.credit_risk.risk_interpretation),
        )
        if txt
    ]

    sanitized_budget: Optional[Dict[str, Any]] = None
    if isinstance(budget_summary, dict):
        sanitized_budget = {
            "active_calls": int(budget_summary.get("active_calls") or 0),
            "reserved_open_usd": float(budget_summary.get("reserved_open_usd") or 0.0),
            "settled_total_usd": float(budget_summary.get("settled_total_usd") or 0.0),
            "committed_total_usd": float(
                budget_summary.get("committed_total_usd") or 0.0
            ),
        }

    sanitized_history: List[Dict[str, Any]] = []
    if execution_history:
        for row in execution_history:
            sanitized_history.append(
                {
                    "node_name": row.get("node_name"),
                    "agent_id": row.get("agent_id"),
                    "attempt_number": row.get("attempt_number"),
                    "status": row.get("status"),
                    "provider": row.get("provider"),
                    "model": row.get("model"),
                    "fallback_used": bool(row.get("fallback_used", False)),
                    "total_tokens": row.get("total_tokens"),
                    "estimated_cost_usd": row.get("estimated_cost_usd"),
                    "cost_basis": row.get("cost_basis"),
                    "duration_ms": row.get("duration_ms"),
                    "routing_decision": _scrub_and_mask(row.get("routing_decision")),
                    "error_code": row.get("error_code"),
                    "error_message": (
                        _scrub_and_mask(row.get("error_message"))
                        if row.get("error_message")
                        else None
                    ),
                }
            )

    return {
        "pipeline_identifier": pipeline_version,
        "thread_id": thread_id,
        "run_id": run_id,
        "workflow_status": case_state.workflow.workflow_status.value,
        "state_version": case_state.workflow.state_version,
        "human_review_required": True,
        "final_loan_execution_authorized": False,
        "human_review_status": case_state.workflow.human_review_status.value,
        "parent_thread_id": case_state.workflow.parent_thread_id,
        "parent_run_id": case_state.workflow.parent_run_id,
        "parent_review_id": case_state.workflow.parent_review_id,
        "is_correction": bool(
            case_state.workflow.parent_review_id
            or case_state.workflow.workflow_status == CaseWorkflowStatus.CORRECTED
        ),
        "additional_info_evidence_count": len(
            case_state.workflow.additional_info_evidence
        ),
        "last_transition_reason": case_state.workflow.last_transition_reason,
        "initiated_by_user_id": initiated_by_user_id,
        "initiated_by_username": initiated_by_username,
        "initiated_by_role": initiated_by_role,
        "verification_summary": {
            "status": case_state.verification.status.value,
            "verification_state": _derive_document_verification_status(case_state),
            "discrepancy_count": len(case_state.verification.discrepancies),
            "unresolved_questions": [
                _scrub_and_mask(q) for q in case_state.verification.unresolved_questions
            ],
        },
        "financial_summary": {
            "status": case_state.financial_analysis.status.value,
            "calculated_financial_ratios": dict(
                case_state.financial_analysis.calculated_financial_ratios
            ),
            "deterministic_source_version": case_state.financial_analysis.deterministic_source_version,
        },
        "fraud_summary": {
            "status": case_state.fraud_investigation.investigation_status.value,
            "severity": case_state.fraud_investigation.severity.value,
            "proof_of_fraud_claimed": False,
            "indicator_count": len(case_state.fraud_investigation.anomaly_indicators),
            "unresolved_concerns": [
                _scrub_and_mask(c)
                for c in case_state.fraud_investigation.unresolved_concerns
            ],
        },
        "credit_risk_summary": {
            "status": case_state.credit_risk.status.value,
            "risk_score": case_state.credit_risk.risk_score,
            "risk_category": (
                case_state.credit_risk.risk_category.value
                if case_state.credit_risk.risk_category
                else None
            ),
            "model_version": case_state.credit_risk.model_version,
        },
        "specialist_statuses": {
            k: {
                "agent_id": m.agent_id.value,
                "status": m.status.value,
                "attempt_number": m.attempt_number,
                "provider": m.provider,
                "model": m.model,
                "fallback_used": bool(m.fallback_used),
                "duration_ms": m.duration_ms,
                "error_code": m.error_code,
            }
            for k, m in sorted(case_state.workflow.agent_execution_statuses.items())
        },
        "advisory_llm_interpretations": llm_advisory_notes,
        "evidence_references": ev_refs,
        "budget_summary": sanitized_budget,
        "execution_history": sanitized_history,
    }


def project_case_state_to_audit_run(
    case_state: LoanCaseState,
    *,
    run_id: str,
    thread_id: Optional[str] = None,
    pipeline_version: str = LANGGRAPH_PIPELINE_VERSION,
    duration_ms: Optional[float] = None,
    initiated_by_user_id: Optional[str] = None,
    initiated_by_username: Optional[str] = None,
    initiated_by_role: Optional[str] = None,
    budget_summary: Optional[Dict[str, Any]] = None,
    execution_history: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[UnderwritingAnalysisResult, DecisionReasoningResult, Dict[str, Any]]:
    """Convert canonical LoanCaseState into legacy UnderwritingAnalysisResult + DecisionReasoningResult."""
    app_id = case_state.identity.application_id
    applicant_id = case_state.identity.applicant_id
    doc_pkg = _build_masked_document_package(case_state)
    orch_status = _derive_orchestration_status(case_state)

    anom = case_state.fraud_investigation.anomaly_result
    if anom is not None:
        masked_flags = [
            f.model_copy(
                update={
                    "description": _scrub_and_mask(f.description),
                    "evidence": _scrub_and_mask(f.evidence) if f.evidence else None,
                    "expected_value": (
                        _scrub_and_mask(str(f.expected_value))
                        if f.expected_value is not None
                        else None
                    ),
                    "observed_value": (
                        _scrub_and_mask(str(f.observed_value))
                        if f.observed_value is not None
                        else None
                    ),
                }
            )
            for f in anom.flags
        ]
        anom = anom.model_copy(
            update={
                "flags": masked_flags,
                "missing_evidence": _scrub_list(anom.missing_evidence),
                "summary": _scrub_and_mask(anom.summary),
            }
        )
    elif (
        case_state.fraud_investigation.anomaly_indicators
        or case_state.fraud_investigation.unresolved_concerns
    ):
        anom = AnomalyResult(
            applicant_id=applicant_id,
            flags=[
                f.model_copy(
                    update={
                        "description": _scrub_and_mask(f.description),
                        "evidence": (
                            _scrub_and_mask(f.evidence) if f.evidence else None
                        ),
                    }
                )
                for f in case_state.fraud_investigation.anomaly_indicators
            ],
            severity=case_state.fraud_investigation.severity,
            anomaly_score=0.0,
            has_anomalies=bool(case_state.fraud_investigation.anomaly_indicators),
            missing_evidence=_scrub_list(
                case_state.fraud_investigation.unresolved_concerns
            ),
            summary="Projected fraud investigation findings.",
        )

    from app.schemas.underwriting import AgentExecutionStatus

    agent_statuses: Dict[str, AgentExecutionStatus] = {}
    for key, meta in sorted(case_state.workflow.agent_execution_statuses.items()):
        legacy_st = _LIFECYCLE_TO_LEGACY_STATUS.get(meta.status, AgentStatus.PENDING)
        err_safe = _scrub_and_mask(meta.error_message) if meta.error_message else None
        agent_statuses[key] = AgentExecutionStatus(
            agent_name=key,
            status=legacy_st,
            success=(
                True
                if legacy_st == AgentStatus.SUCCESS
                else (False if legacy_st == AgentStatus.FAILED else None)
            ),
            output_available=meta.status
            in {
                AgentLifecycleStatus.COMPLETED,
                AgentLifecycleStatus.PARTIAL,
                AgentLifecycleStatus.REQUIRES_REVIEW,
            },
            error=err_safe,
            duration_ms=meta.duration_ms,
            started_at=meta.started_at,
            completed_at=meta.completed_at,
        )

    total_ms = (
        round(float(duration_ms), 2)
        if duration_ms is not None
        else _derive_duration_ms(case_state)
    )
    analysis = UnderwritingAnalysisResult(
        application_id=app_id,
        applicant_id=applicant_id,
        orchestration_status=orch_status,
        document_result=doc_pkg,
        eligibility_result=case_state.decision_reasoning.eligibility_outcome,
        risk_result=case_state.credit_risk.ml_risk_result,
        anomaly_result=anom,
        agent_statuses=agent_statuses,
        validation_warnings=_scrub_list(case_state.workflow.errors),
        consistency_conflicts=_scrub_dict_list(case_state.verification.discrepancies),
        has_unresolved_conflicts=bool(case_state.verification.discrepancies),
        pipeline_started_at=case_state.workflow.started_at,
        pipeline_completed_at=case_state.workflow.completed_at
        or case_state.workflow.updated_at,
        total_duration_ms=total_ms,
        pipeline_version=pipeline_version,
        audit_run_id=run_id,
        error_message=(
            _scrub_and_mask(case_state.workflow.errors[-1])
            if case_state.workflow.errors
            else None
        ),
    )

    dec_state = case_state.decision_reasoning
    existing_dec = dec_state.decision_result
    doc_ver_status = _derive_document_verification_status(case_state)

    if existing_dec is not None:
        safe_reasons = [
            r.model_copy(
                update={
                    "description": _scrub_and_mask(r.description),
                    "evidence": _scrub_and_mask(r.evidence) if r.evidence else None,
                }
            )
            for r in existing_dec.reasons
        ]
        decision = existing_dec.model_copy(
            update={
                "reasons": safe_reasons,
                "summary": _scrub_and_mask(existing_dec.summary),
                "positive_factors": _scrub_list(existing_dec.positive_factors),
                "negative_factors": _scrub_list(existing_dec.negative_factors),
                "blocking_factors": _scrub_list(existing_dec.blocking_factors),
                "supporting_evidence": _scrub_dict_list(
                    existing_dec.supporting_evidence
                ),
                "review_reasons": _scrub_list(existing_dec.review_reasons),
                "validation_warnings": _scrub_list(existing_dec.validation_warnings),
                "consistency_conflicts": _scrub_dict_list(
                    existing_dec.consistency_conflicts
                ),
                "human_review_required": True,
                "requires_manual_review": True,
                "reasoning_version": pipeline_version,
                "document_verification_status": doc_ver_status,
                "agent_statuses": {
                    k: st.status.value for k, st in agent_statuses.items()
                },
            }
        )
    else:
        conf_val = confidence_to_pct(dec_state.confidence)
        if conf_val is None:
            conf_val = 0.0
        safe_reasons = [
            DecisionReason(
                code=r.code,
                category=r.category,
                severity=r.severity,
                description=_scrub_and_mask(r.description),
                evidence=_scrub_and_mask(r.evidence) if r.evidence else None,
                source_agent=r.source_agent,
            )
            for r in dec_state.reasons
        ]
        summary_msg = (
            "Workflow incomplete or failed prior to full decision synthesis; human review required."
            if orch_status != OrchestrationStatus.SUCCESS
            else "Automated LangGraph underwriting evaluation completed; human review required."
        )
        decision = _DecisionModel(
            application_id=app_id,
            applicant_id=applicant_id,
            recommendation=dec_state.recommendation or DecisionOutcome.MANUAL_REVIEW,
            confidence=max(0.0, min(100.0, conf_val)),
            human_review_required=True,
            requires_manual_review=True,
            reasons=safe_reasons,
            summary=summary_msg,
            reasoning_version=pipeline_version,
            eligibility_status=(
                dec_state.eligibility_outcome.status.value
                if dec_state.eligibility_outcome
                else "UNAVAILABLE"
            ),
            risk_category=(
                case_state.credit_risk.risk_category.value
                if case_state.credit_risk.risk_category
                else "UNAVAILABLE"
            ),
            risk_score=case_state.credit_risk.risk_score,
            fraud_status=case_state.fraud_investigation.severity.value,
            document_verification_status=doc_ver_status,
            missing_documents=list(case_state.documents.documents_missing),
            validation_warnings=[
                _scrub_and_mask(w) for w in case_state.workflow.errors
            ],
            review_reasons=[
                _scrub_and_mask(r) for r in dec_state.outstanding_review_requirements
            ],
            agent_statuses={k: st.status.value for k, st in agent_statuses.items()},
            consistency_conflicts=list(case_state.verification.discrepancies),
        )

    projection_meta = _build_projection_metadata(
        case_state,
        run_id=run_id,
        thread_id=thread_id,
        pipeline_version=pipeline_version,
        initiated_by_user_id=initiated_by_user_id,
        initiated_by_username=initiated_by_username,
        initiated_by_role=initiated_by_role,
        budget_summary=budget_summary,
        execution_history=execution_history,
    )
    return analysis, decision, projection_meta


def persist_legacy_audit_projection(
    case_state: LoanCaseState,
    *,
    run_id: str,
    thread_id: Optional[str] = None,
    pipeline_version: str = LANGGRAPH_PIPELINE_VERSION,
    duration_ms: Optional[float] = None,
    initiated_by_user_id: Optional[str] = None,
    initiated_by_username: Optional[str] = None,
    initiated_by_role: Optional[str] = None,
    budget_summary: Optional[Dict[str, Any]] = None,
    execution_history: Optional[List[Dict[str, Any]]] = None,
    db_path: Optional[str] = None,
) -> Optional[str]:
    """Idempotently project LangGraph workflow run & review events to legacy audit tables.

    NOTE on transaction boundary: LangGraph SqliteSaver checkpoints and workflow_store
    commits happen separately from legacy `underwriting_runs` / `human_review_events`.
    This function never updates or deletes append-only rows and is safe to retry.
    """
    if not run_id:
        return None

    existing = get_audit_run_by_id(run_id, db_path=db_path)
    if existing is None:
        analysis, decision, projection_meta = project_case_state_to_audit_run(
            case_state,
            run_id=run_id,
            thread_id=thread_id,
            pipeline_version=pipeline_version,
            duration_ms=duration_ms,
            initiated_by_user_id=initiated_by_user_id,
            initiated_by_username=initiated_by_username,
            initiated_by_role=initiated_by_role,
            budget_summary=budget_summary,
            execution_history=execution_history,
        )
        save_underwriting_run(
            analysis=analysis,
            decision=decision,
            execution_time_ms=float(analysis.total_duration_ms or 0.0),
            run_id=run_id,
            initiated_by_user_id=initiated_by_user_id,
            initiated_by_username=initiated_by_username,
            initiated_by_role=initiated_by_role,
            extra_snapshot_metadata={
                "workflow_thread_id": thread_id,
                "langgraph_projection": projection_meta,
            },
            db_path=db_path,
        )

    # Mirror any unprojected HumanReviewEvent entries safely without duplicating hashes or violating FK
    for ev in case_state.workflow.human_review_events:
        if get_human_review_by_id(ev.review_id, db_path=db_path) is not None:
            continue
        if (
            ev.submission_hash
            and find_duplicate_review_submission(ev.submission_hash, db_path=db_path)
            is not None
        ):
            continue
        latest_db_rev = get_latest_review_for_run(run_id, db_path=db_path)
        db_prev_status = (
            latest_db_rev["new_review_status"]
            if latest_db_rev is not None
            else (
                ev.previous_review_status.value
                if ev.is_correction and ev.parent_review_id
                else "PENDING"
            )
        )
        if not ev.is_correction and db_prev_status == ev.new_review_status.value:
            continue
        payload = ev.model_dump(mode="json")
        payload["source_run_id"] = run_id
        payload["previous_review_status"] = db_prev_status
        payload["decision_reason"] = _scrub_and_mask(ev.decision_reason)
        if ev.comments:
            payload["comments"] = _scrub_and_mask(ev.comments)
        try:
            insert_human_review_event(payload, db_path=db_path)
        except Exception as exc:
            logger.warning(
                "Retryable legacy human review mirror skipped for '%s': %s",
                ev.review_id,
                exc,
            )

    return run_id


def project_case_state_to_ui_context(
    case_state: LoanCaseState,
    *,
    run_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    duration_ms: Optional[float] = None,
    audit_persisted: bool = False,
    audit_error: Optional[str] = None,
    source_mode: str = "langgraph",
    pipeline_version: str = LANGGRAPH_PIPELINE_VERSION,
    initiated_by_user_id: Optional[str] = None,
    initiated_by_username: Optional[str] = None,
    initiated_by_role: Optional[str] = None,
    budget_summary: Optional[Dict[str, Any]] = None,
    execution_history: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Build normalized masked presentation dictionary compatible with UI result components."""
    resolved_run_id = run_id or ""
    analysis, decision, projection_meta = project_case_state_to_audit_run(
        case_state,
        run_id=resolved_run_id,
        thread_id=thread_id,
        pipeline_version=pipeline_version,
        duration_ms=duration_ms,
        initiated_by_user_id=initiated_by_user_id,
        initiated_by_username=initiated_by_username,
        initiated_by_role=initiated_by_role,
        budget_summary=budget_summary,
        execution_history=execution_history,
    )
    details_snapshot = _build_masked_details_snapshot(analysis, decision)
    doc_pkg = details_snapshot.get("document_package")
    if isinstance(doc_pkg, dict) and doc_pkg.get("documents_found"):
        for d in doc_pkg["documents_found"]:
            if not d.get("filename") and d.get("document_id"):
                d["filename"] = os.path.basename(str(d["document_id"]))

    return {
        "source_mode": source_mode,
        "pipeline_version": pipeline_version,
        "application_id": analysis.application_id,
        "run_id": resolved_run_id,
        "thread_id": thread_id,
        "timestamp": str(decision.timestamp),
        "pipeline_status": analysis.orchestration_status.value,
        "workflow_status": case_state.workflow.workflow_status.value,
        "human_review_status": case_state.workflow.human_review_status.value,
        "human_review_required": True,
        "final_loan_execution_authorized": False,
        "duration_ms": float(analysis.total_duration_ms or 0.0),
        "audit_persisted": bool(audit_persisted),
        "audit_error": audit_error,
        "recommendation": decision.recommendation.value,
        "confidence": float(decision.confidence),
        "summary": decision.summary,
        "eligibility_status": decision.eligibility_status or "UNAVAILABLE",
        "risk_category": decision.risk_category or "UNAVAILABLE",
        "risk_score": decision.risk_score,
        "fraud_status": decision.fraud_status or "UNAVAILABLE",
        "document_verification_status": decision.document_verification_status
        or "UNAVAILABLE",
        "missing_documents": list(decision.missing_documents),
        "validation_warnings": list(decision.validation_warnings),
        "material_anomalies": list(decision.material_anomalies),
        "review_reasons": list(decision.review_reasons),
        "blocking_factors": list(decision.blocking_factors),
        "positive_factors": list(decision.positive_factors),
        "negative_factors": list(decision.negative_factors),
        "reasons": [r.model_dump() for r in decision.reasons],
        "consistency_conflicts": list(decision.consistency_conflicts),
        "agent_statuses": dict(decision.agent_statuses),
        "agent_execution_details": details_snapshot.get("agent_execution_details", {}),
        "document_package": doc_pkg,
        "eligibility": details_snapshot.get("eligibility"),
        "risk": details_snapshot.get("risk"),
        "anomaly": details_snapshot.get("anomaly"),
        "langgraph_projection": projection_meta,
        "budget_summary": projection_meta.get("budget_summary"),
    }


__all__ = [
    "LANGGRAPH_PIPELINE_VERSION",
    "persist_legacy_audit_projection",
    "project_case_state_to_audit_run",
    "project_case_state_to_ui_context",
]
