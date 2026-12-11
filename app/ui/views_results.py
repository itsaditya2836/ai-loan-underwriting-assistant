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
from app.database.audit import get_applicant_run_history
from app.document_processing.pdf_reader import PDFReader
from app.document_processing.security import sanitize_processing_error
from app.review.service import get_case_review_summary
from app.schemas.applicant import Applicant, DocumentPackageResult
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
    format_structured_conflicts,
    render_alert_box,
    render_banking_table,
    render_case_context_bar,
    render_empty_state,
    render_kpi_row,
    render_kv_grid,
    render_page_header,
    render_section_heading,
    render_status_pill,
)
from app.ui.results_context import (  # noqa: F401  (re-exported, audit F-22)
    _context_from_db_record,
    _context_from_models,
    _context_from_workflow_state,
    _has_saved_reference_issue,
    _normalize_view_context,
    workflow_ctx_to_run_record,
    workflow_execution_summary,
)
from app.ui.results_panels import (  # noqa: F401  (re-exported, audit F-22)
    _render_evaluation_details,
    _render_workflow_hybrid_panel,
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
    get_or_create_workflow_draft_thread_id,
    navigate_to,
    navigate_to_case_review,
    queue_existing_applicant_for_intake,
    store_live_result,
    store_workflow_snapshot,
)
from app.ui.workflow_progress import (
    start_workflow_with_progress,
    workflow_error_message,
)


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
                    wf_resp = start_workflow_with_progress(
                        api_client,
                        chosen_id,
                        thread_id=new_tid,
                        use_existing_documents=docs_available,
                    )
                    clear_workflow_draft_thread_id(chosen_id)
                    store_workflow_snapshot(chosen_id, wf_resp["thread_id"], wf_resp)
                    st.rerun()
                except ApiClientError as exc:
                    if exc.kind in {"conflict", "timeout"}:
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
                        title, message = workflow_error_message(exc)
                        render_alert_box(title, message, variant="danger")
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

    if ctx.get("in_progress"):
        render_alert_box(
            "Evaluation in progress",
            "Agent results appear here when the evaluation finishes.",
            variant="info",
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
                            ("Evidence agreement", f"{clf_conf:.1f}%"),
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
