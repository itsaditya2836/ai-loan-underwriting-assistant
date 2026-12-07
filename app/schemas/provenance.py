"""Evidence, provenance, and calibration-aware confidence contracts.

Enforces strict separation between directly observed source evidence, OCR text,
deterministic calculations, ML predictions, LLM interpretations, and human findings.
An LLM interpretation must never masquerade as verified source evidence, and LLM
self-reported confidence is never marked as a calibrated probability.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.llm.exceptions import scrub_sensitive_text


class EvidenceSourceType(str, Enum):
    """Origin classification preventing synthetic inferences from posing as source facts."""

    ORIGINAL_DOCUMENT = "ORIGINAL_DOCUMENT"
    OCR_TEXT = "OCR_TEXT"
    DETERMINISTIC_CALCULATION = "DETERMINISTIC_CALCULATION"
    ML_PREDICTION = "ML_PREDICTION"
    LLM_INTERPRETATION = "LLM_INTERPRETATION"
    HUMAN_VERIFIED = "HUMAN_VERIFIED"


class ConfidenceScale(str, Enum):
    """Explicit numeric or qualitative scale of a confidence indicator."""

    UNIT_INTERVAL_0_1 = "0_to_1"
    PERCENTAGE_0_100 = "0_to_100"
    QUALITATIVE_TIER = "LOW_MEDIUM_HIGH"
    UNAVAILABLE = "UNAVAILABLE"


class ConfidenceSource(str, Enum):
    """Origin of a confidence metric (kept strictly separate across system layers)."""

    DETERMINISTIC_EXTRACTION = "DETERMINISTIC_EXTRACTION"
    ML_MODEL_PREDICTION = "ML_MODEL_PREDICTION"
    RULE_ENGINE_AGREEMENT = "RULE_ENGINE_AGREEMENT"
    LLM_SELF_ASSESSED = "LLM_SELF_ASSESSED"
    HUMAN_REVIEWER = "HUMAN_REVIEWER"
    UNAVAILABLE = "UNAVAILABLE"


class CalibrationStatus(str, Enum):
    """Explicit calibration statement preventing misinterpretation as calibrated probability."""

    CALIBRATED = "CALIBRATED"
    UNCALIBRATED_HEURISTIC = "UNCALIBRATED_HEURISTIC"
    UNCALIBRATED_LLM_SELF_REPORT = "UNCALIBRATED_LLM_SELF_REPORT"
    EMPIRICAL_UNVERIFIED = "EMPIRICAL_UNVERIFIED"


class ConfidenceAssessment(BaseModel):
    """Transparent confidence and uncertainty representation without fake probability claims."""

    model_config = ConfigDict(extra="forbid")

    value: Optional[Union[float, str]] = Field(
        default=None,
        description="Numeric score (per scale) or qualitative tier; None when unavailable",
    )
    scale: ConfidenceScale = Field(default=ConfidenceScale.UNAVAILABLE)
    source: ConfidenceSource = Field(default=ConfidenceSource.UNAVAILABLE)
    calibration_status: CalibrationStatus = Field(
        default=CalibrationStatus.EMPIRICAL_UNVERIFIED
    )
    explanation: str = Field(
        default="", description="Reason supporting the confidence or uncertainty rating"
    )
    uncertainty_notes: List[str] = Field(
        default_factory=list,
        description="Explicit caveats, missing evidence, or ambiguity notes",
    )

    @model_validator(mode="after")
    def _validate_confidence_semantics(self) -> "ConfidenceAssessment":
        if self.scale == ConfidenceScale.UNIT_INTERVAL_0_1 and self.value is not None:
            if not isinstance(self.value, (int, float)) or not (
                0.0 <= float(self.value) <= 1.0
            ):
                raise ValueError(
                    "Confidence value with scale '0_to_1' must be between 0.0 and 1.0."
                )
        elif self.scale == ConfidenceScale.PERCENTAGE_0_100 and self.value is not None:
            if not isinstance(self.value, (int, float)) or not (
                0.0 <= float(self.value) <= 100.0
            ):
                raise ValueError(
                    "Confidence value with scale '0_to_100' must be between 0.0 and 100.0."
                )

        if (
            self.source == ConfidenceSource.LLM_SELF_ASSESSED
            and self.calibration_status == CalibrationStatus.CALIBRATED
        ):
            raise ValueError(
                "LLM self-assessed confidence cannot be marked as CALIBRATED; use UNCALIBRATED_LLM_SELF_REPORT."
            )

        self.explanation = scrub_sensitive_text(self.explanation)
        self.uncertainty_notes = [
            scrub_sensitive_text(note) for note in self.uncertainty_notes
        ]
        return self


class EvidenceReference(BaseModel):
    """Traceable provenance pointer grounding every finding or explicitly marking inference."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(default_factory=lambda: f"EV-{uuid.uuid4().hex[:10]}")
    source_type: EvidenceSourceType
    source_document: Optional[str] = Field(
        default=None, description="Filename or logical document category"
    )
    document_id: Optional[str] = Field(
        default=None, description="Unique document identifier"
    )
    page_number: Optional[int] = Field(
        default=None, ge=1, description="1-indexed source page number when available"
    )
    field_or_section: Optional[str] = Field(
        default=None, description="Extracted field name, rule ID, or document section"
    )
    extracted_value_ref: Optional[str] = Field(
        default=None,
        description="Masked or sanitized excerpt/reference value (never raw credentials/PII)",
    )
    extraction_method: Optional[str] = Field(
        default=None,
        description="digital | ocr | deterministic_rule | random_forest | llm | human",
    )
    verification_status: str = Field(
        default="unverified",
        description="valid | unverified | invalid | missing | ambiguous | human_verified | inferred",
    )
    is_inference: bool = Field(
        default=False,
        description="True when claim is analytical/LLM synthesis rather than direct source fact",
    )
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def _enforce_provenance_integrity(self) -> "EvidenceReference":
        # Prevent LLM interpretations from masquerading as directly verified documentary facts.
        if self.source_type == EvidenceSourceType.LLM_INTERPRETATION:
            self.is_inference = True
            if self.verification_status.lower() in {
                "valid",
                "verified",
                "human_verified",
            }:
                raise ValueError(
                    "LLM_INTERPRETATION evidence cannot carry verification_status "
                    f"'{self.verification_status}'; mark as 'inferred' or 'unverified'."
                )
        if self.extracted_value_ref is not None:
            self.extracted_value_ref = scrub_sensitive_text(self.extracted_value_ref)
        return self
