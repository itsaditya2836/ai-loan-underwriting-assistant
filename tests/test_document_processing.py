"""Tests for Document Processing foundation and DocumentIntakeAgent."""

import pytest

from app.agents.document_agent import DocumentIntakeAgent
from app.document_processing.extractor import DocumentExtractor
from app.document_processing.ocr import OCRProcessor
from app.document_processing.pdf_reader import PDFReader
from app.schemas.applicant import Document
from tests.ocr_support import requires_tesseract


def test_document_schema_instantiation():
    """Verify Document Pydantic model can be instantiated with valid fields."""
    doc = Document(
        document_id="doc_001",
        applicant_id="app_123",
        document_type="salary_slip",
        file_path="data/documents/sample_slip.pdf",
    )
    assert doc.document_id == "doc_001"
    assert doc.status == "pending"
    assert doc.extracted_text is None
    assert doc.extracted_fields == {}


def test_document_agent_execution():
    """Verify DocumentIntakeAgent can process empty list cleanly."""
    agent = DocumentIntakeAgent()
    assert agent is not None
    assert agent.process([]) == []


def test_document_processing_components():
    """Verify PDFReader, OCRProcessor, and DocumentExtractor functionality."""
    reader = PDFReader()
    ocr = OCRProcessor()
    extractor = DocumentExtractor()

    # Reader handles non-existent gracefully
    info = reader.read_pdf("dummy.pdf")
    assert info.error is not None

    # OCR raises ValueError on None input
    with pytest.raises(ValueError):
        ocr.process_image(None)

    # Extractor extracts fields on dummy text without error
    fields = extractor.extract_fields("dummy text", "salary_slip")
    assert isinstance(fields, dict)


def test_single_page_render_keeps_page_identity_and_closes_document(
    tmp_path, monkeypatch
):
    import pymupdf

    from app.document_processing.security import (
        PDFValidationError,
        compute_bytes_sha256,
    )

    path = tmp_path / "two-pages.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=123, height=234).insert_text(
            (15, 30), "Synthetic first page"
        )
        pdf.new_page(width=294, height=180).insert_text(
            (15, 30), "Synthetic second page"
        )
        pdf.save(path)
    known = tmp_path / "known-digest"
    known.write_bytes(b"abc")
    assert compute_bytes_sha256(str(known)) == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
    reader = PDFReader()
    opened = []
    original = reader._open_validated_doc

    def track(file_path):
        result = original(file_path)
        opened.append(result[0])
        return result

    monkeypatch.setattr(reader, "_open_validated_doc", track)
    with reader.render_page_image(str(path), 2, dpi=72) as image:
        assert image.size == (294, 180)
        assert image.convert("L").getextrema()[0] < 128
    with pytest.raises(PDFValidationError, match="out of range"):
        reader.render_page_image(str(path), 3)
    with pytest.raises(PDFValidationError, match="must be >= 1"):
        reader.render_page_image(str(path), 0)
    assert len(opened) == 2 and all(pdf.is_closed for pdf in opened)


@requires_tesseract
def test_single_page_ocr_reports_backend_error_and_actual_text(monkeypatch):
    import pymupdf
    import pytesseract

    ocr = OCRProcessor()
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 70), "SYNTHETIC PAYROLL RECORD", fontsize=24)
        assert "SYNTHETIC PAYROLL RECORD" in ocr.ocr_page(page, dpi=180)

        def unavailable(*_args, **_kwargs):
            raise RuntimeError("Synthetic OCR timeout")

        monkeypatch.setattr(pytesseract, "image_to_string", unavailable)
        with pytest.raises(RuntimeError, match="timeout") as failure:
            ocr.ocr_page(page, dpi=200)
        assert failure.value.__cause__ is not None


@pytest.mark.parametrize(
    ("period", "valid"),
    [
        ("February 2024", True),
        ("29-Feb-2024", True),
        ("29-Feb-2026", False),
        ("January 1900", True),
        ("December 2100", True),
        ("December 1899", False),
        ("January 2101", False),
        ("02-Jan-2026 to 01-Jan-2026", False),
        ("01-Jan-2026 to 02-Jan-2026", True),
    ],
)
def test_document_period_bounds_are_consistent_across_formats(period, valid):
    from app.document_processing.validation import (
        VALIDATION_VALID,
        validate_date_period,
    )

    status, explanation = validate_date_period(period)
    assert (status == VALIDATION_VALID) is valid
    assert bool(explanation) is not valid


def test_ocr_cache_releases_image_on_hits_and_tracks_page_and_dpi(monkeypatch):
    import pytesseract
    from PIL import Image

    ocr = OCRProcessor()
    normalized, dispatch = [], []
    original = ocr._to_pil_image

    def track(image):
        copy = original(image)
        normalized.append(copy)
        return copy

    def recognize(_image, **kwargs):
        dispatch.append(kwargs["timeout"])
        return "Synthetic payroll"

    monkeypatch.setattr(ocr, "_to_pil_image", track)
    monkeypatch.setattr(pytesseract, "image_to_string", recognize)
    with Image.new("L", (350, 100), 255) as image:
        first = ocr.process_image_with_details(image, page_number=1, dpi=150)
        second = ocr.process_image_with_details(image, page_number=5, dpi=150)
        different = ocr.process_image_with_details(image, page_number=5, dpi=300)
        assert image.getpixel((0, 0)) == 255
    assert second.text == first.text == different.text == "Synthetic payroll"
    assert second.page_number == 5 and second.from_cache and not different.from_cache
    assert dispatch == [ocr.config.timeout_seconds] * 2
    for copy in normalized:
        with pytest.raises(ValueError, match="closed image"):
            copy.getpixel((0, 0))


def test_maintained_processing_aliases_match_canonical_exports():
    from importlib import import_module

    root = import_module("app.processing")
    for module in ("ocr", "pdf_reader", "document_package", "extractor"):
        wrapper = import_module(f"app.processing.{module}")
        implementation = import_module(f"app.document_processing.{module}")
        assert wrapper.__all__
        for name in wrapper.__all__:
            assert getattr(wrapper, name) is getattr(implementation, name), (
                module,
                name,
            )
    assert root.PDFReader is PDFReader and root.DocumentExtractor is DocumentExtractor
