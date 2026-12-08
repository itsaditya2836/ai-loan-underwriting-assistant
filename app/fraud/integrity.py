"""Document integrity signals owned by the Fraud agent (audit F-14, G2).

Verification compares declared values with the documents. These checks look
at the documents themselves, which Verification does not do:

- INTEG-PDF-001  modification date earlier than creation date (MEDIUM);
- INTEG-PDF-002  incremental-update layers, the file was re-saved after it
                 was first written (LOW);
- INTEG-PDF-003  one document produced by a different application from all
                 the applicant's other documents (LOW);
- INTEG-BANK-001 bank statement arithmetic: opening + credits - debits must
                 equal closing (MEDIUM);
- INTEG-PLAUS-001 declared employment years exceed age minus 16 (LOW).

Each flag is an indicator for a human reviewer, never proof of fraud. Checks
that could not run are reported in ``not_checked`` rather than skipped silently.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.schemas.anomaly import AnomalyFlag, AnomalySeverity
from app.schemas.applicant import Applicant

# Clock skew tolerated between creation and modification timestamps.
_DATE_TOLERANCE = timedelta(minutes=1)
# Statement arithmetic tolerance: the larger of INR 1 and 0.1% of the closing.
_ARITH_ABS_TOLERANCE = 1.0
_ARITH_REL_TOLERANCE = 0.001
_MIN_WORKING_AGE = 16
_BANK_FIELDS = ("opening_balance", "total_credits", "total_debits", "closing_balance")


def _as_float(value: Any) -> Optional[float]:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _doc_name(ref: Any) -> str:
    return str(
        getattr(ref, "filename", None)
        or getattr(ref, "document_id", None)
        or "document"
    )


def _active_refs(doc_state: Any) -> List[Any]:
    """Document references that are not wholly superseded by a later upload."""
    return [
        ref
        for ref in getattr(doc_state, "document_references", []) or []
        if not getattr(ref, "superseded_by_filename", None)
    ]


def _pdf_flags(refs: List[Any]) -> Tuple[List[AnomalyFlag], List[str]]:
    flags: List[AnomalyFlag] = []
    not_checked: List[str] = []
    producers: Dict[str, Optional[str]] = {}
    for ref in refs:
        name = _doc_name(ref)
        meta = dict(getattr(ref, "pdf_forensics", {}) or {})
        if not meta.get("inspected"):
            not_checked.append(f"{name}: PDF metadata not inspected")
            continue
        producers[name] = meta.get("producer")
        created = _parse_iso(meta.get("creation_date"))
        modified = _parse_iso(meta.get("mod_date"))
        if created and modified and modified + _DATE_TOLERANCE < created:
            flags.append(
                AnomalyFlag(
                    rule_id="INTEG-PDF-001",
                    anomaly_type="DOCUMENT_INTEGRITY",
                    severity=AnomalySeverity.MEDIUM,
                    description=(
                        f"{name}: modification date is earlier than its creation "
                        "date, which normal saving does not produce."
                    ),
                    expected_value="mod_date >= creation_date",
                    observed_value=f"created {created.isoformat()}, modified {modified.isoformat()}",
                    source_documents=[name],
                    evidence="PDF document information dictionary",
                )
            )
        eofs = int(meta.get("eof_markers") or 0)
        if eofs > 1:
            flags.append(
                AnomalyFlag(
                    rule_id="INTEG-PDF-002",
                    anomaly_type="DOCUMENT_INTEGRITY",
                    severity=AnomalySeverity.LOW,
                    description=(
                        f"{name}: {eofs - 1} incremental update layer(s); the file was "
                        "edited and re-saved after it was first written."
                    ),
                    expected_value="1 %%EOF marker",
                    observed_value=f"{eofs} %%EOF markers",
                    source_documents=[name],
                    evidence="PDF file trailer structure",
                )
            )

    known = {n: p for n, p in producers.items() if p}
    if len(known) >= 3:
        counts = Counter(known.values())
        majority, majority_n = counts.most_common(1)[0]
        if majority_n == len(known) - 1:
            for name, producer in known.items():
                if producer != majority:
                    flags.append(
                        AnomalyFlag(
                            rule_id="INTEG-PDF-003",
                            anomaly_type="DOCUMENT_INTEGRITY",
                            severity=AnomalySeverity.LOW,
                            description=(
                                f"{name} was produced by a different application from "
                                "the applicant's other documents."
                            ),
                            expected_value=majority,
                            observed_value=producer,
                            source_documents=[name],
                            evidence="PDF Producer metadata",
                        )
                    )
    return flags, not_checked


def _bank_flags(refs: List[Any]) -> Tuple[List[AnomalyFlag], List[str]]:
    flags: List[AnomalyFlag] = []
    not_checked: List[str] = []
    for ref in refs:
        if getattr(ref, "document_type", "") != "bank_statement":
            continue
        name = _doc_name(ref)
        fields = getattr(ref, "extracted_fields", {}) or {}
        values = {
            key: _as_float(getattr(fields.get(key), "value", None))
            for key in _BANK_FIELDS
        }
        if any(v is None for v in values.values()):
            missing = [k for k, v in values.items() if v is None]
            not_checked.append(
                f"{name}: statement arithmetic not checked (missing {', '.join(missing)})"
            )
            continue
        expected = (
            values["opening_balance"] + values["total_credits"] - values["total_debits"]
        )
        closing = values["closing_balance"]
        tolerance = max(_ARITH_ABS_TOLERANCE, abs(closing) * _ARITH_REL_TOLERANCE)
        if abs(expected - closing) > tolerance:
            flags.append(
                AnomalyFlag(
                    rule_id="INTEG-BANK-001",
                    anomaly_type="STATEMENT_ARITHMETIC",
                    severity=AnomalySeverity.MEDIUM,
                    description=(
                        f"{name}: opening balance plus credits minus debits does not "
                        "equal the closing balance."
                    ),
                    expected_value=round(expected, 2),
                    observed_value=round(closing, 2),
                    source_documents=[name],
                    evidence=(
                        f"opening {values['opening_balance']:,.2f} + credits "
                        f"{values['total_credits']:,.2f} - debits "
                        f"{values['total_debits']:,.2f} = {expected:,.2f}; "
                        f"closing {closing:,.2f}"
                    ),
                )
            )
    return flags, not_checked


def _plausibility_flags(applicant: Optional[Applicant]) -> List[AnomalyFlag]:
    if applicant is None:
        return []
    years = _as_float(getattr(applicant, "employment_years", None))
    age = _as_float(getattr(applicant, "age", None))
    if years is None or age is None:
        return []
    if years > age - _MIN_WORKING_AGE:
        return [
            AnomalyFlag(
                rule_id="INTEG-PLAUS-001",
                anomaly_type="IMPLAUSIBLE_PROFILE",
                severity=AnomalySeverity.LOW,
                description=(
                    f"Declared employment of {years:g} years is more than age "
                    f"{age:g} minus {_MIN_WORKING_AGE}."
                ),
                expected_value=f"<= {age - _MIN_WORKING_AGE:g}",
                observed_value=years,
                source_documents=["applicant_profile"],
                evidence="declared profile",
            )
        ]
    return []


def check_document_integrity(
    doc_state: Any, applicant: Optional[Applicant] = None
) -> Tuple[List[AnomalyFlag], List[str]]:
    """Return ``(flags, not_checked)`` for the case's active documents."""
    refs = _active_refs(doc_state)
    pdf, pdf_skipped = _pdf_flags(refs)
    bank, bank_skipped = _bank_flags(refs)
    return [*pdf, *bank, *_plausibility_flags(applicant)], [
        *pdf_skipped,
        *bank_skipped,
    ]


__all__ = ["check_document_integrity"]
