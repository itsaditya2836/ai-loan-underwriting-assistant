"""Render one page of a stored applicant PDF as a PNG for the document viewer.

Pages are rasterized on the server through the same validated PyMuPDF open
used for extraction (size, page-count and structure limits), so the browser
only ever receives an image, never the PDF itself. Paths are confined to the
applicant's folder under the documents root.
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from typing import Optional

from app.document_processing.pdf_reader import PDFReader

PREVIEW_DPI = 110
MAX_PREVIEW_DPI = 200


class DocumentPreviewError(ValueError):
    """The requested document or page cannot be previewed."""


@dataclass(frozen=True)
class PagePreview:
    filename: str
    page: int
    page_count: int
    png: bytes


def resolve_document_path(base_dir: str, applicant_id: str, filename: str) -> str:
    """Absolute path of ``filename`` inside ``base_dir/applicant_id``, or raise.

    Rejects anything that is not a plain ``.pdf`` name or that resolves (for
    example through a link) outside the applicant's folder.
    """
    name = str(filename or "")
    if (
        not name
        or name != os.path.basename(name)
        or name.startswith(".")
        or not name.lower().endswith(".pdf")
    ):
        raise DocumentPreviewError("Unsupported document name.")
    folder = os.path.realpath(os.path.join(base_dir, applicant_id))
    path = os.path.realpath(os.path.join(folder, name))
    if os.path.dirname(path) != folder or not os.path.isfile(path):
        raise DocumentPreviewError("Document not found.")
    return path


def render_page(
    path: str,
    page: int = 1,
    *,
    dpi: int = PREVIEW_DPI,
    reader: Optional[PDFReader] = None,
) -> PagePreview:
    """PNG of 1-indexed ``page`` with the document's page count."""
    reader = reader or PDFReader()
    dpi = max(50, min(int(dpi), MAX_PREVIEW_DPI))
    try:
        # Same validated open as extraction (size, page and structure limits).
        doc, _, _, _ = reader._open_validated_doc(path)
    except Exception as exc:
        raise DocumentPreviewError("The PDF could not be opened safely.") from exc
    try:
        page_count = len(doc)
    finally:
        doc.close()
    if not 1 <= int(page) <= page_count:
        raise DocumentPreviewError(f"Page {page} is out of range (1..{page_count}).")
    try:
        image = reader.render_page_image(path, page_number=int(page), dpi=dpi)
    except Exception as exc:
        raise DocumentPreviewError("The page could not be rendered safely.") from exc
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return PagePreview(
        filename=os.path.basename(path),
        page=int(page),
        page_count=page_count,
        png=buf.getvalue(),
    )


__all__ = [
    "DocumentPreviewError",
    "PREVIEW_DPI",
    "PagePreview",
    "render_page",
    "resolve_document_path",
]
