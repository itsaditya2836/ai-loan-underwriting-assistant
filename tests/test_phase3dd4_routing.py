"""Provider profile, persistent budget and checkpoint routing regressions."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.financial_agent import FinancialAnalysisAgent
from app.llm import LLMGenerationRequest, ProviderManager
from app.llm.exceptions import LLMErrorCode
from app.llm.schemas import SpecialistProviderRoute
from app.orchestration import UnderwritingWorkflowService
from app.orchestration.langgraph_workflow import LangGraphUnderwritingOrchestrator
from config.settings import GEMINI_MODEL, GROQ_MODEL, Settings
from tests.test_phase2d_langgraph import (
    _make_manager,
    _make_schema_aware_gemini_client,
    _make_schema_aware_groq_client,
    _make_settings,
    _sample_applicant,
    _seed_case_state,
)


@pytest.mark.parametrize(
    "profile,legacy_default,providers",
    [
        (None, "gemini", ["gemini"] * 6),
        (None, "groq", ["groq"] * 6),
        ("gemini_only", "groq", ["gemini"] * 6),
        ("groq_only", "gemini", ["groq"] * 6),
        ("mixed", "gemini", ["gemini"] * 2 + ["groq"] * 4),
    ],
)
def test_profiles_and_legacy_precedence(tmp_path, profile, legacy_default, providers):
    settings = Settings(
        _env_file=None,
        llm_provider_profile=profile,
        default_llm_provider=legacy_default,
        database_url=f"sqlite:///{tmp_path / 'budget.db'}",
    )
    manager = ProviderManager(settings)
    plan = manager.workflow_routing()
    assert plan.profile == profile
    assert "orchestrator" not in plan.specialists
    assert sorted(route.provider for route in plan.specialists.values()) == providers
    assert all(
        route.model == {"gemini": GEMINI_MODEL, "groq": GROQ_MODEL}[route.provider]
        for route in plan.specialists.values()
    )
    summary = manager.get_integration_summary()
    assert summary["provider_profile"] == (profile or "legacy")
    assert not summary["profile_ready"]
    assert set(summary["specialist_routes"]) == set(plan.specialists)


@pytest.mark.parametrize(
    "overrides",
    [
        {"llm_provider_profile": "unknown"},
        {"llm_provider_profile": "mixed", "llm_fallback_enabled": True},
        {"llm_provider_profile": "mixed", "default_llm_provider": "grok"},
        {"llm_provider_profile": "gemini_only", "gemini_model": GROQ_MODEL},
        {"llm_provider_profile": "groq_only", "groq_reasoning_effort": "medium"},
        {"llm_provider_profile": "mixed", "groq_model": GEMINI_MODEL},
    ],
)
def test_invalid_or_contradictory_profiles_rejected(overrides):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **overrides)


def test_mixed_profile_rejects_invalid_direct_specialist_overrides(tmp_path):
    settings = _make_settings(tmp_path, groq_enabled=True).model_copy(
        update={"llm_provider_profile": "mixed"}
    )
    gemini = _make_schema_aware_gemini_client()
    groq = _make_schema_aware_groq_client()
    manager = _make_manager(settings, gemini_client=gemini, groq_client=groq)
    case = _sample_applicant(applicant_id="APP-D4-INVALID-ROUTE")
    agent = FinancialAnalysisAgent(provider_manager=manager)
    contract = agent.build_input_contract(_seed_case_state(case))
    contract.execution_context = {"provider": "groq", "model": GROQ_MODEL}
    output = agent.run(contract)
    assert output.provider_metadata.error_code == LLMErrorCode.ROUTING_UNAVAILABLE.value
    assert output.provider_metadata.advisory_call.requested.provider == "gemini"
    assert (
        manager.routing_error(
            SpecialistProviderRoute(provider="groq", model=GEMINI_MODEL)
        )
        == LLMErrorCode.UNSUPPORTED_MODEL
    )
    gemini.models.generate_content.assert_not_called()
    groq.chat.completions.create.assert_not_called()
    assert manager.get_case_budget_summary(case.applicant_id)["active_calls"] == 0


@pytest.mark.parametrize(
    "setting,value,error",
    [
        ("gemini_enabled", False, LLMErrorCode.PROVIDER_DISABLED),
        ("groq_enabled", False, LLMErrorCode.PROVIDER_DISABLED),
        ("groq_api_key", None, LLMErrorCode.MISSING_API_KEY),
        ("gemini_api_key", None, LLMErrorCode.MISSING_API_KEY),
        (
            "gemini_api_key",
            "gsk_synthetic_wrong_provider",
            LLMErrorCode.INVALID_API_KEY,
        ),
    ],
)
def test_unavailable_mixed_routes_send_no_requests(tmp_path, setting, value, error):
    settings = _make_settings(tmp_path, groq_enabled=True).model_copy(
        update={
            "llm_provider_profile": "mixed",
            setting: value,
        }
    )
    gemini = _make_schema_aware_gemini_client()
    groq = _make_schema_aware_groq_client()
    manager = _make_manager(settings, gemini_client=gemini, groq_client=groq)
    service = UnderwritingWorkflowService(settings=settings, provider_manager=manager)
    case = _sample_applicant(applicant_id="APP-D4-UNAVAILABLE")
    try:
        result = service.start_workflow(
            application_id=case.applicant_id,
            applicant=case,
            initial_state=_seed_case_state(case),
            use_existing_documents=True,
            sync_legacy_projection=False,
        )
        assert result.interrupted and result.status == "awaiting_human_review"
        assert (
            result.case_state.decision_reasoning.final_loan_execution_authorized
            is False
        )
        assert not result.case_state.fraud_investigation.proof_of_fraud_claimed
        assert not manager.get_integration_summary()["profile_ready"]
        assert manager.get_case_budget_summary(case.applicant_id)["active_calls"] == 0
        history = service.get_execution_history(thread_id=result.thread_id)
        blocked = [
            row for row in history if row.get("provider_audit", {}).get("advisory")
        ]
        assert blocked and all(row["error_code"] == error.value for row in blocked)
        gemini.models.generate_content.assert_not_called()
        groq.chat.completions.create.assert_not_called()
    finally:
        service.shutdown()


def test_profile_changes_across_managers_share_original_budget(tmp_path):
    settings = _make_settings(tmp_path, groq_enabled=True, max_calls=2)
    case_id = "APP-D4-BUDGET"
    for index, (profile, provider) in enumerate(
        (("gemini_only", "gemini"), ("groq_only", "groq"))
    ):
        manager = _make_manager(
            settings.model_copy(update={"llm_provider_profile": profile})
        )
        route = manager.workflow_routing().specialists["financial_analysis"]
        response = manager.generate(
            LLMGenerationRequest(
                prompt="Synthetic workflow budget",
                provider_override=route.provider,
                model_override=route.model,
                application_id=case_id,
                run_id=f"run-{index}",
            )
        )
        assert response.success and response.provider == provider
    manager = _make_manager(
        settings.model_copy(update={"llm_provider_profile": "mixed"})
    )
    route = manager.workflow_routing().specialists["credit_risk"]
    blocked = manager.generate_text(
        "Synthetic",
        provider_override=route.provider,
        model_override=route.model,
        application_id=case_id,
        run_id="supplementary-run",
    )
    assert blocked.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    ledger = manager.get_case_budget_summary(case_id)
    assert ledger["active_calls"] == 2
    assert {row["provider"] for row in ledger["reservations"]} == {"gemini", "groq"}


@pytest.mark.parametrize("recovered_gemini_enabled", [True, False])
def test_recovery_uses_pinned_mixed_routes_after_config_changes(
    tmp_path,
    monkeypatch,
    recovered_gemini_enabled,
):
    settings = _make_settings(tmp_path, groq_enabled=True).model_copy(
        update={"llm_provider_profile": "mixed"}
    )
    case = _sample_applicant(applicant_id="APP-D4-RECOVERY")
    thread = "mixed-checkpoint"
    original = LangGraphUnderwritingOrchestrator._node_credit_risk

    def simulate_crash(self, state):
        raise RuntimeError("Synthetic crash at Credit Risk")

    with monkeypatch.context() as patch:
        patch.setattr(
            LangGraphUnderwritingOrchestrator, "_node_credit_risk", simulate_crash
        )
        service = UnderwritingWorkflowService(
            settings=settings, provider_manager=_make_manager(settings)
        )
        try:
            result = service.start_workflow(
                application_id=case.applicant_id,
                applicant=case,
                initial_state=_seed_case_state(case),
                thread_id=thread,
                use_existing_documents=True,
                sync_legacy_projection=False,
            )
            assert result.status == "failed"
            pinned = service.get_workflow_state(
                thread_id=thread
            ).workflow.provider_routing
            assert pinned.profile == "mixed"
        finally:
            service.shutdown()

    assert LangGraphUnderwritingOrchestrator._node_credit_risk is original
    changed = settings.model_copy(
        update={
            "llm_provider_profile": "groq_only",
            "gemini_enabled": recovered_gemini_enabled,
        }
    )
    gemini = _make_schema_aware_gemini_client()
    groq = _make_schema_aware_groq_client()
    active = _make_manager(changed, gemini_client=gemini, groq_client=groq)
    restarted = UnderwritingWorkflowService(settings=changed, provider_manager=active)
    try:
        recovered = restarted.recover_workflow(thread_id=thread)
        assert recovered.interrupted and recovered.status == "awaiting_human_review"
        assert recovered.case_state.workflow.provider_routing == pinned
        assert (
            recovered.case_state.decision_reasoning.final_loan_execution_authorized
            is False
        )
        rows = {
            row["agent_id"]: row
            for row in restarted.get_execution_history(thread_id=thread)
        }
        credit, decision = rows["credit_risk"], rows["underwriting_decision"]
        assert (
            credit["provider_audit"]["profile"]
            == decision["provider_audit"]["profile"]
            == "mixed"
        )
        assert credit["provider_audit"]["route"]["provider"] == "gemini"
        assert decision["provider_audit"]["route"]["provider"] == "groq"
        if recovered_gemini_enabled:
            gemini.models.generate_content.assert_called_once()
            groq.chat.completions.create.assert_called_once()
            assert credit["provider"] == "gemini" and decision["provider"] == "groq"
        else:
            gemini.models.generate_content.assert_not_called()
            groq.chat.completions.create.assert_not_called()
            assert credit["error_code"] == decision["error_code"] == "PROVIDER_DISABLED"
        if recovered_gemini_enabled:
            new_case = _sample_applicant(applicant_id="APP-D4-NEW-PROFILE")
            new_result = restarted.start_workflow(
                application_id=new_case.applicant_id,
                applicant=new_case,
                initial_state=_seed_case_state(new_case),
                use_existing_documents=True,
                sync_legacy_projection=False,
                thread_id="new-groq-checkpoint",
            )
            assert new_result.interrupted
            new_plan = new_result.case_state.workflow.provider_routing
            assert new_plan.profile == "groq_only"
            assert {route.provider for route in new_plan.specialists.values()} == {
                "groq"
            }
            new_ledger = active.get_case_budget_summary(new_case.applicant_id)
            assert new_ledger["active_calls"] > 0
            assert {row["provider"] for row in new_ledger["reservations"]} == {"groq"}
            gemini.models.generate_content.assert_called_once()
            assert (
                not new_result.case_state.decision_reasoning.final_loan_execution_authorized
            )
            assert not new_result.case_state.fraud_investigation.proof_of_fraud_claimed
    finally:
        restarted.shutdown()


def test_failed_advisory_with_unknown_usage_charges_next_profile(tmp_path):
    from types import SimpleNamespace

    from tests.test_phase2d_langgraph import _SyntheticCheck

    baseline = _make_settings(tmp_path, groq_enabled=True, max_calls=2).model_copy(
        update={
            "llm_provider_profile": "gemini_only",
            "gemini_credential_slot": "2",
            "gemini_api_key_2": "AIzaSyntheticSlotTwoOnly123456789",
        }
    )
    gemini = _make_schema_aware_gemini_client()
    gemini.models.generate_content.side_effect = None
    gemini.models.generate_content.return_value = SimpleNamespace(
        text="{not valid JSON", usage_metadata=None
    )
    groq = _make_schema_aware_groq_client()
    first = _make_manager(baseline, gemini_client=gemini, groq_client=groq)
    case_id = "APP-D4-FAILED-PROFILE"
    request = LLMGenerationRequest(
        prompt="Summarize synthetic financial evidence.",
        response_schema=_SyntheticCheck,
        application_id=case_id,
        run_id="original",
        request_id="original-attempt",
        max_tokens=100,
    )
    assert first.workflow_routing().gemini_credential_slot == "2"
    failed = first.generate(request)
    assert not failed.success and failed.provider == "gemini"
    assert failed.error_code == LLMErrorCode.STRUCTURED_OUTPUT_VALIDATION_ERROR.value
    assert failed.reservation_status == "FAILED"
    assert failed.cost_basis == "WORST_CASE_ESTIMATE"
    assert failed.input_tokens is None and failed.output_tokens is None
    (first_row,) = first.get_case_budget_summary(case_id)["reservations"]
    assert first_row["settled_cost_usd"] == first_row["reserved_cost_usd"] > 0
    gemini.models.generate_content.assert_called_once()
    groq.chat.completions.create.assert_not_called()

    restart = _make_manager(
        baseline.model_copy(update={"llm_provider_profile": "groq_only"}),
        groq_client=groq,
    )
    assert restart.get_case_budget_summary(case_id)["reservations"] == [first_row]
    route = restart.workflow_routing().specialists["financial_analysis"]
    route_params = {"provider_override": route.provider, "model_override": route.model}
    repeated = restart.generate(request.model_copy(update=route_params))
    assert repeated.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    groq.chat.completions.create.assert_not_called()
    resumed = restart.generate(
        request.model_copy(
            update={
                **route_params,
                "run_id": "new-run",
                "request_id": "different-attempt",
            }
        )
    )
    assert resumed.success and resumed.provider == "groq"
    assert (
        resumed.reservation_status == "SETTLED"
        and resumed.cost_basis == "PROVIDER_REPORTED_TOKENS"
    )
    assert (resumed.input_tokens, resumed.output_tokens) == (30, 15)
    groq.chat.completions.create.assert_called_once()

    for profile in ("mixed", None):
        next_client = _make_schema_aware_groq_client()
        manager = _make_manager(
            baseline.model_copy(update={"llm_provider_profile": profile}),
            groq_client=next_client,
        )
        blocked = manager.generate(
            request.model_copy(
                update={
                    **route_params,
                    "request_id": f"exhausted-{profile}",
                }
            )
        )
        assert blocked.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
        next_client.chat.completions.create.assert_not_called()
        ledger = manager.get_case_budget_summary(case_id)
        assert ledger["active_calls"] == 2 and ledger["reserved_open_usd"] == 0
        assert [(r["provider"], r["status"]) for r in ledger["reservations"]] == [
            ("gemini", "FAILED"),
            ("groq", "SETTLED"),
        ]
        assert ledger["reservations"][0] == first_row
        assert ledger["committed_total_usd"] == pytest.approx(
            first_row["reserved_cost_usd"] + resumed.estimated_cost_usd, abs=1e-8
        )


def test_budget_database_write_failure_never_dispatches(tmp_path, monkeypatch):
    import sqlite3

    settings = _make_settings(tmp_path)
    gemini = _make_schema_aware_gemini_client()
    manager = _make_manager(settings, gemini_client=gemini)

    def fail_reservation(**_kwargs):
        raise sqlite3.OperationalError("simulated budget storage failure")

    monkeypatch.setattr("app.llm.provider_manager.reserve_llm_budget", fail_reservation)
    failed = manager.generate_text("synthetic", application_id="APP-BUDGET-WRITE")
    assert failed.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    assert failed.error_message == "The SQLite budget ledger is unavailable."
    assert failed.reservation_id is None
    assert manager.get_case_budget_summary("APP-BUDGET-WRITE")["reservations"] == []
    gemini.models.generate_content.assert_not_called()


def test_failed_structured_financial_advice_preserves_deterministic_profile(tmp_path):
    from types import SimpleNamespace

    settings = _make_settings(tmp_path).model_copy(
        update={"llm_provider_profile": "gemini_only"}
    )
    gemini = _make_schema_aware_gemini_client()
    gemini.models.generate_content.side_effect = None
    gemini.models.generate_content.return_value = SimpleNamespace(
        text='{"observations": "invalid"}', usage_metadata=None
    )
    manager = _make_manager(settings, gemini_client=gemini)
    applicant = _sample_applicant(applicant_id="APP-D4-FINANCIAL-FAILURE")
    state = _seed_case_state(applicant, low_confidence_salary=True)
    deterministic = FinancialAnalysisAgent(enable_llm=False)
    expected = deterministic.run(deterministic.build_input_contract(state))

    advisory = FinancialAnalysisAgent(provider_manager=manager, enable_llm=True)
    observed = advisory.run(advisory.build_input_contract(state))
    for key in ("income_details", "emi_obligations", "calculated_financial_ratios"):
        assert observed.findings[key] == expected.findings[key]
    scenario = observed.findings["affordability_results"]["stressed_income_scenario"]
    expected_scenario = expected.findings["affordability_results"][
        "stressed_income_scenario"
    ]
    assert {key: value for key, value in scenario.items() if key != "evidence_ids"} == {
        key: value for key, value in expected_scenario.items() if key != "evidence_ids"
    }
    assert set(scenario["evidence_ids"]) <= {
        ref.evidence_id for ref in observed.evidence_references
    }
    assert all(
        finding["origin"] == "DETERMINISTIC"
        for finding in observed.findings["findings"]
    )
    assert observed.findings["llm_financial_commentary"] is None
    assert observed.findings["human_review_required"] is True
    assert observed.provider_metadata is not None
    assert observed.provider_metadata.advisory_call.degraded
    assert (
        observed.provider_metadata.error_code
        == LLMErrorCode.STRUCTURED_OUTPUT_VALIDATION_ERROR.value
    )
    (reservation,) = manager.get_case_budget_summary(applicant.applicant_id)[
        "reservations"
    ]
    assert (
        reservation["status"] == "FAILED"
        and reservation["cost_basis"] == "WORST_CASE_ESTIMATE"
    )
    gemini.models.generate_content.assert_called_once()
