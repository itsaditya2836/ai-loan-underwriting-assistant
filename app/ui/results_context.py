"""Pure view-context builders for the results and review screens (split from views_results, audit F-22)."""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from app.database.audit import get_applicant_run_history, get_audit_run_by_id
from app.document_processing.applicant_reference import has_legacy_reference_diagnostics
from app.schemas.decision import DecisionReasoningResult
from app.schemas.review import ReviewStatus
from app.schemas.underwriting import UnderwritingAnalysisResult
from app.ui.components import (
    format_eligibility_metrics_summary,
)
from app.ui.services import (
    mask_extracted_value,
)
from app.ui.state import (
    get_live_result,
)


def workflow_execution_summary(thread_state: Dict[str, Any]) -> Dict[str, str]:
    thread = thread_state.get("thread") or {}
    summary = thread_state.get("state_summary") or {}
    status = str(
        thread.get("workflow_status") or summary.get("workflow_status") or ""
    ).lower()
    limited = bool(summary.get("documents_missing")) or any(
        str(value).lower() in {"failed", "partial", "requires_review", "skipped"}
        for value in (summary.get("agent_statuses") or {}).values()
    )
    detail = (
        "Evaluation completed with limitations" if limited else "Evaluation completed"
    )
    if thread.get("reconciliation_pending") or status in {"interrupted", "recoverable"}:
        label, detail = "Recoverable interruption", "Authorized recovery is required"
    elif status == "failed":
        label, detail = "Failed", "See the workflow timeline for the recorded failure"
    elif status in {"human_reviewed", "approved", "rejected", "corrected"}:
        label = "Finalized"
    elif status == "awaiting_human_review":
        label = "Awaiting human review"
    elif status in {
        "escalated",
        "awaiting_additional_information",
        "investigation_required",
    }:
        label = "Awaiting follow-up"
    elif status == "partial_complete" or (status == "completed" and limited):
        label, detail = "Evaluation completed with limitations", ""
    elif status == "completed" or (summary.get("recommendation") and not status):
        label, detail = "Evaluation completed", ""
    elif status and status != "created":
        label, detail = "Running", "Evaluation is in progress"
    else:
        label, detail = "Not started", "No evaluation has started"
    return {"execution_status": label, "execution_detail": detail}


def _context_from_workflow_state(thread_state: Dict[str, Any]) -> Dict[str, Any]:
    """Adapt an allowlisted WorkflowStateResponse projection cleanly into view context."""
    thread = thread_state.get("thread") or {}
    summary = thread_state.get("state_summary") or {}
    wf_status = str(
        thread.get("workflow_status") or summary.get("workflow_status") or ""
    )
    missing_docs = list(summary.get("documents_missing") or [])
    pipe_status = (
        "FAILED"
        if wf_status.lower() == "failed"
        else (
            "PARTIAL_SUCCESS"
            if (wf_status.lower() == "partial_complete" or missing_docs)
            else "SUCCESS"
        )
    )
    fraud_sev = str(summary.get("fraud_severity") or "UNAVAILABLE")

    fraud_obj = summary.get("fraud")
    anomaly_ctx: Optional[Dict[str, Any]] = None
    if isinstance(fraud_obj, dict) and fraud_obj:
        is_fraud_unavail = (
            fraud_obj.get("available") is False
            or str(fraud_obj.get("severity") or "").upper() in {"UNAVAILABLE", "FAILED"}
            or str(fraud_obj.get("status") or "").upper() == "UNAVAILABLE"
        )
        if not is_fraud_unavail:
            anomaly_ctx = dict(fraud_obj)

    doc_pkg_raw = summary.get("document_package")
    if isinstance(doc_pkg_raw, dict) and doc_pkg_raw:
        doc_pkg_ctx = dict(doc_pkg_raw)
    else:
        doc_pkg_ctx = {
            "processing_status": "partial" if missing_docs else "completed",
            "documents_found": [],
            "documents_missing": missing_docs,
            "missing_fields": {},
            "invalid_fields": {},
            "ambiguous_fields": {},
        }

    exec_details_raw = dict(summary.get("agent_execution_details") or {})
    agent_statuses_ctx: Dict[str, Dict[str, Any]] = {}
    for k, v in (summary.get("agent_statuses") or {}).items():
        if isinstance(v, dict):
            st_val = str(v.get("status") or "UNAVAILABLE")
            agent_statuses_ctx[k] = {
                "status": st_val,
                "output_available": bool(
                    v.get(
                        "output_available",
                        st_val.lower() not in {"failed", "unavailable"},
                    )
                ),
            }
        else:
            st_val = str(v or "UNAVAILABLE")
            agent_statuses_ctx[k] = {
                "status": st_val,
                "output_available": st_val.lower() not in {"failed", "unavailable"},
            }
    if not exec_details_raw and agent_statuses_ctx:
        exec_details_raw = {
            k: {
                "status": val["status"],
                "output_available": val["output_available"],
                "duration_ms": "—",
                "error": None,
            }
            for k, val in agent_statuses_ctx.items()
        }

    elig_raw = summary.get("eligibility")
    risk_raw = summary.get("risk")
    execution = workflow_execution_summary(thread_state)
    # While the agents run, the projection has no recommendation, eligibility
    # or risk yet. Flag it so screens show progress instead of the defaults
    # below (MANUAL_REVIEW, 0 % confidence, UNAVAILABLE), which read as a result.
    in_progress = execution["execution_status"] in {
        "Running",
        "Not started",
    } and not summary.get("recommendation")

    return {
        "source_mode": "langgraph",
        "thread_id": thread.get("thread_id"),
        "workflow_status": wf_status or "ACTIVE",
        "human_review_status": thread.get("human_review_status")
        or summary.get("human_review_status")
        or ReviewStatus.PENDING.value,
        "run_id": thread.get("latest_run_id"),
        "pipeline_status": pipe_status,
        **execution,
        "in_progress": in_progress,
        "duration_ms": 0.0,
        "audit_persisted": bool(thread_state.get("legacy_projection_synced")),
        "audit_error": None,
        "recommendation": str(summary.get("recommendation") or "MANUAL_REVIEW"),
        "confidence": float(summary.get("confidence_pct") or 0.0),
        "eligibility_status": str(summary.get("eligibility_status") or "UNAVAILABLE"),
        "risk_category": str(summary.get("risk_category") or "UNAVAILABLE"),
        "risk_score": summary.get("risk_score"),
        "fraud_status": fraud_sev,
        "document_verification_status": str(
            summary.get("document_verification_status") or "UNVERIFIED"
        ),
        "summary": (
            f"LangGraph workflow thread {thread.get('thread_id')} "
            f"(status: {wf_status or 'ACTIVE'}, human review: {thread.get('human_review_status', 'PENDING')})."
        ),
        "reasons": list(summary.get("reasons") or []),
        "review_reasons": list(summary.get("outstanding_review_requirements") or []),
        "positive_factors": list(summary.get("positive_factors") or []),
        "negative_factors": list(summary.get("negative_factors") or []),
        "blocking_factors": list(
            summary.get("blocking_factors") or summary.get("errors") or []
        ),
        "consistency_conflicts": list(summary.get("consistency_conflicts") or []),
        "missing_documents": missing_docs,
        "agent_statuses": agent_statuses_ctx,
        "agent_execution_details": exec_details_raw,
        "document_package": doc_pkg_ctx,
        "eligibility": dict(elig_raw) if isinstance(elig_raw, dict) else None,
        "financial_dti_ratio": summary.get("financial_dti_ratio"),
        "risk": dict(risk_raw) if isinstance(risk_raw, dict) else None,
        "anomaly": anomaly_ctx,
    }


def workflow_ctx_to_run_record(
    wf_ctx: Dict[str, Any],
    thread_meta: Dict[str, Any],
    *,
    fallback_run_id: bool = False,
) -> Dict[str, Any]:
    """Build a legacy-compatible run_record projection from `_context_from_workflow_state`."""
    run_id = wf_ctx.get("run_id") or (
        str(thread_meta.get("thread_id") or "") if fallback_run_id else None
    )
    missing_docs = list(wf_ctx.get("missing_documents") or [])
    return {
        "run_id": run_id,
        "thread_id": wf_ctx.get("thread_id") or thread_meta.get("thread_id"),
        "application_id": str(thread_meta.get("application_id") or ""),
        "recommendation": wf_ctx.get("recommendation") or "MANUAL_REVIEW",
        "pipeline_status": wf_ctx.get("pipeline_status") or "SUCCESS",
        "decision_confidence": float(wf_ctx.get("confidence") or 0.0),
        "eligibility_status": wf_ctx.get("eligibility_status") or "UNAVAILABLE",
        "risk_category": wf_ctx.get("risk_category") or "UNAVAILABLE",
        "risk_score": wf_ctx.get("risk_score"),
        "anomaly_severity": wf_ctx.get("fraud_status") or "UNAVAILABLE",
        "documents_missing_count": len(missing_docs),
        "summary_narrative": wf_ctx.get("summary") or "",
        "reasons": list(wf_ctx.get("reasons") or []),
        "review_reasons": list(wf_ctx.get("review_reasons") or []),
        "consistency_conflicts": list(wf_ctx.get("consistency_conflicts") or []),
        "positive_factors": list(wf_ctx.get("positive_factors") or []),
        "negative_factors": list(wf_ctx.get("negative_factors") or []),
        "blocking_factors": list(wf_ctx.get("blocking_factors") or []),
        "initiated_by_user_id": thread_meta.get("initiated_by_user_id"),
        "details_snapshot": {
            "eligibility": wf_ctx.get("eligibility"),
            "risk": wf_ctx.get("risk"),
            "anomaly": wf_ctx.get("anomaly"),
            "fraud_status": wf_ctx.get("fraud_status") or "UNAVAILABLE",
            "document_verification_status": wf_ctx.get("document_verification_status")
            or "UNVERIFIED",
            "document_package": wf_ctx.get("document_package") or {},
            "agent_execution_details": wf_ctx.get("agent_execution_details") or {},
        },
    }


def _normalize_view_context(
    selected_app_id: Optional[str],
    selected_run_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Build unified presentation dictionary from live result or SQLite audit snapshot."""
    live = get_live_result(selected_app_id)
    if live and (
        not selected_run_id
        or live.get("run_id") == selected_run_id
        or not selected_run_id
    ):
        analysis: UnderwritingAnalysisResult = live["analysis"]
        decision: DecisionReasoningResult = live["decision"]
        return _context_from_models(
            analysis=analysis,
            decision=decision,
            run_id=live.get("run_id"),
            duration_ms=live.get("duration_ms", analysis.total_duration_ms or 0.0),
            audit_persisted=live.get("audit_persisted", analysis.audit_persisted),
            audit_error=live.get("audit_error", analysis.audit_persistence_error),
            source_mode="live",
        )

    db_run: Optional[Dict[str, Any]] = None
    if selected_run_id:
        db_run = get_audit_run_by_id(selected_run_id)
    if db_run is None and selected_app_id:
        hist = get_applicant_run_history(selected_app_id)
        if hist:
            db_run = hist[0]

    if db_run is None:
        return None
    return _context_from_db_record(db_run)


def _context_from_models(
    analysis: UnderwritingAnalysisResult,
    decision: DecisionReasoningResult,
    run_id: Optional[str],
    duration_ms: float,
    audit_persisted: bool,
    audit_error: Optional[str],
    source_mode: str,
) -> Dict[str, Any]:
    """Extract normalized display payload directly from Pydantic backend objects."""
    doc_dict: Optional[Dict[str, Any]] = None
    doc_res = analysis.document_result
    if doc_res is not None:
        docs_found = []
        for d in doc_res.documents_found:
            ext_fields = {}
            for fn, ef in sorted(d.extracted_fields.items()):
                ext_fields[fn] = {
                    "field_name": ef.field_name,
                    "value": mask_extracted_value(fn, ef.value, ef.masked_value),
                    "confidence": float(ef.confidence),
                    "source_document": ef.source_document,
                    "page_number": int(ef.page_number),
                    "extraction_method": ef.extraction_method,
                    "validation_status": ef.validation_status,
                    "validation_message": ef.validation_message,
                    "evidence": mask_extracted_value("evidence", ef.evidence),
                }
            docs_found.append(
                {
                    "document_id": d.document_id,
                    "filename": (
                        os.path.basename(d.file_path) if d.file_path else d.document_id
                    ),
                    "document_type": d.document_type,
                    "classification_confidence": float(d.classification_confidence),
                    "classification_status": d.classification_status,
                    "classification_evidence": mask_extracted_value(
                        "evidence", d.classification_evidence
                    ),
                    "is_scanned": bool(d.is_scanned),
                    "extraction_method": d.extraction_method,
                    "page_count": int(d.page_count),
                    "native_text_pages": int(d.native_text_pages),
                    "ocr_pages": int(d.ocr_pages),
                    "empty_pages": int(d.empty_pages),
                    "failed_pages": int(d.failed_pages),
                    "extracted_fields": ext_fields,
                }
            )
        doc_dict = {
            "processing_status": doc_res.processing_status,
            "processing_errors": list(doc_res.processing_errors),
            "is_complete": bool(doc_res.is_complete),
            "ocr_used": bool(doc_res.ocr_used),
            "expected_documents": list(doc_res.expected_documents),
            "documents_missing": list(doc_res.documents_missing),
            "unclassified_documents": list(doc_res.unclassified_documents),
            "duplicate_documents": list(doc_res.duplicate_documents),
            "missing_fields": dict(doc_res.missing_fields),
            "invalid_fields": dict(doc_res.invalid_fields),
            "ambiguous_fields": dict(doc_res.ambiguous_fields),
            "field_conflicts": dict(doc_res.field_conflicts),
            "security_warnings": list(doc_res.security_warnings),
            "documents_found": docs_found,
        }

    elig_dict = None
    if analysis.eligibility_result is not None:
        er = analysis.eligibility_result
        elig_dict = {
            "status": er.status.value,
            "policy_version": er.policy_version,
            "max_eligible_amount": er.max_eligible_amount,
            "dti_ratio": er.dti_ratio,
            "summary_line": format_eligibility_metrics_summary(er),
            "rules_passed": list(er.rules_passed),
            "rules_failed": list(er.rules_failed),
            "rules_requiring_review": list(er.rules_requiring_review),
            "reasons": list(er.reasons),
            "rule_results": [
                {
                    "rule_id": r.rule_id,
                    "rule_name": r.rule_name,
                    "status": r.status.value,
                    "passed": r.passed,
                    "actual_value": str(r.actual_value),
                    "expected_value": str(r.expected_value),
                    "reason": r.reason,
                }
                for r in er.rule_results
            ],
        }

    risk_dict = None
    if analysis.risk_result is not None:
        rr = analysis.risk_result
        risk_dict = {
            "risk_category": rr.risk_category.value,
            "risk_score": decision.risk_score,
            "method": rr.method,
            "model_version": rr.model_version,
            "risk_factors": list(rr.risk_factors),
            "protective_factors": list(rr.protective_factors),
            "feature_importance": dict(rr.feature_importance),
            "local_attributions": dict(rr.local_attributions),
            "counterfactuals": list(rr.counterfactuals),
            "documentary_basis": rr.documentary_basis,
        }

    anom_dict = None
    if analysis.anomaly_result is not None:
        ar = analysis.anomaly_result
        anom_dict = {
            "severity": ar.severity.value,
            "anomaly_score": ar.anomaly_score,
            "has_anomalies": bool(ar.has_anomalies),
            "missing_evidence": list(ar.missing_evidence),
            "summary": mask_extracted_value("summary", ar.summary or ""),
            "flags": [
                {
                    "rule_id": f.rule_id,
                    "anomaly_type": f.anomaly_type,
                    "severity": f.severity.value,
                    "expected_value": mask_extracted_value(
                        f.anomaly_type, f.expected_value
                    ),
                    "observed_value": mask_extracted_value(
                        f.anomaly_type, f.observed_value
                    ),
                    "description": mask_extracted_value("description", f.description),
                    "evidence": mask_extracted_value("evidence", f.evidence or ""),
                }
                for f in ar.flags
            ],
        }

    agent_exec_details = {
        k: {
            "status": st.status.value,
            "success": st.success,
            "output_available": st.output_available,
            "duration_ms": st.duration_ms,
            "warnings": list(st.warnings),
            "error": st.error,
        }
        for k, st in sorted(analysis.agent_statuses.items())
    }

    return {
        "source_mode": source_mode,
        "application_id": analysis.application_id,
        "run_id": run_id,
        "timestamp": str(decision.timestamp),
        "pipeline_status": analysis.orchestration_status.value,
        "duration_ms": duration_ms,
        "audit_persisted": audit_persisted,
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
        "agent_execution_details": agent_exec_details,
        "document_package": doc_dict,
        "eligibility": elig_dict,
        "risk": risk_dict,
        "anomaly": anom_dict,
    }


def _context_from_db_record(row: Dict[str, Any]) -> Dict[str, Any]:
    """Build normalized display context from a persisted underwriting_runs SQLite row."""
    snap = row.get("details_snapshot") or {}
    return {
        "source_mode": "database",
        "application_id": row["application_id"],
        "run_id": row["run_id"],
        "timestamp": row.get("timestamp", ""),
        "pipeline_status": row["pipeline_status"],
        "duration_ms": float(row.get("execution_time_ms") or 0.0),
        "audit_persisted": True,
        "audit_error": None,
        "recommendation": row["recommendation"],
        "confidence": float(row.get("decision_confidence") or 0.0),
        "summary": row.get("summary_narrative") or "",
        "eligibility_status": row.get("eligibility_status") or "UNAVAILABLE",
        "risk_category": row.get("risk_category") or "UNAVAILABLE",
        "risk_score": row.get("risk_score"),
        "fraud_status": snap.get("fraud_status")
        or row.get("anomaly_severity")
        or "UNAVAILABLE",
        "document_verification_status": snap.get("document_verification_status")
        or (
            "INCOMPLETE"
            if int(row.get("documents_missing_count") or 0) > 0
            else "RECORDED"
        ),
        "missing_documents": (
            (snap.get("document_package") or {}).get("documents_missing", [])
        ),
        "documents_missing_count": int(row.get("documents_missing_count") or 0),
        "validation_warnings": list(row.get("validation_warnings") or []),
        "material_anomalies": [],
        "review_reasons": list(row.get("review_reasons") or []),
        "blocking_factors": list(row.get("blocking_factors") or []),
        "positive_factors": list(row.get("positive_factors") or []),
        "negative_factors": list(row.get("negative_factors") or []),
        "reasons": list(row.get("reasons") or []),
        "consistency_conflicts": list(row.get("consistency_conflicts") or []),
        "agent_statuses": dict(row.get("agent_statuses") or {}),
        "agent_execution_details": snap.get("agent_execution_details") or {},
        "document_package": snap.get("document_package"),
        "eligibility": snap.get("eligibility"),
        "risk": snap.get("risk"),
        "anomaly": snap.get("anomaly"),
    }


def _has_saved_reference_issue(conflicts: list[dict], package: dict) -> bool:
    return has_legacy_reference_diagnostics(package) or any(
        conflict.get("conflict_id") == "VER-APPLICANT_ID"
        or conflict.get("field_id") == "applicant_id"
        for conflict in conflicts
        if isinstance(conflict, dict)
    )
