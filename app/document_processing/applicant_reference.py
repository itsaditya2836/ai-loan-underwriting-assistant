"""Recognize optional application references printed on documents."""

import re
from collections.abc import Iterator
from typing import Any

APPLICANT_REFERENCE_PATTERN = r"[A-Za-z0-9_-]{3,40}"
_CANONICAL = r"APP(?:[0-9]{4}|-[0-9]{8}-[0-9A-F]{4}|-[0-9A-F]{8})"
_CANONICAL_TOKEN = re.compile(_CANONICAL, re.IGNORECASE)
_RESERVED_PREFIX = re.compile(r"APP(?:[0-9]{4}|-[0-9]{8}-|-[0-9A-F]{8})", re.IGNORECASE)
_CUSTOM_TOKEN = re.compile(APPLICANT_REFERENCE_PATTERN)
# Keep canonical references out of longer values, including dotted/compound IDs.
_BOUNDARY = r"\w@/.-"
_BARE_REFERENCE = re.compile(
    rf"(?<![{_BOUNDARY}])({_CANONICAL})(?![{_BOUNDARY}])", re.IGNORECASE
)
_EXPLICIT_LABEL = re.compile(
    r"\bApplicant[ \t]+(?:Reference(?:[ \t]+ID)?|ID)"
    r"(?:[ \t]*:[ \t]*(?:\r?\n[ \t]*)?|[ \t]+)([^\s]*)",
    re.IGNORECASE,
)
_EMPLOYEE_LABEL = re.compile(
    r"\b(?:Identifier|Employee[ \t]+(?:ID|Code))"
    r"(?:[ \t]*:[ \t]*(?:\r?\n[ \t]*)?|[ \t]+)(?:EMP-)?([^\s]+)",
    re.IGNORECASE,
)
_SYNTHETIC_LOAN = re.compile(
    rf"(?<![{_BOUNDARY}])APP-REQ-({_CANONICAL})-[0-9]+(?![{_BOUNDARY}])",
    re.IGNORECASE,
)
_SYNTHETIC_ID = re.compile(
    rf"(?<![{_BOUNDARY}])SYN-ID-({_CANONICAL})-[0-9]+(?![{_BOUNDARY}])",
    re.IGNORECASE,
)
SYNTHETIC_ACCOUNT = re.compile(
    rf"(?<![{_BOUNDARY}])(SYN-ACC-[0-9]+-({_CANONICAL})-[0-9]+)(?![{_BOUNDARY}])",
    re.IGNORECASE,
)


def parse_applicant_reference(text: str) -> str | None:
    """Normalize standard references and accept custom IDs at explicit labels."""
    if _CANONICAL_TOKEN.fullmatch(text):
        return text.upper()
    if _CUSTOM_TOKEN.fullmatch(text) and not _RESERVED_PREFIX.match(text):
        return text
    return None


def document_applicant_references(
    text: str, document_type: str
) -> Iterator[tuple[str, str, str]]:
    """Yield candidate, exact matched evidence and the strength of its context."""
    explicit = list(_EXPLICIT_LABEL.finditer(text))
    for match in explicit:
        candidate = match[1].rstrip(".,;)]")
        # A labelled empty value is missing rather than a malformed identifier.
        yield candidate, match[0], "exact_label"

    if document_type in {"salary_slip", "income_statement", "employment_proof"}:
        for match in _EMPLOYEE_LABEL.finditer(text):
            candidate = match[1].rstrip(".,;)]")
            if _CANONICAL_TOKEN.fullmatch(candidate) or _RESERVED_PREFIX.match(
                candidate
            ):
                yield candidate, match[0], "exact_label"

    embedded = {
        "loan_application": (_SYNTHETIC_LOAN, 1),
        "identity_proof": (_SYNTHETIC_ID, 1),
        "identity_verification": (_SYNTHETIC_ID, 1),
        "bank_statement": (SYNTHETIC_ACCOUNT, 2),
    }.get(document_type)
    if embedded:
        pattern, group = embedded
        for match in pattern.finditer(text):
            yield match[group], match[group], "exact_label"

    if not explicit and document_type in {"unknown", "generic"}:
        for match in _BARE_REFERENCE.finditer(text):
            yield match[0], match[0], "weak_context"


def without_reference_diagnostics(
    diagnostics: dict[str, list[dict[str, Any]]] | None,
) -> dict[str, list[dict[str, Any]]]:
    """Remove optional reference checks from persisted package diagnostics."""
    return {
        filename: material
        for filename, entries in (diagnostics or {}).items()
        if (
            material := [
                entry for entry in entries if entry.get("field_name") != "applicant_id"
            ]
        )
    }


def has_legacy_reference_diagnostics(validation: dict[str, Any]) -> bool:
    """Identify saved cases affected by the former PDF reference checks."""
    if "applicant_id" in (validation.get("field_conflicts") or {}):
        return True
    for category in ("invalid_fields", "ambiguous_fields"):
        entries = validation.get(category) or {}
        if entries != without_reference_diagnostics(entries):
            return True
    return False
