"""Documentary-basis applicant profile (audit F-09 and F-20).

Builds a copy of the declared applicant with values taken from the documents
wherever an independent documentary value exists. Eligibility (F-09) and the
credit-risk model (F-20) both score this copy next to the declared profile, so
a reviewer sees what the documents alone support. The declared profile is
never modified.

Conservative choices:
- income: the lowest documentary income (payslip or salary credit);
- existing EMI: the higher of declared and documented debits;
- bank balance: the lowest documentary closing balance (risk only);
- credit score: no independent source until a bureau adapter exists, so it
  stays self-declared.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.agents.base import collect_suppressed_doc_fields
from app.document_processing.field_comparator import (
    age_on,
    normalize_employment_type,
    parse_date,
)
from app.schemas.applicant import Applicant

# Documentary sources considered independent of the applicant's own
# declarations for each input.
DOCUMENTARY_SOURCES: Dict[str, Tuple[str, ...]] = {
    "monthly_income": ("net_salary", "net_income", "salary_credit"),
    "existing_emi": ("emi_debit",),
    "bank_balance": ("closing_balance",),
    "age": ("age",),
    "dob": ("dob", "date_of_birth"),
    "employment_type": ("employment_type",),
    "loan_amount": ("loan_amount",),
    "loan_tenure": ("loan_tenure",),
}


def _as_number(value: Any) -> Optional[float]:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def build_documentary_applicant(
    applicant: Applicant,
    doc_state: Any,
    *,
    include_bank_balance: bool = False,
) -> Tuple[Applicant, Dict[str, str]]:
    """Return ``(documentary_applicant, sources)``.

    ``sources`` maps each substituted field to the document it came from. An
    empty mapping means no documentary value was available and the copy equals
    the declared profile.
    """
    from app.agents.verification_agent import VerificationAgent

    suppressed = collect_suppressed_doc_fields(doc_state)
    extracted = dict(getattr(doc_state, "extracted_fields", {}) or {})

    def values(field: str, *, exclude_application: bool) -> List[Tuple[Any, str]]:
        out: List[Tuple[Any, str]] = []
        for _, ef in VerificationAgent._collect_candidate_fields(
            doc_state,
            extracted,
            DOCUMENTARY_SOURCES[field],
            suppressed_by_doc=suppressed,
        ):
            src = str(ef.source_document or "")
            if exclude_application and "loan_application" in src.lower():
                continue
            if ef.value is None or getattr(ef, "validation_status", "valid") in (
                "invalid",
                "missing",
            ):
                continue
            out.append((ef.value, src))
        return out

    overrides: Dict[str, Any] = {}
    sources: Dict[str, str] = {}

    incomes = [
        (n, src)
        for v, src in values("monthly_income", exclude_application=True)
        if (n := _as_number(v)) is not None and n > 0
    ]
    if incomes:
        low, src = min(incomes, key=lambda item: item[0])
        overrides["monthly_income"], sources["monthly_income"] = low, src

    emis = [
        (n, src)
        for v, src in values("existing_emi", exclude_application=True)
        if (n := _as_number(v)) is not None
    ]
    if emis:
        high, src = max(emis, key=lambda item: item[0])
        if high > float(applicant.existing_emi):
            overrides["existing_emi"], sources["existing_emi"] = high, src

    if include_bank_balance:
        balances = [
            (n, src)
            for v, src in values("bank_balance", exclude_application=True)
            if (n := _as_number(v)) is not None and n >= 0
        ]
        if balances:
            low, src = min(balances, key=lambda item: item[0])
            overrides["bank_balance"], sources["bank_balance"] = low, src

    ages = [
        (int(n), src)
        for v, src in values("age", exclude_application=True)
        if (n := _as_number(v)) is not None
    ]
    ages += [
        (age_on(d), src)
        for v, src in values("dob", exclude_application=True)
        if (d := parse_date(v)) is not None
    ]
    if ages:
        overrides["age"], sources["age"] = ages[0]

    emp = [
        (normalize_employment_type(v), src)
        for v, src in values("employment_type", exclude_application=True)
    ]
    if emp:
        overrides["employment_type"], sources["employment_type"] = emp[0]

    for field in ("loan_amount", "loan_tenure"):
        found = [
            (n, src)
            for v, src in values(field, exclude_application=False)
            if (n := _as_number(v)) is not None and n > 0
        ]
        if found:
            n, src = found[0]
            overrides[field] = int(n) if field == "loan_tenure" else n
            sources[field] = src

    return applicant.model_copy(update=overrides), sources


__all__ = ["DOCUMENTARY_SOURCES", "build_documentary_applicant"]
