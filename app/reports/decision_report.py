"""One-page-per-section PDF decision report for a case.

Built with ReportLab from the same case context the Case page shows (the
recorded run or workflow state), the verdict explanation from
``app.decision.explainer`` and the human review history. Values are the ones
already masked for display; nothing is recomputed or invented here.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.decision.explainer import VerdictExplanation, explain_verdict
from app.review.override import is_ai_override

INK = colors.HexColor("#0F172A")
MUTED = colors.HexColor("#64748B")
LINE = colors.HexColor("#E2E8F0")
SOFT = colors.HexColor("#F8FAFC")
UP = colors.HexColor("#DC2626")  # raises risk
DOWN = colors.HexColor("#16A34A")  # lowers risk
ACCENT = colors.HexColor("#4F46E5")

DISCLAIMER = (
    "Decision support only. The AI recommendation is advisory; an authorised "
    "underwriter makes and records the final lending decision. Generated from "
    "the recorded evaluation; personal identifiers are masked."
)


def _inr(value: Any) -> str:
    try:
        return f"INR {float(value):,.0f}"
    except (TypeError, ValueError):
        return "n/a"


def _pct(value: Any) -> str:
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return "n/a"


def _label(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return "n/a"
    return text.replace("_", " ").title() if text.isupper() else text


def _styles() -> Dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    body = ParagraphStyle(
        "body", parent=base["BodyText"], fontSize=9, leading=12.5, textColor=INK
    )
    return {
        "title": ParagraphStyle(
            "title",
            parent=base["Title"],
            fontSize=18,
            leading=22,
            alignment=TA_LEFT,
            textColor=INK,
            spaceAfter=2,
        ),
        "sub": ParagraphStyle("sub", parent=body, textColor=MUTED, fontSize=8.5),
        "h2": ParagraphStyle(
            "h2",
            parent=base["Heading2"],
            fontSize=11.5,
            leading=14,
            textColor=INK,
            spaceBefore=10,
            spaceAfter=5,
        ),
        "body": body,
        "small": ParagraphStyle("small", parent=body, fontSize=8, leading=10.5),
        "cell": ParagraphStyle("cell", parent=body, fontSize=8, leading=10),
    }


def _esc(text: Any) -> str:
    return (
        str(text if text is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _table(
    rows: Sequence[Sequence[Any]],
    widths: Sequence[float],
    styles: Dict[str, ParagraphStyle],
    *,
    header: bool = True,
    highlight_rows: Sequence[int] = (),
) -> Table:
    data = [
        [
            (
                c
                if not isinstance(c, (str, int, float))
                else Paragraph(_esc(c), styles["cell"])
            )
            for c in row
        ]
        for row in rows
    ]
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    cmds: List[Any] = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
    ]
    if header:
        cmds += [("BACKGROUND", (0, 0), (-1, 0), SOFT)]
    for r in highlight_rows:
        cmds.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#FEF2F2")))
    t.setStyle(TableStyle(cmds))
    return t


def factor_chart(explanation: VerdictExplanation, width: float = 174 * mm) -> Drawing:
    """Diverging horizontal bars: red raises risk, green lowers it."""
    factors = explanation.factors[:8]
    row_h, top_pad, bottom_pad = 17.0, 6.0, 18.0
    height = len(factors) * row_h + top_pad + bottom_pad
    d = Drawing(width, height)
    label_w = 150.0
    plot_x0, plot_x1 = label_w, width - 34.0
    zero_x = (plot_x0 + plot_x1) / 2.0
    span = max([abs(f.points) for f in factors] + [1.0])
    scale = (plot_x1 - zero_x) / span
    for i, f in enumerate(factors):
        y = height - top_pad - (i + 1) * row_h + 4
        d.add(
            String(
                label_w - 8,
                y + 2,
                f.label,
                fontSize=7.5,
                fillColor=INK,
                textAnchor="end",
            )
        )
        w = f.points * scale
        x = zero_x if w >= 0 else zero_x + w
        d.add(
            Rect(
                x,
                y,
                abs(w),
                9,
                fillColor=UP if f.points > 0 else DOWN,
                strokeColor=None,
            )
        )
        tx = zero_x + w + (4 if w >= 0 else -4)
        d.add(
            String(
                tx,
                y + 2,
                f"{f.points:+.1f}",
                fontSize=7,
                fillColor=INK,
                textAnchor="start" if w >= 0 else "end",
            )
        )
    d.add(
        Line(
            zero_x,
            bottom_pad - 4,
            zero_x,
            height - 2,
            strokeColor=MUTED,
            strokeWidth=0.6,
        )
    )
    d.add(
        String(
            zero_x - 6, 4, "lowers risk", fontSize=7, fillColor=DOWN, textAnchor="end"
        )
    )
    d.add(String(zero_x + 6, 4, "raises risk", fontSize=7, fillColor=UP))
    return d


def _mismatch_rows(
    record: Mapping[str, Any], ctx: Mapping[str, Any]
) -> List[List[str]]:
    risk = ctx.get("risk") or {}
    doc_values = (risk.get("documentary_basis") or {}).get("documentary_values") or {}
    labels = {
        "monthly_income": "Monthly income",
        "existing_emi": "Existing EMIs",
        "bank_balance": "Bank balance",
        "employment_years": "Years employed",
    }
    rows: List[List[str]] = []
    for key, label in labels.items():
        form, doc = record.get(key), doc_values.get(key)
        try:
            if doc is None or abs(float(form) - float(doc)) < 0.5:
                continue
        except (TypeError, ValueError):
            continue
        fmt = (lambda v: f"{float(v):g} yrs") if key == "employment_years" else _inr
        rows.append([label, fmt(form), fmt(doc)])
    return rows


def build_decision_report(
    *,
    record: Mapping[str, Any],
    ctx: Mapping[str, Any],
    case_summary: Optional[Mapping[str, Any]] = None,
    generated_by: Optional[str] = None,
    generated_at: Optional[datetime] = None,
) -> bytes:
    """Return the PDF bytes of the decision report for one evaluated case."""
    styles = _styles()
    case_summary = case_summary or {}
    explanation = explain_verdict(ctx)
    when = (generated_at or datetime.now(timezone.utc)).strftime("%d %b %Y, %H:%M UTC")
    app_id = str(ctx.get("application_id") or record.get("applicant_id") or "")

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Underwriting decision report {app_id}",
        author="AI Loan Underwriting Assistant",
    )
    story: List[Any] = []
    story.append(Paragraph("Underwriting decision report", styles["title"]))
    story.append(
        Paragraph(
            _esc(
                f"Case {app_id} · {record.get('name') or 'Applicant'} · generated {when}"
                + (f" by {generated_by}" if generated_by else "")
            ),
            styles["sub"],
        )
    )
    story.append(Spacer(1, 8))

    # Outcome
    human = case_summary.get("human_decision")
    ai_rec = ctx.get("recommendation")
    override = is_ai_override(ai_rec, human)
    review_status = case_summary.get("human_review_status") or "PENDING"
    outcome = [
        ["AI recommendation (advisory)", _label(ai_rec)],
        [
            "Human decision",
            (
                (_label(human) + ("  (overrides the AI)" if override else ""))
                if human
                else f"Not decided ({_label(review_status)})"
            ),
        ],
        [
            "Credit risk",
            f"{_label(ctx.get('risk_category'))} · "
            + (
                f"{float(ctx['risk_score']):.1f} / 100"
                if ctx.get("risk_score") is not None
                else "n/a"
            ),
        ],
        ["Policy eligibility", _label(ctx.get("eligibility_status"))],
        ["Document checks", _label(ctx.get("document_verification_status"))],
        ["Fraud screen", _label(ctx.get("fraud_status"))],
        ["Evaluation run", str(ctx.get("run_id") or "n/a")],
    ]
    story.append(Paragraph("Outcome", styles["h2"]))
    story.append(_table(outcome, [62 * mm, 112 * mm], styles, header=False))

    # Request
    elig = ctx.get("eligibility") or {}
    request_rows = [
        [
            "Loan amount",
            _inr(record.get("loan_amount")),
            "Tenure",
            f"{record.get('loan_tenure') or 'n/a'} months",
        ],
        [
            "Monthly income (form)",
            _inr(record.get("monthly_income")),
            "Existing EMIs (form)",
            _inr(record.get("existing_emi")),
        ],
        [
            "Credit score (self-declared)",
            str(record.get("credit_score") or "n/a"),
            "Post-loan FOIR",
            _pct(elig.get("post_loan_dti_ratio")),
        ],
        [
            "Employment",
            f"{record.get('employment_type') or 'n/a'}, {record.get('employment_years') or 0:g} yrs",
            "Max eligible amount",
            _inr(elig.get("max_eligible_amount")),
        ],
    ]
    story.append(Paragraph("Request and affordability", styles["h2"]))
    story.append(
        _table(request_rows, [44 * mm, 43 * mm, 44 * mm, 43 * mm], styles, header=False)
    )

    # Why this verdict
    if explanation is not None:
        block: List[Any] = [Paragraph("Why this verdict", styles["h2"])]
        if explanation.factors:
            block.append(
                Paragraph(
                    "Points each input adds to (red) or removes from (green) the 0-100 "
                    "risk score for this applicant, from the risk model's per-applicant "
                    "attributions and the documentary rescoring.",
                    styles["small"],
                )
            )
            block.append(Spacer(1, 4))
            block.append(factor_chart(explanation))
        elif explanation.note:
            block.append(Paragraph(_esc(explanation.note), styles["small"]))
        story.append(KeepTogether(block))
        if explanation.verdict_drivers:
            story.append(Spacer(1, 4))
            story.append(
                Paragraph("<b>What decided the recommendation</b>", styles["body"])
            )
            for line in explanation.verdict_drivers[:10]:
                story.append(Paragraph(f"• {_esc(line)}", styles["small"]))
        if explanation.supporting:
            story.append(Spacer(1, 4))
            story.append(Paragraph("<b>In the applicant's favour</b>", styles["body"]))
            for line in explanation.supporting[:6]:
                story.append(Paragraph(f"• {_esc(line)}", styles["small"]))

    # Form vs documents
    mism = _mismatch_rows(record, ctx)
    if mism:
        story.append(
            KeepTogether(
                [
                    Paragraph("Form vs documents", styles["h2"]),
                    _table(
                        [["Field", "Form", "Documents"]] + mism,
                        [58 * mm, 58 * mm, 58 * mm],
                        styles,
                        highlight_rows=range(1, len(mism) + 1),
                    ),
                ]
            )
        )

    # Policy rules
    rules = elig.get("rule_results") or []
    if rules:
        rows = [["Rule", "Result", "Value", "Needs"]]
        bad: List[int] = []
        for i, r in enumerate(rules, start=1):
            status = str(
                r.get("status") or ("PASS" if r.get("passed") else "FAIL")
            ).upper()
            if status in {"FAIL", "FAILED"}:
                bad.append(i)
            rows.append(
                [
                    str(r.get("rule_name") or r.get("rule_id")),
                    _label(status),
                    str(r.get("actual_value") or ""),
                    str(r.get("expected_value") or ""),
                ]
            )
        story.append(Paragraph("Policy rules", styles["h2"]))
        story.append(
            _table(
                rows, [58 * mm, 22 * mm, 44 * mm, 50 * mm], styles, highlight_rows=bad
            )
        )

    # Human review trail
    history = list(case_summary.get("application_review_history") or [])
    story.append(Paragraph("Human review trail", styles["h2"]))
    if history:
        rows = [["When (UTC)", "Reviewer", "Action", "Reason"]]
        for ev in history:
            flag = (
                " (override)"
                if is_ai_override(
                    ev.get("original_ai_recommendation"), ev.get("human_decision")
                )
                else ""
            )
            rows.append(
                [
                    str(ev.get("review_timestamp") or "")[:16].replace("T", " "),
                    f"{ev.get('reviewer_username') or ev.get('reviewer_id') or ''} ({_label(ev.get('reviewer_role'))})",
                    _label(ev.get("human_decision") or ev.get("action")) + flag,
                    str(ev.get("decision_reason") or ""),
                ]
            )
        story.append(_table(rows, [28 * mm, 40 * mm, 32 * mm, 74 * mm], styles))
    else:
        story.append(Paragraph("No human review recorded yet.", styles["small"]))

    story.append(Spacer(1, 10))
    story.append(Paragraph(_esc(DISCLAIMER), styles["sub"]))

    def _footer(canvas: Any, _doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(
            18 * mm, 9 * mm, f"Case {app_id} · AI Loan Underwriting Assistant"
        )
        canvas.drawRightString(
            A4[0] - 18 * mm, 9 * mm, f"Page {canvas.getPageNumber()}"
        )
        canvas.restoreState()

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()


def report_filename(application_id: str) -> str:
    safe = "".join(ch for ch in str(application_id) if ch.isalnum() or ch in "-_")
    return f"decision-report-{safe or 'case'}.pdf"


__all__ = ["build_decision_report", "factor_chart", "report_filename"]
