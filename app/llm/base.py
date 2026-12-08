"""Abstract base class for provider-independent LLM adapters."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from app.llm.exceptions import (
    InvalidRequestError,
    LLMProviderError,
    StructuredOutputValidationError,
)
from app.llm.groq_schema import clip_to_schema
from app.llm.schemas import (
    LLMGenerationRequest,
    LLMGenerationResponse,
    LLMProviderHealth,
    LLMUsageMetadata,
    StructuredOutputDiagnostic,
    StructuredOutputIssue,
)

TModel = TypeVar("TModel", bound=BaseModel)


def safe_schema_field_path(
    schema: dict, location: tuple, *, require_full: bool = False
) -> str:
    """Use only local schema property names and index placeholders."""
    node = schema
    parts = []
    for segment in location:
        if ref := node.get("$ref"):
            node = schema.get("$defs", {}).get(ref.rsplit("/", 1)[-1], {})
        if isinstance(segment, int) and isinstance(node.get("items"), dict):
            parts.append("[]")
            node = node["items"]
        elif isinstance(segment, str) and segment in node.get("properties", {}):
            parts.append("." + segment)
            node = node["properties"][segment]
        else:
            if require_full:
                return "$"
            break
    return "$" + "".join(parts)


def describe_validation_error(
    schema: Type[BaseModel], error: ValidationError
) -> StructuredOutputDiagnostic:
    sanitized = error.errors(
        include_input=False, include_context=False, include_url=False
    )
    parse_error = any(entry["type"] == "json_invalid" for entry in sanitized)
    local_schema = schema.model_json_schema()
    categories = {
        "json_invalid": "invalid_json",
        "missing": "missing_required",
        "extra_forbidden": "unexpected_property",
        "enum": "invalid_enum",
        "literal_error": "invalid_literal",
        "model_type": "invalid_object",
        "model_attributes_type": "invalid_object",
        "dict_type": "invalid_object",
        "list_type": "invalid_list",
        "string_type": "invalid_string",
        "bool_type": "invalid_boolean",
        "bool_parsing": "invalid_boolean",
        "string_too_short": "string_too_short",
        "string_too_long": "string_too_long",
        "too_short": "list_too_short",
        "too_long": "list_too_long",
    }
    return StructuredOutputDiagnostic(
        stage="json_parsing" if parse_error else "schema_validation",
        error_count=error.error_count(),
        issues=[
            StructuredOutputIssue(
                category=categories.get(entry["type"], "invalid_value"),
                field_path=safe_schema_field_path(local_schema, entry["loc"]),
            )
            for entry in sanitized[:8]
        ],
    )


class BaseLLMProvider(ABC):
    """Common provider-independent contract implemented by Gemini and Groq adapters."""

    provider_name: str

    def __init__(self, model_name: str, timeout_seconds: float = 30.0) -> None:
        self.model_name = model_name
        self.timeout_seconds = timeout_seconds

    @abstractmethod
    def health_check(self, verify_connectivity: bool = False) -> LLMProviderHealth:
        """Report configuration and client initialization readiness safely without exposing secrets."""

    @abstractmethod
    def _invoke_text(
        self, request: LLMGenerationRequest, model: str, timeout: float
    ) -> tuple[str, LLMUsageMetadata]:
        """Execute provider-specific text generation and return (raw_text, usage)."""

    @abstractmethod
    def _invoke_structured(
        self,
        request: LLMGenerationRequest,
        schema: Type[TModel],
        model: str,
        timeout: float,
    ) -> tuple[str, LLMUsageMetadata]:
        """Execute provider-specific structured JSON generation and return (raw_json_text, usage)."""

    def generate_text(self, request: LLMGenerationRequest) -> LLMGenerationResponse:
        """Generate a plain-text response with normalized telemetry and error handling."""
        if not request.prompt or not request.prompt.strip():
            raise InvalidRequestError(
                self.provider_name,
                "Prompt must be a non-empty string.",
                model=self.model_name,
            )

        target_model = (request.model_override or self.model_name).strip()
        timeout = request.timeout_seconds or self.timeout_seconds
        start_perf = time.perf_counter()

        raw_text, usage = self._invoke_text(request, target_model, timeout)
        latency_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)

        if not raw_text or not raw_text.strip():
            raise StructuredOutputValidationError(
                self.provider_name,
                f"Provider '{self.provider_name}' returned an empty text response.",
                model=target_model,
                empty_response=True,
                usage=usage,
            )

        return LLMGenerationResponse(
            success=True,
            provider=self.provider_name,
            model=target_model,
            content=raw_text,
            structured_output=None,
            **usage.model_dump(),
            latency_ms=latency_ms,
            request_id=request.request_id,
        )

    def generate_structured(
        self,
        request: LLMGenerationRequest,
        schema: Optional[Type[TModel]] = None,
    ) -> LLMGenerationResponse:
        """Generate structured output strictly validated against a Pydantic schema."""
        target_schema = schema or request.response_schema
        if target_schema is None:
            raise InvalidRequestError(
                self.provider_name,
                "Structured generation requires a Pydantic response_schema.",
                model=self.model_name,
            )
        if not request.prompt or not request.prompt.strip():
            raise InvalidRequestError(
                self.provider_name,
                "Prompt must be a non-empty string.",
                model=self.model_name,
            )

        target_model = (request.model_override or self.model_name).strip()
        timeout = request.timeout_seconds or self.timeout_seconds
        start_perf = time.perf_counter()

        raw_json, usage = self._invoke_structured(
            request, target_schema, target_model, timeout
        )
        latency_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)

        if usage.output_truncated or not raw_json or not raw_json.strip():
            raise StructuredOutputValidationError(
                self.provider_name,
                (
                    "Provider truncated structured output."
                    if usage.output_truncated
                    else "Provider returned empty structured output."
                ),
                model=target_model,
                empty_response=not usage.output_truncated,
                usage=usage,
                diagnostic=StructuredOutputDiagnostic(
                    stage=(
                        "output_truncated"
                        if usage.output_truncated
                        else "empty_response"
                    ),
                    error_count=1,
                ),
            )

        # Over-long strings or lists are trimmed to the contract instead of failing
        # the whole advisory (providers do not enforce length limits reliably).
        raw_json = clip_to_schema(raw_json, target_schema)
        try:
            validated = target_schema.model_validate_json(raw_json, extra="forbid")
        except ValidationError as exc:
            raise StructuredOutputValidationError(
                self.provider_name,
                "Structured output failed local validation.",
                model=target_model,
                usage=usage,
                diagnostic=describe_validation_error(target_schema, exc),
            ) from None

        return LLMGenerationResponse(
            success=True,
            provider=self.provider_name,
            model=target_model,
            content=raw_json,
            structured_output=validated,
            **usage.model_dump(),
            latency_ms=latency_ms,
            request_id=request.request_id,
        )

    def validate_no_secret_leak(self, exc: Exception) -> LLMProviderError:
        """Wrap unexpected non-normalized exceptions safely."""
        if isinstance(exc, LLMProviderError):
            return exc
        return InvalidRequestError(
            self.provider_name,
            f"Unexpected provider failure ({type(exc).__name__})",
            model=self.model_name,
        )
