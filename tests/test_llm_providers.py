"""Unit, security, and optional live smoke tests for Phase 2A Dual LLM Foundation."""

from __future__ import annotations

import json
import logging
import os
import re
from threading import Lock
from types import SimpleNamespace
from typing import Literal
from unittest.mock import MagicMock

import httpx2 as httpx
import openai
import pytest
from google.genai import errors as genai_errors
from pydantic import BaseModel, Field

from app.integrations.registry import get_integration_statuses
from app.llm import (
    GeminiProvider,
    GroqProvider,
    LLMErrorCode,
    LLMGenerationRequest,
    LLMTelemetryRecorder,
    MissingAPIKeyError,
    ModelRegistry,
    ProviderManager,
    StructuredOutputValidationError,
    UnsupportedModelError,
    UnsupportedProviderError,
)
from config.settings import GROQ_MODEL, Settings, get_settings


@pytest.fixture(autouse=True)
def _isolate_budget_db(tmp_path, monkeypatch):
    """Isolate per-test SQLite LLM budget DB so reservations never leak across tests."""
    db_url = f"sqlite:///{tmp_path / 'llm_budget_test.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    try:
        yield
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


class SyntheticCheckSchema(BaseModel):
    """Non-domain synthetic Pydantic schema used exclusively to verify structured output."""

    status: str = Field(..., min_length=1)
    confidence_band: str
    flags_count: int = Field(..., ge=0)


# ---------------------------------------------------------------------------
# Mock Helpers
# ---------------------------------------------------------------------------


def _make_gemini_response(
    text: str,
    *,
    in_tok: int | None = 12,
    out_tok: int | None = 8,
    total_tok: int | None = 20,
) -> SimpleNamespace:
    usage = (
        None
        if (in_tok is None and out_tok is None and total_tok is None)
        else SimpleNamespace(
            prompt_token_count=in_tok,
            candidates_token_count=out_tok,
            total_token_count=total_tok,
        )
    )
    return SimpleNamespace(text=text, usage_metadata=usage)


def _make_groq_response(
    text: str,
    *,
    in_tok: int | None = 15,
    out_tok: int | None = 9,
    total_tok: int | None = 24,
) -> SimpleNamespace:
    usage = (
        None
        if (in_tok is None and out_tok is None and total_tok is None)
        else SimpleNamespace(
            prompt_tokens=in_tok,
            completion_tokens=out_tok,
            total_tokens=total_tok,
        )
    )
    msg = SimpleNamespace(content=text)
    return SimpleNamespace(
        model="openai/gpt-oss-20b",
        choices=[SimpleNamespace(message=msg, finish_reason="stop")],
        usage=usage,
    )


def _fake_httpx_response(status_code: int) -> httpx.Response:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return httpx.Response(
        status_code=status_code, request=req, json={"error": {"message": "err"}}
    )


# ---------------------------------------------------------------------------
# Provider Adapter Tests: Gemini & Groq
# ---------------------------------------------------------------------------


def test_adapters_missing_api_key_rejected() -> None:
    with pytest.raises(MissingAPIKeyError) as g_exc:
        GeminiProvider(api_key="", model_name="gemini-4-hydrogen")
    assert g_exc.value.error_code == LLMErrorCode.MISSING_API_KEY

    with pytest.raises(MissingAPIKeyError) as x_exc:
        GroqProvider(api_key=None, model_name="openai/gpt-oss-20b")
    assert x_exc.value.error_code == LLMErrorCode.MISSING_API_KEY


def test_gemini_adapter_init_text_structured_and_usage() -> None:
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = _make_gemini_response(
        "Synthetic ok"
    )
    adapter = GeminiProvider(
        api_key="AIzaFakeKeyValue1234567890",
        model_name="gemini-4-hydrogen",
        client=fake_client,
    )
    resp = adapter.generate_text(LLMGenerationRequest(prompt="Say ok"))
    assert resp.success is True
    assert resp.provider == "gemini"
    assert resp.model == "gemini-4-hydrogen"
    assert resp.content == "Synthetic ok"
    assert resp.input_tokens == 12
    assert resp.output_tokens == 8
    assert resp.total_tokens == 20

    # Structured output with omitted usage stays nullable (not fabricated)
    fake_client.models.generate_content.return_value = _make_gemini_response(
        '{"status":"READY","confidence_band":"HIGH","flags_count":0}',
        in_tok=None,
        out_tok=None,
        total_tok=None,
    )
    s_resp = adapter.generate_structured(
        LLMGenerationRequest(prompt="Return JSON"),
        schema=SyntheticCheckSchema,
    )
    assert isinstance(s_resp.structured_output, SyntheticCheckSchema)
    assert s_resp.structured_output.status == "READY"
    assert s_resp.input_tokens is None
    assert s_resp.total_tokens is None


def test_groq_adapter_init_text_structured_and_schema_normalization() -> None:
    fake_client = MagicMock()
    fake_client.chat.completions.create.return_value = _make_groq_response("Groq ok")
    adapter = GroqProvider(
        api_key="gsk_FakeKeyValue1234567890",
        model_name="openai/gpt-oss-20b",
        client=fake_client,
    )
    resp = adapter.generate_text(LLMGenerationRequest(prompt="Say ok"))
    assert resp.success is True
    assert resp.provider == "groq"
    assert resp.model == "openai/gpt-oss-20b"
    assert resp.content == "Groq ok"
    assert resp.total_tokens == 24

    fake_client.chat.completions.create.return_value = _make_groq_response(
        '{"status":"VERIFIED","confidence_band":"MEDIUM","flags_count":1}'
    )
    s_resp = adapter.generate_structured(
        LLMGenerationRequest(prompt="Return JSON"),
        schema=SyntheticCheckSchema,
    )
    assert isinstance(s_resp.structured_output, SyntheticCheckSchema)
    assert s_resp.structured_output.flags_count == 1
    sent_schema = fake_client.chat.completions.create.call_args.kwargs[
        "response_format"
    ]["json_schema"]["schema"]
    assert sent_schema["additionalProperties"] is False


def test_adapters_empty_and_malformed_structured_responses() -> None:
    g_client = MagicMock()
    g_client.models.generate_content.return_value = _make_gemini_response("")
    gemini = GeminiProvider(
        api_key="AIzaFakeKey1234567890", model_name="gemini-3.8-flash", client=g_client
    )
    with pytest.raises(StructuredOutputValidationError) as empty_exc:
        gemini.generate_text(LLMGenerationRequest(prompt="Hi"))
    assert empty_exc.value.error_code == LLMErrorCode.EMPTY_RESPONSE

    g_client.models.generate_content.return_value = _make_gemini_response("not-json")
    with pytest.raises(StructuredOutputValidationError) as bad_json_exc:
        gemini.generate_structured(
            LLMGenerationRequest(prompt="JSON"), schema=SyntheticCheckSchema
        )
    assert (
        bad_json_exc.value.error_code == LLMErrorCode.STRUCTURED_OUTPUT_VALIDATION_ERROR
    )

    x_client = MagicMock()
    x_client.chat.completions.create.return_value = _make_groq_response(
        '{"status":"OK"}'
    )
    groq = GroqProvider(
        api_key="gsk_FakeKey1234567890",
        model_name="openai/gpt-oss-20b",
        client=x_client,
    )
    with pytest.raises(StructuredOutputValidationError):
        groq.generate_structured(
            LLMGenerationRequest(prompt="JSON"), schema=SyntheticCheckSchema
        )


@pytest.mark.parametrize(
    "status_code,expected_code",
    [
        (401, LLMErrorCode.INVALID_API_KEY),
        (429, LLMErrorCode.RATE_LIMIT),
        (503, LLMErrorCode.SERVICE_UNAVAILABLE),
    ],
)
def test_gemini_error_mapping(status_code: int, expected_code: LLMErrorCode) -> None:
    secret = "AIzaSecretLeakCheck987654321"
    g_client = MagicMock()
    g_client.models.generate_content.side_effect = genai_errors.APIError(
        code=status_code,
        response_json={"error": {"message": f"Failed using key {secret}"}},
    )
    gemini = GeminiProvider(
        api_key=secret, model_name="gemini-4-hydrogen", client=g_client
    )
    with pytest.raises(Exception) as exc_info:
        gemini.generate_text(LLMGenerationRequest(prompt="Hello"))
    assert exc_info.value.error_code == expected_code
    assert secret not in exc_info.value.safe_message


def test_gemini_timeout_mapping() -> None:
    g_client = MagicMock()
    g_client.models.generate_content.side_effect = TimeoutError("socket timed out")
    gemini = GeminiProvider(
        api_key="AIzaFakeKey1234567890", model_name="gemini-4-hydrogen", client=g_client
    )
    with pytest.raises(Exception) as exc_info:
        gemini.generate_text(LLMGenerationRequest(prompt="Hello"))
    assert exc_info.value.error_code == LLMErrorCode.TIMEOUT


def test_groq_error_mapping() -> None:
    secret = "gsk_SecretLeakCheck987654321"
    x_client = MagicMock()
    groq = GroqProvider(
        api_key=secret, model_name="openai/gpt-oss-20b", client=x_client
    )

    x_client.chat.completions.create.side_effect = openai.AuthenticationError(
        f"Invalid key {secret}", response=_fake_httpx_response(401), body=None
    )
    with pytest.raises(Exception) as auth_exc:
        groq.generate_text(LLMGenerationRequest(prompt="Hi"))
    assert auth_exc.value.error_code == LLMErrorCode.INVALID_API_KEY
    assert secret not in auth_exc.value.safe_message

    x_client.chat.completions.create.side_effect = openai.RateLimitError(
        "rate limit", response=_fake_httpx_response(429), body=None
    )
    with pytest.raises(Exception) as rl_exc:
        groq.generate_text(LLMGenerationRequest(prompt="Hi"))
    assert rl_exc.value.error_code == LLMErrorCode.RATE_LIMIT

    x_client.chat.completions.create.side_effect = openai.APITimeoutError(
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    )
    with pytest.raises(Exception) as to_exc:
        groq.generate_text(LLMGenerationRequest(prompt="Hi"))
    assert to_exc.value.error_code == LLMErrorCode.TIMEOUT

    x_client.chat.completions.create.side_effect = openai.InternalServerError(
        "upstream down", response=_fake_httpx_response(503), body=None
    )
    with pytest.raises(Exception) as srv_exc:
        groq.generate_text(LLMGenerationRequest(prompt="Hi"))
    assert srv_exc.value.error_code == LLMErrorCode.SERVICE_UNAVAILABLE


# ---------------------------------------------------------------------------
# ProviderManager: Selection, Override, Retries, Fallback, Telemetry
# ---------------------------------------------------------------------------


def _build_mock_manager(
    *,
    default_provider: str | None = "gemini",
    gemini_model: str | None = "gemini-3.1-flash-lite",
    groq_enabled: bool = True,
    groq_model: str | None = "openai/gpt-oss-20b",
    fallback_enabled: bool = False,
    fallback_provider: str | None = None,
    fallback_model: str | None = None,
    max_retries: int = 1,
    max_input_tokens: int = 4000,
    max_output_tokens: int = 1000,
    max_calls_per_case: int = 10,
    max_estimated_cost_per_case: float | None = None,
    fallback_on_rate_limit: bool = True,
    registry: ModelRegistry | None = None,
    gemini_client: MagicMock | None = None,
    groq_client: MagicMock | None = None,
) -> tuple[ProviderManager, list[float]]:
    sleeps: list[float] = []
    settings = Settings(
        _env_file=None,
        default_llm_provider=default_provider,
        gemini_enabled=True,
        gemini_api_key="AIzaTestKey123456789",
        gemini_model=gemini_model,
        groq_enabled=groq_enabled,
        groq_api_key="gsk_TestKey123456789",
        groq_model=groq_model,
        llm_fallback_enabled=fallback_enabled,
        llm_fallback_provider=fallback_provider,
        llm_fallback_model=fallback_model,
        llm_max_retries=max_retries,
        llm_retry_base_delay_seconds=0.1,
        llm_max_input_tokens=max_input_tokens,
        llm_max_output_tokens=max_output_tokens,
        llm_max_calls_per_case=max_calls_per_case,
        llm_max_estimated_cost_per_case=max_estimated_cost_per_case,
        llm_fallback_on_rate_limit=fallback_on_rate_limit,
    )
    factories = {}
    if gemini_client is not None:
        factories["gemini"] = lambda _p, m, t: GeminiProvider(
            api_key=settings.gemini_api_key,
            model_name=m,
            timeout_seconds=t,
            client=gemini_client,
        )
    if groq_client is not None:
        factories["groq"] = lambda _p, m, t: GroqProvider(
            api_key=settings.groq_api_key,
            model_name=m,
            timeout_seconds=t,
            client=groq_client,
        )
    mgr = ProviderManager(
        settings=settings,
        registry=registry,
        telemetry=LLMTelemetryRecorder(),
        adapter_factories=factories or None,
        sleep_fn=sleeps.append,
    )
    return mgr, sleeps


def test_provider_manager_precedence_and_validation() -> None:
    g_client = MagicMock()
    g_client.models.generate_content.return_value = _make_gemini_response("From Gemini")
    x_client = MagicMock()
    x_client.chat.completions.create.return_value = _make_groq_response("From Groq")

    mgr, _ = _build_mock_manager(gemini_client=g_client, groq_client=x_client)
    resp_default = mgr.generate_text("hello")
    assert resp_default.success is True
    assert resp_default.provider == "gemini"
    assert resp_default.model == "gemini-3.1-flash-lite"
    assert resp_default.content == "From Gemini"

    # Explicit per-run override beats settings default when provider is enabled
    resp_override = mgr.generate_text(
        "hello",
        provider_override="groq",
        model_override="openai/gpt-oss-20b",
        application_id="APP0001",
    )
    assert resp_override.success is True
    assert resp_override.provider == "groq"
    assert resp_override.model == "openai/gpt-oss-20b"
    assert resp_override.content == "From Groq"
    assert len(mgr.telemetry.list_records()) == 2

    # Missing provider config fails explicitly without silent default
    unconfigured = Settings(_env_file=None, default_llm_provider=None)
    unconfigured_mgr = ProviderManager(settings=unconfigured)
    with pytest.raises(UnsupportedProviderError):
        unconfigured_mgr.resolve_provider_and_model()
    fail_resp = unconfigured_mgr.generate_text("hello")
    assert fail_resp.success is False
    assert fail_resp.error_code == LLMErrorCode.UNSUPPORTED_PROVIDER.value

    # Invalid provider & cross-provider model mismatch
    with pytest.raises(UnsupportedProviderError):
        mgr.resolve_provider_and_model(provider_override="anthropic")
    with pytest.raises(UnsupportedModelError):
        ModelRegistry().validate_model("gemini", "openai/gpt-oss-20b")


def test_fallback_disabled_vs_enabled_and_fallback_failure() -> None:
    g_client = MagicMock()
    g_client.models.generate_content.side_effect = genai_errors.APIError(
        code=429, response_json={"error": {"message": "Quota exceeded"}}
    )
    x_client = MagicMock()
    x_client.chat.completions.create.return_value = _make_groq_response("Groq rescued")

    # 1. Fallback disabled -> retries bounded, returns clean error, does NOT call Groq
    mgr_no_fb, sleeps = _build_mock_manager(
        fallback_enabled=False,
        max_retries=2,
        gemini_client=g_client,
        groq_client=x_client,
    )
    res_no_fb = mgr_no_fb.generate_text("test retry")
    assert res_no_fb.success is False
    assert res_no_fb.provider == "gemini"
    assert res_no_fb.fallback_used is False
    assert res_no_fb.error_code == LLMErrorCode.RATE_LIMIT.value
    assert len(sleeps) == 2
    assert g_client.models.generate_content.call_count == 3
    assert x_client.chat.completions.create.call_count == 0

    # 2. Quota isolation stays available when rate-limit fallback is switched off
    g_client.models.generate_content.reset_mock()
    mgr_iso, _ = _build_mock_manager(
        fallback_enabled=True,
        fallback_provider="groq",
        fallback_model="openai/gpt-oss-20b",
        max_retries=1,
        fallback_on_rate_limit=False,
        gemini_client=g_client,
        groq_client=x_client,
    )
    quota_result = mgr_iso.generate_text("test quota isolation")
    assert quota_result.error_code == LLMErrorCode.RATE_LIMIT.value
    assert quota_result.fallback_used is False
    x_client.chat.completions.create.assert_not_called()

    # 3. By default an exhausted Gemini quota falls back to Groq
    mgr_fb, _ = _build_mock_manager(
        fallback_enabled=True,
        fallback_provider="groq",
        fallback_model="openai/gpt-oss-20b",
        max_retries=1,
        gemini_client=g_client,
        groq_client=x_client,
    )
    quota_fb = mgr_fb.generate_text("test quota fallback")
    assert quota_fb.success is True and quota_fb.provider == "groq"
    assert "RATE_LIMIT" in (quota_fb.fallback_reason or "")
    x_client.chat.completions.create.reset_mock()
    g_client.models.generate_content.side_effect = genai_errors.APIError(
        code=503, response_json={"error": {"message": "Temporary outage"}}
    )
    res_fb = mgr_fb.generate_text("test fallback", application_id="APP0002")
    assert res_fb.success is True
    assert res_fb.provider == "groq"
    assert res_fb.model == "openai/gpt-oss-20b"
    assert res_fb.fallback_used is True
    assert "SERVICE_UNAVAILABLE" in (res_fb.fallback_reason or "")
    rec = mgr_fb.telemetry.list_records()[-1]
    assert rec.provider == "groq"
    assert rec.fallback_used is True

    # 3. Fallback provider also fails -> reports cleanly
    x_client.chat.completions.create.side_effect = openai.InternalServerError(
        "groq down", response=_fake_httpx_response(503), body=None
    )
    res_both_fail = mgr_fb.generate_text("test double fail")
    assert res_both_fail.success is False
    assert res_both_fail.fallback_used is True
    assert res_both_fail.error_code == LLMErrorCode.SERVICE_UNAVAILABLE.value


def test_non_retryable_errors_never_trigger_fallback() -> None:
    g_client = MagicMock()
    g_client.models.generate_content.side_effect = genai_errors.APIError(
        code=401, response_json={"error": {"message": "Bad key"}}
    )
    x_client = MagicMock()
    mgr, sleeps = _build_mock_manager(
        fallback_enabled=True,
        fallback_provider="groq",
        fallback_model="openai/gpt-oss-20b",
        max_retries=2,
        gemini_client=g_client,
        groq_client=x_client,
    )
    res = mgr.generate_text("test no fallback on auth error")
    assert res.success is False
    assert res.error_code == LLMErrorCode.INVALID_API_KEY.value
    assert res.fallback_used is False
    assert sleeps == []
    assert x_client.chat.completions.create.call_count == 0

    # Structured output validation failure must also fail closed without retries or fallback
    g_client.models.generate_content.side_effect = None
    g_client.models.generate_content.return_value = _make_gemini_response(
        '{"status": "PARTIAL"}'
    )
    res_schema = mgr.generate_structured(
        "test no fallback on schema error", SyntheticCheckSchema
    )
    assert res_schema.success is False
    assert (
        res_schema.error_code == LLMErrorCode.STRUCTURED_OUTPUT_VALIDATION_ERROR.value
    )
    assert res_schema.provider == "gemini"
    assert res_schema.fallback_used is False
    assert sleeps == []
    assert x_client.chat.completions.create.call_count == 0


# ---------------------------------------------------------------------------
# Lightweight Model Allowlist & Cost Protection Tests
# ---------------------------------------------------------------------------


def test_lightweight_allowlist_blocks_large_or_reasoning_models() -> None:
    registry = ModelRegistry()
    spec = registry.get_model_spec("gemini-3.1-flash-lite")
    assert spec is not None
    assert spec.free_tier_eligible is True
    assert spec.verification_status == "doc_verified"
    assert spec.account_availability_verified is False

    # Disallowed large/reasoning/unapproved models rejected without silent substitution
    for disallowed_gemini in (
        "gemini-4-carbon",
        "gemini-4-neon",
        "gemini-3.1-pro-preview",
        "gemini-2.5-pro",
        "gemini-custom-large",
    ):
        with pytest.raises(UnsupportedModelError):
            registry.validate_model("gemini", disallowed_gemini)

    for disallowed_groq in (
        "openai/gpt-oss-120b",
        "openai/gpt-oss-safeguard-20b",
        "groq/compound",
        "grok-4.20-0309-non-reasoning",
    ):
        with pytest.raises(UnsupportedModelError):
            registry.validate_model("groq", disallowed_groq)

    # No silent escalation inside ProviderManager
    g_client = MagicMock()
    mgr, _ = _build_mock_manager(gemini_client=g_client)
    res = mgr.generate_text("hello", model_override="gemini-4-carbon")
    assert res.success is False
    assert res.error_code == LLMErrorCode.UNSUPPORTED_MODEL.value
    assert g_client.models.generate_content.call_count == 0


def test_groq_disabled_by_default_and_fallback_cannot_bypass() -> None:
    defaults = Settings(_env_file=None)
    assert defaults.gemini_model == "gemini-3.1-flash-lite"
    assert defaults.groq_enabled is False
    assert defaults.llm_fallback_enabled is False
    assert defaults.llm_max_retries == 1

    g_client = MagicMock()
    g_client.models.generate_content.side_effect = genai_errors.APIError(
        code=503, response_json={"error": {"message": "Temporary outage"}}
    )
    x_client = MagicMock()
    x_client.chat.completions.create.return_value = _make_groq_response(
        "Should never run"
    )

    # Groq disabled -> direct override blocked & fallback cannot bypass
    mgr, _ = _build_mock_manager(
        groq_enabled=False,
        fallback_enabled=True,
        fallback_provider="groq",
        fallback_model="openai/gpt-oss-20b",
        max_retries=1,
        gemini_client=g_client,
        groq_client=x_client,
    )
    direct_groq = mgr.generate_text("hello", provider_override="groq")
    assert direct_groq.success is False
    assert direct_groq.error_code == LLMErrorCode.PROVIDER_DISABLED.value
    assert x_client.chat.completions.create.call_count == 0

    fb_blocked = mgr.generate_text("trigger transient fail")
    assert fb_blocked.success is False
    assert fb_blocked.error_code == LLMErrorCode.SERVICE_UNAVAILABLE.value
    assert fb_blocked.fallback_used is False
    assert x_client.chat.completions.create.call_count == 0

    # Groq can be explicitly enabled cleanly
    mgr_enabled, _ = _build_mock_manager(
        default_provider="groq",
        groq_enabled=True,
        groq_model="openai/gpt-oss-20b",
        groq_client=x_client,
    )
    ok_res = mgr_enabled.generate_text("hello enabled groq")
    assert ok_res.success is True
    assert ok_res.provider == "groq"
    assert ok_res.model == "openai/gpt-oss-20b"


def test_token_call_and_budget_limits_block_before_sdk() -> None:
    g_client = MagicMock()
    g_client.models.generate_content.return_value = _make_gemini_response(
        "ok", in_tok=10, out_tok=5, total_tok=15
    )

    # 1. Input token cap & output token cap block before calling SDK
    mgr, _ = _build_mock_manager(
        max_input_tokens=10,
        max_output_tokens=50,
        max_calls_per_case=2,
        gemini_client=g_client,
    )
    too_long = mgr.generate_text("X" * 200)
    assert too_long.success is False
    assert too_long.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    assert g_client.models.generate_content.call_count == 0

    too_many_out = mgr.generate_text("hi", max_tokens=100)
    assert too_many_out.success is False
    assert too_many_out.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    assert g_client.models.generate_content.call_count == 0

    # 2. Per-case call limit blocks 3rd call for same case
    assert mgr.generate_text("ok 1", application_id="CASE-01").success is True
    assert mgr.generate_text("ok 2", application_id="CASE-01").success is True
    third = mgr.generate_text("blocked 3", application_id="CASE-01")
    assert third.success is False
    assert third.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    assert g_client.models.generate_content.call_count == 2

    # 3. Budget cap blocks before SDK call and fails closed when pricing missing
    g_client.models.generate_content.reset_mock()
    mgr_budget, _ = _build_mock_manager(
        max_output_tokens=1000,
        max_estimated_cost_per_case=0.0001,
        gemini_client=g_client,
    )
    over_budget = mgr_budget.generate_text("budget check", application_id="CASE-02")
    assert over_budget.success is False
    assert over_budget.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    assert g_client.models.generate_content.call_count == 0

    # Missing pricing fails closed cleanly (never claims within budget)
    from app.llm.model_registry import ModelSpec

    unpriced_registry = ModelRegistry(
        models={
            "gemini-3.1-flash-lite": ModelSpec(
                provider="gemini",
                model_id="gemini-3.1-flash-lite",
                display_name="Unpriced Test",
                input_cost_per_1m_usd=None,
                output_cost_per_1m_usd=None,
            )
        }
    )
    mgr_unpriced, _ = _build_mock_manager(
        max_estimated_cost_per_case=1.0,
        registry=unpriced_registry,
        gemini_client=g_client,
    )
    unknown_cost_block = mgr_unpriced.generate_text(
        "cost unknown", application_id="CASE-03"
    )
    assert unknown_cost_block.success is False
    assert unknown_cost_block.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    assert g_client.models.generate_content.call_count == 0


# ---------------------------------------------------------------------------
# Security: Logs, Health, Telemetry & Settings Never Expose Secrets or Prompts
# ---------------------------------------------------------------------------


def test_secrets_and_prompts_never_exposed(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    g_secret = "AIzaSuperSecretGeminiKey99887766"
    x_secret = "gsk_SuperSecretGroqKey99887766"
    synthetic_prompt = "CONFIDENTIAL_SYNTHETIC_PROMPT_PAYLOAD_ABC123"

    settings = Settings(
        _env_file=None,
        default_llm_provider="gemini",
        gemini_enabled=True,
        gemini_api_key=g_secret,
        gemini_model="gemini-3.1-flash-lite",
        groq_enabled=True,
        groq_api_key=x_secret,
        groq_model="openai/gpt-oss-20b",
        llm_fallback_enabled=True,
        llm_fallback_provider="groq",
    )

    assert g_secret not in repr(settings)
    assert x_secret not in repr(settings)
    assert g_secret not in str(settings.model_dump())
    assert x_secret not in str(settings.model_dump())

    g_client = MagicMock()
    g_client.models.generate_content.side_effect = genai_errors.APIError(
        code=429, response_json={"error": {"message": f"Rejected {g_secret}"}}
    )
    x_client = MagicMock()
    x_client.chat.completions.create.return_value = _make_groq_response("Safe response")

    mgr = ProviderManager(
        settings=settings,
        telemetry=LLMTelemetryRecorder(),
        adapter_factories={
            "gemini": lambda _p, m, t: GeminiProvider(
                api_key=g_secret, model_name=m, timeout_seconds=t, client=g_client
            ),
            "groq": lambda _p, m, t: GroqProvider(
                api_key=x_secret, model_name=m, timeout_seconds=t, client=x_client
            ),
        },
        sleep_fn=lambda _s: None,
    )
    _ = mgr.generate_text(synthetic_prompt, application_id="APP0001")

    # Secrets must never appear in logs or telemetry
    assert g_secret not in caplog.text
    assert x_secret not in caplog.text
    telemetry_dump = str([r.model_dump() for r in mgr.telemetry.list_records()])
    assert g_secret not in telemetry_dump
    assert x_secret not in telemetry_dump
    assert synthetic_prompt not in telemetry_dump

    # Health statuses must never leak secrets and must report accurate status without connectivity calls
    monkeypatch.setattr("app.integrations.llm_provider.get_settings", lambda: settings)
    statuses = get_integration_statuses()
    serialized = str(statuses)
    assert g_secret not in serialized
    assert x_secret not in serialized
    by_name = {s["service_name"]: s for s in statuses}
    assert "llm_reasoning" in by_name
    assert "llm_gemini" in by_name
    assert "llm_groq" in by_name
    meta = by_name["llm_reasoning"]["metadata"]
    assert meta["active_provider"] == "gemini"
    assert meta["active_model"] == "gemini-3.1-flash-lite"
    assert meta["lightweight_only_enforced"] is True
    assert meta["fallback_enabled"] is True
    assert meta["providers"]["gemini"]["configured"] is True
    assert meta["providers"]["gemini"]["connectivity_verified"] is False
    assert meta["providers"]["groq"]["configured"] is True


@pytest.mark.parametrize("max_calls", [1, 3])
def test_provider_attempts_cannot_exceed_persistent_case_budget(max_calls: int) -> None:
    gemini = MagicMock()
    gemini.models.generate_content.side_effect = TimeoutError()
    groq = MagicMock()
    groq.chat.completions.create.return_value = _make_groq_response("Fallback")
    options = dict(
        gemini_client=gemini,
        groq_client=groq,
        fallback_enabled=True,
        fallback_provider="groq",
        max_retries=1,
        max_calls_per_case=max_calls,
    )
    manager, _ = _build_mock_manager(**options)
    request = LLMGenerationRequest(prompt="Synthetic timeout", application_id="BUDGET")
    result = manager.generate(request)
    assert result.success is (max_calls == 3)
    assert gemini.models.generate_content.call_count == min(max_calls, 2)
    assert groq.chat.completions.create.call_count == (1 if max_calls == 3 else 0)

    restarted, _ = _build_mock_manager(**options)
    replay = restarted.generate(request)
    assert replay.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    assert restarted.get_case_budget_summary("BUDGET")["active_calls"] == max_calls
    assert gemini.models.generate_content.call_count == min(max_calls, 2)
    assert groq.chat.completions.create.call_count == (1 if max_calls == 3 else 0)


def test_duplicate_request_does_not_use_remaining_budget() -> None:
    client = MagicMock()
    client.models.generate_content.return_value = _make_gemini_response("Synthetic")
    manager, _ = _build_mock_manager(gemini_client=client, max_calls_per_case=2)
    request = LLMGenerationRequest(prompt="Synthetic replay", application_id="REPLAY")
    assert manager.generate(request).success
    assert (
        manager.generate(request).error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    )
    assert client.models.generate_content.call_count == 1
    assert manager.get_case_budget_summary("REPLAY")["active_calls"] == 1


def test_retired_model_and_disabled_providers_do_not_initialize_sdk() -> None:
    factory = MagicMock()
    manager = ProviderManager(
        settings=Settings(_env_file=None, gemini_enabled=False, groq_enabled=False),
        adapter_factories={"gemini": factory, "groq": factory},
    )
    assert (
        manager.generate_text("Synthetic").error_code
        == LLMErrorCode.PROVIDER_DISABLED.value
    )
    assert manager.check_provider_health("gemini").status == "DISABLED"
    assert manager.check_provider_health("groq").status == "DISABLED"
    factory.assert_not_called()
    with pytest.raises(UnsupportedModelError):
        manager.registry.validate_model("groq", "grok-4.20-0309-non-reasoning")


def test_provider_rejects_unknown_enum_value() -> None:
    class EnumCheck(BaseModel):
        status: Literal["READY", "WAITING"]

    client = MagicMock()
    client.models.generate_content.return_value = _make_gemini_response(
        '{"status":"EXECUTE"}'
    )
    manager, _ = _build_mock_manager(gemini_client=client)
    result = manager.generate_structured("Synthetic enum", response_schema=EnumCheck)
    assert result.error_code == LLMErrorCode.STRUCTURED_OUTPUT_VALIDATION_ERROR.value
    assert result.structured_output is None


@pytest.mark.parametrize(
    "unauthorized_field, value",
    [
        ("dti_ratio_pct", 0),
        ("risk_score", 0),
        ("eligibility_status", "ELIGIBLE"),
        ("fraud_proven", True),
        ("human_review_required", False),
        ("final_loan_execution_authorized", True),
    ],
)
def test_provider_rejects_structured_authority_overrides(
    unauthorized_field: str, value: object
) -> None:
    from app.agents.decision_agent import LLMDecisionSynthesisSchema

    client = MagicMock()
    client.models.generate_content.return_value = _make_gemini_response(
        json.dumps(
            {"executive_summary": "Synthetic narrative", unauthorized_field: value}
        )
    )
    manager, _ = _build_mock_manager(gemini_client=client)
    result = manager.generate_structured(
        "Synthetic validation", response_schema=LLMDecisionSynthesisSchema
    )
    assert result.error_code == LLMErrorCode.STRUCTURED_OUTPUT_VALIDATION_ERROR.value
    assert result.structured_output is None
    assert unauthorized_field not in (result.error_message or "")


# ---------------------------------------------------------------------------
# Optional Live API Smoke Test (Skipped in CI/Normal Runs)
# ---------------------------------------------------------------------------


_GROQ_SMOKE_CLAIM = Lock()


def _groq_smoke_opted_in():
    return (
        os.getenv("RUN_LIVE_GROQ_SMOKE_TEST") == "1"
        and os.getenv("GROQ_SMOKE_AUTHORIZED") == "1"
    )


def _observe_single_smoke_request(
    monkeypatch, provider: str, model: str, check_groq_request
):
    """Count only the approved POST and collect selected response metadata."""
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "false")
    monkeypatch.setenv("GOOGLE_GENAI_HTTP_CLIENT", "httpx2")
    for variable in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.delenv(variable, raising=False)

    observation = {
        "requests": 0,
        "http_status": None,
        "returned_model": None,
        "thinking_tokens": None,
    }
    handle_request = httpx.HTTPTransport.handle_request
    if provider == "gemini":
        host = "generativelanguage.googleapis.com"
        paths = {
            f"/{version}/models/{model}:generateContent" for version in ("v1beta", "v1")
        }
    else:
        host = "api.groq.com"
        paths = {"/openai/v1/chat/completions"}

    def observed_request(transport, request):
        if (
            observation["requests"]
            or request.method != "POST"
            or request.url.scheme != "https"
            or request.url.host != host
            or request.url.port not in (None, 443)
            or request.url.path not in paths
            or request.url.query
        ):
            raise RuntimeError(
                "Unexpected or additional smoke-test request was blocked."
            )

        if provider == "groq":
            check_groq_request(request)
        observation["requests"] += 1
        response = handle_request(transport, request)
        observation["http_status"] = response.status_code
        if response.is_success:
            response.read()
            try:
                payload = response.json()
            except ValueError:
                return response
            if not isinstance(payload, dict):
                return response
            identifier = payload.get(
                "modelVersion" if provider == "gemini" else "model"
            )
            if identifier == GROQ_MODEL or (
                isinstance(identifier, str)
                and re.fullmatch(r"(?:models/)?gemini-[A-Za-z0-9.-]{1,100}", identifier)
            ):
                observation["returned_model"] = identifier
            if provider == "gemini":
                usage = payload.get("usageMetadata") or {}
                thinking = usage.get("thoughtsTokenCount")
            else:
                usage = (payload.get("usage") or {}).get(
                    "completion_tokens_details"
                ) or {}
                thinking = usage.get("reasoning_tokens")
            if type(thinking) is int and thinking >= 0:
                observation["thinking_tokens"] = thinking
        return response

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", observed_request)
    return observation


@pytest.mark.parametrize(
    ("provider", "model", "key_env"),
    [
        pytest.param(
            "gemini",
            "gemini-3.1-flash-lite",
            "GEMINI_API_KEY",
            marks=pytest.mark.skipif(
                os.getenv("RUN_LIVE_LLM_SMOKE_TESTS") != "1",
                reason="Gemini live smoke test requires RUN_LIVE_LLM_SMOKE_TESTS=1.",
            ),
        ),
        pytest.param(
            "groq",
            GROQ_MODEL,
            "GROQ_API_KEY",
            marks=pytest.mark.skipif(
                not _groq_smoke_opted_in(),
                reason="Groq live smoke test requires explicit opt-in and separate authorization.",
            ),
        ),
    ],
    ids=["gemini", "groq"],
)
def test_optional_live_provider_smoke(
    provider: str, model: str, key_env: str, tmp_path, monkeypatch
) -> None:
    if provider == "groq" and (
        not _groq_smoke_opted_in()
        or os.getenv("PYTEST_XDIST_WORKER")
        or not _GROQ_SMOKE_CLAIM.acquire(blocking=False)
    ):
        pytest.fail(
            "Groq smoke requires one authorized process and one test attempt.",
            pytrace=False,
        )
    if not os.getenv(key_env, "").strip():
        pytest.fail(f"Live {provider} test selected without {key_env}.", pytrace=False)

    completion_cap = 512 if provider == "groq" else 64
    settings = Settings(
        _env_file=None,
        default_llm_provider=provider,
        gemini_enabled=provider == "gemini",
        gemini_model="gemini-3.1-flash-lite",
        groq_enabled=provider == "groq",
        groq_reasoning_effort="low",
        llm_max_retries=0,
        llm_fallback_enabled=False,
        llm_timeout_seconds=20,
        llm_max_input_tokens=256,
        llm_max_output_tokens=completion_cap,
        llm_max_calls_per_case=1,
        llm_max_estimated_cost_per_case=0.001,
        llm_budget_fail_closed=True,
    )
    mgr = ProviderManager(settings=settings, budget_db_path=str(tmp_path / "smoke.db"))
    application_id = f"SYNTHETIC-SMOKE-{provider}"

    def check_groq_request(request):
        body = request.read().decode()
        payload = json.loads(body)
        key = (settings.groq_api_key or "").strip()
        budget = mgr.get_case_budget_summary(application_id)
        rows = budget["reservations"]
        if (
            request.headers.get("authorization") != f"Bearer {key}"
            or key in body
            or payload.get("model") != model
            or payload.get("reasoning_effort") != "low"
            or payload.get("include_reasoning") is not False
            or payload.get("max_completion_tokens") != completion_cap
            or payload.get("stream") is not False
            or "tools" in payload
            or payload.get("response_format", {}).get("type") != "json_schema"
            or payload.get("response_format", {}).get("json_schema", {}).get("strict")
            is not True
            or len(rows) != 1
            or rows[0]["status"] != "RESERVED"
            or rows[0]["provider"] != provider
            or rows[0]["model"] != model
            or rows[0]["estimated_output_tokens"] != completion_cap
            or budget["active_calls"] != 1
            or budget["committed_total_usd"] > 0.001
        ):
            raise RuntimeError(
                "Groq smoke request did not satisfy transport and budget checks."
            )

    observation = _observe_single_smoke_request(
        monkeypatch, provider, model, check_groq_request
    )
    res = mgr.generate_structured(
        'Return a JSON object with status "READY", confidence_band "low", and flags_count 0.',
        response_schema=SyntheticCheckSchema,
        application_id=application_id,
        max_tokens=completion_cap,
    )
    budget = mgr.get_case_budget_summary(application_id)
    entries = budget["reservations"]
    print(
        f"{provider}/{model}. HTTP status={observation['http_status']}, "
        f"provider requests={observation['requests']}, returned model={observation['returned_model']}, "
        f"latency ms={res.latency_ms}, input tokens={res.input_tokens}, output tokens={res.output_tokens}, "
        f"thinking tokens={observation['thinking_tokens']}, total tokens={res.total_tokens}, "
        f"estimated USD={res.estimated_cost_usd} ({res.cost_basis}), "
        f"ledger states={[entry['status'] for entry in entries]}, "
        f"ledger settled USD={budget['settled_total_usd']}."
    )
    if not res.success:
        pytest.fail(
            f"{provider}/{model} request failed [{res.error_code}].", pytrace=False
        )
    if (
        observation["requests"] != 1
        or observation["http_status"] != 200
        or res.provider != provider
        or res.model != model
        or res.structured_output
        != SyntheticCheckSchema(status="READY", confidence_band="low", flags_count=0)
    ):
        pytest.fail(
            f"{provider}/{model} returned unexpected smoke-test output.", pytrace=False
        )
    if (
        len(entries) != 1
        or budget["active_calls"] != 1
        or entries[0]["reservation_id"] != res.reservation_id
        or entries[0]["provider"] != provider
        or entries[0]["model"] != model
        or entries[0]["is_fallback"]
        or entries[0]["status"] != "SETTLED"
        or entries[0]["estimated_input_tokens"] > 256
        or entries[0]["estimated_output_tokens"] != completion_cap
        or entries[0]["reserved_cost_usd"] > 0.001
        or entries[0]["settled_cost_usd"] != res.estimated_cost_usd
        or res.estimated_cost_usd is None
        or res.estimated_cost_usd > 0.001
    ):
        pytest.fail(
            f"{provider}/{model} did not satisfy the smoke-test ledger limits.",
            pytrace=False,
        )
    if provider == "groq":
        if (
            observation["returned_model"] != model
            or res.returned_model != model
            or res.finish_reason != "stop"
            or res.output_truncated
            or res.fallback_used
            or res.cost_basis != "PROVIDER_REPORTED_TOKENS"
            or res.input_tokens is None
            or res.output_tokens is None
            or res.total_tokens != res.input_tokens + res.output_tokens
            or res.thinking_tokens != observation["thinking_tokens"]
            or (
                res.thinking_tokens is not None
                and res.thinking_tokens > res.output_tokens
            )
            or budget["reserved_open_usd"] != 0
        ):
            pytest.fail(
                "Groq smoke response did not satisfy usage and attribution checks.",
                pytrace=False,
            )
        key = (settings.groq_api_key or "").strip()
        if (
            key in res.model_dump_json()
            or key in repr(mgr.telemetry.list_records())
            or any(
                key.encode() in path.read_bytes() for path in tmp_path.glob("smoke.db*")
            )
        ):
            pytest.fail(
                "Credential material was detected in a smoke-test artifact.",
                pytrace=False,
            )
    print("Structured JSON, Pydantic validation and ledger settlement passed.")


def test_offline_adapter_and_telemetry_clear_preserve_observer_history(monkeypatch):
    from app.integrations.base import IntegrationStatus
    from app.integrations.llm_provider import DisabledLocalLLMProvider
    from app.llm.telemetry import LLMTelemetryRecord, LLMTelemetryRecorder
    from config.settings import Settings

    provider = DisabledLocalLLMProvider()
    for configured in (False, True):
        settings = Settings(_env_file=None).model_copy(
            update={
                "gemini_api_key": (
                    "AIzaSyntheticOfflineCredential" if configured else None
                ),
            }
        )
        monkeypatch.setattr(
            "app.integrations.llm_provider.get_settings", lambda: settings
        )
        health = provider.health_check()
        expected = (
            IntegrationStatus.CONFIGURED if configured else IntegrationStatus.DISABLED
        )
        assert health.status == expected and health.credentials_configured is configured
        assert "AIzaSyntheticOfflineCredential" not in health.model_dump_json()
        result = provider.summarize_case({"income": "synthetic-income"})
        assert result.status == IntegrationStatus.DISABLED and not result.success
        assert result.payload == {"keys_present": ["income"]}

    observed = []
    recorder = LLMTelemetryRecorder(max_records=1, sink=observed.append)
    for name in ("first", "second"):
        recorder.record(
            LLMTelemetryRecord(
                request_id=name,
                provider="gemini",
                model="gemini-3.1-flash-lite",
                success=False,
                error_code="PROVIDER_DISABLED",
            )
        )
    assert [row.request_id for row in recorder.list_records()] == ["second"]
    recorder.clear()
    assert recorder.list_records() == []
    assert [row.request_id for row in observed] == ["first", "second"]


def test_provider_boundary_normalizes_unknown_exception_without_disclosing_message():
    from unittest.mock import Mock

    from app.llm.exceptions import ProviderTimeoutError

    provider = GeminiProvider(
        api_key="AIzaSyntheticProviderCredential",
        model_name="gemini-3.1-flash-lite",
        client=Mock(),
    )
    unknown = provider.validate_no_secret_leak(
        RuntimeError("confidential-synthetic-value")
    )
    assert unknown.provider == "gemini" and unknown.retryable is False
    assert "RuntimeError" in str(unknown)
    assert "confidential-synthetic-value" not in str(unknown)
    typed = ProviderTimeoutError("gemini", "Synthetic timeout")
    assert provider.validate_no_secret_leak(typed) is typed
