"""Human Review Queue & Single-Case Underwriting Decision Workbench.

Preserves RBAC, Maker-Checker (no self-review), Supervisor-only corrections,
append-only audit history, and optimistic status locking intact.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import streamlit as st

from app.auth.models import Role
from app.auth.permissions import (
    MakerCheckerError,
    Permission,
    check_permission,
    enforce_correction_requires_supervisor,
    enforce_not_self_review,
)
from app.review.service import (
    compute_review_queue_metrics,
    get_case_review_summary,
    list_review_queue,
    record_additional_info_return,
    submit_human_review_safe,
)
from app.schemas.review import (
    VERIFIABLE_FIELD_IDS,
    HumanReviewAction,
    ReviewStatus,
)
from app.ui.api_client import (
    ApiClientError,
    build_ui_api_client,
    is_api_mode_enabled,
)
from app.ui.components import (
    format_compact_status,
    format_fraud_status_display,
    format_inr,
    format_risk_score_display,
    format_structured_conflicts,
    render_alert_box,
    render_banking_table,
    render_case_context_bar,
    render_conflicts_panel,
    render_empty_state,
    render_factor_cards,
    render_fraud_assessment_panel,
    render_human_vs_ai_summary_panel,
    render_kpi_row,
    render_kv_grid,
    render_page_title,
    render_section_heading,
)
from app.ui.services import (
    get_applicant_record,
    load_applicant_catalog,
    mask_extracted_value,
)
from app.ui.state import (
    STATE_LAST_REVIEW_RECEIPT,
    STATE_SELECTED_APP_ID,
    STATE_SELECTED_RUN_ID,
    STATE_SELECTED_THREAD_ID,
    clear_stale_workflow_context,
    get_authenticated_ui_user,
    navigate_to,
    queue_existing_applicant_for_intake,
    store_workflow_snapshot,
)
from app.ui.viewmodels import reason_headline
from app.ui.views_results import (
    _context_from_workflow_state,
    workflow_ctx_to_run_record,
)

_ACTION_UI_LABELS: Dict[str, HumanReviewAction] = {
    "Approve": HumanReviewAction.APPROVE,
    "Reject": HumanReviewAction.REJECT,
    "Request Additional Information": HumanReviewAction.REQUEST_ADDITIONAL_INFO,
    "Return for Further Investigation": HumanReviewAction.RETURN_FOR_INVESTIGATION,
}


def _trigger_line(triggers: List[Any], limit: int = 3) -> str:
    """Short queue text: status tokens as labels, sentences cut to their
    first clause, at most ``limit`` items plus a count of the rest."""
    items = [
        format_compact_status(str(t)) if " " not in str(t) else reason_headline(t, 60)
        for t in triggers
        if str(t).strip()
    ]
    if not items:
        return "None"
    more = len(items) - limit
    return " · ".join(items[:limit]) + (f" · +{more} more" if more > 0 else "")


def _format_utc_short(ts: Optional[str]) -> str:
    """Format ISO timestamp compactly."""
    if not ts:
        return "—"
    return str(ts)[:16].replace("T", " ")


def _build_api_review_receipt(result: Dict[str, Any]) -> Dict[str, Any]:
    """Build a display-safe receipt dictionary from /api/v1/reviews/submit response."""
    ev = dict(result.get("event") or {})
    if result.get("source_mode") == "langgraph":
        ev["_workflow_meta"] = {
            "thread_id": result.get("thread_id"),
            "workflow_status": result.get("workflow_status"),
            "human_review_status": result.get("human_review_status"),
            "interrupted": result.get("interrupted"),
            "legacy_projection_synced": result.get("legacy_projection_synced"),
            "legacy_sync_recoverable": result.get("legacy_sync_recoverable"),
            "legacy_sync_status": result.get("legacy_sync_status"),
        }
    return ev


def _workflow_thread_to_queue_item(
    thread: Dict[str, Any],
    state_resp: Optional[Dict[str, Any]],
    applicant_rec: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Adapt an active/unsynced LangGraph workflow thread cleanly into a queue item."""
    merged_state = state_resp or {"thread": thread, "state_summary": {}}
    summary = merged_state.get("state_summary") or {}
    t_meta = merged_state.get("thread") or thread
    wf_status = str(
        t_meta.get("workflow_status") or summary.get("workflow_status") or ""
    )
    wf_ctx = _context_from_workflow_state(merged_state)
    run_record = workflow_ctx_to_run_record(wf_ctx, t_meta, fallback_run_id=True)
    run_id = str(run_record.get("run_id") or "")
    rev_status = str(t_meta.get("human_review_status") or ReviewStatus.PENDING.value)
    app_id = str(t_meta.get("application_id") or "")
    app_name = str(
        summary.get("applicant_name_masked")
        or (applicant_rec or {}).get("name")
        or app_id
    )
    rev_hist = list(summary.get("review_history") or [])
    hum_dec = (
        rev_hist[-1].get("human_decision")
        if rev_hist
        else summary.get("human_decision_outcome")
    )
    triggers = list(summary.get("outstanding_review_requirements") or [])
    if not triggers and wf_status.lower() == "awaiting_human_review":
        triggers = ["WORKFLOW_AWAITING_HUMAN_REVIEW"]

    return {
        "applicant_id": app_id,
        "applicant_name": app_name,
        "source_run_id": run_id,
        "ai_recommendation": wf_ctx["recommendation"],
        "pipeline_status": wf_ctx["pipeline_status"],
        "risk_category": wf_ctx["risk_category"],
        "risk_score": wf_ctx["risk_score"],
        "attention_triggers": triggers,
        "human_review_status": rev_status,
        "human_decision": hum_dec,
        "submission_timestamp": str(
            t_meta.get("updated_at") or t_meta.get("created_at") or ""
        ),
        "run_record": run_record,
        "_thread_id": str(t_meta.get("thread_id") or ""),
        "_thread_state": state_resp,
    }


def _matches_queue_filters(
    item: Dict[str, Any],
    *,
    f_app: str,
    f_ai_rec: str,
    f_pipe: str,
    f_risk: str,
    f_rev_status: str,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
) -> bool:
    """Apply standard UI queue filters cleanly to merged LangGraph queue items."""
    if f_app:
        q = f_app.lower()
        if (
            q not in str(item.get("applicant_id", "")).lower()
            and q not in str(item.get("applicant_name", "")).lower()
        ):
            return False
    if f_ai_rec != "ALL" and item.get("ai_recommendation") != f_ai_rec:
        return False
    if f_pipe != "ALL" and item.get("pipeline_status") != f_pipe:
        return False
    if f_risk != "ALL" and item.get("risk_category") != f_risk:
        return False
    submission_date = str(item.get("submission_timestamp") or "")[:10]
    if (start_date or end_date) and (
        not submission_date
        or (start_date and submission_date < start_date.isoformat())
        or (end_date and submission_date > end_date.isoformat())
    ):
        return False
    st_val = str(item.get("human_review_status") or "PENDING")
    if f_rev_status == "NEEDS_HUMAN_ACTION":
        return st_val in {
            ReviewStatus.PENDING.value,
            ReviewStatus.IN_REVIEW.value,
            ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
            ReviewStatus.INVESTIGATION_REQUIRED.value,
        }
    if f_rev_status != "ALL" and st_val != f_rev_status:
        return False
    return True


def _handle_api_review_error(exc: ApiClientError, run_id: str) -> None:
    """Display contextual 409/403/validation error guidance without silent retries."""
    if exc.kind == "conflict":
        render_alert_box(
            "State Conflict Detected (409)",
            f"{exc.message} Refresh case state before re-submitting to verify latest review status.",
            variant="warning",
        )
        if st.button("Refresh Latest Case State", key=f"rq_refresh_conflict_{run_id}"):
            st.rerun()
    elif exc.kind == "forbidden":
        render_alert_box(
            "Action Forbidden (RBAC / Maker-Checker)", exc.message, variant="danger"
        )
    else:
        st.error(exc.message)


def _render_review_receipt() -> None:
    """Display confirmation receipt after recording a human review event."""
    receipt = st.session_state.get(STATE_LAST_REVIEW_RECEIPT)
    if not receipt:
        return
    with st.container(border=True):
        st.success(
            f"Recorded human review event **`{receipt.get('review_id', 'REV')}`** for `{receipt.get('application_id', '')}` — "
            f"Action: `{receipt.get('action', '')}` | Review Status: **`{receipt.get('new_review_status', '')}`** "
            f"(Human Decision: `{receipt.get('human_decision') or 'Not yet recorded'}`)"
        )
        st.caption(
            f"Reviewer `{receipt.get('reviewer_id', '')}` · Timestamp `{_format_utc_short(receipt.get('review_timestamp'))} UTC` · "
            f"Source AI Run `{receipt.get('source_run_id', '')}`"
        )
        wf_meta = receipt.get("_workflow_meta")
        if isinstance(wf_meta, dict) and wf_meta.get("thread_id"):
            st.caption(
                f"LangGraph Thread `{wf_meta.get('thread_id')}` · "
                f"Workflow Status `{wf_meta.get('workflow_status')}` · "
                f"Legacy Sync `{wf_meta.get('legacy_sync_status')}`"
            )
            if wf_meta.get("legacy_sync_recoverable"):
                render_alert_box(
                    "Legacy Audit Sync Pending Recovery",
                    "The LangGraph checkpoint recorded this decision, but legacy audit/review projection requires recovery.",
                    variant="warning",
                )


def render_underwriter_review_queue_view() -> None:
    """Render prioritized Human Review queue + focused single-case decision workbench."""
    if "_ui_pending_clear_review_form" in st.session_state:
        rid_clear = st.session_state.pop("_ui_pending_clear_review_form")
        for prefix in (
            f"rq_confirm_{rid_clear}",
            f"rq_reason_{rid_clear}",
            f"rq_comments_{rid_clear}",
            f"rq_add_info_req_{rid_clear}",
            f"rq_inv_instr_{rid_clear}",
            f"rq_corr_expl_{rid_clear}",
            f"rq_is_correction_{rid_clear}",
        ):
            st.session_state.pop(prefix, None)

    render_page_title(
        "Review queue",
        "Cases waiting for a human decision, most urgent first. "
        "Select one to open its decision workbench.",
    )

    auth_user = get_authenticated_ui_user()
    if auth_user is not None:
        if not (
            check_permission(auth_user.role, Permission.REVIEW_VIEW_ASSIGNED)
            or check_permission(auth_user.role, Permission.REVIEW_VIEW_ALL)
        ):
            st.error(
                f"Access denied: role '{auth_user.role.value}' is not authorized to access the Underwriter Review Queue."
            )
            return

    _render_review_receipt()

    api_mode = is_api_mode_enabled()
    client = build_ui_api_client() if api_mode else None
    if api_mode and client is None:
        render_alert_box(
            "Backend API Client Unavailable",
            "API_BASE_URL is configured, but an authenticated API session is missing.",
            variant="danger",
        )
        return

    all_threads: List[Dict[str, Any]] = []
    workflow_queue_items: List[Dict[str, Any]] = []
    api_catalog_map: Dict[str, Dict[str, Any]] = {}
    if api_mode:
        try:
            q_resp = client.get_review_queue()
            all_queue_items = list(q_resp.get("queue", []))
            threads_resp = client.list_threads(limit=500)
            all_threads = threads_resp.get("threads", [])
            api_catalog = client.list_applicants(limit=500)
            api_catalog_map = {
                r["applicant_id"]: r for r in api_catalog if r.get("applicant_id")
            }

            queued_run_ids = {
                item.get("source_run_id")
                for item in all_queue_items
                if item.get("source_run_id")
            }
            queued_thread_ids = {
                item.get("thread_id") or item.get("_thread_id")
                for item in all_queue_items
                if item.get("thread_id") or item.get("_thread_id")
            }
            for item in all_queue_items:
                if item.get("thread_id") and not item.get("_thread_id"):
                    item["_thread_id"] = item["thread_id"]
                aid = str(item.get("applicant_id") or "")
                cur_name = str(item.get("applicant_name") or "").strip()
                if (
                    (not cur_name or cur_name == "Unknown Applicant")
                    and aid
                    and aid in api_catalog_map
                ):
                    fallback_name = str(api_catalog_map[aid].get("name") or "").strip()
                    if fallback_name:
                        item["applicant_name"] = fallback_name
            for thr in all_threads:
                wf_st = str(thr.get("workflow_status", "")).lower()
                rev_st = str(thr.get("human_review_status", "")).upper()
                if (
                    thr.get("thread_id") in queued_thread_ids
                    or thr.get("latest_run_id") in queued_run_ids
                ):
                    continue
                if wf_st == "awaiting_human_review" or rev_st in {
                    ReviewStatus.PENDING.value,
                    ReviewStatus.IN_REVIEW.value,
                    ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
                    ReviewStatus.INVESTIGATION_REQUIRED.value,
                }:
                    try:
                        thr_state = client.get_thread_state(thr["thread_id"])
                    except ApiClientError:
                        thr_state = None
                    w_item = _workflow_thread_to_queue_item(
                        thr,
                        thr_state,
                        api_catalog_map.get(thr.get("application_id", "")),
                    )
                    workflow_queue_items.append(w_item)
                    all_queue_items.append(w_item)

            metrics = compute_review_queue_metrics(all_queue_items)
        except ApiClientError as exc:
            render_alert_box("Backend API Error", exc.message, variant="danger")
            return
    else:
        catalog = load_applicant_catalog()
        catalog_map = {
            rec["applicant_id"]: rec for rec in catalog if rec.get("applicant_id")
        }

        all_queue_items = list_review_queue(
            applicant_catalog_by_id=catalog_map,
            include_finalized=True,
        )
        metrics = compute_review_queue_metrics(all_queue_items)

    action_needed_total = (
        metrics["pending_reviews"]
        + metrics["in_progress"]
        + metrics["additional_info_requested"]
        + metrics["investigation_required"]
    )
    finalized_total = (
        metrics["approved_by_underwriter"] + metrics["rejected_by_underwriter"]
    )

    render_kpi_row(
        [
            {
                "label": "Needs action",
                "value": action_needed_total,
                "meta": f"{metrics['completed_ai_decisions']} completed evaluations tracked",
                "accent": "amber",
            },
            {
                "label": "Not yet claimed",
                "value": metrics["pending_reviews"],
                "meta": "Awaiting initial claim or decision",
                "accent": "indigo",
            },
            {
                "label": "In review or follow-up",
                "value": metrics["in_progress"]
                + metrics["additional_info_requested"]
                + metrics["investigation_required"],
                "meta": f"{metrics['additional_info_requested']} info req · {metrics['investigation_required']} investigation",
                "accent": "teal",
            },
            {
                "label": "Decided",
                "value": finalized_total,
                "meta": f"{metrics['approved_by_underwriter']} approved · {metrics['rejected_by_underwriter']} rejected",
                "accent": "coral" if metrics["rejected_by_underwriter"] else "teal",
            },
        ]
    )

    if api_mode and all_threads:
        pending_reconciliations = [
            t for t in all_threads if t.get("reconciliation_pending")
        ]
        can_recover = auth_user is not None and check_permission(
            auth_user.role, Permission.REVIEW_SUBMIT_DECISION
        )
        for pending in pending_reconciliations:
            pending_thread = str(pending["thread_id"])
            pending_app = str(pending["application_id"])
            render_alert_box(
                "Document reconciliation pending",
                f"Case {pending_app} requires an authorized Checker to recover the saved reconciliation.",
                variant="warning",
            )
            if can_recover and st.button(
                "Recover document reconciliation",
                key=f"rq_recover_reconciliation_{pending_thread}",
            ):
                try:
                    result = client.recover_thread(pending_thread)
                    store_workflow_snapshot(pending_app, pending_thread, result)
                    st.rerun()
                except ApiClientError as exc:
                    _handle_api_review_error(exc, pending_thread)

        unsynced_threads = [
            t
            for t in all_threads
            if (
                not t.get("reconciliation_pending")
                and (
                    bool(t.get("legacy_sync_recoverable"))
                    or str(t.get("legacy_sync_status") or "").upper()
                    in {"PENDING_RETRY", "FAILED"}
                )
            )
        ]
        if unsynced_threads:
            with st.container(border=True):
                render_alert_box(
                    f"Workflow Sync / Recovery Notice ({len(unsynced_threads)} Thread(s))",
                    "One or more persistent LangGraph workflows require sync recovery or review reconciliation before appearing in the standard queue.",
                    variant="warning",
                )
                for ut in unsynced_threads[:5]:
                    u_tid = str(ut["thread_id"])
                    u_app = str(ut["application_id"])
                    c_u1, c_u2 = st.columns([3.0, 1.2], vertical_alignment="center")
                    c_u1.caption(
                        f"App `{u_app}` · Thread `{u_tid}` · Workflow `{ut.get('workflow_status')}` · Review `{ut.get('human_review_status')}`"
                    )
                    if c_u2.button(
                        "Recover Sync",
                        key=f"rq_recover_unsynced_{u_tid}",
                        width="stretch",
                    ):
                        try:
                            rec = client.recover_thread(u_tid)
                            store_workflow_snapshot(u_app, u_tid, rec)
                            st.success(
                                f"Recovered thread `{u_tid}` (Sync: {rec.get('legacy_sync_status')})."
                            )
                            st.rerun()
                        except ApiClientError as exc:
                            _handle_api_review_error(exc, u_tid)

    if not all_queue_items:
        render_empty_state(
            "Review Queue Empty",
            "No underwriting runs exist yet. Submit a new loan application or run underwriting first.",
        )
        return

    # Streamlined Primary Queue Filters
    f1, f2, f4 = st.columns([2.2, 1.6, 0.8], vertical_alignment="bottom")
    f_app = f1.text_input(
        "Search",
        value="",
        key="rq_filter_app",
        placeholder="Application ID or applicant name",
        icon=":material/search:",
    ).strip()
    f_rev_status = f2.selectbox(
        "Review status",
        options=[
            "NEEDS_HUMAN_ACTION",
            "ALL",
            "PENDING",
            "IN_REVIEW",
            "APPROVED",
            "REJECTED",
            "ADDITIONAL_INFO_REQUESTED",
            "INVESTIGATION_REQUIRED",
        ],
        index=0,
        format_func=lambda v: (
            "Needs human action"
            if v == "NEEDS_HUMAN_ACTION"
            else ("All" if v == "ALL" else format_compact_status(v))
        ),
        key="rq_filter_rev_status",
    )

    if metrics.get("failed_pipeline_runs"):
        st.caption(
            f"Run integrity: {metrics['failed_pipeline_runs']} failed run(s) are "
            "excluded from AI counts."
        )

    with f4.popover("Filters", icon=":material/tune:", width="stretch"):
        fc2 = fc3 = fc4 = st.container()
        f_ai_rec = fc2.selectbox(
            "AI recommendation",
            options=["ALL", "APPROVE", "REJECT", "MANUAL_REVIEW"],
            key="rq_filter_ai_rec",
        )
        f_pipe = fc3.selectbox(
            "Run status",
            options=["ALL", "SUCCESS", "PARTIAL_SUCCESS", "FAILED"],
            key="rq_filter_pipe",
        )
        f_risk = fc4.selectbox(
            "Risk category",
            options=["ALL", "LOW", "MEDIUM", "HIGH", "BORDERLINE", "UNAVAILABLE"],
            key="rq_filter_risk",
        )
        dc1 = dc2 = dc3 = st.container()
        use_dates = dc1.checkbox(
            "Filter by submission date", value=False, key="rq_use_dates"
        )
        start_d = (
            dc2.date_input("From Date", value=date(2026, 1, 1), key="rq_start_date")
            if use_dates
            else None
        )
        end_d = (
            dc3.date_input("To Date", value=datetime.now().date(), key="rq_end_date")
            if use_dates
            else None
        )

    if api_mode:
        try:
            filtered_resp = client.get_review_queue(
                application_id=f_app or None,
                ai_recommendation=None if f_ai_rec == "ALL" else f_ai_rec,
                pipeline_status=None if f_pipe == "ALL" else f_pipe,
                risk_category=None if f_risk == "ALL" else f_risk,
                review_status=f_rev_status,
                start_date=start_d.isoformat() if use_dates and start_d else None,
                end_date=end_d.isoformat() if use_dates and end_d else None,
            )
            filtered_items = list(filtered_resp.get("queue", []))
            for it in filtered_items:
                if it.get("thread_id") and not it.get("_thread_id"):
                    it["_thread_id"] = it["thread_id"]
                aid_f = str(it.get("applicant_id") or "")
                cur_n = str(it.get("applicant_name") or "").strip()
                if (
                    (not cur_n or cur_n == "Unknown Applicant")
                    and aid_f
                    and aid_f in api_catalog_map
                ):
                    fb = str(api_catalog_map[aid_f].get("name") or "").strip()
                    if fb:
                        it["applicant_name"] = fb
            seen_keys = {
                (it.get("applicant_id"), it.get("source_run_id"))
                for it in filtered_items
            }
            seen_thread_ids = {
                it.get("_thread_id") or it.get("thread_id")
                for it in filtered_items
                if it.get("_thread_id") or it.get("thread_id")
            }
            for w_it in workflow_queue_items:
                if _matches_queue_filters(
                    w_it,
                    f_app=f_app,
                    f_ai_rec=f_ai_rec,
                    f_pipe=f_pipe,
                    f_risk=f_risk,
                    f_rev_status=f_rev_status,
                    start_date=start_d,
                    end_date=end_d,
                ):
                    k = (w_it.get("applicant_id"), w_it.get("source_run_id"))
                    wtid = w_it.get("_thread_id")
                    if k not in seen_keys and (not wtid or wtid not in seen_thread_ids):
                        seen_keys.add(k)
                        if wtid:
                            seen_thread_ids.add(wtid)
                        filtered_items.append(w_it)
        except ApiClientError as exc:
            render_alert_box("Queue Filter Error", exc.message, variant="danger")
            return
    else:
        filtered_items = list_review_queue(
            applicant_catalog_by_id=catalog_map,
            application_id_filter=f_app or None,
            ai_recommendation_filter=None if f_ai_rec == "ALL" else f_ai_rec,
            pipeline_status_filter=None if f_pipe == "ALL" else f_pipe,
            risk_category_filter=None if f_risk == "ALL" else f_risk,
            review_status_filter=f_rev_status,
            start_date=start_d.isoformat() if use_dates and start_d else None,
            end_date=end_d.isoformat() if use_dates and end_d else None,
            include_finalized=True,
        )

    if not filtered_items:
        render_empty_state(
            "No Matching Queue Cases",
            "No cases match the active review filters.",
        )
        return

    with st.container(border=True):
        render_section_heading(
            "Queue",
            f"{len(filtered_items)} case(s) matching queue view",
        )
        render_banking_table(
            headers=[
                "ID",
                "Applicant",
                "AI Rec",
                "Risk",
                "Triggers",
                "Review Status",
                "Human Decision",
                "Submitted (UTC)",
            ],
            rows=[
                [
                    item["applicant_id"],
                    item["applicant_name"],
                    format_compact_status(item["ai_recommendation"]),
                    format_compact_status(item["risk_category"]),
                    _trigger_line(item["attention_triggers"]),
                    format_compact_status(item["human_review_status"]),
                    (
                        format_compact_status(item["human_decision"])
                        if item.get("human_decision")
                        else "Pending"
                    ),
                    _format_utc_short(item["submission_timestamp"]),
                ]
                for item in filtered_items
            ],
            pill_columns={2, 3, 5, 6},
        )

    # ------------------------------------------------------------------
    # Single-Case Focus Workbench
    # ------------------------------------------------------------------
    app_counts = Counter(str(item["applicant_id"]) for item in filtered_items)
    item_by_key: Dict[str, Dict[str, Any]] = {}
    selector_keys: List[str] = []
    for item in filtered_items:
        aid = str(item["applicant_id"])
        uniq = str(
            item.get("_thread_id") or item.get("source_run_id") or len(selector_keys)
        )
        key = f"{aid} · {uniq}" if app_counts[aid] > 1 else aid
        if key in item_by_key:
            key = f"{aid} · {uniq} #{len(selector_keys)}"
        item_by_key[key] = item
        selector_keys.append(key)

    pref_tid = st.session_state.get(STATE_SELECTED_THREAD_ID)
    pref_id = st.session_state.get(STATE_SELECTED_APP_ID)
    default_idx = 0
    if pref_tid:
        tid_idx = next(
            (
                i
                for i, k in enumerate(selector_keys)
                if item_by_key[k].get("_thread_id") == pref_tid
            ),
            None,
        )
        if tid_idx is not None:
            default_idx = tid_idx
    if default_idx == 0 and pref_id:
        matching_idxs = [
            i
            for i, k in enumerate(selector_keys)
            if item_by_key[k]["applicant_id"] == pref_id
        ]
        if matching_idxs:
            active_idx = next(
                (
                    i
                    for i in matching_idxs
                    if str(
                        item_by_key[selector_keys[i]].get("human_review_status", "")
                    ).upper()
                    not in {
                        ReviewStatus.APPROVED.value,
                        ReviewStatus.REJECTED.value,
                    }
                ),
                matching_idxs[0],
            )
            default_idx = active_idx

    sel_col, ws_col = st.columns([3.0, 1.1], vertical_alignment="bottom")
    with sel_col:
        selected_selector_key = st.selectbox(
            "Case under review",
            options=selector_keys,
            index=default_idx,
            format_func=lambda k: (
                lambda it: (
                    f"{it['applicant_id']} — {it['applicant_name']} "
                    f"[{format_compact_status(it['ai_recommendation'])} · {format_compact_status(it['human_review_status'])}]"
                    + (
                        f" (Thread: {it['_thread_id']})"
                        if it.get("_thread_id")
                        and app_counts[str(it["applicant_id"])] > 1
                        else (
                            f" (Run: {it['source_run_id']})"
                            if app_counts[str(it["applicant_id"])] > 1
                            else ""
                        )
                    )
                )
            )(item_by_key[k]),
            key="rq_selected_case_id",
        )
    selected_item = item_by_key[selected_selector_key]
    selected_case_id = str(selected_item["applicant_id"])
    with ws_col:
        if st.button(
            "Open case",
            icon=":material/open_in_new:",
            key="rq_open_ws",
            width="stretch",
        ):
            navigate_to("Application Details", applicant_id=selected_case_id)
            st.rerun()

    run_row = selected_item["run_record"]
    run_id = selected_item["source_run_id"]
    prev_case = st.session_state.get(STATE_SELECTED_APP_ID)
    st.session_state[STATE_SELECTED_APP_ID] = selected_case_id
    st.session_state[STATE_SELECTED_RUN_ID] = run_id
    if prev_case != selected_case_id:
        clear_stale_workflow_context(selected_case_id)

    thread_state: Optional[Dict[str, Any]] = None
    active_thread_id: Optional[str] = None
    if api_mode:
        try:
            case_summary = client.get_case_review_summary(
                selected_case_id, run_id=run_id
            )
            selected_case_record = api_catalog_map.get(selected_case_id) or {}
            if not selected_case_record:
                try:
                    selected_case_record = client.get_applicant(selected_case_id)
                except ApiClientError:
                    selected_case_record = {}
        except ApiClientError as exc:
            render_alert_box("Case Summary Unavailable", exc.message, variant="danger")
            return

        case_threads = [
            t for t in all_threads if t.get("application_id") == selected_case_id
        ]
        item_tid = selected_item.get("_thread_id")
        item_rev_st = str(selected_item.get("human_review_status") or "").upper()
        matched_thread = (
            next(
                (
                    t
                    for t in case_threads
                    if item_tid and t.get("thread_id") == item_tid
                ),
                None,
            )
            or next(
                (
                    t
                    for t in case_threads
                    if run_id
                    and (
                        t.get("latest_run_id") == run_id or t.get("thread_id") == run_id
                    )
                ),
                None,
            )
            or next(
                (
                    t
                    for t in case_threads
                    if pref_tid
                    and t.get("thread_id") == pref_tid
                    and str(t.get("human_review_status") or "").upper() == item_rev_st
                ),
                None,
            )
            or next(
                (
                    t
                    for t in case_threads
                    if str(t.get("human_review_status") or "").upper() == item_rev_st
                ),
                None,
            )
            or (case_threads[0] if case_threads else None)
        )
        if matched_thread is not None:
            active_thread_id = matched_thread["thread_id"]
            st.session_state[STATE_SELECTED_THREAD_ID] = active_thread_id
            try:
                thread_state = selected_item.get(
                    "_thread_state"
                ) or client.get_thread_state(active_thread_id)
                store_workflow_snapshot(
                    selected_case_id, active_thread_id, thread_state
                )
            except ApiClientError:
                thread_state = None
        else:
            st.session_state[STATE_SELECTED_THREAD_ID] = None

        if thread_state is not None:
            t_sum = thread_state.get("state_summary") or {}
            t_meta = thread_state.get("thread") or {}
            if case_summary.get("ai_recommendation") in {None, "NOT_EVALUATED"}:
                case_summary["ai_recommendation"] = t_sum.get(
                    "recommendation"
                ) or selected_item.get("ai_recommendation")
            if t_meta.get("human_review_status"):
                case_summary["human_review_status"] = t_meta["human_review_status"]
            if t_sum.get("review_history"):
                if not case_summary.get("application_review_history"):
                    case_summary["application_review_history"] = list(
                        t_sum["review_history"]
                    )
                if not case_summary.get("latest_review"):
                    case_summary["latest_review"] = t_sum["review_history"][-1]
    else:
        case_summary = get_case_review_summary(selected_case_id, run_id=run_id)
        selected_case_record = get_applicant_record(selected_case_id) or {}

    render_case_context_bar(
        selected_case_id,
        str(selected_case_record.get("name", selected_item["applicant_name"])),
        ai_recommendation=case_summary.get("ai_recommendation"),
        human_review_status=case_summary.get("human_review_status"),
        source=str(selected_case_record.get("source", "synthetic")),
    )
    render_human_vs_ai_summary_panel(case_summary)

    if api_mode and thread_state is not None:
        t_meta = thread_state.get("thread") or {}
        t_sum = thread_state.get("state_summary") or {}
        with st.container(border=True):
            wf_c1, wf_c2 = st.columns([3.0, 1.1], vertical_alignment="center")
            with wf_c1:
                parent_note = (
                    f" · Linked Correction to Thread `{t_sum['parent_thread_id']}`"
                    if t_sum.get("parent_thread_id")
                    else ""
                )
                st.markdown(
                    f"**LangGraph Workflow Coordination** · Thread `{active_thread_id}` · "
                    f"Workflow Status `{t_meta.get('workflow_status')}` · "
                    f"Human Review `{t_meta.get('human_review_status')}` · "
                    f"Execution Authorized: `{'Yes' if thread_state.get('final_loan_execution_authorized') else 'No (Human Decision Only)'}`"
                    f"{parent_note}"
                )
            with wf_c2:
                if st.button(
                    "Refresh State",
                    key=f"rq_refresh_state_{active_thread_id}",
                    width="stretch",
                ):
                    st.rerun()
            if (
                str(t_meta.get("human_review_status") or "").upper()
                == ReviewStatus.ADDITIONAL_INFO_REQUESTED.value
            ):
                req_text = t_sum.get("additional_info_request") or (
                    case_summary.get("latest_review") or {}
                ).get("additional_info_request")
                render_alert_box(
                    "Additional Information Required (Escalated)",
                    str(
                        req_text
                        or "Review escalated: additional information must be supplied and recorded before finalizing."
                    ),
                    variant="warning",
                )
            elif (
                str(t_meta.get("human_review_status") or "").upper()
                == ReviewStatus.INVESTIGATION_REQUIRED.value
            ):
                inv_text = t_sum.get("investigation_instructions") or (
                    case_summary.get("latest_review") or {}
                ).get("investigation_instructions")
                render_alert_box(
                    "Investigation Requested (Not Proof of Fraud)",
                    str(
                        inv_text
                        or "Case returned for further investigation while paused at human review."
                    ),
                    variant="warning",
                )
            if int(t_sum.get("unincorporated_supplementary_count") or 0) > 0:
                uninc_rq = int(t_sum.get("unincorporated_supplementary_count") or 0)
                render_alert_box(
                    "Unincorporated Supplementary Documents Pending",
                    f"{uninc_rq} uploaded supplementary file(s) have not been reprocessed yet. "
                    "Reprocess before making a final human approval decision.",
                    variant="warning",
                )
                can_reproc_rq = auth_user is None or (
                    check_permission(auth_user.role, Permission.UNDERWRITING_INITIATE)
                    or check_permission(
                        auth_user.role, Permission.REVIEW_SUBMIT_DECISION
                    )
                )
                if (
                    can_reproc_rq
                    and active_thread_id
                    and st.button(
                        "Reprocess Supplementary Documents",
                        key=f"rq_reprocess_case_{active_thread_id}",
                    )
                ):
                    try:
                        with st.spinner("Reprocessing supplementary evidence..."):
                            re_out = client.reprocess_thread(
                                active_thread_id,
                                return_to_pending=False,
                                reason="Triggered from Human Review Workbench",
                            )
                        store_workflow_snapshot(
                            selected_case_id, active_thread_id, re_out
                        )
                        st.success(
                            f"Reprocessed supplementary evidence cleanly (Run: {re_out.get('run_id')})."
                        )
                        st.rerun()
                    except ApiClientError as rep_exc:
                        _handle_api_review_error(rep_exc, run_id)
            if (
                str(t_sum.get("document_verification_status") or "").upper()
                == "CONSISTENT"
            ):
                render_alert_box(
                    "Verification Semantics Notice (CONSISTENT != HUMAN_VERIFIED)",
                    "CONSISTENT reflects agreement across available sources only — independent or authorized human verification has not been completed.",
                    variant="info",
                )
            resolved_list_rq = list(t_sum.get("resolved_conflicts") or [])
            if resolved_list_rq:
                summary_bits = [
                    f"{rc.get('field_id')}: {rc.get('superseded_filename')} -> {rc.get('corrective_filename')} (by {rc.get('reviewer_username')})"
                    for rc in resolved_list_rq[:4]
                ]
                render_alert_box(
                    f"Reconciled Historical Conflicts ({len(resolved_list_rq)})",
                    "; ".join(summary_bits),
                    variant="info",
                )
            can_resolve_conflict = (
                auth_user is not None
                and check_permission(auth_user.role, Permission.REVIEW_SUBMIT_DECISION)
                and str(t_sum.get("human_review_status") or "").upper()
                not in ("APPROVED", "REJECTED")
                and str(t_sum.get("workflow_status") or "").upper()
                not in ("APPROVED", "REJECTED", "HUMAN_REVIEWED", "CORRECTED")
            )
            docs_in_pkg = list(
                (t_sum.get("document_package") or {}).get("documents_found") or []
            )
            processed_names = [
                str(d.get("filename"))
                for d in docs_in_pkg
                if d.get("filename")
                and str(d.get("processing_status") or "").upper() == "PROCESSED"
            ]
            all_doc_names = [
                str(d.get("filename")) for d in docs_in_pkg if d.get("filename")
            ]
            if (
                can_resolve_conflict
                and active_thread_id
                and str(t_sum.get("document_verification_status") or "").upper()
                == "CONFLICT"
                and len(all_doc_names) >= 2
                and processed_names
            ):
                conflict_fields_opts = sorted(
                    {
                        *(
                            list(
                                (
                                    (t_sum.get("document_package") or {}).get(
                                        "field_conflicts"
                                    )
                                    or {}
                                ).keys()
                            )
                        ),
                        "applicant_name",
                        "monthly_income",
                        "bank_balance",
                        "existing_emi",
                        "employer_name",
                    }
                )
                with st.expander(
                    "Reconcile Historical Document Conflict (Underwriter / Supervisor)",
                    expanded=False,
                ):
                    st.caption(
                        "Preserves original uploaded bytes and SHA-256 while marking superseded historical evidence with an append-only audit trail."
                    )
                    rc_c1, rc_c2, rc_c3 = st.columns(3)
                    with rc_c1:
                        sup_choice = st.selectbox(
                            "Superseded Historical Document",
                            options=all_doc_names,
                            key=f"rq_recon_sup_{active_thread_id}",
                        )
                    with rc_c2:
                        corr_opts = [n for n in processed_names if n != sup_choice]
                        corr_choice = st.selectbox(
                            "Corrective Processed Document",
                            options=corr_opts or processed_names,
                            key=f"rq_recon_corr_{active_thread_id}",
                        )
                    with rc_c3:
                        fld_choice = st.selectbox(
                            "Conflicting Field",
                            options=conflict_fields_opts,
                            key=f"rq_recon_fld_{active_thread_id}",
                        )
                    rc_reason = st.text_input(
                        "Reconciliation Rationale *",
                        key=f"rq_recon_reason_{active_thread_id}",
                        placeholder="Verified corrective payslip matching KYC government ID",
                    )
                    rc_confirm = st.checkbox(
                        "Confirm auditable conflict supersession (original file retained cleanly)",
                        key=f"rq_recon_confirm_{active_thread_id}",
                    )
                    if st.button(
                        "Resolve Historical Conflict",
                        key=f"rq_recon_submit_{active_thread_id}",
                    ):
                        if not rc_confirm:
                            st.warning("Please check confirmation before resolving.")
                        elif len((rc_reason or "").strip()) < 5:
                            st.warning(
                                "Please provide a reconciliation rationale (min 5 chars)."
                            )
                        elif sup_choice == corr_choice:
                            st.warning(
                                "Superseded and corrective documents must differ."
                            )
                        else:
                            try:
                                recon_out = client.resolve_document_conflict(
                                    active_thread_id,
                                    superseded_filename=sup_choice,
                                    corrective_filename=corr_choice,
                                    field_ids=[fld_choice],
                                    reason=rc_reason.strip(),
                                    confirmed=True,
                                )
                                store_workflow_snapshot(
                                    selected_case_id, active_thread_id, recon_out
                                )
                                st.success(
                                    f"Conflict reconciled cleanly in run {recon_out.get('run_id')}."
                                )
                                st.rerun()
                            except ApiClientError as rc_exc:
                                _handle_api_review_error(rc_exc, run_id)
            if thread_state.get("legacy_sync_recoverable"):
                render_alert_box(
                    "Pending Legacy Audit Sync",
                    f"Sync status is `{thread_state.get('legacy_sync_status')}`. Recover sync cleanly below before finalizing external reports.",
                    variant="warning",
                )
                if st.button(
                    "Recover Pending Workflow Sync",
                    key=f"rq_recover_case_{active_thread_id}",
                ):
                    try:
                        rec = client.recover_thread(active_thread_id or "")
                        store_workflow_snapshot(selected_case_id, rec["thread_id"], rec)
                        st.success(f"Sync recovered ({rec.get('legacy_sync_status')}).")
                        st.rerun()
                    except ApiClientError as exc:
                        _handle_api_review_error(exc, run_id)

    cur_rev_status = case_summary["human_review_status"]
    if api_mode and thread_state is not None:
        live_rev_status = (thread_state.get("thread") or {}).get("human_review_status")
        if live_rev_status:
            cur_rev_status = str(live_rev_status)

    if cur_rev_status == ReviewStatus.PENDING.value:
        with st.expander(
            "Claim Case Into Active Review (Pending -> In Review)", expanded=False
        ):
            if auth_user is not None:
                st.caption(
                    f"Authenticated Reviewer: `{auth_user.username}` (`{auth_user.role.value}`)"
                )
                claim_rev = f"{auth_user.username} ({auth_user.user_id})"
            else:
                claim_rev = st.text_input(
                    "Reviewer Identifier *",
                    value="underwriter_01",
                    key=f"rq_claim_reviewer_{run_id}",
                )
            if st.button("Mark Case In Review", key=f"rq_btn_claim_{run_id}"):
                if api_mode:
                    try:
                        api_claim_resp = client.submit_review(
                            {
                                "source_run_id": run_id,
                                "application_id": selected_case_id,
                                "action": HumanReviewAction.START_REVIEW.value,
                                "expected_previous_status": cur_rev_status,
                                "decision_reason": "Case claimed by underwriter for detailed review.",
                                "confirmed": True,
                            }
                        )
                        st.session_state[STATE_LAST_REVIEW_RECEIPT] = (
                            _build_api_review_receipt(api_claim_resp)
                        )
                        st.rerun()
                    except ApiClientError as exc:
                        _handle_api_review_error(exc, run_id)
                else:
                    claim_payload: Dict[str, Any] = {
                        "source_run_id": run_id,
                        "application_id": selected_case_id,
                        "action": HumanReviewAction.START_REVIEW.value,
                        "reviewer_id": claim_rev,
                        "expected_previous_status": cur_rev_status,
                        "decision_reason": "Case claimed by underwriter for detailed review.",
                        "confirmed": True,
                    }
                    if auth_user is not None:
                        claim_payload["reviewer_user_id"] = auth_user.user_id
                        claim_payload["reviewer_username"] = auth_user.username
                        claim_payload["reviewer_role"] = auth_user.role.value
                    res_claim = submit_human_review_safe(claim_payload)
                    if res_claim["saved"]:
                        st.session_state[STATE_LAST_REVIEW_RECEIPT] = res_claim["event"]
                        st.rerun()
                    else:
                        st.error(res_claim["error"])

    _render_case_inspection_tabs(
        selected_case_id,
        run_row,
        case_summary,
        applicant_record=selected_case_record if api_mode else None,
        api_client=client if api_mode else None,
    )

    if cur_rev_status in {
        ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
        ReviewStatus.INVESTIGATION_REQUIRED.value,
    }:
        _render_additional_info_followup_box(
            selected_case_id,
            run_id,
            case_summary,
            api_client=client,
            applicant_record=selected_case_record if api_mode else None,
        )

    uninc_for_form = (
        int(
            ((thread_state or {}).get("state_summary") or {}).get(
                "unincorporated_supplementary_count"
            )
            or 0
        )
        if api_mode and thread_state is not None
        else 0
    )
    _render_human_decision_form(
        selected_case_id,
        run_id,
        case_summary,
        api_client=client,
        run_row=run_row,
        applicant_record=selected_case_record if api_mode else None,
        current_review_status=cur_rev_status,
        unincorporated_supplementary_count=uninc_for_form,
    )


def _render_case_inspection_tabs(
    application_id: str,
    run_row: Dict[str, Any],
    case_summary: Dict[str, Any],
    *,
    applicant_record: Optional[Dict[str, Any]] = None,
    api_client: Optional[Any] = None,
) -> None:
    """Render Applicant Summary, AI Findings, Evidence, and Previous Review Activity tabs."""
    snap = run_row.get("details_snapshot") or {}
    app_rec = (
        applicant_record
        if applicant_record is not None
        else (get_applicant_record(application_id) or {})
    )
    elig = snap.get("eligibility") or {}
    risk = snap.get("risk") or {}
    anom = snap.get("anomaly") or {}
    doc_pkg = snap.get("document_package") or {}

    t_app, t_ai, t_ev, t_hist = st.tabs(
        [
            "Applicant Summary",
            "AI Findings & Conflicts",
            "Supporting Evidence",
            "Previous Review Activity",
        ]
    )

    with t_app:
        dti = elig.get("dti_ratio")
        dti_disp = (
            f"{dti:.1f}%"
            if dti is not None
            else (
                f"{app_rec['dti_ratio']:.1f}%"
                if app_rec.get("dti_ratio") is not None
                else "Unavailable"
            )
        )
        render_kv_grid(
            [
                ("Applicant Reference", application_id),
                ("Applicant Name", str(app_rec.get("name", "N/A"))),
                ("Age", f"{app_rec.get('age', 'N/A')} yrs"),
                ("Employment Type", str(app_rec.get("employment_type", "N/A"))),
                ("Monthly Income", format_inr(app_rec.get("monthly_income"))),
                ("Existing Monthly EMI", format_inr(app_rec.get("existing_emi"))),
                ("Calculated DTI", dti_disp),
                ("Credit Score", str(app_rec.get("credit_score", "N/A"))),
                ("Requested Loan", format_inr(app_rec.get("loan_amount"))),
                ("Loan Tenure", f"{app_rec.get('loan_tenure', 'N/A')} months"),
                ("Bank Balance", format_inr(app_rec.get("bank_balance"))),
                ("Employment Tenure", f"{app_rec.get('employment_years', 'N/A')} yrs"),
            ],
            columns=4,
        )

    with t_ai:
        render_alert_box(
            f"AI Recommendation ({run_row['recommendation']})",
            str(run_row.get("summary_narrative", "N/A")),
            variant="info",
        )
        render_kv_grid(
            [
                (
                    "Evidence agreement",
                    f"{float(run_row.get('decision_confidence', 0.0)):.1f}%",
                ),
                (
                    "Eligibility Status",
                    str(run_row.get("eligibility_status", "UNAVAILABLE")),
                ),
                (
                    "Risk Assessment",
                    f"{run_row.get('risk_category', 'UNAVAILABLE')} ({format_risk_score_display(run_row.get('risk_score'))})",
                ),
                (
                    "Fraud / Anomaly",
                    format_fraud_status_display(
                        snap.get("fraud_status") or run_row.get("anomaly_severity")
                    ),
                ),
            ],
            columns=4,
        )

        if doc_pkg.get("documents_missing"):
            st.warning(f"Missing Documents: {', '.join(doc_pkg['documents_missing'])}")
        if doc_pkg.get("invalid_fields"):
            st.error(
                f"Invalid Extracted Fields: {format_structured_conflicts(doc_pkg['invalid_fields'])}"
            )
        if doc_pkg.get("field_conflicts"):
            st.error(
                f"Cross-Document Conflicts: {format_structured_conflicts(doc_pkg['field_conflicts'])}"
            )

        render_conflicts_panel(run_row.get("consistency_conflicts") or [])

        if run_row.get("review_reasons"):
            with st.expander(
                f"Manual Review Triggers ({len(run_row['review_reasons'])})",
                expanded=True,
            ):
                for rr in run_row["review_reasons"]:
                    st.warning(rr)

        render_factor_cards(
            positive_factors=run_row.get("positive_factors") or [],
            negative_factors=run_row.get("negative_factors") or [],
            blocking_factors=run_row.get("blocking_factors") or [],
        )

        exec_details = snap.get("agent_execution_details") or {}
        if exec_details:
            with st.expander("Technical Agent Execution Telemetry", expanded=False):
                render_banking_table(
                    headers=["Agent", "Status", "Output", "Latency (ms)", "Error"],
                    rows=[
                        [
                            k,
                            str(v.get("status", "")),
                            "Available" if v.get("output_available") else "Missing",
                            str(v.get("duration_ms", "—")),
                            str(v.get("error") or "None"),
                        ]
                        for k, v in sorted(exec_details.items())
                    ],
                    pill_columns={1},
                )

    with t_ev:
        if elig.get("rule_results"):
            st.markdown("**Eligibility Policy Rule Provenance**")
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

        if risk:
            st.markdown("**Credit Risk Drivers**")
            c_r1, c_r2 = st.columns(2)
            c_r1.write(
                "**Protective:** "
                + (", ".join(risk.get("protective_factors", [])) or "None")
            )
            c_r2.write(
                "**Adverse Risk:** "
                + (", ".join(risk.get("risk_factors", [])) or "None")
            )

        render_fraud_assessment_panel(
            anom,
            show_kv_grid=False,
            show_clean_banner=True,
            table_heading="Cross-Document Anomaly Flags (Privacy-Masked)",
        )

        docs = doc_pkg.get("documents_found") or []
        if api_client is not None:
            try:
                rq_inv = api_client.list_documents(application_id)
            except ApiClientError:
                rq_inv = []
            if rq_inv:
                st.markdown(
                    "**Document Dossier Provenance (Original & Supplementary)**"
                )
                render_banking_table(
                    headers=["Filename", "Origin", "Type", "Status", "Incorporation"],
                    rows=[
                        [
                            str(d.get("filename") or ""),
                            str(d.get("origin_type") or "ORIGINAL").upper(),
                            str(d.get("document_type") or "UNCLASSIFIED"),
                            str(d.get("processing_status") or "UNKNOWN").upper(),
                            (
                                f"Incorporated ({d.get('incorporated_in_run_id')})"
                                if d.get("is_incorporated")
                                else "Pending Reprocessing"
                            ),
                        ]
                        for d in rq_inv
                    ],
                    pill_columns={1, 3},
                )
        if docs:
            st.markdown("**Extracted Document Evidence (Masked)**")
            ev_rows: List[List[str]] = []
            for d in docs:
                for fn, ef in (d.get("extracted_fields") or {}).items():
                    ev_rows.append(
                        [
                            str(d.get("filename", "")),
                            str(d.get("origin_type") or "ORIGINAL").upper(),
                            str(d.get("document_type", "")),
                            str(fn),
                            mask_extracted_value(
                                fn, ef.get("value"), ef.get("masked_value")
                            ),
                            str(ef.get("validation_status", "")),
                            str(ef.get("page_number", 1)),
                        ]
                    )
            if ev_rows:
                render_banking_table(
                    headers=[
                        "Document",
                        "Origin",
                        "Category",
                        "Field",
                        "Value (Masked)",
                        "Validation",
                        "Page",
                    ],
                    rows=ev_rows,
                    pill_columns={1, 5},
                )
        else:
            st.caption("No processed document artifacts recorded for this run.")

    with t_hist:
        history = case_summary.get("application_review_history") or []
        render_banking_table(
            headers=[
                "Review ID",
                "Timestamp (UTC)",
                "AI Rec",
                "Transition",
                "Human Decision",
                "Reviewer",
                "Reason",
            ],
            rows=[
                [
                    ev["review_id"],
                    _format_utc_short(ev["review_timestamp"]),
                    format_compact_status(ev["original_ai_recommendation"]),
                    f"{format_compact_status(ev['previous_review_status'])} -> {format_compact_status(ev['new_review_status'])}",
                    (
                        format_compact_status(ev["human_decision"])
                        if ev.get("human_decision")
                        else "Pending"
                    ),
                    str(ev["reviewer_id"]),
                    str(ev["decision_reason"]),
                ]
                for ev in history
            ],
            pill_columns={2, 4},
            empty_message="No previous human review events recorded for this case.",
        )


def _render_additional_info_followup_box(
    application_id: str,
    source_run_id: str,
    case_summary: Dict[str, Any],
    *,
    api_client: Optional[Any] = None,
    applicant_record: Optional[Dict[str, Any]] = None,
) -> None:
    """Allow returning an ADDITIONAL_INFO_REQUESTED / INVESTIGATION_REQUIRED case to PENDING."""
    latest = case_summary.get("latest_review") or {}
    cur_status = case_summary["human_review_status"]

    with st.container(border=True):
        render_section_heading("Follow-Up / Return Case to Pending Queue")

        if latest.get("additional_info_request"):
            st.warning(
                f"**Additional Information Requested:** {latest['additional_info_request']}"
            )
        if latest.get("investigation_instructions"):
            st.warning(
                f"**Investigation Instructions:** {latest['investigation_instructions']}"
            )

        if api_client is not None:
            try:
                supp_docs = [
                    d
                    for d in api_client.list_documents(application_id)
                    if str(d.get("origin_type") or "").upper() == "SUPPLEMENTARY"
                ]
                if supp_docs:
                    pending_supp = [
                        d for d in supp_docs if not d.get("is_incorporated")
                    ]
                    if pending_supp:
                        st.warning(
                            f"**{len(pending_supp)} Supplementary Document(s) Pending Incorporation:** "
                            "Returning this case to PENDING will automatically OCR/extract them and re-evaluate affected stages."
                        )
                    else:
                        st.info(
                            f"**{len(supp_docs)} Supplementary Document(s) Reprocessed:** "
                            "Uploaded follow-up evidence has already been extracted and incorporated into this thread."
                        )
            except ApiClientError:
                pass

        st.caption(
            "Returning this case to PENDING transitions the case back for final human review (and incorporates any pending supplementary documents)."
        )

        auth_user = get_authenticated_ui_user()
        f1, f2 = st.columns([1, 2])
        if auth_user is not None:
            f1.text_input(
                "Authenticated Handler",
                value=f"{auth_user.username} ({auth_user.role.value})",
                disabled=True,
                key=f"rq_auth_return_handler_{source_run_id}",
            )
            ret_rev_id = f"{auth_user.username} ({auth_user.user_id})"
        else:
            ret_rev_id = f1.text_input(
                "Attribution Reviewer / Handler ID *",
                value=latest.get("reviewer_id") or "underwriter_01",
                key=f"rq_return_handler_{source_run_id}",
            )
        ret_notes = f2.text_input(
            "Additional Info Received / Follow-Up Notes *",
            value="",
            key=f"rq_return_notes_{source_run_id}",
            placeholder="e.g., Applicant submitted updated 3-month bank statement; ready for re-review.",
        )
        b1, b2 = st.columns(2)
        with b1:
            if st.button(
                "Record Follow-Up & Return to Pending Queue",
                key=f"rq_btn_return_pending_{source_run_id}",
                width="stretch",
            ):
                if api_client is not None:
                    try:
                        api_ret = api_client.submit_review(
                            {
                                "source_run_id": source_run_id,
                                "application_id": application_id,
                                "action": HumanReviewAction.RETURN_TO_PENDING.value,
                                "expected_previous_status": cur_status,
                                "decision_reason": (
                                    f"Returned from {cur_status} to PENDING queue after follow-up."
                                ),
                                "additional_info_response": ret_notes.strip() or None,
                                "confirmed": True,
                            }
                        )
                        st.session_state[STATE_LAST_REVIEW_RECEIPT] = (
                            _build_api_review_receipt(api_ret)
                        )
                        st.rerun()
                    except ApiClientError as exc:
                        _handle_api_review_error(exc, source_run_id)
                else:
                    res = record_additional_info_return(
                        source_run_id=source_run_id,
                        application_id=application_id,
                        reviewer_id=ret_rev_id,
                        info_response=ret_notes,
                        reason=f"Returned from {cur_status} to PENDING queue after follow-up.",
                        reviewer_user_id=auth_user.user_id if auth_user else None,
                        reviewer_username=auth_user.username if auth_user else None,
                        reviewer_role=auth_user.role.value if auth_user else None,
                    )
                    if res["saved"]:
                        st.session_state[STATE_LAST_REVIEW_RECEIPT] = res["event"]
                        st.rerun()
                    else:
                        st.error(res["error"])
        with b2:
            if st.button(
                "Open New Application / Upload Docs",
                key=f"rq_btn_upload_followup_{source_run_id}",
                width="stretch",
            ):
                rec = (
                    applicant_record
                    if isinstance(applicant_record, dict) and applicant_record
                    else (
                        None
                        if api_client is not None
                        else get_applicant_record(application_id)
                    )
                )
                if not rec and api_client is not None:
                    try:
                        rec = api_client.get_applicant(application_id)
                    except ApiClientError:
                        rec = None
                queue_existing_applicant_for_intake(
                    rec or {"applicant_id": application_id}
                )
                navigate_to("New Application", applicant_id=application_id)
                st.rerun()


def _render_human_decision_form(
    application_id: str,
    source_run_id: str,
    case_summary: Dict[str, Any],
    *,
    api_client: Optional[Any] = None,
    run_row: Optional[Dict[str, Any]] = None,
    applicant_record: Optional[Dict[str, Any]] = None,
    current_review_status: Optional[str] = None,
    unincorporated_supplementary_count: int = 0,
) -> None:
    """Render validated Human Underwriter Decision Submission form with Maker-Checker guards."""
    cur_status = current_review_status or case_summary["human_review_status"]
    latest_rev = case_summary.get("latest_review")
    is_terminal = cur_status in {
        ReviewStatus.APPROVED.value,
        ReviewStatus.REJECTED.value,
    }

    with st.container(border=True):
        render_section_heading(
            "Record Human Decision",
            "Consequential underwriting actions require explicit confirmation and preserve AI records intact",
        )

        auth_user = get_authenticated_ui_user()
        if auth_user is not None:
            if api_client is not None:
                run_mc = run_row or {}
                app_mc = applicant_record or {}
            else:
                from app.database.applications import get_submitted_application
                from app.database.audit import get_audit_run_by_id

                run_mc = get_audit_run_by_id(source_run_id) or {}
                app_mc = get_submitted_application(application_id) or {}
            run_snap_mc = run_mc.get("details_snapshot") or {}
            run_init_id = run_mc.get("initiated_by_user_id") or run_snap_mc.get(
                "initiated_by_user_id"
            )
            if (run_init_id == auth_user.user_id) or (
                app_mc.get("submitted_by_user_id") == auth_user.user_id
            ):
                render_alert_box(
                    "Maker-Checker Notice",
                    "This application or evaluation run was initiated by your signed-in account. Another authorized underwriter or supervisor must record the decision.",
                    variant="warning",
                )

        if is_terminal and latest_rev:
            render_alert_box(
                "Decision Already Recorded",
                f"Recorded '{latest_rev.get('human_decision')}' ({cur_status}) by {latest_rev.get('reviewer_id')}. Supervisors may record an explicit linked correction event below.",
                variant="warning",
            )

        is_correction = False
        correction_explanation: Optional[str] = None
        can_correct = auth_user is None or auth_user.role in {
            Role.SUPERVISOR,
            Role.ADMINISTRATOR,
        }
        if is_terminal:
            if can_correct:
                is_correction = st.checkbox(
                    "Submit as a linked decision correction (Supervisor only; preserves prior audit event)",
                    value=False,
                    key=f"rq_is_correction_{source_run_id}",
                )
                if is_correction:
                    correction_explanation = st.text_input(
                        "Correction Explanation *",
                        value="",
                        max_chars=500,
                        key=f"rq_corr_expl_{source_run_id}",
                        placeholder="Explain why the prior human decision is being corrected...",
                    )
            else:
                st.caption(
                    "Supervisor or Administrator privileges are required to record a linked post-decision correction."
                )

        permitted_action_labels: List[str] = []
        if auth_user is not None:
            for lbl, act in _ACTION_UI_LABELS.items():
                if act in {HumanReviewAction.APPROVE, HumanReviewAction.REJECT}:
                    if check_permission(
                        auth_user.role, Permission.REVIEW_SUBMIT_DECISION
                    ):
                        permitted_action_labels.append(lbl)
                elif act == HumanReviewAction.REQUEST_ADDITIONAL_INFO:
                    if check_permission(auth_user.role, Permission.REVIEW_REQUEST_INFO):
                        permitted_action_labels.append(lbl)
                elif act == HumanReviewAction.RETURN_FOR_INVESTIGATION:
                    if check_permission(
                        auth_user.role, Permission.REVIEW_RETURN_INVESTIGATION
                    ):
                        permitted_action_labels.append(lbl)
        if not permitted_action_labels:
            permitted_action_labels = list(_ACTION_UI_LABELS.keys())

        c1, c2 = st.columns(2)
        action_label = c1.selectbox(
            "Human Underwriter Action *",
            options=permitted_action_labels,
            key=f"rq_action_{source_run_id}",
        )
        selected_action = _ACTION_UI_LABELS[action_label]
        if auth_user is not None:
            c2.text_input(
                "Authenticated Reviewer",
                value=f"{auth_user.username} ({auth_user.role.value})",
                disabled=True,
                key=f"rq_auth_reviewer_{source_run_id}",
            )
            reviewer_id = f"{auth_user.username} ({auth_user.user_id})"
        else:
            reviewer_id = c2.text_input(
                "Reviewer Identifier (Attribution Only) *",
                value="",
                max_chars=64,
                key=f"rq_reviewer_id_{source_run_id}",
                placeholder="e.g., UW_SHARMA_01",
            )

        decision_reason = st.text_input(
            "Mandatory Decision Reason *",
            value="",
            max_chars=500,
            key=f"rq_reason_{source_run_id}",
            placeholder="Concise policy or risk justification for the recorded human action...",
        )

        add_info_req: Optional[str] = None
        if selected_action == HumanReviewAction.REQUEST_ADDITIONAL_INFO:
            add_info_req = st.text_area(
                "Required Additional Information Details *",
                value="",
                max_chars=1000,
                key=f"rq_add_info_req_{source_run_id}",
                placeholder="Specify exact documents or clarifications required from the applicant...",
            )

        inv_instr: Optional[str] = None
        if selected_action == HumanReviewAction.RETURN_FOR_INVESTIGATION:
            inv_instr = st.text_area(
                "Investigation Instructions *",
                value="",
                max_chars=1000,
                key=f"rq_inv_instr_{source_run_id}",
                placeholder="Specify anomalies, employer verification, or discrepancies to investigate...",
            )

        verified_fields_sel: List[str] = []
        if selected_action == HumanReviewAction.APPROVE:
            if unincorporated_supplementary_count > 0:
                render_alert_box(
                    "Supplementary Documents Not Yet Reprocessed",
                    f"{unincorporated_supplementary_count} uploaded supplementary document(s) remain unincorporated. Reprocess them above before approving so your verification covers the latest evidence.",
                    variant="warning",
                )
            verified_fields_sel = st.multiselect(
                "Explicitly Human-Verified Fields (required to promote CONSISTENT -> HUMAN_VERIFIED)",
                options=list(VERIFIABLE_FIELD_IDS),
                default=[],
                key=f"rq_verified_fields_{source_run_id}",
                help=(
                    "Select only fields you have independently verified against primary evidence. "
                    "Leave unchecked unless independent human verification was completed."
                ),
            )

        comments = st.text_area(
            "Optional Reviewer Comments (Max 2,000 characters; sensitive digits auto-masked)",
            value="",
            max_chars=2000,
            key=f"rq_comments_{source_run_id}",
        )

        confirmed = st.checkbox(
            f"I confirm recording '{action_label}' for {application_id} (Run {source_run_id}). "
            "This appends an immutable audit event and leaves the AI recommendation intact.",
            value=False,
            key=f"rq_confirm_{source_run_id}",
        )

        if st.button(
            "Submit Human Underwriter Decision",
            type="primary",
            key=f"rq_btn_submit_{source_run_id}",
            width="stretch",
        ):
            if api_client is not None:
                if not confirmed:
                    st.error(
                        "Please confirm recording this human underwriting action before submitting."
                    )
                    return
                if not decision_reason or len(decision_reason.strip()) < 5:
                    st.error("Mandatory decision reason must be at least 5 characters.")
                    return
                api_payload: Dict[str, Any] = {
                    "source_run_id": source_run_id,
                    "application_id": application_id,
                    "action": selected_action.value,
                    "expected_previous_status": cur_status,
                    "decision_reason": decision_reason.strip(),
                    "comments": comments.strip() or None,
                    "additional_info_request": (
                        add_info_req.strip()
                        if add_info_req and add_info_req.strip()
                        else None
                    ),
                    "investigation_instructions": (
                        inv_instr.strip() if inv_instr and inv_instr.strip() else None
                    ),
                    "is_correction": is_correction,
                    "parent_review_id": (
                        latest_rev["review_id"]
                        if (is_correction and latest_rev)
                        else None
                    ),
                    "correction_explanation": (
                        correction_explanation.strip()
                        if correction_explanation and correction_explanation.strip()
                        else None
                    ),
                    "verified_fields": (
                        verified_fields_sel
                        if selected_action == HumanReviewAction.APPROVE
                        else None
                    ),
                    "confirmed": confirmed,
                }
                try:
                    api_res = api_client.submit_review(api_payload)
                except ApiClientError as exc:
                    _handle_api_review_error(exc, source_run_id)
                    return
                st.session_state[STATE_LAST_REVIEW_RECEIPT] = _build_api_review_receipt(
                    api_res
                )
                st.session_state["_ui_pending_clear_review_form"] = source_run_id
                st.rerun()

            if auth_user is not None:
                from app.database.applications import get_submitted_application
                from app.database.audit import get_audit_run_by_id

                if not check_permission(
                    auth_user.role, Permission.REVIEW_SUBMIT_DECISION
                ):
                    st.error(
                        f"Role '{auth_user.role.value}' is not authorized to submit review decisions."
                    )
                    return
                if is_correction:
                    try:
                        enforce_correction_requires_supervisor(auth_user.role)
                    except MakerCheckerError as exc:
                        st.error(str(exc))
                        return
                run_row_mc = get_audit_run_by_id(source_run_id)
                if run_row_mc:
                    try:
                        enforce_not_self_review(
                            auth_user.user_id,
                            run_row_mc.get("initiated_by_user_id"),
                            operation="review their own underwriting submission",
                        )
                    except MakerCheckerError as exc:
                        st.error(str(exc))
                        return
                app_row_mc = get_submitted_application(application_id)
                if app_row_mc:
                    try:
                        enforce_not_self_review(
                            auth_user.user_id,
                            app_row_mc.get("submitted_by_user_id"),
                            operation="approve or review their own submitted application",
                        )
                    except MakerCheckerError as exc:
                        st.error(str(exc))
                        return

            payload: Dict[str, Any] = {
                "source_run_id": source_run_id,
                "application_id": application_id,
                "action": selected_action.value,
                "reviewer_id": reviewer_id,
                "reviewer_user_id": auth_user.user_id if auth_user else None,
                "reviewer_username": auth_user.username if auth_user else None,
                "reviewer_role": auth_user.role.value if auth_user else None,
                "expected_previous_status": cur_status,
                "decision_reason": decision_reason,
                "comments": comments,
                "additional_info_request": add_info_req,
                "investigation_instructions": inv_instr,
                "is_correction": is_correction,
                "parent_review_id": (
                    latest_rev["review_id"] if (is_correction and latest_rev) else None
                ),
                "correction_explanation": correction_explanation,
                "verified_fields": (
                    verified_fields_sel
                    if selected_action == HumanReviewAction.APPROVE
                    else None
                ),
                "confirmed": confirmed,
            }
            result = submit_human_review_safe(payload)
            if result["saved"]:
                ev = result["event"]
                st.session_state[STATE_LAST_REVIEW_RECEIPT] = ev
                st.session_state["_ui_pending_clear_review_form"] = source_run_id
                st.rerun()
            elif result.get("duplicate_blocked"):
                st.warning(result["error"])
            else:
                st.error(result["error"])
