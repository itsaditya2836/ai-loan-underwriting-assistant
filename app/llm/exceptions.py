"""Normalized exception hierarchy and secret-redaction helpers for LLM providers."""

from __future__ import annotations

import re
from enum import Enum
from typing import Iterable, Optional

from app.llm.schemas import (
    LLMUsageMetadata,
    ProviderErrorDiagnostic,
    StructuredOutputDiagnostic,
)

_SECRET_PATTERN = re.compile(
    r"(AIza[0-9A-Za-z\-_]{16,}|(?:xai-|gsk_|sk-)[0-9A-Za-z\-_]{16,}|Bearer\s+[0-9A-Za-z\-_.]{12,})"
)


def scrub_sensitive_text(message: str, secrets: Iterable[Optional[str]] = ()) -> str:
    """Remove API keys or bearer tokens from error messages before logging/returning."""
    cleaned = _SECRET_PATTERN.sub("[REDACTED_SECRET]", str(message or ""))
    for secret in secrets:
        if secret and len(secret.strip()) >= 6:
            cleaned = cleaned.replace(secret.strip(), "[REDACTED_SECRET]")
    return cleaned


class LLMErrorCode(str, Enum):
    """Normalized machine-readable error codes across providers."""

    MISSING_API_KEY = "MISSING_API_KEY"
    INVALID_API_KEY = "INVALID_API_KEY"
    UNSUPPORTED_PROVIDER = "UNSUPPORTED_PROVIDER"
    PROVIDER_RETIRED = "PROVIDER_RETIRED"
    ROUTING_UNAVAILABLE = "ROUTING_UNAVAILABLE"
    SCHEMA_INCOMPATIBLE = "SCHEMA_INCOMPATIBLE"
    UNSUPPORTED_MODEL = "UNSUPPORTED_MODEL"
    RATE_LIMIT = "RATE_LIMIT"
    TIMEOUT = "TIMEOUT"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    INVALID_REQUEST = "INVALID_REQUEST"
    STRUCTURED_OUTPUT_VALIDATION_ERROR = "STRUCTURED_OUTPUT_VALIDATION_ERROR"
    PROVIDER_INITIALIZATION_ERROR = "PROVIDER_INITIALIZATION_ERROR"
    EMPTY_RESPONSE = "EMPTY_RESPONSE"
    PROVIDER_DISABLED = "PROVIDER_DISABLED"
    COST_LIMIT_EXCEEDED = "COST_LIMIT_EXCEEDED"


class LLMProviderError(RuntimeError):
    """Base exception for normalized LLM integration failures."""

    def __init__(
        self,
        message: str,
        *,
        error_code: LLMErrorCode,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        retryable: bool = False,
        http_status: Optional[int] = None,
        usage: Optional[LLMUsageMetadata] = None,
        secrets_to_scrub: Iterable[Optional[str]] = (),
    ) -> None:
        safe_msg = scrub_sensitive_text(message, secrets_to_scrub)
        super().__init__(safe_msg)
        self.safe_message = safe_msg
        self.error_code = error_code
        self.provider = provider
        self.model = model
        self.retryable = retryable
        self.http_status = http_status
        self.usage = usage
        self.provider_error_diagnostic: Optional[ProviderErrorDiagnostic] = None


class MissingAPIKeyError(LLMProviderError):
    """Raised when a required provider API key is missing or blank."""

    def __init__(self, provider: str, message: Optional[str] = None) -> None:
        super().__init__(
            message or f"API key for provider '{provider}' is not configured.",
            error_code=LLMErrorCode.MISSING_API_KEY,
            provider=provider,
            retryable=False,
        )


class InvalidAPIKeyError(LLMProviderError):
    """Raised on authentication/authorization failure (HTTP 401/403)."""

    def __init__(
        self,
        provider: str,
        message: str = "Authentication failed with LLM provider.",
        *,
        model: Optional[str] = None,
        http_status: Optional[int] = 401,
        secrets_to_scrub: Iterable[Optional[str]] = (),
    ) -> None:
        super().__init__(
            message,
            error_code=LLMErrorCode.INVALID_API_KEY,
            provider=provider,
            model=model,
            retryable=False,
            http_status=http_status,
            secrets_to_scrub=secrets_to_scrub,
        )


class UnsupportedProviderError(LLMProviderError):
    """Raised when the requested or configured LLM provider is missing or unsupported."""

    def __init__(self, provider: Optional[str], message: Optional[str] = None) -> None:
        super().__init__(
            message
            or "Unsupported or unconfigured LLM provider. Select gemini or groq.",
            error_code=LLMErrorCode.UNSUPPORTED_PROVIDER,
            provider=provider,
            retryable=False,
        )


class RetiredProviderError(LLMProviderError):
    """Fail closed on historical Grok execution selections."""

    def __init__(self) -> None:
        super().__init__(
            "Grok has been retired. An authorized operator must explicitly select an active provider for a new run.",
            error_code=LLMErrorCode.PROVIDER_RETIRED,
            provider="grok",
        )


class UnsupportedModelError(LLMProviderError):
    """Raised when a model is absent, deprecated/disallowed, or incompatible with provider."""

    def __init__(
        self,
        provider: Optional[str],
        model: Optional[str],
        message: Optional[str] = None,
    ) -> None:
        super().__init__(
            message or f"Model '{model}' is not supported for provider '{provider}'.",
            error_code=LLMErrorCode.UNSUPPORTED_MODEL,
            provider=provider,
            model=model,
            retryable=False,
        )


class RateLimitError(LLMProviderError):
    """Raised when provider enforces RPM/TPM/RPD rate limits (HTTP 429)."""

    def __init__(
        self,
        provider: str,
        message: str = "Rate limit exceeded on LLM provider.",
        *,
        model: Optional[str] = None,
        http_status: Optional[int] = 429,
        secrets_to_scrub: Iterable[Optional[str]] = (),
    ) -> None:
        super().__init__(
            message,
            error_code=LLMErrorCode.RATE_LIMIT,
            provider=provider,
            model=model,
            retryable=True,
            http_status=http_status,
            secrets_to_scrub=secrets_to_scrub,
        )


class ProviderTimeoutError(LLMProviderError):
    """Raised when an LLM request exceeds its configured timeout."""

    def __init__(
        self,
        provider: str,
        message: str = "LLM provider request timed out.",
        *,
        model: Optional[str] = None,
        secrets_to_scrub: Iterable[Optional[str]] = (),
    ) -> None:
        super().__init__(
            message,
            error_code=LLMErrorCode.TIMEOUT,
            provider=provider,
            model=model,
            retryable=True,
            secrets_to_scrub=secrets_to_scrub,
        )


class ServiceUnavailableError(LLMProviderError):
    """Raised on transient upstream 5xx / network connection failures."""

    def __init__(
        self,
        provider: str,
        message: str = "LLM provider service temporarily unavailable.",
        *,
        model: Optional[str] = None,
        http_status: Optional[int] = 503,
        secrets_to_scrub: Iterable[Optional[str]] = (),
    ) -> None:
        super().__init__(
            message,
            error_code=LLMErrorCode.SERVICE_UNAVAILABLE,
            provider=provider,
            model=model,
            retryable=True,
            http_status=http_status,
            secrets_to_scrub=secrets_to_scrub,
        )


class InvalidRequestError(LLMProviderError):
    """Raised for malformed prompts, disallowed parameters, or 400/422 errors."""

    def __init__(
        self,
        provider: Optional[str],
        message: str,
        *,
        model: Optional[str] = None,
        http_status: Optional[int] = 400,
        secrets_to_scrub: Iterable[Optional[str]] = (),
    ) -> None:
        super().__init__(
            message,
            error_code=LLMErrorCode.INVALID_REQUEST,
            provider=provider,
            model=model,
            retryable=False,
            http_status=http_status,
            secrets_to_scrub=secrets_to_scrub,
        )


class StructuredOutputValidationError(LLMProviderError):
    """Raised when LLM output is empty, non-JSON, or fails Pydantic validation."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        model: Optional[str] = None,
        empty_response: bool = False,
        usage: Optional[LLMUsageMetadata] = None,
        diagnostic: Optional[StructuredOutputDiagnostic] = None,
        secrets_to_scrub: Iterable[Optional[str]] = (),
    ) -> None:
        self.diagnostic = diagnostic
        super().__init__(
            message,
            error_code=(
                LLMErrorCode.EMPTY_RESPONSE
                if empty_response
                else LLMErrorCode.STRUCTURED_OUTPUT_VALIDATION_ERROR
            ),
            provider=provider,
            model=model,
            retryable=False,
            usage=usage,
            secrets_to_scrub=secrets_to_scrub,
        )


class ProviderInitializationError(LLMProviderError):
    """Raised when an official SDK client fails initialization cleanly."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        model: Optional[str] = None,
        secrets_to_scrub: Iterable[Optional[str]] = (),
    ) -> None:
        super().__init__(
            message,
            error_code=LLMErrorCode.PROVIDER_INITIALIZATION_ERROR,
            provider=provider,
            model=model,
            retryable=False,
            secrets_to_scrub=secrets_to_scrub,
        )


class ProviderDisabledError(LLMProviderError):
    """Raised when a configured or requested LLM provider is disabled by policy."""

    def __init__(
        self,
        provider: str,
        message: Optional[str] = None,
        *,
        model: Optional[str] = None,
    ) -> None:
        super().__init__(
            message or f"LLM provider '{provider}' is disabled by configuration.",
            error_code=LLMErrorCode.PROVIDER_DISABLED,
            provider=provider,
            model=model,
            retryable=False,
        )


class CostLimitExceededError(LLMProviderError):
    """Raised before provider invocation when token, call, or budget caps are exceeded."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        model: Optional[str] = None,
    ) -> None:
        super().__init__(
            message,
            error_code=LLMErrorCode.COST_LIMIT_EXCEEDED,
            provider=provider,
            model=model,
            retryable=False,
        )
