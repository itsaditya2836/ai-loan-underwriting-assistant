"""Explicit Gemini credential selection through the existing provider manager."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.genai import errors
from pydantic import ValidationError

from app.llm import LLMErrorCode, ProviderManager, gemini_provider
from config.settings import Settings

PRIMARY = "synthetic-gemini-primary-credential"
SECOND = "synthetic-gemini-backup-two-credential"
THIRD = "synthetic-gemini-backup-three-credential"


@pytest.fixture(autouse=True)
def clean_credentials(monkeypatch):
    for name in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEY_2",
        "GEMINI_API_KEY_3",
        "GEMINI_CREDENTIAL_SLOT",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sdk(monkeypatch):
    client = MagicMock()
    client.models.generate_content.return_value = SimpleNamespace(
        text="Synthetic answer", usage_metadata=None
    )
    constructor = MagicMock(return_value=client)
    monkeypatch.setattr(gemini_provider.genai, "Client", constructor)
    return constructor, client


def settings(**kwargs):
    return Settings(
        _env_file=None,
        default_llm_provider="gemini",
        gemini_enabled=kwargs.pop("gemini_enabled", True),
        groq_enabled=False,
        llm_fallback_enabled=False,
        llm_max_retries=0,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("slot", "backups", "expected"),
    [
        (None, False, PRIMARY),
        (None, True, PRIMARY),
        ("2", True, SECOND),
        ("3", True, THIRD),
    ],
)
def test_selected_credential_is_the_only_key_supplied_to_sdk(
    monkeypatch, tmp_path, sdk, slot, backups, expected
):
    monkeypatch.setenv("GEMINI_API_KEY", PRIMARY)
    if backups:
        monkeypatch.setenv("GEMINI_API_KEY_2", SECOND)
        monkeypatch.setenv("GEMINI_API_KEY_3", THIRD)
    if slot is not None:
        monkeypatch.setenv("GEMINI_CREDENTIAL_SLOT", slot)
    config = settings()
    result = ProviderManager(
        config, budget_db_path=str(tmp_path / "budget.db")
    ).generate_text("Synthetic prompt", application_id="SYNTHETIC")
    assert result.success
    constructor, client = sdk
    assert constructor.call_count == client.models.generate_content.call_count == 1
    assert constructor.call_args.kwargs["api_key"] == expected
    for key in (PRIMARY, SECOND, THIRD):
        assert key not in repr(config)
        assert key not in config.model_dump_json()


@pytest.mark.parametrize(
    ("enabled", "expected_error", "health"),
    [
        (True, LLMErrorCode.MISSING_API_KEY, "UNAVAILABLE"),
        (False, LLMErrorCode.PROVIDER_DISABLED, "DISABLED"),
    ],
)
def test_missing_selected_slot_and_disabled_provider_never_initialize_sdk(
    sdk, enabled, expected_error, health
):
    manager = ProviderManager(
        settings(
            gemini_api_key=PRIMARY, gemini_credential_slot="2", gemini_enabled=enabled
        ),
        use_persistent_budget=False,
    )
    assert manager.generate_text("Synthetic prompt").error_code == expected_error.value
    assert manager.check_provider_health("gemini").status == health
    sdk[0].assert_not_called()


def test_invalid_credential_slot_is_rejected(monkeypatch):
    monkeypatch.setenv("GEMINI_CREDENTIAL_SLOT", "5")
    with pytest.raises(ValidationError, match="gemini_credential_slot"):
        settings()


def test_settings_validation_error_omits_configured_credentials():
    with pytest.raises(ValidationError) as caught:
        Settings(
            _env_file=None,
            default_llm_provider="gemini",
            gemini_api_key=PRIMARY,
            gemini_api_key_2=SECOND,
            gemini_api_key_3=THIRD,
            llm_fallback_enabled=True,
            llm_fallback_provider="gemini",
        )
    assert "distinct model" in str(caught.value)
    for key in (PRIMARY, SECOND, THIRD):
        assert key not in str(caught.value) + repr(caught.value.errors())


@pytest.mark.parametrize(
    ("status", "expected", "rotation"),
    [
        (401, LLMErrorCode.INVALID_API_KEY, True),
        (429, LLMErrorCode.RATE_LIMIT, False),
    ],
)
def test_provider_error_keeps_selected_key_and_omits_secret_body(
    tmp_path, sdk, caplog, status, expected, rotation
):
    constructor, client = sdk
    client.models.generate_content.side_effect = errors.APIError(
        status, {"error": {"message": f"Rejected: {PRIMARY}, {SECOND}, {THIRD}"}}
    )
    config = settings(
        gemini_api_key=PRIMARY,
        gemini_api_key_2=SECOND,
        gemini_api_key_3=THIRD,
        gemini_credential_slot="2",
        gemini_key_rotation_enabled=rotation,
    )
    manager = ProviderManager(config, budget_db_path=str(tmp_path / "budget.db"))
    result = manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    assert result.error_code == expected.value
    assert constructor.call_count == client.models.generate_content.call_count == 1
    assert constructor.call_args.kwargs["api_key"] == SECOND
    assert manager.get_case_budget_summary("SYNTHETIC")["active_calls"] == 1
    health = manager.get_integration_summary()
    for key in (PRIMARY, SECOND, THIRD):
        assert key not in caplog.text + result.model_dump_json() + repr(health)
        assert key not in repr(manager.telemetry.list_records())


def test_budget_and_usage_persist_across_slots_and_run_ids(tmp_path, sdk):
    constructor, client = sdk
    client.models.generate_content.return_value.usage_metadata = SimpleNamespace(
        prompt_token_count=17, candidates_token_count=12, total_token_count=29
    )
    db_path = str(tmp_path / "budget.db")
    config = settings(
        gemini_api_key=PRIMARY,
        gemini_api_key_2=SECOND,
        gemini_api_key_3=THIRD,
        llm_max_calls_per_case=2,
    )
    for slot in ("1", "2", "3"):
        manager = ProviderManager(
            config.model_copy(update={"gemini_credential_slot": slot}),
            budget_db_path=db_path,
        )
        result = manager.generate_text(
            "Synthetic prompt", application_id="SYNTHETIC", run_id=slot
        )
        if slot != "3":
            assert result.success
        else:
            assert result.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value

    # Client construction itself does not dispatch a generation.
    assert [call.kwargs["api_key"] for call in constructor.call_args_list] == [
        PRIMARY,
        SECOND,
        THIRD,
    ]
    assert client.models.generate_content.call_count == 2
    summary = manager.get_case_budget_summary("SYNTHETIC")
    assert summary["active_calls"] == 2
    assert summary["committed_total_usd"] > 0
    assert [row["actual_total_tokens"] for row in summary["reservations"]] == [29, 29]
    for key in (PRIMARY, SECOND, THIRD):
        assert key not in repr(summary)
        assert key.encode() not in (tmp_path / "budget.db").read_bytes()


def test_rate_limited_key_rotates_through_every_slot_then_cools_down(tmp_path, sdk):
    constructor, client = sdk
    client.models.generate_content.side_effect = errors.APIError(
        429, {"error": {"message": "Quota exceeded"}}
    )
    config = settings(
        gemini_api_key=PRIMARY,
        gemini_api_key_2=SECOND,
        gemini_api_key_3=THIRD,
        gemini_credential_slot="2",
    )
    manager = ProviderManager(config, budget_db_path=str(tmp_path / "budget.db"))
    result = manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    assert result.error_code == LLMErrorCode.RATE_LIMIT.value
    used = [call.kwargs["api_key"] for call in constructor.call_args_list]
    assert used == [SECOND, THIRD, PRIMARY]
    assert result.key_rotations == 2 and result.credential_slot == "1"
    assert manager.get_case_budget_summary("SYNTHETIC")["active_calls"] == 3


def test_rotation_uses_next_key_and_remembers_it(tmp_path, sdk):
    constructor, client = sdk
    ok = client.models.generate_content.return_value
    client.models.generate_content.side_effect = [
        errors.APIError(429, {"error": {"message": "Quota exceeded"}}),
        ok,
        ok,
    ]
    config = settings(gemini_api_key=PRIMARY, gemini_api_key_2=SECOND)
    manager = ProviderManager(config, budget_db_path=str(tmp_path / "budget.db"))
    first = manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    assert first.success and first.credential_slot == "2" and first.key_rotations == 1
    second = manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    assert second.success and second.credential_slot == "2"
    assert second.key_rotations == 0
    assert client.models.generate_content.call_count == 3


def test_fourth_key_slot_is_supported(sdk):
    constructor, _client = sdk
    manager = ProviderManager(
        settings(gemini_api_key_4=PRIMARY, gemini_credential_slot="4"),
        use_persistent_budget=False,
    )
    assert manager.generate_text("Synthetic prompt").success
    assert constructor.call_args.kwargs["api_key"] == PRIMARY
