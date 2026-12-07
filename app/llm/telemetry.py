"""Lightweight, privacy-safe execution telemetry for centralized LLM calls.

Captures operational metadata (provider, model, tokens, duration, fallback, error codes)
while strictly prohibiting storage of raw prompts, applicant documents, PII, or secrets.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from threading import Lock
from typing import Callable, Deque, List, Optional

from pydantic import Field

from app.llm.schemas import (
    LLMUsageMetadata,
    ProviderErrorDiagnostic,
    StructuredOutputDiagnostic,
)


class LLMTelemetryRecord(LLMUsageMetadata):
    """Normalized non-sensitive execution telemetry for one LLM call."""

    request_id: str
    provider: str
    model: str
    started_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    duration_ms: float = Field(default=0.0, ge=0.0)
    validation_diagnostic: Optional[StructuredOutputDiagnostic] = None
    provider_error_diagnostic: Optional[ProviderErrorDiagnostic] = None
    estimated_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    cost_basis: Optional[str] = None
    reservation_id: Optional[str] = None
    success: bool
    fallback_used: bool = False
    fallback_reason: Optional[str] = None
    error_code: Optional[str] = None
    application_id: Optional[str] = None
    run_id: Optional[str] = None


class LLMTelemetryRecorder:
    """Thread-safe bounded in-memory telemetry sink with optional observer callback."""

    def __init__(
        self,
        max_records: int = 500,
        sink: Optional[Callable[[LLMTelemetryRecord], None]] = None,
    ) -> None:
        self._records: Deque[LLMTelemetryRecord] = deque(maxlen=max_records)
        self._lock = Lock()
        self._sink = sink

    def record(self, entry: LLMTelemetryRecord) -> None:
        """Persist telemetry entry safely without touching prompts or secrets."""
        with self._lock:
            self._records.append(entry)
        if self._sink is not None:
            self._sink(entry)

    def list_records(self) -> List[LLMTelemetryRecord]:
        """Return a snapshot list of recorded telemetry events."""
        with self._lock:
            return list(self._records)

    def clear(self) -> None:
        """Clear buffered in-memory telemetry records."""
        with self._lock:
            self._records.clear()
