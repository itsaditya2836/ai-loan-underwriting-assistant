"""Case page tools: verdict explainer, document viewer, what-if simulator,
AI-verdict override and the PDF decision report.

Each tool reads the case data the Case page already loaded (``record``,
``ctx``, ``loaded``) and the same services and API client the rest of the
workbench uses, so RBAC, maker-checker and the append-only review ledger stay
in force. Colours come from the design tokens (``--bank-*`` CSS variables), so
the tools follow the active theme and dark mode.
"""

from __future__ import annotations

import base64
from typing import Any, Dict, List, Mapping, Optional

import streamlit as st

from app.auth.permissions import Permission, check_permission
from app.decision.explainer import VerdictExplanation, explain_verdict
from app.decision.what_if import Scenario, compare
from app.document_processing.field_mismatch import (
    count_flags,
    document_field_rows,
    is_money_field,
)
from app.eligibility.policy import EligibilityPolicy
from app.review.override import (
    OVERRIDE_MIN_REASON_LENGTH,
    is_ai_override,
    normalize_recommendation,
)
from app.schemas.review import HumanReviewAction, ReviewStatus
from app.ui.api_client import ApiClientError
from app.ui.components import _esc, checks_html, chip, format_compact_status

TOOLS_CSS = """
<style>
.uwt-bars{display:flex;flex-direction:column;gap:7px;margin:6px 0 4px}
.uwt-row{display:grid;grid-template-columns:minmax(120px,34%) 1fr 92px;align-items:center;gap:10px;font-size:.86rem}
.uwt-name{color:var(--bank-text);text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.uwt-track{position:relative;height:14px;border-radius:7px;background:var(--bank-surface-alt)}
.uwt-track:before{content:"";position:absolute;left:50%;top:-3px;bottom:-3px;width:1px;background:var(--bank-border-strong)}
.uwt-bar{position:absolute;top:2px;height:10px;border-radius:5px}
.uwt-bar.up{left:50%;background:var(--bank-danger-fg)}
.uwt-bar.down{right:50%;background:var(--bank-success-fg)}
.uwt-val{white-space:nowrap;font-variant-numeric:tabular-nums;font-weight:600;color:var(--bank-text-secondary)}
.uwt-val.up{color:var(--bank-danger-fg)}.uwt-val.down{color:var(--bank-success-fg)}
.uwt-src{font-size:.7rem;color:var(--bank-muted);margin-left:4px;font-weight:400}
.uwt-legend{display:flex;justify-content:center;gap:18px;font-size:.75rem;color:var(--bank-muted);margin:6px 0 2px}
.uwt-legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:5px;vertical-align:-1px}
.uwt-fields{width:100%;border-collapse:collapse;font-size:.85rem}
.uwt-fields th{text-align:left;font-weight:600;color:var(--bank-muted);font-size:.75rem;padding:6px 8px;border-bottom:1px solid var(--bank-border)}
.uwt-fields td{padding:7px 8px;border-bottom:1px solid var(--bank-border);vertical-align:top;color:var(--bank-text)}
.uwt-fields tr.bad td{background:var(--bank-danger-bg);color:var(--bank-danger-fg)}
.uwt-fields tr.bad td:first-child{box-shadow:inset 3px 0 0 var(--bank-danger-fg)}
.uwt-fields tr.warn td{background:var(--bank-warning-bg)}
.uwt-fields .note{display:block;font-size:.74rem;opacity:.9;margin-top:2px}
.uwt-page{border:1px solid var(--bank-border);border-radius:var(--bank-r-md,10px);overflow:hidden;background:#fff}
.uwt-page img{width:100%;display:block}
.uwt-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:8px 0}
.uwt-kpi{border:1px solid var(--bank-border);border-radius:var(--bank-r-md,10px);padding:10px 12px;background:var(--bank-surface)}
.uwt-kpi .l{font-size:.72rem;color:var(--bank-muted);text-transform:uppercase;letter-spacing:.04em}
.uwt-kpi .v{font-size:1.25rem;font-weight:700;color:var(--bank-text);margin-top:2px;font-variant-numeric:tabular-nums}
.uwt-kpi .d{font-size:.78rem;margin-top:2px;color:var(--bank-muted)}
.uwt-kpi .d.worse{color:var(--bank-danger-fg)}.uwt-kpi .d.better{color:var(--bank-success-fg)}
.uwt-kpi.bad{border-color:var(--bank-danger-border);background:var(--bank-danger-bg)}
@media (max-width:760px){.uwt-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
"""


def _inject_css() -> None:
    st.markdown(TOOLS_CSS, unsafe_allow_html=True)


def _title(text: str, extra: str = "") -> str:
    return f'<div class="bank-card-title">{_esc(text)} {extra}</div>'


def _money(value: Any) -> str:
    try:
        return f"₹{float(value):,.0f}"
    except (TypeError, ValueError):
        return "—"


# ---------------------------------------------------------------------------
# 1. Why this verdict
# ---------------------------------------------------------------------------


def factor_bars_html(explanation: VerdictExplanation, limit: int = 8) -> str:
    """Diverging bars, scaled to the largest effect shown."""
    factors = explanation.factors[:limit]
    if not factors:
        return ""
    span = max(abs(f.points) for f in factors) or 1.0
    rows = []
    for f in factors:
        cls = "up" if f.points > 0 else "down"
        width = max(1.5, abs(f.points) / span * 50.0)
        src = '<span class="uwt-src">docs</span>' if f.source == "documents" else ""
        rows.append(
            f'<div class="uwt-row" title="{_esc(f.detail)}">'
            f'<div class="uwt-name">{_esc(f.label)}</div>'
            f'<div class="uwt-track"><span class="uwt-bar {cls}" style="width:{width:.1f}%"></span></div>'
            f'<div class="uwt-val {cls}">{f.points:+.1f}{src}</div></div>'
        )
    legend = (
        '<div class="uwt-legend"><span><i style="background:var(--bank-success-fg)"></i>lowers risk</span>'
        '<span><i style="background:var(--bank-danger-fg)"></i>raises risk</span></div>'
    )
    return f'<div class="uwt-bars">{"".join(rows)}</div>{legend}'


def render_verdict_explainer(ctx: Optional[Mapping[str, Any]]) -> None:
    explanation = explain_verdict(ctx)
    if explanation is None:
        return
    _inject_css()
    rec = format_compact_status(explanation.recommendation)
    with st.container(border=True, key="uwt_explainer"):
        st.markdown(
            _title("Why this verdict", chip(f"AI: {rec}"))
            + '<div class="bento-sub">Points each input adds to or removes from this '
            "applicant's 0–100 risk score (risk model attributions; the documents bar "
            "is the score change when the model reads the documents' figures). Hover a "
            "bar for detail.</div>",
            unsafe_allow_html=True,
        )
        bars = factor_bars_html(explanation)
        st.markdown(
            bars or f'<div class="bank-sub">{_esc(explanation.note)}</div>',
            unsafe_allow_html=True,
        )
        left, right = st.columns(2, gap="medium")
        with left:
            drivers = explanation.verdict_drivers[:6]
            st.markdown(
                '<div class="bank-label" style="margin-top:8px">What decided the recommendation</div>'
                + (
                    checks_html([("fail", d) for d in drivers])
                    if drivers
                    else '<div class="bank-sub">No blocking factor or failed rule.</div>'
                ),
                unsafe_allow_html=True,
            )
        with right:
            pros = explanation.supporting[:6]
            st.markdown(
                '<div class="bank-label" style="margin-top:8px">In the applicant\'s favour</div>'
                + (
                    checks_html([("pass", p) for p in pros])
                    if pros
                    else '<div class="bank-sub">None recorded.</div>'
                ),
                unsafe_allow_html=True,
            )


# ---------------------------------------------------------------------------
# 3. Document viewer
# ---------------------------------------------------------------------------


def _page_png(
    client: Any, application_id: str, filename: str, page: int
) -> tuple[Optional[bytes], int, str]:
    """(png, page_count, error) for one page, cached for the session."""
    cache: Dict[Any, Any] = st.session_state.setdefault("_uwt_page_cache", {})
    key = (application_id, filename, page)
    if key in cache:
        return cache[key]
    try:
        if client is not None:
            resp = client.get_document_page(application_id, filename, page)
            out = (
                base64.b64decode(resp["image_png_base64"]),
                int(resp.get("page_count") or 1),
                "",
            )
        else:
            from app.document_processing.page_preview import (
                render_page,
                resolve_document_path,
            )
            from app.ui.services import get_documents_base_dir

            preview = render_page(
                resolve_document_path(
                    get_documents_base_dir(), application_id, filename
                ),
                page,
            )
            out = (preview.png, preview.page_count, "")
    except ApiClientError as exc:
        out = (None, 1, exc.message)
    except Exception as exc:  # file gone or unreadable: show why, keep the page
        out = (None, 1, str(exc) or "Preview unavailable.")
    if out[0] is not None:
        cache[key] = out
    return out


def fields_table_html(rows: List[Dict[str, Any]]) -> str:
    body = []
    for r in rows:
        cls = {
            "mismatch": "bad",
            "invalid": "bad",
            "conflict": "bad",
            "ambiguous": "warn",
        }.get(r["status"], "")
        value = r["value"]
        if is_money_field(r["field"]):
            value = _money(value)
        note = f'<span class="note">{_esc(r["note"])}</span>' if r["note"] else ""
        body.append(
            f'<tr class="{cls}"><td>{_esc(r["label"])}</td><td>{_esc(value)}{note}</td>'
            f'<td>{_esc(r["form_value"] or "—")}</td><td>{r["page"]}</td></tr>'
        )
    return (
        '<table class="uwt-fields"><thead><tr><th>Field</th><th>In the document</th>'
        f'<th>On the form</th><th>Page</th></tr></thead><tbody>{"".join(body)}</tbody></table>'
    )


@st.fragment
def render_document_viewer(
    application_id: str,
    record: Mapping[str, Any],
    ctx: Optional[Mapping[str, Any]],
    client: Any,
) -> None:
    package = (ctx or {}).get("document_package") or {}
    docs = [d for d in package.get("documents_found") or [] if d.get("filename")]
    if not docs:
        return
    _inject_css()
    conflicts = (ctx or {}).get("consistency_conflicts") or []
    flagged = {
        d["filename"]: count_flags(document_field_rows(d, record, conflicts, package))
        for d in docs
    }
    with st.container(border=True, key="uwt_doc_viewer"):
        total = sum(flagged.values())
        st.markdown(
            _title(
                "Document viewer",
                (
                    chip(f"{total} field{'s' if total != 1 else ''} disagree", "danger")
                    if total
                    else chip("Fields agree with the form", "success")
                ),
            ),
            unsafe_allow_html=True,
        )
        names = [d["filename"] for d in docs]
        c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
        with c1:
            chosen = st.selectbox(
                "Document",
                names,
                format_func=lambda n: (
                    f"{n}  ·  {flagged[n]} flagged" if flagged[n] else n
                ),
                key=f"uwt_doc_pick_{application_id}",
            )
        doc = next(d for d in docs if d["filename"] == chosen)
        page_count = max(int(doc.get("page_count") or 1), 1)
        with c2:
            page = (
                int(
                    st.number_input(
                        "Page",
                        min_value=1,
                        max_value=page_count,
                        value=1,
                        key=f"uwt_doc_page_{application_id}_{chosen}",
                    )
                )
                if page_count > 1
                else 1
            )
        left, right = st.columns([5, 6], gap="medium")
        with left:
            png, _, error = _page_png(client, application_id, chosen, page)
            if png is not None:
                st.markdown(
                    f'<div class="uwt-page"><img alt="{_esc(chosen)} page {page}" '
                    f'src="data:image/png;base64,{base64.b64encode(png).decode()}"/></div>',
                    unsafe_allow_html=True,
                )
                st.caption(
                    f"{chosen} · page {page} of {page_count} · rendered on the server"
                )
            else:
                st.info(f"Preview unavailable: {error}")
        with right:
            rows = document_field_rows(doc, record, conflicts, package)
            st.markdown(
                (
                    fields_table_html(rows)
                    if rows
                    else '<div class="bank-sub">No fields were extracted from this document.</div>'
                ),
                unsafe_allow_html=True,
            )
            if str(doc.get("document_type")) == "loan_application":
                st.caption(
                    "The application form repeats the applicant's own declaration, so it is "
                    "not checked against itself."
                )


# ---------------------------------------------------------------------------
# 4. What-if simulator
# ---------------------------------------------------------------------------


def _kpi(
    label: str, value: str, delta: str = "", tone: str = "", bad: bool = False
) -> str:
    return (
        f'<div class="uwt-kpi{" bad" if bad else ""}"><div class="l">{_esc(label)}</div>'
        f'<div class="v">{_esc(value)}</div><div class="d {tone}">{_esc(delta)}</div></div>'
    )


def _delta_text(
    value: Optional[float], fmt: str, *, higher_is_worse: bool = True
) -> tuple:
    if value is None or abs(value) < 1e-9:
        return "no change", ""
    worse = value > 0 if higher_is_worse else value < 0
    return fmt.format(value), "worse" if worse else "better"


def _set_state(values: Mapping[str, Any]) -> None:
    for key, val in values.items():
        st.session_state[key] = val


@st.fragment
def render_what_if(
    application_id: str, record: Mapping[str, Any], ctx: Optional[Mapping[str, Any]]
) -> None:
    try:
        from app.decision.what_if import default_scenario

        base = default_scenario(record)
    except Exception as exc:  # incomplete profile: nothing to simulate
        st.info(f"The what-if simulator needs a complete applicant profile ({exc}).")
        return
    _inject_css()
    policy = EligibilityPolicy.default_policy()
    doc_income = (
        (((ctx or {}).get("risk") or {}).get("documentary_basis") or {}).get(
            "documentary_values"
        )
        or {}
    ).get("monthly_income")
    k = f"uwt_wi_{application_id}"
    defaults = {
        f"{k}_amount": int(base.loan_amount),
        f"{k}_tenure": int(base.loan_tenure),
        f"{k}_income": int(base.monthly_income),
    }
    for key, val in defaults.items():
        st.session_state.setdefault(key, val)

    with st.container(border=True, key="uwt_what_if"):
        st.markdown(
            _title("What-if simulator", chip("Simulation · not saved", "info"))
            + '<div class="bento-sub">Move a slider to recompute the EMI, post-loan FOIR, '
            "policy eligibility and risk score with the same rules and risk model the agents "
            "used, on the form's other figures.</div>",
            unsafe_allow_html=True,
        )
        amount_max = int(max(policy.max_loan_amount, base.loan_amount))
        income_max = int(max(base.monthly_income * 2, 100_000))
        s1, s2, s3 = st.columns(3, gap="medium")
        with s1:
            amount = st.slider(
                "Loan amount (₹)",
                min_value=int(policy.min_loan_amount),
                max_value=amount_max,
                step=10_000,
                format="₹%d",
                key=f"{k}_amount",
            )
        with s2:
            tenure = st.slider(
                "Tenure (months)",
                min_value=int(policy.min_loan_tenure_months),
                max_value=int(max(policy.max_loan_tenure_months, base.loan_tenure)),
                step=6 if base.loan_tenure % 6 == 0 else 1,
                key=f"{k}_tenure",
            )
        with s3:
            income = st.slider(
                "Monthly income (₹)",
                min_value=0,
                max_value=income_max,
                step=1_000,
                format="₹%d",
                key=f"{k}_income",
            )
        b1, b2, _ = st.columns([1.3, 1.6, 3])
        # Callbacks run before the sliders are rebuilt, so they may set them.
        with b1:
            st.button(
                "Reset to the form",
                key=f"{k}_reset",
                width="stretch",
                on_click=_set_state,
                args=(defaults,),
            )
        with b2:
            if doc_income:
                st.button(
                    f"Use documents' income ({_money(doc_income)})",
                    key=f"{k}_docinc",
                    width="stretch",
                    on_click=_set_state,
                    args=(
                        {
                            f"{k}_income": int(
                                min(max(float(doc_income), 0), income_max)
                            )
                        },
                    ),
                )

        try:
            result = compare(
                record,
                Scenario(
                    loan_amount=float(amount),
                    loan_tenure=int(tenure),
                    monthly_income=float(income),
                ),
            )
        except ValueError as exc:
            st.warning(str(exc))
            return
        b, s = result.baseline, result.scenario
        emi_d, emi_t = _delta_text(result.emi_delta, "{:+,.0f} vs form")
        foir_d, foir_t = _delta_text(result.foir_delta, "{:+.1f} pts vs form")
        risk_d, risk_t = _delta_text(result.risk_delta, "{:+.1f} vs form")
        elig_changed = s.eligibility_status != b.eligibility_status
        st.markdown(
            '<div class="uwt-kpis">'
            + _kpi("Monthly EMI", _money(s.emi), emi_d, emi_t)
            + _kpi(
                "Post-loan FOIR",
                f"{s.post_loan_foir:.1f}%" if s.post_loan_foir is not None else "—",
                f"{foir_d} · cap {s.foir_cap:.0f}%",
                foir_t,
                bad=s.over_foir_cap,
            )
            + _kpi(
                "Risk score",
                f"{s.risk_score:.1f}",
                f"{format_compact_status(s.risk_category)} · {risk_d}",
                risk_t,
            )
            + _kpi(
                "Policy eligibility",
                format_compact_status(s.eligibility_status),
                (
                    f"was {format_compact_status(b.eligibility_status)}"
                    if elig_changed
                    else "no change"
                ),
                (
                    "worse"
                    if elig_changed and s.eligibility_status != "ELIGIBLE"
                    else ("better" if elig_changed else "")
                ),
                bad=s.eligibility_status == "INELIGIBLE",
            )
            + "</div>",
            unsafe_allow_html=True,
        )
        notes = []
        if s.rules_failed:
            notes.append(
                "Rules that would fail: "
                + ", ".join(r.replace("_", " ").title() for r in s.rules_failed)
                + "."
            )
        if s.max_eligible_amount is not None:
            notes.append(
                f"Largest amount the policy allows at this income and tenure: {_money(s.max_eligible_amount)}."
            )
        if s.risk_method != "ML_RANDOM_FOREST":
            notes.append(
                "Risk model unavailable here, so the baseline scorer was used."
            )
        if notes:
            st.caption(" ".join(notes))


# ---------------------------------------------------------------------------
# 5. Override the AI verdict
# ---------------------------------------------------------------------------

_OPEN_STATUSES = {
    ReviewStatus.PENDING.value,
    ReviewStatus.IN_REVIEW.value,
    ReviewStatus.ADDITIONAL_INFO_REQUESTED.value,
    ReviewStatus.INVESTIGATION_REQUIRED.value,
}


def override_target(ai_recommendation: Any) -> Optional[str]:
    """The decision that would override this AI recommendation, if any."""
    return {"APPROVE": "REJECT", "REJECT": "APPROVE"}.get(
        normalize_recommendation(ai_recommendation)
    )


def render_override_panel(
    application_id: str,
    loaded: Mapping[str, Any],
    client: Any,
    role: Any,
    auth_user: Any,
) -> None:
    ctx = loaded.get("ctx") or {}
    case_summary = loaded.get("case_summary") or {}
    ai_rec = str(
        case_summary.get("ai_recommendation") or ctx.get("recommendation") or ""
    )
    if not ctx or ai_rec in {"", "NOT_EVALUATED"}:
        return
    status = str(
        loaded.get("live_review_status")
        or case_summary.get("human_review_status")
        or "PENDING"
    )
    latest = case_summary.get("latest_review") or {}
    target = override_target(ai_rec)

    with st.container(border=True, key="uwt_override"):
        st.markdown(
            _title(
                "Override the AI verdict", chip(f"AI: {format_compact_status(ai_rec)}")
            ),
            unsafe_allow_html=True,
        )
        # Already decided: say whether that decision overrode the AI.
        decision = case_summary.get("human_decision")
        if decision:
            if is_ai_override(ai_rec, decision):
                st.markdown(
                    f'<div class="bank-flagline bad"><span>!</span><span>Overridden: '
                    f"{_esc(latest.get('reviewer_username') or latest.get('reviewer_id') or 'a reviewer')} "
                    f"recorded {_esc(format_compact_status(decision))} against the AI's "
                    f"{_esc(format_compact_status(ai_rec))}. Reason: "
                    f"{_esc(latest.get('decision_reason') or '')}</span></div>",
                    unsafe_allow_html=True,
                )
            else:
                st.caption(
                    f"The human decision ({format_compact_status(decision)}) agrees with the AI. "
                    "A supervisor can correct it from the decision workbench."
                )
            return
        if target is None:
            st.caption(
                "The AI made no final call (manual review), so there is nothing to override. "
                "Record the decision in the decision workbench."
            )
            return
        # No role: local mode with sign-in turned off, as elsewhere in the UI.
        if role is not None and not check_permission(
            role, Permission.REVIEW_SUBMIT_DECISION
        ):
            st.caption(
                "Only underwriters, supervisors and administrators can override the AI. "
                "Your role can view the case."
            )
            return
        if status not in _OPEN_STATUSES:
            st.caption(
                f"The case is {format_compact_status(status)}; it cannot be overridden here."
            )
            return
        source_run_id = case_summary.get("source_run_id") or ctx.get("run_id")
        if not source_run_id:
            st.caption("No recorded evaluation run to attach the decision to.")
            return

        st.markdown(
            f'<div class="bento-sub">Record <b>{_esc(format_compact_status(target))}</b> instead of the '
            f"AI's {_esc(format_compact_status(ai_rec))}. The reason goes into the append-only audit "
            "trail with your name and role; maker-checker rules still apply.</div>",
            unsafe_allow_html=True,
        )
        key = f"uwt_ovr_{application_id}_{source_run_id}"
        reason = st.text_area(
            f"Reason for overriding (at least {OVERRIDE_MIN_REASON_LENGTH} characters)",
            key=f"{key}_reason",
            max_chars=500,
            placeholder="What evidence outweighs the AI's recommendation?",
        )
        confirm = st.checkbox(
            f"I confirm this {format_compact_status(target).lower()} decision overrides the AI recommendation.",
            key=f"{key}_confirm",
        )
        long_enough = len(" ".join(reason.split())) >= OVERRIDE_MIN_REASON_LENGTH
        if st.button(
            f"Override and {format_compact_status(target).lower()}",
            key=f"{key}_submit",
            type="primary",
            disabled=not (long_enough and confirm),
        ):
            action = (
                HumanReviewAction.APPROVE
                if target == "APPROVE"
                else HumanReviewAction.REJECT
            )
            payload = {
                "source_run_id": source_run_id,
                "application_id": application_id,
                "action": action.value,
                "decision_reason": reason.strip(),
                "comments": f"AI override: AI recommended {ai_rec}, reviewer decided {target}.",
                "expected_previous_status": status,
                "confirmed": True,
            }
            if client is not None:
                try:
                    client.submit_review(payload)
                except ApiClientError as exc:
                    st.error(exc.message)
                    return
            else:
                from app.review.service import submit_human_review_safe

                payload.update(
                    {
                        "reviewer_id": getattr(auth_user, "username", None)
                        or "local_reviewer",
                        "reviewer_user_id": getattr(auth_user, "user_id", None),
                        "reviewer_username": getattr(auth_user, "username", None),
                        "reviewer_role": getattr(
                            getattr(auth_user, "role", None), "value", None
                        ),
                    }
                )
                res = submit_human_review_safe(payload)
                if not res["saved"]:
                    st.error(res["error"])
                    return
            st.session_state["_ui_results_workflow_notice"] = (
                f"Override recorded: {format_compact_status(target)} (AI said "
                f"{format_compact_status(ai_rec)})."
            )
            st.rerun()


# ---------------------------------------------------------------------------
# 8. PDF decision report
# ---------------------------------------------------------------------------


def render_report_button(
    record: Mapping[str, Any],
    ctx: Optional[Mapping[str, Any]],
    case_summary: Mapping[str, Any],
    auth_user: Any,
    *,
    key: str,
    width: str = "stretch",
) -> None:
    if not ctx or ctx.get("in_progress"):
        return
    from app.reports.decision_report import build_decision_report, report_filename

    who = None
    if auth_user is not None:
        role = getattr(getattr(auth_user, "role", None), "value", "")
        who = f"{getattr(auth_user, 'username', '')} ({role.replace('_', ' ').title()})"

    def _build() -> bytes:
        return build_decision_report(
            record=record, ctx=ctx, case_summary=case_summary, generated_by=who
        )

    st.download_button(
        "Download decision report (PDF)",
        data=_build,
        file_name=report_filename(
            str(ctx.get("application_id") or record.get("applicant_id") or "")
        ),
        mime="application/pdf",
        key=key,
        icon=":material/picture_as_pdf:",
        width=width,
        on_click="ignore",
    )


__all__ = [
    "factor_bars_html",
    "fields_table_html",
    "override_target",
    "render_document_viewer",
    "render_override_panel",
    "render_report_button",
    "render_verdict_explainer",
    "render_what_if",
]
