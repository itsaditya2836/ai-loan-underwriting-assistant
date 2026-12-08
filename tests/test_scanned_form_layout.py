"""Scanned two-column forms: OCR layout and person-name validation.

A scanned identity record lays labels and values out in two columns. With
Tesseract PSM 3 the labels were read as one block and the values as another,
so the line after "Full Legal Name:" was the photo placeholder ``[ SYNTHETIC .``.
That debris became the applicant name and raised a HIGH identity-fraud flag on
a clean applicant. PSM 4 keeps each label and value on one line, and the name
validator rejects debris that still slips through.
"""

from __future__ import annotations

import pymupdf
import pytest

from app.document_processing.ocr import OCRConfig, OCRProcessor
from app.document_processing.validation import (
    VALIDATION_INVALID,
    VALIDATION_VALID,
    validate_field_value,
    validate_person_name,
)
from tests.ocr_support import requires_tesseract


@pytest.mark.parametrize(
    "value",
    [
        "Priya Raghavan",
        "Dr. A. K. Sharma",
        "O'Neil-Smith",
        "José Álvarez",
        "प्रिया राघवन",
    ],
)
def test_real_names_are_plausible(value):
    assert validate_person_name(value) == (True, None)
    assert validate_field_value("applicant_name", value)[0] == VALIDATION_VALID


@pytest.mark.parametrize(
    "value",
    ["[ SYNTHETIC .", "SYNTHETIC PHOTO", "APP9604", "R", "Ravi_K", "A B C D E F G"],
)
def test_ocr_debris_is_not_a_name(value):
    assert validate_person_name(value)[0] is False
    for field in ("applicant_name", "employee_name", "account_holder"):
        assert validate_field_value(field, value)[0] == VALIDATION_INVALID


def test_default_ocr_layout_mode_keeps_rows_together():
    assert "--psm 4" in OCRConfig().tesseract_config
    assert "--psm 4" in OCRProcessor().tesseract_config


@requires_tesseract
def test_scanned_identity_record_reads_the_name_next_to_its_label(tmp_path):
    from scripts.generate_documents import generate_identity_pdf, get_styles

    native = tmp_path / "identity_native.pdf"
    generate_identity_pdf(
        {
            "applicant_id": "APP9604",
            "name": "Priya Raghavan",
            "age": 32,
            "gender": "Female",
            "city": "Pune",
        },
        str(native),
        get_styles(),
    )
    source, scanned = pymupdf.open(native), pymupdf.open()
    for page in source:
        image = page.get_pixmap(dpi=150)
        target = scanned.new_page(width=page.rect.width, height=page.rect.height)
        target.insert_image(target.rect, pixmap=image)
    path = tmp_path / "identity_scanned.pdf"
    scanned.save(path)

    text = OCRProcessor().ocr_pdf(str(path))
    text = text if isinstance(text, str) else "\n".join(p.text for p in text)
    assert "Full Legal Name: Priya Raghavan" in " ".join(text.split(" "))
