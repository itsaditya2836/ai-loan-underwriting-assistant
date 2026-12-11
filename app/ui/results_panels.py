"""Evaluation-detail and agent-telemetry panels for the results screen (split from views_results, audit F-22)."""

from __future__ import annotations

import html
from typing import Any, Dict, List, Optional

import streamlit as st

from app.auth.permissions import Permission, check_permission
from app.ui.api_client import (
    ApiClientError,
)
from app.ui.components import (
    format_compact_status,
    format_fraud_status_display,
    format_inr,
    format_pipeline_status_display,
    format_risk_score_display,
    render_alert_box,
    render_banking_table,
    render_conflicts_panel,
    render_factor_cards,
    render_fraud_assessment_panel,
    render_kv_grid,
    render_risk_explanations,
    render_section_heading,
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
from app.ui.state import (
    store_workflow_snapshot,
)
from app.ui.theme import tile
from app.ui.viewmodels import (
    credited_positive_factors,
    eligibility_subtitle,
    group_findings,
    reason_code_label,
)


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

    with tile():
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


def _doc_risk_note(ctx: Dict[str, Any]) -> str:
    """The document-figure score, when the documents change the risk tier."""
    doc = (ctx.get("risk") or {}).get("documentary_basis") or {}
    if not doc.get("tier_worse"):
        return ""
    return (
        f" on the form · {doc.get('risk_category')} "
        f"{float(doc.get('risk_score') or 0):.1f} on the documents"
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
                eligibility_subtitle(ctx.get("eligibility"), profile_only),
            ),
            (
                "Risk Assessment",
                ctx["risk_category"],
                f"Score: {score_str}" + _doc_risk_note(ctx),
            ),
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
    with tile():
        render_section_heading("Recorded findings")
        if ctx.get("summary") and ctx.get("source_mode") != "langgraph":
            st.write(ctx["summary"])

        review_reasons = [
            msg
            for msg in ctx.get("review_reasons") or []
            if msg not in documentary_messages
        ]
        if review_reasons:
            groups = group_findings(review_reasons)
            st.markdown(
                '<div class="bank-sub">Why human review is required. '
                "Open a group for the full findings.</div>"
                + "".join(
                    '<details class="bank-finding"><summary>'
                    f'<span class="bank-finding-title">{html.escape(g["title"])}</span>'
                    f'<span class="bank-finding-count">{len(g["items"])}</span>'
                    f'<span class="bank-finding-sum">{html.escape(g["summary"])}</span>'
                    '</summary><ul class="bank-finding-list">'
                    + "".join(f"<li>{html.escape(i)}</li>" for i in g["items"])
                    + "</ul></details>"
                    for g in groups
                ),
                unsafe_allow_html=True,
            )

        if ctx.get("reasons"):
            with st.expander(f"Reason codes ({len(ctx['reasons'])})"):
                render_banking_table(
                    headers=["Code", "Category", "Severity", "Source", "Summary"],
                    rows=[
                        [
                            reason_code_label(r.get("code", ""), r.get("description")),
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

        st.markdown(
            '<div class="bank-card-title" style="margin-top:14px">Factors</div>',
            unsafe_allow_html=True,
        )
        render_factor_cards(
            positive_factors=credited_positive_factors(ctx),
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
                render_risk_explanations(risk)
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
