"""Official Google Gemini API adapter using the google-genai SDK."""

from __future__ import annotations

import re
from typing import Any, Optional, Type, TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

from app.llm.base import BaseLLMProvider
from app.llm.exceptions import (
    InvalidAPIKeyError,
    InvalidRequestError,
    LLMErrorCode,
    LLMProviderError,
    MissingAPIKeyError,
    ProviderInitializationError,
    ProviderTimeoutError,
    RateLimitError,
    ServiceUnavailableError,
)
from app.llm.schemas import (
    LLMGenerationRequest,
    LLMProviderHealth,
    LLMProviderName,
    LLMUsageMetadata,
)
from app.utils.helpers import get_logger

logger = get_logger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)


class GeminiProvider(BaseLLMProvider):
    """Gemini adapter powered by the official unified google-genai SDK."""

    provider_name = LLMProviderName.GEMINI.value

    def __init__(
        self,
        *,
        api_key: Optional[str],
        model_name: str,
        timeout_seconds: float = 30.0,
        client: Optional[Any] = None,
    ) -> None:
        super().__init__(model_name=model_name, timeout_seconds=timeout_seconds)
        self._api_key = (api_key or "").strip()
        if not self._api_key and client is None:
            raise MissingAPIKeyError(self.provider_name)
        self._client = (
            client if client is not None else self._build_client(timeout_seconds)
        )

    def _build_client(self, timeout_seconds: float) -> Any:
        try:
            timeout_ms = max(1, int(round(timeout_seconds * 1000)))
            return genai.Client(
                api_key=self._api_key,
                http_options=types.HttpOptions(
                    timeout=timeout_ms, retry_options=types.HttpRetryOptions(attempts=1)
                ),
            )
        except Exception:
            raise ProviderInitializationError(
                self.provider_name,
                "Failed to initialize Gemini client",
                model=self.model_name,
                secrets_to_scrub=(self._api_key,),
            ) from None

    def _get_client(self, timeout_seconds: float) -> Any:
        if self._client is not None:
            return self._client
        return self._build_client(timeout_seconds)

    @staticmethod
    def _extract_usage(response: Any) -> LLMUsageMetadata:
        usage = getattr(response, "usage_metadata", None)

        def token_count(name: str) -> Optional[int]:
            count = getattr(usage, name, None)
            return count if type(count) is int and count >= 0 else None

        output_tokens = token_count("candidates_token_count")
        thinking_tokens = token_count("thoughts_token_count")
        if output_tokens is not None:
            output_tokens += thinking_tokens or 0
        candidates = getattr(response, "candidates", None)
        reason = getattr(candidates[0], "finish_reason", None) if candidates else None
        finish_reason = str(getattr(reason, "value", reason))
        if finish_reason not in {reason.value for reason in types.FinishReason}:
            finish_reason = None
        returned_model = getattr(response, "model_version", None)
        if not isinstance(returned_model, str) or not re.fullmatch(
            r"(?:models/)?gemini-[A-Za-z0-9.-]{1,100}", returned_model
        ):
            returned_model = None
        return LLMUsageMetadata(
            input_tokens=token_count("prompt_token_count"),
            output_tokens=output_tokens,
            total_tokens=token_count("total_token_count"),
            thinking_tokens=thinking_tokens,
            returned_model=returned_model,
            finish_reason=finish_reason,
            output_truncated=finish_reason == "MAX_TOKENS",
        )

    def _map_exception(self, exc: Exception, model: str) -> LLMProviderError:
        if isinstance(exc, LLMProviderError):
            return exc

        secrets = (self._api_key,)
        if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
            return ProviderTimeoutError(
                self.provider_name,
                f"Gemini request timed out after {self.timeout_seconds}s.",
                model=model,
                secrets_to_scrub=secrets,
            )

        if isinstance(exc, genai_errors.APIError):
            code = getattr(exc, "code", None)
            if code in (401, 403):
                return InvalidAPIKeyError(
                    self.provider_name,
                    f"Gemini authentication failed (HTTP {code})",
                    model=model,
                    http_status=code,
                    secrets_to_scrub=secrets,
                )
            if code == 429:
                return RateLimitError(
                    self.provider_name,
                    "Gemini rate limit exceeded (HTTP 429)",
                    model=model,
                    http_status=429,
                    secrets_to_scrub=secrets,
                )
            if code in (408, 504):
                return ProviderTimeoutError(
                    self.provider_name,
                    f"Gemini upstream timeout (HTTP {code})",
                    model=model,
                    secrets_to_scrub=secrets,
                )
            if code is not None and code >= 500:
                return ServiceUnavailableError(
                    self.provider_name,
                    f"Gemini service unavailable (HTTP {code})",
                    model=model,
                    http_status=code,
                    secrets_to_scrub=secrets,
                )
            return InvalidRequestError(
                self.provider_name,
                f"Gemini request rejected (HTTP {code})",
                model=model,
                http_status=code,
                secrets_to_scrub=secrets,
            )

        return LLMProviderError(
            f"Gemini invocation error ({type(exc).__name__})",
            error_code=LLMErrorCode.SERVICE_UNAVAILABLE,
            provider=self.provider_name,
            model=model,
            retryable=False,
            secrets_to_scrub=secrets,
        )

    def _invoke_text(
        self, request: LLMGenerationRequest, model: str, timeout: float
    ) -> tuple[str, LLMUsageMetadata]:
        config_kwargs: dict[str, Any] = {"temperature": request.temperature}
        if request.max_tokens is not None:
            config_kwargs["max_output_tokens"] = request.max_tokens
        if request.system_prompt:
            config_kwargs["system_instruction"] = request.system_prompt
        if request.timeout_seconds is not None:
            config_kwargs["http_options"] = types.HttpOptions(
                timeout=max(1, int(round(timeout * 1000))),
                retry_options=types.HttpRetryOptions(attempts=1),
            )

        try:
            response = self._get_client(timeout).models.generate_content(
                model=model,
                contents=request.prompt,
                config=types.GenerateContentConfig(**config_kwargs),
            )
        except Exception as exc:
            raise self._map_exception(exc, model) from None

        text = getattr(response, "text", None) or ""
        return text, self._extract_usage(response)

    def _invoke_structured(
        self,
        request: LLMGenerationRequest,
        schema: Type[TModel],
        model: str,
        timeout: float,
    ) -> tuple[str, LLMUsageMetadata]:
        config_kwargs: dict[str, Any] = {
            "temperature": request.temperature,
            "response_mime_type": "application/json",
            "response_schema": schema,
        }
        if request.max_tokens is not None:
            config_kwargs["max_output_tokens"] = request.max_tokens
        if request.system_prompt:
            config_kwargs["system_instruction"] = request.system_prompt
        if request.timeout_seconds is not None:
            config_kwargs["http_options"] = types.HttpOptions(
                timeout=max(1, int(round(timeout * 1000))),
                retry_options=types.HttpRetryOptions(attempts=1),
            )

        try:
            response = self._get_client(timeout).models.generate_content(
                model=model,
                contents=request.prompt,
                config=types.GenerateContentConfig(**config_kwargs),
            )
        except Exception as exc:
            raise self._map_exception(exc, model) from None

        text = getattr(response, "text", None) or ""
        return text, self._extract_usage(response)

    def health_check(self, verify_connectivity: bool = False) -> LLMProviderHealth:
        configured = bool(self._api_key)
        initialized = self._client is not None
        verified = False
        details = f"Gemini adapter initialized for model '{self.model_name}'."
        status = "CONFIGURED" if (configured and initialized) else "DISABLED"

        if verify_connectivity and initialized:
            try:
                list(self._client.models.list(config={"page_size": 1}))
                verified = True
                details = f"Gemini connectivity verified for model '{self.model_name}'."
            except Exception as exc:
                mapped = self._map_exception(exc, self.model_name)
                status = "UNAVAILABLE"
                details = f"Gemini connectivity check failed ({mapped.error_code.value}): {mapped.safe_message}"

        return LLMProviderHealth(
            provider=self.provider_name,
            configured=configured,
            client_initialized=initialized,
            connectivity_verified=verified,
            model=self.model_name,
            status=status,
            details=details,
        )
