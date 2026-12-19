"""Dual-Theme Design System, Shared Components & Safe Formatters."""

from __future__ import annotations

import html
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import streamlit as st

from app.schemas.applicant import EligibilityResult
from app.ui.theme import (  # noqa: F401  (re-exported for existing imports)
    THEME_PALETTES,
    apply_fintech_styles,
    get_theme_tokens,
    get_ui_theme,
)


def _esc(val: Any) -> str:
    """Safely HTML-escape any dynamic text rendered inside custom markup."""
    return html.escape("" if val is None else str(val), quote=True)


def format_inr(val: Optional[float]) -> str:
    """Format numeric value in INR notation, preserving valid zero (0.0)."""
    if val is None:
        return "N/A"
    return f"₹{float(val):,.2f}"


def format_compact_status(raw: Optional[str]) -> str:
    """Format uppercase domain/review tokens into readable compact title labels."""
    val = str(raw or "").strip().upper()
    mapping = {
        "APPROVE": "Approve",
        "APPROVED": "Approved",
        "REJECT": "Reject",
        "REJECTED": "Rejected",
        "MANUAL_REVIEW": "Manual Review",
        "NOT_EVALUATED": "Not Evaluated",
        "AI_MANUAL_REVIEW": "AI Review",
        "AWAITING_HUMAN_DECISION": "Awaiting Decision",
        "MISSING_DOCUMENTS": "Missing Docs",
        "INCOMPLETE_DOCS": "Incomplete Docs",
        "PIPELINE_FAILURE": "Pipeline Failed",
        "CROSS_AGENT_CONFLICT": "Conflict",
        "HIGH_RISK": "High Risk",
        "BORDERLINE_RISK": "Borderline Risk",
        "PENDING": "Pending",
        "IN_REVIEW": "In Review",
        "ADDITIONAL_INFO_REQUESTED": "Info Requested",
        "INVESTIGATION_REQUIRED": "Investigation",
        "SUCCESS": "Completed",
        "PARTIAL_SUCCESS": "Partial",
        "FAILED": "Failed",
        "UNDERWRITTEN": "Underwritten",
        "INCOMPLETE": "Incomplete",
        "SYNTHETIC_CATALOG": "Catalog",
        "UNAVAILABLE": "Unavailable",
        "CONSISTENT": "Consistent",
        "CONFLICT": "Conflict",
        "HUMAN_VERIFIED": "Human Verified",
        "ORIGINAL": "Original",
        "SUPPLEMENTARY": "Supplementary",
        "PROCESSED": "Processed",
        "UPLOADED": "Uploaded",
        "DUPLICATE_SKIPPED": "Duplicate Skipped",
        "PENDING_REPROCESSING": "Pending Reprocessing",
        "PENDING REPROCESSING": "Pending Reprocessing",
        "ON_DISK": "On Disk",
        "PRESENT (EXTRACTED)": "Present (Extracted)",
    }
    if val in mapping:
        return mapping[val]
    return val.replace("_", " ").title() if val else "—"


def status_variant_for(raw: Optional[str]) -> str:
    """Map an underwriting or review status string to a restrained semantic tone."""
    val = str(raw or "").strip().upper()
    if val in {
        "APPROVE",
        "APPROVED",
        "ELIGIBLE",
        "LOW",
        "NONE",
        "VALID",
        "SUCCESS",
        "COMPLETE",
        "COMPLETED",
        "PROCESSED",
        "HUMAN_VERIFIED",
        "HUMAN VERIFIED",
        "VERIFIED",
        "INCORPORATED",
    }:
        return "success"
    if val in {
        "REJECT",
        "REJECTED",
        "INELIGIBLE",
        "HIGH",
        "FAILED",
        "INVALID",
        "BLOCKING",
        "PIPELINE FAILED",
        "EXTRACTION FAILED",
        "CONFLICT",
    }:
        return "danger"
    if val in {
        "MANUAL_REVIEW",
        "MANUAL REVIEW",
        "BORDERLINE",
        "MEDIUM",
        "PENDING",
        "UPLOADED",
        "DUPLICATE_SKIPPED",
        "DUPLICATE SKIPPED",
        "PENDING_REPROCESSING",
        "PENDING REPROCESSING",
        "ADDITIONAL_INFO_REQUESTED",
        "INFO REQUESTED",
        "INVESTIGATION_REQUIRED",
        "INVESTIGATION",
        "PARTIAL_SUCCESS",
        "INCOMPLETE",
        "INCOMPLETE DOCS",
        "MISSING DOCS",
        "PARTIAL",
        "UNAVAILABLE",
        "REVIEW_REQUIRED",
    }:
        return "warning"
    if val in {
        "IN_REVIEW",
        "IN REVIEW",
        "UNDERWRITTEN",
        "CONSISTENT",
        "SUPPLEMENTARY",
        "AWAITING HUMAN VERIFICATION",
        "AWAITING VERIFICATION",
    }:
        return "info"
    if val in {"SYNTHETIC_CATALOG", "CATALOG", "SUBMITTED", "PRESENT (EXTRACTED)"}:
        return "teal"
    return "neutral"


def format_structured_conflicts(raw_items: Any) -> str:
    """Format dict/list conflict or invalid-field payloads cleanly for human display."""
    if not raw_items:
        return "None reported."
    if isinstance(raw_items, str):
        return raw_items
    if isinstance(raw_items, Mapping):
        parts: List[str] = []
        for field_name, detail in raw_items.items():
            if isinstance(detail, list):
                summary_bits: List[str] = []
                for entry in detail[:4]:
                    if isinstance(entry, Mapping):
                        src = entry.get("source") or entry.get("document") or "doc"
                        val = entry.get("value")
                        summary_bits.append(f"{src}: {val}")
                    else:
                        summary_bits.append(str(entry))
                parts.append(f"{field_name} ({'; '.join(summary_bits)})")
            elif isinstance(detail, Mapping):
                msg = detail.get("message") or detail.get("reason") or str(detail)
                parts.append(f"{field_name}: {msg}")
            else:
                parts.append(f"{field_name}: {detail}")
        return " | ".join(parts)
    if isinstance(raw_items, list):
        return "; ".join(str(x) for x in raw_items[:6])
    return str(raw_items)


def _has_partial_specialist_issue(record: Mapping[str, Any]) -> bool:
    """Return True when a PARTIAL_SUCCESS record has missing docs or failed/skipped specialists."""
    missing_count = record.get("documents_missing_count")
    if missing_count is not None:
        try:
            if int(missing_count) > 0:
                return True
        except (TypeError, ValueError):
            pass
    if record.get("missing_documents") or record.get("documents_missing"):
        return True
    snap = record.get("details_snapshot") or {}
    snap_pkg = (
        (snap.get("document_package") if isinstance(snap, Mapping) else None)
        or record.get("document_package")
        or {}
    )
    if isinstance(snap_pkg, Mapping) and snap_pkg.get("documents_missing"):
        return True
    doc_ver = (
        str(
            record.get("document_verification_status")
            or (
                snap.get("document_verification_status")
                if isinstance(snap, Mapping)
                else ""
            )
            or ""
        )
        .strip()
        .upper()
    )
    if doc_ver == "INCOMPLETE":
        return True
    statuses = record.get("agent_statuses") or {}
    if not statuses and isinstance(snap, Mapping):
        statuses = snap.get("agent_execution_details") or {}
    if isinstance(statuses, Mapping):
        for st_val in statuses.values():
            raw = st_val.get("status") if isinstance(st_val, Mapping) else st_val
            if str(raw or "").strip().upper() in {"FAILED", "SKIPPED"}:
                return True
    return False


def is_clean_awaiting_verification(record: Mapping[str, Any]) -> bool:
    """Return True when PARTIAL_SUCCESS represents a clean pre-review pause."""
    if str(record.get("pipeline_status") or "").strip().upper() != "PARTIAL_SUCCESS":
        return False
    if _has_partial_specialist_issue(record):
        return False
    human_dec = (
        str(record.get("latest_human_decision") or record.get("human_decision") or "")
        .strip()
        .upper()
    )
    human_rev = str(record.get("human_review_status") or "").strip().upper()
    if human_dec in {"APPROVE", "APPROVED", "REJECT", "REJECTED"} or human_rev in {
        "APPROVED",
        "REJECTED",
    }:
        return False
    return True


def format_pipeline_status_display(record: Mapping[str, Any]) -> str:
    """Format pipeline status without labeling clean pre-review pauses as Partial."""
    raw_pipe = str(record.get("pipeline_status") or "").strip().upper()
    if raw_pipe != "PARTIAL_SUCCESS":
        return format_compact_status(raw_pipe)
    if _has_partial_specialist_issue(record):
        return "Partial"
    human_dec = (
        str(record.get("latest_human_decision") or record.get("human_decision") or "")
        .strip()
        .upper()
    )
    human_rev = str(record.get("human_review_status") or "").strip().upper()
    if human_dec in {"APPROVE", "APPROVED", "REJECT", "REJECTED"} or human_rev in {
        "APPROVED",
        "REJECTED",
    }:
        return "Completed"
    return "Awaiting Human Verification"


def render_status_pill(label: str, variant: Optional[str] = None) -> str:
    """Return safe HTML markup for a restrained status pill."""
    tone = variant or status_variant_for(label)
    return f'<span class="banking-pill pill-{_esc(tone)}">{_esc(label)}</span>'


def render_breadcrumbs(items: Sequence[str]) -> None:
    """Render clean breadcrumb trail above page titles."""
    if not items:
        return
    trail = "  /  ".join(_esc(item) for item in items)
    st.markdown(
        f'<div class="banking-breadcrumbs">{trail}</div>',
        unsafe_allow_html=True,
    )


def render_page_header(
    eyebrow: str,
    title: str,
    subtitle: str = "",
    breadcrumbs: Optional[Sequence[str]] = None,
) -> None:
    """Render a consistent enterprise page header with optional breadcrumbs and subtitle."""
    if breadcrumbs:
        render_breadcrumbs(breadcrumbs)
    sub_html = (
        f'<div class="banking-subtitle">{_esc(subtitle)}</div>' if subtitle else ""
    )
    eyebrow_html = (
        f'<div class="banking-eyebrow">{_esc(eyebrow)}</div>' if eyebrow else ""
    )
    st.markdown(
        f'<div class="banking-header">{eyebrow_html}'
        f'<h1 class="banking-title">{_esc(title)}</h1>{sub_html}</div>',
        unsafe_allow_html=True,
    )


def render_case_context_bar(
    application_id: str,
    applicant_name: str,
    *,
    ai_recommendation: Optional[str] = None,
    human_review_status: Optional[str] = None,
    source: Optional[str] = None,
) -> None:
    """Render the persistent visual identity for the active case workspace."""
    badges: List[str] = []
    if ai_recommendation:
        badges.append(
            render_status_pill(
                f"AI: {format_compact_status(ai_recommendation)}",
                variant=status_variant_for(ai_recommendation),
            )
        )
    if human_review_status:
        badges.append(
            render_status_pill(
                f"Review: {format_compact_status(human_review_status)}",
                variant=status_variant_for(human_review_status),
            )
        )
    source_text = f" · {_esc(source.title())}" if source else ""
    st.markdown(
        f"<div class='banking-case-context'>"
        f"<span class='banking-case-id'>{_esc(application_id)}</span>"
        f"<span class='banking-case-name'>{_esc(applicant_name)}</span>"
        f"{''.join(badges)}"
        f"<span class='banking-case-meta'>Active case{source_text}</span>"
        f"</div>",
        unsafe_allow_html=True,
    )


def render_section_heading(title: str, subtitle: str = "") -> None:
    """Render a clean section heading and optional muted descriptor."""
    sub_html = (
        f'<div class="banking-section-sub">{_esc(subtitle)}</div>' if subtitle else ""
    )
    st.markdown(
        f'<h2 class="banking-section-title">{_esc(title)}</h2>{sub_html}',
        unsafe_allow_html=True,
    )


def render_kpi_row(items: Sequence[Dict[str, Any]]) -> None:
    """Render compact, tabular-numeral KPI cards in a balanced horizontal grid."""
    if not items:
        return
    cols = len(items)
    cards = []
    for item in items:
        meta = item.get("meta")
        accent = item.get("accent", "indigo")
        meta_html = f'<div class="banking-kpi-meta">{_esc(meta)}</div>' if meta else ""
        cards.append(
            f'<div class="banking-kpi-card accent-{_esc(accent)}">'
            f'<div class="banking-kpi-label">{_esc(item.get("label", ""))}</div>'
            f'<div class="banking-kpi-value{" status-value" if item.get("status_value") else ""}">{_esc(item.get("value", "—"))}</div>'
            f"{meta_html}"
            f"</div>"
        )
    st.markdown(
        f'<div class="banking-kpi-grid" style="grid-template-columns: repeat({cols}, minmax(0, 1fr));">'
        + "".join(cards)
        + "</div>",
        unsafe_allow_html=True,
    )


def render_kv_grid(
    items: Sequence[Tuple[str, str] | Tuple[str, str, str]],
    columns: int = 4,
) -> None:
    """Render a bordered definition grid without metric truncation."""
    if not items:
        return
    cells: List[str] = []
    for entry in items:
        label = entry[0]
        value = entry[1]
        sub = entry[2] if len(entry) > 2 else ""
        sub_html = f'<div class="banking-kv-sub">{_esc(sub)}</div>' if sub else ""
        cells.append(
            f'<div class="banking-kv-item">'
            f'<div class="banking-kv-label">{_esc(label)}</div>'
            f'<div class="banking-kv-val">{_esc(value)}</div>'
            f"{sub_html}"
            f"</div>"
        )
    st.markdown(
        f'<div class="banking-kv-grid" style="grid-template-columns: repeat({int(columns)}, minmax(0, 1fr));">'
        + "".join(cells)
        + "</div>",
        unsafe_allow_html=True,
    )


def render_wizard_progress(
    current_step: int, steps: Sequence[Tuple[int, str, str]]
) -> None:
    """Render structured 4-step wizard progress stepper."""
    cards: List[str] = []
    for step_num, short_title, desc in steps:
        if step_num < current_step:
            cls = "is-done"
            prefix = f"Step {step_num} · Completed"
        elif step_num == current_step:
            cls = "is-active"
            prefix = f"Step {step_num} · Current"
        else:
            cls = ""
            prefix = f"Step {step_num}"
        cards.append(
            f'<div class="banking-step {cls}" title="{_esc(desc)}">'
            f'<div class="banking-step-num">{_esc(prefix)}</div>'
            f'<div class="banking-step-title">{_esc(short_title)}</div>'
            f"</div>"
        )
    st.markdown(
        '<div class="banking-stepper">' + "".join(cards) + "</div>",
        unsafe_allow_html=True,
    )


def render_pipeline_visual(stages: Sequence[Dict[str, Any]]) -> None:
    """Render clean proportional pipeline bar and stage cards adapting to Light & Dark mode."""
    total = sum(int(s.get("count", 0)) for s in stages)
    if total > 0:
        segs = []
        for s in stages:
            cnt = int(s.get("count", 0))
            if cnt <= 0:
                continue
            pct = (cnt / total) * 100.0
            color = _esc(s.get("color", "#3730A3"))
            segs.append(
                f'<div class="banking-pipeline-seg" style="width:{pct:.2f}%;background-color:{color};" '
                f'title="{_esc(s.get("label"))}: {cnt}"></div>'
            )
        st.markdown(
            '<div class="banking-pipeline-bar">' + "".join(segs) + "</div>",
            unsafe_allow_html=True,
        )

    stage_cards = []
    for s in stages:
        cnt = int(s.get("count", 0))
        color = _esc(s.get("color", "#3730A3"))
        stage_cards.append(
            f'<div class="banking-pipeline-stage">'
            f'<div class="banking-pipeline-stage-top">'
            f'<span class="banking-dot" style="background-color:{color};"></span>'
            f"<span>{_esc(s.get('label', ''))}</span>"
            f"</div>"
            f'<div class="banking-pipeline-count">{cnt}</div>'
            f"</div>"
        )
    st.markdown(
        f'<div class="banking-pipeline-grid" style="grid-template-columns: repeat({len(stages)}, minmax(0, 1fr));">'
        + "".join(stage_cards)
        + "</div>",
        unsafe_allow_html=True,
    )


def render_banking_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    pill_columns: Optional[set[int]] = None,
    empty_message: str = "No records match the current selection.",
    *,
    scroll_label: Optional[str] = None,
) -> None:
    """Render an HTML-escaped, theme-adaptive enterprise data table without canvas dark-mode glare."""
    if not rows:
        render_empty_state("No Records", empty_message)
        return
    pill_cols = pill_columns or set()
    th_html = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    tr_list: List[str] = []
    for row in rows:
        tds: List[str] = []
        for idx, cell in enumerate(row):
            if idx in pill_cols and str(cell).strip() not in {"", "—", "N/A"}:
                tds.append(f"<td>{render_status_pill(str(cell))}</td>")
            else:
                tds.append(f"<td>{_esc(cell)}</td>")
        tr_list.append("<tr>" + "".join(tds) + "</tr>")

    scroll_region = ""
    if scroll_label:
        st.caption("Scroll horizontally to see additional columns.")
        scroll_region = f' role="region" tabindex="0" aria-label="{_esc(scroll_label)}"'
    st.markdown(
        f"""
        <div class="banking-table-wrap"{scroll_region}>
            <table class="banking-table">
                <thead><tr>{th_html}</tr></thead>
                <tbody>{"".join(tr_list)}</tbody>
            </table>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_empty_state(title: str, description: str) -> None:
    """Render restrained banking empty-state card."""
    st.markdown(
        f"""
        <div class="banking-empty">
            <div class="banking-empty-title">{_esc(title)}</div>
            <div class="banking-empty-sub">{_esc(description)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_alert_box(title: str, message: str, variant: str = "info") -> None:
    """Render styled notice/alert banner across Light and Dark themes."""
    tone = variant if variant in {"info", "warning", "danger"} else "info"
    st.markdown(
        f"""
        <div class="banking-banner banner-{tone}">
            <strong>{_esc(title)}:</strong> {_esc(message)}
        </div>
        """,
        unsafe_allow_html=True,
    )


def format_eligibility_metrics_summary(elig_res: EligibilityResult) -> str:
    """Format max eligible loan amount and DTI summary line for display."""
    dti_str = (
        f"`{elig_res.dti_ratio:.1f}%`" if elig_res.dti_ratio is not None else "`N/A`"
    )
    return (
        f"**Max Permitted Loan:** {format_inr(elig_res.max_eligible_amount)} | "
        f"**Calculated DTI:** {dti_str}"
    )


def render_hitl_banner() -> None:
    """Display mandatory human-in-the-loop governance banner."""
    render_alert_box(
        "Human Review Required",
        "AI underwriting outputs provide advisory decision support only. Final credit approval or rejection remains with an authorized human underwriter.",
        variant="info",
    )


def render_recommendation_badge(raw_outcome: Optional[str]) -> None:
    """Render mapped categorical AI recommendation card cleanly without fabrication."""
    val = str(raw_outcome or "MANUAL_REVIEW").upper()
    if val == "APPROVE":
        cls = "rec-approve"
        text = "Approve"
    elif val == "REJECT":
        cls = "rec-reject"
        text = "Reject"
    else:
        cls = "rec-manual"
        text = "Manual Review"
    st.markdown(
        f"""
        <div class="banking-rec-card {_esc(cls)}">
            <div class="banking-rec-label">AI Recommendation</div>
            <div class="banking-rec-value">{_esc(text)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def format_risk_score_display(risk_score: Optional[float]) -> str:
    """Never render an unavailable risk score as 0.0."""
    if risk_score is None:
        return "Unavailable"
    return f"{float(risk_score):.1f} / 100"


def format_fraud_status_display(fraud_status: Optional[str]) -> str:
    """Never equate an unavailable fraud assessment to NONE/clean."""
    if not fraud_status or str(fraud_status).upper() == "UNAVAILABLE":
        return "UNAVAILABLE (Inspection Required)"
    return str(fraud_status).upper()


def factor_grid_html(
    positive_factors: List[str],
    negative_factors: List[str],
    blocking_factors: List[str],
) -> str:
    """Supporting and adverse factors in aligned pairs, row by row, so the
    officer reads each strength next to a concern. A blocking safeguard that
    repeats an adverse factor is a tag on that factor, not a second card."""
    from app.ui.viewmodels import factor_rows

    view = factor_rows(positive_factors, negative_factors, blocking_factors)
    head = (
        '<div class="factor-head"><span class="factor-dot pos"></span>'
        f"Supporting <b>{view['supporting']}</b></div>"
        '<div class="factor-head"><span class="factor-dot neg"></span>'
        f"Adverse <b>{view['adverse']}</b>"
        + (
            f' <span class="factor-blocktag">{view["blocking"]} blocking</span>'
            if view["blocking"]
            else ""
        )
        + "</div>"
    )
    cells = []
    for i, (pos, neg) in enumerate(view["rows"]):
        cells.append(
            f'<div class="factor-cell pos">{_esc(pos)}</div>'
            if pos
            else (
                '<div class="factor-cell empty">No supporting factors recorded.</div>'
                if i == 0
                else '<div class="factor-cell blank"></div>'
            )
        )
        if neg:
            text, blocking = neg
            tag = '<span class="factor-blocktag">Blocking</span> ' if blocking else ""
            cells.append(
                f'<div class="factor-cell neg{" blk" if blocking else ""}">{tag}{_esc(text)}</div>'
            )
        else:
            cells.append(
                '<div class="factor-cell empty">No adverse factors recorded.</div>'
                if i == 0
                else '<div class="factor-cell blank"></div>'
            )
    if not view["rows"]:
        cells = [
            '<div class="factor-cell empty">No supporting factors recorded.</div>',
            '<div class="factor-cell empty">No adverse factors recorded.</div>',
        ]
    return f'<div class="factor-grid">{head}{"".join(cells)}</div>'


def render_factor_cards(
    positive_factors: List[str],
    negative_factors: List[str],
    blocking_factors: List[str],
) -> None:
    """Render the supporting-versus-adverse factor comparison."""
    st.markdown(
        factor_grid_html(positive_factors, negative_factors, blocking_factors),
        unsafe_allow_html=True,
    )


def risk_explanation_rows(risk: Mapping[str, Any]) -> Dict[str, Any]:
    """Pure view data for the credit-risk explanations (F-19, F-20)."""
    local = risk.get("local_attributions") or {}
    local_rows = [
        [
            str(name),
            f"{float(value):+.1f}",
            "raises risk" if float(value) > 0 else "lowers risk",
        ]
        for name, value in local.items()
        if abs(float(value)) >= 0.05
    ]
    global_rows = [
        [str(k), f"{float(v):.4f}"]
        for k, v in sorted(
            (risk.get("feature_importance") or {}).items(),
            key=lambda kv: kv[1],
            reverse=True,
        )
    ]
    doc = risk.get("documentary_basis") or None
    doc_line = None
    if doc:
        fields, credit_note = documentary_field_split(doc)
        if fields or credit_note:
            doc_line = (
                f"Document score {doc.get('risk_category')} "
                f"{float(doc.get('risk_score') or 0.0):.1f} "
                f"({float(doc.get('score_delta') or 0.0):+.1f} vs form)"
                + (f", using the documents' {', '.join(fields)}. " if fields else ". ")
                + (credit_note or "")
            ).strip()
        else:
            doc_line = "Documents agree with the form's model inputs."
    return {
        "local_rows": local_rows,
        "global_rows": global_rows,
        "counterfactuals": list(risk.get("counterfactuals") or []),
        "documentary_line": doc_line,
        "documentary_worse": bool(doc and doc.get("tier_worse")),
    }


_DOC_FIELD_LABELS = {
    "monthly_income": "monthly income",
    "existing_emi": "existing EMI",
    "bank_balance": "bank balance",
    "employment_years": "employment years",
}
_MEDIAN_NOTE = re.compile(
    r"credit score \((\d+(?:\.\d+)?)\) is held at the training median \((\d+(?:\.\d+)?)\)"
)


def documentary_field_split(
    doc: Optional[Mapping[str, Any]],
) -> Tuple[List[str], Optional[str]]:
    """The figures the documents contradict, and a note on the credit score.

    The documentary rescore can also neutralise the credit score. That is not
    a document figure (no document carries a bureau score), so it is reported
    on its own line instead of in the list of mismatched figures."""
    subs = sorted(((doc or {}).get("substituted_fields") or {}).keys())
    fields = [
        _DOC_FIELD_LABELS.get(f, f.replace("_", " "))
        for f in subs
        if f != "credit_score"
    ]
    if "credit_score" not in subs:
        return fields, None
    match = _MEDIAN_NOTE.search(str((doc or {}).get("note") or ""))
    if match:
        note = (
            f"Self-declared credit score ({match.group(1)}) held at the training "
            f"median ({match.group(2)}) in the document score."
        )
    else:
        note = "Self-declared credit score held at the training median in the document score."
    return fields, note


def documentary_divergence(
    ctx: Optional[Mapping[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Describe where the documents do not support the declared figures.

    Returns None when they agree. Otherwise the result carries the documentary
    eligibility and risk (shown first) and the declared values (shown second), so
    an officer never reads "eligible, low risk" built only on what the applicant
    typed.
    """
    if not ctx:
        return None
    elig = ctx.get("eligibility") or {}
    risk = ctx.get("risk") or {}
    doc = risk.get("documentary_basis") or {}
    declared_status = str(ctx.get("eligibility_status") or elig.get("status") or "")
    doc_status = elig.get("documentary_status")
    subs = sorted((doc.get("substituted_fields") or {}).keys())
    eligibility_differs = bool(doc_status) and doc_status != declared_status
    delta = float(doc.get("score_delta") or 0.0)
    risk_differs = bool(subs) and (
        doc.get("risk_category") != ctx.get("risk_category") or abs(delta) >= 5.0
    )
    if not (eligibility_differs or risk_differs):
        return None
    parts = []
    if eligibility_differs:
        failed = ", ".join(elig.get("documentary_rules_failed") or [])
        parts.append(
            f"eligibility on documents is {doc_status}"
            + (f" ({failed})" if failed else "")
            + f", declared {declared_status}"
        )
    if risk_differs:
        parts.append(
            f"risk on documents is {doc.get('risk_category')} "
            f"{float(doc.get('risk_score') or 0.0):.1f} ({delta:+.1f}), declared "
            f"{ctx.get('risk_category')}"
        )
    joined = "; ".join(parts)
    doc_fields, credit_note = documentary_field_split(doc)
    return {
        "title": "The documents disagree with the form",
        "text": joined[:1].upper()
        + joined[1:]
        + (
            f". The documents give different figures for: {', '.join(doc_fields)}."
            if doc_fields
            else "."
        )
        + (f" {credit_note}" if credit_note else ""),
        "doc_status": doc_status if eligibility_differs else None,
        "doc_dti": elig.get("documentary_dti_ratio"),
        "doc_risk_category": doc.get("risk_category") if risk_differs else None,
        "doc_risk_score": doc.get("risk_score") if risk_differs else None,
    }


def render_risk_explanations(risk: Mapping[str, Any]) -> None:
    """Per-applicant drivers first; global importances labelled as global."""
    view = risk_explanation_rows(risk)
    if view["documentary_line"]:
        if view["documentary_worse"]:
            render_alert_box(
                "Documents imply a worse risk tier",
                view["documentary_line"],
                variant="warning",
            )
        else:
            st.caption(view["documentary_line"])
    if view["local_rows"]:
        st.markdown("**What moved this applicant's score**")
        st.caption(
            "Score points versus the same profile with that one input at the training "
            "median. Specific to this applicant."
        )
        render_banking_table(
            headers=["Feature", "Score points", "Effect"], rows=view["local_rows"]
        )
    if view["counterfactuals"]:
        st.markdown("**What would change the tier**")
        for line in view["counterfactuals"]:
            st.write(f"- {line}")
    if view["global_rows"]:
        with st.expander("Model-wide feature importance (same for every applicant)"):
            render_banking_table(
                headers=["Feature", "Global importance"], rows=view["global_rows"]
            )


def render_fraud_assessment_panel(
    anom: Optional[Dict[str, Any]],
    *,
    show_kv_grid: bool = True,
    show_clean_banner: bool = True,
    table_heading: Optional[str] = None,
) -> None:
    """Render FraudAnomalyAgent status, distinguishing unavailable, incomplete, flagged, and clean."""
    if not isinstance(anom, dict) or not anom:
        render_alert_box(
            "Fraud Assessment Unavailable",
            "FraudAnomalyAgent output is unavailable; never treated as clean.",
            variant="danger",
        )
        return

    sev = str(anom.get("severity") or "").upper()
    status = str(anom.get("status") or "").upper()
    if (
        anom.get("available") is False
        or sev in {"UNAVAILABLE", "FAILED"}
        or status == "UNAVAILABLE"
    ):
        render_alert_box(
            "Fraud Assessment Unavailable",
            "FraudAnomalyAgent output is unavailable; never treated as clean.",
            variant="danger",
        )
        return

    flags = list(anom.get("flags") or [])
    missing_ev = list(anom.get("missing_evidence") or [])
    unresolved = list(anom.get("unresolved_concerns") or [])

    if show_kv_grid:
        render_kv_grid(
            [
                (
                    "Anomaly Severity",
                    format_fraud_status_display(anom.get("severity")),
                ),
                (
                    "Anomaly Score",
                    f"{float(anom.get('anomaly_score') or 0.0):.1f} / 100",
                ),
                ("Detected Flags", str(len(flags))),
            ],
            columns=3,
        )

    if missing_ev:
        st.info(
            "Unverified due to missing documents (not treated as fraud): "
            + ", ".join(str(x) for x in missing_ev)
        )

    if flags:
        if table_heading:
            st.markdown(f"**{table_heading}**")
        render_banking_table(
            headers=[
                "Rule",
                "Type",
                "Severity",
                "Observed",
                "Expected",
                "Description",
            ],
            rows=[
                [
                    str(f.get("rule_id", "")),
                    str(f.get("anomaly_type", "")),
                    str(f.get("severity", "")),
                    str(f.get("observed_value", "")),
                    str(f.get("expected_value", "")),
                    str(f.get("description", "")),
                ]
                for f in flags
            ],
            pill_columns={2},
        )
        st.caption("Anomalies require human investigation and are NOT proof of fraud.")
    elif (
        status in {"PARTIAL", "REQUIRES_REVIEW", "INCOMPLETE"}
        or bool(missing_ev)
        or bool(unresolved)
    ):
        render_alert_box(
            "Fraud Screening Incomplete",
            "No anomalies fired on currently available files, but screening is incomplete due to missing or unverified evidence; NOT treated as verified clean.",
            variant="warning",
        )
    elif show_clean_banner:
        st.success(
            "No cross-document anomalies detected among complete available documents. "
            "Note: absence of flags is not independent proof of document authenticity."
        )


def render_conflicts_panel(conflicts: List[Any]) -> None:
    """Render cross-agent consistency conflicts explicitly (supports dicts or summary strings)."""
    if not conflicts:
        st.success("No cross-agent consistency contradictions detected.")
        return
    st.error(f"{len(conflicts)} cross-agent consistency conflict(s) detected:")
    for conflict in conflicts:
        if isinstance(conflict, dict):
            cid = conflict.get("conflict_id", "CONFLICT")
            sev = conflict.get("severity", "BLOCKING")
            desc = conflict.get("description", "")
            sources = ", ".join(conflict.get("conflicting_sources", [])) or "N/A"
            auth = conflict.get("authoritative_source", "N/A")
            st.markdown(
                f"- **`{cid}` ({sev})**: {desc}  \n"
                f"  *Sources:* `{sources}` | *Authoritative:* `{auth}`"
            )
        else:
            st.markdown(f"- **`CONFLICT` (BLOCKING)**: {_esc(conflict)}")


def render_human_vs_ai_summary_panel(case_summary: Dict[str, Any]) -> None:
    """Display AI recommendation, pipeline status, human review status, and human decision separately."""
    ai_rec = format_compact_status(
        case_summary.get("ai_recommendation", "NOT_EVALUATED")
    )
    pipe_st = case_summary.get("execution_status") or format_compact_status(
        case_summary.get("pipeline_status", "NOT_STARTED")
    )
    rev_st = format_compact_status(case_summary.get("human_review_status", "PENDING"))
    hum_dec = case_summary.get("human_decision")
    latest_rev = case_summary.get("latest_review")

    hum_dec_disp = format_compact_status(hum_dec) if hum_dec else "Not yet recorded"
    reviewer_note = (
        f"By {latest_rev['reviewer_id']} ({str(latest_rev.get('review_timestamp', ''))[:19].replace('T', ' ')} UTC)"
        if latest_rev
        else "Awaiting underwriter action"
    )

    render_kv_grid(
        [
            ("1. AI Recommendation", ai_rec, "Advisory decision support only"),
            (
                "2. Pipeline Execution",
                pipe_st,
                case_summary.get("execution_detail") or "Automated workflow health",
            ),
            ("3. Human Review Status", rev_st, "Current queue state"),
            ("4. Final Human Decision", hum_dec_disp, reviewer_note),
        ],
        columns=4,
    )

    if latest_rev and latest_rev.get("reviewer_user_id"):
        st.caption(
            f"Verified Reviewer: `{latest_rev.get('reviewer_username') or latest_rev['reviewer_id']}` "
            f"(ID `{latest_rev['reviewer_user_id']}`, Role `{latest_rev.get('reviewer_role') or 'N/A'}`)"
        )
    else:
        try:
            from app.ui.state import (
                get_authenticated_ui_user,
                is_api_mode_enabled,
            )

            api_mode = is_api_mode_enabled()
            auth_user = get_authenticated_ui_user()
        except Exception:
            api_mode = False
            auth_user = None
        # Describe the session that is actually active. A signed-in user is
        # attributed by account in both local and API mode; only an anonymous
        # local session (auth disabled) falls back to typed reviewer IDs.
        if auth_user is not None:
            mode = "API session" if api_mode else "Signed in"
            st.caption(
                f"{mode}: `{auth_user.username}` ({auth_user.role.value.replace('_', ' ').title()}). "
                "Review actions are attributed to this account."
            )
        elif api_mode:
            st.caption("Sign in to record reviewer-attributed actions.")
        else:
            st.caption(
                "Authentication is disabled for this local session, so reviewer IDs are typed in."
            )


# ---------------------------------------------------------------------------
# Workbench components (case header, stage path, decision summary pieces)
# ---------------------------------------------------------------------------


def render_page_title(
    title: str, subtitle: str = "", crumbs: Sequence[str] = ()
) -> None:
    """Render a page title with optional breadcrumb trail and one-line subtitle."""
    crumb_html = ""
    if crumbs:
        parts = [_esc(c) for c in crumbs]
        parts[-1] = f"<b>{parts[-1]}</b>"
        crumb_html = f'<div class="bank-crumbs">{" / ".join(parts)}</div>'
    sub_html = f'<div class="bank-page-sub">{_esc(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f'{crumb_html}<div class="bank-page-title" role="heading" aria-level="1">'
        f"{_esc(title)}</div>{sub_html}",
        unsafe_allow_html=True,
    )


def chip(label: str, variant: Optional[str] = None) -> str:
    """Return HTML for a labelled status chip (never colour alone)."""
    return render_status_pill(label, variant)


def render_stage_path(steps: Sequence[Tuple[str, str]]) -> None:
    """Render the case lifecycle path. Each step is (label, state) with state
    one of ``done``, ``current``, ``blocked`` or ``todo``."""
    cells: List[str] = []
    for idx, (label, state) in enumerate(steps, 1):
        mark = (
            "&#10003;" if state == "done" else ("!" if state == "blocked" else str(idx))
        )
        cls = state if state in {"done", "current", "blocked"} else ""
        cells.append(
            f'<div class="bank-path-step {cls}" title="{_esc(label)}">'
            f'<span class="bank-path-mark">{mark}</span>{_esc(label)}</div>'
        )
    st.markdown(
        '<div class="bank-path" role="list" aria-label="Case progress">'
        + "".join(cells)
        + "</div>",
        unsafe_allow_html=True,
    )


def outcome_html(label: str, variant: str) -> str:
    """Return HTML for a large outcome badge (Approve, Reject, Manual review)."""
    tone = (
        variant
        if variant in {"success", "danger", "warning", "info", "neutral"}
        else "neutral"
    )
    return f'<span class="bank-outcome {tone}">{_esc(label)}</span>'


def reasons_html(rows: Sequence[Tuple[str, str]]) -> str:
    """Return HTML for a compact code + sentence reason list."""
    if not rows:
        return (
            '<div class="bank-sub">No reason codes recorded for this evaluation.</div>'
        )
    items = "".join(
        f"<li><code>{_esc(code)}</code><span>{_esc(text)}</span></li>"
        for code, text in rows
    )
    return f'<ul class="bank-reasons">{items}</ul>'


def risk_meter_html(score: Optional[float]) -> str:
    """Return HTML for a 0–100 risk meter with low / medium / high zones."""
    if score is None:
        return '<div class="bank-sub">Risk score unavailable.</div>'
    pos = max(0.0, min(100.0, float(score)))
    return (
        '<div class="bank-meter" role="img" '
        f'aria-label="Risk score {pos:.1f} out of 100">'
        f'<div class="bank-meter-track"><span class="bank-meter-pin" style="left:{pos:.1f}%"></span></div>'
        '<div class="bank-meter-scale"><span>0 Low</span><span>Medium</span><span>High 100</span></div>'
        "</div>"
    )


# Risk-o-meter band colours, low to high (one per model tier band).
RISK_BAND_COLOURS = ("#3FA77A", "#E3C25A", "#E8A04B", "#C2412D")


def risk_gauge_html(score: Optional[float], tier: str = "", sub: str = "") -> str:
    """Return the Risk-o-meter: a segmented semicircle with one segment per
    model tier band (Low < 35, Medium < 55, Borderline < 72, High), a needle
    at the score, the band name, and a legend with the active band in bold."""
    import math

    from app.ui.viewmodels import RISK_BANDS

    cx, cy, radius, gap = 120.0, 120.0, 92.0, 0.6  # gap in score points
    pos = None if score is None else max(0.0, min(100.0, float(score)))
    active = -1
    if pos is not None:
        active = next(
            (i for i, (lo, hi, _) in enumerate(RISK_BANDS) if lo <= pos < hi),
            len(RISK_BANDS) - 1,
        )

    def _pt(value: float) -> str:
        theta = math.pi * (1 - value / 100)
        return (
            f"{cx + radius * math.cos(theta):.2f} {cy - radius * math.sin(theta):.2f}"
        )

    segments = []
    for i, ((lo, hi, _), colour) in enumerate(zip(RISK_BANDS, RISK_BAND_COLOURS)):
        stroke = colour if pos is not None else "var(--bank-border-strong)"
        opacity = 1.0 if i == active else (0.5 if pos is not None else 0.6)
        segments.append(
            f'<path d="M {_pt(lo + gap)} A {radius:.0f} {radius:.0f} 0 0 1 {_pt(hi - gap)}" '
            f'fill="none" stroke="{stroke}" stroke-width="24" opacity="{opacity}"></path>'
        )
    needle = ""
    if pos is not None:
        theta = math.pi * (1 - pos / 100)
        x = cx + 74 * math.cos(theta)
        y = cy - 74 * math.sin(theta)
        needle = (
            f'<line x1="120" y1="120" x2="{x:.1f}" y2="{y:.1f}" stroke="currentColor" '
            'stroke-width="5" stroke-linecap="round"></line>'
        )
    hub = "currentColor" if pos is not None else "var(--bank-border-strong)"
    big = "—" if pos is None else f"{pos:.1f}"
    label = f"Risk score {big} out of 100" + (f", {tier}" if tier else "")
    svg = (
        f'<svg viewBox="0 0 240 142" role="img" aria-label="{_esc(label)}" '
        'style="color: var(--bank-text)">'
        f"{''.join(segments)}{needle}"
        f'<circle cx="120" cy="120" r="9" fill="{hub}"></circle>'
        '<text x="22" y="140" font-size="11" fill="var(--bank-muted)">Low</text>'
        '<text x="218" y="140" font-size="11" text-anchor="end" fill="var(--bank-muted)">High</text>'
        "</svg>"
    )
    if pos is None:
        head = '<div class="risk-level"><i style="background:var(--bank-border-strong)"></i>Not scored yet</div>'
    else:
        band_name = RISK_BANDS[active][2]
        head = (
            f'<div class="risk-level"><i style="background:{RISK_BAND_COLOURS[active]}"></i>'
            f"{_esc(band_name)}<small> · {_esc(big)} / 100</small></div>"
        )
    legend = "".join(
        f'<span class="{"on" if i == active else ""}"><i style="background:{colour}"></i>'
        f"{_esc(name)} <em>{lo:.0f}–{hi:.0f}</em></span>"
        for i, ((lo, hi, name), colour) in enumerate(zip(RISK_BANDS, RISK_BAND_COLOURS))
    )
    return (
        f'<div class="risk-meter bento-gauge">{svg}{head}'
        + (f'<div class="risk-sub">{_esc(sub)}</div>' if sub else "")
        + f'<div class="risk-legend">{legend}</div></div>'
    )


def checks_html(rows: Sequence[Tuple[str, str]]) -> str:
    """Return HTML for a pass/fail checklist. Each row is (state, text) with
    state one of ``pass``, ``fail``, ``warn`` or ``na``."""
    symbols = {"pass": "&#10003;", "fail": "&#10005;", "warn": "!", "na": "&ndash;"}
    items = "".join(
        f'<li><span class="bank-check-icon {s if s in symbols else "na"}">'
        f"{symbols.get(s, '&ndash;')}</span><span>{_esc(text)}</span></li>"
        for s, text in rows
    )
    return f'<ul class="bank-checks">{items}</ul>'


# ---------------------------------------------------------------------------
# Home: needs-attention rows, quick start and the case board
# ---------------------------------------------------------------------------

_TONE_ICONS = {
    "danger": "error",
    "warning": "forum",
    "info": "hourglass_top",
    "success": "check_circle",
    "neutral": "rate_review",
    "teal": "rate_review",
    "purple": "rate_review",
}


def material_icon(name: str) -> str:
    """Return a Material Symbols glyph (the icon font Streamlit already loads)."""
    return f'<span class="bank-icon" aria-hidden="true">{_esc(name)}</span>'


def attention_row_html(name: str, applicant_id: str, badge: str, reason: str) -> str:
    """One row of the Home "Needs attention" list: a tone square with an icon,
    who and which case, the status, and why it waits."""
    low = str(badge).lower()
    if "fail" in low or "incomplete" in low or "missing" in low:
        tone = "danger"
    elif "partial" in low or "info" in low:
        tone = "warning"
    elif "awaiting evaluation" in low:
        tone = "info"
    else:
        tone = status_variant_for(badge)
    return (
        '<div class="home-attn">'
        f'<div class="home-attn-icon tone-{_esc(tone)}">'
        f"{material_icon(_TONE_ICONS.get(tone, 'rate_review'))}</div>"
        '<div class="home-attn-main">'
        f'<div class="home-attn-head"><b>{_esc(name)}</b>'
        f'<span class="home-id">{_esc(applicant_id)}</span>'
        f"{render_status_pill(badge, tone)}</div>"
        f'<div class="home-attn-text">{_esc(reason)}</div>'
        "</div></div>"
    )


def quick_start_html(eyebrow: str, title: str, text: str) -> str:
    """Heading block of the navy quick-start tile."""
    return (
        f'<div class="home-quick-eyebrow">{_esc(eyebrow)}</div>'
        f'<div class="home-quick-title">{_esc(title)}</div>'
        f'<div class="home-quick-text">{_esc(text)}</div>'
    )


def board_column_head_html(title: str, sub: str, count: int, dot_token: str) -> str:
    """Header of one board column: coloured dot, stage name, count, meaning."""
    return (
        '<div class="home-col-head">'
        f'<span class="home-col-dot" style="background:var(--bank-{_esc(dot_token)})"></span>'
        f'<b>{_esc(title)}</b><span class="home-col-count">{int(count)}</span></div>'
        f'<div class="home-col-sub">{_esc(sub)}</div>'
    )


def board_card_html(
    name: str,
    applicant_id: str,
    amount_text: str,
    tenure: Any,
    line: str,
    tone: str,
) -> str:
    """A case card on the Home board (the whole card is a button)."""
    try:
        tenure_text = f" · {int(tenure)} months" if tenure not in (None, "") else ""
    except (TypeError, ValueError):
        tenure_text = ""
    return (
        '<div class="home-card">'
        f'<div class="home-card-top"><b>{_esc(name)}</b>'
        f'<span class="home-id">{_esc(applicant_id)}</span></div>'
        f'<div class="home-card-amt">{_esc(amount_text)}{_esc(tenure_text)}</div>'
        f'<div class="home-card-line tone-{_esc(tone)}">{_esc(line)}</div>'
        "</div>"
    )


def glance_html(items: Sequence[Tuple[str, Any, str]]) -> str:
    """Compact "at a glance" tile: (label, value, note) per figure."""
    cells = "".join(
        f'<div><div class="glance-label">{_esc(label)}</div>'
        f'<div class="glance-value">{_esc(value)}</div>'
        f'<div class="glance-note">{_esc(note)}</div></div>'
        for label, value, note in items
    )
    return (
        '<div class="bento-tile glance"><div class="foir-section-title">At a glance</div>'
        f'<div class="glance-grid">{cells}</div></div>'
    )
