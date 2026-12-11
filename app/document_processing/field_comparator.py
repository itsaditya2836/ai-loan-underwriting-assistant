"""Shared, field-type-aware value comparator.

One comparator is used by the document package aggregation layer (same field
across documents) and by the Verification agent (declared profile value versus
documentary value), so that "conflict" has a single definition (audit F-05).

Every comparison returns one of five outcomes:

* ``MATCH``                 the values are identical as given.
* ``FORMATTING_VARIANCE``   the values differ only in presentation (case,
                            punctuation, corporate suffix, initials, name order,
                            thousands separators, date format). Non-blocking.
* ``WITHIN_TOLERANCE``      the values differ in substance but inside the
                            field's configured tolerance. Non-blocking.
* ``CONFLICT``              the values disagree beyond tolerance. Blocking.
* ``UNCOMPARABLE``          one side is missing or cannot be parsed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from pydantic import BaseModel, Field


class ComparisonOutcome(str, Enum):
    """Result of comparing two values of one field."""

    MATCH = "MATCH"
    FORMATTING_VARIANCE = "FORMATTING_VARIANCE"
    WITHIN_TOLERANCE = "WITHIN_TOLERANCE"
    CONFLICT = "CONFLICT"
    UNCOMPARABLE = "UNCOMPARABLE"

    @property
    def is_conflict(self) -> bool:
        return self is ComparisonOutcome.CONFLICT

    @property
    def is_agreement(self) -> bool:
        return self in (
            ComparisonOutcome.MATCH,
            ComparisonOutcome.FORMATTING_VARIANCE,
            ComparisonOutcome.WITHIN_TOLERANCE,
        )


class FieldType(str, Enum):
    """Comparison semantics for a field."""

    MONEY = "MONEY"
    INTEGER = "INTEGER"
    YEARS = "YEARS"
    PERSON_NAME = "PERSON_NAME"
    ENTITY_NAME = "ENTITY_NAME"
    EMPLOYMENT_TYPE = "EMPLOYMENT_TYPE"
    DATE = "DATE"
    ADDRESS = "ADDRESS"
    TEXT = "TEXT"


class FieldTolerancePolicy(BaseModel):
    """Configurable per-field tolerances for declared-versus-document checks."""

    policy_version: str = Field(default="field_tolerance_policy_v1")
    credit_score_tolerance_points: int = Field(
        default=0, ge=0, description="Credit score must match exactly by default"
    )
    age_tolerance_years: int = Field(
        default=1, ge=0, description="Declared age vs documentary age or DOB"
    )
    employment_years_tolerance: float = Field(
        default=1.0, ge=0.0, description="Declared vs documented experience (years)"
    )
    loan_amount_tolerance_inr: float = Field(
        default=1.0, ge=0.0, description="Requested amount must match to the rupee"
    )
    loan_tenure_tolerance_months: int = Field(
        default=0, ge=0, description="Requested tenure must match exactly"
    )
    money_formatting_epsilon: float = Field(
        default=0.005, ge=0.0, description="Rounding noise treated as identical"
    )
    name_similarity_threshold: float = Field(
        default=0.85, ge=0.0, le=1.0, description="Token similarity floor for names"
    )
    address_similarity_threshold: float = Field(
        default=0.8, ge=0.0, le=1.0, description="Token similarity floor for addresses"
    )

    @classmethod
    def default_policy(cls) -> "FieldTolerancePolicy":
        return cls()


@dataclass(frozen=True)
class ComparisonResult:
    """Outcome of one comparison with a short machine-readable detail."""

    outcome: ComparisonOutcome
    field_type: FieldType
    detail: str = ""
    difference: Optional[float] = None


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

_HONORIFIC_RE = re.compile(r"\b(?:MR|MRS|MS|MISS|DR|SHRI|SMT|KUM)\b\.?", re.IGNORECASE)
_CORPORATE_SUFFIX_RE = re.compile(
    r"\b(?:PVT|PRIVATE|LTD|LIMITED|LLP|INC|INCORPORATED|CORP|CORPORATION|CO|COMPANY)\b",
    re.IGNORECASE,
)
_MONEY_STRIP_RE = re.compile(r"(?:INR|RS\.?|₹|/-)", re.IGNORECASE)
_PIN_RE = re.compile(r"\b(\d{6})\b")

_ADDRESS_ABBREVIATIONS: Dict[str, str] = {
    "RD": "ROAD",
    "ST": "STREET",
    "STR": "STREET",
    "AVE": "AVENUE",
    "APT": "APARTMENT",
    "APTS": "APARTMENTS",
    "BLDG": "BUILDING",
    "FLR": "FLOOR",
    "FL": "FLOOR",
    "NO": "",
    "NUMBER": "",
    "OPP": "OPPOSITE",
    "NR": "NEAR",
    "SECT": "SECTOR",
    "SEC": "SECTOR",
    "NAGAR": "NAGAR",
    "MG": "MAHATMA GANDHI",
    "BLR": "BENGALURU",
    "BANGALORE": "BENGALURU",
    "BOMBAY": "MUMBAI",
    "MADRAS": "CHENNAI",
    "CALCUTTA": "KOLKATA",
}

_EMPLOYMENT_ALIASES: Dict[str, str] = {
    "SALARIED": "SALARIED",
    "SALARY": "SALARIED",
    "EMPLOYED": "SALARIED",
    "SELF EMPLOYED": "SELF_EMPLOYED",
    "SELFEMPLOYED": "SELF_EMPLOYED",
    "SELF EMPLOYED PROFESSIONAL": "SELF_EMPLOYED",
    "PROFESSIONAL": "SELF_EMPLOYED",
    "FREELANCER": "SELF_EMPLOYED",
    "BUSINESS": "BUSINESS_OWNER",
    "BUSINESS OWNER": "BUSINESS_OWNER",
    "BUSINESSMAN": "BUSINESS_OWNER",
    "PROPRIETOR": "BUSINESS_OWNER",
}

_DATE_FORMATS: Tuple[str, ...] = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d-%B-%Y",
    "%d %B %Y",
    "%b %d %Y",
    "%B %d %Y",
    "%Y/%m/%d",
)


def _tokens(value: Any) -> list[str]:
    cleaned = re.sub(r"[^\w\s]", " ", str(value or "").upper())
    return [t for t in cleaned.split() if t]


def normalize_text(value: Any) -> str:
    """Uppercase, strip punctuation and collapse whitespace."""
    return " ".join(_tokens(value))


def normalize_person_name(value: Any) -> str:
    """Strip honorifics and punctuation from a person name."""
    return normalize_text(_HONORIFIC_RE.sub(" ", str(value or "")))


def normalize_entity_name(value: Any) -> str:
    """Strip benign corporate suffixes ("Pvt Ltd", "Private Limited", ...)."""
    raw = str(value or "")
    stripped = normalize_text(_CORPORATE_SUFFIX_RE.sub(" ", raw.replace(".", " ")))
    return stripped or normalize_text(raw)


def normalize_employment_type(value: Any) -> str:
    """Map employment labels onto the policy vocabulary."""
    text = normalize_text(str(value or "").replace("_", " ").replace("-", " "))
    if text in _EMPLOYMENT_ALIASES:
        return _EMPLOYMENT_ALIASES[text]
    compact = text.replace(" ", "")
    for alias, canonical in _EMPLOYMENT_ALIASES.items():
        if alias.replace(" ", "") == compact:
            return canonical
    return text.replace(" ", "_")


def normalize_address_tokens(value: Any) -> list[str]:
    """Expand common address abbreviations and drop empty filler tokens."""
    out: list[str] = []
    for tok in _tokens(value):
        mapped = _ADDRESS_ABBREVIATIONS.get(tok, tok)
        out.extend(t for t in mapped.split() if t)
    return out


def parse_money(value: Any) -> Optional[float]:
    """Parse numbers such as 85000, '85,000.00', 'INR 85,000', '8,50,000/-'."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = _MONEY_STRIP_RE.sub("", str(value)).replace(",", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def parse_date(value: Any) -> Optional[date]:
    """Parse common Indian and ISO date formats."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = re.sub(r"\s+", " ", str(value).strip().replace(",", " "))
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.IGNORECASE)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def age_on(dob: date, as_of: Optional[date] = None) -> int:
    """Completed years between ``dob`` and ``as_of`` (default today)."""
    ref = as_of or date.today()
    years = ref.year - dob.year
    if (ref.month, ref.day) < (dob.month, dob.day):
        years -= 1
    return years


def _name_tokens_equivalent(a: list[str], b: list[str]) -> bool:
    """True when token lists agree up to order and initials ("A K Sharma")."""
    if sorted(a) == sorted(b):
        return True
    if len(a) != len(b):
        return False
    full_a = [t for t in a if len(t) > 1]
    full_b = [t for t in b if len(t) > 1]
    # Every full token on one side must appear on the other or be represented
    # by its initial; order is ignored.
    rem_b = list(b)
    for tok in a:
        if tok in rem_b:
            rem_b.remove(tok)
            continue
        match = next(
            (
                o
                for o in rem_b
                if (len(tok) == 1 and o.startswith(tok))
                or (len(o) == 1 and tok.startswith(o))
            ),
            None,
        )
        if match is None:
            return False
        rem_b.remove(match)
    # Require at least one shared full token so "A B" never equals "Arun Bose"
    # purely by initials.
    return bool(set(full_a) & set(full_b))


def _jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


# ---------------------------------------------------------------------------
# Comparator
# ---------------------------------------------------------------------------

_FIELD_TYPES: Dict[str, FieldType] = {
    "monthly_income": FieldType.MONEY,
    "declared_monthly_income": FieldType.MONEY,
    "net_salary": FieldType.MONEY,
    "net_income": FieldType.MONEY,
    "gross_salary": FieldType.MONEY,
    "salary_credit": FieldType.MONEY,
    "existing_emi": FieldType.MONEY,
    "declared_existing_emi": FieldType.MONEY,
    "emi_debit": FieldType.MONEY,
    "bank_balance": FieldType.MONEY,
    "declared_bank_balance": FieldType.MONEY,
    "closing_balance": FieldType.MONEY,
    "opening_balance": FieldType.MONEY,
    "monthly_expenses": FieldType.MONEY,
    "loan_amount": FieldType.MONEY,
    "estimated_new_emi": FieldType.MONEY,
    "credit_score": FieldType.INTEGER,
    "loan_tenure": FieldType.INTEGER,
    "number_of_dependents": FieldType.INTEGER,
    "age": FieldType.YEARS,
    "employment_years": FieldType.YEARS,
    "applicant_name": FieldType.PERSON_NAME,
    "employee_name": FieldType.PERSON_NAME,
    "account_holder": FieldType.PERSON_NAME,
    "employer_name": FieldType.ENTITY_NAME,
    "business_name": FieldType.ENTITY_NAME,
    "employment_type": FieldType.EMPLOYMENT_TYPE,
    "dob": FieldType.DATE,
    "date_of_birth": FieldType.DATE,
    "issue_date": FieldType.DATE,
    "address": FieldType.ADDRESS,
}


def field_type_for(field_name: str) -> FieldType:
    """Infer comparison semantics from a canonical field name."""
    base = str(field_name or "").strip().lower()
    return _FIELD_TYPES.get(base, FieldType.TEXT)


class FieldComparator:
    """Compares two values of one field under a tolerance policy."""

    def __init__(self, policy: Optional[FieldTolerancePolicy] = None) -> None:
        self.policy = policy or FieldTolerancePolicy.default_policy()

    def tolerance_for(self, field_name: str) -> float:
        p = self.policy
        return {
            "credit_score": float(p.credit_score_tolerance_points),
            "age": float(p.age_tolerance_years),
            "employment_years": float(p.employment_years_tolerance),
            "loan_amount": float(p.loan_amount_tolerance_inr),
            "loan_tenure": float(p.loan_tenure_tolerance_months),
        }.get(field_name, 0.0)

    def compare(
        self,
        field_name: str,
        value_a: Any,
        value_b: Any,
        *,
        field_type: Optional[FieldType] = None,
        tolerance: Optional[float] = None,
    ) -> ComparisonResult:
        ftype = field_type or field_type_for(field_name)
        tol = self.tolerance_for(field_name) if tolerance is None else tolerance

        if _is_blank(value_a) or _is_blank(value_b):
            return ComparisonResult(ComparisonOutcome.UNCOMPARABLE, ftype, "missing")
        if value_a == value_b and type(value_a) is type(value_b):
            return ComparisonResult(ComparisonOutcome.MATCH, ftype, "identical", 0.0)

        handler = {
            FieldType.MONEY: self._numeric,
            FieldType.INTEGER: self._numeric,
            FieldType.YEARS: self._numeric,
            FieldType.PERSON_NAME: self._person,
            FieldType.ENTITY_NAME: self._entity,
            FieldType.EMPLOYMENT_TYPE: self._employment,
            FieldType.DATE: self._date,
            FieldType.ADDRESS: self._address,
        }.get(ftype, self._text)
        return handler(ftype, value_a, value_b, tol)

    def is_conflict(self, field_name: str, value_a: Any, value_b: Any) -> bool:
        return self.compare(field_name, value_a, value_b).outcome.is_conflict

    # -- handlers -----------------------------------------------------------

    def _numeric(
        self, ftype: FieldType, a: Any, b: Any, tol: float
    ) -> ComparisonResult:
        na, nb = parse_money(a), parse_money(b)
        if na is None or nb is None:
            return self._text(ftype, a, b, tol)
        diff = abs(na - nb)
        if diff <= self.policy.money_formatting_epsilon:
            outcome = (
                ComparisonOutcome.MATCH
                if str(a).strip() == str(b).strip()
                else ComparisonOutcome.FORMATTING_VARIANCE
            )
            return ComparisonResult(outcome, ftype, "numerically equal", diff)
        if diff <= tol:
            return ComparisonResult(
                ComparisonOutcome.WITHIN_TOLERANCE,
                ftype,
                f"difference {diff:g} within tolerance {tol:g}",
                diff,
            )
        return ComparisonResult(
            ComparisonOutcome.CONFLICT,
            ftype,
            f"difference {diff:g} exceeds tolerance {tol:g}",
            diff,
        )

    def _person(self, ftype: FieldType, a: Any, b: Any, tol: float) -> ComparisonResult:
        ta = normalize_person_name(a).split()
        tb = normalize_person_name(b).split()
        if not ta or not tb:
            return ComparisonResult(ComparisonOutcome.UNCOMPARABLE, ftype, "empty")
        if _name_tokens_equivalent(ta, tb):
            return ComparisonResult(
                ComparisonOutcome.FORMATTING_VARIANCE,
                ftype,
                "same name up to case, punctuation, honorific, order or initials",
                0.0,
            )
        sim = _jaccard(ta, tb)
        if sim >= self.policy.name_similarity_threshold:
            return ComparisonResult(
                ComparisonOutcome.WITHIN_TOLERANCE, ftype, f"similarity {sim:.2f}", sim
            )
        from app.fraud.rules import name_spelling_variant

        variant = name_spelling_variant(" ".join(ta), " ".join(tb))
        detail = (
            f"likely a spelling variant: letters {variant:.0%} alike, words {sim:.2f}"
            if variant is not None
            else f"similarity {sim:.2f}"
        )
        return ComparisonResult(ComparisonOutcome.CONFLICT, ftype, detail, sim)

    def _entity(self, ftype: FieldType, a: Any, b: Any, tol: float) -> ComparisonResult:
        na, nb = normalize_entity_name(a), normalize_entity_name(b)
        if na == nb:
            return ComparisonResult(
                ComparisonOutcome.FORMATTING_VARIANCE,
                ftype,
                "same entity up to case, punctuation or corporate suffix",
                0.0,
            )
        # "Acme FinTech" vs "AcmeFintech": compare without spaces as well
        if na.replace(" ", "") == nb.replace(" ", ""):
            return ComparisonResult(
                ComparisonOutcome.FORMATTING_VARIANCE, ftype, "spacing only", 0.0
            )
        return ComparisonResult(
            ComparisonOutcome.CONFLICT, ftype, "different entity names"
        )

    def _employment(
        self, ftype: FieldType, a: Any, b: Any, tol: float
    ) -> ComparisonResult:
        na, nb = normalize_employment_type(a), normalize_employment_type(b)
        if na == nb:
            return ComparisonResult(
                ComparisonOutcome.FORMATTING_VARIANCE, ftype, f"both {na}", 0.0
            )
        return ComparisonResult(ComparisonOutcome.CONFLICT, ftype, f"{na} vs {nb}")

    def _date(self, ftype: FieldType, a: Any, b: Any, tol: float) -> ComparisonResult:
        da, db = parse_date(a), parse_date(b)
        if da is None or db is None:
            return self._text(ftype, a, b, tol)
        if da == db:
            return ComparisonResult(
                ComparisonOutcome.FORMATTING_VARIANCE, ftype, "same date", 0.0
            )
        days = abs((da - db).days)
        if days <= tol:
            return ComparisonResult(
                ComparisonOutcome.WITHIN_TOLERANCE, ftype, f"{days} days apart", days
            )
        return ComparisonResult(
            ComparisonOutcome.CONFLICT, ftype, f"{days} days apart", float(days)
        )

    def _address(
        self, ftype: FieldType, a: Any, b: Any, tol: float
    ) -> ComparisonResult:
        pins_a = set(_PIN_RE.findall(str(a)))
        pins_b = set(_PIN_RE.findall(str(b)))
        if pins_a and pins_b and pins_a.isdisjoint(pins_b):
            return ComparisonResult(
                ComparisonOutcome.CONFLICT, ftype, "different PIN codes"
            )
        ta, tb = normalize_address_tokens(a), normalize_address_tokens(b)
        if sorted(ta) == sorted(tb) or set(ta) == set(tb):
            return ComparisonResult(
                ComparisonOutcome.FORMATTING_VARIANCE,
                ftype,
                "same address tokens",
                1.0,
            )
        sim = _jaccard(ta, tb)
        if sim >= self.policy.address_similarity_threshold:
            return ComparisonResult(
                ComparisonOutcome.WITHIN_TOLERANCE,
                ftype,
                f"token similarity {sim:.2f}",
                sim,
            )
        return ComparisonResult(
            ComparisonOutcome.CONFLICT, ftype, f"token similarity {sim:.2f}", sim
        )

    def _text(self, ftype: FieldType, a: Any, b: Any, tol: float) -> ComparisonResult:
        if normalize_text(a) == normalize_text(b):
            return ComparisonResult(
                ComparisonOutcome.FORMATTING_VARIANCE,
                ftype,
                "same text up to case, punctuation or spacing",
                0.0,
            )
        return ComparisonResult(ComparisonOutcome.CONFLICT, ftype, "different text")


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


DEFAULT_COMPARATOR = FieldComparator()


def values_conflict(field_name: str, value_a: Any, value_b: Any) -> bool:
    """Convenience wrapper used by package aggregation."""
    return DEFAULT_COMPARATOR.compare(field_name, value_a, value_b).outcome.is_conflict


__all__ = [
    "ComparisonOutcome",
    "ComparisonResult",
    "DEFAULT_COMPARATOR",
    "FieldComparator",
    "FieldTolerancePolicy",
    "FieldType",
    "age_on",
    "field_type_for",
    "normalize_address_tokens",
    "normalize_employment_type",
    "normalize_entity_name",
    "normalize_person_name",
    "parse_date",
    "parse_money",
    "values_conflict",
]
