"""Explicit lightweight-only model allowlist and provider compatibility catalog.

Only explicitly approved low-cost models are eligible for selection.
Account-level availability is tracked separately from documentation & pricing metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

from app.llm.exceptions import (
    RetiredProviderError,
    UnsupportedModelError,
    UnsupportedProviderError,
)
from app.llm.schemas import LLMProviderName
from config.settings import GROQ_MODEL, RETIRED_LLM_PROVIDER

RECOMMENDED_GEMINI_DEV_MODEL = "gemini-3.1-flash-lite"


@dataclass(frozen=True)
class ModelSpec:
    """Metadata separating documentation/pricing verification from account availability."""

    provider: str
    model_id: str
    display_name: str
    is_lightweight_allowed: bool = True
    is_reasoning_model: bool = False
    supports_structured_output: bool = True
    supports_tool_calling: bool = True
    free_tier_eligible: bool = False
    input_cost_per_1m_usd: Optional[float] = None
    output_cost_per_1m_usd: Optional[float] = None
    max_context_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    advertised_tokens_per_second: Optional[int] = None
    published_free_rpm: Optional[int] = None
    published_free_rpd: Optional[int] = None
    published_free_tpm: Optional[int] = None
    published_free_tpd: Optional[int] = None
    verification_status: str = "doc_verified"
    account_availability_verified: bool = False
    notes: str = ""


_LIGHTWEIGHT_ALLOWLIST: Dict[str, ModelSpec] = {
    # Google Gemini API (ai.google.dev) — verified Dec 2026
    "gemini-3.1-flash-lite": ModelSpec(
        provider=LLMProviderName.GEMINI.value,
        model_id="gemini-3.1-flash-lite",
        display_name="Gemini 3.1 Flash-Lite",
        is_lightweight_allowed=True,
        is_reasoning_model=False,
        supports_structured_output=True,
        supports_tool_calling=True,
        free_tier_eligible=True,
        input_cost_per_1m_usd=0.25,
        output_cost_per_1m_usd=1.50,
        max_context_tokens=1_048_576,
        max_output_tokens=65_536,
        verification_status="doc_verified",
        account_availability_verified=False,
        notes=(
            "Recommended development model. Free-tier eligible in Google AI Studio "
            "(synthetic data only due to free-tier product-improvement terms)."
        ),
    ),
    # Google AI Studio pricing page, read 8 December 2026 (Standard tier).
    "gemini-3.5-flash-lite": ModelSpec(
        provider=LLMProviderName.GEMINI.value,
        model_id="gemini-3.5-flash-lite",
        display_name="Gemini 3.5 Flash-Lite",
        free_tier_eligible=True,
        input_cost_per_1m_usd=0.30,
        output_cost_per_1m_usd=2.50,
        verification_status="doc_verified",
        account_availability_verified=True,
        notes=(
            "Capacity fallback only: used on the same key when the primary Gemini "
            "model answers HTTP 503. Answered during the Dec 2026 live run."
        ),
    ),
    # GroqCloud public catalog, reviewed 7 December 2026. Estimates use uncached rates.
    GROQ_MODEL: ModelSpec(
        provider=LLMProviderName.GROQ.value,
        model_id=GROQ_MODEL,
        display_name="GPT-OSS 20B",
        is_reasoning_model=True,
        free_tier_eligible=True,
        input_cost_per_1m_usd=0.17,
        output_cost_per_1m_usd=0.36,
        max_context_tokens=131_072,
        max_output_tokens=65_536,
        advertised_tokens_per_second=1000,
        published_free_rpm=30,
        published_free_rpd=1000,
        published_free_tpm=8000,
        published_free_tpd=200_000,
        notes="Structured output supported. Account availability and quotas are unverified.",
    ),
}

_HISTORICAL_MODELS = {
    "grok-4.20-0309-non-reasoning": ModelSpec(
        provider=RETIRED_LLM_PROVIDER,
        model_id="grok-4.20-0309-non-reasoning",
        display_name="Grok 4.20 (Non-Reasoning)",
        is_lightweight_allowed=False,
        is_reasoning_model=False,
        supports_structured_output=True,
        supports_tool_calling=True,
        free_tier_eligible=False,
        input_cost_per_1m_usd=1.25,
        output_cost_per_1m_usd=2.50,
        max_context_tokens=1_000_000,
        verification_status="doc_verified",
        account_availability_verified=False,
        notes="Retired provider. Historical pricing and attribution only.",
    ),
}


class ModelRegistry:
    """Explicit lightweight-only model allowlist rejecting all unapproved/large models."""

    def __init__(self, models: Optional[Dict[str, ModelSpec]] = None) -> None:
        self._models: Dict[str, ModelSpec] = dict(models or _LIGHTWEIGHT_ALLOWLIST)

    def normalize_provider(self, provider: Optional[str]) -> str:
        """Validate and normalize provider identifier."""
        cleaned = (provider or "").strip().lower()
        if cleaned == RETIRED_LLM_PROVIDER:
            raise RetiredProviderError()
        if cleaned not in {p.value for p in LLMProviderName}:
            raise UnsupportedProviderError(provider)
        return cleaned

    def list_models(self, provider: Optional[str] = None) -> List[ModelSpec]:
        """Return approved lightweight models, optionally filtered by provider."""
        if provider is None:
            return [m for m in self._models.values() if m.is_lightweight_allowed]
        norm_p = self.normalize_provider(provider)
        return [
            spec
            for spec in self._models.values()
            if spec.provider == norm_p and spec.is_lightweight_allowed
        ]

    def get_model_spec(self, model_id: Optional[str]) -> Optional[ModelSpec]:
        """Look up active or historical model metadata."""
        if not model_id:
            return None
        return self._models.get(model_id.strip()) or _HISTORICAL_MODELS.get(
            model_id.strip()
        )

    def validate_model(self, provider: str, model: Optional[str]) -> str:
        """Strictly validate that model is in the approved lightweight allowlist for provider."""
        norm_provider = self.normalize_provider(provider)
        clean_model = (model or "").strip()
        if not clean_model:
            raise UnsupportedModelError(
                norm_provider,
                model,
                f"No model configured for provider '{norm_provider}'. Configure an approved lightweight model.",
            )

        spec = self._models.get(clean_model)
        if spec is None or not spec.is_lightweight_allowed:
            allowed_ids = [m.model_id for m in self.list_models(norm_provider)]
            raise UnsupportedModelError(
                norm_provider,
                clean_model,
                f"Model '{clean_model}' is not in the approved lightweight-model allowlist for '{norm_provider}'. "
                f"Approved models: {allowed_ids}. Unapproved models are blocked.",
            )

        if spec.provider != norm_provider:
            raise UnsupportedModelError(
                norm_provider,
                clean_model,
                f"Model '{clean_model}' belongs to provider '{spec.provider}', not '{norm_provider}'.",
            )

        return clean_model

    def estimate_cost_usd(
        self, model_id: str, input_tokens: Optional[int], output_tokens: Optional[int]
    ) -> Optional[float]:
        """Return estimated USD cost from catalog pricing, or None if pricing/tokens unavailable."""
        if input_tokens is None or output_tokens is None:
            return None
        spec = self.get_model_spec(model_id)
        if (
            spec is None
            or spec.input_cost_per_1m_usd is None
            or spec.output_cost_per_1m_usd is None
        ):
            return None
        return (
            (max(0, input_tokens) * spec.input_cost_per_1m_usd)
            + (max(0, output_tokens) * spec.output_cost_per_1m_usd)
        ) / 1_000_000.0
