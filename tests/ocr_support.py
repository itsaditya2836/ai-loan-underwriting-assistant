"""Shared detection of a working local Tesseract OCR binary for tests.

Tests that run real OCR are marked ``@requires_tesseract`` so the offline suite
skips them, with a reason, on machines where Tesseract is not installed. CI
installs Tesseract, so these tests still run there.
"""

import pytesseract
import pytest

from app.document_processing import ocr


def _tesseract_available() -> bool:
    command = ocr._find_tesseract_binary()
    if not command:
        return False
    previous = pytesseract.pytesseract.tesseract_cmd
    pytesseract.pytesseract.tesseract_cmd = command
    try:
        pytesseract.get_tesseract_version()
    except Exception:
        return False
    finally:
        pytesseract.pytesseract.tesseract_cmd = previous
    return True


TESSERACT_AVAILABLE = _tesseract_available()

requires_tesseract = pytest.mark.skipif(
    not TESSERACT_AVAILABLE,
    reason="Tesseract OCR binary not installed; real-OCR test skipped.",
)
