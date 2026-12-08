"""Security, Validation, and PII Masking Safeguards for Document Processing.

Provides:
- Controlled document-processing exception hierarchy
- File extension, PDF signature (%PDF-), and file-size validation
- Non-executing PDF active-content detection (/JS, /JavaScript, /OpenAction, /Launch, /AA)
- Sensitive identifier masking for diagnostic logs and summaries
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from typing import Any, List, Optional, Sequence, Tuple

import pymupdf

DEFAULT_MAX_FILE_SIZE_MIB = 25
DEFAULT_MAX_FILE_SIZE_BYTES = DEFAULT_MAX_FILE_SIZE_MIB * 1024 * 1024
DEFAULT_MAX_PAGES = 100
ALLOWED_PDF_EXTENSIONS = {".pdf"}

# Markers for potentially active/executable PDF structures (inspected passively, never executed).
_ACTIVE_CONTENT_MARKERS: Tuple[Tuple[bytes, str], ...] = (
    (b"/JavaScript", "Embedded /JavaScript dictionary entry detected"),
    (b"/JS", "Embedded /JS action entry detected"),
    (b"/OpenAction", "Automatic /OpenAction trigger detected"),
    (b"/Launch", "External /Launch action entry detected"),
    (b"/AA", "Additional-Actions (/AA) entry detected"),
)


class DocumentProcessingError(Exception):
    """Base controlled exception for Stage 3 document processing failures."""


class PDFProcessingError(DocumentProcessingError):
    """Base controlled exception for PDF parsing and reading errors."""


class PDFValidationError(PDFProcessingError):
    """Raised when a file fails extension, existence, or PDF header validation."""


class PDFEncryptedError(PDFValidationError):
    """Raised when a PDF is password-protected or encrypted and cannot be read."""


class PDFCorruptedError(PDFValidationError):
    """Raised when a PDF structure is corrupted, truncated, or contains zero pages."""


class PDFSizeLimitError(PDFValidationError):
    """Raised when a PDF exceeds configured file size or page count limits."""


class OCRProcessingError(DocumentProcessingError):
    """Raised when local OCR execution fails unrecoverably."""


def mask_identifier(value: Optional[str], visible_suffix: int = 4) -> str:
    """Mask an identifier or account string while preserving trailing verification chars."""
    if not value:
        return ""
    s = str(value).strip()
    if len(s) <= visible_suffix:
        return "*" * len(s)
    # Preserve non-sensitive synthetic prefix up to second hyphen if present, mask remainder
    return f"{'*' * (len(s) - visible_suffix)}{s[-visible_suffix:]}"


def mask_sensitive_text(text: str) -> str:
    """Mask synthetic or standard account numbers, ID refs, and long digit runs in logs."""
    if not text:
        return ""
    masked = re.sub(
        r"\b(SYN-(?:ACC|ID)-[A-Za-z0-9-]+?-)([A-Za-z0-9]{2,8})\b",
        lambda m: f"***{m.group(2)[-4:]}",
        text,
        flags=re.IGNORECASE,
    )
    masked = re.sub(
        r"\b([A-Z]{5}\d{4}[A-Z])\b",
        lambda m: f"******{m.group(1)[-4:]}",
        masked,
    )
    masked = re.sub(
        r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b",
        lambda m: f"********{m.group(0).replace('-', '').replace(' ', '')[-4:]}",
        masked,
    )
    masked = re.sub(
        r"\b\d{9,18}\b",
        lambda m: f"{'*' * (len(m.group(0)) - 4)}{m.group(0)[-4:]}",
        masked,
    )
    return masked


def strip_filesystem_paths(
    text: Optional[str],
    *,
    filename: Optional[str] = None,
    known_paths: Optional[Sequence[str]] = None,
) -> str:
    """Strip internal filesystem directory paths while optionally retaining leaf filenames."""
    if not text:
        return ""
    cleaned = str(text)
    safe_filename = os.path.basename(str(filename).strip()) if filename else None

    def _replacement_for_path(raw_path: str) -> str:
        norm = raw_path.strip()
        if norm.startswith("file://"):
            norm = norm[len("file://") :]
        parts = [p for p in re.split(r"[/\\]+", norm.rstrip("/\\")) if p]
        base = parts[-1] if parts else ""
        if safe_filename and base == safe_filename:
            return safe_filename
        if base.lower().endswith(".pdf"):
            return base
        return "[redacted-path]"

    # 1. Remove any explicit known file or directory paths (handles spaces cleanly).
    candidates: List[str] = []
    for raw in known_paths or ():
        if raw and isinstance(raw, str):
            s = raw.strip()
            candidates.append(s)
            try:
                rp = os.path.realpath(s)
                if rp != s:
                    candidates.append(rp)
            except OSError:
                pass
            parent = os.path.dirname(s)
            if parent and parent not in ("/", "\\"):
                candidates.append(parent)
                try:
                    rp_parent = os.path.realpath(parent)
                    if rp_parent != parent:
                        candidates.append(rp_parent)
                except OSError:
                    pass
    for runtime_root in (
        tempfile.gettempdir(),
        os.path.realpath(tempfile.gettempdir()),
        os.getcwd(),
        os.path.realpath(os.getcwd()),
    ):
        if runtime_root and runtime_root not in ("/", "\\"):
            candidates.append(runtime_root)

    seen_cand: set[str] = set()
    ordered_candidates: List[str] = []
    for c in sorted(candidates, key=len, reverse=True):
        if c and c not in seen_cand and len(c) > 1:
            seen_cand.add(c)
            ordered_candidates.append(c)

    for cand in ordered_candidates:
        if cand in cleaned:
            cleaned = cleaned.replace(cand, _replacement_for_path(cand))

    # 2. Sanitize quoted filesystem paths (Unix or Windows, with or without spaces).
    def _replace_quoted(match: re.Match[str]) -> str:
        quote = match.group(1)
        inner = match.group(2)
        if inner.startswith(("file:///", "/")) or re.match(
            r"^(?:[A-Za-z]:[\\/]|\\\\)", inner
        ):
            # Ignore MIME types or relative routes that aren't absolute paths
            return f"{quote}{_replacement_for_path(inner)}{quote}"
        return match.group(0)

    cleaned = re.sub(
        r"(['\"])((?:file://)?(?:/|[A-Za-z]:[\\/]|\\\\)[^'\"\n\r]+)\1",
        _replace_quoted,
        cleaned,
    )

    # 3. Sanitize unquoted Windows paths (e.g. C:\Users\...\file.pdf or \\host\share\file).
    cleaned = re.sub(
        r"(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|\\\\)[^\s'\":;,<>\n\r]+",
        lambda m: _replacement_for_path(m.group(0)),
        cleaned,
    )

    # 4. Sanitize unquoted Unix filesystem paths while sparing MIME types (application/pdf) and URLs.
    cleaned = re.sub(
        r"(?<![A-Za-z0-9._:/-])(?:file://)?/(?:private|tmp|var|Users|home|app|opt|srv|mnt|Volumes|Library|System|etc|usr|root|workspace)(?:/[^\s'\",;()<>\n\r]*)*",
        lambda m: _replacement_for_path(m.group(0)),
        cleaned,
    )
    cleaned = re.sub(
        r"(?<![A-Za-z0-9._:/-])(?:file://)?/(?:[A-Za-z0-9._~+@%-]+/)+[A-Za-z0-9._~+@%-]*",
        lambda m: _replacement_for_path(m.group(0)),
        cleaned,
    )
    # Collapse redundant prefixes created when both a runtime root and leaf suffix matched.
    if safe_filename:
        cleaned = cleaned.replace(f"[redacted-path]/{safe_filename}", safe_filename)
        cleaned = cleaned.replace(f"[redacted-path]\\{safe_filename}", safe_filename)
    cleaned = re.sub(
        r"\[redacted-path\](?:[/\\][^\s'\",;()<>]+)+", "[redacted-path]", cleaned
    )
    return cleaned


def sanitize_processing_error(
    error: Any,
    *,
    filename: Optional[str] = None,
    known_paths: Optional[Sequence[str]] = None,
    max_length: int = 320,
) -> str:
    """Sanitize a document-processing exception/message to strip paths and sensitive IDs."""
    safe_filename = os.path.basename(str(filename).strip()) if filename else None
    raw = str(error or "").strip()
    if not raw:
        return (
            f"Document processing failed for '{safe_filename}'"
            if safe_filename
            else "Document processing failed"
        )
    cleaned = strip_filesystem_paths(
        raw, filename=safe_filename, known_paths=known_paths
    )
    # Remove any accidental Python traceback location hints
    cleaned = re.sub(r'File\s+"[^"]+",\s+line\s+\d+(?:,\s+in\s+\S+)?', "", cleaned)
    cleaned = " ".join(cleaned.split())
    cleaned = mask_sensitive_text(cleaned)
    if not cleaned:
        cleaned = (
            f"Document processing failed for '{safe_filename}'"
            if safe_filename
            else "Document processing failed"
        )
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 3].rstrip() + "..."
    return cleaned


def compute_bytes_sha256(file_path: str) -> str:
    """Compute SHA-256 hex digest of a file using fixed-size chunk reads."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def validate_pdf_file(
    file_path: str,
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
) -> Tuple[int, str, List[str]]:
    """Validate path, extension, size limit, %PDF- header, and active-content markers.

    Returns:
        Tuple of (file_size_bytes, sha256_hex, security_warnings).

    Raises:
        FileNotFoundError: If file_path does not exist on disk.
        PDFValidationError: If extension, type, or PDF signature is invalid.
        PDFSizeLimitError: If file size exceeds max_file_size_bytes.
        PDFCorruptedError: If file is empty (0 bytes).
    """
    if not file_path or not isinstance(file_path, str):
        raise PDFValidationError("Invalid PDF file path.")

    safe_name = os.path.basename(file_path) or "document.pdf"

    if not os.path.exists(file_path):
        raise FileNotFoundError(f"PDF file not found: {safe_name}")

    if not os.path.isfile(file_path):
        raise PDFValidationError(f"Path is not a regular file: {safe_name}")

    _, ext = os.path.splitext(file_path)
    if ext.lower() not in ALLOWED_PDF_EXTENSIONS:
        raise PDFValidationError(
            f"Unsupported file extension '{ext or '(none)'}' for PDF reader; expected .pdf"
        )

    file_size = os.path.getsize(file_path)
    if file_size <= 0:
        raise PDFCorruptedError(f"Empty PDF file (0 bytes): {safe_name}")

    if max_file_size_bytes > 0 and file_size > max_file_size_bytes:
        raise PDFSizeLimitError(
            f"PDF size ({file_size} bytes) exceeds maximum allowed "
            f"({max_file_size_bytes} bytes): {safe_name}"
        )

    # Check %PDF- magic signature within first 1024 bytes per PDF specification
    with open(file_path, "rb") as f:
        header = f.read(1024)
    if b"%PDF-" not in header:
        raise PDFValidationError(
            f"Invalid PDF signature (missing %PDF- header): {safe_name}"
        )

    # Passive scan for active/scripted PDF actions; never executed
    hasher = hashlib.sha256()
    found_warnings: List[str] = []
    seen_labels: set[str] = set()
    tail = b""
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
            window = tail + chunk
            for marker, message in _ACTIVE_CONTENT_MARKERS:
                if message not in seen_labels and re.search(
                    re.escape(marker) + rb"(?![A-Za-z])", window
                ):
                    seen_labels.add(message)
                    found_warnings.append(
                        f"{os.path.basename(file_path)}: {message} (ignored passively)"
                    )
            tail = chunk[-32:]

    return file_size, hasher.hexdigest(), found_warnings


def open_validated_pdf(
    file_path: str,
    *,
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> Tuple[pymupdf.Document, int, str, List[str]]:
    """Validate headers/limits and structurally open a PDF document via PyMuPDF."""
    file_size, sha256, warnings = validate_pdf_file(
        file_path, max_file_size_bytes=max_file_size_bytes
    )
    safe_name = os.path.basename(file_path) or "document.pdf"
    try:
        doc = pymupdf.open(file_path)
    except Exception as exc:
        clean_exc = sanitize_processing_error(
            exc, filename=safe_name, known_paths=[file_path]
        )
        raise PDFCorruptedError(f"Failed to open PDF {safe_name}: {clean_exc}") from exc

    try:
        if getattr(doc, "needs_pass", False):
            raise PDFEncryptedError(f"PDF is password-protected/encrypted: {safe_name}")
        page_count = len(doc)
        if page_count <= 0:
            raise PDFCorruptedError(f"PDF contains 0 pages: {safe_name}")
        if max_pages > 0 and page_count > max_pages:
            raise PDFSizeLimitError(
                f"PDF page count ({page_count}) exceeds maximum allowed ({max_pages})"
            )
    except Exception:
        doc.close()
        raise

    return doc, file_size, sha256, warnings


def validate_pdf_structure(
    file_path: str,
    *,
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> Tuple[int, str, List[str]]:
    """Run full header, hash, active-marker, and PyMuPDF structural validation."""
    doc, file_size, sha256, warnings = open_validated_pdf(
        file_path,
        max_file_size_bytes=max_file_size_bytes,
        max_pages=max_pages,
    )
    doc.close()
    return file_size, sha256, warnings
