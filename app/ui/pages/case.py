"""Case page: one screen per application.

Layout (progressive disclosure):
1. Case header: ID, applicant, request facts, status chips, one primary
   action and a short "More" menu.
2. Stage path: Application, Documents, Evaluation, Human review, Decision.
3. Decision summary: AI recommendation and the human decision side by side
   (never merged), the top reasons and a one-line flag summary.
4. Tabs: Summary, Documents, Analysis, Review, Activity. Technical detail
   sits inside closed expanders within those tabs.

All statuses come from ``app.ui.viewmodels``; data loading and actions reuse
the existing services and API client, so backend rules (maker-checker, human
review, fail-closed API mode) are unchanged.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import streamlit as st

from app.auth.permissions import Permission, check_permission
from app.database.audit import get_applicant_run_history
from app.review.override import is_ai_override
from app.review.service import get_case_review_summary, record_additional_info_return
from app.schemas.applicant import Applicant
from app.schemas.review import ReviewStatus
from app.ui.api_client import ApiClientError, build_ui_api_client, is_api_mode_enabled
from app.ui.case_tools import (
    render_document_viewer,
    render_override_panel,
    render_report_button,
    render_verdict_explainer,
    render_what_if,
)
from app.ui.components import (
    _esc,
    checks_html,
    chip,
    documentary_divergence,
    format_compact_status,
    format_pipeline_status_display,
    format_risk_score_display,
    render_alert_box,
    render_banking_table,
    render_empty_state,
    render_factor_cards,
    render_human_vs_ai_summary_panel,
    render_stage_path,
    risk_explanation_rows,
    risk_gauge_html,
)
from app.ui.services import (
    get_applicant_record,
    has_physical_document_package,
    load_applicant_catalog,
    submit_application_and_underwrite,
)
from app.ui.state import (
    CASE_TABS,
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
    queue_existing_applicant_for_intake,
    store_live_result,
    store_workflow_snapshot,
)
from app.ui.theme import tile
from app.ui.viewmodels import (
    CaseView,
    Permissions,
    ai_advisory_note,
    ai_summary_view,
    applicant_facts,
    bento_figures,
    build_case_view,
    count_rules,
    credited_positive_factors,
    first_items,
    foir_breakdown,
    format_amount,
    policy_checks,
    reason_headline,
    summary_parts,
    summary_strip,
    top_reasons,
)
from app.ui.views_results import (
    _context_from_db_record,
    _context_from_workflow_state,
    _normalize_view_context,
    render_document_review_view,
    render_underwriting_results_view,
    workflow_execution_summary,
)
from app.ui.workflow_progress import (
    start_workflow_with_progress,
    workflow_error_message,
)

_CASE_TAB_KEY = "_ui_case_default_tab"


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------


# Shared with the Underwriting Results view, which used the same notice.
_NOTICE_KEY = "_ui_results_workflow_notice"


def _merge_thread_summary(
    case_summary: Dict[str, Any],
    thread_state: Optional[Dict[str, Any]],
    application_id: str,
    fallback_run: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Fill gaps in the API review summary from the live workflow thread."""
    if case_summary and not (
        thread_state is not None
        and case_summary.get("ai_recommendation") in {None, "", "NOT_EVALUATED"}
    ):
        return case_summary
    t_sum = (thread_state or {}).get("state_summary") or {}
    t_meta = (thread_state or {}).get("thread") or {}
    existing = case_summary or {}
    return {
        "application_id": application_id,
        "source_run_id": existing.get("source_run_id")
        or (fallback_run or {}).get("run_id")
        or t_meta.get("latest_run_id"),
        "ai_recommendation": t_sum.get("recommendation")
        or (fallback_run or {}).get("recommendation")
        or "NOT_EVALUATED",
        "human_review_status": (
            existing.get("human_review_status")
            if existing.get("human_review_status") not in {None, "", "PENDING"}
            else (t_meta.get("human_review_status") or ReviewStatus.PENDING.value)
        ),
        "human_decision": existing.get("human_decision"),
        "latest_review": existing.get("latest_review"),
        "application_review_history": list(
            existing.get("application_review_history") or []
        ),
    }


def _load_case(
    chosen_id: str, client: Any, record: Dict[str, Any], role: Any
) -> Dict[str, Any]:
    """Load everything the case page needs, in local or API mode."""
    api_mode = client is not None
    selected_run_id = st.session_state.get(STATE_SELECTED_RUN_ID)
    thread_state: Optional[Dict[str, Any]] = None
    active_tid: Optional[str] = None
    provenance_issue = False

    if api_mode:
        threads = client.list_threads(application_id=chosen_id, limit=25).get(
            "threads", []
        )
        preferred = st.session_state.get(STATE_SELECTED_THREAD_ID)
        matched = next(
            (t for t in threads if t.get("thread_id") == preferred),
            threads[0] if threads else None,
        )
        if matched is not None:
            active_tid = matched["thread_id"]
            st.session_state[STATE_SELECTED_THREAD_ID] = active_tid
            try:
                thread_state = client.get_thread_state(active_tid)
                store_workflow_snapshot(chosen_id, active_tid, thread_state)
            except ApiClientError:
                thread_state = None
        else:
            st.session_state[STATE_SELECTED_THREAD_ID] = None
        history = client.list_audit_runs(application_id=chosen_id, limit=50)

        ctx: Optional[Dict[str, Any]] = None
        run_ids = [r.get("run_id") for r in history if r.get("run_id")]
        target = (
            selected_run_id
            if selected_run_id in run_ids
            else (run_ids[0] if run_ids else None)
        )
        if target:
            try:
                ctx = _context_from_db_record(client.get_audit_run(target))
            except ApiClientError:
                ctx = None
        if thread_state is not None:
            t_meta = thread_state.get("thread") or {}
            t_sum = thread_state.get("state_summary") or {}
            newer_in_thread = bool(
                int(t_sum.get("reprocessed_documents_count") or 0)
                or int(t_sum.get("unincorporated_supplementary_count") or 0)
                or (
                    t_meta.get("latest_run_id")
                    and target != t_meta.get("latest_run_id")
                )
            )
            # A decided run also has an audit row, but that row is a compact copy
            # without attributions or document-based figures.
            same_run = bool(target) and target == t_meta.get("latest_run_id")
            if (
                ctx is None
                or same_run
                or (newer_in_thread and target == (run_ids[0] if run_ids else None))
            ):
                ctx = _context_from_workflow_state(thread_state)

        can_view_rev = role is not None and (
            check_permission(role, Permission.REVIEW_VIEW_ASSIGNED)
            or check_permission(role, Permission.REVIEW_VIEW_ALL)
            or check_permission(role, Permission.AUDIT_VIEW_ALL)
        )
        case_summary: Dict[str, Any] = {}
        if can_view_rev:
            try:
                case_summary = client.get_case_review_summary(
                    chosen_id, run_id=(ctx or {}).get("run_id")
                )
            except ApiClientError:
                case_summary = {}
        case_summary = _merge_thread_summary(
            case_summary, thread_state, chosen_id, history[0] if history else None
        )
        if record.get("source") == "synthetic" and not history:
            try:
                provenance_issue = any(
                    row.get("integrity_status") in {"UNRECOGNIZED", "UNSAFE", "MISSING"}
                    for row in client.list_documents(chosen_id)
                )
            except ApiClientError:
                provenance_issue = True
    else:
        history = get_applicant_run_history(chosen_id)
        ctx = _normalize_view_context(chosen_id, selected_run_id)
        case_summary = get_case_review_summary(
            chosen_id, run_id=(ctx or {}).get("run_id")
        )

    execution_status = None
    if thread_state is not None:
        case_summary.update(workflow_execution_summary(thread_state))
        execution_status = case_summary.get("execution_status")
    live_review = None
    if thread_state is not None:
        live_review = (thread_state.get("thread") or {}).get("human_review_status")

    return {
        "history": history,
        "ctx": ctx,
        "case_summary": case_summary,
        "thread_state": thread_state,
        "thread_id": active_tid,
        "provenance_issue": provenance_issue,
        "execution_status": execution_status,
        "live_review_status": live_review,
    }


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


def _run_evaluation(client: Any, chosen_id: str, record: Dict[str, Any]) -> None:
    """Start an evaluation through the API or the local pipeline."""
    if client is not None:
        if st.session_state.get(STATE_WORKFLOW_START_IN_PROGRESS, False):
            return
        st.session_state[STATE_WORKFLOW_START_IN_PROGRESS] = True
        try:
            clear_workflow_draft_thread_id(chosen_id)
            new_tid = get_or_create_workflow_draft_thread_id(chosen_id)
            docs = bool(record.get("uploaded_files"))
            if not docs:
                try:
                    docs = bool(client.list_documents(chosen_id))
                except ApiClientError:
                    docs = False
            resp = start_workflow_with_progress(
                client, chosen_id, thread_id=new_tid, use_existing_documents=docs
            )
            clear_workflow_draft_thread_id(chosen_id)
            store_workflow_snapshot(chosen_id, resp["thread_id"], resp)
            st.rerun()
        except ApiClientError as exc:
            if exc.kind not in {"conflict", "timeout"}:
                title, message = workflow_error_message(exc)
                render_alert_box(title, message, variant="danger")
                return
            # 409: an evaluation is already running for this case. Show it
            # instead of starting a duplicate. A read timeout means the request
            # reached the server, which keeps evaluating after the browser stops
            # waiting, so it is shown the same way rather than as an error.
            notice = (
                "The evaluation is still running on the server. This page "
                "updates when it finishes."
                if exc.kind == "timeout"
                else "Showing the evaluation already in progress."
            )
            try:
                rows = client.list_threads(application_id=chosen_id, limit=5).get(
                    "threads", []
                )
                if rows:
                    tid = rows[0]["thread_id"]
                    store_workflow_snapshot(
                        chosen_id, tid, client.get_thread_state(tid)
                    )
                    st.session_state[_NOTICE_KEY] = notice
                    st.rerun()
            except ApiClientError:
                pass
            st.warning(exc.message)
        finally:
            st.session_state[STATE_WORKFLOW_START_IN_PROGRESS] = False
        return
    auth_user = get_authenticated_ui_user()
    try:
        with st.spinner(f"Running underwriting for {chosen_id}…"):
            out = submit_application_and_underwrite(
                applicant=Applicant.model_validate(record),
                staged_uploads=[],
                use_existing_package_if_empty=has_physical_document_package(chosen_id),
                allow_duplicate=True,
                submitted_by_user_id=auth_user.user_id if auth_user else None,
                submitted_by_username=auth_user.username if auth_user else None,
                submitted_by_role=auth_user.role.value if auth_user else None,
            )
        store_live_result(chosen_id, out)
        st.session_state[STATE_SELECTED_RUN_ID] = None
        st.rerun()
    except Exception as exc:  # surfaced to the user, pipeline fails closed
        st.error(f"Underwriting run failed safely: {exc}")


def _open_tab(chosen_id: str, tab: str) -> None:
    st.session_state[_CASE_TAB_KEY] = (chosen_id, tab)
    st.rerun()


def _do_next_action(
    view: CaseView, client: Any, record: Dict[str, Any], loaded: Dict[str, Any]
) -> None:
    kind = view.next_action.kind
    chosen_id = view.application_id
    if kind == "RUN":
        _run_evaluation(client, chosen_id, record)
    elif kind == "GOTO_DOCS":
        _open_tab(chosen_id, "Documents")
    elif kind == "GOTO_REVIEW_TAB":
        _open_tab(chosen_id, "Review")
    elif kind == "OPEN_WORKBENCH":
        navigate_to(
            "Underwriter Review Queue",
            applicant_id=chosen_id,
            run_id=(loaded["ctx"] or {}).get("run_id"),
            thread_id=loaded["thread_id"],
        )
        st.rerun()


# ---------------------------------------------------------------------------
# Header and decision summary
# ---------------------------------------------------------------------------


def _render_header(
    view: CaseView,
    client: Any,
    record: Dict[str, Any],
    loaded: Dict[str, Any],
    role: Any,
) -> None:
    if st.button(
        "Applications",
        key="case_back_to_list",
        type="tertiary",
        icon=":material/arrow_back:",
    ):
        navigate_to("Applications")
        st.rerun()

    left, right = st.columns([3.2, 1.4], vertical_alignment="bottom")
    with left:
        # The applicant's name and request sit in the hero tile below; the
        # header keeps the case id and status so every tab shows them.
        # One status label: the review state only adds something once a
        # reviewer has acted (the stage path already shows "Human review").
        chips = chip(view.progress_label, view.progress_variant)
        if view.review_status not in {"", "PENDING", "NOT_REQUIRED"}:
            chips += chip(view.review_label, view.review_variant)
        st.markdown(
            f'<div class="bank-case-head"><div>'
            f'<div class="bank-crumbs">Case <b>{_esc(view.application_id)}</b></div>'
            f'<div class="bank-chips">{chips}</div></div></div>',
            unsafe_allow_html=True,
        )
    with right:
        perms = Permissions.for_role(role)
        b1, b2 = st.columns([2.2, 1.0])
        with b1:
            action = view.next_action
            if action.kind != "NONE":
                if st.button(
                    action.label,
                    key="case_next_action",
                    type="primary",
                    width="stretch",
                ):
                    _do_next_action(view, client, record, loaded)
            else:
                st.markdown(
                    f'<div class="bank-sub" style="text-align:right">{_esc(action.note)}</div>',
                    unsafe_allow_html=True,
                )
        with b2:
            with st.popover("More", width="stretch"):
                ran_any = False
                if view.evaluated and not view.in_progress and loaded["ctx"]:
                    ran_any = True
                    render_report_button(
                        record,
                        loaded["ctx"],
                        loaded["case_summary"],
                        get_authenticated_ui_user(),
                        key="case_menu_report",
                    )
                if (
                    perms.can_initiate
                    and view.evaluated
                    and view.next_action.kind != "RUN"
                    and not loaded["provenance_issue"]
                ):
                    ran_any = True
                    if st.button(
                        "Re-run evaluation",
                        key="case_menu_rerun",
                        width="stretch",
                        icon=":material/refresh:",
                    ):
                        _run_evaluation(client, view.application_id, record)
                if can_role_access_page(role, "New Application") and client is None:
                    ran_any = True
                    if st.button(
                        "Upload documents",
                        key="case_menu_upload",
                        width="stretch",
                        icon=":material/upload_file:",
                    ):
                        queue_existing_applicant_for_intake(record)
                        navigate_to("New Application", applicant_id=view.application_id)
                        st.rerun()
                if can_role_access_page(role, "Underwriter Review Queue"):
                    ran_any = True
                    if st.button(
                        "Open in review queue",
                        key="case_menu_queue",
                        width="stretch",
                        icon=":material/inbox:",
                    ):
                        navigate_to(
                            "Underwriter Review Queue",
                            applicant_id=view.application_id,
                            run_id=(loaded["ctx"] or {}).get("run_id"),
                            thread_id=loaded["thread_id"],
                        )
                        st.rerun()
                if can_role_access_page(role, "Audit History"):
                    ran_any = True
                    if st.button(
                        "Audit trail",
                        key="case_menu_audit",
                        width="stretch",
                        icon=":material/history:",
                    ):
                        navigate_to("Audit History", applicant_id=view.application_id)
                        st.rerun()
                if not ran_any:
                    st.caption("No other actions for your role.")
        if action.kind != "NONE" and action.note:
            st.caption(action.note)

    render_stage_path(view.stages)


def _initials(name: str) -> str:
    parts = [p for p in str(name or "").split() if p[:1].isalpha()]
    return ("".join(p[0] for p in parts[:2]) or "?").upper()


def _reason_lines_html(rows: List[Any]) -> str:
    """One plain line per reason; the full sentence and the codes open on click."""
    items = "".join(
        f"<details><summary><span>{_esc(reason_headline(text))}</span></summary>"
        f'<div class="bank-sub">{_esc(text)}'
        f'<div class="bank-reason-code"><code>{_esc(code)}</code></div></div></details>'
        for code, text in rows
    )
    return f'<div class="bank-reason-lines">{items}</div>'


def _hero_html(view: CaseView) -> str:
    """Black hero tile: who, what they asked for, and the AI's suggestion."""
    pills = "".join(
        f"<span>{_esc(v.title() if v.isupper() else v)}</span>" for _, v in view.meta
    )
    text, tone = view.flag_summary
    lines = [p.strip().rstrip(".") for p in text.split(";") if p.strip()]
    if view.in_progress:
        rec_label, rec_tone, side = "Evaluating…", "info", "Agents are running"
    elif not view.evaluated:
        rec_label, rec_tone, side = "Not evaluated", "neutral", "Run the evaluation"
    else:
        rec_label, rec_tone = view.ai_label, view.ai_variant
        side = (
            "No flags"
            if tone == "ok"
            else f"{len(lines)} finding" + ("" if len(lines) == 1 else "s")
        )
    conf = (
        f" · evidence agreement {view.ai_confidence:.0f}%"
        if view.ai_confidence is not None and view.evaluated and not view.in_progress
        else ""
    )
    return (
        f'<div class="bento-hero tone-{_esc(rec_tone or "neutral")}">'
        '<div class="bento-hero-top">'
        f'<div class="bento-avatar" aria-hidden="true">{_esc(_initials(view.applicant_name))}</div>'
        f'<div><div class="bento-name" role="heading" aria-level="1">{_esc(view.applicant_name)}</div>'
        f'<div class="bento-name-sub">{_esc(view.application_id)}</div></div></div>'
        f'<div class="bento-pills">{pills}</div>'
        f'<div class="bento-rec {_esc(rec_tone)}"><div>'
        f'<div class="bento-rec-label">AI recommendation · advisory{_esc(conf)}</div>'
        f'<div class="bento-rec-value">{_esc(rec_label)}</div></div>'
        f'<div class="bento-rec-side">{_esc(side)}</div></div>'
        "</div>"
    )


def _policy_tile_html(view: CaseView, policy: Dict[str, Any]) -> str:
    if view.in_progress or not view.evaluated:
        return (
            '<div class="bento-tile"><div class="bento-tile-label">Policy checks</div>'
            '<div class="bento-big">—</div><div class="bento-sub">'
            f"{'Evaluating…' if view.in_progress else 'Not evaluated'}</div></div>"
        )
    status = str(policy["status"] or "")
    tone = {"ELIGIBLE": "green", "NOT_ELIGIBLE": "rose"}.get(status.upper(), "peach")
    return (
        f'<div class="bento-tile {tone}"><div class="bento-tile-label">Policy checks</div>'
        f'<div class="bento-big">{_esc(format_compact_status(status))}</div>'
        f'<div class="bento-sub">{_esc(policy["sub"])}</div></div>'
    )


def _foir_tile_html(view: CaseView, foir: Optional[Dict[str, Any]]) -> str:
    head = '<div class="bento-tile-label"><span>Post-loan FOIR</span>'
    if view.in_progress or not view.evaluated or not foir:
        return (
            f'<div class="bento-tile">{head}</div>'
            '<div class="bento-big">—</div><div class="bento-sub">'
            "All EMIs including this loan, over monthly income</div></div>"
        )
    value, cap = float(foir["value"]), float(foir["cap"])
    form = foir.get("form")
    top = max([100.0, value + 8] + ([float(form) + 8] if form is not None else []))
    top = float(int((top + 9.999) // 10 * 10))
    colour = (
        "var(--bank-danger-fg)"
        if foir["over_cap"]
        else (
            "var(--bank-warning-fg)" if value > cap * 0.85 else "var(--bank-success-fg)"
        )
    )
    sub = "On documents" if foir["on_documents"] else "On form figures"
    form_marker = ""
    if foir["on_documents"] and form is not None:
        sub += f" · form said {float(form):.1f}%"
        form_marker = (
            f'<i class="form" style="left:{min(float(form), top) / top * 100:.1f}%" '
            'title="Form figure"></i>'
        )
    return (
        f'<div class="bento-tile">{head}<span>cap {cap:.0f}%</span></div>'
        f'<div class="bento-big" style="color:{colour}">{value:.1f}%</div>'
        f'<div class="foir-scale"><span style="width:{min(value, top) / top * 100:.1f}%;background:{colour}"></span>'
        f'<i style="left:{cap / top * 100:.1f}%" title="Cap"></i>{form_marker}</div>'
        f'<div class="foir-ticks"><span>0%</span><span>cap {cap:.0f}%</span><span>{top:.0f}%</span></div>'
        f'<div class="bento-sub">{_esc(sub)}</div></div>'
    )


def _income_tile_html(breakdown: Optional[Dict[str, Any]], tenure: Any) -> str:
    """Where the monthly income goes, and requested amount against capacity."""
    if not breakdown:
        return ""
    stack = "".join(
        f'<span style="width:{seg["pct"]}%;background:{seg["colour"]}" title="{_esc(seg["label"])}"></span>'
        for seg in breakdown["segments"]
    )
    rows = []
    for seg in breakdown["segments"]:
        label = seg["label"]
        if label == "New EMI" and tenure:
            label = f"New EMI · {tenure} months"
        value_colour = (
            "var(--bank-danger-fg)"
            if seg["label"] == "Short each month"
            else (
                "var(--bank-success-fg)"
                if seg["label"] == "Left after EMIs"
                else "var(--bank-text)"
            )
        )
        rows.append(
            f'<div><i style="background:{seg["colour"]}"></i>{_esc(label)}'
            f'<b style="color:{value_colour}">{_esc(seg["text"])}</b></div>'
        )
    basis = "on documents" if breakdown["on_documents"] else "on the form"
    cap_html = ""
    req, capy = breakdown.get("requested"), breakdown.get("capacity")
    if req and capy is not None:
        top = max(req, capy) or 1.0
        req_colour = (
            "var(--bank-danger-fg)"
            if breakdown["over_capacity"]
            else "var(--bank-primary)"
        )
        cap_html = (
            '<div class="foir-section"><div class="foir-section-title">Requested amount vs capacity</div>'
            f'<div class="foir-cap-row"><span>Requested</span><b style="color:{req_colour}">{_esc(format_amount(req))}</b></div>'
            f'<div class="foir-cap-bar"><span style="width:{req / top * 100:.1f}%;background:{req_colour}"></span></div>'
            f'<div class="foir-cap-row"><span>Capacity at the cap</span><b style="color:var(--bank-success-fg)">{_esc(format_amount(capy))}</b></div>'
            f'<div class="foir-cap-bar"><span style="width:{capy / top * 100:.1f}%;background:var(--bank-success-fg)"></span></div>'
            '<div class="bento-sub">Capacity is the largest loan that keeps FOIR at the policy cap over the same tenure.</div></div>'
        )
    return (
        '<div class="bento-tile" style="height:auto">'
        '<div class="foir-section-title">Where the monthly income goes</div>'
        f'<div class="bento-sub">Income {basis} {_esc(format_amount(breakdown["income"]))}</div>'
        f'<div class="foir-stack">{stack}</div>'
        f'<div class="foir-legend">{"".join(rows)}</div>'
        f"{cap_html}</div>"
    )


def _compare_html(rows: List[Dict[str, Any]]) -> str:
    body = "".join(
        '<div class="bento-cmp-row">'
        f'<div class="bento-cmp-name">{_esc(r["label"])}'
        f"<span>{_esc(r['form_text'])} → {_esc(r['doc_text'])}</span></div>"
        '<div class="bento-cmp-bars">'
        f'<span class="form" style="width:{r["form_pct"]}%"></span>'
        f'<span class="doc" style="width:{r["doc_pct"]}%"></span></div>'
        f'<div class="bento-cmp-delta">{_esc(r["delta"])}</div></div>'
        for r in rows
    )
    legend = (
        '<div class="bento-legend"><span><i style="background:var(--bank-border-strong)"></i>Form</span>'
        '<span><i style="background:var(--bank-primary)"></i>Documents</span></div>'
    )
    return f'<div class="bento-cmp">{body}{legend}</div>'


def _render_decision_summary(
    view: CaseView,
    ctx: Optional[Dict[str, Any]] = None,
    state_summary: Optional[Dict[str, Any]] = None,
    record: Optional[Dict[str, Any]] = None,
) -> None:
    """Case bento: who and what the AI suggests, the risk gauge, policy and
    FOIR, then where the form and documents disagree, the reasons and the AI
    summary, all above the tabs."""
    pending = view.in_progress or not view.evaluated
    divergence = None if pending else documentary_divergence(ctx)
    strip = summary_strip(ctx, divergence)
    figures = (
        bento_figures(record or {}, ctx)
        if not pending
        else {"foir": None, "compare": []}
    )
    with st.container(key="case_decision_summary"):
        c1, c2, c3 = st.columns([5, 4, 3], gap="small")
        with c1:
            st.markdown(_hero_html(view), unsafe_allow_html=True)
        with c2:
            risk = strip["risk"]
            if pending:
                gauge = risk_gauge_html(
                    None, "", "Evaluating…" if view.in_progress else "Not evaluated"
                )
                tier_chip = ""
            else:
                tier = format_compact_status(risk["tier"])
                gauge = risk_gauge_html(risk["score"], tier, risk["sub"])
                tier_chip = chip(tier)
            st.markdown(
                '<div class="bento-tile" style="min-height:300px">'
                f'<div class="bento-tile-label"><span>Risk-o-meter</span>{tier_chip}</div>'
                f"{gauge}</div>",
                unsafe_allow_html=True,
            )
        with c3:
            st.markdown(
                '<div style="display:flex;flex-direction:column;gap:10px">'
                + _policy_tile_html(view, strip["policy"])
                + _foir_tile_html(view, figures["foir"])
                + "</div>",
                unsafe_allow_html=True,
            )

        left, right = st.columns([7, 5], gap="small")
        with left:
            if view.in_progress:
                reasons = '<div class="bank-sub">Reasons appear when the evaluation finishes.</div>'
            else:
                rows = top_reasons(ctx, limit=6) if ctx else list(view.top_reasons)
                reasons = (
                    _reason_lines_html(rows)
                    if rows
                    else '<div class="bank-sub">No reason codes recorded for this evaluation.</div>'
                )
            compare = figures["compare"]
            cmp_html = ""
            if compare:
                cmp_html = (
                    '<div class="bank-card-title">What the form said vs what the documents show '
                    f"{chip(f'{len(compare)} differ', 'danger')}</div>"
                    f"{_compare_html(compare)}"
                    '<div style="height:16px"></div>'
                )
            advisory = view.extra.get("ai_advisory_note")
            advisory_html = ""
            if advisory:
                a_text, a_tone = advisory
                advisory_html = (
                    f'<div class="bank-flagline {a_tone}"><span>'
                    f"{'&#10003;' if a_tone == 'ok' else '!'}</span>"
                    f"<span>{_esc(a_text)}</span></div>"
                )
            st.markdown(
                f'<div class="bento-tile">{cmp_html}'
                '<div class="bank-card-title">Reasons '
                '<span class="bank-sub" style="margin:0">click a line for the full text</span></div>'
                f"{reasons}{advisory_html}</div>",
                unsafe_allow_html=True,
            )
        with right:
            if view.evaluated and state_summary is not None:
                _render_ai_summary(state_summary)
            else:
                st.markdown(
                    '<div class="bento-tile"><div class="bank-card-title">AI summary</div>'
                    f'<div class="bento-sub">{_esc(_AI_DISCLAIMER)}</div></div>',
                    unsafe_allow_html=True,
                )
            if not pending:
                income_html = _income_tile_html(
                    foir_breakdown(record or {}, ctx),
                    (record or {}).get("loan_tenure"),
                )
                if income_html:
                    st.markdown(income_html, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------


def _fact(label: str, value: str) -> str:
    return f'<div><div class="bank-label">{_esc(label)}</div><div class="bank-fact-val">{_esc(value)}</div></div>'


_AI_DISCLAIMER = (
    "Advisory only. An authorised underwriter makes and records the final decision."
)


def _render_ai_summary(state_summary: Optional[Dict[str, Any]]) -> None:
    text, caption = ai_summary_view(state_summary)
    verdict, points = summary_parts(text)
    body = ""
    if verdict:
        body = f'<div class="bank-ai-verdict">{_esc(verdict)}</div>'
        if points:
            body += (
                '<ul class="bank-ai-points">'
                + "".join(f"<li>{_esc(p)}</li>" for p in points)
                + "</ul>"
            )
    st.markdown(
        '<div class="bento-tile" style="height:auto">'
        '<div class="bank-card-title">AI summary '
        f"{chip('Advisory', 'info')}</div>{body}"
        f'<div class="bank-ai-foot">{_esc(caption)} {_esc(_AI_DISCLAIMER)}</div></div>',
        unsafe_allow_html=True,
    )


def _same_cell(label: str) -> str:
    """Placeholder for a row whose documents do not give another figure."""
    text = "not in documents" if label.startswith("Credit score") else "same"
    return f"<span class=bank-sub>{text}</span>"


def _render_summary_tab(
    view: CaseView,
    record: Dict[str, Any],
    ctx: Optional[Dict[str, Any]],
    state_summary: Optional[Dict[str, Any]] = None,
) -> None:
    """Detail behind the bento: every policy rule, the risk drivers and the
    figures the bento does not show. Nothing here repeats the tiles above."""
    if view.in_progress:
        render_alert_box(
            "Evaluation in progress",
            "Policy rules and risk drivers appear when the agents finish. "
            "Live AI calls can take a minute or two.",
            variant="info",
        )
        return
    if not ctx:
        render_empty_state(
            "Not evaluated yet", "Run the evaluation to see the policy rules and risk."
        )
        return
    render_verdict_explainer(ctx)
    c1, c2 = st.columns([6, 5], gap="small")
    with c1, tile():
        checks = policy_checks(ctx, limit=50)
        failed, total = count_rules(ctx)
        head = (
            f"{total - failed} of {total} pass" if total else "No rule results recorded"
        )
        st.markdown(
            f'<div class="bank-card-title">Policy rules {chip(head, "success" if not failed else "danger")}</div>'
            + (
                checks_html(checks)
                if checks
                else '<div class="bank-sub">No rule results recorded.</div>'
            ),
            unsafe_allow_html=True,
        )
    with c2, tile():
        risk = (ctx or {}).get("risk") or {}
        factors = first_items(risk.get("risk_factors") or [], 4)
        factor_html = (
            checks_html([("warn", f) for f in factors])
            if factors
            else '<div class="bank-sub">No risk factors recorded.</div>'
        )
        doc_line = risk_explanation_rows(risk)["documentary_line"]
        shown = {"Monthly income", "Existing EMI", "Bank balance"}
        others = [
            (label, form, doc)
            for label, form, doc in applicant_facts(record, ctx)
            if label not in shown and not label.startswith("Post-loan FOIR")
        ]
        rows = "".join(
            f"<tr><td>{_esc(label)}</td><td>{_esc(form)}</td>"
            f"<td>{_esc(doc) if doc is not None else _same_cell(label)}</td></tr>"
            for label, form, doc in others
        )
        st.markdown(
            '<div class="bank-card-title">Risk drivers</div>'
            f"{factor_html}"
            + (
                f'<div class="bento-sub" style="margin-top:8px">{_esc(doc_line)}</div>'
                if doc_line
                else ""
            )
            + '<div class="bank-label" style="margin-top:14px">Other figures</div>'
            '<table class="bank-compare"><thead><tr><th></th><th>Form</th>'
            f"<th>Documents</th></tr></thead><tbody>{rows}</tbody></table>",
            unsafe_allow_html=True,
        )

    narrative = str(ctx.get("summary") or "").strip()
    if narrative and ctx.get("source_mode") != "langgraph":
        with st.expander("AI narrative"):
            st.write(narrative)
    pos = credited_positive_factors(ctx)
    neg = ctx.get("negative_factors") or []
    blk = ctx.get("blocking_factors") or []
    with st.expander(
        f"All factors ({len(pos)} supporting, {len(neg)} adverse, {len(blk)} blocking)"
    ):
        render_factor_cards(
            positive_factors=pos, negative_factors=neg, blocking_factors=blk
        )


def _render_review_tab(
    chosen_id: str,
    record: Dict[str, Any],
    loaded: Dict[str, Any],
    client: Any,
    role: Any,
) -> None:
    case_summary = loaded["case_summary"]
    render_human_vs_ai_summary_panel(case_summary)
    render_override_panel(chosen_id, loaded, client, role, get_authenticated_ui_user())
    status = str(
        loaded.get("live_review_status")
        or case_summary.get("human_review_status")
        or "PENDING"
    )
    latest = case_summary.get("latest_review") or {}

    if status in {
        ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
        ReviewStatus.INVESTIGATION_REQUIRED.value,
    }:
        request = latest.get("additional_info_request") or latest.get(
            "investigation_instructions"
        )
        render_alert_box(
            format_compact_status(status),
            f"Requested by {latest.get('reviewer_id', 'the reviewer')}: {request or 'Follow-up required.'}",
            variant="warning",
        )
        if case_summary.get("source_run_id"):
            with tile():
                st.markdown("**Record the follow-up and return the case for review**")
                handler = st.text_input(
                    "Handler",
                    value="intake_staff_01",
                    key=f"details_ret_handler_{chosen_id}",
                )
                notes = st.text_input(
                    "Information recorded",
                    value="",
                    key=f"details_ret_notes_{chosen_id}",
                )
                b1, b2 = st.columns(2)
                with b1:
                    if st.button(
                        "Return to review queue",
                        key=f"details_btn_return_pending_{chosen_id}",
                        type="primary",
                        width="stretch",
                    ):
                        _return_to_pending(
                            client, chosen_id, case_summary, status, handler, notes
                        )
                with b2:
                    if can_role_access_page(role, "New Application") and st.button(
                        "Upload updated documents",
                        key=f"details_btn_upload_new_docs_{chosen_id}",
                        width="stretch",
                    ):
                        queue_existing_applicant_for_intake(record)
                        navigate_to("New Application", applicant_id=chosen_id)
                        st.rerun()

    if can_role_access_page(role, "Underwriter Review Queue"):
        if st.button(
            "Open decision workbench", key="details_goto_review_queue", type="primary"
        ):
            navigate_to(
                "Underwriter Review Queue",
                applicant_id=chosen_id,
                run_id=(loaded["ctx"] or {}).get("run_id"),
                thread_id=loaded["thread_id"],
            )
            st.rerun()

    history = case_summary.get("application_review_history") or []
    with st.expander(f"Review history ({len(history)})", expanded=bool(history)):
        render_banking_table(
            headers=[
                "When (UTC)",
                "AI",
                "Transition",
                "Decision",
                "Reviewer",
                "Reason",
            ],
            rows=[
                [
                    str(ev.get("review_timestamp") or "")[:16].replace("T", " "),
                    format_compact_status(ev.get("original_ai_recommendation")),
                    f"{format_compact_status(ev.get('previous_review_status'))} → {format_compact_status(ev.get('new_review_status'))}",
                    (
                        format_compact_status(ev.get("human_decision"))
                        + (
                            " (AI override)"
                            if is_ai_override(
                                ev.get("original_ai_recommendation"),
                                ev.get("human_decision"),
                            )
                            else ""
                        )
                        if ev.get("human_decision")
                        else "—"
                    ),
                    str(ev.get("reviewer_username") or ev.get("reviewer_id") or "—"),
                    str(ev.get("decision_reason") or ""),
                ]
                for ev in history
            ],
            pill_columns={1, 3},
            empty_message="No review events recorded for this case yet.",
        )


def _return_to_pending(
    client: Any,
    chosen_id: str,
    case_summary: Dict[str, Any],
    status: str,
    handler: str,
    notes: str,
) -> None:
    if client is not None:
        try:
            reason = (
                f"Follow-up info recorded by {handler}: {notes}"
                if notes.strip()
                else f"Follow-up info recorded by {handler}"
            )
            client.submit_review(
                {
                    "source_run_id": case_summary["source_run_id"],
                    "application_id": chosen_id,
                    "action": "RETURN_TO_PENDING",
                    "decision_reason": reason[:450],
                    "additional_info_response": notes.strip() or None,
                    "expected_previous_status": status,
                    "confirmed": True,
                }
            )
            st.success("Case returned to the review queue.")
            st.rerun()
        except ApiClientError as exc:
            st.error(exc.message)
        return
    result = record_additional_info_return(
        source_run_id=case_summary["source_run_id"],
        application_id=chosen_id,
        reviewer_id=handler,
        info_response=notes,
    )
    if result["saved"]:
        st.success("Case returned to the review queue. AI history is preserved.")
        st.rerun()
    else:
        st.error(result["error"])


def _render_activity_tab(chosen_id: str, loaded: Dict[str, Any], role: Any) -> None:
    history: List[Dict[str, Any]] = loaded["history"]
    if not history:
        render_empty_state(
            "No evaluation runs recorded",
            "Runs appear here once underwriting has been run for this case.",
        )
        return
    render_banking_table(
        headers=[
            "Run",
            "When (UTC)",
            "AI recommendation",
            "Human",
            "Pipeline",
            "Risk",
            "Latency",
        ],
        rows=[
            [
                str(r.get("run_id")),
                str(r.get("timestamp") or "")[:16].replace("T", " "),
                format_compact_status(r.get("recommendation")),
                format_compact_status(
                    r.get("latest_human_decision")
                    or r.get("human_review_status")
                    or "PENDING"
                ),
                format_pipeline_status_display(r),
                (
                    f"{format_compact_status(r.get('risk_category'))} ({format_risk_score_display(r.get('risk_score'))})"
                    if r.get("risk_score") is not None
                    else format_compact_status(r.get("risk_category"))
                ),
                f"{float(r.get('execution_time_ms') or 0.0):.0f} ms",
            ]
            for r in history
        ],
        pill_columns={2, 3, 4},
    )
    run_ids = [r["run_id"] for r in history if r.get("run_id")]
    current = st.session_state.get(STATE_SELECTED_RUN_ID)
    sel_col, btn_col = st.columns([3, 1.2], vertical_alignment="bottom")
    with sel_col:
        picked = st.selectbox(
            "Show this run in the case view",
            options=run_ids,
            index=run_ids.index(current) if current in run_ids else 0,
            key="details_hist_run_select",
        )
    with btn_col:
        if st.button("Show run", key="details_goto_results", width="stretch"):
            st.session_state[STATE_SELECTED_RUN_ID] = picked
            _open_tab(chosen_id, "Analysis")
    if can_role_access_page(role, "Audit History") and st.button(
        "Open in audit trail", key="details_goto_audit", type="tertiary"
    ):
        navigate_to("Audit History", applicant_id=chosen_id, run_id=picked)
        st.rerun()


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def _summary_for_ctx(loaded: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The workflow state summary, when it belongs to the run on screen."""
    thread_state = loaded.get("thread_state") or {}
    summary = thread_state.get("state_summary")
    if not summary:
        return None
    ctx = loaded.get("ctx") or {}
    latest = (thread_state.get("thread") or {}).get("latest_run_id")
    shown = ctx.get("run_id")
    if ctx.get("source_mode") == "langgraph" or not shown or shown == latest:
        return summary
    return None


@st.fragment(run_every=5)
def _watch_running_evaluation(client: Any, thread_id: str) -> None:
    """Poll a running workflow and reload the page once it leaves 'Running'."""
    try:
        state = client.get_thread_state(thread_id)
    except ApiClientError:
        return
    if workflow_execution_summary(state)["execution_status"] not in {
        "Running",
        "Not started",
    }:
        st.rerun(scope="app")


def render_case_page(default_tab: Optional[str] = None) -> None:
    """Render the Case page for the selected application."""
    api_mode = is_api_mode_enabled()
    client = build_ui_api_client() if api_mode else None
    if api_mode and client is None:
        render_alert_box(
            "Backend API client unavailable",
            "API_BASE_URL is set, but there is no valid API session. Sign in again.",
            variant="danger",
        )
        return
    try:
        catalog = (
            client.list_applicants(limit=500) if api_mode else load_applicant_catalog()
        )
    except ApiClientError as exc:
        render_alert_box("Backend API error", exc.message, variant="danger")
        return
    if not catalog:
        render_empty_state(
            "No applications yet", "Create an application to start underwriting."
        )
        return

    ids = [r["applicant_id"] for r in catalog]
    chosen_id = st.session_state.get(STATE_SELECTED_APP_ID)
    if chosen_id not in ids:
        chosen_id = ids[0]
        st.session_state[STATE_SELECTED_APP_ID] = chosen_id
        clear_stale_workflow_context(chosen_id)

    if api_mode:
        record = (
            next((r for r in catalog if r["applicant_id"] == chosen_id), None) or {}
        )
        if not record:
            try:
                record = client.get_applicant(chosen_id)
            except ApiClientError as exc:
                render_alert_box("Backend API error", exc.message, variant="danger")
                return
    else:
        record = get_applicant_record(chosen_id) or {}

    auth_user = get_authenticated_ui_user()
    role = auth_user.role if auth_user is not None else None
    try:
        loaded = _load_case(chosen_id, client, record, role)
    except ApiClientError as exc:
        render_alert_box("Backend API error", exc.message, variant="danger")
        return

    view = build_case_view(
        application_id=chosen_id,
        record=record,
        ctx=loaded["ctx"],
        case_summary=loaded["case_summary"],
        perms=Permissions.for_role(role),
        execution_status=loaded["execution_status"],
        provenance_issue=loaded["provenance_issue"],
        live_review_status=loaded["live_review_status"],
    )
    shown_summary = _summary_for_ctx(loaded)
    if view.evaluated and shown_summary is not None:
        view.extra["ai_advisory_note"] = ai_advisory_note(
            shown_summary.get("agent_execution_details")
        )

    if _NOTICE_KEY in st.session_state:
        st.info(st.session_state.pop(_NOTICE_KEY))
    _render_header(view, client, record, loaded, role)
    thread_state = loaded["thread_state"]
    if thread_state and thread_state.get("legacy_sync_recoverable"):
        render_alert_box(
            "Audit sync recovery pending",
            f"The workflow checkpoint is saved, but audit sync reports {thread_state.get('legacy_sync_status')}. Open the Analysis tab to recover it.",
            variant="warning",
        )
    _render_decision_summary(view, loaded["ctx"], shown_summary, record)
    if view.in_progress and client is not None and loaded["thread_id"]:
        _watch_running_evaluation(client, loaded["thread_id"])

    requested = st.session_state.pop(_CASE_TAB_KEY, None)
    tab = default_tab or "Summary"
    if requested and requested[0] == chosen_id and requested[1] in CASE_TABS:
        tab = requested[1]
    t_sum, t_docs, t_an, t_rev, t_act = st.tabs(list(CASE_TABS), default=tab)
    with t_sum:
        _render_summary_tab(view, record, loaded["ctx"], _summary_for_ctx(loaded))
    with t_docs:
        if view.evaluated and not view.in_progress:
            render_document_viewer(chosen_id, record, loaded["ctx"], client)
        render_document_review_view(embedded=True)
    with t_an:
        if view.evaluated and not view.in_progress:
            render_what_if(chosen_id, record, loaded["ctx"])
        render_underwriting_results_view(embedded=True)
    with t_rev:
        _render_review_tab(chosen_id, record, loaded, client, role)
    with t_act:
        _render_activity_tab(chosen_id, loaded, role)


__all__ = ["render_case_page"]
