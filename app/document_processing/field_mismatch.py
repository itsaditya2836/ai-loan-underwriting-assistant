"""Which extracted fields disagree with the application form, per document.

Feeds the document viewer. A field is flagged only from findings the agents
already recorded, never from a fresh comparison here, so the viewer and the
verdict can't disagree:

- ``mismatch``: the verification agent raised a ``VER-<FIELD>`` conflict for
  the form field this value checks, and the conflict names this document (or
  names no document at all).
- ``invalid`` / ``ambiguous``: the extractor's own validation for this file.
- ``conflict``: the field is in the package's cross-document conflicts.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

# Extracted field name -> the application-form field it evidences. Mirrors the
# candidate lists in app/agents/verification_agent.py.
EXTRACTED_TO_DECLARED: Dict[str, str] = {
    "net_salary": "monthly_income",
    "net_income": "monthly_income",
    "monthly_income": "monthly_income",
    "declared_monthly_income": "monthly_income",
    "salary_credit": "monthly_income",
    "emi_debit": "existing_emi",
    "existing_emi": "existing_emi",
    "declared_existing_emi": "existing_emi",
    "closing_balance": "bank_balance",
    "bank_balance": "bank_balance",
    "declared_bank_balance": "bank_balance",
    "applicant_name": "applicant_name",
    "employee_name": "applicant_name",
    "account_holder": "applicant_name",
    "employer_name": "employer_name",
    "credit_score": "credit_score",
    "age": "age",
    "dob": "dob",
    "date_of_birth": "dob",
    "employment_type": "employment_type",
    "employment_years": "employment_years",
    "loan_amount": "loan_amount",
    "loan_tenure": "loan_tenure",
    "address": "address",
}

# Form field -> key in the applicant record that holds the declared value.
_RECORD_KEY = {"applicant_name": "name"}
_MONEY = {"monthly_income", "existing_emi", "bank_balance", "loan_amount"}

FIELD_LABELS: Dict[str, str] = {
    "net_salary": "Net salary",
    "salary_credit": "Salary credited",
    "emi_debit": "EMI debits",
    "closing_balance": "Closing balance",
    "opening_balance": "Opening balance",
    "account_holder": "Account holder",
    "employee_name": "Employee name",
    "applicant_name": "Applicant name",
    "employer_name": "Employer",
    "gross_earnings": "Gross earnings",
    "total_deductions": "Total deductions",
    "total_credits": "Total credits",
    "total_debits": "Total debits",
    "other_income": "Other income",
    "basic_salary": "Basic salary",
}


MONEY_FIELDS = {
    "net_salary",
    "net_income",
    "monthly_income",
    "declared_monthly_income",
    "salary_credit",
    "emi_debit",
    "existing_emi",
    "declared_existing_emi",
    "closing_balance",
    "opening_balance",
    "bank_balance",
    "declared_bank_balance",
    "loan_amount",
    "monthly_expenses",
    "gross_earnings",
    "basic_salary",
    "total_deductions",
    "total_credits",
    "total_debits",
    "other_income",
}


def is_money_field(name: str) -> bool:
    return name in MONEY_FIELDS


def field_label(name: str) -> str:
    return FIELD_LABELS.get(name, name.replace("_", " ").capitalize())


def _conflicts_by_field(conflicts: Iterable[Any]) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for c in conflicts or []:
        if not isinstance(c, Mapping):
            continue
        cid = str(c.get("conflict_id") or "")
        if not cid.startswith("VER-"):
            continue
        field_id = cid[len("VER-") :].lower()
        out.setdefault(field_id, []).append(str(c.get("description") or ""))
    return out


def _names_document(description: str, filename: str) -> bool:
    if ".pdf" not in description.lower():
        return True  # conflict names no document: it applies to every source
    return filename.lower() in description.lower()


def _format_declared(field_id: str, value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if field_id in _MONEY:
        try:
            return f"₹{float(value):,.0f}"
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _listed(mapping: Mapping[str, Any], filename: str) -> set:
    items = mapping.get(filename) or []
    names = set()
    for item in items if isinstance(items, (list, tuple)) else [items]:
        if isinstance(item, Mapping):
            name = item.get("field_name") or item.get("field")
            if name:
                names.add(str(name))
        elif item:
            names.add(str(item))
    return names


def document_field_rows(
    document: Mapping[str, Any],
    record: Mapping[str, Any],
    conflicts: Iterable[Any],
    package: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """One row per extracted field of ``document`` with its flag and form value."""
    package = package or {}
    filename = str(document.get("filename") or "")
    by_field = _conflicts_by_field(conflicts)
    invalid = _listed(package.get("invalid_fields") or {}, filename)
    ambiguous = _listed(package.get("ambiguous_fields") or {}, filename)
    cross = set((package.get("field_conflicts") or {}).keys())
    is_form = str(document.get("document_type") or "") == "loan_application"

    rows: List[Dict[str, Any]] = []
    for key, data in (document.get("extracted_fields") or {}).items():
        data = data if isinstance(data, Mapping) else {"value": data}
        name = str(data.get("field_name") or key)
        declared = EXTRACTED_TO_DECLARED.get(name)
        form_value = (
            _format_declared(declared, record.get(_RECORD_KEY.get(declared, declared)))
            if declared
            else None
        )
        status, note = "ok", ""
        vstat = str(data.get("validation_status") or "valid").lower()
        if name in invalid or vstat == "invalid":
            status = "invalid"
            note = str(data.get("validation_message") or "Failed validation")
        elif declared and not is_form and declared in by_field:
            hits = [d for d in by_field[declared] if _names_document(d, filename)]
            if hits:
                status, note = "mismatch", hits[0]
        if status == "ok" and name in cross:
            status, note = "conflict", "Differs between documents"
        if status == "ok" and (name in ambiguous or vstat == "ambiguous"):
            status = "ambiguous"
            note = str(data.get("validation_message") or "Ambiguous value")
        rows.append(
            {
                "field": name,
                "label": field_label(name),
                "value": str(
                    data.get("value") if data.get("value") is not None else ""
                ),
                "page": int(data.get("page_number") or 1),
                "confidence": float(data.get("confidence") or 0.0),
                "declared_field": declared,
                "form_value": form_value,
                "status": status,
                "note": note,
            }
        )
    order = {"mismatch": 0, "invalid": 1, "conflict": 2, "ambiguous": 3, "ok": 4}
    rows.sort(key=lambda r: (order[r["status"]], r["label"]))
    return rows


def count_flags(rows: Iterable[Mapping[str, Any]]) -> int:
    return sum(1 for r in rows if r.get("status") != "ok")


__all__ = [
    "EXTRACTED_TO_DECLARED",
    "MONEY_FIELDS",
    "count_flags",
    "is_money_field",
    "document_field_rows",
    "field_label",
]
