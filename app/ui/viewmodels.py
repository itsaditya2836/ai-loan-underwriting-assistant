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
                rows.append((str(r.get("code") or "REASON"), text))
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
    if missing_count:
        parts.append(f"{missing_count} required document(s) missing")
    if conflicts:
        parts.append(f"{len(conflicts)} cross-check conflict(s)")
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


__all__ = [
    "CaseView",
    "NextAction",
    "Permissions",
    "build_case_view",
    "count_rules",
    "first_items",
    "flag_summary",
    "format_amount",
    "next_action",
    "policy_checks",
    "review_state",
    "stage_path",
    "top_reasons",
]
