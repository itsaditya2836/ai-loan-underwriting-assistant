"""GroqCloud chat completions using the existing OpenAI-compatible SDK."""

from __future__ import annotations

from typing import Any, Optional, Type

import httpx2
import openai
from pydantic import BaseModel

from app.llm.base import BaseLLMProvider, TModel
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
    StructuredOutputValidationError,
    UnsupportedModelError,
)
from app.llm.groq_errors import describe_groq_http_error
from app.llm.groq_schema import build_groq_strict_schema
from app.llm.schemas import (
    LLMGenerationRequest,
    LLMProviderHealth,
    LLMProviderName,
    LLMUsageMetadata,
    StructuredOutputDiagnostic,
)
from config.settings import GROQ_BASE_URL, GROQ_MODEL, GroqReasoningEffort

_COMPLETIONS_URL = GROQ_BASE_URL + "/chat/completions"
_FINISH_REASONS = {"stop", "length", "content_filter", "tool_calls", "function_call"}


def _field(value: Any, name: str) -> Any:
    return value.get(name) if isinstance(value, dict) else getattr(value, name, None)


def _known_finish_reason(reason: Any) -> str | None:
    return reason if isinstance(reason, str) and reason in _FINISH_REASONS else None


class GroqProvider(BaseLLMProvider):
    """Execute allowlisted, non-streaming completions without provider tools."""

    provider_name = LLMProviderName.GROQ.value

    def __init__(
        self,
        *,
        api_key: Optional[str],
        model_name: str,
        base_url: str = GROQ_BASE_URL,
        reasoning_effort: GroqReasoningEffort = "low",
        timeout_seconds: float = 30.0,
        client: Optional[Any] = None,
    ) -> None:
        super().__init__(model_name=model_name, timeout_seconds=timeout_seconds)
        self._api_key = (api_key or "").strip()
        if not self._api_key:
            raise MissingAPIKeyError(self.provider_name)
        if self._api_key.startswith(("xai-", "AIza", "AQ.")):
            raise InvalidAPIKeyError(
                self.provider_name, "A Groq credential is required."
            )
        self._validate_model(model_name)
        if base_url.strip() not in {GROQ_BASE_URL, GROQ_BASE_URL + "/"}:
            raise InvalidRequestError(
                self.provider_name, "Unsupported Groq HTTPS endpoint."
            )
        if reasoning_effort not in {"low", "medium", "high"}:
            raise InvalidRequestError(
                self.provider_name, "Unsupported Groq reasoning effort."
            )
        self._reasoning_effort = reasoning_effort
        self._client = client if client is not None else self._build_client()

    def _validate_model(self, model: str) -> None:
        if model != GROQ_MODEL:
            raise UnsupportedModelError(
                self.provider_name, None, "Unsupported Groq model."
            )

    @staticmethod
    def _require_approved_request(request: httpx2.Request) -> None:
        if request.method != "POST" or str(request.url) != _COMPLETIONS_URL:
            raise httpx2.RequestError("Groq request destination blocked.")

    def _build_client(self) -> openai.OpenAI:
        transport = httpx2.Client(
            trust_env=False,
            follow_redirects=False,
            event_hooks={"request": [self._require_approved_request]},
        )
        try:
            return openai.OpenAI(
                api_key=self._api_key,
                base_url=GROQ_BASE_URL,
                organization="",
                project="",
                admin_api_key="",
                webhook_secret="",
                timeout=self.timeout_seconds,
                max_retries=0,
                http_client=transport,
            )
        except Exception:
            transport.close()
            raise ProviderInitializationError(
                self.provider_name,
                "Failed to initialize Groq client.",
                model=self.model_name,
            ) from None

    def _map_exception(
        self, exc: Exception, model: str, schema: type[BaseModel] | None
    ) -> LLMProviderError:
        if isinstance(exc, LLMProviderError):
            return exc
        provider = self.provider_name
        if isinstance(exc, (openai.APITimeoutError, TimeoutError)):
            return ProviderTimeoutError(provider, model=model)
        if isinstance(exc, openai.APIConnectionError):
            return ServiceUnavailableError(provider, model=model)
        if isinstance(exc, openai.APIStatusError):
            return self._map_http_error(exc, model, schema)
        return LLMProviderError(
            "Groq completion failed.",
            error_code=LLMErrorCode.SERVICE_UNAVAILABLE,
            provider=provider,
            model=model,
        )

    def _map_http_error(
        self, exc: openai.APIStatusError, model: str, schema: type[BaseModel] | None
    ) -> LLMProviderError:
        status = exc.status_code
        provider = self.provider_name
        if status in (401, 403):
            error = InvalidAPIKeyError(provider, model=model, http_status=status)
        elif status == 429:
            error = RateLimitError(provider, model=model, http_status=status)
        elif status >= 500:
            error = ServiceUnavailableError(provider, model=model, http_status=status)
        else:
            error = InvalidRequestError(
                provider, "Groq rejected the request.", model=model, http_status=status
            )

        # The SDK flattens the error object. Read the original envelope for top-level usage.
        try:
            decoded = exc.response.json()
        except (ValueError, httpx2.ResponseNotRead):
            decoded = None
        payload = decoded if isinstance(decoded, dict) else {}
        raw_error = payload.get("error", exc.body)
        error.provider_error_diagnostic = describe_groq_http_error(
            status, raw_error, schema
        )
        if (
            error.provider_error_diagnostic.category
            == "provider_structured_generation_failure"
        ):
            # json_validate_failed depends on the sampled output, not on the
            # request, so one retry of the same request usually succeeds.
            error.retryable = True
        usage = payload.get("usage")
        usage_envelope = {
            "usage": usage if isinstance(usage, dict) else _field(raw_error, "usage"),
            "model": payload.get("model", _field(raw_error, "model")),
        }
        error.usage = self._extract_usage(
            usage_envelope,
            model,
            _known_finish_reason(
                payload.get("finish_reason", _field(raw_error, "finish_reason"))
            ),
        )
        return error

    @staticmethod
    def _extract_usage(
        response: Any, model: str, finish_reason: str | None
    ) -> LLMUsageMetadata:
        usage = _field(response, "usage")
        details = _field(usage, "completion_tokens_details")

        def count(obj: Any, name: str) -> int | None:
            tokens = _field(obj, name)
            # Counts must fit the SQLite ledger's signed integer columns.
            return tokens if type(tokens) is int and 0 <= tokens < 2**63 else None

        return LLMUsageMetadata(
            input_tokens=count(usage, "prompt_tokens"),
            output_tokens=count(usage, "completion_tokens"),
            thinking_tokens=count(details, "reasoning_tokens"),
            total_tokens=count(usage, "total_tokens"),
            returned_model=model if _field(response, "model") == model else None,
            finish_reason=finish_reason,
            output_truncated=finish_reason == "length",
        )

    def _invoke(
        self,
        request: LLMGenerationRequest,
        model: str,
        timeout: float,
        schema: type[BaseModel] | None = None,
    ) -> tuple[str, LLMUsageMetadata]:
        self._validate_model(model)
        messages = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        messages.append({"role": "user", "content": request.prompt})
        options: dict[str, Any] = {}
        if schema is not None:
            options["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "strict": True,
                    "schema": build_groq_strict_schema(schema),
                },
            }
        if request.max_tokens is not None:
            options["max_completion_tokens"] = request.max_tokens

        error = None
        try:
            response = self._client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=request.temperature,
                reasoning_effort=self._reasoning_effort,
                extra_body={"include_reasoning": False},
                stream=False,
                timeout=timeout,
                **options,
            )
        except Exception as exc:
            error = self._map_exception(exc, model, schema)
        if error is not None:
            # Raising outside the handler leaves the SDK exception and its body out of the chain.
            raise error

        choices = getattr(response, "choices", None) or []
        choice = choices[0] if choices else None
        finish = _known_finish_reason(getattr(choice, "finish_reason", None))
        usage = self._extract_usage(response, model, finish)
        message = getattr(choice, "message", None)
        content = getattr(message, "content", None)
        if usage.output_truncated:
            self._reject_completion(
                model, usage, "output_truncated", "Groq truncated the completion."
            )
        if usage.returned_model is None:
            self._reject_completion(
                model, usage, "model_attribution", "Groq returned an unexpected model."
            )
        if finish == "content_filter" or getattr(message, "refusal", None):
            self._reject_completion(
                model, usage, "provider_refusal", "Groq refused the completion."
            )
        if not isinstance(content, str) or not content.strip():
            self._reject_completion(
                model, usage, "empty_response", "Groq returned no completion content."
            )
        if finish != "stop":
            self._reject_completion(
                model,
                usage,
                "unexpected_finish_reason",
                "Groq did not complete normally.",
            )

        return content, usage

    def _reject_completion(
        self, model: str, usage: LLMUsageMetadata, stage: Any, message: str
    ) -> None:
        raise StructuredOutputValidationError(
            self.provider_name,
            message,
            model=model,
            usage=usage,
            empty_response=stage == "empty_response",
            diagnostic=StructuredOutputDiagnostic(stage=stage, error_count=1),
        )

    def _invoke_text(
        self, request: LLMGenerationRequest, model: str, timeout: float
    ) -> tuple[str, LLMUsageMetadata]:
        return self._invoke(request, model, timeout)

    def _invoke_structured(
        self,
        request: LLMGenerationRequest,
        schema: Type[TModel],
        model: str,
        timeout: float,
    ) -> tuple[str, LLMUsageMetadata]:
        return self._invoke(request, model, timeout, schema)

    def health_check(self, verify_connectivity: bool = False) -> LLMProviderHealth:
        return LLMProviderHealth(
            provider=self.provider_name,
            configured=True,
            client_initialized=True,
            model=self.model_name,
            status="CONFIGURED",
            details="Groq client is configured. Connectivity requires a separately authorized request.",
        )
