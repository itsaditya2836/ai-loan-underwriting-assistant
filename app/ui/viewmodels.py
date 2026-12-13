"""Pure display models for the underwriting workbench.

These functions turn backend state (applicant record, evaluation context,
review summary, workflow thread) into what a screen shows: labels, status
chips, the case stage path, top reasons and the next action. They do no I/O
and import no Streamlit, so every status the UI shows is derived from backend
fields in one tested place.

Rules kept here:
- The AI recommendation and the human decision are separate fields and are
  never merged into one "outcome".
- An unknown or missing status is shown as unknown, never as a default
  success value.
- Next actions are offered only to roles whose permissions allow them; the
  backend still enforces every rule (maker-checker included).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

OPEN_REVIEW_STATUSES = frozenset(
    {"PENDING", "IN_REVIEW", "ADDITIONAL_INFO_REQUESTED", "INVESTIGATION_REQUIRED"}
)
FOLLOW_UP_STATUSES = frozenset({"ADDITIONAL_INFO_REQUESTED", "INVESTIGATION_REQUIRED"})
FINAL_DECISIONS = frozenset({"APPROVE", "APPROVED", "REJECT", "REJECTED"})

_AI_LABELS = {
    "APPROVE": ("Approve", "success"),
    "REJECT": ("Reject", "danger"),
    "MANUAL_REVIEW": ("Manual review", "warning"),
}
_REVIEW_LABELS = {
    "PENDING": ("Review pending", "neutral"),
    "IN_REVIEW": ("In review", "info"),
    "ADDITIONAL_INFO_REQUESTED": ("Information requested", "warning"),
    "INVESTIGATION_REQUIRED": ("Investigation required", "warning"),
    "APPROVED": ("Approved by underwriter", "success"),
    "REJECTED": ("Rejected by underwriter", "danger"),
}
_HUMAN_DECISION_LABELS = {
    "APPROVE": ("Approved", "success"),
    "APPROVED": ("Approved", "success"),
    "REJECT": ("Rejected", "danger"),
    "REJECTED": ("Rejected", "danger"),
}


@dataclass(frozen=True)
class Permissions:
    """What the signed-in role may do on a case (None role = auth disabled)."""

    can_initiate: bool = False
    can_review: bool = False
    can_correct: bool = False
    can_upload: bool = False

    @classmethod
    def for_role(cls, role: Optional[Any]) -> "Permissions":
        if role is None:
            return cls(True, True, True, True)
        from app.auth.permissions import Permission, check_permission

        def has(p: Permission) -> bool:
            return check_permission(role, p)

        return cls(
            can_initiate=has(Permission.UNDERWRITING_INITIATE),
            can_review=has(Permission.REVIEW_SUBMIT_DECISION)
            and (
                has(Permission.REVIEW_VIEW_ASSIGNED) or has(Permission.REVIEW_VIEW_ALL)
            ),
            can_correct=has(Permission.REVIEW_CORRECT_DECISION),
            can_upload=has(Permission.APPLICANT_CREATE)
            and has(Permission.UNDERWRITING_INITIATE),
        )


@dataclass(frozen=True)
class NextAction:
    """The single primary action offered in the case header."""

    kind: str  # RUN, GOTO_DOCS, GOTO_REVIEW_TAB, OPEN_WORKBENCH, NONE
    label: str
    note: str = ""


@dataclass
class CaseView:
    """Everything the case header and decision summary display."""

    application_id: str
    applicant_name: str
    meta: List[Tuple[str, str]]
    ai_label: str
    ai_variant: str
    ai_confidence: Optional[float]
    human_label: str
    human_variant: str
    human_note: str
    review_status: str
    review_label: str
    review_variant: str
    progress_label: str
    progress_variant: str
    stages: List[Tuple[str, str]]
    top_reasons: List[Tuple[str, str]]
    flag_summary: Tuple[str, str]
    next_action: NextAction
    evaluated: bool
    extra: Dict[str, Any] = field(default_factory=dict)
    in_progress: bool = False


def _upper(val: Any) -> str:
    return str(val or "").strip().upper()


def format_amount(val: Any) -> str:
    """Format an INR amount compactly for headers (₹5,00,000 style grouping)."""
    if val is None or val == "":
        return "—"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "—"
    whole = int(round(num))
    sign = "-" if whole < 0 else ""
    digits = str(abs(whole))
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups + [tail])
    return f"{sign}₹{digits}"


def ai_outcome(
    recommendation: Any,
    *,
    evaluated: bool,
    pipeline_failed: bool,
    in_progress: bool = False,
) -> Tuple[str, str]:
    """Label and tone for the AI recommendation.

    A running workflow has no recommendation yet. Its projection carries a
    placeholder, which must never be shown as if the agents had produced it.
    """
    if in_progress:
        return "Evaluating…", "info"
    if not evaluated:
        return "Not evaluated", "neutral"
    if pipeline_failed:
        return "Unavailable", "neutral"
    return _AI_LABELS.get(_upper(recommendation), ("Unknown", "neutral"))


def human_outcome(case_summary: Mapping[str, Any]) -> Tuple[str, str, str]:
    """Label, tone and attribution note for the final human decision."""
    decision = _upper(case_summary.get("human_decision"))
    latest = case_summary.get("latest_review") or {}
    if decision in _HUMAN_DECISION_LABELS:
        label, tone = _HUMAN_DECISION_LABELS[decision]
        who = latest.get("reviewer_username") or latest.get("reviewer_id")
        when = str(latest.get("review_timestamp") or "")[:16].replace("T", " ")
        note = f"By {who}" + (f" · {when} UTC" if when else "") if who else ""
        return label, tone, note
    return "Not yet recorded", "neutral", "Awaiting an authorised underwriter"


def review_state(status: Any) -> Tuple[str, str, str]:
    """Normalised review status, its label and tone."""
    raw = _upper(status) or "PENDING"
    label, tone = _REVIEW_LABELS.get(raw, (raw.replace("_", " ").title(), "neutral"))
    return raw, label, tone


_FLAG_ID = re.compile(r"\((ANOM-[A-Z]+-\d{3})\)")


def reason_code_label(code: Any, description: Any = "") -> str:
    """A reason code, plus the anomaly flag it was raised for.

    One DEC-ANOM code covers every flag of the same severity, so three flags
    give the same code twice; the flag id tells the rows apart."""
    label = str(code or "REASON")
    if label.startswith("DEC-ANOM-"):
        match = _FLAG_ID.search(str(description or ""))
        if match:
            return f"{label} · {match.group(1)}"
    return label


def top_reasons(
    ctx: Optional[Mapping[str, Any]], limit: int = 3
) -> List[Tuple[str, str]]:
    """The first reason codes, falling back to review requirements."""
    if not ctx:
        return []
    rows: List[Tuple[str, str]] = []
    for r in ctx.get("reasons") or []:
        if isinstance(r, Mapping):
            text = str(r.get("description") or "").strip()
            if text:
                rows.append((reason_code_label(r.get("code"), text), text))
    if not rows:
        for msg in ctx.get("review_reasons") or []:
            if str(msg).strip():
                rows.append(("REVIEW", str(msg).strip()))
    return rows[:limit]


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _is_document_mismatch(conflict: Any) -> bool:
    if not isinstance(conflict, Mapping):
        return False
    return str(conflict.get("conflict_id") or "").startswith("VER-") or (
        "field_id" in conflict and "conflict_id" not in conflict
    )


def flag_summary(ctx: Optional[Mapping[str, Any]]) -> Tuple[str, str]:
    """One line on conflicts, anomalies and missing documents, with a tone
    of ``ok``, ``warn`` or ``bad``."""
    if not ctx:
        return "No evaluation yet, so no checks have run.", "warn"
    conflicts = [c for c in ctx.get("consistency_conflicts") or [] if c]
    anomaly = ctx.get("anomaly") or {}
    flags = list(anomaly.get("flags") or []) if isinstance(anomaly, Mapping) else []
    missing = list(ctx.get("missing_documents") or [])
    missing_count = max(len(missing), _int(ctx.get("documents_missing_count")))
    fraud_unavailable = _upper(ctx.get("fraud_status")) in {"", "UNAVAILABLE", "FAILED"}
    parts: List[str] = []
    # Form-vs-document mismatches (verification) and conflicts between agents
    # are different findings; one combined count read as "5" against the 4
    # mismatches listed under Verification.
    mismatches = [c for c in conflicts if _is_document_mismatch(c)]
    cross_agent = [c for c in conflicts if not _is_document_mismatch(c)]
    if missing_count:
        parts.append(f"{missing_count} required document(s) missing")
    if mismatches:
        parts.append(f"{len(mismatches)} form-vs-document mismatch(es)")
    if cross_agent:
        parts.append(f"{len(cross_agent)} conflict(s) between agents")
    if flags:
        parts.append(f"{len(flags)} anomaly flag(s), not proof of fraud")
    if fraud_unavailable:
        parts.append("fraud screening unavailable")
    if not parts:
        return "No document conflicts or anomalies detected.", "ok"
    tone = "bad" if (conflicts or flags) else "warn"
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + ".", tone


def stage_path(
    *,
    evaluated: bool,
    pipeline_failed: bool,
    docs_missing: int,
    docs_found: int,
    review_status: str,
    human_decided: bool,
    in_progress: bool = False,
) -> List[Tuple[str, str]]:
    """The lifecycle path: Application, Documents, Evaluation, Human review, Decision."""
    if in_progress and not human_decided:
        return [
            ("Application", "done"),
            ("Documents", "blocked" if docs_missing else "done"),
            ("Evaluation", "current"),
            ("Human review", "todo"),
            ("Decision", "todo"),
        ]
    if docs_missing:
        docs = "blocked"
    elif docs_found or evaluated:
        docs = "done"
    else:
        docs = "current"
    if pipeline_failed:
        evaluation = "blocked"
    elif evaluated:
        evaluation = "done"
    else:
        evaluation = "current" if docs != "current" else "todo"
    if human_decided:
        review, decision = "done", "done"
    elif not evaluated or pipeline_failed:
        review, decision = "todo", "todo"
    elif review_status in FOLLOW_UP_STATUSES:
        review, decision = "blocked", "todo"
    else:
        review, decision = "current", "todo"
    return [
        ("Application", "done"),
        ("Documents", docs),
        ("Evaluation", evaluation),
        ("Human review", review),
        ("Decision", decision),
    ]


def next_action(
    *,
    perms: Permissions,
    evaluated: bool,
    pipeline_failed: bool,
    docs_missing: int,
    review_status: str,
    human_decided: bool,
    provenance_issue: bool = False,
    in_progress: bool = False,
) -> NextAction:
    """Pick the single most useful action for this role and case state."""
    if in_progress:
        return NextAction(
            "NONE", "", "Evaluation is running. This page updates when it finishes."
        )
    if provenance_issue:
        return NextAction(
            "GOTO_DOCS",
            "Check document provenance",
            "An authorised operator must verify catalogue evidence before evaluation.",
        )
    if not evaluated:
        if perms.can_initiate:
            return NextAction("RUN", "Run underwriting")
        return NextAction(
            "NONE", "", "Waiting for a loan officer to run the evaluation."
        )
    if pipeline_failed:
        if perms.can_initiate:
            return NextAction("RUN", "Re-run evaluation", "The last evaluation failed.")
        return NextAction(
            "NONE", "", "The last evaluation failed. A loan officer must re-run it."
        )
    if human_decided:
        if perms.can_correct:
            return NextAction(
                "OPEN_WORKBENCH",
                "Issue correction",
                "Corrections are linked to the original decision.",
            )
        return NextAction("NONE", "", "Final decision recorded.")
    if (
        review_status in FOLLOW_UP_STATUSES
        and perms.can_upload
        and not perms.can_review
    ):
        return NextAction("GOTO_REVIEW_TAB", "Respond to request")
    if docs_missing and perms.can_upload and not perms.can_review:
        return NextAction("GOTO_DOCS", "Resolve missing documents")
    if review_status in OPEN_REVIEW_STATUSES and perms.can_review:
        return NextAction("OPEN_WORKBENCH", "Record decision")
    if review_status in FOLLOW_UP_STATUSES:
        return NextAction("NONE", "", "Waiting for the requested information.")
    return NextAction("NONE", "", "Waiting for an underwriter's decision.")


def progress_label(
    execution_status: Optional[str], *, evaluated: bool, pipeline_failed: bool
) -> Tuple[str, str]:
    """Label and tone for where the automated evaluation stands."""
    if execution_status:
        text = str(execution_status)
        low = text.lower()
        if "fail" in low:
            return text, "danger"
        if "limitation" in low or "interrupt" in low or "follow" in low:
            return text, "warning"
        if "running" in low:
            return text, "info"
        return text, "info"
    if pipeline_failed:
        return "Evaluation failed", "danger"
    if evaluated:
        return "Evaluated", "info"
    return "Not evaluated", "neutral"


def applicant_meta(record: Mapping[str, Any]) -> List[Tuple[str, str]]:
    """Header facts about the request."""
    meta: List[Tuple[str, str]] = []
    if record.get("loan_amount") is not None:
        meta.append(("Requested", format_amount(record.get("loan_amount"))))
    if record.get("loan_tenure"):
        meta.append(("Tenure", f"{record.get('loan_tenure')} months"))
    if record.get("employment_type"):
        meta.append(("Employment", str(record.get("employment_type"))))
    if record.get("source"):
        meta.append(("Source", str(record.get("source")).title()))
    return meta


def build_case_view(
    *,
    application_id: str,
    record: Mapping[str, Any],
    ctx: Optional[Mapping[str, Any]],
    case_summary: Mapping[str, Any],
    perms: Permissions,
    execution_status: Optional[str] = None,
    provenance_issue: bool = False,
    live_review_status: Optional[str] = None,
) -> CaseView:
    """Assemble the case header and decision summary display model."""
    # A running workflow's projection is not an evaluation result yet.
    in_progress = bool(ctx) and bool(ctx.get("in_progress"))
    evaluated = ctx is not None and not in_progress
    pipeline_failed = bool(ctx) and _upper(ctx.get("pipeline_status")) == "FAILED"
    package = (ctx or {}).get("document_package") or {}
    docs_missing = len(
        (ctx or {}).get("missing_documents") or package.get("documents_missing") or []
    )
    docs_missing = max(docs_missing, _int((ctx or {}).get("documents_missing_count")))
    docs_found = len(package.get("documents_found") or [])

    ai_label, ai_variant = ai_outcome(
        (ctx or {}).get("recommendation") or case_summary.get("ai_recommendation"),
        evaluated=evaluated,
        pipeline_failed=pipeline_failed,
        in_progress=in_progress,
    )
    confidence = None
    if evaluated and not pipeline_failed and ctx.get("confidence") is not None:
        try:
            confidence = float(ctx.get("confidence"))
        except (TypeError, ValueError):
            confidence = None

    human_label, human_variant, human_note = human_outcome(case_summary)
    human_decided = _upper(case_summary.get("human_decision")) in FINAL_DECISIONS
    rev_raw, rev_label, rev_variant = review_state(
        live_review_status or case_summary.get("human_review_status")
    )
    if rev_raw in {"APPROVED", "REJECTED"}:
        human_decided = True
    prog_label, prog_variant = progress_label(
        execution_status, evaluated=evaluated, pipeline_failed=pipeline_failed
    )

    return CaseView(
        application_id=application_id,
        applicant_name=str(record.get("name") or "Unnamed applicant"),
        meta=applicant_meta(record),
        ai_label=ai_label,
        ai_variant=ai_variant,
        ai_confidence=confidence,
        human_label=human_label,
        human_variant=human_variant,
        human_note=human_note,
        review_status=rev_raw,
        review_label=rev_label,
        review_variant=rev_variant,
        progress_label=prog_label,
        progress_variant=prog_variant,
        stages=stage_path(
            evaluated=evaluated,
            pipeline_failed=pipeline_failed,
            docs_missing=docs_missing,
            docs_found=docs_found,
            review_status=rev_raw,
            human_decided=human_decided,
            in_progress=in_progress,
        ),
        top_reasons=[] if in_progress else top_reasons(ctx),
        flag_summary=(
            ("Document and fraud checks are still running.", "warn")
            if in_progress
            else flag_summary(ctx)
        ),
        next_action=next_action(
            perms=perms,
            evaluated=evaluated,
            pipeline_failed=pipeline_failed,
            docs_missing=docs_missing,
            review_status=rev_raw,
            human_decided=human_decided,
            provenance_issue=provenance_issue,
            in_progress=in_progress,
        ),
        evaluated=evaluated,
        extra={"docs_missing": docs_missing, "docs_found": docs_found},
        in_progress=in_progress,
    )


def policy_checks(
    ctx: Optional[Mapping[str, Any]], limit: int = 6
) -> List[Tuple[str, str]]:
    """Eligibility rule results as (state, text), failures first."""
    elig = (ctx or {}).get("eligibility") or {}
    rows: List[Tuple[int, str, str]] = []
    for r in elig.get("rule_results") or []:
        if not isinstance(r, Mapping):
            continue
        status = _upper(r.get("status"))
        state = {
            "PASS": "pass",
            "PASSED": "pass",
            "FAIL": "fail",
            "FAILED": "fail",
        }.get(
            status,
            "warn" if status in {"WARNING", "WARN", "REVIEW", "CONFLICT"} else "na",
        )
        name = str(r.get("rule_name") or r.get("rule_id") or "Rule")
        actual = r.get("actual_value")
        expected = r.get("expected_value")
        detail = ""
        if actual not in (None, "") and expected not in (None, ""):
            detail = f": {actual} (policy {expected})"
        order = {"fail": 0, "warn": 1, "na": 2, "pass": 3}[state]
        rows.append((order, state, f"{name}{detail}"))
    rows.sort(key=lambda x: x[0])
    return [(s, t) for _, s, t in rows[:limit]]


def count_rules(ctx: Optional[Mapping[str, Any]]) -> Tuple[int, int]:
    """(failed, total) eligibility rule counts."""
    results = ((ctx or {}).get("eligibility") or {}).get("rule_results") or []
    failed = sum(
        1
        for r in results
        if isinstance(r, Mapping) and _upper(r.get("status")) in {"FAIL", "FAILED"}
    )
    return failed, len(results)


def first_items(items: Sequence[Any], limit: int = 3) -> List[str]:
    return [str(x) for x in list(items or [])[:limit] if str(x).strip()]


_REASON_PREFIX = re.compile(
    r"^Cross-document discrepancy detected \([A-Z]+-[A-Z]+-\d+\):\s*"
)


def reason_headline(text: Any, limit: int = 90) -> str:
    """The first clause of a reason, for a one-line list.

    "Cross-document discrepancy detected (ANOM-FIN-001): Undisclosed debt
    liability detected: Bank statement..." -> "Undisclosed debt liability
    detected". The full sentence stays one click away."""
    body = _REASON_PREFIX.sub("", str(text or "").strip())
    cut = len(body)
    for sep in (": ", ". ", "; "):
        idx = body.find(sep)
        if 0 < idx < cut:
            cut = idx
    head = body[:cut].rstrip(".")
    if len(head) > limit:
        head = head[: limit - 1].rstrip() + "…"
    return head


def summary_strip(
    ctx: Optional[Mapping[str, Any]],
    divergence: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Values for the policy and credit-risk tiles above the case tabs.

    When the documents change the picture, the tile leads with the document
    figures and names the form figures underneath, the same rule the Summary
    cards follow."""
    ctx = ctx or {}
    elig = ctx.get("eligibility") or {}
    failed, total = count_rules(ctx)
    status = str(ctx.get("eligibility_status") or "UNAVAILABLE")
    if total:
        policy_sub = (
            f"All {total} rules pass"
            if not failed
            else f"{failed} of {total} rules fail"
        )
    else:
        policy_sub = "No rule results"
    policy_status = status
    if divergence and divergence.get("doc_status"):
        policy_status = str(divergence["doc_status"])
        policy_sub = f"On documents · form: {status.replace('_', ' ').title()}"
    elif elig.get("documentary_status"):
        doc = str(elig["documentary_status"])
        policy_sub += (
            " · same on documents"
            if doc == status
            else f" · documents: {doc.replace('_', ' ').title()}"
        )

    risk = ctx.get("risk") or {}
    doc_basis = risk.get("documentary_basis") or {}
    tier = str(ctx.get("risk_category") or "UNAVAILABLE")
    score = ctx.get("risk_score")
    risk_sub = "Model score on the form figures"
    if divergence and divergence.get("doc_risk_category"):
        risk_sub = f"On documents · form: {tier.title()} " + (
            f"{float(score):.1f}" if score is not None else "n/a"
        )
        tier = str(divergence["doc_risk_category"])
        score = divergence.get("doc_risk_score")
    elif (
        doc_basis.get("substituted_fields") and doc_basis.get("risk_score") is not None
    ):
        risk_sub = (
            f"On form figures. Documents: {str(doc_basis.get('risk_category')).title()} "
            f"{float(doc_basis['risk_score']):.1f}"
        )
    return {
        "policy": {"status": policy_status, "sub": policy_sub},
        "risk": {"tier": tier, "score": score, "sub": risk_sub},
    }


def _figure_strength_prefixes(fields: Sequence[str]) -> List[str]:
    from app.agents.risk_agent import CreditRiskAgent

    table = CreditRiskAgent._FIGURE_STRENGTHS
    prefixes: List[str] = []
    for f in fields:
        prefixes.extend(table.get(f, {}).keys())
    if "monthly_income" in fields:
        prefixes.append(CreditRiskAgent._INCOME_STABILITY_PREFIX)
    return prefixes


def credited_positive_factors(ctx: Optional[Mapping[str, Any]]) -> List[str]:
    """Supporting factors, without strengths the documents contradict.

    Runs recorded before the risk agent stopped crediting them still carry
    'High monthly earnings (INR 125,000)' style strengths built on the form's
    figures. When the documents give different figures, those are dropped
    here too, and a form-only risk tier line gains the document tier."""
    ctx = ctx or {}
    doc = ((ctx.get("risk") or {}).get("documentary_basis")) or {}
    fields = [f for f in (doc.get("substituted_fields") or {}) if f != "credit_score"]
    prefixes = _figure_strength_prefixes(fields) if fields else []
    out: List[str] = []
    for item in ctx.get("positive_factors") or []:
        text = str(item)
        bare = re.sub(r"^Protective:\s*", "", text)
        if any(bare.startswith(p) for p in prefixes):
            continue
        if (
            doc.get("tier_worse")
            and text.startswith("Repayment risk tier assessed as")
            and "document" not in text
        ):
            text = (
                text.rstrip(".").replace(" (Score:", " on the form figures (Score:")
                + f"; on the document figures it is {doc.get('risk_category')} "
                f"({float(doc.get('risk_score') or 0):.1f}/100)."
            )
        out.append(text)
    return out


def _norm(text: Any) -> str:
    return re.sub(r"\W+", " ", str(text or "")).strip().lower()


def factor_rows(
    positive: Sequence[Any], negative: Sequence[Any], blocking: Sequence[Any]
) -> Dict[str, Any]:
    """Supporting and adverse factors as aligned pairs.

    A blocking safeguard that repeats an adverse factor marks that factor
    instead of being listed twice; blocking adverse factors come first."""
    blk = [str(b) for b in blocking if str(b).strip()]
    used: set = set()
    adverse: List[Tuple[str, bool]] = []
    for item in negative:
        text = str(item)
        key = _norm(text)
        hit = next(
            (
                i
                for i, b in enumerate(blk)
                if i not in used and (_norm(b)[:80] in key or key[:80] in _norm(b))
            ),
            None,
        )
        if hit is not None:
            used.add(hit)
        adverse.append((text, hit is not None))
    adverse.sort(key=lambda x: not x[1])
    adverse += [(b, True) for i, b in enumerate(blk) if i not in used]
    support = [str(p) for p in positive]
    n = max(len(support), len(adverse))
    return {
        "rows": [
            (
                support[i] if i < len(support) else None,
                adverse[i] if i < len(adverse) else None,
            )
            for i in range(n)
        ],
        "supporting": len(support),
        "adverse": len(adverse),
        "blocking": sum(1 for _, b in adverse if b),
    }


_FIELD_WORDS = {
    "credit_score": "credit score",
    "employment_years": "employment years",
    "dob": "date of birth",
    "address": "address",
}


def group_findings(messages: Sequence[Any]) -> List[Dict[str, Any]]:
    """Human-review findings in three groups, each with a one-line summary."""
    mism: List[str] = []
    questions: List[str] = []
    gaps: List[str] = []
    other: List[str] = []
    for m in messages:
        text = str(m or "").strip()
        if not text:
            continue
        low = text.lower()
        if text.endswith("?"):
            questions.append(text)
        elif low.startswith("specialist stages"):
            other.append(text)
        elif any(
            k in low
            for k in (
                "discrepancy",
                "differs",
                "diverges",
                "divergence",
                "exceeds",
                "stress",
            )
        ):
            mism.append(text)
        elif any(
            k in low
            for k in (
                "self-declared",
                "unavailable",
                "agreement",
                "verification",
                "investigation",
            )
        ):
            gaps.append(text)
        else:
            other.append(text)

    groups: List[Dict[str, Any]] = []
    if mism:
        low = " ".join(mism).lower()
        topics = [
            name
            for name, keys in (
                ("income", ("income", "salary")),
                ("existing EMIs", ("emi", "debt")),
                ("bank balance", ("balance",)),
                ("DTI", ("dti",)),
            )
            if any(k in low for k in keys)
        ]
        groups.append(
            {
                "key": "mismatch",
                "title": "Form vs documents",
                "summary": "The documents give different "
                + (", ".join(topics) if topics else "figures")
                + " from the form.",
                "items": mism,
            }
        )
    if questions:
        groups.append(
            {
                "key": "questions",
                "title": "Questions for the applicant",
                "summary": f"{len(questions)} question"
                + ("s" if len(questions) != 1 else "")
                + " to clear the mismatches.",
                "items": questions,
            }
        )
    if gaps:
        found: List[str] = []
        for g in gaps:
            for raw in re.findall(
                r"\b(credit_score|employment_years|address|dob)\b", g
            ):
                word = _FIELD_WORDS[raw]
                if word not in found:
                    found.append(word)
        groups.append(
            {
                "key": "gaps",
                "title": "Verification gaps",
                "summary": (
                    "Not backed by any document: " + ", ".join(found) + "."
                    if found
                    else "Some details need independent verification."
                ),
                "items": gaps,
            }
        )
    if other:
        groups.append(
            {
                "key": "other",
                "title": "Workflow notes",
                "summary": f"{len(other)} note"
                + ("s" if len(other) != 1 else "")
                + " from the agents.",
                "items": other,
            }
        )
    return groups


__all__ = [
    "CaseView",
    "RISK_BANDS",
    "bento_figures",
    "foir_breakdown",
    "summary_parts",
    "credited_positive_factors",
    "factor_rows",
    "group_findings",
    "NextAction",
    "Permissions",
    "build_case_view",
    "count_rules",
    "first_items",
    "reason_headline",
    "summary_strip",
    "flag_summary",
    "format_amount",
    "next_action",
    "policy_checks",
    "review_state",
    "stage_path",
    "top_reasons",
]


# ---------------------------------------------------------------------------
# Evaluation progress and AI advisory status
# ---------------------------------------------------------------------------

EVALUATION_STEPS: Tuple[Tuple[str, str], ...] = (
    ("document_intake", "Reading the documents"),
    ("extraction_evaluation", "Checking the extracted fields"),
    ("verification", "Cross-checking the documents against the form"),
    ("fraud_investigation", "Screening for anomalies"),
    ("financial_analysis", "Analysing income and obligations"),
    ("credit_risk", "Scoring credit risk"),
    ("underwriting_decision", "Writing the recommendation"),
)
_FINISHED_AGENT_STATES = frozenset(
    {"completed", "requires_review", "partial", "skipped", "failed"}
)


def evaluation_progress(
    agent_statuses: Optional[Mapping[str, Any]],
) -> List[Tuple[str, str]]:
    """Each workflow step as (label, state): done, failed, running or todo.

    The first unfinished step after the finished ones is the one running.
    """
    statuses = {k: str(v or "").lower() for k, v in (agent_statuses or {}).items()}
    rows: List[Tuple[str, str]] = []
    running_marked = False
    for key, label in EVALUATION_STEPS:
        state = statuses.get(key, "")
        if state == "failed":
            rows.append((label, "failed"))
        elif state in _FINISHED_AGENT_STATES:
            rows.append((label, "done"))
        elif not running_marked:
            rows.append((label, "running"))
            running_marked = True
        else:
            rows.append((label, "todo"))
    return rows


def ai_advisory_note(
    execution_details: Optional[Mapping[str, Any]],
) -> Optional[Tuple[str, str]]:
    """One line on how the agents' AI advisory calls went, with tone ok/warn.

    None when no agent made an AI call (AI advisory switched off).
    """
    calls = {
        key: dict(val)
        for key, val in (execution_details or {}).items()
        if isinstance(val, Mapping) and val.get("llm_status")
    }
    if not calls:
        return None
    names = dict(EVALUATION_STEPS)
    failed = [k for k, v in calls.items() if v.get("llm_status") != "ANSWERED"]
    if failed:
        labels = ", ".join(
            str(calls[k].get("agent_name") or names.get(k, k)) for k in failed
        )
        return (
            f"AI advisory unavailable for {len(failed)} of {len(calls)} agents "
            f"({labels}). The recommendation comes from the policy rules and the "
            "risk model, so it is unaffected.",
            "warn",
        )
    models = sorted(
        {str(v.get("llm_model")) for v in calls.values() if v.get("llm_model")}
    )
    backup = sum(1 for v in calls.values() if v.get("llm_fallback_used"))
    text = f"AI advisory: all {len(calls)} agents answered"
    if models:
        text += f" ({', '.join(models)})"
    if backup:
        text += f"; {backup} used the backup provider"
    return text + ".", "ok"


_AI_SUMMARY_NOTES = {
    "DISABLED": "AI summary is off for this run because no AI provider is enabled.",
    "UNAVAILABLE": (
        "The AI provider did not return a summary for this run. The recommendation "
        "and every finding on this page come from the policy rules and the risk "
        "model, so the decision is complete without it."
    ),
    "WITHHELD": (
        "The AI summary was withheld because it left out an open discrepancy or "
        "referred to facts the system does not have."
    ),
}


def ai_summary_view(
    summary: Optional[Mapping[str, Any]],
) -> Tuple[Optional[str], str]:
    """(summary text or None, caption) for the Summary tab's AI case summary."""
    summary = summary or {}
    text = str(summary.get("ai_case_summary") or "").strip()
    status = _upper(summary.get("ai_case_summary_status"))
    if text:
        model = summary.get("ai_case_summary_model")
        by = f"Written by {model}" if model else "AI-written"
        return text, (
            f"{by} from the agents' findings. Advisory only: it cannot change the "
            "recommendation or the policy result."
        )
    return None, _AI_SUMMARY_NOTES.get(
        status,
        "No AI summary was recorded for this run. Re-run the evaluation to create one.",
    )


def summary_parts(text: Optional[str]) -> Tuple[str, List[str]]:
    """Split an AI case summary into a verdict and up to three points.

    New summaries arrive as a verdict line plus '- ' points. Older ones are
    plain sentences: the first becomes the verdict, the next three the points.
    """
    text = str(text or "").strip()
    if not text:
        return "", []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    bullets = [ln.lstrip("-•* ").strip() for ln in lines if ln[:1] in "-•*"]
    if bullets:
        head = " ".join(ln for ln in lines if ln[:1] not in "-•*")
        return head, bullets[:4]
    sentences = [
        s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z₹0-9])", text) if s.strip()
    ]
    return sentences[0], sentences[1:4]


def eligibility_subtitle(
    eligibility: Optional[Mapping[str, Any]], profile_only: bool
) -> str:
    """Caption under the eligibility status.

    A PROFILE_ONLY result is the policy screen on the form figures. Once the
    documents have been checked, say so and give the documentary result
    instead of calling it provisional.
    """
    if not profile_only:
        return "Policy screen"
    doc_status = _upper((eligibility or {}).get("documentary_status"))
    if doc_status:
        return f"On form figures. On document figures: {doc_status.replace('_', ' ')}"
    return "Provisional until document checks"


def _num(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def applicant_facts(
    record: Mapping[str, Any], ctx: Optional[Mapping[str, Any]]
) -> List[Tuple[str, str, Optional[str]]]:
    """(label, form value, document value or None) for the Summary card.

    Document values come from the risk agent's documentary basis. A row has a
    document value only when the documents give a different figure, so the
    form and documents are never shown under one ambiguous heading.
    """
    risk = (ctx or {}).get("risk") or {}
    doc_values = (risk.get("documentary_basis") or {}).get("documentary_values") or {}
    elig = (ctx or {}).get("eligibility") or {}

    def money(field: str) -> Tuple[str, Optional[str]]:
        doc = _num(doc_values.get(field))
        return format_amount(record.get(field)), (
            format_amount(doc) if doc is not None else None
        )

    income_f, income_d = money("monthly_income")
    emi_f, emi_d = money("existing_emi")
    bal_f, bal_d = money("bank_balance")
    dti = _num(elig.get("dti_ratio"))
    dti_doc = None
    if income_d is not None or emi_d is not None:
        income = _num(doc_values.get("monthly_income", record.get("monthly_income")))
        emi = _num(doc_values.get("existing_emi", record.get("existing_emi")))
        if income and emi is not None:
            dti_doc = f"{emi / income * 100:.1f}%"
    foir = _num(elig.get("post_loan_dti_ratio"))
    foir_doc = _num(elig.get("documentary_post_loan_dti_ratio"))
    score = record.get("credit_score")
    rows: List[Tuple[str, str, Optional[str]]] = [
        ("Monthly income", income_f, income_d),
        ("Existing EMI", emi_f, emi_d),
        ("Bank balance", bal_f, bal_d),
        (
            "Debt-to-income, existing EMIs only",
            f"{dti:.1f}%" if dti is not None else "—",
            dti_doc,
        ),
    ]
    if foir is not None:
        rows.append(
            (
                "Post-loan FOIR, all EMIs incl. this loan",
                f"{foir:.1f}%",
                (
                    f"{foir_doc:.1f}%"
                    if foir_doc is not None and (income_d or emi_d)
                    else None
                ),
            )
        )
    return rows + [
        ("Credit score", f"{score} (self-declared)" if score else "—", None),
        (
            "Employment",
            f"{record.get('employment_years', '—')} yrs · "
            f"{record.get('employment_type', '—')}",
            None,
        ),
    ]


# Risk tier bands used by the scoring model (app/risk/scoring.py).
RISK_BANDS: Tuple[Tuple[float, float, str], ...] = (
    (0.0, 35.0, "Low"),
    (35.0, 55.0, "Medium"),
    (55.0, 72.0, "Borderline"),
    (72.0, 100.0, "High"),
)


def _post_loan_cap() -> float:
    try:
        from app.eligibility.policy import EligibilityPolicy

        return float(EligibilityPolicy.default_policy().max_post_loan_dti_ratio)
    except Exception:  # pragma: no cover - policy module always present in repo
        return 60.0


def bento_figures(
    record: Mapping[str, Any], ctx: Optional[Mapping[str, Any]]
) -> Dict[str, Any]:
    """Numbers for the case bento: the post-loan FOIR tile and the
    form-against-documents bars.

    ``foir`` leads with the document figure when the documents give one, the
    same rule as the other tiles. ``compare`` holds only fields whose
    documents disagree with the form, each with both values and the change.
    """
    risk = (ctx or {}).get("risk") or {}
    doc_values = (risk.get("documentary_basis") or {}).get("documentary_values") or {}
    elig = (ctx or {}).get("eligibility") or {}
    foir_form = _num(elig.get("post_loan_dti_ratio"))
    foir_doc = _num(elig.get("documentary_post_loan_dti_ratio"))
    cap = _post_loan_cap()
    lead = foir_doc if foir_doc is not None else foir_form
    foir: Optional[Dict[str, Any]] = None
    if lead is not None:
        foir = {
            "value": lead,
            "on_documents": foir_doc is not None,
            "form": foir_form,
            "cap": cap,
            "over_cap": lead > cap,
        }
    labels = {
        "monthly_income": "Monthly income",
        "existing_emi": "Existing EMIs",
        "bank_balance": "Bank balance",
    }
    compare: List[Dict[str, Any]] = []
    for field_name, label in labels.items():
        form = _num(record.get(field_name))
        doc = _num(doc_values.get(field_name))
        if form is None or doc is None or abs(form - doc) < 0.5:
            continue
        top = max(form, doc) or 1.0
        if field_name == "existing_emi":
            diff = doc - form
            delta = ("+" if diff > 0 else "−") + format_amount(abs(diff))
        else:
            pct = (doc - form) / form * 100 if form else 0.0
            delta = f"{pct:+.1f}%".replace("-", "−")
        compare.append(
            {
                "label": label,
                "form": form,
                "doc": doc,
                "form_text": format_amount(form),
                "doc_text": format_amount(doc),
                "form_pct": round(form / top * 100, 1),
                "doc_pct": round(doc / top * 100, 1),
                "delta": delta,
            }
        )
    return {"foir": foir, "compare": compare}


def _benchmark_rate() -> float:
    try:
        from app.eligibility.policy import EligibilityPolicy

        return float(EligibilityPolicy.default_policy().benchmark_annual_interest_rate)
    except Exception:  # pragma: no cover - policy module always present in repo
        return 0.105


def foir_breakdown(
    record: Mapping[str, Any], ctx: Optional[Mapping[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Where the monthly income goes once the new EMI starts, and the requested
    amount against the largest loan that keeps FOIR at the cap.

    Uses the document figures when the documents give them (the same rule as
    the FOIR tile) and the form otherwise. ``None`` when the evaluation did
    not record a proposed EMI or there is no income to divide.
    """
    risk = (ctx or {}).get("risk") or {}
    doc_values = (risk.get("documentary_basis") or {}).get("documentary_values") or {}
    elig = (ctx or {}).get("eligibility") or {}
    new_emi = _num(elig.get("proposed_emi"))
    income = _num(doc_values.get("monthly_income"))
    on_documents = income is not None
    if income is None:
        income = _num(record.get("monthly_income"))
    existing = _num(doc_values.get("existing_emi"))
    if existing is None:
        existing = _num(record.get("existing_emi"))
    requested = _num(record.get("loan_amount"))
    tenure = _num(record.get("loan_tenure"))
    rate = _benchmark_rate()
    if new_emi is None and requested and tenure:
        from app.utils.finance import amortized_emi

        new_emi = amortized_emi(requested, rate, int(tenure))
    if new_emi is None or not income or income <= 0:
        return None
    existing = existing or 0.0
    outgoing = existing + new_emi
    scale = max(income, outgoing)
    left = income - outgoing
    segments = [
        ("Existing EMIs", existing, "var(--bank-warning-fg)"),
        ("New EMI", new_emi, "var(--bank-primary)"),
        (
            ("Short each month", -left, "var(--bank-danger-fg)")
            if left < 0
            else ("Left after EMIs", left, "var(--bank-success-border)")
        ),
    ]
    # The policy's own figure is on the form; with document figures in play,
    # recompute it on the same basis as the bar above.
    capacity = None if on_documents else _num(elig.get("max_eligible_amount"))
    if capacity is None and tenure:
        # Largest principal whose EMI keeps FOIR at the cap over the same tenure.
        room = income * _post_loan_cap() / 100.0 - existing
        r, n = rate / 12.0, int(tenure)
        capacity = (
            max(0.0, room) * ((1 + r) ** n - 1) / (r * (1 + r) ** n)
            if r > 0
            else room * n
        )
    return {
        "income": income,
        "on_documents": on_documents,
        "segments": [
            {
                "label": label,
                "value": value,
                "text": ("−" if label == "Short each month" else "")
                + format_amount(value),
                "pct": round(max(0.0, value) / scale * 100, 2),
                "colour": colour,
            }
            for label, value, colour in segments
        ],
        "short": left < 0,
        "requested": requested,
        "capacity": capacity,
        "over_capacity": bool(
            requested is not None and capacity is not None and requested > capacity
        ),
    }
