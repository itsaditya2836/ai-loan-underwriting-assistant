"""Gemini structured validation diagnostics and paid-attempt accounting."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.agents.extraction_eval_agent import (
    ExtractionFindingCategory,
    LLMExtractionReviewSchema,
)
from app.llm import GeminiProvider, LLMGenerationRequest, ProviderManager
from config.settings import Settings

MODEL = "gemini-3.1-flash-lite"
CANARY = "synthetic-credential-never-log-xyz"
VALID = '{"overall_assessment":"Synthetic review","field_notes":[]}'


class ExtractionEnumProbe(LLMExtractionReviewSchema):
    """Exercise enum diagnostics without adding an enum to the production DTO."""

    category: ExtractionFindingCategory


@pytest.mark.parametrize(
    ("raw", "reason", "schema", "stage", "category", "path"),
    [
        (VALID, "STOP", LLMExtractionReviewSchema, None, None, None),
        (
            "{}",
            "STOP",
            LLMExtractionReviewSchema,
            "schema_validation",
            "missing_required",
            "$.overall_assessment",
        ),
        (
            json.dumps({"overall_assessment": "review", CANARY: CANARY}),
            "STOP",
            LLMExtractionReviewSchema,
            "schema_validation",
            "unexpected_property",
            "$",
        ),
        (
            json.dumps(
                {
                    "overall_assessment": "review",
                    "field_notes": [
                        {
                            "field_id": "salary",
                            "contextual_explanation": None,
                            "suggested_next_action": "review",
                            CANARY: "value",
                        }
                    ],
                }
            ),
            "STOP",
            LLMExtractionReviewSchema,
            "schema_validation",
            "invalid_string",
            "$.field_notes[].contextual_explanation",
        ),
        (
            '{"overall_assessment":"review","field_notes":[false]}',
            "STOP",
            LLMExtractionReviewSchema,
            "schema_validation",
            "invalid_object",
            "$.field_notes[]",
        ),
        (
            '{"overall_assessment":"review","category":"bogus"}',
            "STOP",
            ExtractionEnumProbe,
            "schema_validation",
            "invalid_enum",
            "$.category",
        ),
        (
            "not json " + CANARY,
            "STOP",
            LLMExtractionReviewSchema,
            "json_parsing",
            "invalid_json",
            "$",
        ),
        (
            '{"overall_assessment":"partial',
            "STOP",
            LLMExtractionReviewSchema,
            "json_parsing",
            "invalid_json",
            "$",
        ),
        (
            '{"overall_assessment":"partial',
            "MAX_TOKENS",
            LLMExtractionReviewSchema,
            "output_truncated",
            None,
            None,
        ),
        (
            VALID,
            "MAX_TOKENS",
            LLMExtractionReviewSchema,
            "output_truncated",
            None,
            None,
        ),
        ("", "SAFETY", LLMExtractionReviewSchema, "empty_response", None, None),
    ],
)
def test_structured_diagnostics_and_usage(
    tmp_path, caplog, raw, reason, schema, stage, category, path
):
    sdk = MagicMock()
    sdk.models.generate_content.return_value = SimpleNamespace(
        text=raw,
        model_version=MODEL,
        candidates=[SimpleNamespace(finish_reason=reason)],
        usage_metadata=SimpleNamespace(
            prompt_token_count=120,
            candidates_token_count=40,
            thoughts_token_count=10,
            total_token_count=170,
        ),
    )
    alternate = MagicMock()
    settings = Settings(
        _env_file=None,
        gemini_enabled=True,
        gemini_model=MODEL,
        default_llm_provider="gemini",
        gemini_api_key=CANARY,
        gemini_api_key_2="synthetic-backup-unused",
        gemini_credential_slot="1",
        groq_enabled=True,
        groq_model="openai/gpt-oss-20b",
        llm_fallback_enabled=True,
        llm_fallback_provider="groq",
        llm_max_retries=1,
    )
    manager = ProviderManager(
        settings,
        budget_db_path=str(tmp_path / "budget.db"),
        adapter_factories={
            "gemini": lambda _p, m, t: GeminiProvider(
                api_key=settings.selected_gemini_api_key(),
                model_name=m,
                timeout_seconds=t,
                client=sdk,
            ),
            "groq": alternate,
        },
    )
    response = manager.generate(
        LLMGenerationRequest(
            prompt="Synthetic evidence only",
            response_schema=schema,
            application_id="SYNTHETIC",
            max_tokens=450,
        )
    )
    assert response.success is (stage is None)
    assert response.returned_model == MODEL and response.finish_reason == reason
    assert response.output_truncated is (reason == "MAX_TOKENS")
    assert (
        response.input_tokens,
        response.output_tokens,
        response.thinking_tokens,
        response.total_tokens,
    ) == (120, 50, 10, 170)
    assert response.cost_basis == "PROVIDER_REPORTED_TOKENS"
    assert response.estimated_cost_usd == pytest.approx(0.000105)
    assert sdk.models.generate_content.call_count == 1
    alternate.assert_not_called()
    budget = manager.get_case_budget_summary("SYNTHETIC")
    assert budget["active_calls"] == 1
    (reservation,) = budget["reservations"]
    assert reservation["status"] == ("SETTLED" if stage is None else "FAILED")
    assert reservation["actual_total_tokens"] == 170
    if stage is not None:
        assert response.structured_output is None and response.content is None
        diagnostic = response.validation_diagnostic
        assert diagnostic.stage == stage and diagnostic.error_count >= 1
        if category is not None:
            assert (category, path) in {
                (issue.category, issue.field_path) for issue in diagnostic.issues
            }
    (telemetry,) = manager.telemetry.list_records()
    assert telemetry.validation_diagnostic == response.validation_diagnostic
    assert (
        CANARY
        not in caplog.text
        + telemetry.model_dump_json()
        + response.model_dump_json()
        + repr(budget)
    )
    assert b"not json" not in (tmp_path / "budget.db").read_bytes()


def test_invalid_json_without_usage_retains_reservation(tmp_path):
    sdk = MagicMock()
    sdk.models.generate_content.return_value = SimpleNamespace(
        text='{"overall_assessment":', usage_metadata=None
    )
    manager = ProviderManager(
        Settings(
            _env_file=None,
            gemini_enabled=True,
            gemini_model=MODEL,
            default_llm_provider="gemini",
            llm_fallback_enabled=False,
        ),
        budget_db_path=str(tmp_path / "budget.db"),
        adapter_factories={
            "gemini": lambda _p, m, t: GeminiProvider(
                api_key=None, model_name=m, timeout_seconds=t, client=sdk
            )
        },
    )
    response = manager.generate_structured(
        "Synthetic evidence",
        response_schema=LLMExtractionReviewSchema,
        application_id="SYNTHETIC",
        max_tokens=450,
    )
    summary = manager.get_case_budget_summary("SYNTHETIC")
    (row,) = summary["reservations"]
    assert not response.success and not response.output_truncated
    assert response.total_tokens is None
    assert response.cost_basis == "WORST_CASE_ESTIMATE"
    assert summary["active_calls"] == 1
    assert (
        row["status"] == "FAILED"
        and row["reserved_cost_usd"] == row["settled_cost_usd"]
    )
