"""Dashboard (Overview), Applications Registry, Application Workspace & Audit Trail Views."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st

from app.auth.permissions import Permission, check_permission
from app.database.applications import list_submitted_applications
from app.database.audit import (
    get_applicant_run_history,
    get_audit_analytics_summary,
    get_audit_daily_trends,
    get_audit_run_by_id,
    get_audit_runs,
    get_latest_runs_per_application,
)
from app.database.reviews import get_human_review_events, get_review_history_for_run
from app.review.service import (
    compute_review_queue_metrics,
    get_case_review_summary,
    list_review_queue,
    record_additional_info_return,
)
from app.schemas.applicant import Applicant
from app.schemas.review import ReviewStatus
from app.ui.api_client import (
    ApiClientError,
    build_ui_api_client,
    is_api_mode_enabled,
)
from app.ui.components import (
    _esc,
    format_compact_status,
    format_inr,
    format_pipeline_status_display,
    format_risk_score_display,
    get_theme_tokens,
    is_clean_awaiting_verification,
    render_alert_box,
    render_banking_table,
    render_conflicts_panel,
    render_empty_state,
    render_factor_cards,
    render_human_vs_ai_summary_panel,
    render_kpi_row,
    render_kv_grid,
    render_page_header,
    render_pipeline_visual,
    render_recommendation_badge,
    render_section_heading,
    render_status_pill,
)
from app.ui.services import (
    compute_dashboard_metrics,
    format_decision_label,
    get_applicant_record,
    has_physical_document_package,
    load_applicant_catalog,
    mask_extracted_value,
    submit_application_and_underwrite,
)
from app.ui.state import (
    STATE_SELECTED_APP_ID,
    STATE_SELECTED_RUN_ID,
    STATE_SELECTED_THREAD_ID,
    STATE_WORKFLOW_START_IN_PROGRESS,
    can_role_access_page,
    clear_stale_workflow_context,
    clear_workflow_draft_thread_id,
    get_authenticated_ui_user,
    get_or_create_workflow_draft_thread_id,
    navigate_to,
    navigate_to_case_review,
    queue_existing_applicant_for_intake,
    store_live_result,
    store_workflow_snapshot,
)
from app.ui.views_results import (
    _context_from_workflow_state,
    workflow_ctx_to_run_record,
    workflow_execution_summary,
)


def _format_utc_short(ts: Optional[str]) -> str:
    """Format ISO-8601 timestamp compactly as YYYY-MM-DD HH:MM."""
    if not ts:
        return "—"
    return str(ts)[:16].replace("T", " ")


def _index_latest_threads(threads: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Index newest workflow thread summary per application_id without extra API calls."""
    by_app: Dict[str, Dict[str, Any]] = {}
    for thread in threads:
        aid = thread.get("application_id")
        if aid and aid not in by_app:
            by_app[aid] = thread
    return by_app


def _require_api_client() -> Optional[Any]:
    """Return configured UI API client or display explicit API failure alert."""
    client = build_ui_api_client()
    if client is None:
        render_alert_box(
            "Backend API Client Unavailable",
            "API_BASE_URL is enabled, but a valid client session is unavailable.",
            variant="danger",
        )
    return client


def _trigger_api_workflow_start(
    client: Any,
    applicant_id: str,
    *,
    use_existing_documents: bool = False,
) -> Optional[Dict[str, Any]]:
    """Initiate a persistent FastAPI workflow cleanly and handle 409 conflicts safely."""
    if st.session_state.get(STATE_WORKFLOW_START_IN_PROGRESS, False):
        return None
    st.session_state[STATE_WORKFLOW_START_IN_PROGRESS] = True
    try:
        draft_tid = get_or_create_workflow_draft_thread_id(applicant_id)
        exec_resp = client.start_workflow(
            applicant_id,
            thread_id=draft_tid,
            use_existing_documents=use_existing_documents,
        )
        clear_workflow_draft_thread_id(applicant_id)
        store_workflow_snapshot(applicant_id, exec_resp["thread_id"], exec_resp)
        return exec_resp
    except ApiClientError as exc:
        if exc.kind == "conflict":
            try:
                existing = client.list_threads(application_id=applicant_id, limit=5)
                rows = existing.get("threads", [])
                if rows:
                    tid = rows[0]["thread_id"]
                    state_resp = client.get_thread_state(tid)
                    store_workflow_snapshot(applicant_id, tid, state_resp)
                    st.info(
                        f"Active/existing workflow thread `{tid}` was refreshed instead of starting a duplicate ({exc.message})."
                    )
                    return state_resp
            except ApiClientError:
                pass
            st.warning(f"Workflow conflict (409): {exc.message}")
            return None
        render_alert_box("Workflow Start Failed", exc.message, variant="danger")
        return None
    finally:
        st.session_state[STATE_WORKFLOW_START_IN_PROGRESS] = False


def _derive_scoped_run_metrics(runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute fallback KPI counts from role-scoped audit runs cleanly."""
    latest_by_app: Dict[str, Dict[str, Any]] = {}
    for run in runs:
        aid = run.get("application_id")
        if aid and aid not in latest_by_app:
            latest_by_app[aid] = run
    completed_latest = [
        r for r in latest_by_app.values() if r.get("pipeline_status") != "FAILED"
    ]
    failed_latest = [
        r for r in latest_by_app.values() if r.get("pipeline_status") == "FAILED"
    ]
    completed_runs = [r for r in runs if r.get("pipeline_status") != "FAILED"]
    avg_lat = (
        sum(float(r.get("execution_time_ms") or 0.0) for r in runs) / len(runs)
        if runs
        else 0.0
    )
    risk_dist: Dict[str, int] = {}
    for r in completed_latest:
        rc = str(r.get("risk_category", "UNAVAILABLE"))
        risk_dist[rc] = risk_dist.get(rc, 0) + 1
    manual_rate = (
        sum(1 for r in completed_runs if r.get("recommendation") == "MANUAL_REVIEW")
        / len(completed_runs)
        * 100.0
        if completed_runs
        else 0.0
    )
    return {
        "audit_summary": {
            "total_runs": len(runs),
            "unique_applications": len(latest_by_app),
            "completed_runs_count": len(completed_runs),
            "failed_runs_count": sum(
                1 for r in runs if r.get("pipeline_status") == "FAILED"
            ),
            "avg_latency_ms": avg_lat,
            "manual_review_rate": manual_rate,
            "risk_distribution": risk_dist,
        },
        "evaluated_completed_applications": len(completed_latest),
        "failed_latest_applications": len(failed_latest),
        "approved_applications": sum(
            1 for r in completed_latest if r.get("recommendation") == "APPROVE"
        ),
        "latest_by_app": latest_by_app,
    }


def render_dashboard_overview() -> None:
    """Show the officer’s tasks and recent cases before portfolio metrics."""
    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None
    can_create_app = can_role_access_page(active_role, "New Application")

    with st.container(key="overview_header"):
        head_left, head_right = st.columns([3.5, 1.25], vertical_alignment="center")
        with head_left:
            render_page_header(
                "",
                "Overview",
            )
        with head_right:
            if can_create_app:
                if st.button(
                    "New application",
                    type="primary",
                    icon=":material/add:",
                    key="dash_cta_new_application",
                    width="stretch",
                ):
                    navigate_to("New Application")
                    st.rerun()
            elif can_role_access_page(active_role, "Underwriter Review Queue"):
                if st.button(
                    "Open review queue",
                    type="primary",
                    icon=":material/arrow_forward:",
                    key="dash_cta_review_queue",
                    width="stretch",
                ):
                    navigate_to("Underwriter Review Queue")
                    st.rerun()

    api_mode = is_api_mode_enabled()
    threads_by_app: Dict[str, Dict[str, Any]] = {}
    all_threads: List[Dict[str, Any]] = []

    if api_mode:
        client = _require_api_client()
        if client is None:
            return
        try:
            catalog = client.list_applicants(limit=500)
            threads_resp = client.list_threads(limit=500)
            all_threads = threads_resp.get("threads", [])
            threads_by_app = _index_latest_threads(all_threads)
            runs_list = client.list_audit_runs(limit=500, summary=True)
        except ApiClientError as exc:
            render_alert_box("Backend API Error", exc.message, variant="danger")
            return

        can_view_queue = active_role is not None and (
            check_permission(active_role, Permission.REVIEW_VIEW_ASSIGNED)
            or check_permission(active_role, Permission.REVIEW_VIEW_ALL)
        )
        if can_view_queue:
            try:
                q_resp = client.get_review_queue()
                all_queue = q_resp.get("queue", [])
                review_metrics = q_resp.get("metrics") or compute_review_queue_metrics(
                    all_queue
                )
            except ApiClientError as exc:
                render_alert_box(
                    "Review Queue Unavailable", exc.message, variant="warning"
                )
                all_queue = []
                review_metrics = compute_review_queue_metrics([])
        else:
            all_queue = []
            review_metrics = {
                "pending_reviews": sum(
                    1
                    for t in all_threads
                    if t.get("human_review_status") == ReviewStatus.PENDING.value
                ),
                "in_progress": sum(
                    1
                    for t in all_threads
                    if t.get("human_review_status") == ReviewStatus.IN_REVIEW.value
                ),
                "additional_info_requested": sum(
                    1
                    for t in all_threads
                    if t.get("human_review_status")
                    == ReviewStatus.ADDITIONAL_INFO_REQUESTED.value
                ),
                "investigation_required": sum(
                    1
                    for t in all_threads
                    if t.get("human_review_status")
                    == ReviewStatus.INVESTIGATION_REQUIRED.value
                ),
                "approved_by_underwriter": sum(
                    1
                    for t in all_threads
                    if t.get("human_review_status") == ReviewStatus.APPROVED.value
                ),
                "rejected_by_underwriter": sum(
                    1
                    for t in all_threads
                    if t.get("human_review_status") == ReviewStatus.REJECTED.value
                ),
            }

        derived = _derive_scoped_run_metrics(runs_list)
        if active_role is not None and check_permission(
            active_role, Permission.AUDIT_VIEW_ALL
        ):
            try:
                audit_sum = client.get_audit_summary()
            except ApiClientError:
                audit_sum = derived["audit_summary"]
        else:
            audit_sum = derived["audit_summary"]

        metrics = {
            "audit_summary": audit_sum,
            "failed_latest_applications": derived["failed_latest_applications"],
            "evaluated_completed_applications": derived[
                "evaluated_completed_applications"
            ],
            "approved_applications": derived["approved_applications"],
        }
        submitted_apps = [c for c in catalog if c.get("source") == "submitted"]
        latest_by_app = derived["latest_by_app"]
        latest_all = list(latest_by_app.values())
        catalog_map = {
            rec["applicant_id"]: rec for rec in catalog if rec.get("applicant_id")
        }
        queue_by_app = {item["applicant_id"]: item for item in all_queue}
    else:
        metrics = compute_dashboard_metrics()
        audit_sum = metrics["audit_summary"]
        catalog = load_applicant_catalog()
        catalog_map = {
            rec["applicant_id"]: rec for rec in catalog if rec.get("applicant_id")
        }
        submitted_apps = list_submitted_applications(limit=1000)
        latest_all = get_latest_runs_per_application(exclude_failed=False, limit=1000)
        latest_by_app = {r["application_id"]: r for r in latest_all}
        all_queue = list_review_queue(
            applicant_catalog_by_id=catalog_map, include_finalized=True
        )
        queue_by_app = {item["applicant_id"]: item for item in all_queue}
        review_metrics = compute_review_queue_metrics(all_queue)

    tracked_ids = (
        {a["applicant_id"] for a in submitted_apps}
        | {r["application_id"] for r in latest_all}
        | {t["application_id"] for t in all_threads if t.get("application_id")}
    )
    total_tracked = len(tracked_ids)
    pending_human = (
        review_metrics["pending_reviews"]
        + review_metrics["in_progress"]
        + review_metrics["additional_info_requested"]
        + review_metrics["investigation_required"]
    )
    failed_excluded = metrics["failed_latest_applications"]
    human_approved = review_metrics["approved_by_underwriter"]
    ai_approved = metrics["approved_applications"]

    if not tracked_ids:
        render_empty_state(
            "No Underwriting Activity Yet",
            "Start a new application using the guided wizard or run baseline evaluations on synthetic test packages.",
        )
        can_seed = can_role_access_page(active_role, "New Application")
        if can_seed and not api_mode:
            st.write("")
            if st.button(
                "Run Sample Baseline Cohort Evaluations (APP0001–APP0010)",
                key="dash_seed_sample",
                icon=":material/play_arrow:",
            ):
                with st.spinner("Evaluating synthetic baseline cases..."):
                    for i in range(1, 11):
                        aid = f"APP{i:04d}"
                        if api_mode:
                            _trigger_api_workflow_start(
                                client, aid, use_existing_documents=True
                            )
                        else:
                            rec = get_applicant_record(aid)
                            if rec:
                                out = submit_application_and_underwrite(
                                    applicant=Applicant.model_validate(rec),
                                    staged_uploads=[],
                                    use_existing_package_if_empty=has_physical_document_package(
                                        aid
                                    ),
                                    allow_duplicate=True,
                                    submitted_by_user_id=(
                                        auth_user.user_id if auth_user else None
                                    ),
                                    submitted_by_username=(
                                        auth_user.username if auth_user else None
                                    ),
                                    submitted_by_role=(
                                        auth_user.role.value if auth_user else None
                                    ),
                                )
                                store_live_result(aid, out)
                st.rerun()
        return

    # ------------------------------------------------------------------
    # Application Pipeline Stage Distribution (strictly from tracked SQLite data)
    # ------------------------------------------------------------------
    tokens = get_theme_tokens()
    stage_counts = {
        "awaiting_run": 0,
        "incomplete_or_failed": 0,
        "manual_review": 0,
        "ai_approved": 0,
        "human_finalized": 0,
    }
    priority_tasks: List[Dict[str, str]] = []

    for aid in sorted(tracked_ids):
        sub = next((a for a in submitted_apps if a["applicant_id"] == aid), None)
        run = latest_by_app.get(aid)
        thread = threads_by_app.get(aid)
        q_item = queue_by_app.get(aid)
        rec = catalog_map.get(aid) or sub or {}
        app_name = str(rec.get("name", "Unknown"))

        if run is None and thread is None:
            stage_counts["awaiting_run"] += 1
            priority_tasks.append(
                {
                    "applicant_id": aid,
                    "name": app_name,
                    "badge": "Awaiting Evaluation",
                    "reason": "Submitted dossier has not been evaluated yet",
                    "target_page": "Application Details",
                    "run_id": "",
                    "thread_id": "",
                    "cta": "Open",
                    "priority": "2",
                }
            )
            continue

        if run is None and thread is not None:
            t_status = str(thread.get("workflow_status", "")).lower()
            t_rev = str(thread.get("human_review_status") or ReviewStatus.PENDING.value)
            if t_rev in {ReviewStatus.APPROVED.value, ReviewStatus.REJECTED.value}:
                stage_counts["human_finalized"] += 1
            elif t_status == "failed":
                stage_counts["incomplete_or_failed"] += 1
                priority_tasks.append(
                    {
                        "applicant_id": aid,
                        "name": app_name,
                        "badge": "Workflow Failed",
                        "reason": f"Workflow thread `{thread.get('thread_id')}` requires triage/recovery",
                        "target_page": "Application Details",
                        "run_id": str(thread.get("latest_run_id") or ""),
                        "thread_id": str(thread.get("thread_id") or ""),
                        "cta": "Triage",
                        "priority": "0",
                    }
                )
            else:
                stage_counts["manual_review"] += 1
                rev_target = (
                    "Underwriter Review Queue"
                    if can_role_access_page(active_role, "Underwriter Review Queue")
                    else "Application Details"
                )
                priority_tasks.append(
                    {
                        "applicant_id": aid,
                        "name": app_name,
                        "badge": workflow_execution_summary({"thread": thread})[
                            "execution_status"
                        ],
                        "reason": f"Workflow `{thread.get('thread_id')}` ({t_status}); review {t_rev}",
                        "target_page": rev_target,
                        "run_id": str(thread.get("latest_run_id") or ""),
                        "thread_id": str(thread.get("thread_id") or ""),
                        "cta": "Open",
                        "priority": "1",
                    }
                )
            continue

        hum_status = (
            (thread.get("human_review_status") if thread else None)
            or (q_item.get("human_review_status") if q_item else None)
            or ReviewStatus.PENDING.value
        )
        is_final = hum_status in {
            ReviewStatus.APPROVED.value,
            ReviewStatus.REJECTED.value,
        }
        pipe_status = str(run.get("pipeline_status", "")).upper()
        docs_missing = int(run.get("documents_missing_count") or 0)
        ai_rec = str(run.get("recommendation", "MANUAL_REVIEW")).upper()

        is_clean_pause = is_clean_awaiting_verification(run)
        if is_final:
            stage_counts["human_finalized"] += 1
        elif pipe_status == "FAILED":
            stage_counts["incomplete_or_failed"] += 1
            priority_tasks.append(
                {
                    "applicant_id": aid,
                    "name": app_name,
                    "badge": "Pipeline Failed",
                    "reason": "Automated evaluation interrupted; manual triage required",
                    "target_page": "Application Details",
                    "run_id": run["run_id"],
                    "thread_id": str((thread or {}).get("thread_id") or ""),
                    "cta": "Triage",
                    "priority": "0",
                }
            )
        elif docs_missing > 0 or (
            pipe_status == "PARTIAL_SUCCESS" and not is_clean_pause
        ):
            stage_counts["incomplete_or_failed"] += 1
            incomplete_reason = (
                f"{docs_missing} required document(s) missing verification"
                if docs_missing > 0
                else "Partial specialist execution; review required"
            )
            priority_tasks.append(
                {
                    "applicant_id": aid,
                    "name": app_name,
                    "badge": "Incomplete Docs" if docs_missing > 0 else "Partial",
                    "reason": incomplete_reason,
                    "target_page": "Document Review",
                    "run_id": run["run_id"],
                    "thread_id": str((thread or {}).get("thread_id") or ""),
                    "cta": "Verify",
                    "priority": "1",
                }
            )
        elif ai_rec == "APPROVE":
            stage_counts["ai_approved"] += 1
        else:
            stage_counts["manual_review"] += 1

        if not is_final and pipe_status != "FAILED":
            rev_target = (
                "Underwriter Review Queue"
                if can_role_access_page(active_role, "Underwriter Review Queue")
                else "Application Details"
            )
            if docs_missing == 0 and (pipe_status == "SUCCESS" or is_clean_pause):
                priority_tasks.append(
                    {
                        "applicant_id": aid,
                        "name": app_name,
                        "badge": (
                            format_pipeline_status_display(run)
                            if is_clean_pause
                            else format_compact_status(hum_status)
                        ),
                        "reason": (
                            f"AI recommended {format_compact_status(ai_rec)}; awaiting human review"
                        ),
                        "target_page": rev_target,
                        "run_id": run["run_id"],
                        "thread_id": str((thread or {}).get("thread_id") or ""),
                        "cta": "Review",
                        "priority": "3" if ai_rec == "APPROVE" else "2",
                    }
                )

    priority_tasks.sort(key=lambda t: (t["priority"], t["applicant_id"]))

    with st.container(key="priority_tasks", border=True):
        render_section_heading(
            "Needs attention",
            (
                "Showing the first four tasks by priority"
                if len(priority_tasks) > 4
                else ""
            ),
        )
        if not priority_tasks:
            render_empty_state(
                "All Clear",
                "No applications currently await verification, triage, or human review.",
            )
        else:
            for idx, task in enumerate(priority_tasks[:4]):
                with st.container(key=f"priority_task_{idx}"):
                    c_info, c_btn = st.columns([4.0, 1.3], vertical_alignment="center")
                    with c_info:
                        pill = render_status_pill(task["badge"])
                        st.markdown(
                            f'<div class="banking-task-title">{_esc(task["name"])}'
                            f'<span>{_esc(task["applicant_id"])}</span></div>'
                            f'{pill} <span class="banking-task-reason">{_esc(task["reason"])}</span>',
                            unsafe_allow_html=True,
                        )
                    with c_btn:
                        if st.button(
                            task["cta"],
                            key=f"dash_task_btn_{idx}_{task['applicant_id']}",
                            width="stretch",
                        ):
                            navigate_to(
                                task["target_page"],
                                applicant_id=task["applicant_id"],
                                run_id=task["run_id"] or None,
                                thread_id=task.get("thread_id") or None,
                            )
                            st.rerun()

    # ------------------------------------------------------------------
    # Recent Applications Table + Contextual Open
    # ------------------------------------------------------------------
    with st.container(key="recent_applications", border=True):
        rec_head, rec_cta = st.columns([3.2, 1.1], vertical_alignment="center")
        with rec_head:
            render_section_heading(
                "Recent applications",
            )
        with rec_cta:
            if st.button(
                "All Applications",
                key="dash_view_all_apps",
                width="stretch",
            ):
                navigate_to("Applications")
                st.rerun()

        recent_rows: List[List[str]] = []
        recent_ids: List[str] = []
        seen_ids: set[str] = set()

        for r in latest_all:
            aid = r["application_id"]
            if aid in seen_ids:
                continue
            seen_ids.add(aid)
            rec = catalog_map.get(aid) or (
                {} if api_mode else (get_applicant_record(aid) or {})
            )
            q_item = queue_by_app.get(aid)
            thread = threads_by_app.get(aid)
            hum_status = (
                (thread.get("human_review_status") if thread else None)
                or (q_item.get("human_review_status") if q_item else None)
                or ReviewStatus.PENDING.value
            )
            missing_cnt = int(r.get("documents_missing_count") or 0)
            doc_summary = (
                f"{r.get('documents_found_count', 0)} Processed"
                if missing_cnt == 0
                else f"Missing {missing_cnt}"
            )
            recent_ids.append(aid)
            recent_rows.append(
                [
                    aid,
                    str(rec.get("name", "N/A")),
                    format_inr(rec.get("loan_amount")),
                    doc_summary,
                    format_compact_status(r.get("recommendation")),
                    format_compact_status(hum_status),
                    _format_utc_short(r.get("timestamp")),
                ]
            )
            if len(recent_rows) >= 8:
                break

        for t in all_threads:
            if len(recent_rows) >= 8:
                break
            aid = t.get("application_id")
            if not aid or aid in seen_ids:
                continue
            seen_ids.add(aid)
            rec = catalog_map.get(aid) or {}
            recent_ids.append(aid)
            recent_rows.append(
                [
                    aid,
                    str(rec.get("name", "N/A")),
                    format_inr(rec.get("loan_amount")),
                    "Workflow Tracked",
                    format_compact_status(t.get("workflow_status")),
                    format_compact_status(t.get("human_review_status") or "PENDING"),
                    _format_utc_short(t.get("updated_at") or t.get("created_at")),
                ]
            )

        for sub in submitted_apps:
            if len(recent_rows) >= 8:
                break
            aid = sub["applicant_id"]
            if aid in seen_ids:
                continue
            seen_ids.add(aid)
            recent_ids.append(aid)
            recent_rows.append(
                [
                    aid,
                    str(sub.get("name", "N/A")),
                    format_inr(sub.get("loan_amount")),
                    "Not Run",
                    "Not Evaluated",
                    "Pending",
                    _format_utc_short(sub.get("created_at")),
                ]
            )

        render_banking_table(
            headers=[
                "Application ID",
                "Applicant",
                "Loan Amount",
                "Documents",
                "AI Recommendation",
                "Human Status",
                "Updated (UTC)",
            ],
            rows=recent_rows,
            pill_columns={4, 5},
            empty_message="No applications have been submitted or evaluated yet.",
        )

        if recent_ids:
            o_sel, o_btn = st.columns([3.0, 1.1], vertical_alignment="bottom")
            with o_sel:
                open_aid = st.selectbox(
                    "Open Application Workspace",
                    options=recent_ids,
                    format_func=lambda a: (
                        f"{a} — {(catalog_map.get(a) or {}).get('name', 'N/A')}"
                    ),
                    key="dash_open_ws_select",
                )
            with o_btn:
                if st.button(
                    "Open Workspace",
                    key="dash_btn_open_ws",
                    width="stretch",
                ):
                    open_thread_id = (threads_by_app.get(open_aid) or {}).get(
                        "thread_id"
                    )
                    open_run_id = (latest_by_app.get(open_aid) or {}).get("run_id")
                    navigate_to(
                        "Application Details",
                        applicant_id=open_aid,
                        run_id=open_run_id,
                        thread_id=open_thread_id,
                    )
                    st.rerun()

    with st.expander("Portfolio activity"):
        render_kpi_row(
            [
                {
                    "label": "Applications",
                    "value": total_tracked,
                    "meta": f"{len(submitted_apps)} submitted · {len(catalog)} in catalog",
                    "accent": "indigo",
                },
                {
                    "label": "Completed audited evaluations",
                    "value": metrics["evaluated_completed_applications"],
                    "meta": (
                        f"{failed_excluded} failed run(s) excluded"
                        if failed_excluded
                        else "Latest completed audit run per case"
                    ),
                    "accent": "teal",
                },
                {
                    "label": "Awaiting review",
                    "value": pending_human,
                    "meta": f"{review_metrics['pending_reviews']} awaiting claim · {review_metrics['in_progress']} active",
                    "accent": "amber",
                },
                {
                    "label": "Human approvals",
                    "value": human_approved,
                    "meta": f"{ai_approved} AI recommended approve",
                    "accent": "coral" if failed_excluded > 0 else "teal",
                },
            ]
        )

        render_section_heading(
            "Application pipeline",
            f"{total_tracked} tracked applications",
        )
        render_pipeline_visual(
            [
                {
                    "label": "Awaiting Eval",
                    "count": stage_counts["awaiting_run"],
                    "color": tokens["muted"],
                },
                {
                    "label": "Attention",
                    "count": stage_counts["incomplete_or_failed"],
                    "color": tokens["coral"],
                },
                {
                    "label": "In Review",
                    "count": stage_counts["manual_review"],
                    "color": tokens["amber"],
                },
                {
                    "label": "AI Approve",
                    "count": stage_counts["ai_approved"],
                    "color": tokens["teal"],
                },
                {
                    "label": "Finalized",
                    "count": stage_counts["human_finalized"],
                    "color": tokens["primary"],
                },
            ]
        )
        st.caption(
            f"Human Decisions Recorded: {human_approved} Approved · {review_metrics['rejected_by_underwriter']} Rejected · "
            f"Avg Pipeline Latency: {audit_sum['avg_latency_ms']:.1f} ms"
        )
        if api_mode and all_threads:
            interrupted_cnt = sum(
                1
                for t in all_threads
                if str(t.get("workflow_status", "")).lower() == "awaiting_human_review"
            )
            completed_wf_cnt = sum(
                1
                for t in all_threads
                if str(t.get("workflow_status", "")).lower()
                in {"completed", "human_reviewed"}
            )
            failed_wf_cnt = sum(
                1
                for t in all_threads
                if str(t.get("workflow_status", "")).lower() == "failed"
            )
            st.caption(
                f"LangGraph Workflows: {len(all_threads)} thread(s) · "
                f"{interrupted_cnt} interrupted awaiting human review · "
                f"{completed_wf_cnt} completed · {failed_wf_cnt} failed/recoverable"
            )


def render_applications_directory_view() -> None:
    """Render filterable applications registry backed by SQLite & catalog."""
    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None
    render_page_header(
        "Workspace",
        "Applications",
        "Search and filter loan applications across submission sources, risk tiers, and review states.",
        breadcrumbs=["Workspace", "Applications"],
    )

    api_mode = is_api_mode_enabled()
    threads_by_app: Dict[str, Dict[str, Any]] = {}
    if api_mode:
        client = _require_api_client()
        if client is None:
            return
        try:
            catalog = client.list_applicants(limit=500)
            all_runs = client.list_audit_runs(limit=500)
            threads_resp = client.list_threads(limit=500)
            threads_by_app = _index_latest_threads(threads_resp.get("threads", []))
        except ApiClientError as exc:
            render_alert_box("Backend API Error", exc.message, variant="danger")
            return
    else:
        catalog = load_applicant_catalog()
        all_runs = get_audit_runs(limit=1000)

    runs_by_app: Dict[str, List[Dict[str, Any]]] = {}
    for run in all_runs:
        runs_by_app.setdefault(run["application_id"], []).append(run)

    with st.container(border=True):
        f1, f2, f3, f4 = st.columns([1.6, 1, 1.1, 1.1])
        search_ref = (
            f1.text_input("Search Applicant ID / Name", value="", key="apps_search_ref")
            .strip()
            .lower()
        )
        src_filter = f2.selectbox(
            "Source",
            options=["ALL", "submitted", "synthetic"],
            key="apps_source_filter",
        )
        dec_filter = f3.selectbox(
            "Latest Decision",
            options=["ALL", "NOT_EVALUATED", "APPROVE", "REJECT", "MANUAL_REVIEW"],
            key="apps_dec_filter",
        )
        pipe_filter = f4.selectbox(
            "Latest Pipeline Status",
            options=["ALL", "SUCCESS", "PARTIAL_SUCCESS", "FAILED"],
            key="apps_pipe_filter",
        )

        d1, d2, d3, d4 = st.columns([1.3, 1, 1, 1], vertical_alignment="center")
        use_dates = d1.checkbox(
            "Filter by Latest Run Date Range", value=False, key="apps_use_dates"
        )
        start_d = (
            d2.date_input("From Date", value=date(2026, 1, 1), key="apps_start_date")
            if use_dates
            else None
        )
        end_d = (
            d3.date_input("To Date", value=datetime.now().date(), key="apps_end_date")
            if use_dates
            else None
        )
        page_size = d4.selectbox(
            "Rows to Display",
            options=[20, 50, 100, 200],
            index=0,
            key="apps_page_limit",
        )

    rows: List[List[str]] = []
    matching_ids: List[str] = []
    for rec in catalog:
        aid = rec["applicant_id"]
        name = str(rec.get("name", "N/A"))
        source = rec.get("source", "synthetic")
        app_runs = runs_by_app.get(aid, [])
        latest = app_runs[0] if app_runs else None

        if src_filter != "ALL" and source != src_filter:
            continue
        if search_ref and (
            search_ref not in aid.lower() and search_ref not in name.lower()
        ):
            continue

        latest_rec = latest["recommendation"] if latest else "NOT_EVALUATED"
        latest_pipe = latest["pipeline_status"] if latest else "PENDING"
        latest_ts = (
            _format_utc_short(latest["timestamp"])
            if latest
            else _format_utc_short(rec.get("created_at"))
        )

        if dec_filter != "ALL" and latest_rec != dec_filter:
            continue
        if pipe_filter != "ALL" and latest_pipe != pipe_filter:
            continue
        if use_dates and start_d and end_d:
            if not latest:
                continue
            run_day = latest["timestamp"][:10]
            if run_day < start_d.isoformat() or run_day > end_d.isoformat():
                continue

        matching_ids.append(aid)
        thread = threads_by_app.get(aid)
        if api_mode:
            hum_rev_raw = (
                (thread.get("human_review_status") if thread else None)
                or (latest.get("human_review_status") if latest else None)
                or (ReviewStatus.PENDING.value if latest else None)
            )
            hum_dec_raw = (latest.get("latest_human_decision") if latest else None) or (
                str(hum_rev_raw)
                if hum_rev_raw
                in {ReviewStatus.APPROVED.value, ReviewStatus.REJECTED.value}
                else None
            )
            wf_display = (
                format_compact_status(thread.get("workflow_status"))
                if thread
                else (
                    format_pipeline_status_display(latest) if latest else "Not Started"
                )
            )
            rows.append(
                [
                    aid,
                    name,
                    source.title(),
                    format_inr(rec.get("loan_amount")),
                    format_compact_status(latest_rec) if latest else "Not Evaluated",
                    format_compact_status(latest["risk_category"]) if latest else "—",
                    wf_display,
                    format_compact_status(hum_rev_raw) if hum_rev_raw else "—",
                    (
                        format_compact_status(hum_dec_raw)
                        if hum_dec_raw
                        else ("Pending" if (latest or thread) else "—")
                    ),
                    latest_ts[:10] if latest_ts != "—" else "—",
                ]
            )
        else:
            case_rev = get_case_review_summary(
                aid, run_id=latest["run_id"] if latest else None
            )
            rows.append(
                [
                    aid,
                    name,
                    source.title(),
                    format_inr(rec.get("loan_amount")),
                    format_compact_status(latest_rec) if latest else "Not Evaluated",
                    format_compact_status(latest["risk_category"]) if latest else "—",
                    (
                        format_compact_status(case_rev["human_review_status"])
                        if latest
                        else "—"
                    ),
                    (
                        format_compact_status(case_rev["human_decision"])
                        if case_rev.get("human_decision")
                        else ("Pending" if latest else "—")
                    ),
                    latest_ts[:10] if latest_ts != "—" else "—",
                ]
            )

    if not rows:
        render_empty_state(
            "No Matching Applications",
            "No applications match your active search or status filters.",
        )
        return

    st.caption(f"Showing {min(len(rows), page_size)} of {len(rows)} application(s)")
    if api_mode:
        render_banking_table(
            headers=[
                "ID",
                "Applicant",
                "Source",
                "Loan Amount",
                "AI Rec",
                "Risk",
                "Workflow",
                "Human Review",
                "Final Decision",
                "Updated",
            ],
            rows=rows[:page_size],
            pill_columns={4, 5, 6, 7, 8},
        )
    else:
        render_banking_table(
            headers=[
                "ID",
                "Applicant",
                "Source",
                "Loan Amount",
                "AI Rec",
                "Risk",
                "Human Review",
                "Final Decision",
                "Updated",
            ],
            rows=rows[:page_size],
            pill_columns={4, 5, 6, 7},
        )

    with st.container(border=True):
        render_section_heading(
            "Open Application Workspace",
            "Inspect dossier tabs, documents, underwriting analysis, or human review queue",
        )
        sel_col, btn_det, btn_res, btn_rev, btn_doc = st.columns(
            [2.2, 1.1, 1, 1, 1], vertical_alignment="bottom"
        )
        with sel_col:
            target_id = st.selectbox(
                "Application Reference",
                options=matching_ids,
                key="apps_quick_target",
            )
        latest_for_target = runs_by_app.get(target_id, [])
        target_run_id = latest_for_target[0]["run_id"] if latest_for_target else None
        target_thread_id = (threads_by_app.get(target_id) or {}).get("thread_id")
        with btn_det:
            if st.button(
                "Workspace", key="apps_go_details", type="primary", width="stretch"
            ):
                navigate_to(
                    "Application Details",
                    applicant_id=target_id,
                    run_id=target_run_id,
                    thread_id=target_thread_id,
                )
                st.rerun()
        with btn_res:
            if st.button("Underwriting", key="apps_go_results", width="stretch"):
                navigate_to(
                    "Underwriting Results",
                    applicant_id=target_id,
                    run_id=target_run_id,
                    thread_id=target_thread_id,
                )
                st.rerun()
        with btn_rev:
            if st.button("Human Review", key="apps_go_review", width="stretch"):
                navigate_to_case_review(
                    active_role,
                    target_id,
                    run_id=target_run_id,
                    thread_id=target_thread_id,
                )
                st.rerun()
        with btn_doc:
            if st.button("Documents", key="apps_go_docs", width="stretch"):
                navigate_to(
                    "Document Review",
                    applicant_id=target_id,
                    run_id=target_run_id,
                    thread_id=target_thread_id,
                )
                st.rerun()


def render_application_details_view(
    selected_app_id: Optional[str] = None,
    applicant_data: Optional[Dict[str, Any]] = None,
) -> None:
    """Render coherent 6-tab Application Workspace separating Overview, Profile, Docs, AI, Review & Activity."""
    render_page_header(
        "Workspace",
        "Application Workspace",
        "Coherent per-case workspace separating applicant profile, document evidence, AI recommendation, and human review.",
        breadcrumbs=["Workspace", "Applications", "Application Workspace"],
    )

    api_mode = is_api_mode_enabled()
    client = _require_api_client() if api_mode else None
    if api_mode and client is None:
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
    active_id = selected_app_id or st.session_state.get(STATE_SELECTED_APP_ID)
    if app_ids:
        idx = app_ids.index(active_id) if active_id in app_ids else 0
        chosen_id = st.selectbox(
            "Select Application Case",
            options=app_ids,
            index=idx,
            format_func=lambda aid: next(
                f"{r['applicant_id']} — {r.get('name', 'N/A')} ({r.get('source', 'synthetic')})"
                for r in catalog
                if r["applicant_id"] == aid
            ),
            key="details_app_selector",
        )
        prev_selected = st.session_state.get(STATE_SELECTED_APP_ID)
        st.session_state[STATE_SELECTED_APP_ID] = chosen_id
        if chosen_id != prev_selected:
            clear_stale_workflow_context(chosen_id)
        if api_mode:
            data = next((r for r in catalog if r["applicant_id"] == chosen_id), None)
            if data is None:
                try:
                    data = client.get_applicant(chosen_id)
                except ApiClientError as exc:
                    render_alert_box("Backend API Error", exc.message, variant="danger")
                    return
        else:
            data = get_applicant_record(chosen_id)
    else:
        chosen_id = active_id or "N/A"
        data = applicant_data

    if not data:
        render_empty_state(
            "No Application Found",
            "Create a loan application in New Application to populate the workspace.",
        )
        return

    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None
    thread_state: Optional[Dict[str, Any]] = None
    active_thread_id: Optional[str] = None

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
                active_thread_id = matched_thread["thread_id"]
                st.session_state[STATE_SELECTED_THREAD_ID] = active_thread_id
                try:
                    thread_state = client.get_thread_state(active_thread_id)
                    store_workflow_snapshot(chosen_id, active_thread_id, thread_state)
                except ApiClientError:
                    thread_state = None
            else:
                st.session_state[STATE_SELECTED_THREAD_ID] = None
            history = client.list_audit_runs(application_id=chosen_id, limit=50)
        except ApiClientError as exc:
            render_alert_box("Backend API Error", exc.message, variant="danger")
            return

        can_view_case_rev = active_role is not None and (
            check_permission(active_role, Permission.REVIEW_VIEW_ASSIGNED)
            or check_permission(active_role, Permission.REVIEW_VIEW_ALL)
            or check_permission(active_role, Permission.AUDIT_VIEW_ALL)
        )
        if can_view_case_rev:
            try:
                case_summary = client.get_case_review_summary(chosen_id)
            except ApiClientError:
                case_summary = {}
        else:
            case_summary = {}

        if not case_summary or (
            thread_state is not None
            and case_summary.get("ai_recommendation") in {None, "", "NOT_EVALUATED"}
        ):
            latest_run_tmp = history[0] if history else None
            t_sum = (thread_state or {}).get("state_summary") or {}
            t_meta = (thread_state or {}).get("thread") or {}
            existing_rev = case_summary or {}
            case_summary = {
                "application_id": chosen_id,
                "source_run_id": existing_rev.get("source_run_id")
                or (latest_run_tmp or {}).get("run_id")
                or t_meta.get("latest_run_id"),
                "ai_recommendation": t_sum.get("recommendation")
                or (latest_run_tmp or {}).get("recommendation")
                or "NOT_EVALUATED",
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
    else:
        case_summary = get_case_review_summary(chosen_id)
        history = get_applicant_run_history(chosen_id)

    latest_run = history[0] if history else None
    if thread_state is not None:
        case_summary.update(workflow_execution_summary(thread_state))
    elif latest_run is not None:
        case_summary.setdefault("pipeline_status", latest_run.get("pipeline_status"))
    if latest_run is None and thread_state is not None:
        wf_ctx = _context_from_workflow_state(thread_state)
        latest_run = workflow_ctx_to_run_record(
            wf_ctx,
            thread_state.get("thread") or {},
            fallback_run_id=False,
        )
    latest_snap = (latest_run.get("details_snapshot") or {}) if latest_run else {}
    latest_doc_pkg = latest_snap.get("document_package") or {}

    app_status_raw = data.get("application_status") or (
        "UNDERWRITTEN"
        if latest_run
        and (
            latest_run.get("pipeline_status") == "SUCCESS"
            or is_clean_awaiting_verification(latest_run)
        )
        else (
            "SYNTHETIC_CATALOG" if not latest_run else latest_run.get("pipeline_status")
        )
    )
    ai_rec_raw = case_summary.get("ai_recommendation", "NOT_EVALUATED")
    rev_status_raw = case_summary.get("human_review_status", "PENDING")

    can_initiate = active_role is not None and check_permission(
        active_role, Permission.UNDERWRITING_INITIATE
    )
    provenance_issue = False
    if api_mode and data.get("source") == "synthetic" and latest_run is None:
        try:
            provenance_issue = any(
                row.get("integrity_status") in {"UNRECOGNIZED", "UNSAFE", "MISSING"}
                for row in client.list_documents(chosen_id)
            )
        except ApiClientError:
            provenance_issue = True
    if latest_doc_pkg:
        found_c = len(latest_doc_pkg.get("documents_found", []))
        miss_c = len(latest_doc_pkg.get("documents_missing", []))
        uninc_c = int(latest_doc_pkg.get("unincorporated_supplementary_count") or 0)
        if uninc_c > 0:
            doc_summary_str = f"{found_c} Processed · {uninc_c} Supplementary Pending"
        else:
            doc_summary_str = (
                (
                    f"{found_c} Processed · Required categories present"
                    if latest_doc_pkg.get("required_categories_present")
                    else f"{found_c} Processed"
                )
                if miss_c == 0
                else f"{found_c} Processed · {miss_c} Missing"
            )
    elif api_mode:
        api_docs_exist = bool(data.get("uploaded_files"))
        if not api_docs_exist:
            try:
                api_docs_exist = bool(client.list_documents(chosen_id))
            except ApiClientError:
                api_docs_exist = False
        doc_summary_str = (
            "Uploaded Package Available (Pending Evaluation)"
            if api_docs_exist
            else "Not Uploaded / Missing"
        )
    elif has_physical_document_package(chosen_id):
        doc_summary_str = "Synthetic Package Available"
    else:
        doc_summary_str = "Not Uploaded / Missing"

    # Determine single clear contextual next action
    if provenance_issue:
        doc_summary_str = "Authorized provenance verification required"
        next_label = "View Document Inventory"
        next_action = "GOTO_DOCS"
    elif latest_run is None and can_initiate:
        next_label = "Run Underwriting"
        next_action = "RUN_PIPELINE"
    elif latest_run is None:
        next_label = "View Underwriting"
        next_action = "GOTO_RESULTS"
    elif (
        latest_run.get("pipeline_status") == "FAILED"
        or int(latest_run.get("documents_missing_count") or 0) > 0
    ):
        next_label = "Verify Documents"
        next_action = "GOTO_DOCS"
    elif rev_status_raw in {
        ReviewStatus.PENDING.value,
        ReviewStatus.IN_REVIEW.value,
        ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
        ReviewStatus.INVESTIGATION_REQUIRED.value,
    } and can_role_access_page(active_role, "Underwriter Review Queue"):
        next_label = "Open Human Review"
        next_action = "GOTO_REVIEW"
    else:
        next_label = "View Underwriting"
        next_action = "GOTO_RESULTS"

    # Top Workspace Summary Card
    with st.container(border=True):
        top_l, top_r = st.columns([3.2, 1.2], vertical_alignment="center")
        with top_l:
            app_pill = render_status_pill(format_compact_status(app_status_raw), "info")
            ai_pill = render_status_pill(
                f"AI: {format_compact_status(ai_rec_raw)}",
                "teal" if ai_rec_raw == "APPROVE" else None,
            )
            rev_pill = render_status_pill(
                f"Review: {format_compact_status(rev_status_raw)}"
            )
            wf_pill = ""
            if api_mode and thread_state:
                t_meta = thread_state.get("thread") or {}
                wf_pill = " &nbsp; " + render_status_pill(
                    f"Workflow: {format_compact_status(t_meta.get('workflow_status'))}"
                )
            st.markdown(
                f"**{_esc(chosen_id)}** · {_esc(data.get('name', 'N/A'))} &nbsp; "
                f"{app_pill} &nbsp; {ai_pill} &nbsp; {rev_pill}{wf_pill}<br/>"
                f"<span style='font-size:0.82rem;color:var(--bank-muted);'>"
                f"Loan {format_inr(data.get('loan_amount'))} · "
                f"Documents: {_esc(doc_summary_str)} · "
                f"Source: {_esc(str(data.get('source', 'synthetic')).title())}"
                + (
                    f" · Thread: {_esc(active_thread_id)}"
                    if api_mode and active_thread_id
                    else ""
                )
                + "</span>",
                unsafe_allow_html=True,
            )
        with top_r:
            if st.button(
                next_label,
                key="ws_contextual_next_action",
                type="primary",
                width="stretch",
            ):
                if next_action == "RUN_PIPELINE":
                    if api_mode:
                        docs_avail = bool(data.get("uploaded_files"))
                        if not docs_avail:
                            try:
                                docs_avail = bool(client.list_documents(chosen_id))
                            except ApiClientError:
                                docs_avail = False
                        with st.spinner(
                            f"Starting backend workflow for {chosen_id}..."
                        ):
                            out_wf = _trigger_api_workflow_start(
                                client,
                                chosen_id,
                                use_existing_documents=docs_avail,
                            )
                        if out_wf is not None:
                            st.rerun()
                    else:
                        try:
                            with st.spinner(
                                f"Running underwriting pipeline for {chosen_id}..."
                            ):
                                out = submit_application_and_underwrite(
                                    applicant=Applicant.model_validate(data),
                                    staged_uploads=[],
                                    use_existing_package_if_empty=has_physical_document_package(
                                        chosen_id
                                    ),
                                    allow_duplicate=True,
                                )
                            store_live_result(chosen_id, out)
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Underwriting execution failed safely: {exc}")
                elif next_action == "GOTO_DOCS":
                    navigate_to(
                        "Document Review",
                        applicant_id=chosen_id,
                        run_id=latest_run["run_id"] if latest_run else None,
                        thread_id=active_thread_id,
                    )
                    st.rerun()
                elif next_action == "GOTO_REVIEW":
                    navigate_to(
                        "Underwriter Review Queue",
                        applicant_id=chosen_id,
                        run_id=latest_run["run_id"] if latest_run else None,
                        thread_id=active_thread_id,
                    )
                    st.rerun()
                else:
                    navigate_to(
                        "Underwriting Results",
                        applicant_id=chosen_id,
                        run_id=latest_run["run_id"] if latest_run else None,
                        thread_id=active_thread_id,
                    )
                    st.rerun()

    if api_mode and thread_state and thread_state.get("legacy_sync_recoverable"):
        render_alert_box(
            "Pending Legacy Projection Recovery",
            f"Thread `{active_thread_id}` checkpoint succeeded, but legacy sync status is `{thread_state.get('legacy_sync_status')}`.",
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
            key=f"ws_recover_sync_{active_thread_id}",
        ):
            try:
                recovered = client.recover_thread(active_thread_id or "")
                store_workflow_snapshot(chosen_id, recovered["thread_id"], recovered)
                st.success(
                    f"Recovered sync status: {recovered.get('legacy_sync_status')}"
                )
                st.rerun()
            except ApiClientError as exc:
                render_alert_box("Recovery Failed", exc.message, variant="danger")

    requested_tab = st.session_state.pop("_ui_case_default_tab", None)
    default_tab = (
        requested_tab[1]
        if requested_tab and requested_tab[0] == chosen_id
        else "Overview"
    )
    t_over, t_prof, t_docs, t_uw, t_rev, t_act = st.tabs(
        [
            "Overview",
            "Applicant Profile",
            "Documents",
            "Underwriting",
            "Human Review",
            "Activity",
        ],
        default=default_tab,
    )

    with t_over:
        render_section_heading(
            "Case Status Separation",
            "AI underwriting recommendations remain distinct from final human underwriter decisions",
        )
        render_human_vs_ai_summary_panel(case_summary)

        render_kv_grid(
            [
                ("Application Reference", chosen_id),
                ("Applicant Name", str(data.get("name", "N/A"))),
                ("Requested Loan Facility", format_inr(data.get("loan_amount"))),
                ("Document Package", doc_summary_str),
            ],
            columns=4,
        )
        if latest_run and latest_run.get("summary_narrative"):
            render_alert_box(
                "Latest AI Narrative",
                latest_run["summary_narrative"],
                variant="info",
            )

    with t_prof:
        render_section_heading(
            "Authoritative Applicant Profile & Loan Request",
            "Validated intake attributes persisted in SQLite or synthetic benchmark records",
        )
        dep = data.get("number_of_dependents")
        render_kv_grid(
            [
                ("Applicant Name", str(data.get("name", "N/A"))),
                ("Age", f"{data.get('age', 'N/A')} yrs"),
                ("Employment Type", str(data.get("employment_type", "N/A"))),
                ("Employment Tenure", f"{data.get('employment_years', 'N/A')} yrs"),
                ("Monthly Income", format_inr(data.get("monthly_income"))),
                ("Existing Monthly EMI", format_inr(data.get("existing_emi"))),
                ("Verifiable Bank Balance", format_inr(data.get("bank_balance"))),
                ("Bureau Credit Score", str(data.get("credit_score", "N/A"))),
                ("Requested Loan Amount", format_inr(data.get("loan_amount"))),
                ("Loan Tenure", f"{data.get('loan_tenure', 'N/A')} months"),
                (
                    "Monthly Expenses",
                    (
                        format_inr(data.get("monthly_expenses"))
                        if data.get("monthly_expenses") is not None
                        else "Not Provided"
                    ),
                ),
                ("Dependents", str(dep) if dep is not None else "Not Provided"),
            ],
            columns=4,
        )

        if data.get("uploaded_files"):
            render_section_heading("Uploaded File Receipts")
            render_banking_table(
                headers=["Filename", "Category", "Size (Bytes)", "SHA-256"],
                rows=[
                    [
                        str(f.get("filename", "doc.pdf")),
                        str(f.get("category", "auto")),
                        str(f.get("size_bytes", 0)),
                        str(f.get("sha256", ""))[:16],
                    ]
                    for f in data["uploaded_files"]
                ],
                pill_columns={1},
            )

    with t_docs:
        render_section_heading(
            "Document Verification Summary",
            "Package completeness, provenance (Original vs Supplementary), and incorporation statuses",
        )
        ws_doc_inventory: List[Dict[str, Any]] = []
        if api_mode and client is not None:
            try:
                ws_doc_inventory = client.list_documents(chosen_id)
            except ApiClientError:
                ws_doc_inventory = []
        if ws_doc_inventory:
            ws_pending = [
                d
                for d in ws_doc_inventory
                if str(d.get("origin_type") or "").upper() == "SUPPLEMENTARY"
                and (
                    not d.get("is_incorporated")
                    or str(d.get("processing_status") or "").upper() == "UPLOADED"
                )
            ]
            if ws_pending:
                render_alert_box(
                    "Supplementary Documents Pending Reprocessing",
                    f"{len(ws_pending)} supplementary document(s) are uploaded and not yet incorporated into the active evaluation.",
                    variant="warning",
                )
            render_banking_table(
                headers=[
                    "Filename",
                    "Origin",
                    "Detected Type",
                    "Processing Status",
                    "Workflow Incorporation",
                ],
                rows=[
                    [
                        str(d.get("filename") or "doc.pdf"),
                        str(d.get("origin_type") or "ORIGINAL").upper(),
                        str(d.get("document_type") or "UNCLASSIFIED"),
                        str(d.get("processing_status") or "UNKNOWN").upper(),
                        (
                            f"Incorporated ({d.get('incorporated_in_run_id')})"
                            if d.get("is_incorporated")
                            else "Pending Reprocessing"
                        ),
                    ]
                    for d in ws_doc_inventory
                ],
                pill_columns={1, 3},
            )
        if latest_doc_pkg:
            render_kv_grid(
                [
                    (
                        "Intake Status",
                        format_compact_status(latest_doc_pkg.get("processing_status")),
                    ),
                    (
                        "Documents Processed",
                        str(len(latest_doc_pkg.get("documents_found", []))),
                    ),
                    (
                        "Missing Required",
                        str(len(latest_doc_pkg.get("documents_missing", []))),
                    ),
                    (
                        "OCR Triggered",
                        "Yes" if latest_doc_pkg.get("ocr_used") else "No",
                    ),
                ],
                columns=4,
            )
            found_docs = latest_doc_pkg.get("documents_found", [])
            if found_docs:
                render_banking_table(
                    headers=[
                        "File",
                        "Detected Category",
                        "Classification Status",
                        "Extraction",
                        "Pages",
                    ],
                    rows=[
                        [
                            str(d.get("filename", "doc.pdf")),
                            str(d.get("document_type", "unknown")),
                            str(d.get("classification_status", "N/A")),
                            str(d.get("extraction_method", "digital")),
                            str(d.get("page_count", 1)),
                        ]
                        for d in found_docs
                    ],
                    pill_columns={1, 2},
                )
            if latest_doc_pkg.get("documents_missing"):
                render_alert_box(
                    "Missing Mandatory Documents",
                    ", ".join(latest_doc_pkg["documents_missing"]),
                    variant="warning",
                )
            if st.button(
                "Open Document Verification Workspace",
                key="ws_open_doc_verification",
            ):
                navigate_to(
                    "Document Review",
                    applicant_id=chosen_id,
                    run_id=latest_run["run_id"] if latest_run else None,
                )
                st.rerun()
        else:
            render_empty_state(
                "No Document Package Processed Yet",
                "Upload documents in New Application or run underwriting on this dossier to verify supporting documents.",
            )

    with t_uw:
        render_section_heading(
            "Underwriting Evaluation Summary",
            "Latest automated pipeline verdict across eligibility, credit risk, and fraud checks",
        )
        if latest_run:
            c_rec, c_det = st.columns([1.2, 3.0], vertical_alignment="top")
            with c_rec:
                render_recommendation_badge(latest_run.get("recommendation"))
                st.caption(
                    f"Confidence (Heuristic): {float(latest_run.get('decision_confidence', 0.0)):.1f}%"
                )
            with c_det:
                render_kv_grid(
                    [
                        (
                            "Eligibility Status",
                            str(latest_run.get("eligibility_status", "UNAVAILABLE")),
                        ),
                        (
                            "Risk Tier",
                            str(latest_run.get("risk_category", "UNAVAILABLE")),
                        ),
                        (
                            "Risk Score",
                            format_risk_score_display(latest_run.get("risk_score")),
                        ),
                        (
                            "Pipeline Health",
                            format_pipeline_status_display(latest_run),
                        ),
                    ],
                    columns=4,
                )
            if latest_run.get("reasons"):
                with st.expander(
                    f"Key Decision Reasons ({len(latest_run['reasons'])})",
                    expanded=True,
                ):
                    for r in latest_run["reasons"]:
                        st.write(
                            f"- **`[{r.get('code')}]` ({r.get('category')})** — {r.get('description')}"
                        )
            b_res, b_rerun = st.columns(2)
            with b_res:
                if st.button(
                    "Open Detailed Underwriting Results",
                    key="ws_open_full_results",
                    width="stretch",
                ):
                    navigate_to(
                        "Underwriting Results",
                        applicant_id=chosen_id,
                        run_id=latest_run["run_id"],
                        thread_id=active_thread_id,
                    )
                    st.rerun()
            with b_rerun:
                if can_initiate and st.button(
                    "Re-run Pipeline Evaluation",
                    key="ws_rerun_pipeline",
                    width="stretch",
                ):
                    if api_mode:
                        clear_workflow_draft_thread_id(chosen_id)
                        docs_avail = bool(data.get("uploaded_files"))
                        if not docs_avail:
                            try:
                                docs_avail = bool(client.list_documents(chosen_id))
                            except ApiClientError:
                                docs_avail = False
                        with st.spinner(
                            f"Starting new workflow run for {chosen_id}..."
                        ):
                            out_wf = _trigger_api_workflow_start(
                                client,
                                chosen_id,
                                use_existing_documents=docs_avail,
                            )
                        if out_wf is not None:
                            st.rerun()
                    else:
                        try:
                            with st.spinner(f"Re-running pipeline for {chosen_id}..."):
                                out = submit_application_and_underwrite(
                                    applicant=Applicant.model_validate(data),
                                    staged_uploads=[],
                                    use_existing_package_if_empty=has_physical_document_package(
                                        chosen_id
                                    ),
                                    allow_duplicate=True,
                                )
                            store_live_result(chosen_id, out)
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Re-run failed safely: {exc}")
                elif not can_initiate:
                    st.caption(
                        "Workflow execution is restricted to Loan Officers and Administrators."
                    )
        else:
            render_empty_state(
                "No Underwriting Run Recorded",
                "Run automated underwriting to compute policy eligibility, credit risk, and anomaly checks.",
            )
            if provenance_issue:
                st.warning(
                    "An authorized operator must verify catalogue document provenance before evaluation."
                )
            if (
                can_initiate
                and not provenance_issue
                and st.button(
                    "Run Underwriting Now", key="details_run_now", type="primary"
                )
            ):
                if api_mode:
                    docs_avail = bool(data.get("uploaded_files"))
                    if not docs_avail:
                        try:
                            docs_avail = bool(client.list_documents(chosen_id))
                        except ApiClientError:
                            docs_avail = False
                    with st.spinner(f"Starting backend workflow for {chosen_id}..."):
                        out_wf = _trigger_api_workflow_start(
                            client,
                            chosen_id,
                            use_existing_documents=docs_avail,
                        )
                    if out_wf is not None:
                        navigate_to(
                            "Underwriting Results",
                            applicant_id=chosen_id,
                            run_id=out_wf.get("run_id"),
                            thread_id=out_wf.get("thread_id"),
                        )
                        st.rerun()
                else:
                    try:
                        with st.spinner(
                            f"Running underwriting pipeline for {chosen_id}..."
                        ):
                            out = submit_application_and_underwrite(
                                applicant=Applicant.model_validate(data),
                                staged_uploads=[],
                                use_existing_package_if_empty=has_physical_document_package(
                                    chosen_id
                                ),
                                allow_duplicate=True,
                            )
                        store_live_result(chosen_id, out)
                        navigate_to(
                            "Underwriting Results",
                            applicant_id=chosen_id,
                            run_id=out.get("run_id"),
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Underwriting execution failed safely: {exc}")

    with t_rev:
        render_section_heading(
            "Human Review State & Actions",
            "Append-only human decisions recorded independently from automated scoring",
        )
        render_human_vs_ai_summary_panel(case_summary)

        latest_rev = case_summary.get("latest_review") or {}
        if case_summary["human_review_status"] in {
            ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
            ReviewStatus.INVESTIGATION_REQUIRED.value,
        }:
            req_text = latest_rev.get("additional_info_request") or latest_rev.get(
                "investigation_instructions"
            )
            render_alert_box(
                f"Status: {case_summary['human_review_status']}",
                f"Requested by {latest_rev.get('reviewer_id', 'reviewer')}: {req_text or 'Follow-up required.'}",
                variant="warning",
            )
            if case_summary.get("source_run_id"):
                with st.expander(
                    "Record Follow-Up Information / Return Case to Pending Review Queue",
                    expanded=False,
                ):
                    f_handler = st.text_input(
                        "Handler Identifier *",
                        value="intake_staff_01",
                        key=f"details_ret_handler_{chosen_id}",
                    )
                    f_notes = st.text_input(
                        "Follow-Up Information Recorded *",
                        value="",
                        key=f"details_ret_notes_{chosen_id}",
                    )
                    c_ret1, c_ret2 = st.columns(2)
                    with c_ret1:
                        if st.button(
                            "Return Case to Pending Review Queue",
                            key=f"details_btn_return_pending_{chosen_id}",
                            width="stretch",
                        ):
                            if api_mode:
                                try:
                                    reason_msg = (
                                        f"Follow-up info recorded by {f_handler}: {f_notes}"
                                        if f_notes.strip()
                                        else f"Follow-up info recorded by {f_handler}"
                                    )
                                    client.submit_review(
                                        {
                                            "source_run_id": case_summary[
                                                "source_run_id"
                                            ],
                                            "application_id": chosen_id,
                                            "action": "RETURN_TO_PENDING",
                                            "decision_reason": reason_msg[:450],
                                            "additional_info_response": f_notes.strip()
                                            or None,
                                            "expected_previous_status": case_summary[
                                                "human_review_status"
                                            ],
                                            "confirmed": True,
                                        }
                                    )
                                    st.success(
                                        "Returned case to PENDING human review queue cleanly via API."
                                    )
                                    st.rerun()
                                except ApiClientError as exc:
                                    st.error(exc.message)
                            else:
                                ret_res = record_additional_info_return(
                                    source_run_id=case_summary["source_run_id"],
                                    application_id=chosen_id,
                                    reviewer_id=f_handler,
                                    info_response=f_notes,
                                )
                                if ret_res["saved"]:
                                    st.success(
                                        "Returned case to PENDING human review queue cleanly (AI history preserved)."
                                    )
                                    st.rerun()
                                else:
                                    st.error(ret_res["error"])
                    with c_ret2:
                        if can_role_access_page(
                            active_role, "New Application"
                        ) and st.button(
                            "Upload Updated Documents in Intake Wizard",
                            key=f"details_btn_upload_new_docs_{chosen_id}",
                            width="stretch",
                        ):
                            queue_existing_applicant_for_intake(data)
                            navigate_to("New Application", applicant_id=chosen_id)
                            st.rerun()

        if can_role_access_page(active_role, "Underwriter Review Queue"):
            if st.button(
                "Open in Human Review Workbench",
                key="details_goto_review_queue",
                type="primary",
            ):
                navigate_to(
                    "Underwriter Review Queue",
                    applicant_id=chosen_id,
                    run_id=latest_run["run_id"] if latest_run else None,
                )
                st.rerun()

        rev_hist = case_summary.get("application_review_history") or []
        render_banking_table(
            headers=[
                "Review ID",
                "Timestamp",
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
                for ev in rev_hist
            ],
            pill_columns={2, 4},
            empty_message="No human underwriter review events recorded yet for this case.",
        )

    with t_act:
        render_section_heading(
            "Underwriting Run & Audit Activity",
            "Immutable log of all pipeline runs and review checkpoints for this application",
        )
        if not history:
            render_empty_state(
                "No Pipeline Runs Recorded",
                "The append-only run ledger has no entry for this case yet. Checkpoint evaluations remain available in the workflow timeline.",
            )
            if thread_state and st.button(
                "Open Workflow Timeline", key="details_open_workflow_timeline"
            ):
                st.session_state["_ui_show_workflow_timeline"] = chosen_id
                navigate_to(
                    "Underwriting Results",
                    applicant_id=chosen_id,
                    thread_id=active_thread_id,
                )
                st.rerun()
            return

        render_banking_table(
            headers=[
                "#",
                "Run ID",
                "Timestamp (UTC)",
                "AI Recommendation",
                "Human Decision",
                "Pipeline Status",
                "Risk",
                "Latency",
            ],
            rows=[
                [
                    str(idx),
                    r["run_id"],
                    _format_utc_short(r["timestamp"]),
                    format_compact_status(r["recommendation"]),
                    format_compact_status(
                        r.get("latest_human_decision")
                        or r.get("human_review_status")
                        or "PENDING"
                    ),
                    format_pipeline_status_display(r),
                    (
                        f"{format_compact_status(r['risk_category'])} ({format_risk_score_display(r.get('risk_score'))})"
                        if r.get("risk_score") is not None
                        else format_compact_status(r["risk_category"])
                    ),
                    f"{r['execution_time_ms']:.1f} ms",
                ]
                for idx, r in enumerate(history, 1)
            ],
            pill_columns={3, 4, 5},
        )

        sel_c, b1, b2 = st.columns([2.2, 1.1, 1.1], vertical_alignment="bottom")
        with sel_c:
            selected_hist_run = st.selectbox(
                "Inspect Run Snapshot",
                options=[r["run_id"] for r in history],
                key="details_hist_run_select",
            )
        with b1:
            if st.button(
                "Underwriting Results",
                key="details_goto_results",
                width="stretch",
            ):
                navigate_to(
                    "Underwriting Results",
                    applicant_id=chosen_id,
                    run_id=selected_hist_run,
                )
                st.rerun()
        with b2:
            if st.button(
                "Audit Trail",
                key="details_goto_audit",
                width="stretch",
            ):
                navigate_to(
                    "Audit History", applicant_id=chosen_id, run_id=selected_hist_run
                )
                st.rerun()


def render_audit_history_view() -> None:
    """Render immutable, read-only SQLite AI & Human Review Audit Trail."""
    render_page_header(
        "Records",
        "Audit Trail",
        "Append-only compliance ledger separating AI underwriting runs and human review events.",
        breadcrumbs=["Records", "Audit Trail"],
    )

    with st.container(border=True):
        view_mode = st.radio(
            "Audit Event Stream",
            options=["All Audit Events", "AI Underwriting Runs", "Human Review Events"],
            horizontal=True,
            key="audit_event_stream_mode",
        )

        f1, f2, f3, f4, f5, f6 = st.columns(6)
        f_app = f1.text_input("Applicant ID", value="", key="audit_filter_app").strip()
        f_rev_id = f2.text_input(
            "Reviewer ID", value="", key="audit_filter_reviewer"
        ).strip()
        f_rec = f3.selectbox(
            "AI Recommendation",
            options=["ALL", "APPROVE", "REJECT", "MANUAL_REVIEW"],
            key="audit_filter_rec",
        )
        f_pipe = f4.selectbox(
            "Pipeline Status",
            options=["ALL", "SUCCESS", "PARTIAL_SUCCESS", "FAILED"],
            key="audit_filter_pipe",
        )
        f_risk = f5.selectbox(
            "Risk Category",
            options=["ALL", "LOW", "MEDIUM", "HIGH", "BORDERLINE", "UNAVAILABLE"],
            key="audit_filter_risk",
        )
        f_anom = f6.selectbox(
            "Anomaly Severity",
            options=["ALL", "NONE", "LOW", "MEDIUM", "HIGH", "UNAVAILABLE"],
            key="audit_filter_anom",
        )

    api_mode = is_api_mode_enabled()
    client = _require_api_client() if api_mode else None
    if api_mode and client is None:
        return
    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None

    if view_mode in ("All Audit Events", "Human Review Events"):
        with st.container(border=True):
            render_section_heading(
                "Human Review Events",
                "Immutable append-only human decisions and transitions (HUMAN_REVIEW_EVENT)",
            )
            if api_mode:
                can_view_hr_events = active_role is not None and (
                    check_permission(active_role, Permission.AUDIT_VIEW_ALL)
                    or check_permission(active_role, Permission.REVIEW_VIEW_ASSIGNED)
                )
                if can_view_hr_events:
                    try:
                        hr_events = client.list_audit_reviews(
                            application_id_prefix=f_app or None,
                            reviewer_id=f_rev_id or None,
                            limit=300,
                        )
                    except ApiClientError as exc:
                        render_alert_box(
                            "Human Review Events Unavailable",
                            exc.message,
                            variant="danger",
                        )
                        hr_events = []
                else:
                    hr_events = []
                    st.info(
                        "Human review event audit ledger is visible to Underwriters, Supervisors, and Administrators."
                    )
            else:
                hr_events = get_human_review_events(
                    application_id_prefix=f_app or None,
                    reviewer_id=f_rev_id or None,
                    human_decision=None,
                    limit=300,
                )
            if f_rec != "ALL":
                hr_events = [
                    ev
                    for ev in hr_events
                    if ev.get("original_ai_recommendation") == f_rec
                ]
            if f_pipe != "ALL":
                hr_events = [
                    ev
                    for ev in hr_events
                    if ev.get("original_pipeline_status") == f_pipe
                ]

            if hr_events:
                render_banking_table(
                    headers=[
                        "Review ID",
                        "Applicant",
                        "AI Rec",
                        "Status",
                        "Decision",
                        "Reviewer",
                        "Correction",
                        "Timestamp (UTC)",
                    ],
                    rows=[
                        [
                            ev["review_id"],
                            ev["application_id"],
                            format_compact_status(ev["original_ai_recommendation"]),
                            format_compact_status(ev["new_review_status"]),
                            (
                                format_compact_status(ev["human_decision"])
                                if ev.get("human_decision")
                                else "Pending"
                            ),
                            str(ev["reviewer_id"]),
                            (
                                f"Yes ({ev.get('parent_review_id')})"
                                if ev.get("is_correction")
                                else "No"
                            ),
                            _format_utc_short(ev["review_timestamp"]),
                        ]
                        for ev in hr_events
                    ],
                    pill_columns={2, 3, 4},
                )
                with st.expander(
                    "Interactive Grid View (Human Review Events)", expanded=False
                ):
                    hr_rows = [
                        {
                            "Review ID": ev["review_id"],
                            "Applicant": ev["application_id"],
                            "AI Rec": format_compact_status(
                                ev["original_ai_recommendation"]
                            ),
                            "Status": format_compact_status(ev["new_review_status"]),
                            "Decision": (
                                format_compact_status(ev["human_decision"])
                                if ev.get("human_decision")
                                else "Pending"
                            ),
                            "Reviewer": ev["reviewer_id"],
                            "Correction": (
                                f"Yes ({ev.get('parent_review_id')})"
                                if ev.get("is_correction")
                                else "No"
                            ),
                            "Timestamp (UTC)": _format_utc_short(
                                ev["review_timestamp"]
                            ),
                        }
                        for ev in hr_events
                    ]
                    st.dataframe(
                        pd.DataFrame(hr_rows), width="stretch", hide_index=True
                    )

                sel_rev_id = st.selectbox(
                    "Inspect Human Review Event",
                    options=[ev["review_id"] for ev in hr_events],
                    key="audit_inspect_human_rev_id",
                )
                ev_obj = next(ev for ev in hr_events if ev["review_id"] == sel_rev_id)
                with st.expander(f"Event Details: {sel_rev_id}", expanded=False):
                    render_kv_grid(
                        [
                            ("Reviewer ID", str(ev_obj["reviewer_id"])),
                            (
                                "Original AI Recommendation",
                                format_compact_status(
                                    ev_obj["original_ai_recommendation"]
                                ),
                            ),
                            (
                                "Review Status",
                                format_compact_status(ev_obj["new_review_status"]),
                            ),
                            (
                                "Final Human Decision",
                                (
                                    format_compact_status(ev_obj["human_decision"])
                                    if ev_obj.get("human_decision")
                                    else "Not yet recorded"
                                ),
                            ),
                        ],
                        columns=4,
                    )
                    st.write(f"**Decision Reason:** {ev_obj['decision_reason']}")
                    if ev_obj.get("comments"):
                        st.write(f"**Comments (Masked):** {ev_obj['comments']}")
                    if ev_obj.get("additional_info_request"):
                        st.write(
                            f"**Additional Info Requested:** {ev_obj['additional_info_request']}"
                        )
                    if ev_obj.get("additional_info_response"):
                        st.write(
                            f"**Additional Info Follow-Up:** {ev_obj['additional_info_response']}"
                        )
                    if ev_obj.get("investigation_instructions"):
                        st.write(
                            f"**Investigation Instructions:** {ev_obj['investigation_instructions']}"
                        )
                    if ev_obj.get("is_correction"):
                        st.info(
                            f"**Linked Correction Event:** Corrects `{ev_obj.get('parent_review_id')}` — "
                            f"{ev_obj.get('correction_explanation')}"
                        )
            else:
                render_empty_state(
                    "No Human Review Events",
                    "No human underwriter review events match the active filters.",
                )

    if view_mode == "Human Review Events":
        return

    with st.container(border=True):
        render_section_heading(
            "AI Underwriting Pipeline Runs",
            "Append-only automated pipeline evaluations (UNDERWRITING_RUN)",
        )

        if api_mode:
            try:
                runs = client.list_audit_runs(
                    application_id=f_app or None,
                    recommendation=None if f_rec == "ALL" else f_rec,
                    pipeline_status=None if f_pipe == "ALL" else f_pipe,
                    risk_category=None if f_risk == "ALL" else f_risk,
                    limit=250,
                )
            except ApiClientError as exc:
                render_alert_box(
                    "AI Audit Runs Unavailable", exc.message, variant="danger"
                )
                return
            if f_app:
                runs = [
                    r
                    for r in runs
                    if str(r.get("application_id", "")).startswith(f_app)
                ]
            if f_anom != "ALL":
                runs = [r for r in runs if r.get("anomaly_severity") == f_anom]
        else:
            runs = get_audit_runs(
                application_id_prefix=f_app or None,
                recommendation=None if f_rec == "ALL" else f_rec,
                pipeline_status=None if f_pipe == "ALL" else f_pipe,
                risk_category=None if f_risk == "ALL" else f_risk,
                anomaly_severity=None if f_anom == "ALL" else f_anom,
                limit=250,
            )

        if not runs:
            render_empty_state(
                "No Audited Runs",
                "No completed audit runs match these filters. Checkpoint-backed evaluations can be inspected while human review is pending.",
            )
            if api_mode:
                try:
                    candidates = [
                        row
                        for row in (client.list_threads(limit=100).get("threads") or [])
                        if row.get("workflow_status")
                        in {
                            "awaiting_human_review",
                            "awaiting_additional_information",
                            "escalated",
                        }
                        and (
                            not f_app
                            or str(row.get("application_id", "")).startswith(f_app)
                        )
                    ]
                except ApiClientError:
                    candidates = []
                pending = _index_latest_threads(candidates)
                if pending:
                    aid = st.selectbox(
                        "Checkpoint-backed application",
                        list(pending),
                        key="audit_pending_application",
                    )
                    if st.button(
                        "Open Workflow Timeline", key="audit_open_workflow_timeline"
                    ):
                        st.session_state["_ui_show_workflow_timeline"] = aid
                        navigate_to(
                            "Underwriting Results",
                            applicant_id=aid,
                            thread_id=pending[aid]["thread_id"],
                        )
                        st.rerun()
            return

        st.caption(f"Showing {len(runs)} audited pipeline run(s)")
        render_banking_table(
            headers=[
                "Run ID",
                "Applicant",
                "Timestamp (UTC)",
                "AI Rec",
                "Human Decision",
                "Pipeline",
                "Risk",
                "Conflicts",
                "Latency",
            ],
            rows=[
                [
                    r["run_id"],
                    r["application_id"],
                    _format_utc_short(r["timestamp"]),
                    format_compact_status(r["recommendation"]),
                    format_compact_status(
                        r.get("latest_human_decision")
                        or r.get("human_review_status")
                        or "PENDING"
                    ),
                    format_pipeline_status_display(r),
                    format_compact_status(r["risk_category"]),
                    str(len(r.get("consistency_conflicts") or [])),
                    f"{r['execution_time_ms']:.1f} ms",
                ]
                for r in runs
            ],
            pill_columns={3, 4, 5, 6},
        )
        with st.expander("Interactive Grid View (AI Pipeline Runs)", expanded=False):
            table_rows = [
                {
                    "Run ID": r["run_id"],
                    "Applicant": r["application_id"],
                    "Timestamp": _format_utc_short(r["timestamp"]),
                    "AI Rec": format_compact_status(r["recommendation"]),
                    "Human Decision": format_compact_status(
                        r.get("latest_human_decision")
                        or r.get("human_review_status")
                        or "PENDING"
                    ),
                    "Pipeline": format_pipeline_status_display(r),
                    "Risk": format_compact_status(r["risk_category"]),
                    "Conflicts": len(r.get("consistency_conflicts") or []),
                    "Latency": f"{r['execution_time_ms']:.1f} ms",
                }
                for r in runs
            ]
            st.dataframe(pd.DataFrame(table_rows), width="stretch", hide_index=True)

        run_ids = [r["run_id"] for r in runs]
        pref_run = st.session_state.get(STATE_SELECTED_RUN_ID)
        idx = run_ids.index(pref_run) if pref_run in run_ids else 0
        inspect_id = st.selectbox(
            "Inspect AI Underwriting Run Snapshot",
            options=run_ids,
            index=idx,
            key="audit_inspect_run_id",
        )
        st.session_state[STATE_SELECTED_RUN_ID] = inspect_id

        if api_mode:
            try:
                run = client.get_audit_run(inspect_id)
            except ApiClientError as exc:
                render_alert_box(
                    "Audit Run Snapshot Unavailable", exc.message, variant="danger"
                )
                return
        else:
            run = get_audit_run_by_id(inspect_id)
        if not run:
            st.warning("Selected audit run could not be loaded.")
            return

        render_audit_run_inspection(run, api_client=client if api_mode else None)


def render_audit_run_inspection(
    run: Dict[str, Any],
    *,
    api_client: Optional[Any] = None,
) -> None:
    """Render structured read-only snapshot of a persisted underwriting audit record."""
    st.caption(f"Audit Record Verified in SQLite · `{run['run_id']}`")

    render_kv_grid(
        [
            ("Applicant ID", str(run["application_id"])),
            ("AI Recommendation", format_decision_label(run["recommendation"])),
            ("Heuristic Confidence", f"{float(run['decision_confidence']):.1f}%"),
            ("Pipeline Status", format_pipeline_status_display(run)),
            (
                "Human Decision",
                format_compact_status(
                    run.get("latest_human_decision")
                    or run.get("human_review_status")
                    or "PENDING"
                ),
            ),
            ("Risk Score", format_risk_score_display(run.get("risk_score"))),
            ("Latency", f"{float(run['execution_time_ms']):.1f} ms"),
        ],
        columns=3,
    )

    render_alert_box(
        "Executive Narrative", run.get("summary_narrative", "N/A"), variant="info"
    )

    reasons = run.get("reasons") or []
    if reasons:
        with st.expander(f"Decision Reasons ({len(reasons)})", expanded=True):
            for r in reasons:
                st.write(
                    f"- **`[{r.get('code')}]` ({r.get('category')} / `{r.get('severity')}`)** "
                    f"— {r.get('description')}"
                )
                if r.get("evidence"):
                    st.caption(
                        f"Evidence: {mask_extracted_value('evidence', r.get('evidence'))}"
                    )

    if run.get("review_reasons"):
        with st.expander(
            f"Manual Review Triggers ({len(run['review_reasons'])})", expanded=False
        ):
            for rr in run["review_reasons"]:
                st.write(f"- {rr}")

    render_factor_cards(
        positive_factors=run.get("positive_factors") or [],
        negative_factors=run.get("negative_factors") or [],
        blocking_factors=run.get("blocking_factors") or [],
    )

    st.markdown("**Cross-Agent Consistency Verification**")
    render_conflicts_panel(run.get("consistency_conflicts") or [])

    if api_client is not None:
        try:
            rev_summary = api_client.get_case_review_summary(
                run["application_id"], run_id=run["run_id"]
            )
            linked_reviews = list(rev_summary.get("application_review_history") or [])
        except ApiClientError:
            linked_reviews = []
    else:
        linked_reviews = get_review_history_for_run(run["run_id"])
    st.markdown("**Linked Human Review Events**")
    if linked_reviews:
        render_banking_table(
            headers=["Review ID", "Transition", "Human Decision", "Reviewer", "Reason"],
            rows=[
                [
                    ev["review_id"],
                    f"{format_compact_status(ev['previous_review_status'])} -> {format_compact_status(ev['new_review_status'])}",
                    (
                        format_compact_status(ev["human_decision"])
                        if ev.get("human_decision")
                        else "Pending"
                    ),
                    ev["reviewer_id"],
                    ev["decision_reason"],
                ]
                for ev in linked_reviews
            ],
            pill_columns={2},
        )
    else:
        st.caption("No human review events linked to this run yet (Pending).")

    snap = run.get("details_snapshot") or {}
    exec_details = snap.get("agent_execution_details") or {}
    with st.expander(
        "Technical Telemetry & Persisted Agent Snapshots (Masked)", expanded=False
    ):
        if exec_details:
            agent_rows = [
                {
                    "Agent": k,
                    "Status": v.get("status"),
                    "Success": v.get("success"),
                    "Output Available": v.get("output_available"),
                    "Latency (ms)": v.get("duration_ms"),
                    "Error": v.get("error") or "None",
                }
                for k, v in sorted(exec_details.items())
            ]
            st.dataframe(pd.DataFrame(agent_rows), width="stretch", hide_index=True)
        elif run.get("agent_statuses"):
            agent_rows = [
                {"Agent": k, "Status": v}
                for k, v in sorted(run["agent_statuses"].items())
            ]
            st.dataframe(pd.DataFrame(agent_rows), width="stretch", hide_index=True)

        if snap:
            t1, t2, t3, t4 = st.tabs(
                ["Eligibility", "Risk", "Fraud", "Document Summary"]
            )
            with t1:
                st.json(snap.get("eligibility") or {"status": "UNAVAILABLE"})
            with t2:
                st.json(snap.get("risk") or {"status": "UNAVAILABLE"})
            with t3:
                st.json(snap.get("anomaly") or {"status": "UNAVAILABLE"})
            with t4:
                st.json(snap.get("document_package") or {"status": "UNAVAILABLE"})


def render_portfolio_view() -> None:
    """Render a supervisor portfolio view using only recorded audit and review data."""
    auth_user = get_authenticated_ui_user()
    if auth_user is not None and not can_role_access_page(auth_user.role, "Portfolio"):
        st.error(
            "Access denied: your role is not authorized to view portfolio analytics."
        )
        return

    render_page_header(
        "Portfolio",
        "Portfolio Performance",
        "Recorded underwriting outcomes, review workload, and operational exceptions.",
        breadcrumbs=["Portfolio", "Performance"],
    )
    api_mode = is_api_mode_enabled()
    if api_mode:
        client = _require_api_client()
        if client is None:
            return
        try:
            summary = client.get_audit_summary()
            q_resp = client.get_review_queue()
            queue = q_resp.get("queue", [])
            review_metrics = q_resp.get("metrics") or compute_review_queue_metrics(
                queue
            )
            trends = client.get_audit_trends()
        except ApiClientError as exc:
            render_alert_box(
                "Portfolio Telemetry Unavailable", exc.message, variant="danger"
            )
            return
    else:
        summary = get_audit_analytics_summary()
        queue = list_review_queue(
            applicant_catalog_by_id={
                rec["applicant_id"]: rec for rec in load_applicant_catalog()
            },
            include_finalized=True,
        )
        review_metrics = compute_review_queue_metrics(queue)
        trends = get_audit_daily_trends()
    render_kpi_row(
        [
            {
                "label": "Tracked Applications",
                "value": summary["unique_applications"],
                "meta": f"{summary['completed_runs_count']} completed run(s)",
                "accent": "indigo",
            },
            {
                "label": "Manual Review Rate",
                "value": f"{summary['manual_review_rate']:.1f}%",
                "meta": f"{review_metrics['pending_reviews']} case(s) pending",
                "accent": "amber",
            },
            {
                "label": "Failed Pipeline Runs",
                "value": summary["failed_runs_count"],
                "meta": "Kept separate from completed decisions",
                "accent": "coral" if summary["failed_runs_count"] else "teal",
            },
            {
                "label": "Average Run Time",
                "value": f"{summary['avg_latency_ms']:.0f} ms",
                "meta": "Recorded pipeline execution latency",
                "accent": "teal",
            },
        ]
    )

    if not api_mode:
        trends = get_audit_daily_trends()
    left, right = st.columns([1.5, 1.0], gap="medium")
    with left:
        with st.container(border=True):
            render_section_heading(
                "Decision Trend",
                "Daily recorded outcomes. Use the audit trail to inspect supporting cases.",
            )
            if trends:
                trend_df = pd.DataFrame(trends).set_index("run_date")
                st.line_chart(
                    trend_df[["approved", "rejected", "manual_review", "failed"]],
                    height=265,
                )
            else:
                render_empty_state(
                    "No Recorded Trend Yet",
                    "Run underwriting on submitted or synthetic cases to populate performance trends.",
                )
    with right:
        with st.container(border=True):
            render_section_heading(
                "Risk Distribution",
                "Latest recorded risk categories across all audit runs.",
            )
            risk_dist = summary["risk_distribution"]
            risk_df = pd.DataFrame.from_dict(
                risk_dist, orient="index", columns=["Recorded Runs"]
            )
            st.bar_chart(risk_df, height=265)

    with st.container(border=True):
        render_section_heading(
            "Operational Exceptions",
            "Cases requiring a supervisor view because of pipeline or evidence conditions.",
        )
        exception_rows = [
            [
                item["applicant_id"],
                item["applicant_name"],
                format_compact_status(item["ai_recommendation"]),
                format_compact_status(item["risk_category"]),
                " · ".join(item["attention_triggers"]) or "Review required",
                _format_utc_short(item["submission_timestamp"]),
            ]
            for item in queue
            if item["attention_triggers"]
        ][:12]
        render_banking_table(
            headers=[
                "Application",
                "Applicant",
                "AI Result",
                "Risk",
                "Attention",
                "Updated",
            ],
            rows=exception_rows,
            pill_columns={2, 3},
            empty_message="No operational exceptions are currently recorded.",
        )
        if exception_rows and st.button(
            "Open Review Queue",
            key="portfolio_open_review_queue",
            icon=":material/gavel:",
        ):
            navigate_to("Underwriter Review Queue")
            st.rerun()


def render_controls_administration_view() -> None:
    """Render integration readiness and user access records for authorized operators."""
    auth_user = get_authenticated_ui_user()
    if auth_user is None or not can_role_access_page(
        auth_user.role, "Controls & Administration"
    ):
        st.error("Access denied: an authorized administrative session is required.")
        return

    api_mode = is_api_mode_enabled()
    client = _require_api_client() if api_mode else None
    if api_mode and client is None:
        return

    render_page_header(
        "Controls",
        "Controls & Administration",
        "Integration readiness, user access records, and governance-aware operating context.",
        breadcrumbs=["Controls", "Administration"],
    )
    t_health, t_users = st.tabs(["System Health", "User Access"])
    with t_health:
        if api_mode:
            try:
                statuses = client.get_integration_statuses()
            except ApiClientError as exc:
                render_alert_box(
                    "Integration Status Unavailable", exc.message, variant="danger"
                )
                statuses = []
        else:
            from app.integrations.registry import get_integration_statuses

            statuses = get_integration_statuses()
        render_kpi_row(
            [
                {
                    "label": "Configured",
                    "value": sum(s["status"] == "CONFIGURED" for s in statuses),
                    "meta": "Adapters with configured credentials",
                    "accent": "teal",
                },
                {
                    "label": "Sandboxed",
                    "value": sum(s["status"] == "SANDBOX" for s in statuses),
                    "meta": "Safe local prototype adapters",
                    "accent": "amber",
                },
                {
                    "label": "Disabled",
                    "value": sum(s["status"] == "DISABLED" for s in statuses),
                    "meta": "No runtime outbound calls",
                    "accent": "indigo",
                },
            ]
        )
        render_banking_table(
            headers=["Service", "Category", "Status", "Mode", "Details"],
            rows=[
                [
                    {"llm_gemini": "Gemini", "llm_groq": "Groq"}.get(
                        s["service_name"], str(s["service_name"])
                    ),
                    str(s["category"]),
                    format_compact_status(str(s["status"])),
                    str(s["mode"]),
                    str(s["details"]),
                ]
                for s in statuses
            ],
            pill_columns={2},
        )
        reasoning = next(
            (s for s in statuses if s["service_name"] == "llm_reasoning"), {}
        )
        routing = reasoning.get("metadata") or {}
        if routes := routing.get("specialist_routes"):
            st.markdown(
                f"**Provider profile · {routing.get('provider_profile', 'legacy')}**"
            )
            render_banking_table(
                headers=["Specialist", "Provider", "Model", "Readiness"],
                rows=[
                    [
                        agent.replace("_", " ").title(),
                        route.get("provider") or "—",
                        route.get("model") or "—",
                        format_compact_status(route["readiness"]),
                    ]
                    for agent, route in routes.items()
                ],
                pill_columns={3},
            )
        render_alert_box(
            "Integration Boundary",
            "These records reflect the configured local adapters. Sandboxed or disabled services do not represent external credit, KYC, LLM, or webhook calls.",
            variant="info",
        )
    with t_users:
        from app.auth.permissions import Permission, check_permission
        from app.auth.service import AuthService

        if not check_permission(auth_user.role, Permission.USER_VIEW):
            render_empty_state(
                "User Directory Restricted",
                "Your role can view operational controls but cannot inspect user access records.",
            )
        else:
            if api_mode:
                try:
                    raw_users = client.list_users()
                except ApiClientError as exc:
                    render_alert_box(
                        "User Directory Unavailable", exc.message, variant="danger"
                    )
                    raw_users = []
                users_rows = [
                    [
                        str(u.get("full_name", "")),
                        str(u.get("username", "")),
                        str(u.get("role", "")),
                        "Active" if u.get("is_active") else "Inactive",
                        "Locked" if u.get("is_locked") else "Available",
                        str(u.get("last_login_at") or "Never"),
                    ]
                    for u in raw_users
                ]
            else:
                users = AuthService().list_users()
                users_rows = [
                    [
                        u.full_name,
                        u.username,
                        u.role.value,
                        "Active" if u.is_active else "Inactive",
                        "Locked" if u.is_locked else "Available",
                        str(u.last_login_at or "Never"),
                    ]
                    for u in users
                ]
            render_section_heading(
                "User Access Directory",
                "Read-only directory. Account creation and changes remain governed by the existing FastAPI user-management API.",
            )
            render_banking_table(
                headers=[
                    "Name",
                    "Username",
                    "Role",
                    "Active",
                    "Locked",
                    "Last Sign In",
                ],
                rows=users_rows,
                pill_columns={2, 3, 4},
                empty_message="No user accounts are available.",
            )
