"""Unified review queue and case review summaries (split from workflow_coordinator, audit F-22)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import HTTPException, status

from app.api.workflow_schemas import (
    WorkflowSafeStateSummary,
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
from app.database.workflow_store import (
    pending_document_reconciliation,
)
from app.orchestration.service import (
    UnderwritingWorkflowService,
)
from app.schemas.review import ReviewStatus
from app.utils.helpers import get_logger

logger = get_logger("app.api.workflow_coordinator")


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
