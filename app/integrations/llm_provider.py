"""LLM narrative reasoning provider interface and disabled local adapter."""

from __future__ import annotations

from abc import abstractmethod
from typing import Any, Dict

from app.integrations.base import (
    ExternalServiceAdapter,
    IntegrationHealth,
    IntegrationResult,
    IntegrationStatus,
)
from app.llm.provider_manager import ProviderManager
from app.llm.schemas import LLMProviderName
from config.settings import get_settings


class LLMReasoningProvider(ExternalServiceAdapter):
    """Interface for optional external LLM explanation/summarization integrations."""

    service_name = "llm_reasoning"
    category = "generative_ai"

    @abstractmethod
    def summarize_case(self, case_context: Dict[str, Any]) -> IntegrationResult:
        """Produce a supplementary narrative summary without overriding policy decisions."""


class DisabledLocalLLMProvider(LLMReasoningProvider):
    """Safe local adapter preserving deterministic underwriting boundaries."""

    def health_check(self) -> IntegrationHealth:
        settings = get_settings()
        has_key = settings.has_gemini_api_key()
        return IntegrationHealth(
            service_name=self.service_name,
            category=self.category,
            status=(
                IntegrationStatus.CONFIGURED if has_key else IntegrationStatus.DISABLED
            ),
            mode="deterministic_local",
            credentials_configured=has_key,
            details=(
                "GEMINI_API_KEY detected in environment (runtime calls kept disabled; underwriting uses deterministic agents)."
                if has_key
                else "No GEMINI_API_KEY configured; deterministic local reasoning active."
            ),
        )

    def summarize_case(self, case_context: Dict[str, Any]) -> IntegrationResult:
        return IntegrationResult(
            service_name=self.service_name,
            status=IntegrationStatus.DISABLED,
            success=False,
            sandboxed=True,
            timed_out=False,
            payload={"keys_present": sorted(case_context.keys())},
            error="External LLM calls are disabled; deterministic local summary applies.",
        )


class MultiProviderLLMIntegrationAdapter(ExternalServiceAdapter):
    """Reports centralized Gemini + Groq readiness without triggering LLM generations."""

    service_name = "llm_reasoning"
    category = "generative_ai"

    def __init__(self, manager: ProviderManager | None = None) -> None:
        self._manager = manager

    def _get_manager(self) -> ProviderManager:
        return self._manager or ProviderManager(settings=get_settings())

    def health_check(self) -> IntegrationHealth:
        summary = self._get_manager().get_integration_summary(verify_connectivity=False)
        providers_meta = summary.get("providers", {})
        gemini_meta = providers_meta.get("gemini", {})
        groq_meta = providers_meta.get("groq", {})

        active_provider = summary.get("active_provider")
        active_model = summary.get("active_model")
        fallback_enabled = bool(summary.get("fallback_enabled", False))
        any_configured = bool(
            gemini_meta.get("configured") or groq_meta.get("configured")
        )
        active_meta = (
            providers_meta.get(str(active_provider), {}) if active_provider else {}
        )
        active_initialized = bool(active_meta.get("client_initialized", False))

        if summary.get("configuration_error"):
            status = IntegrationStatus.UNAVAILABLE
            mode = "provider_retired"
        elif summary["provider_profile"] == "mixed":
            status = (
                IntegrationStatus.CONFIGURED
                if summary["profile_ready"]
                else IntegrationStatus.UNAVAILABLE
            )
            mode = "mixed_provider_profile"
        elif active_provider and active_initialized:
            status = IntegrationStatus.CONFIGURED
            mode = f"provider_{active_provider}"
        elif any_configured:
            status = IntegrationStatus.CONFIGURED
            mode = "dual_provider_foundation"
        else:
            status = IntegrationStatus.DISABLED
            mode = "unconfigured"

        details = (
            f"Provider profile {summary['provider_profile']}. "
            f"Default route {active_provider or 'assigned by specialist'} "
            f"(model: {active_model or 'unset'}); "
            f"Gemini configured={bool(gemini_meta.get('configured'))}, "
            f"Groq configured={bool(groq_meta.get('configured'))}, "
            f"fallback_enabled={fallback_enabled}, "
            f"client_initialized={active_initialized}, "
            "connectivity_verified=False."
        )
        if summary.get("configuration_error"):
            details += " Grok is retired. Select an active provider explicitly."

        return IntegrationHealth(
            service_name=self.service_name,
            category=self.category,
            status=status,
            mode=mode,
            credentials_configured=any_configured,
            details=details,
            metadata=summary,
        )


class IndividualLLMProviderHealthAdapter(ExternalServiceAdapter):
    """Per-provider integration health reporter for Gemini or Groq."""

    category = "generative_ai"

    def __init__(
        self, provider_name: str, manager: ProviderManager | None = None
    ) -> None:
        self._provider_name = provider_name
        self.service_name = f"llm_{provider_name}"
        self._manager = manager

    def health_check(self) -> IntegrationHealth:
        mgr = self._manager or ProviderManager(settings=get_settings())
        health = mgr.check_provider_health(
            self._provider_name, verify_connectivity=False
        )
        status_map = {
            "CONFIGURED": IntegrationStatus.CONFIGURED,
            "DISABLED": IntegrationStatus.DISABLED,
            "UNAVAILABLE": IntegrationStatus.UNAVAILABLE,
        }
        return IntegrationHealth(
            service_name=self.service_name,
            category=self.category,
            status=status_map.get(health.status, IntegrationStatus.DISABLED),
            mode=(
                f"{LLMProviderName(self._provider_name).value}_adapter"
                if health.configured
                else "unconfigured"
            ),
            credentials_configured=health.configured,
            details=health.details,
            metadata=health.model_dump(mode="json"),
        )
