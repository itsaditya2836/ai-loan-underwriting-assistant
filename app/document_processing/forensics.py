"""PDF structure forensics captured at intake (audit F-14).

The manifest hash only shows that a file changed after upload. This module
records what the PDF itself says about its history, so the Fraud agent can
judge it later without re-opening the file:

- producer and creator applications;
- creation and modification dates;
- the number of ``%%EOF`` markers (more than one means incremental-update
  layers, that is, the file was edited and re-saved after it was first written).

Only metadata is kept, never page text. Every value is an indicator for a
human reviewer, not proof of tampering.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import pymupdf

_PDF_DATE = re.compile(
    r"^D:(?P<y>\d{4})(?P<m>\d{2})?(?P<d>\d{2})?(?P<H>\d{2})?(?P<M>\d{2})?(?P<S>\d{2})?"
    r"(?P<tz>[Zz]|[+\-]\d{2}'?\d{2}'?)?"
)


def parse_pdf_date(raw: Optional[str]) -> Optional[str]:
    """Convert a PDF date string (``D:YYYYMMDDHHmmSS+hh'mm'``) to ISO 8601."""
    if not raw:
        return None
    m = _PDF_DATE.match(str(raw).strip())
    if not m:
        return None
    try:
        dt = datetime(
            int(m.group("y")),
            int(m.group("m") or 1),
            int(m.group("d") or 1),
            int(m.group("H") or 0),
            int(m.group("M") or 0),
            int(m.group("S") or 0),
        )
    except ValueError:
        return None
    tz = m.group("tz")
    if tz and tz.upper() != "Z":
        digits = tz.replace("'", "")
        sign = 1 if digits[0] == "+" else -1
        offset = timedelta(hours=int(digits[1:3]), minutes=int(digits[3:5] or 0))
        dt = dt.replace(tzinfo=timezone(sign * offset))
    else:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def inspect_pdf_forensics(file_path: str) -> Dict[str, Any]:
    """Return PDF history metadata for ``file_path``; never raises.

    ``inspected`` is False when the file could not be read, so a missing
    check is visible rather than silently skipped.
    """
    if not file_path or not os.path.isfile(file_path):
        return {"inspected": False, "reason": "file not available"}
    try:
        with open(file_path, "rb") as handle:
            raw = handle.read()
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            meta = dict(doc.metadata or {})
    except Exception as exc:  # pragma: no cover - defensive
        return {"inspected": False, "reason": f"unreadable: {type(exc).__name__}"}
    return {
        "inspected": True,
        "producer": (meta.get("producer") or "").strip() or None,
        "creator": (meta.get("creator") or "").strip() or None,
        "creation_date": parse_pdf_date(meta.get("creationDate")),
        "mod_date": parse_pdf_date(meta.get("modDate")),
        "eof_markers": raw.count(b"%%EOF"),
    }


__all__ = ["inspect_pdf_forensics", "parse_pdf_date"]
