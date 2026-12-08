"""Deterministic grounding checks applied to LLM advisory text before it is shown.

The advisory layer only sees a compact evidence summary. These checks catch two
failure modes seen in live runs:

* claims about data the system never had, such as repayment history, a bureau
  report (the credit score is self-declared) or tax returns;
* reassurance that ignores open discrepancies, for example "no material
  uncertainty" while declared income is far above the documented income.

Advice that fails a check is withheld and replaced with a plain note, so a loan
officer never reads an unsupported narrative. Deterministic results are untouched.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Sequence

_UNSUPPORTED_CLAIMS = (
    (
        "repayment history",
        re.compile(
            r"repayment\s+(behaviou?r|history|track\s*record|pattern)"
            r"|payment\s+history|consistent(ly)?\s+repa|timely\s+repayment",
            re.IGNORECASE,
        ),
    ),
    (
        # Claims to have bureau data. Advice to obtain a bureau report is fine.
        "a credit bureau report",
        re.compile(
            r"(bureau|credit\s+report|cibil)(\s+\w+){0,2}\s+"
            r"(shows|confirms|indicates|reports|reflects|records)"
            r"|according\s+to\s+(the\s+)?(credit\s+)?(bureau|cibil)",
            re.IGNORECASE,
        ),
    ),
    (
        # The package never holds tax filings. Advice to request them is fine;
        # reading figures "in the tax returns" is invented.
        "tax returns or Form 16",
        re.compile(
            r"\b(in|on|from|per|by|according\s+to)\s+(the\s+)?"
            r"(applicant['\u2019]?s?\s+|reported\s+)?"
            r"(income[\s-]+)?(tax\s+returns?|itrs?\b|form[\s-]*16|gst\s+returns?)"
            r"|(tax\s+returns?|\bitrs?\b|form[\s-]*16)(?:\s+(?!to\b)\w+){0,2}\s+"
            r"(shows|confirms|indicates|reports|reflects|records|states)\b",
            re.IGNORECASE,
        ),
    ),
)

_NO_UNCERTAINTY = re.compile(
    r"\bno\s+(significant\s+|material\s+|major\s+)*(material\s+)?"
    r"(uncertaint|concern|discrepanc|issue)",
    re.IGNORECASE,
)

# Words an advisory may use when it addresses a discrepancy on each field.
FIELD_TERMS: Dict[str, tuple[str, ...]] = {
    "monthly_income": ("income", "salary", "earning"),
    "existing_emi": ("emi", "obligation", "debt", "liabilit", "loan"),
    "bank_balance": ("balance", "liquidity", "savings"),
    "applicant_name": ("name", "identity"),
    "employer_name": ("employer", "employment"),
    "employment_years": ("employment", "tenure", "years"),
    "employment_type": ("employment",),
    "age": ("age",),
    "loan_amount": ("loan amount", "requested"),
    "loan_tenure": ("tenure", "term"),
}


def open_discrepancy_fields(discrepancies: Iterable[Any]) -> List[str]:
    """Return field ids of open discrepancies in input order, without duplicates."""
    fields: List[str] = []
    for item in discrepancies or []:
        field = item.get("field_id") if isinstance(item, dict) else None
        if field and field not in fields:
            fields.append(str(field))
    return fields


def compact_discrepancies(discrepancies: Iterable[Any], limit: int = 5) -> List[dict]:
    """Short, number-bearing discrepancy summaries for an advisory prompt."""
    out: List[dict] = []
    for item in discrepancies or []:
        if not isinstance(item, dict) or not item.get("field_id"):
            continue
        out.append(
            {
                "field": str(item["field_id"]),
                "explanation": str(item.get("explanation") or "")[:160],
            }
        )
        if len(out) >= limit:
            break
    return out


def grounding_issues(texts: Sequence[str], *, open_fields: Sequence[str]) -> List[str]:
    """List reasons the advisory text is not grounded in the supplied evidence."""
    combined = " ".join(t for t in texts if t)
    if not combined.strip():
        return []
    lowered = combined.lower()
    issues = [
        f"it refers to {label}, which the system does not have"
        for label, pattern in _UNSUPPORTED_CLAIMS
        if pattern.search(combined)
    ]
    if open_fields:
        if _NO_UNCERTAINTY.search(combined):
            issues.append(
                "it claims there is no material uncertainty while discrepancies are open"
            )
        terms = [
            term
            for field in open_fields
            for term in FIELD_TERMS.get(field, (field.replace("_", " "),))
        ]
        if not any(term in lowered for term in terms):
            issues.append(
                "it does not mention the open discrepancies ("
                + ", ".join(open_fields)
                + ")"
            )
    return issues


def withheld_note(agent_label: str, issues: Sequence[str]) -> str:
    """Plain reviewer note used in place of withheld advisory text."""
    return (
        f"AI advisory for {agent_label} withheld: " + "; ".join(issues) + ". "
        "Deterministic findings are unaffected."
    )
