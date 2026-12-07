"""Normalize Groq HTTP details using fixed categories and local schema paths."""

from __future__ import annotations

from pydantic import BaseModel

from app.llm.base import safe_schema_field_path
from app.llm.schemas import ProviderErrorDiagnostic

_ERROR_TYPES = {
    "invalid_request_error",
    "authentication_error",
    "rate_limit_error",
    "server_error",
}
_SCHEMA_ERRORS = {
    "invalid_json_schema": "invalid_strict_schema",
    "invalid_schema": "invalid_strict_schema",
    "unsupported_schema_keyword": "unsupported_schema_construct",
    "unsupported_schema_construct": "unsupported_schema_construct",
}
_PARAMETER_ERRORS = {"invalid_parameter", "unsupported_parameter", "unsupported_value"}
_ERROR_CODES = {
    *_SCHEMA_ERRORS,
    *_PARAMETER_ERRORS,
    "json_validate_failed",
    "invalid_api_key",
    "rate_limit_exceeded",
}
_PARAMETER_CATEGORIES = {
    "response_format": "structured_output",
    "response_format.json_schema": "structured_output",
    "response_format.json_schema.schema": "structured_output",
    "reasoning_effort": "reasoning",
    "reasoning_format": "reasoning",
    "include_reasoning": "reasoning",
    "max_completion_tokens": "completion_limit",
    "max_tokens": "completion_limit",
    "model": "model",
    "temperature": "sampling",
    "top_p": "sampling",
    "messages": "messages",
    "stream": "streaming",
    "logprobs": "unsupported_openai_option",
    "top_logprobs": "unsupported_openai_option",
    "logit_bias": "unsupported_openai_option",
    "messages[].name": "unsupported_openai_option",
}


def describe_groq_http_error(
    status: int,
    raw_error: object,
    schema: type[BaseModel] | None,
) -> ProviderErrorDiagnostic:
    """Read explicit codes and parameter metadata. Discard all provider prose."""
    error = raw_error if isinstance(raw_error, dict) else {}
    raw_type = error.get("type")
    error_type = (
        raw_type if isinstance(raw_type, str) and raw_type in _ERROR_TYPES else None
    )
    raw_code = error.get("code")
    code = raw_code if isinstance(raw_code, str) and raw_code in _ERROR_CODES else None
    param = error.get("param")
    parameter_category = (
        _PARAMETER_CATEGORIES.get(param) if isinstance(param, str) else None
    )
    stage = None
    if status in (401, 403):
        category = "authentication"
    elif status == 429:
        category = "rate_limit"
    elif status >= 500:
        category = "upstream_failure"
    elif status in (400, 422) and code == "json_validate_failed":
        category = "provider_structured_generation_failure"
        stage = "provider_generation_validation"
    elif status in (400, 422) and code in _SCHEMA_ERRORS:
        category = _SCHEMA_ERRORS[code]
        stage = "provider_schema_validation"
    elif status in (400, 422) and code in _PARAMETER_ERRORS:
        category = (
            "unsupported_reasoning_configuration"
            if parameter_category == "reasoning" and code != "invalid_parameter"
            else "invalid_request_parameter"
        )
        stage = "request_parameter_validation"
    else:
        category = "unknown_provider_rejection"

    field_path = None
    path = error.get("path")
    if (
        schema is not None
        and stage in ("provider_schema_validation", "provider_generation_validation")
        and isinstance(path, list)
        and 0 < len(path) <= 12
        and all(type(part) in (str, int) for part in path)
    ):
        known_path = safe_schema_field_path(
            schema.model_json_schema(), tuple(path), require_full=True
        )
        if known_path != "$":
            field_path = known_path

    return ProviderErrorDiagnostic(
        http_status=status,
        category=category,
        provider_error_type=error_type,
        provider_error_code=code,
        parameter_category=parameter_category,
        validation_stage=stage,
        schema_field_path=field_path,
        failed_generation_present="failed_generation" in error,
    )
