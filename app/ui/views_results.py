"""Underwriting Results & Document Verification Views.

Supports both live execution bundles (in session state) and persisted historical
records from SQLite (`underwriting_runs.details_snapshot`), preserving unavailable
statuses honestly and masking sensitive personal/account identifiers.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import streamlit as st

from app.auth.permissions import Permission, check_permission
from app.database.audit import get_applicant_run_history, get_audit_run_by_id
from app.document_processing.applicant_reference import has_legacy_reference_diagnostics
from app.document_processing.pdf_reader import PDFReader
from app.document_processing.security import sanitize_processing_error
from app.review.service import get_case_review_summary
from app.schemas.applicant import Applicant, DocumentPackageResult
from app.schemas.decision import DecisionReasoningResult
from app.schemas.review import ReviewStatus
from app.schemas.underwriting import UnderwritingAnalysisResult
from app.ui.api_client import (
    ApiClientError,
    build_ui_api_client,
    is_api_mode_enabled,
)
from app.ui.components import (
    _esc,
    format_compact_status,
    format_eligibility_metrics_summary,
    format_fraud_status_display,
    format_inr,
    format_pipeline_status_display,
    format_risk_score_display,
    format_structured_conflicts,
    render_alert_box,
    render_banking_table,
    render_case_context_bar,
    render_conflicts_panel,
    render_empty_state,
    render_factor_cards,
    render_fraud_assessment_panel,
    render_kpi_row,
    render_kv_grid,
    render_page_header,
    render_section_heading,
    render_status_pill,
)
from app.ui.services import (
    dossier_allows_supplementary_upload,
    expected_documents_for_employment,
    format_decision_label,
    get_applicant_record,
    get_documents_base_dir,
    has_physical_document_package,
    load_applicant_catalog,
    mask_extracted_value,
    submit_application_and_underwrite,
    upload_signature_key,
)
from app.ui.state import (
    STATE_DOC_PREVIEW_CACHE,
    STATE_SELECTED_APP_ID,
    STATE_SELECTED_RUN_ID,
    STATE_SELECTED_THREAD_ID,
    STATE_STAGED_UPLOADS,
    STATE_WORKFLOW_START_IN_PROGRESS,
    can_role_access_page,
    clear_stale_workflow_context,
    clear_workflow_draft_thread_id,
    get_authenticated_ui_user,
    get_live_result,
    get_or_create_workflow_draft_thread_id,
    navigate_to,
    navigate_to_case_review,
    queue_existing_applicant_for_intake,
    store_live_result,
    store_workflow_snapshot,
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

    return {
        "source_mode": "langgraph",
        "thread_id": thread.get("thread_id"),
        "workflow_status": wf_status or "ACTIVE",
        "human_review_status": thread.get("human_review_status")
        or summary.get("human_review_status")
        or ReviewStatus.PENDING.value,
        "run_id": thread.get("latest_run_id"),
        "pipeline_status": pipe_status,
        **workflow_execution_summary(thread_state),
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


def _render_workflow_hybrid_panel(
    *,
    client: Any,
    chosen_id: str,
    thread_state: Dict[str, Any],
    thread_history: Optional[Dict[str, Any]],
    budget_summary: Optional[Dict[str, Any]],
    active_role: Optional[Any],
) -> None:
    """Render LangGraph orchestration status, progressive hybrid findings, timeline, and budget."""
    thread = thread_state.get("thread") or {}
    summary = thread_state.get("state_summary") or {}
    thread_id = str(thread.get("thread_id") or "")
    exec_authorized = bool(thread_state.get("final_loan_execution_authorized", False))
    doc_verif = str(summary.get("document_verification_status") or "UNVERIFIED")
    sync_status = str(thread_state.get("legacy_sync_status") or "NOT_APPLICABLE")
    recoverable = bool(thread_state.get("legacy_sync_recoverable", False))

    with st.container(border=True):
        top_l, top_r = st.columns([3.0, 1.2], vertical_alignment="center")
        with top_l:
            render_section_heading(
                "Workflow status and history",
                f"Thread `{thread_id}` · Stage: `{thread.get('current_node') or '—'}`",
            )
        with top_r:
            if st.button(
                "Refresh Workflow",
                key=f"results_refresh_wf_{chosen_id}_{thread_id}",
                width="stretch",
            ):
                st.rerun()

        render_kv_grid(
            [
                (
                    "Workflow Status",
                    format_compact_status(thread.get("workflow_status")),
                ),
                (
                    "Human Review Status",
                    format_compact_status(thread.get("human_review_status")),
                ),
                (
                    "Execution Authorized",
                    "Authorized" if exec_authorized else "No (Human Sign-Off Required)",
                ),
                ("Legacy Audit Sync", sync_status),
            ],
            columns=4,
        )

        if doc_verif.upper() == "CONSISTENT":
            render_alert_box(
                "Verification Semantics Notice (CONSISTENT != HUMAN_VERIFIED)",
                "Available applicant and document sources are consistent, but independent or authorized human verification has not been completed.",
                variant="info",
            )

        if recoverable:
            render_alert_box(
                "Pending Legacy Sync Recovery",
                f"Workflow state is safely persisted, while legacy review/audit sync reports `{sync_status}`.",
                variant="warning",
            )
            can_recover = active_role is not None and any(
                check_permission(active_role, p)
                for p in (
                    Permission.UNDERWRITING_INITIATE,
                    Permission.REVIEW_SUBMIT_DECISION,
                    Permission.REVIEW_VIEW_ALL,
                )
            )
            if can_recover and st.button(
                "Recover Pending Audit Sync",
                key=f"results_recover_sync_{thread_id}",
                type="primary",
            ):
                try:
                    rec_resp = client.recover_thread(thread_id)
                    store_workflow_snapshot(chosen_id, thread_id, rec_resp)
                    st.success(
                        f"Recovery completed (Sync Status: {rec_resp.get('legacy_sync_status')})."
                    )
                    st.rerun()
                except ApiClientError as exc:
                    render_alert_box("Recovery Failed", exc.message, variant="danger")

        # Separate Deterministic Findings vs LLM Specialist Advisory Notes cleanly
        advisories = list(summary.get("advisory_summaries") or [])
        with st.expander(
            f"Specialist LLM Advisory Summaries — Non-Authoritative ({len(advisories)})",
            expanded=bool(advisories),
        ):
            st.caption(
                "Treat generated text as an unverified interpretation. Use the recorded source status for human verification and the deterministic results for risk and fraud findings. Global model feature importance cannot establish what caused an individual score."
            )
            if summary.get("proof_of_fraud_claimed") is False:
                st.caption(
                    "Fraud Proof Guardrail: No definitive proof of fraud claimed."
                )
            if advisories:
                adv_rows: List[List[str]] = []
                for adv in advisories:
                    adv_rows.append(
                        [
                            str(
                                adv.get("specialist_name")
                                or adv.get("agent_name")
                                or adv.get("section")
                                or adv.get("agent_id")
                                or "Specialist"
                            ),
                            str(adv.get("status") or "ADVISORY"),
                            str(
                                adv.get("summary")
                                or adv.get("text")
                                or adv.get("narrative")
                                or adv.get("advisory_note")
                                or "—"
                            )[:240],
                            "Yes" if adv.get("fallback_used") else "No",
                        ]
                    )
                render_banking_table(
                    headers=[
                        "Specialist",
                        "Mode / Status",
                        "Advisory Summary",
                        "Fallback",
                    ],
                    rows=adv_rows,
                    pill_columns={1},
                )
            else:
                st.caption("No LLM advisory narratives were generated for this thread.")

        with st.expander(
            "Execution History & LLM Budget Telemetry (Sanitized)",
            expanded=st.session_state.get("_ui_show_workflow_timeline") == chosen_id,
        ):
            if budget_summary:
                reservations = budget_summary.get("reservations") or []
                missing_usage = any(
                    row.get("status") in {"FAILED", "ABANDONED", "SETTLED"}
                    and row.get("actual_total_tokens") is None
                    and (
                        row.get("actual_input_tokens") is None
                        or row.get("actual_output_tokens") is None
                    )
                    for row in reservations
                )
                reported_tokens = str(budget_summary.get("total_tokens", 0))
                if missing_usage:
                    reported_tokens += " reported, some usage unknown"
                render_kv_grid(
                    [
                        (
                            "Budget Status",
                            str(budget_summary.get("budget_status", "NO_ACTIVITY")),
                        ),
                        (
                            "Budgeted Attempts",
                            f"{budget_summary.get('active_calls', 0)} / {budget_summary.get('max_calls_per_case', '—')}",
                        ),
                        ("Provider-reported tokens", reported_tokens),
                        (
                            "Open estimate (USD)",
                            f"${float(budget_summary.get('reserved_open_usd') or 0.0):.5f}",
                        ),
                        (
                            "Settled estimate (USD)",
                            f"${float(budget_summary.get('settled_total_usd') or 0.0):.5f}",
                        ),
                        (
                            "Committed estimate (USD)",
                            f"${float(budget_summary.get('committed_total_usd') or 0.0):.5f}",
                        ),
                    ],
                    columns=3,
                )
            if thread_history:
                timeline = list(thread_history.get("timeline_events") or [])
                exec_rows = list(thread_history.get("execution_events") or [])
                if timeline:
                    st.markdown("**Workflow Timeline**")
                    render_banking_table(
                        headers=["Type", "Actor", "Status", "Summary", "Timestamp"],
                        rows=[
                            [
                                str(ev.get("event_type", "")),
                                str(ev.get("actor") or "system"),
                                str(ev.get("status", "")),
                                str(ev.get("summary", ""))[:180],
                                str(ev.get("timestamp") or "—")[:19].replace("T", " "),
                            ]
                            for ev in timeline
                        ],
                        pill_columns={2},
                    )
                if exec_rows:
                    st.markdown("**Agent Executions (Credentials & Prompts Redacted)**")
                    rows = []
                    for execution in exec_rows:
                        audit = execution.get("provider_audit") or {}
                        advisory = audit.get("advisory") or {}
                        route = audit.get("route") or {}
                        provider = execution.get("provider")
                        if provider:
                            attribution = (
                                f"{provider} / {execution.get('model') or 'n/a'}"
                            )
                        elif route.get("provider"):
                            attribution = f"{route['provider']} / {route.get('model') or 'n/a'} (pinned)"
                        else:
                            attribution = "Deterministic"
                        outcome = execution.get("error_code") or (
                            "Structured output validated"
                            if advisory.get("structured_output_valid")
                            else "No advisory output"
                        )
                        tokens = execution.get("total_tokens")
                        duration = execution.get("duration_ms")
                        rows.append(
                            [
                                str(execution.get("node_name") or "—"),
                                str(execution.get("agent_id") or "—"),
                                str(execution.get("status") or "—"),
                                attribution,
                                outcome,
                                (
                                    str(tokens)
                                    if tokens is not None
                                    else (
                                        "Unknown"
                                        if advisory.get("reservation_status")
                                        else "—"
                                    )
                                ),
                                (
                                    f"{float(duration):.1f} ms"
                                    if duration is not None
                                    else "—"
                                ),
                            ]
                        )
                    render_banking_table(
                        headers=[
                            "Node",
                            "Agent",
                            "Status",
                            "Provider / Model",
                            "Advisory Outcome",
                            "Reported Tokens",
                            "Duration",
                        ],
                        rows=rows,
                        pill_columns={2},
                    )
            else:
                st.caption(
                    "Execution history is restricted or unavailable for this role."
                )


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


def _render_run_action_header(
    selected_app_id: Optional[str],
    *,
    catalog: Optional[List[Dict[str, Any]]] = None,
    api_client: Optional[Any] = None,
) -> Optional[str]:
    """Allow selecting an application and triggering a pipeline/workflow evaluation cleanly."""
    if "_ui_results_workflow_notice" in st.session_state:
        st.info(st.session_state.pop("_ui_results_workflow_notice"))
    api_mode = is_api_mode_enabled()
    if catalog is None:
        if api_mode and api_client is not None:
            catalog = api_client.list_applicants(limit=500)
        else:
            catalog = load_applicant_catalog()
    app_ids = [rec["applicant_id"] for rec in catalog]

    if not app_ids:
        render_empty_state(
            "No Applications Available",
            "Create a new application in the Intake Wizard before running underwriting.",
        )
        if st.button("Go to New Application", key="results_goto_intake"):
            navigate_to("New Application")
            st.rerun()
        return None

    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None
    can_initiate = active_role is not None and check_permission(
        active_role, Permission.UNDERWRITING_INITIATE
    )
    default_idx = app_ids.index(selected_app_id) if selected_app_id in app_ids else 0
    c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
    with c1:
        chosen_id = st.selectbox(
            "Application",
            options=app_ids,
            index=default_idx,
            format_func=lambda aid: next(
                f"{r['applicant_id']} — {r.get('name', 'N/A')} ({r.get('source', 'synthetic')})"
                for r in catalog
                if r["applicant_id"] == aid
            ),
            key="results_app_selector",
        )
        if chosen_id != selected_app_id:
            st.session_state[STATE_SELECTED_APP_ID] = chosen_id
            st.session_state[STATE_SELECTED_RUN_ID] = None
            st.session_state[STATE_SELECTED_THREAD_ID] = None
            clear_stale_workflow_context(chosen_id)
    with c2:
        catalogue_provenance_issue = False
        record = next(rec for rec in catalog if rec["applicant_id"] == chosen_id)
        if (
            api_mode
            and api_client is not None
            and can_initiate
            and record.get("source") == "synthetic"
        ):
            try:
                catalogue_provenance_issue = any(
                    row.get("integrity_status") in {"UNRECOGNIZED", "UNSAFE", "MISSING"}
                    for row in api_client.list_documents(chosen_id)
                )
            except ApiClientError:
                catalogue_provenance_issue = True
        if catalogue_provenance_issue:
            st.caption(
                "Catalogue evidence requires authorized provenance verification."
            )
        if (
            can_initiate
            and not catalogue_provenance_issue
            and st.button(
                "Run evaluation",
                key="btn_run_from_results",
                width="stretch",
            )
        ):
            if api_mode and api_client is not None:
                if st.session_state.get(STATE_WORKFLOW_START_IN_PROGRESS, False):
                    return chosen_id
                st.session_state[STATE_WORKFLOW_START_IN_PROGRESS] = True
                try:
                    clear_workflow_draft_thread_id(chosen_id)
                    new_tid = get_or_create_workflow_draft_thread_id(chosen_id)
                    docs_available = bool(record.get("uploaded_files"))
                    if not docs_available:
                        try:
                            docs_available = bool(api_client.list_documents(chosen_id))
                        except ApiClientError:
                            docs_available = False
                    with st.spinner(f"Executing FastAPI workflow for {chosen_id}..."):
                        wf_resp = api_client.start_workflow(
                            chosen_id,
                            thread_id=new_tid,
                            use_existing_documents=docs_available,
                        )
                    clear_workflow_draft_thread_id(chosen_id)
                    store_workflow_snapshot(chosen_id, wf_resp["thread_id"], wf_resp)
                    st.rerun()
                except ApiClientError as exc:
                    if exc.kind == "conflict":
                        try:
                            existing = api_client.list_threads(
                                application_id=chosen_id, limit=5
                            ).get("threads", [])
                            if existing:
                                tid = existing[0]["thread_id"]
                                state_resp = api_client.get_thread_state(tid)
                                store_workflow_snapshot(chosen_id, tid, state_resp)
                                st.session_state["_ui_results_workflow_notice"] = (
                                    "Showing the evaluation already in progress."
                                )
                                st.rerun()
                        except ApiClientError:
                            pass
                        st.warning(exc.message)
                    else:
                        render_alert_box(
                            "Workflow Run Failed", exc.message, variant="danger"
                        )
                finally:
                    st.session_state[STATE_WORKFLOW_START_IN_PROGRESS] = False
            else:
                rec = get_applicant_record(chosen_id)
                if rec:
                    try:
                        applicant_model = Applicant.model_validate(rec)
                        use_disk = has_physical_document_package(chosen_id)
                        with st.spinner(
                            f"Executing underwriting pipeline for {chosen_id}..."
                        ):
                            outcome = submit_application_and_underwrite(
                                applicant=applicant_model,
                                staged_uploads=[],
                                use_existing_package_if_empty=use_disk,
                                allow_duplicate=True,
                            )
                        store_live_result(chosen_id, outcome)
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Underwriting run failed safely: {exc}")
    return chosen_id


def render_underwriting_results_view(*, embedded: bool = False) -> None:
    """Show evaluation status, history and details for the selected case.

    ``embedded=True`` renders inside the Case page's Analysis tab: the case
    header there already shows the outcome, the human decision and the next
    action, so only evaluation-specific notices, actions and details appear.
    """
    if not embedded:
        render_page_header("", "Underwriting results")

    api_mode = is_api_mode_enabled()
    client = build_ui_api_client() if api_mode else None
    if api_mode and client is None:
        render_alert_box(
            "Backend API Client Unavailable",
            "API_BASE_URL is enabled, but a valid client session is missing.",
            variant="danger",
        )
        return

    catalog: Optional[List[Dict[str, Any]]] = None
    if api_mode:
        try:
            catalog = client.list_applicants(limit=500)
        except ApiClientError as exc:
            render_alert_box("Backend API Error", exc.message, variant="danger")
            return

    if embedded:
        chosen_id = st.session_state.get(STATE_SELECTED_APP_ID)
    else:
        chosen_id = _render_run_action_header(
            st.session_state.get(STATE_SELECTED_APP_ID),
            catalog=catalog,
            api_client=client,
        )
    if not chosen_id:
        return

    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None
    active_tid: Optional[str] = None
    thread_state: Optional[Dict[str, Any]] = None
    thread_history: Optional[Dict[str, Any]] = None
    budget_summary: Optional[Dict[str, Any]] = None

    if api_mode:
        try:
            threads_resp = client.list_threads(application_id=chosen_id, limit=25)
            case_threads = threads_resp.get("threads", [])
            preferred_tid = st.session_state.get(STATE_SELECTED_THREAD_ID)
            matched_thread = next(
                (t for t in case_threads if t.get("thread_id") == preferred_tid),
                case_threads[0] if case_threads else None,
            )
            if matched_thread is not None:
                active_tid = matched_thread["thread_id"]
                st.session_state[STATE_SELECTED_THREAD_ID] = active_tid
                thread_state = client.get_thread_state(active_tid)
                store_workflow_snapshot(chosen_id, active_tid, thread_state)
                if active_role is not None and (
                    check_permission(active_role, Permission.AUDIT_VIEW_ALL)
                    or check_permission(active_role, Permission.AUDIT_VIEW_OWN)
                ):
                    try:
                        thread_history = client.get_thread_history(active_tid)
                    except ApiClientError:
                        thread_history = None
                try:
                    budget_summary = client.get_application_budget(chosen_id)
                except ApiClientError:
                    budget_summary = None
            else:
                st.session_state[STATE_SELECTED_THREAD_ID] = None
            hist_runs = client.list_audit_runs(application_id=chosen_id, limit=50)
        except ApiClientError as exc:
            render_alert_box("Backend API Error", exc.message, variant="danger")
            return
    else:
        hist_runs = get_applicant_run_history(chosen_id)

    selected_run_id = st.session_state.get(STATE_SELECTED_RUN_ID)
    if hist_runs:
        run_opts = [r["run_id"] for r in hist_runs]
        run_idx = run_opts.index(selected_run_id) if selected_run_id in run_opts else 0
        chosen_run = run_opts[run_idx]
        if len(run_opts) > 1:
            with st.expander("Evaluation history"):
                chosen_run = st.selectbox(
                    "Recorded Underwriting Run",
                    options=run_opts,
                    index=run_idx,
                    format_func=lambda rid: next(
                        f"{r['run_id']} · {r['timestamp'][:16].replace('T', ' ')} UTC · "
                        f"{format_decision_label(r['recommendation'])} · {format_pipeline_status_display(r)}"
                        for r in hist_runs
                        if r["run_id"] == rid
                    ),
                    key="results_run_selector",
                )
        st.session_state[STATE_SELECTED_RUN_ID] = chosen_run
        selected_run_id = chosen_run

    if api_mode:
        ctx = None
        if selected_run_id:
            try:
                api_run = client.get_audit_run(selected_run_id)
                ctx = _context_from_db_record(api_run)
            except ApiClientError:
                ctx = None
        if thread_state is not None:
            t_meta_cur = thread_state.get("thread") or {}
            t_sum_cur = thread_state.get("state_summary") or {}
            t_latest_rid = t_meta_cur.get("latest_run_id")
            hist_latest_rid = hist_runs[0]["run_id"] if hist_runs else None
            picked_older_run = bool(
                selected_run_id
                and hist_latest_rid
                and selected_run_id != hist_latest_rid
                and selected_run_id != t_latest_rid
            )
            if ctx is None or (
                not picked_older_run
                and (
                    int(t_sum_cur.get("reprocessed_documents_count") or 0) > 0
                    or int(t_sum_cur.get("unincorporated_supplementary_count") or 0) > 0
                    or (t_latest_rid and selected_run_id != t_latest_rid)
                )
            ):
                live_ctx = _context_from_workflow_state(thread_state)
                if ctx is not None and ctx.get("duration_ms"):
                    live_ctx["duration_ms"] = ctx["duration_ms"]
                ctx = live_ctx
    else:
        ctx = _normalize_view_context(chosen_id, selected_run_id)

    if ctx is None:
        render_empty_state(
            "No evaluation recorded yet",
            (
                "Use the action in the case header to run the evaluation."
                if embedded
                else f"Run the pipeline above for {chosen_id} or submit an application with documents in New Application."
            ),
        )
        return

    if ctx["pipeline_status"] == "FAILED":
        render_alert_box(
            "Evaluation failed",
            "Open the case workspace or see the workflow details.",
            variant="danger",
        )
    if api_mode:
        can_view_case_rev = active_role is not None and (
            check_permission(active_role, Permission.REVIEW_VIEW_ASSIGNED)
            or check_permission(active_role, Permission.REVIEW_VIEW_ALL)
            or check_permission(active_role, Permission.AUDIT_VIEW_ALL)
        )
        case_summary = {}
        if can_view_case_rev:
            try:
                case_summary = client.get_case_review_summary(
                    chosen_id, run_id=ctx.get("run_id")
                )
            except ApiClientError:
                case_summary = {}
        if not case_summary or (
            thread_state is not None
            and case_summary.get("ai_recommendation") in {None, "", "NOT_EVALUATED"}
        ):
            t_meta = (thread_state or {}).get("thread") or {}
            t_sum = (thread_state or {}).get("state_summary") or {}
            existing_rev = case_summary or {}
            case_summary = {
                "application_id": chosen_id,
                "source_run_id": existing_rev.get("source_run_id")
                or ctx.get("run_id")
                or t_meta.get("latest_run_id"),
                "ai_recommendation": t_sum.get("recommendation")
                or ctx.get("recommendation"),
                "human_review_status": (
                    existing_rev.get("human_review_status")
                    if existing_rev.get("human_review_status")
                    not in {None, "", "PENDING"}
                    else (
                        t_meta.get("human_review_status") or ReviewStatus.PENDING.value
                    )
                ),
                "human_decision": existing_rev.get("human_decision"),
                "latest_review": existing_rev.get("latest_review"),
                "application_review_history": list(
                    existing_rev.get("application_review_history") or []
                ),
            }
        case_record = next(
            (r for r in (catalog or []) if r["applicant_id"] == chosen_id), None
        )
        if case_record is None:
            try:
                case_record = client.get_applicant(chosen_id)
            except ApiClientError:
                case_record = {}
    else:
        case_summary = get_case_review_summary(chosen_id, run_id=ctx.get("run_id"))
        case_record = get_applicant_record(chosen_id) or {}
    t_meta = (thread_state or {}).get("thread") or {}
    t_sum = (thread_state or {}).get("state_summary") or {}
    active_reference_issue = _has_saved_reference_issue(
        t_sum.get("consistency_conflicts") or [],
        t_sum.get("document_package") or {},
    )
    historical_reference_issue = _has_saved_reference_issue(
        ctx.get("consistency_conflicts") or [], ctx.get("document_package") or {}
    )

    unincorporated = int(t_sum.get("unincorporated_supplementary_count") or 0)
    can_refresh_reference = active_reference_issue and t_meta.get(
        "workflow_status"
    ) in {
        "awaiting_human_review",
        "escalated",
        "awaiting_additional_information",
        "investigation_required",
    }
    can_reprocess = (
        bool(active_tid)
        and active_role is not None
        and (
            check_permission(active_role, Permission.UNDERWRITING_INITIATE)
            or check_permission(active_role, Permission.REVIEW_SUBMIT_DECISION)
        )
    )
    show_update_action = can_reprocess and bool(can_refresh_reference or unincorporated)

    with st.container(border=not embedded, key="underwriting_outcome"):
        human_decision = case_summary.get("human_decision")
        human_status = case_summary.get("human_review_status")
        review_label = (
            "Awaiting human review"
            if human_status == ReviewStatus.PENDING.value
            else format_compact_status(human_status)
        )
        if not embedded:
            st.subheader("Evaluation summary")
            st.caption(f"Requested loan {format_inr(case_record.get('loan_amount'))}")
        if not embedded:
            render_kv_grid(
                [
                    (
                        "AI recommendation",
                        (
                            "Unavailable"
                            if ctx["pipeline_status"] == "FAILED"
                            else format_compact_status(ctx["recommendation"])
                        ),
                    ),
                    (
                        "Human decision" if human_decision else "Human review",
                        (
                            format_compact_status(human_decision)
                            if human_decision
                            else review_label
                        ),
                    ),
                    (
                        "Document checks",
                        (
                            "Needs refresh"
                            if historical_reference_issue and can_refresh_reference
                            else format_compact_status(
                                ctx.get("document_verification_status")
                            )
                        ),
                    ),
                ],
                columns=3,
            )
        if ctx.get("missing_documents"):
            missing = ", ".join(
                name.replace("_", " ") for name in ctx["missing_documents"]
            )
            st.write(f"Missing documents include {missing}.")
        if (
            ctx.get("document_verification_status") == "CONFLICT"
            and not historical_reference_issue
        ):
            st.write("Review the conflicting evidence in Document review.")
        if ctx.get("document_verification_status") == "CONSISTENT":
            st.caption(
                "The information checked agrees across sources. Human verification is pending."
            )
        if not embedded:
            st.caption("The underwriter makes the final decision.")
        if t_sum.get("reprocessed_documents_count") and ctx.get(
            "document_verification_status"
        ) not in {"CONSISTENT", "HUMAN_VERIFIED"}:
            st.caption(
                "The underwriter needs to review the newly incorporated documents."
            )
        if active_reference_issue:
            st.caption(
                "This case was evaluated before the PDF reference check was removed."
            )
        elif historical_reference_issue:
            st.caption("This saved evaluation used the earlier PDF reference rules.")
        if unincorporated:
            st.warning(
                f"{unincorporated} uploaded document(s) are awaiting evaluation."
            )

        if show_update_action:
            if st.button(
                (
                    "Evaluate uploaded documents"
                    if unincorporated
                    else "Refresh using existing documents"
                ),
                key=(
                    f"results_reprocess_{chosen_id}_{active_tid}"
                    if unincorporated
                    else f"results_refresh_reference_{chosen_id}"
                ),
                type="primary",
            ):
                try:
                    with st.spinner("Updating the evaluation…"):
                        refreshed = client.reprocess_thread(
                            active_tid,
                            reason=(
                                "Evaluated supplementary documents from Underwriting Results"
                                if unincorporated
                                else "Re-evaluated using current document verification rules"
                            ),
                        )
                    store_workflow_snapshot(chosen_id, active_tid, refreshed)
                    st.session_state["_ui_results_workflow_notice"] = (
                        "Evaluation refreshed."
                    )
                    st.rerun()
                except ApiClientError as exc:
                    render_alert_box(
                        "Reprocessing Failed", exc.message, variant="danger"
                    )

        opens_queue = can_role_access_page(active_role, "Underwriter Review Queue")
        if not embedded and st.button(
            "Open human review" if opens_queue else "Open case workspace",
            key=f"results_goto_review_queue_{chosen_id}",
            type="secondary" if show_update_action else "primary",
        ):
            navigate_to_case_review(
                active_role,
                chosen_id,
                run_id=ctx.get("run_id"),
                thread_id=t_meta.get("thread_id"),
            )
            st.rerun()

    if api_mode and thread_state is not None:
        with st.expander("Workflow and audit"):
            _render_workflow_hybrid_panel(
                client=client,
                chosen_id=chosen_id,
                thread_state=thread_state,
                thread_history=thread_history,
                budget_summary=budget_summary,
                active_role=active_role,
            )

    with st.expander("Evaluation details", expanded=embedded):
        _render_evaluation_details(ctx)


def _has_saved_reference_issue(conflicts: list[dict], package: dict) -> bool:
    return has_legacy_reference_diagnostics(package) or any(
        conflict.get("conflict_id") == "VER-APPLICANT_ID"
        or conflict.get("field_id") == "applicant_id"
        for conflict in conflicts
        if isinstance(conflict, dict)
    )


def _render_evaluation_details(ctx: Dict[str, Any]) -> None:
    """Render the supporting metrics and recorded reasoning on demand."""
    score_str = format_risk_score_display(ctx.get("risk_score"))
    fraud_disp = format_fraud_status_display(ctx.get("fraud_status"))
    anom_data = ctx.get("anomaly") or {}
    anom_cnt = len(anom_data.get("flags", []))
    miss_cnt = len(ctx.get("missing_documents") or [])

    profile_only = (ctx.get("eligibility") or {}).get(
        "assessment_scope"
    ) == "PROFILE_ONLY"
    package = ctx.get("document_package") or {}
    if miss_cnt:
        coverage = f"{miss_cnt} required categories missing"
    elif package.get("required_categories_present"):
        coverage = "Required categories present"
    else:
        coverage = "See document evidence"
    render_kv_grid(
        [
            (
                "Profile eligibility" if profile_only else "Eligibility Status",
                ctx["eligibility_status"],
                (
                    "Provisional until document checks"
                    if profile_only
                    else "Policy screen"
                ),
            ),
            ("Risk Assessment", ctx["risk_category"], f"Score: {score_str}"),
            (
                "Fraud / Anomaly",
                fraud_disp.split(" ")[0],
                (
                    "Unavailable"
                    if ctx.get("fraud_status") == "UNAVAILABLE"
                    else f"{anom_cnt} flag(s)"
                ),
            ),
            (
                "Document Verification",
                ctx["document_verification_status"],
                coverage,
            ),
        ],
        columns=2,
    )

    document_conflicts = [
        item
        for item in ctx.get("consistency_conflicts", [])
        if isinstance(item, dict) and item.get("conflict_id") == "CONFLICT-ELIG-DOC"
    ]
    documentary_messages = {item.get("description") for item in document_conflicts}
    with st.container(border=True):
        render_section_heading("Recorded findings")
        if ctx.get("summary") and ctx.get("source_mode") != "langgraph":
            st.write(ctx["summary"])

        review_reasons = [
            msg
            for msg in ctx.get("review_reasons") or []
            if msg not in documentary_messages
        ]
        if review_reasons:
            st.markdown("**Why Human Review Is Required**")
            for msg in review_reasons:
                st.warning(msg)

        if ctx.get("reasons"):
            st.markdown("**Primary Reason Codes**")
            render_banking_table(
                headers=["Code", "Category", "Severity", "Source", "Summary"],
                rows=[
                    [
                        str(r.get("code", "")),
                        str(r.get("category", "")),
                        str(r.get("severity", "")),
                        str(r.get("source_agent", "")),
                        (
                            "See documentary safeguard below."
                            if r.get("description") in documentary_messages
                            else str(r.get("description", ""))
                        ),
                    ]
                    for r in ctx["reasons"]
                ],
                pill_columns={2},
            )

        render_factor_cards(
            positive_factors=ctx.get("positive_factors") or [],
            negative_factors=[
                msg
                for msg in ctx.get("negative_factors") or []
                if msg not in documentary_messages
            ],
            blocking_factors=[
                msg
                for msg in ctx.get("blocking_factors") or []
                if msg not in documentary_messages
            ],
        )
        for conflict in document_conflicts:
            render_alert_box(
                "Documentary safeguard",
                conflict.get("description") or "",
                variant="warning",
            )
            with st.expander("Documentary safeguard details"):
                for name, values in (conflict.get("details") or {}).items():
                    if isinstance(values, list) and values:
                        st.text(
                            f"{name.replace('_', ' ').capitalize()}: {', '.join(map(str, values))}"
                        )
                    elif values is True:
                        st.text(name.replace("_", " ").capitalize())

    if ctx["audit_persisted"] and ctx.get("run_id"):
        st.caption(
            f"Audit Record Verified: `{ctx['run_id']}` · Pipeline `{format_pipeline_status_display(ctx)}` · Latency {ctx['duration_ms']:.1f} ms"
        )
    elif ctx.get("source_mode") == "langgraph":
        linked_note = (
            f" · Linked Run `{ctx['run_id']}`"
            if ctx.get("run_id")
            else " · Pre-finalization pause (legacy audit projection written upon human completion)"
        )
        st.caption(
            f"LangGraph Checkpoint Active: Thread `{ctx.get('thread_id') or 'N/A'}` · "
            f"Status `{ctx.get('workflow_status') or 'ACTIVE'}`{linked_note}"
        )
    elif ctx.get("run_id"):
        st.caption(
            f"Historical Run `{ctx['run_id']}` · Pipeline `{format_pipeline_status_display(ctx)}`"
        )
    else:
        st.warning(
            f"Audit persistence unavailable ({ctx.get('audit_error') or 'not persisted'})."
        )

    # ------------------------------------------------------------------
    # LEVEL 2 — DETAILED TECHNICAL ANALYSIS
    # ------------------------------------------------------------------
    with st.expander(
        "Technical details",
        expanded=False,
    ):
        tab_elig, tab_risk, tab_fraud, tab_cons, tab_agents = st.tabs(
            [
                "Eligibility Rules",
                "Credit Risk & Features",
                "Fraud & Anomaly Flags",
                "Consistency Checks",
                "Execution Telemetry",
            ]
        )

        with tab_elig:
            elig = ctx.get("eligibility")
            if elig:
                dti = elig.get("dti_ratio")
                dti_txt = f"{dti:.1f}%" if dti is not None else "Unavailable"
                render_kv_grid(
                    [
                        ("Eligibility Status", str(elig["status"])),
                        ("Policy Version", str(elig.get("policy_version", "N/A"))),
                        (
                            "Max Permitted Loan",
                            format_inr(elig.get("max_eligible_amount")),
                        ),
                        ("Eligibility DTI (existing obligations)", dti_txt),
                    ],
                    columns=4,
                )
                projected_dti = ctx.get("financial_dti_ratio")
                if projected_dti is not None:
                    st.caption(
                        f"Financial analysis DTI is {projected_dti:.1f}% and includes the proposed installment."
                    )
                if elig.get("rule_results"):
                    render_banking_table(
                        headers=["Rule", "Status", "Actual", "Expected", "Reason"],
                        rows=[
                            [
                                str(r.get("rule_name", r.get("rule_id"))),
                                str(r.get("status", "")),
                                str(r.get("actual_value", "")),
                                str(r.get("expected_value", "")),
                                str(r.get("reason", "")),
                            ]
                            for r in elig["rule_results"]
                        ],
                        pill_columns={1},
                    )
            else:
                render_alert_box(
                    "Eligibility Unavailable",
                    "Eligibility agent output is unavailable for this run.",
                    variant="danger",
                )

        with tab_risk:
            risk = ctx.get("risk")
            if risk:
                model_avail = (
                    "Available"
                    if ctx.get("risk_score") is not None
                    else "UNAVAILABLE (Invalid / Missing Score)"
                )
                render_kv_grid(
                    [
                        ("Risk Category", str(risk["risk_category"])),
                        (
                            "Risk Score",
                            format_risk_score_display(ctx.get("risk_score")),
                        ),
                        ("Model Status", model_avail),
                        (
                            "Methodology",
                            f"{risk.get('method', 'N/A')} ({risk.get('model_version', 'N/A')})",
                        ),
                    ],
                    columns=4,
                )
                col_pf, col_rf = st.columns(2)
                with col_pf:
                    st.markdown("**Protective Factors**")
                    for item in risk.get("protective_factors", []) or ["None"]:
                        st.write(f"- {item}")
                with col_rf:
                    st.markdown("**Risk Factors**")
                    for item in risk.get("risk_factors", []) or ["None"]:
                        st.write(f"- {item}")
                if risk.get("feature_importance"):
                    st.markdown("**Feature Contributions**")
                    render_banking_table(
                        headers=["Feature", "Relative Importance"],
                        rows=[
                            [k, f"{float(v):.4f}"]
                            for k, v in sorted(
                                risk["feature_importance"].items(),
                                key=lambda kv: kv[1],
                                reverse=True,
                            )
                        ],
                    )
            else:
                render_alert_box(
                    "Risk Assessment Unavailable",
                    "RiskAgent failed or model could not load. Unavailable scores never default to zero.",
                    variant="danger",
                )

        with tab_fraud:
            render_fraud_assessment_panel(
                ctx.get("anomaly"),
                show_kv_grid=True,
                show_clean_banner=True,
            )

        with tab_cons:
            render_conflicts_panel(ctx.get("consistency_conflicts") or [])
            if ctx.get("validation_warnings"):
                st.markdown("**Input Validation Warnings**")
                for w in ctx["validation_warnings"]:
                    st.write(f"- {w}")

        with tab_agents:
            exec_details = ctx.get("agent_execution_details") or {}
            if exec_details:
                render_banking_table(
                    headers=["Agent", "Status", "Output", "Latency (ms)", "Error"],
                    rows=[
                        [
                            name,
                            str(det.get("status", "")),
                            "Available" if det.get("output_available") else "Missing",
                            str(det.get("duration_ms", "—")),
                            str(det.get("error") or "None"),
                        ]
                        for name, det in sorted(exec_details.items())
                    ],
                    pill_columns={1},
                )
            elif ctx.get("agent_statuses"):
                render_banking_table(
                    headers=["Agent", "Status"],
                    rows=[
                        [
                            k,
                            str(v.get("status") if isinstance(v, dict) else v),
                        ]
                        for k, v in sorted(ctx["agent_statuses"].items())
                    ],
                    pill_columns={1},
                )
            else:
                st.caption("No agent execution telemetry recorded.")


def render_document_review_view(*, embedded: bool = False) -> None:
    """Render document evidence for the selected case.

    ``embedded=True`` renders inside the Case page's Documents tab, without
    its own page header, case selector or case context bar.
    """
    if not embedded:
        render_page_header(
            "Processing",
            "Document Verification",
            "Evidence-review workspace showing required checklist, verified fields, missing paperwork, and conflicts.",
            breadcrumbs=["Processing", "Document Verification"],
        )

    chosen_id = st.session_state.get(STATE_SELECTED_APP_ID)
    selected_run_id = st.session_state.get(STATE_SELECTED_RUN_ID)
    api_mode = is_api_mode_enabled()
    client = build_ui_api_client() if api_mode else None
    if api_mode and client is None:
        render_alert_box(
            "Backend API Client Unavailable",
            "API_BASE_URL is enabled, but a valid client session is missing.",
            variant="danger",
        )
        return

    if api_mode:
        try:
            catalog = client.list_applicants(limit=500)
        except ApiClientError as exc:
            render_alert_box("Backend API Error", exc.message, variant="danger")
            return
    else:
        catalog = load_applicant_catalog()

    app_ids = [rec["applicant_id"] for rec in catalog]
    c_up = st.container()
    if app_ids and not embedded:
        idx = app_ids.index(chosen_id) if chosen_id in app_ids else 0
        c_sel, c_ws, c_up = st.columns([2.8, 1.1, 1.1], vertical_alignment="bottom")
        with c_sel:
            chosen_id = st.selectbox(
                "Application Document Package",
                options=app_ids,
                index=idx,
                format_func=lambda aid: next(
                    f"{r['applicant_id']} — {r.get('name', 'N/A')} ({r.get('source', 'synthetic')})"
                    for r in catalog
                    if r["applicant_id"] == aid
                ),
                key="doc_review_app_selector",
            )
            if chosen_id != st.session_state.get(STATE_SELECTED_APP_ID):
                clear_stale_workflow_context(chosen_id)
            st.session_state[STATE_SELECTED_APP_ID] = chosen_id
        with c_ws:
            if st.button("App Workspace", key="docs_back_ws", width="stretch"):
                navigate_to("Application Details", applicant_id=chosen_id)
                st.rerun()

    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None
    case_threads = None
    if api_mode:
        doc_case_record = (
            next((r for r in catalog if r["applicant_id"] == chosen_id), None) or {}
        )
        can_view_rev = active_role is not None and (
            check_permission(active_role, Permission.REVIEW_VIEW_ASSIGNED)
            or check_permission(active_role, Permission.REVIEW_VIEW_ALL)
            or check_permission(active_role, Permission.AUDIT_VIEW_ALL)
        )
        doc_case_summary = {}
        if can_view_rev and chosen_id:
            try:
                doc_case_summary = client.get_case_review_summary(
                    chosen_id, run_id=selected_run_id
                )
            except ApiClientError:
                doc_case_summary = {}
        ctx = None
        doc_thread_state: Optional[Dict[str, Any]] = None
        doc_active_tid: Optional[str] = None
        doc_inventory: List[Dict[str, Any]] = []
        if chosen_id:
            try:
                try:
                    doc_inventory = client.list_documents(chosen_id)
                except ApiClientError:
                    doc_inventory = []

                threads_resp = client.list_threads(application_id=chosen_id, limit=25)
                case_threads = threads_resp.get("threads", [])
                preferred_tid = st.session_state.get(STATE_SELECTED_THREAD_ID)
                matched_thread = next(
                    (t for t in case_threads if t.get("thread_id") == preferred_tid),
                    case_threads[0] if case_threads else None,
                )
                if matched_thread is not None:
                    doc_active_tid = matched_thread["thread_id"]
                    st.session_state[STATE_SELECTED_THREAD_ID] = doc_active_tid
                    doc_thread_state = client.get_thread_state(doc_active_tid)
                    store_workflow_snapshot(chosen_id, doc_active_tid, doc_thread_state)
                    thread_ctx = _context_from_workflow_state(doc_thread_state)
                else:
                    thread_ctx = None

                runs = client.list_audit_runs(application_id=chosen_id, limit=25)
                run_ids = {r.get("run_id") for r in runs if r.get("run_id")}
                target_rid = (
                    selected_run_id
                    if selected_run_id in run_ids
                    else (runs[0]["run_id"] if runs else None)
                )
                if target_rid:
                    try:
                        ctx = _context_from_db_record(client.get_audit_run(target_rid))
                    except ApiClientError:
                        ctx = None
                # Prefer live LangGraph document package whenever available (includes supplementary docs)
                if thread_ctx is not None:
                    if ctx is None:
                        ctx = thread_ctx
                    elif (thread_ctx.get("document_package") or {}).get(
                        "documents_found"
                    ):
                        ctx["document_package"] = thread_ctx["document_package"]
                if doc_thread_state is not None and (
                    not doc_case_summary
                    or doc_case_summary.get("ai_recommendation")
                    in {None, "", "NOT_EVALUATED"}
                ):
                    t_meta = doc_thread_state.get("thread") or {}
                    t_sum = doc_thread_state.get("state_summary") or {}
                    doc_case_summary = {
                        **(doc_case_summary or {}),
                        "application_id": chosen_id,
                        "ai_recommendation": t_sum.get("recommendation")
                        or (ctx or {}).get("recommendation"),
                        "human_review_status": (
                            (doc_case_summary or {}).get("human_review_status")
                            if (doc_case_summary or {}).get("human_review_status")
                            not in {None, "", "PENDING"}
                            else (
                                t_meta.get("human_review_status")
                                or ReviewStatus.PENDING.value
                            )
                        ),
                    }
            except ApiClientError:
                ctx = None
    else:
        doc_case_record = get_applicant_record(chosen_id) or {}
        doc_case_summary = get_case_review_summary(chosen_id, run_id=selected_run_id)
        ctx = _normalize_view_context(chosen_id, selected_run_id)
        doc_active_tid = None
        doc_thread_state = None
        doc_inventory = []

    if app_ids:
        can_upload = can_role_access_page(active_role, "New Application")
        existing_thread = case_threads[0] if case_threads else None
        can_supplement = bool(
            existing_thread and dossier_allows_supplementary_upload(existing_thread)
        )
        can_upload_original = not api_mode or (
            case_threads == [] and doc_case_record.get("source") == "submitted"
        )
        with c_up:
            if can_upload and (can_upload_original or can_supplement):
                label = "Upload Supplementary PDFs" if can_supplement else "Upload Docs"
                if st.button(label, key="docs_goto_upload", width="stretch"):
                    queue_existing_applicant_for_intake(doc_case_record)
                    navigate_to("New Application", applicant_id=chosen_id)
                    st.rerun()
            elif existing_thread:
                st.caption(
                    "Read-only dossier. See the case workspace for its next action."
                )
            elif api_mode:
                st.caption(
                    "Uploads are available for submitted dossiers through intake."
                )
    if any(
        doc.get("integrity_status") in {"UNRECOGNIZED", "UNSAFE", "MISSING"}
        for doc in doc_inventory
    ):
        st.warning(
            "Some files lack verified manifest evidence. An authorized operator must reconcile the dossier before evaluation."
        )

    if not embedded:
        render_case_context_bar(
            str(chosen_id or "—"),
            str(doc_case_record.get("name", "N/A")),
            ai_recommendation=doc_case_summary.get("ai_recommendation"),
            human_review_status=doc_case_summary.get("human_review_status"),
            source=str(doc_case_record.get("source", "synthetic")),
        )

    pending_inv: List[Dict[str, Any]] = []
    failed_inv: List[Dict[str, Any]] = []
    dup_inv: List[Dict[str, Any]] = []
    if api_mode and doc_inventory:
        pending_inv = [
            d
            for d in doc_inventory
            if str(d.get("origin_type") or "").upper() == "SUPPLEMENTARY"
            and (
                not d.get("is_incorporated")
                or str(d.get("processing_status") or "").upper() == "UPLOADED"
            )
        ]
        failed_inv = [
            d
            for d in doc_inventory
            if str(d.get("processing_status") or "").upper() == "FAILED"
        ]
        dup_inv = [
            d
            for d in doc_inventory
            if str(d.get("processing_status") or "").upper() == "DUPLICATE_SKIPPED"
        ]
        if pending_inv:
            pending_names = ", ".join(
                str(d.get("filename") or "file.pdf") for d in pending_inv
            )
            render_alert_box(
                "Supplementary Documents Awaiting Reprocessing",
                f"{len(pending_inv)} uploaded supplementary document(s) ({pending_names}) have not yet been incorporated into the active evaluation.",
                variant="warning",
            )
            t_status_cur = str(
                ((doc_thread_state or {}).get("thread") or {}).get("workflow_status")
                or ""
            ).lower()
            t_meta_cur = (doc_thread_state or {}).get("thread") or {}
            can_reproc_doc = active_role is not None and (
                check_permission(active_role, Permission.UNDERWRITING_INITIATE)
                or check_permission(active_role, Permission.REVIEW_SUBMIT_DECISION)
            )
            if (
                can_reproc_doc
                and doc_active_tid
                and not t_meta_cur.get("reconciliation_pending")
                and t_meta_cur.get("human_review_status")
                not in {"APPROVED", "REJECTED"}
                and t_status_cur
                not in {
                    "human_reviewed",
                    "approved",
                    "rejected",
                    "corrected",
                    "completed",
                    "resuming",
                    "recovering",
                }
            ):
                if st.button(
                    "Reprocess Supplementary Documents",
                    key=f"doc_review_reprocess_{chosen_id}_{doc_active_tid}",
                ):
                    try:
                        with st.spinner("Reprocessing supplementary evidence..."):
                            re_out = client.reprocess_thread(
                                doc_active_tid,
                                return_to_pending=False,
                                reason="Triggered from Document Verification",
                            )
                        store_workflow_snapshot(chosen_id, doc_active_tid, re_out)
                        if re_out.get("run_id"):
                            st.session_state[STATE_SELECTED_RUN_ID] = re_out["run_id"]
                        st.success(
                            f"Reprocessed supplementary evidence cleanly (Run: {re_out.get('run_id')})."
                        )
                        st.rerun()
                    except ApiClientError as rep_exc:
                        render_alert_box(
                            "Reprocessing Failed", rep_exc.message, variant="danger"
                        )
        if failed_inv:
            err_lines = "; ".join(
                f"{d.get('filename')}: {sanitize_processing_error(d.get('processing_error'), filename=str(d.get('filename') or '')) if d.get('processing_error') else 'Extraction failed'}"
                for d in failed_inv
            )
            render_alert_box(
                "Supplementary Document Processing Failure",
                err_lines,
                variant="danger",
            )
        with st.container(border=True):
            render_section_heading(
                "Document Package Inventory (Original & Supplementary)",
                "Server-persisted document provenance, processing status, and workflow incorporation state",
            )
            inv_rows: List[List[str]] = []
            for d in doc_inventory:
                origin = str(d.get("origin_type") or "ORIGINAL").upper()
                proc_st = str(d.get("processing_status") or "UNKNOWN").upper()
                if d.get("superseded_by_filename"):
                    proc_st = f"{proc_st} (Superseded -> {d['superseded_by_filename']})"
                inc_label = (
                    f"Incorporated ({d.get('incorporated_in_run_id')})"
                    if d.get("is_incorporated")
                    else "Pending Reprocessing"
                )
                uploader = str(d.get("uploaded_by_username") or "system")
                inv_rows.append(
                    [
                        str(d.get("filename") or "unknown.pdf"),
                        origin,
                        str(d.get("document_type") or "UNCLASSIFIED"),
                        proc_st,
                        inc_label,
                        uploader,
                    ]
                )
            render_banking_table(
                headers=[
                    "Filename",
                    "Origin",
                    "Detected Type",
                    "Processing Status",
                    "Workflow Incorporation",
                    "Uploaded By",
                ],
                rows=inv_rows,
                pill_columns={1, 3},
                scroll_label="Document package inventory",
            )

    doc_pkg = ctx.get("document_package") if ctx else None

    if doc_pkg is None:
        preview_cache = st.session_state.get(STATE_DOC_PREVIEW_CACHE, {})
        preview_key = (
            chosen_id,
            upload_signature_key(st.session_state.get(STATE_STAGED_UPLOADS, [])),
        )
        latest_pkg: Optional[DocumentPackageResult] = preview_cache.get(preview_key)
        if latest_pkg is not None:
            doc_pkg = {
                "processing_status": latest_pkg.processing_status,
                "processing_errors": list(latest_pkg.processing_errors),
                "is_complete": latest_pkg.is_complete,
                "ocr_used": latest_pkg.ocr_used,
                "expected_documents": list(latest_pkg.expected_documents),
                "documents_missing": list(latest_pkg.documents_missing),
                "unclassified_documents": list(latest_pkg.unclassified_documents),
                "duplicate_documents": list(latest_pkg.duplicate_documents),
                "missing_fields": dict(latest_pkg.missing_fields),
                "invalid_fields": dict(latest_pkg.invalid_fields),
                "ambiguous_fields": dict(latest_pkg.ambiguous_fields),
                "field_conflicts": dict(latest_pkg.field_conflicts),
                "security_warnings": list(latest_pkg.security_warnings),
                "documents_found": [
                    {
                        "document_id": d.document_id,
                        "filename": (
                            os.path.basename(d.file_path)
                            if d.file_path
                            else d.document_id
                        ),
                        "document_type": d.document_type,
                        "classification_confidence": float(d.classification_confidence),
                        "classification_status": d.classification_status,
                        "classification_evidence": mask_extracted_value(
                            "evidence", d.classification_evidence
                        ),
                        "is_scanned": d.is_scanned,
                        "extraction_method": d.extraction_method,
                        "page_count": d.page_count,
                        "native_text_pages": d.native_text_pages,
                        "ocr_pages": d.ocr_pages,
                        "empty_pages": d.empty_pages,
                        "failed_pages": d.failed_pages,
                        "extracted_fields": {
                            fn: {
                                "field_name": ef.field_name,
                                "value": mask_extracted_value(
                                    fn, ef.value, ef.masked_value
                                ),
                                "confidence": float(ef.confidence),
                                "source_document": ef.source_document,
                                "page_number": int(ef.page_number),
                                "extraction_method": ef.extraction_method,
                                "validation_status": ef.validation_status,
                                "validation_message": ef.validation_message,
                                "evidence": mask_extracted_value(
                                    fn, ef.evidence, ef.masked_value
                                ),
                            }
                            for fn, ef in sorted(d.extracted_fields.items())
                        },
                    }
                    for d in latest_pkg.documents_found
                ],
            }
            st.info("Showing staged pre-submission document verification preview.")

    if not doc_pkg:
        render_empty_state(
            "No document package processed yet",
            (
                "Upload the supporting documents, then re-run the evaluation "
                "so the package is processed and verified."
                if embedded
                else "Upload supporting PDFs via the Intake Wizard or evaluate this case in Underwriting Results."
            ),
        )
        return

    if pending_inv:
        kpi_ver_val = "Pending Reprocessing"
        kpi_ver_accent = "amber"
    elif failed_inv:
        kpi_ver_val = "Extraction Failed"
        kpi_ver_accent = "coral"
    else:
        kpi_ver_val = format_compact_status(doc_pkg.get("processing_status"))
        kpi_ver_accent = "teal" if not doc_pkg.get("documents_missing") else "amber"

    render_kpi_row(
        [
            {
                "label": "Package Processing",
                "value": kpi_ver_val,
                "status_value": True,
                "accent": kpi_ver_accent,
            },
            {
                "label": "Processed Docs",
                "value": len(doc_pkg.get("documents_found", [])),
                "accent": "indigo",
            },
            {
                "label": "Missing Required",
                "value": len(doc_pkg.get("documents_missing", [])),
                "accent": "coral" if doc_pkg.get("documents_missing") else "teal",
            },
            {
                "label": "Unclassified Docs",
                "value": len(doc_pkg.get("unclassified_documents", [])),
                "accent": (
                    "amber" if doc_pkg.get("unclassified_documents") else "indigo"
                ),
            },
        ]
    )

    doc_verif_cur = str((ctx or {}).get("document_verification_status") or "").upper()
    has_supp_inventory = any(
        str(d.get("origin_type") or "").upper() == "SUPPLEMENTARY"
        for d in doc_inventory
    )
    if has_supp_inventory and not pending_inv and doc_verif_cur != "HUMAN_VERIFIED":
        render_alert_box(
            "Supplementary Evidence Incorporated — Independent Human Verification Pending",
            "Reprocessed supplementary evidence is never marked Human Verified until an authorized underwriter completes review on the updated package.",
            variant="info",
        )

    # Required Document Checklist
    app_rec = doc_case_record if api_mode else (get_applicant_record(chosen_id) or {})
    expected_cats = doc_pkg.get(
        "expected_documents"
    ) or expected_documents_for_employment(
        str(app_rec.get("employment_type", "Salaried"))
    )
    docs_found = doc_pkg.get("documents_found", [])
    found_by_type: Dict[str, List[Dict[str, Any]]] = {}
    for d in docs_found:
        found_by_type.setdefault(str(d.get("document_type", "unknown")), []).append(d)

    with st.container(border=True):
        render_section_heading(
            "Required Document Checklist",
            "Extraction & category coverage across mandatory applicant document requirements",
        )
        checklist_rows: List[List[str]] = []
        for cat in expected_cats:
            matched = found_by_type.get(cat, [])
            if matched:
                filenames = ", ".join(
                    str(m.get("filename", "doc.pdf")) for m in matched
                )
                if pending_inv:
                    status = "Pending Reprocessing"
                elif doc_verif_cur == "HUMAN_VERIFIED":
                    status = "Human Verified"
                else:
                    status = "Present (Extracted)"
            else:
                filenames = (
                    ", ".join(str(d.get("filename")) for d in pending_inv)
                    if pending_inv
                    else "—"
                )
                status = "Pending Reprocessing" if pending_inv else "Missing"
            checklist_rows.append([cat, "Mandatory", status, filenames])
        render_banking_table(
            headers=["Document Category", "Requirement", "Status", "Matched File(s)"],
            rows=checklist_rows,
            pill_columns={2},
        )

    # Alerts & Conflicts requiring human attention
    if doc_pkg.get("documents_missing"):
        render_alert_box(
            "Missing Required Documents",
            ", ".join(doc_pkg["documents_missing"]),
            variant="warning",
        )
    if doc_pkg.get("unclassified_documents"):
        render_alert_box(
            "Unclassified Files",
            ", ".join(doc_pkg["unclassified_documents"]),
            variant="danger",
        )
    if doc_pkg.get("security_warnings"):
        render_alert_box(
            "PDF Security Warnings",
            "; ".join(doc_pkg["security_warnings"]),
            variant="warning",
        )
    pkg_dups = list(doc_pkg.get("duplicate_documents") or [])
    if pkg_dups or dup_inv:
        dup_msgs: List[str] = []
        for d in dup_inv:
            dup_msgs.append(
                f"{d.get('filename')}: {d.get('processing_error') or 'Exact SHA-256 duplicate skipped'}"
            )
        for item in pkg_dups:
            if isinstance(item, dict):
                dup_name = (
                    item.get("duplicate_file")
                    or item.get("filename")
                    or "duplicate.pdf"
                )
                orig_name = item.get("original_file") or "existing document"
                dup_msgs.append(
                    f"{dup_name} matches {orig_name} (exact SHA-256 duplicate skipped)"
                )
            else:
                dup_msgs.append(str(item))
        render_alert_box(
            "Duplicate Binary Documents Identified",
            "; ".join(dict.fromkeys(dup_msgs)),
            variant="warning",
        )
    if doc_pkg.get("field_conflicts"):
        render_alert_box(
            "Conflicting Extracted Information",
            format_structured_conflicts(doc_pkg["field_conflicts"]),
            variant="danger",
        )
    if doc_pkg.get("historical_resolved_conflicts"):
        hist_msgs = [
            f"{h.get('field_name')}: '{h.get('superseded_document')}' reconciled with '{h.get('superseded_by_filename') or h.get('active_document')}'"
            for h in doc_pkg["historical_resolved_conflicts"][:5]
        ]
        render_alert_box(
            "Resolved Historical Conflicts (Superseded Evidence Retained)",
            "; ".join(hist_msgs),
            variant="info",
        )
    if doc_pkg.get("processing_errors"):
        safe_errs = [
            sanitize_processing_error(err) for err in doc_pkg["processing_errors"]
        ]
        render_alert_box(
            "Extraction Warnings / Errors",
            "; ".join(safe_errs),
            variant="danger",
        )

    if not docs_found:
        render_empty_state(
            "Zero Classified Documents Found",
            "Upload missing PDF documents to verify applicant income, identity, and bank balances.",
        )
        return

    render_section_heading(
        "Extracted Evidence & Field Verification",
        "Extracted applicant fields (PII masked); technical OCR telemetry resides in expanders below",
    )
    missing_fields_map = doc_pkg.get("missing_fields", {})
    invalid_fields_map = doc_pkg.get("invalid_fields", {})
    ambiguous_fields_map = doc_pkg.get("ambiguous_fields", {})

    for doc in docs_found:
        fname = str(doc.get("filename", doc.get("document_id", "Document")))
        dtype = str(doc.get("document_type", "unknown"))
        clf_conf = float(doc.get("classification_confidence", 0.0)) * 100.0
        ext_map = doc.get("extracted_fields", {})
        verified_cnt = sum(
            1
            for f in ext_map.values()
            if str(f.get("validation_status", "valid")).lower() == "valid"
        )
        doc_miss = missing_fields_map.get(fname, [])
        doc_inv = invalid_fields_map.get(fname, [])
        doc_amb = ambiguous_fields_map.get(fname, [])

        with st.container(border=True):
            top_l, top_r = st.columns([3.0, 1.4], vertical_alignment="center")
            doc_origin = str(doc.get("origin_type") or "ORIGINAL").upper()
            origin_tone = "purple" if doc_origin == "SUPPLEMENTARY" else "neutral"
            inc_flag = doc.get("is_incorporated", True)
            inc_badge = "Incorporated" if inc_flag else "Pending Reprocessing"
            with top_l:
                st.markdown(
                    f"**{_esc(fname)}** &nbsp; {render_status_pill(dtype, 'teal')} &nbsp; "
                    f"{render_status_pill(doc_origin, origin_tone)} &nbsp; "
                    f"{render_status_pill(str(doc.get('classification_status', 'N/A')))} &nbsp; "
                    f"{render_status_pill(inc_badge, 'success' if inc_flag else 'warning')}",
                    unsafe_allow_html=True,
                )
            with top_r:
                st.caption(
                    f"Extracted Valid: {verified_cnt} · Missing: {len(doc_miss)} · Invalid: {len(doc_inv)}"
                )

            if doc_miss:
                st.warning(f"Missing Expected Fields: {', '.join(doc_miss)}")
            if doc_inv:
                st.error(f"Invalid Fields: {format_structured_conflicts(doc_inv)}")
            if doc_amb:
                st.warning(f"Ambiguous Fields: {format_structured_conflicts(doc_amb)}")

            safe_filename = os.path.basename(fname)
            if not api_mode:
                source_path = os.path.join(
                    get_documents_base_dir(), str(chosen_id), safe_filename
                )
                if os.path.isfile(source_path):
                    with st.expander("Preview source document", expanded=False):
                        st.caption(
                            "Preview renders the first source PDF page locally. Field references below identify the exact extracted page."
                        )
                        try:
                            preview_image = PDFReader().render_page_image(
                                source_path, page_number=1, dpi=120
                            )
                            st.image(
                                preview_image,
                                caption=f"{safe_filename} · page 1",
                                width="stretch",
                            )
                            with open(source_path, "rb") as source_file:
                                st.download_button(
                                    "Download source PDF",
                                    data=source_file.read(),
                                    file_name=safe_filename,
                                    mime="application/pdf",
                                    key=f"doc_download_{chosen_id}_{safe_filename}",
                                )
                        except Exception as exc:
                            render_alert_box(
                                "Preview Unavailable",
                                f"The source PDF could not be rendered safely: {exc}",
                                variant="warning",
                            )
                else:
                    st.caption(
                        "A source PDF preview is unavailable for this recorded document package."
                    )
            else:
                st.caption(
                    "Document files are managed on the FastAPI backend; local disk PDF preview is disabled in Connected FastAPI Mode."
                )

            if ext_map:
                primary_rows: List[List[str]] = []
                tech_rows: List[List[str]] = []
                for field_key, fdata in ext_map.items():
                    vstat = str(fdata.get("validation_status", "valid")).lower()
                    primary_rows.append(
                        [
                            str(fdata.get("field_name", field_key)),
                            str(fdata.get("value", "N/A")),
                            format_compact_status(vstat),
                            str(fdata.get("page_number", 1)),
                        ]
                    )
                    tech_rows.append(
                        [
                            str(fdata.get("field_name", field_key)),
                            str(fdata.get("extraction_method", "N/A")),
                            f"{float(fdata.get('confidence', 0.0)) * 100:.1f}%",
                            str(fdata.get("validation_message") or "—"),
                            str(fdata.get("evidence", "")),
                        ]
                    )
                render_banking_table(
                    headers=["Field", "Extracted Value (Masked)", "Validation", "Page"],
                    rows=primary_rows,
                    pill_columns={2},
                )
                with st.expander(
                    "Technical OCR & Extraction Diagnostics", expanded=False
                ):
                    render_kv_grid(
                        [
                            ("Detected Category", dtype),
                            ("Heuristic Confidence", f"{clf_conf:.1f}%"),
                            (
                                "Extraction Method",
                                str(doc.get("extraction_method", "digital")),
                            ),
                            (
                                "Pages (Native / OCR / Empty / Fail)",
                                f"{doc.get('native_text_pages', 0)} / {doc.get('ocr_pages', 0)} / "
                                f"{doc.get('empty_pages', 0)} / {doc.get('failed_pages', 0)}",
                            ),
                        ],
                        columns=4,
                    )
                    render_banking_table(
                        headers=[
                            "Field",
                            "Method",
                            "Heuristic Conf",
                            "Message",
                            "Masked Evidence",
                        ],
                        rows=tech_rows,
                    )
            else:
                st.caption("No structured fields extracted from this document.")
