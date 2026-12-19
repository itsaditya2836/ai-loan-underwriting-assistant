"""Dashboard (Overview), Applications Registry, Application Workspace & Audit Trail Views."""

from __future__ import annotations

from datetime import date, datetime
from functools import partial
from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st

from app.auth.permissions import Permission, check_permission
from app.database.applications import list_submitted_applications
from app.database.audit import (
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
)
from app.schemas.applicant import Applicant
from app.schemas.review import ReviewStatus
from app.ui.api_client import (
    ApiClientError,
    build_ui_api_client,
    is_api_mode_enabled,
)
from app.ui.components import (
    attention_row_html,
    board_column_head_html,
    format_compact_status,
    format_pipeline_status_display,
    format_risk_score_display,
    glance_html,
    is_clean_awaiting_verification,
    render_alert_box,
    render_banking_table,
    render_conflicts_panel,
    render_empty_state,
    render_factor_cards,
    render_kpi_row,
    render_kv_grid,
    render_page_title,
    render_section_heading,
    status_variant_for,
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
    STATE_SELECTED_RUN_ID,
    STATE_WORKFLOW_START_IN_PROGRESS,
    can_role_access_page,
    clear_workflow_draft_thread_id,
    get_authenticated_ui_user,
    get_or_create_workflow_draft_thread_id,
    navigate_to,
    store_live_result,
    store_workflow_snapshot,
)
from app.ui.theme import tile
from app.ui.viewmodels import format_amount
from app.ui.views_home import (
    _BOARD_CARD_LIMIT,
    _BOARD_STAGES,
    _render_board_card,
    _render_quick_start,
)
from app.ui.views_results import (
    workflow_execution_summary,
)
from app.ui.workflow_progress import start_workflow_with_progress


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
        exec_resp = start_workflow_with_progress(
            client,
            applicant_id,
            thread_id=draft_tid,
            use_existing_documents=use_existing_documents,
        )
        clear_workflow_draft_thread_id(applicant_id)
        store_workflow_snapshot(applicant_id, exec_resp["thread_id"], exec_resp)
        return exec_resp
    except ApiClientError as exc:
        if exc.kind in {"conflict", "timeout"}:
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


def render_dashboard_overview(catalog: Optional[List[Dict[str, Any]]] = None) -> None:
    """Home: role-scoped counters, the work needing attention, then recent cases."""
    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None
    can_create_app = can_role_access_page(active_role, "New Application")
    first_name = (
        str(auth_user.full_name or auth_user.username).split()[0] if auth_user else ""
    )

    with st.container(key="overview_header"):
        head_left, head_right = st.columns([3.5, 1.25], vertical_alignment="bottom")
        with head_left:
            render_page_title(
                f"Welcome back, {first_name}" if first_name else "Home",
                "Cases that need you are listed first. Everything else is one click away.",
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

    if catalog is not None:
        from app.ui.pages.search import render_case_search

        render_case_search(catalog)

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

    stage_counts = {
        "awaiting_run": 0,
        "incomplete_or_failed": 0,
        "manual_review": 0,
        "ai_approved": 0,
        "human_finalized": 0,
    }
    priority_tasks: List[Dict[str, str]] = []
    # "Where your cases are": every tracked case on one board column.
    board: Dict[str, List[Dict[str, Any]]] = {k: [] for k, *_ in _BOARD_STAGES}

    def _board(
        stage: str, aid: str, rec: Dict[str, Any], line: str, tone: str, **ids: Any
    ) -> None:
        board[stage].append(
            {
                "aid": aid,
                "name": str(rec.get("name") or "Unknown"),
                "amount": rec.get("loan_amount"),
                "tenure": rec.get("loan_tenure"),
                "line": line,
                "tone": tone,
                "run_id": ids.get("run_id") or None,
                "thread_id": ids.get("thread_id") or None,
            }
        )

    for aid in sorted(tracked_ids):
        sub = next((a for a in submitted_apps if a["applicant_id"] == aid), None)
        run = latest_by_app.get(aid)
        thread = threads_by_app.get(aid)
        q_item = queue_by_app.get(aid)
        rec = catalog_map.get(aid) or sub or {}
        app_name = str(rec.get("name", "Unknown"))

        if run is None and thread is None:
            stage_counts["awaiting_run"] += 1
            _board("evaluating", aid, rec, "Waiting for the agents", "info")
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
            t_ids = {
                "run_id": thread.get("latest_run_id"),
                "thread_id": thread.get("thread_id"),
            }
            if t_rev in {ReviewStatus.APPROVED.value, ReviewStatus.REJECTED.value}:
                stage_counts["human_finalized"] += 1
                _board(
                    "decided",
                    aid,
                    rec,
                    format_compact_status(t_rev),
                    status_variant_for(t_rev),
                    **t_ids,
                )
            elif t_status == "failed":
                stage_counts["incomplete_or_failed"] += 1
                _board("attention", aid, rec, "Workflow failed", "danger", **t_ids)
                priority_tasks.append(
                    {
                        "applicant_id": aid,
                        "name": app_name,
                        "badge": "Workflow Failed",
                        "reason": "The agent workflow stopped before a decision. Open the case to re-run or triage it.",
                        "target_page": "Application Details",
                        "run_id": str(thread.get("latest_run_id") or ""),
                        "thread_id": str(thread.get("thread_id") or ""),
                        "cta": "Triage",
                        "priority": "0",
                    }
                )
            else:
                stage_counts["manual_review"] += 1
                if t_status == "awaiting_human_review":
                    _board(
                        "underwriter",
                        aid,
                        rec,
                        "Paused for human review",
                        "neutral",
                        **t_ids,
                    )
                else:
                    _board(
                        "evaluating",
                        aid,
                        rec,
                        f"Agents: {format_compact_status(t_status) or 'running'}",
                        "info",
                        **t_ids,
                    )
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
                        "reason": (
                            "The agents finished and paused the case for an "
                            "underwriter's review."
                            if t_status == "awaiting_human_review"
                            else f"Workflow {format_compact_status(t_status).lower()}; "
                            f"review {format_compact_status(t_rev).lower()}."
                        ),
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
        r_ids = {
            "run_id": run.get("run_id"),
            "thread_id": (thread or {}).get("thread_id"),
        }
        if is_final:
            stage_counts["human_finalized"] += 1
            _board(
                "decided",
                aid,
                rec,
                format_compact_status(hum_status),
                status_variant_for(hum_status),
                **r_ids,
            )
        elif pipe_status == "FAILED":
            stage_counts["incomplete_or_failed"] += 1
            _board("attention", aid, rec, "Evaluation failed", "danger", **r_ids)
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
            _board(
                "attention",
                aid,
                rec,
                (
                    f"{docs_missing} document(s) missing"
                    if docs_missing > 0
                    else "Partial evaluation"
                ),
                "danger" if docs_missing > 0 else "warning",
                **r_ids,
            )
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
            _board("underwriter", aid, rec, "AI: Approve", "success", **r_ids)
        else:
            stage_counts["manual_review"] += 1
            _board(
                "underwriter",
                aid,
                rec,
                f"AI: {format_compact_status(ai_rec)}",
                status_variant_for(ai_rec),
                **r_ids,
            )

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
                        "cta": (
                            "Review"
                            if rev_target == "Underwriter Review Queue"
                            else "Open"
                        ),
                        "priority": "3" if ai_rec == "APPROVE" else "2",
                    }
                )

    priority_tasks.sort(key=lambda t: (t["priority"], t["applicant_id"]))

    attn_col, quick_col = st.columns([7, 5], gap="small")
    with attn_col, tile(key="priority_tasks"):
        render_section_heading(
            "Needs attention",
            (
                f"{len(priority_tasks)} case(s) wait on a person"
                if priority_tasks
                else "Nothing waits on you right now"
            ),
        )
        if not priority_tasks:
            render_empty_state(
                "All clear",
                "No applications currently await verification, triage, or human review.",
            )
        else:

            def _task_row(idx: int, task: Dict[str, str]) -> None:
                with st.container(key=f"priority_task_{idx}"):
                    c_info, c_btn = st.columns([4.0, 1.2], vertical_alignment="center")
                    with c_info:
                        st.markdown(
                            attention_row_html(
                                task["name"],
                                task["applicant_id"],
                                task["badge"],
                                task["reason"],
                            ),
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

            for idx, task in enumerate(priority_tasks[:3]):
                _task_row(idx, task)
            if len(priority_tasks) > 3:
                with st.expander(f"Show {len(priority_tasks) - 3} more"):
                    for idx, task in enumerate(priority_tasks[3:], start=3):
                        _task_row(idx, task)

    with quick_col:
        _render_quick_start(active_role, pending_human, review_metrics)
        st.markdown(
            glance_html(
                [
                    ("Applications", total_tracked, f"{len(submitted_apps)} submitted"),
                    (
                        "Evaluated",
                        metrics["evaluated_completed_applications"],
                        "latest completed run",
                    ),
                    (
                        "Awaiting review",
                        pending_human,
                        f"{review_metrics['pending_reviews']} unclaimed",
                    ),
                    (
                        "Human approvals",
                        human_approved,
                        f"{ai_approved} AI approve",
                    ),
                ]
            ),
            unsafe_allow_html=True,
        )

    # ------------------------------------------------------------------
    # Where your cases are: one board column per stage
    # ------------------------------------------------------------------
    with tile(key="case_board"):
        b_head, b_cta = st.columns([4, 1], vertical_alignment="center")
        with b_head:
            render_section_heading(
                "Where your cases are",
                f"{total_tracked} tracked case(s) by stage. Open one to see its detail.",
            )
        with b_cta:
            if st.button(
                "View all",
                type="tertiary",
                icon=":material/arrow_forward:",
                key="dash_view_all_apps",
                width="stretch",
            ):
                navigate_to("Applications")
                st.rerun()
        cols = st.columns(len(_BOARD_STAGES), gap="small")
        for col, (stage, title, sub, dot) in zip(cols, _BOARD_STAGES):
            cards = board[stage]
            with col, st.container(key=f"home_col_{stage}"):
                st.markdown(
                    board_column_head_html(title, sub, len(cards), dot),
                    unsafe_allow_html=True,
                )
                if not cards:
                    st.markdown(
                        '<div class="home-board-empty">No cases</div>',
                        unsafe_allow_html=True,
                    )
                for card in cards[:_BOARD_CARD_LIMIT]:
                    _render_board_card(card)
                if len(cards) > _BOARD_CARD_LIMIT:
                    st.markdown(
                        f'<div class="home-board-more">+{len(cards) - _BOARD_CARD_LIMIT} more '
                        "in Applications</div>",
                        unsafe_allow_html=True,
                    )
        st.caption(
            f"Human decisions recorded: {human_approved} approved · "
            f"{review_metrics['rejected_by_underwriter']} rejected · "
            f"{ai_approved} AI recommended approve · "
            f"{metrics['evaluated_completed_applications']} evaluated"
            + (
                f" · {failed_excluded} failed run(s) excluded"
                if failed_excluded
                else ""
            )
            + f" · avg pipeline latency {audit_sum['avg_latency_ms']:.0f} ms"
        )


def render_applications_directory_view() -> None:
    """Render filterable applications registry backed by SQLite & catalog."""
    auth_user = get_authenticated_ui_user()
    role_value = str(getattr(getattr(auth_user, "role", None), "value", "") or "")
    render_page_title(
        "My cases" if role_value == "loan_officer" else "Applications",
        "Every application you can access, where it is now, and who has the next step.",
    )
    pills_slot = st.container()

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

    f1, f2, f3, f4, f5 = st.columns(
        [2.2, 1, 1.1, 1.1, 0.8], vertical_alignment="bottom"
    )
    search_ref = (
        f1.text_input(
            "Search",
            value="",
            key="apps_search_ref",
            placeholder="Application ID or applicant name",
            icon=":material/search:",
        )
        .strip()
        .lower()
    )
    src_filter = f2.selectbox(
        "Source",
        options=["ALL", "submitted", "synthetic"],
        format_func=lambda v: "All sources" if v == "ALL" else v.title(),
        key="apps_source_filter",
    )
    dec_filter = f3.selectbox(
        "AI recommendation",
        options=["ALL", "NOT_EVALUATED", "APPROVE", "REJECT", "MANUAL_REVIEW"],
        format_func=lambda v: "Any" if v == "ALL" else format_compact_status(v),
        key="apps_dec_filter",
    )
    pipe_filter = f4.selectbox(
        "Run status",
        options=["ALL", "SUCCESS", "PARTIAL_SUCCESS", "FAILED"],
        format_func=lambda v: "Any" if v == "ALL" else format_compact_status(v),
        key="apps_pipe_filter",
    )
    with f5.popover("Filters", icon=":material/tune:", width="stretch"):
        use_dates = st.checkbox(
            "Filter by latest run date", value=False, key="apps_use_dates"
        )
        start_d = (
            st.date_input("From", value=date(2026, 1, 1), key="apps_start_date")
            if use_dates
            else None
        )
        end_d = (
            st.date_input("To", value=datetime.now().date(), key="apps_end_date")
            if use_dates
            else None
        )
        page_size = st.selectbox(
            "Rows to show",
            options=[20, 50, 100, 200],
            index=0,
            key="apps_page_limit",
        )

    rows: List[List[Any]] = []
    row_stages: List[str] = []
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
            stage, progress, next_step = _case_stage(
                latest,
                str((thread or {}).get("workflow_status") or "").lower(),
                hum_dec_raw,
            )
            row_stages.append(stage)
            rows.append(
                [
                    aid,
                    name,
                    format_amount(rec.get("loan_amount")),
                    progress,
                    stage,
                    next_step,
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
            stage, progress, next_step = _case_stage(
                latest, "", case_rev.get("human_decision") if latest else None
            )
            row_stages.append(stage)
            rows.append(
                [
                    aid,
                    name,
                    format_amount(rec.get("loan_amount")),
                    progress,
                    stage,
                    next_step,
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

    counts = {stage: row_stages.count(stage) for stage in _STAGE_ORDER}
    with pills_slot:
        stage_pick = st.pills(
            "Stage",
            options=["All", *_STAGE_ORDER],
            format_func=lambda v: (
                f"All {len(rows)}" if v == "All" else f"{v} {counts.get(v, 0)}"
            ),
            default="All",
            key="apps_stage_pills",
            label_visibility="collapsed",
        )
    if stage_pick and stage_pick != "All":
        keep = [i for i, stage in enumerate(row_stages) if stage == stage_pick]
        rows = [rows[i] for i in keep]
        matching_ids = [r[0] for r in rows]

    if not rows:
        render_empty_state(
            "No Matching Applications",
            "No applications match your active search or status filters.",
        )
        return

    headers = (
        [
            "ID",
            "Applicant",
            "Loan amount",
            "Progress",
            "Stage",
            "Next step",
            "AI recommendation",
            "Risk",
            "Workflow",
            "Human review",
            "Final decision",
            "Updated",
        ]
        if api_mode
        else [
            "ID",
            "Applicant",
            "Loan amount",
            "Progress",
            "Stage",
            "Next step",
            "AI recommendation",
            "Risk",
            "Human review",
            "Final decision",
            "Updated",
        ]
    )
    shown = rows[:page_size]
    # A fresh key per visit, so a row opened earlier is not still selected.
    table_key = f"apps_table_{st.session_state.get('_apps_table_nonce', 0)}"
    st.session_state["_apps_table_ids"] = [r[0] for r in shown]
    st.session_state["_apps_table_runs"] = {
        aid: (runs_by_app.get(aid) or [{}])[0].get("run_id") for aid in matching_ids
    }
    st.session_state["_apps_table_threads"] = {
        aid: (threads_by_app.get(aid) or {}).get("thread_id") for aid in matching_ids
    }
    st.caption(
        f"Showing {len(shown)} of {len(rows)} application(s). "
        "Select a row to open the case."
    )
    st.dataframe(
        pd.DataFrame(shown, columns=headers),
        hide_index=True,
        width="stretch",
        height=min(38 + 35 * len(shown), 720),
        on_select=partial(_open_selected_application, table_key),
        selection_mode="single-row",
        key=table_key,
        column_config={
            "ID": st.column_config.TextColumn(width="small"),
            "Loan amount": st.column_config.TextColumn(width="medium"),
            "Progress": st.column_config.ProgressColumn(
                "Progress",
                min_value=0,
                max_value=5,
                format="%d of 5",
                width="small",
                help="Application, documents, evaluation, human review, decision",
            ),
        },
    )


# Where a case is, in the order a case moves.
_STAGE_ORDER = (
    "Not evaluated",
    "Evaluating",
    "Needs attention",
    "With underwriter",
    "Decided",
)


def _case_stage(
    latest: Optional[Dict[str, Any]],
    workflow_status: str,
    human_decision: Optional[str],
) -> tuple[str, int, str]:
    """Return (stage, steps done of 5, next step) for an Applications row."""
    decision = str(human_decision or "").upper()
    if decision.startswith("APPROV") or decision.startswith("REJECT"):
        closed = "approved" if decision.startswith("APPROV") else "rejected"
        return "Decided", 5, f"Closed · {closed}"
    if workflow_status in {"human_reviewed", "completed"}:
        return "Decided", 5, "Closed · decision recorded"
    if workflow_status in {"running", "queued", "in_progress", "started"}:
        return "Evaluating", 2, "Agents: evaluating"
    if latest is None:
        if workflow_status == "awaiting_human_review":
            return "With underwriter", 3, "Underwriter: claim and review"
        if workflow_status == "failed":
            return "Needs attention", 2, "Re-run or triage the workflow"
        return "Not evaluated", 1, "Run the evaluation"
    pipe = str(latest.get("pipeline_status") or "").upper()
    if pipe == "FAILED":
        return "Needs attention", 2, "Re-run or triage the evaluation"
    if int(latest.get("documents_missing_count") or 0) > 0:
        return "Needs attention", 2, "Upload the missing documents"
    return "With underwriter", 3, "Underwriter: claim and review"


def _open_selected_application(table_key: str) -> None:
    """Row-click handler for the Applications table: open that case."""
    event = st.session_state.get(table_key)
    selected = list(getattr(getattr(event, "selection", None), "rows", None) or [])
    if not selected and isinstance(event, dict):
        selected = list((event.get("selection") or {}).get("rows") or [])
    ids = st.session_state.get("_apps_table_ids") or []
    if not selected or selected[0] >= len(ids):
        return
    aid = ids[selected[0]]
    st.session_state["_apps_table_nonce"] = (
        int(st.session_state.get("_apps_table_nonce", 0)) + 1
    )
    navigate_to(
        "Application Details",
        applicant_id=aid,
        run_id=(st.session_state.get("_apps_table_runs") or {}).get(aid),
        thread_id=(st.session_state.get("_apps_table_threads") or {}).get(aid),
    )


def render_audit_history_view(*, embedded: bool = False) -> None:
    """Render immutable, read-only SQLite AI & Human Review Audit Trail."""
    if not embedded:
        render_page_title(
            "Audit trail",
            "Append-only record of AI evaluation runs and human review events.",
        )

    with tile():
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
        with tile():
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

    with tile():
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
            ("Evidence agreement", f"{float(run['decision_confidence']):.1f}%"),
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


def render_portfolio_view(*, embedded: bool = False) -> None:
    """Render a supervisor portfolio view using only recorded audit and review data."""
    auth_user = get_authenticated_ui_user()
    if auth_user is not None and not can_role_access_page(auth_user.role, "Portfolio"):
        st.error(
            "Access denied: your role is not authorized to view portfolio analytics."
        )
        return

    if not embedded:
        render_page_title(
            "Portfolio",
            "Recorded underwriting outcomes, review workload and exceptions.",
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
        with tile():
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
        with tile():
            render_section_heading(
                "Risk Distribution",
                "Latest recorded risk categories across all audit runs.",
            )
            risk_dist = summary["risk_distribution"]
            risk_df = pd.DataFrame.from_dict(
                risk_dist, orient="index", columns=["Recorded Runs"]
            )
            st.bar_chart(risk_df, height=265)

    with tile():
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

    render_page_title(
        "Administration",
        "Integration readiness and user access.",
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
