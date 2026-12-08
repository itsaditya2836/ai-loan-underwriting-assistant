"""Shared documentary verification assessment for connected underwriting."""

import re

from app.schemas.applicant import DocumentPackageResult
from app.schemas.case_state import VerificationState

_FINDING_STATUS = re.compile(r"^\[DETERMINISTIC\s*\|\s*([A-Z_]+)\]")


def deterministic_verification_statuses(verification: VerificationState) -> set[str]:
    return {
        status[1]
        for entry in verification.verification_findings
        if (status := _FINDING_STATUS.match(entry.strip()))
    }


# Supplementary evidence fields recorded as UNAVAILABLE for transparency only.
# Such a finding never forces review and has nothing a human could verify, so
# it does not block promotion to HUMAN_VERIFIED on its own.
INFORMATIONAL_UNAVAILABLE_FIELDS = frozenset({"dob", "address", "employment_years"})

_FINDING_FIELD = re.compile(r"^\[DETERMINISTIC\s*\|\s*([A-Z_]+)\]\s*([a-z_]+):")


def human_verification_blocking_statuses(verification: VerificationState) -> set[str]:
    """Deterministic statuses that prevent HUMAN_VERIFIED promotion."""
    statuses: set[str] = set()
    for entry in verification.verification_findings:
        match = _FINDING_FIELD.match(entry.strip())
        if match is None:
            status = _FINDING_STATUS.match(entry.strip())
            if status:
                statuses.add(status[1])
            continue
        status, field_id = match[1], match[2]
        if status == "UNAVAILABLE" and field_id in INFORMATIONAL_UNAVAILABLE_FIELDS:
            continue
        statuses.add(status)
    return statuses


def assess_document_verification(
    package: DocumentPackageResult,
    verification: VerificationState,
    *,
    human_verified: bool = False,
    historical_status: str = "",
) -> str:
    """Apply precedence without promoting partial agreement over evidence gaps."""
    findings = deterministic_verification_statuses(verification)
    if (
        verification.discrepancies
        or "INCONSISTENT" in findings
        or package.field_conflicts
    ):
        return "CONFLICT"
    if (
        package.processing_status in {"failed", "unavailable"}
        or historical_status in {"FAILED", "UNAVAILABLE"}
        or (
            not package.documents_found
            and not package.documents_missing
            and not package.all_extracted_fields
            and not findings
        )
        or (
            findings == {"UNAVAILABLE"}
            and not package.documents_missing
            and not package.missing_critical_fields
        )
    ):
        return "UNAVAILABLE"
    if package.documents_missing or package.missing_critical_fields:
        return "INCOMPLETE"
    if (
        not package.is_complete
        or historical_status == "UNVERIFIED"
        or "UNVERIFIED" in findings
    ):
        return "UNVERIFIED"
    if human_verified:
        return "HUMAN_VERIFIED"
    if historical_status == "INCOMPLETE":
        return "INCOMPLETE"
    if findings & {"CONSISTENT", "HUMAN_VERIFIED"} or historical_status in {
        "CONSISTENT",
        "VERIFIED",
    }:
        return "CONSISTENT"
    return "UNVERIFIED"
