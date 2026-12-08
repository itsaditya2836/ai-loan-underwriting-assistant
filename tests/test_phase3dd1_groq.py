"""Offline wire, validation, and persistence checks for the Groq migration."""

from __future__ import annotations

import json
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Event, Lock

import httpx2
import pytest
from pydantic import BaseModel, ValidationError

from app.agents.decision_agent import LLMDecisionSynthesisSchema
from app.agents.extraction_eval_agent import LLMExtractionReviewSchema
from app.agents.financial_agent import LLMFinancialReviewSchema
from app.agents.fraud_agent import LLMFraudInvestigationSchema
from app.agents.risk_agent import LLMCreditRiskReviewSchema
from app.agents.verification_agent import LLMVerificationReviewSchema
from app.llm import LLMGenerationRequest, ModelRegistry, ProviderManager
from app.llm.exceptions import LLMErrorCode, RetiredProviderError
from app.llm.grok_provider import GrokProvider
from app.llm.groq_schema import build_groq_strict_schema
from config.settings import GROQ_BASE_URL, GROQ_MODEL, Settings
from tests.test_llm_providers import SyntheticCheckSchema, _groq_smoke_opted_in
from tests.test_llm_providers import (
    test_optional_live_provider_smoke as _standalone_smoke,
)
from tests.test_phase2d_langgraph import (
    _make_manager,
    _make_schema_aware_gemini_client,
    _make_schema_aware_groq_client,
    _make_settings,
    _schema_payload_for,
)

KEY = "gsk_synthetic-Groq-migration-key"
EXPECTED = {"status": "READY", "confidence_band": "low", "flags_count": 0}


def _settings(tmp_path, **overrides):
    return Settings(
        _env_file=None,
        **{
            "database_url": f"sqlite:///{tmp_path / 'groq.db'}",
            "default_llm_provider": "groq",
            "groq_enabled": True,
            "groq_api_key": KEY,
            "gemini_enabled": False,
            "llm_max_retries": 0,
            **overrides,
        },
    )


def _response(
    request, *, content=None, finish="stop", usage=True, model=GROQ_MODEL, refusal=None
):
    return httpx2.Response(
        200,
        request=request,
        json={
            "id": "synthetic",
            "object": "chat.completion",
            "created": 0,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish,
                    "message": {
                        "role": "assistant",
                        "content": content,
                        "refusal": refusal,
                        "reasoning": "Synthetic private reasoning canary.",
                    },
                }
            ],
            "usage": (
                {
                    "prompt_tokens": 2000,
                    "completion_tokens": 44,
                    "completion_tokens_details": {"reasoning_tokens": 20},
                    "total_tokens": 2044,
                }
                if usage
                else None
            ),
        },
    )


@pytest.mark.parametrize(
    "dto",
    [
        LLMExtractionReviewSchema,
        LLMVerificationReviewSchema,
        LLMFraudInvestigationSchema,
        LLMFinancialReviewSchema,
        LLMCreditRiskReviewSchema,
        LLMDecisionSynthesisSchema,
        SyntheticCheckSchema,
    ],
)
def test_strict_shape_of_all_supported_contracts(dto):
    original = dto.model_json_schema()
    wire = build_groq_strict_schema(dto)

    def check(source, target):
        assert "default" not in target
        if source.get("type") == "object":
            assert target["additionalProperties"] is False
            assert target["required"] == list(source["properties"])
        for keyword in ("type", "minLength", "minItems", "minimum", "$ref"):
            if keyword in source:
                assert target[keyword] == source[keyword]
        # Groq does not enforce length limits while generating, so they travel as
        # descriptions and the reply is clipped locally (clip_to_schema).
        for keyword, hint in (("maxLength", "characters"), ("maxItems", "items")):
            if keyword in source:
                assert keyword not in target
                assert f"At most {source[keyword]} {hint}." in target["description"]
        for key in ("properties", "$defs"):
            for name, child in source.get(key, {}).items():
                check(child, target[key][name])
        if "items" in source:
            check(source["items"], target["items"])
        for index, branch in enumerate(source.get("anyOf", ())):
            check(branch, target["anyOf"][index])

    check(original, wire)
    if dto is LLMExtractionReviewSchema:
        field = wire["$defs"]["LLMExtractionNote"]["properties"][
            "manual_review_recommended"
        ]
        assert field["type"] == "boolean"
    if dto is LLMVerificationReviewSchema:
        props = wire["$defs"]["LLMVerificationItem"]["properties"]
        assert props["unresolved_question"]["anyOf"][-1] == {"type": "null"}
        assert props["referenced_evidence_ids"] == {
            "type": "array",
            "items": {"type": "string"},
        }
    if dto is not SyntheticCheckSchema:
        dto.model_validate(_schema_payload_for(dto), extra="forbid")
    assert dto.model_json_schema() == original


@pytest.mark.parametrize("value_type", [dict[str, int], tuple[int, str], object])
def test_unsupported_shapes_fail_before_reservation(tmp_path, monkeypatch, value_type):
    class Unsupported(BaseModel):
        item: value_type

    Unsupported.model_rebuild(_types_namespace={"value_type": value_type})
    calls = []
    monkeypatch.setattr(
        httpx2.HTTPTransport, "handle_request", lambda *args: calls.append(args)
    )
    manager = ProviderManager(_settings(tmp_path))
    response = manager.generate_structured(
        "Synthetic check", Unsupported, application_id="CASE"
    )
    assert response.error_code == LLMErrorCode.SCHEMA_INCOMPATIBLE.value
    assert not manager.get_case_budget_summary("CASE")["reservations"]
    assert not calls


@pytest.mark.parametrize(
    "override",
    [
        {"groq_model": "groq/compound"},
        {"groq_reasoning_effort": "none"},
        {"groq_base_url": "http://api.groq.com/openai/v1"},
        {"groq_base_url": "https://malicious.invalid/openai/v1"},
        {"groq_base_url": "https://api.groq.com@malicious.invalid/openai/v1"},
        {"groq_base_url": GROQ_BASE_URL + "?token=unsafe"},
    ],
)
def test_invalid_groq_configuration_is_rejected(tmp_path, override):
    with pytest.raises(ValidationError):
        _settings(tmp_path, **override)


def test_legacy_settings_remain_readable_and_execution_is_retired(
    tmp_path, monkeypatch
):
    legacy = tmp_path / "legacy.env"
    old_key = "xai-SyntheticNeverUsedCredential"
    legacy.write_text(
        "DEFAULT_LLM_PROVIDER=grok\nGROK_ENABLED=true\nGROK_MODEL=grok-4.20-0309-non-reasoning\n"
        f"XAI_API_KEY={old_key}\nXAI_BASE_URL=https://api.x.ai/v1\n"
    )
    monkeypatch.delenv("DEFAULT_LLM_PROVIDER", raising=False)
    config = Settings(_env_file=legacy)
    assert config.default_llm_provider == "grok"
    assert not config.has_groq_api_key()
    assert old_key not in config.model_dump_json() and old_key not in repr(config)
    manager = ProviderManager(
        _settings(tmp_path, default_llm_provider=config.default_llm_provider)
    )
    assert (
        manager.generate_text("test").error_code == LLMErrorCode.PROVIDER_RETIRED.value
    )
    assert manager.check_provider_health("grok").status == "RETIRED"
    summary = manager.get_integration_summary()
    assert summary["active_provider"] is None
    assert summary["configuration_error"] == "PROVIDER_RETIRED"
    assert set(summary["providers"]) == {"gemini", "groq"}
    assert {spec.provider for spec in ModelRegistry().list_models()} == {
        "gemini",
        "groq",
    }
    with pytest.raises(RetiredProviderError):
        GrokProvider(api_key=old_key)


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"groq_api_key": ""}, "MISSING_API_KEY"),
        ({"groq_api_key": "xai-SyntheticNeverUsedCredential"}, "INVALID_API_KEY"),
        ({"gemini_api_key": KEY}, "INVALID_API_KEY"),
    ],
)
def test_missing_or_cross_provider_credentials_fail_before_dispatch(
    tmp_path, monkeypatch, override, code
):
    monkeypatch.setattr(
        httpx2.HTTPTransport,
        "handle_request",
        lambda *_: pytest.fail("Unexpected dispatch"),
    )
    manager = ProviderManager(_settings(tmp_path, **override))
    assert manager.generate_text("Synthetic", application_id="CASE").error_code == code
    assert manager.get_case_budget_summary("CASE")["active_calls"] == 0


@pytest.mark.parametrize(
    ("finish", "content", "refusal", "model", "expected_stage"),
    [
        ("stop", json.dumps(EXPECTED), None, GROQ_MODEL, None),
        ("length", json.dumps(EXPECTED), None, GROQ_MODEL, "output_truncated"),
        ("length", "{", None, GROQ_MODEL, "output_truncated"),
        ("stop", "invalid JSON", None, GROQ_MODEL, "json_parsing"),
        (
            "stop",
            json.dumps({**EXPECTED, "final_loan_execution_authorized": True}),
            None,
            GROQ_MODEL,
            "schema_validation",
        ),
        (
            "stop",
            json.dumps({**EXPECTED, "status": ""}),
            None,
            GROQ_MODEL,
            "schema_validation",
        ),
        (
            "stop",
            json.dumps(EXPECTED),
            "Synthetic refusal text.",
            GROQ_MODEL,
            "provider_refusal",
        ),
        ("content_filter", None, None, GROQ_MODEL, "provider_refusal"),
        ("stop", None, None, GROQ_MODEL, "empty_response"),
        (
            "tool_calls",
            json.dumps(EXPECTED),
            None,
            GROQ_MODEL,
            "unexpected_finish_reason",
        ),
        ("stop", json.dumps(EXPECTED), None, "unapproved-model", "model_attribution"),
    ],
)
def test_groq_validation_and_reported_usage_on_the_wire(
    tmp_path, monkeypatch, finish, content, refusal, model, expected_stage
):
    calls = []

    def send(_transport, request):
        calls.append(request)
        return _response(
            request, finish=finish, content=content, refusal=refusal, model=model
        )

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", send)
    manager = ProviderManager(
        _settings(
            tmp_path,
            llm_fallback_enabled=True,
            llm_fallback_provider="gemini",
            gemini_enabled=True,
        )
    )
    result = manager.generate_structured(
        "Synthetic evidence",
        SyntheticCheckSchema,
        system_prompt="Synthetic instruction",
        application_id="CASE",
        max_tokens=64,
        timeout_seconds=6,
    )
    (request,) = calls
    assert str(request.url) == GROQ_BASE_URL + "/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert "x-goog-api-key" not in request.headers
    assert KEY.encode() not in request.content
    assert request.extensions["timeout"]["read"] == 6
    wire = json.loads(request.content)
    assert wire["messages"] == [
        {"role": "system", "content": "Synthetic instruction"},
        {"role": "user", "content": "Synthetic evidence"},
    ]
    # Groq gets twice the specialist cap so strict JSON is not truncated.
    assert wire["max_completion_tokens"] == 128 and "max_tokens" not in wire
    assert wire["reasoning_effort"] == "low" and wire["include_reasoning"] is False
    assert wire["stream"] is False and "tools" not in wire
    assert wire["response_format"]["json_schema"]["strict"] is True
    assert (
        result.input_tokens,
        result.output_tokens,
        result.thinking_tokens,
        result.total_tokens,
    ) == (2000, 44, 20, 2044)
    assert result.finish_reason == finish
    assert result.returned_model == (GROQ_MODEL if model == GROQ_MODEL else None)
    assert result.output_truncated is (finish == "length")
    assert result.success is (expected_stage is None)
    assert result.fallback_used is False
    if expected_stage:
        assert result.validation_diagnostic.stage == expected_stage
    assert "Synthetic private reasoning" not in result.model_dump_json()
    assert "Synthetic refusal text" not in result.model_dump_json()
    budget = manager.get_case_budget_summary("CASE")
    assert budget["active_calls"] == 1 and budget["reserved_open_usd"] == 0
    (row,) = budget["reservations"]
    assert row["status"] == ("FAILED" if expected_stage else "SETTLED")
    assert row["provider"] == "groq" and row["model"] == GROQ_MODEL
    assert row["actual_output_tokens"] == 44
    assert row["settled_cost_usd"] == pytest.approx(
        (2000 * 0.17 + 44 * 0.36) / 1_000_000
    )
    assert row["settled_cost_usd"] > row["reserved_cost_usd"]


@pytest.mark.parametrize(
    "failure", [401, 429, 307, "timeout", "connect", "no_usage", "credential_echo"]
)
def test_groq_sdk_errors_retry_redirect_and_disclosure(
    tmp_path, monkeypatch, caplog, failure
):
    calls = []

    def send(_transport, request):
        calls.append(request)
        if failure == "timeout":
            raise httpx2.ReadTimeout(KEY, request=request)
        if failure == "connect":
            raise httpx2.ConnectError(KEY, request=request)
        if failure == "no_usage":
            return _response(request, content="invalid JSON", usage=False)
        if failure == "credential_echo":
            return _response(request, content=json.dumps({**EXPECTED, "status": KEY}))
        return httpx2.Response(
            failure,
            request=request,
            headers={"location": "https://malicious.invalid/"},
            json={"error": {"message": KEY}},
        )

    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted-proxy.invalid:3128")
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", send)
    cfg = _settings(
        tmp_path,
        llm_fallback_enabled=True,
        llm_fallback_provider="gemini",
        llm_fallback_on_rate_limit=False,
        gemini_enabled=(failure in (401, 429)),
    )
    manager = ProviderManager(cfg)
    response = manager.generate_structured(
        "Synthetic", SyntheticCheckSchema, application_id="CASE", max_tokens=64
    )
    assert len(calls) == 1
    assert str(calls[0].url) == GROQ_BASE_URL + "/chat/completions"
    assert not response.fallback_used
    (row,) = manager.get_case_budget_summary("CASE")["reservations"]
    if failure == "credential_echo":
        assert response.success
        assert response.structured_output.status == "[REDACTED_SECRET]"
        assert row["status"] == "SETTLED"
    else:
        assert (
            response.error_code
            == {
                401: "INVALID_API_KEY",
                429: "RATE_LIMIT",
                307: "INVALID_REQUEST",
                "timeout": "TIMEOUT",
                "connect": "SERVICE_UNAVAILABLE",
                "no_usage": "STRUCTURED_OUTPUT_VALIDATION_ERROR",
            }[failure]
        )
        assert row["status"] == "FAILED"
        assert row["cost_basis"] == "WORST_CASE_ESTIMATE"
        assert row["settled_cost_usd"] == row["reserved_cost_usd"]
    for safe_output in (
        response.model_dump_json(),
        repr(cfg),
        cfg.model_dump_json(),
        caplog.text,
        repr(manager.telemetry.list_records()),
    ):
        assert KEY not in safe_output
    for path in tmp_path.glob("groq.db*"):
        assert KEY.encode() not in path.read_bytes()


@pytest.mark.parametrize(
    "opt_in,authorized", [("0", "0"), ("0", "1"), ("1", "0"), ("1", "1")]
)
def test_groq_smoke_requires_both_flags(monkeypatch, opt_in, authorized):
    monkeypatch.setenv("RUN_LIVE_GROQ_SMOKE_TEST", opt_in)
    monkeypatch.setenv("GROQ_SMOKE_AUTHORIZED", authorized)
    assert _groq_smoke_opted_in() is (opt_in == authorized == "1")


def test_prepared_groq_smoke_guard_with_mock_transport(tmp_path, monkeypatch, capsys):
    calls = []

    def send(_transport, request):
        calls.append(request)
        return _response(request, content=json.dumps(EXPECTED))

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", send)
    monkeypatch.setattr("tests.test_llm_providers._GROQ_SMOKE_CLAIM", Lock())
    monkeypatch.setenv("RUN_LIVE_GROQ_SMOKE_TEST", "1")
    monkeypatch.setenv("GROQ_SMOKE_AUTHORIZED", "1")
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    _standalone_smoke("groq", GROQ_MODEL, "GROQ_API_KEY", tmp_path, monkeypatch)
    assert len(calls) == 1
    output = capsys.readouterr().out
    assert "HTTP status=200, provider requests=1" in output
    assert "thinking tokens=20" in output
    assert KEY not in output


def test_explicit_provider_change_keeps_case_budget_after_restart(tmp_path):
    config = _make_settings(tmp_path, max_calls=2, groq_enabled=True)
    first = _make_manager(config)
    first_result = first.generate_structured(
        "Synthetic",
        SyntheticCheckSchemaForBudget,
        application_id="CASE",
        run_id="INITIAL",
    )
    assert first_result.success
    restarted = _make_manager(
        config.model_copy(update={"default_llm_provider": "groq"})
    )
    second = restarted.generate_structured(
        "Synthetic",
        SyntheticCheckSchemaForBudget,
        application_id="CASE",
        run_id="SUPPLEMENT",
    )
    assert second.success and second.provider == "groq"
    blocked = restarted.generate_text("Synthetic", application_id="CASE", run_id="NEW")
    assert blocked.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    budget = restarted.get_case_budget_summary("CASE")
    assert budget["active_calls"] == 2
    assert {row["provider"] for row in budget["reservations"]} == {"groq", "gemini"}


class SyntheticCheckSchemaForBudget(BaseModel):
    status: str
    score: float


def test_parallel_providers_cannot_exceed_same_case_cost_cap(tmp_path):
    config = _make_settings(tmp_path, max_calls=6, max_cost=0.00105, groq_enabled=True)
    gemini = _make_schema_aware_gemini_client()
    groq = _make_schema_aware_groq_client()
    allow_settlement = Event()

    def deferred(generate):
        def complete(**kwargs):
            assert allow_settlement.wait(timeout=20)
            return generate(**kwargs)

        return complete

    gemini_call = gemini.models.generate_content
    groq_call = groq.chat.completions.create
    gemini_call.side_effect = deferred(gemini_call.side_effect)
    groq_call.side_effect = deferred(groq_call.side_effect)
    managers = [
        _make_manager(config, gemini_client=gemini, groq_client=groq) for _ in range(2)
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                manager.generate,
                LLMGenerationRequest(
                    prompt="Check",
                    response_schema=SyntheticCheckSchemaForBudget,
                    max_tokens=650,
                    provider_override=provider,
                    application_id="CASE",
                    run_id=provider,
                ),
            )
            for manager, provider in zip(managers, ("gemini", "groq"))
        ]
        try:
            done, pending = wait(futures, timeout=10, return_when=FIRST_COMPLETED)
            assert len(done) == len(pending) == 1
            assert (
                done.pop().result().error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
            )
            budget = managers[0].get_case_budget_summary("CASE")
            assert (
                budget["active_calls"] == 1
                and 0 < budget["reserved_open_usd"] <= 0.00105
            )
        finally:
            allow_settlement.set()
        assert pending.pop().result(timeout=10).success
    assert gemini_call.call_count + groq_call.call_count == 1
    assert managers[1].get_case_budget_summary("CASE")["reserved_open_usd"] == 0


@pytest.mark.parametrize(
    "error,expected_category,stage,expected_param,expected_path",
    [
        (
            {
                "code": "invalid_json_schema",
                "param": "response_format",
                "path": ["observations", 17, "explanation"],
            },
            "invalid_strict_schema",
            "provider_schema_validation",
            "structured_output",
            "$.observations[].explanation",
        ),
        (
            {
                "code": "unsupported_schema_keyword",
                "path": ["observations", 17, "undocumented_field"],
            },
            "unsupported_schema_construct",
            "provider_schema_validation",
            None,
            None,
        ),
        (
            {"code": "unsupported_parameter", "param": "logit_bias"},
            "invalid_request_parameter",
            "request_parameter_validation",
            "unsupported_openai_option",
            None,
        ),
        (
            {"code": "unsupported_value", "param": "reasoning_effort"},
            "unsupported_reasoning_configuration",
            "request_parameter_validation",
            "reasoning",
            None,
        ),
        (
            {"code": "json_validate_failed"},
            "provider_structured_generation_failure",
            "provider_generation_validation",
            None,
            None,
        ),
        (
            {"code": "unrecognized", "param": "unrecognized", "path": ["observations"]},
            "unknown_provider_rejection",
            None,
            None,
            None,
        ),
        (
            {"code": ["malformed"], "param": {"not": "a string"}},
            "unknown_provider_rejection",
            None,
            None,
            None,
        ),
    ],
)
def test_groq_http_error_is_allowlisted_and_accounted(
    tmp_path,
    monkeypatch,
    caplog,
    error,
    expected_category,
    stage,
    expected_param,
    expected_path,
):
    canary = "Private Synthetic Applicant carrying account 12345678"
    calls = []

    def send(_transport, request):
        calls.append(request)
        return httpx2.Response(
            400,
            request=request,
            json={
                "error": {
                    "type": "invalid_request_error",
                    "message": f"{canary} {KEY}",
                    "failed_generation": {
                        "reasoning": canary,
                        "authorization": f"Bearer {KEY}",
                    },
                    **error,
                },
                "model": GROQ_MODEL,
                "usage": {
                    "prompt_tokens": 174,
                    "completion_tokens": 37,
                    "completion_tokens_details": {"reasoning_tokens": 8},
                    "total_tokens": 211,
                },
            },
        )

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", send)
    # json_validate_failed is retryable (see the dedicated test below); this
    # test checks diagnostics and accounting for a single attempt.
    retryable = expected_category == "provider_structured_generation_failure"
    settings = _settings(
        tmp_path,
        gemini_enabled=True,
        llm_fallback_enabled=not retryable,
        llm_fallback_provider="gemini",
        llm_max_retries=0 if retryable else 2,
    )
    manager = ProviderManager(settings)
    monkeypatch.setitem(
        manager._factories, "gemini", lambda *_: pytest.fail("Unexpected fallback")
    )
    response = manager.generate_structured(
        "Synthetic",
        LLMFinancialReviewSchema,
        application_id="CASE",
        max_tokens=400,
    )
    assert len(calls) == 1 and not response.fallback_used
    assert not response.success and response.error_code == "INVALID_REQUEST"
    assert response.model == response.returned_model == GROQ_MODEL
    assert response.validation_diagnostic is None and not response.output_truncated
    assert response.finish_reason is None
    diagnostic = response.provider_error_diagnostic
    assert diagnostic.http_status == 400
    assert diagnostic.category == expected_category
    assert diagnostic.provider_error_type == "invalid_request_error"
    assert diagnostic.validation_stage == stage
    assert diagnostic.parameter_category == expected_param
    assert diagnostic.schema_field_path == expected_path
    assert diagnostic.failed_generation_present is True
    if expected_category == "unknown_provider_rejection":
        assert diagnostic.provider_error_code is None
    assert (
        response.input_tokens,
        response.output_tokens,
        response.thinking_tokens,
        response.total_tokens,
    ) == (174, 37, 8, 211)
    assert response.cost_basis == "PROVIDER_REPORTED_TOKENS"
    budget = manager.get_case_budget_summary("CASE")
    assert budget["active_calls"] == 1 and budget["reserved_open_usd"] == 0
    (row,) = budget["reservations"]
    assert row["status"] == "FAILED" and row["actual_output_tokens"] == 37
    assert row["settled_cost_usd"] == pytest.approx(0.00004290)
    (telemetry,) = manager.telemetry.list_records()
    assert telemetry.provider_error_diagnostic == diagnostic
    for safe_artifact in (
        response.model_dump_json(),
        telemetry.model_dump_json(),
        repr(budget),
        caplog.text,
    ):
        for prohibited in (canary, KEY, "undocumented_field", "unrecognized"):
            assert prohibited not in safe_artifact
    for path in tmp_path.glob("groq.db*"):
        assert canary.encode() not in path.read_bytes()
        assert KEY.encode() not in path.read_bytes()


def test_groq_generation_validation_failure_is_retried_once(tmp_path, monkeypatch):
    """json_validate_failed depends on the sampled output, so a retry can pass."""
    calls = []

    def send(_transport, request):
        calls.append(request)
        if len(calls) == 1:
            return httpx2.Response(
                400,
                request=request,
                json={
                    "error": {
                        "type": "invalid_request_error",
                        "code": "json_validate_failed",
                    }
                },
            )
        return httpx2.Response(
            200,
            request=request,
            json={
                "id": "synthetic",
                "object": "chat.completion",
                "created": 0,
                "model": GROQ_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {"overall_commentary": "Synthetic.", "observations": []}
                            ),
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
        )

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", send)
    manager = ProviderManager(_settings(tmp_path, llm_max_retries=1))
    response = manager.generate_structured(
        "Synthetic", LLMFinancialReviewSchema, application_id="CASE", max_tokens=400
    )
    assert len(calls) == 2
    assert response.success, response.error_message


def test_groq_http_error_traceback_has_no_sdk_error_body(monkeypatch):
    from traceback import format_exception

    from app.llm.exceptions import InvalidRequestError
    from app.llm.groq_provider import GroqProvider

    canary = "private applicant and document context"

    def send(_transport, request):
        return httpx2.Response(
            400,
            request=request,
            json={
                "error": {"type": KEY, "code": canary, "message": f"{canary} {KEY}"},
                "model": canary,
            },
        )

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", send)
    provider = GroqProvider(api_key=KEY, model_name=GROQ_MODEL)
    with pytest.raises(InvalidRequestError) as caught:
        provider.generate_structured(
            LLMGenerationRequest(
                prompt="Synthetic", response_schema=LLMCreditRiskReviewSchema
            ),
        )
    error = caught.value
    assert error.__context__ is None and error.__cause__ is None
    assert error.provider_error_diagnostic.provider_error_type is None
    assert error.provider_error_diagnostic.provider_error_code is None
    assert error.usage.returned_model is None and error.usage.input_tokens is None
    for artifact in ("".join(format_exception(error)), repr(error), repr(vars(error))):
        assert canary not in artifact and KEY not in artifact


def test_groq_preserves_partial_error_usage_and_ignores_overflow_counts(
    tmp_path, monkeypatch
):
    def send(_transport, request):
        return httpx2.Response(
            400,
            request=request,
            json={
                "error": {
                    "usage": {"prompt_tokens": 174, "completion_tokens": 2**63},
                    "model": GROQ_MODEL,
                }
            },
        )

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", send)
    manager = ProviderManager(_settings(tmp_path))
    response = manager.generate_structured(
        "Synthetic",
        LLMCreditRiskReviewSchema,
        application_id="CASE",
        max_tokens=600,
    )
    assert response.error_code == "INVALID_REQUEST"
    assert response.returned_model == GROQ_MODEL
    assert response.input_tokens == 174 and response.output_tokens is None
    assert response.cost_basis == "WORST_CASE_ESTIMATE"
    (row,) = manager.get_case_budget_summary("CASE")["reservations"]
    assert row["status"] == "FAILED"
    assert row["actual_input_tokens"] == 174 and row["actual_output_tokens"] is None
    assert row["settled_cost_usd"] == row["reserved_cost_usd"]


def test_over_long_groq_reply_is_clipped_to_the_contract():
    from app.llm.groq_schema import clip_to_schema

    long_text = "x" * 600
    raw = json.dumps(
        {
            "overall_commentary": long_text,
            "observations": [
                {
                    "metric_id": "dti",
                    "explanation": "ok",
                    "recommended_followup": "y" * 200,
                    "referenced_evidence_ids": [],
                }
            ]
            * 10,
        }
    )
    parsed = LLMFinancialReviewSchema.model_validate_json(
        clip_to_schema(raw, LLMFinancialReviewSchema)
    )
    assert len(parsed.overall_commentary) == 420
    assert len(parsed.observations) == 8
    assert len(parsed.observations[0].recommended_followup) == 120
    untouched = json.dumps({"overall_commentary": "fine", "observations": []})
    assert clip_to_schema(untouched, LLMFinancialReviewSchema) == untouched
