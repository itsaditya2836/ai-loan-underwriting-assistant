"""Centralized LLM Provider Manager enforcing precedence, retries, fallback, and telemetry."""

from __future__ import annotations

import math
import random
import sqlite3
import time
from datetime import datetime, timezone
from threading import Lock, local
from typing import Callable, Dict, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from app.database.workflow_store import (
    BudgetConstraintViolationError,
    get_case_budget_summary,
    get_workflow_thread_by_run_id,
    reserve_llm_budget,
    resolve_sqlite_db_path,
    settle_llm_budget,
)
from app.llm.base import BaseLLMProvider, describe_validation_error
from app.llm.exceptions import (
    CostLimitExceededError,
    InvalidAPIKeyError,
    LLMErrorCode,
    LLMProviderError,
    MissingAPIKeyError,
    ProviderDisabledError,
    RetiredProviderError,
    StructuredOutputValidationError,
    UnsupportedModelError,
    UnsupportedProviderError,
    scrub_sensitive_text,
)
from app.llm.gemini_provider import GeminiProvider
from app.llm.groq_provider import GroqProvider
from app.llm.groq_schema import build_groq_strict_schema
from app.llm.model_registry import ModelRegistry
from app.llm.schemas import (
    LLMGenerationRequest,
    LLMGenerationResponse,
    LLMProviderHealth,
    LLMProviderName,
    LLMUsageMetadata,
    SpecialistProviderRoute,
    WorkflowProviderRouting,
)
from app.llm.telemetry import LLMTelemetryRecord, LLMTelemetryRecorder
from app.schemas.persistence import BudgetReservationRecord, BudgetReservationStatus
from app.utils.helpers import get_logger
from config.settings import RETIRED_LLM_PROVIDER, Settings, get_settings

logger = get_logger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)
AdapterFactory = Callable[[str, str, float], BaseLLMProvider]


class ProviderManager:
    """Single centralized gateway for Gemini and Groq access across the platform."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        registry: Optional[ModelRegistry] = None,
        telemetry: Optional[LLMTelemetryRecorder] = None,
        adapter_factories: Optional[Dict[str, AdapterFactory]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        budget_db_path: Optional[str] = None,
        use_persistent_budget: Optional[bool] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.registry = registry or ModelRegistry()
        self.telemetry = telemetry or LLMTelemetryRecorder()
        self._sleep = sleep_fn or time.sleep
        self._adapter_cache: Dict[
            tuple[str, str, float, Optional[str]], BaseLLMProvider
        ] = {}
        self._case_lock = Lock()
        self._slot_lock = Lock()
        self._slot_cooldown_until: Dict[str, float] = {}
        self._preferred_gemini_slot: Optional[str] = None
        # Gemini models that just failed for capacity (503 or timeout). Capacity
        # is per model, so while one cools down, later specialists in the same
        # workflow go straight to the sibling capacity model instead of paying
        # another timeout and two budget attempts on a model that is overloaded.
        self._model_cooldown_until: Dict[str, float] = {}
        self._factory_context = local()
        self._case_call_counts: Dict[str, int] = {}
        self._case_estimated_costs: Dict[str, float] = {}
        self._budget_db_path: Optional[str] = None
        if use_persistent_budget is not False:
            if budget_db_path is not None:
                self._budget_db_path = budget_db_path
            elif self.settings.database_url.startswith("sqlite"):
                self._budget_db_path = resolve_sqlite_db_path(settings=self.settings)
        self._factories: Dict[str, AdapterFactory] = adapter_factories or {
            LLMProviderName.GEMINI.value: self._default_gemini_factory,
            LLMProviderName.GROQ.value: self._default_groq_factory,
        }

    def _default_gemini_factory(
        self, _provider: str, model: str, timeout: float
    ) -> BaseLLMProvider:
        slot = (
            getattr(self._factory_context, "gemini_slot", None)
            or self.settings.gemini_credential_slot
        )
        if self._gemini_credential_error(slot) == LLMErrorCode.INVALID_API_KEY:
            raise InvalidAPIKeyError(
                "gemini", "A separate Gemini credential is required."
            )
        return GeminiProvider(
            api_key=self.settings.gemini_api_key_for_slot(slot),
            model_name=model,
            timeout_seconds=timeout,
        )

    def _default_groq_factory(
        self, _provider: str, model: str, timeout: float
    ) -> BaseLLMProvider:
        key = (self.settings.groq_api_key or "").strip()
        if self._groq_credential_error() == LLMErrorCode.INVALID_API_KEY:
            raise InvalidAPIKeyError("groq", "A separate Groq credential is required.")
        return GroqProvider(
            api_key=key,
            model_name=model,
            base_url=self.settings.groq_base_url,
            reasoning_effort=self.settings.groq_reasoning_effort,
            timeout_seconds=timeout,
        )

    def _default_model_for_provider(self, provider: str) -> Optional[str]:
        if provider == LLMProviderName.GEMINI.value:
            return self.settings.gemini_model
        if provider == LLMProviderName.GROQ.value:
            return self.settings.groq_model
        return None

    def configured_fallback_route(self) -> Optional[SpecialistProviderRoute]:
        if not self.settings.llm_fallback_enabled:
            return None
        provider = self.settings.llm_fallback_provider
        if not provider:
            return None
        model = self.settings.llm_fallback_model or self._default_model_for_provider(
            provider
        )
        try:
            return SpecialistProviderRoute(
                provider=provider, model=self.registry.validate_model(provider, model)
            )
        except LLMProviderError:
            return None

    def workflow_routing(self) -> WorkflowProviderRouting:
        """Create the route map once for a run from centralized operator settings."""
        from app.schemas.agent_contracts import AgentIdentifier

        profile = self.settings.llm_provider_profile
        uniform_provider = {
            "gemini_only": "gemini",
            "groq_only": "groq",
            None: self.settings.default_llm_provider,
        }.get(profile)
        routes = {}
        for agent in AgentIdentifier:
            if agent is AgentIdentifier.ORCHESTRATOR:
                continue
            provider = uniform_provider
            if profile == "mixed":
                provider = (
                    "gemini"
                    if agent
                    in (AgentIdentifier.FINANCIAL_ANALYSIS, AgentIdentifier.CREDIT_RISK)
                    else "groq"
                )
            model = self._default_model_for_provider(provider) if provider else None
            if provider and provider != RETIRED_LLM_PROVIDER:
                try:
                    model = self.registry.validate_model(provider, model)
                except LLMProviderError:
                    model = None
            routes[agent.value] = SpecialistProviderRoute(
                provider=provider, model=model
            )
        fallback = self.configured_fallback_route() if profile is None else None
        providers = {route.provider for route in routes.values()}
        if fallback is not None:
            providers.add(fallback.provider)
        return WorkflowProviderRouting(
            profile=profile,
            specialists=routes,
            gemini_credential_slot=(
                self.settings.gemini_credential_slot if "gemini" in providers else None
            ),
            groq_reasoning_effort=(
                self.settings.groq_reasoning_effort if "groq" in providers else None
            ),
            fallback=fallback,
        )

    def routing_error(
        self,
        route: SpecialistProviderRoute,
        plan: WorkflowProviderRouting | None = None,
    ) -> LLMErrorCode | None:
        """Check a pinned route without client initialization or outbound requests."""
        provider = route.provider
        if provider == RETIRED_LLM_PROVIDER:
            return LLMErrorCode.PROVIDER_RETIRED
        if not provider or not route.model:
            return LLMErrorCode.ROUTING_UNAVAILABLE
        try:
            self.resolve_provider_and_model(
                provider_override=provider, model_override=route.model
            )
        except LLMProviderError as exc:
            return exc.error_code
        if provider == "gemini":
            if plan and plan.gemini_credential_slot not in (
                None,
                self.settings.gemini_credential_slot,
            ):
                return LLMErrorCode.ROUTING_UNAVAILABLE
            return self._gemini_credential_error()
        if plan and plan.groq_reasoning_effort not in (
            None,
            self.settings.groq_reasoning_effort,
        ):
            return LLMErrorCode.ROUTING_UNAVAILABLE
        return self._groq_credential_error()

    def _gemini_credential_error(
        self, slot: Optional[str] = None
    ) -> LLMErrorCode | None:
        key = self.settings.gemini_api_key_for_slot(
            slot or self.settings.gemini_credential_slot
        )
        if not key:
            return LLMErrorCode.MISSING_API_KEY
        if (
            key.startswith(("gsk_", "xai-"))
            or key == (self.settings.groq_api_key or "").strip()
        ):
            return LLMErrorCode.INVALID_API_KEY
        return None

    def _groq_credential_error(self) -> LLMErrorCode | None:
        key = (self.settings.groq_api_key or "").strip()
        if not key:
            return LLMErrorCode.MISSING_API_KEY
        if key.startswith(("xai-", "AIza", "AQ.")) or key in {
            (value or "").strip() for value in self.settings.gemini_api_keys()
        }:
            return LLMErrorCode.INVALID_API_KEY
        return None

    def resolve_provider_and_model(
        self,
        *,
        provider_override: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> tuple[str, str]:
        """Apply strict precedence: explicit override -> app settings -> configuration error."""
        raw_provider = (
            provider_override
            if provider_override is not None and provider_override.strip()
            else self.settings.default_llm_provider
        )
        if not raw_provider or not raw_provider.strip():
            raise UnsupportedProviderError(
                None,
                "No LLM provider configured or requested. Set DEFAULT_LLM_PROVIDER or supply provider_override.",
            )

        provider = self.registry.normalize_provider(raw_provider)
        if not self.settings.is_provider_enabled(provider):
            raise ProviderDisabledError(
                provider,
                f"LLM provider '{provider}' is disabled by configuration.",
            )
        raw_model = (
            model_override
            if model_override is not None and model_override.strip()
            else self._default_model_for_provider(provider)
        )
        model = self.registry.validate_model(provider, raw_model)
        return provider, model

    def get_provider(
        self,
        *,
        provider_override: Optional[str] = None,
        model_override: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        gemini_slot: Optional[str] = None,
    ) -> BaseLLMProvider:
        """Resolve and instantiate/reuse the configured LLM adapter."""
        provider, model = self.resolve_provider_and_model(
            provider_override=provider_override,
            model_override=model_override,
        )
        timeout = timeout_seconds or self.settings.llm_timeout_seconds
        slot = (
            (gemini_slot or self.settings.gemini_credential_slot)
            if provider == "gemini"
            else None
        )
        cache_key = (provider, model, timeout, slot)
        if cache_key not in self._adapter_cache:
            factory = self._factories.get(provider)
            if factory is None:
                raise UnsupportedProviderError(provider)
            self._factory_context.gemini_slot = slot
            try:
                self._adapter_cache[cache_key] = factory(provider, model, timeout)
            finally:
                self._factory_context.gemini_slot = None
        return self._adapter_cache[cache_key]

    # --- Gemini key rotation -------------------------------------------------

    def _rotation_slots(self) -> tuple[str, ...]:
        selected = self.settings.gemini_credential_slot
        if not self.settings.gemini_key_rotation_enabled or (
            self.settings.gemini_api_key_for_slot(selected) is None
        ):
            # A missing selected key is an operator error: report it, never mask it.
            return (selected,)
        return self.settings.configured_gemini_slots() or (
            self.settings.gemini_credential_slot,
        )

    def _slot_available(self, slot: str, now: float) -> bool:
        return self._slot_cooldown_until.get(slot, 0.0) <= now

    def _starting_gemini_slot(self) -> str:
        """Prefer the last key that worked, skipping keys that are cooling down."""
        slots = self._rotation_slots()
        with self._slot_lock:
            now = time.monotonic()
            preferred = self._preferred_gemini_slot
            if preferred in slots and self._slot_available(preferred, now):
                return preferred
            for slot in slots:
                if self._slot_available(slot, now):
                    return slot
        return slots[0]

    def _next_gemini_slot(self, tried: list[str]) -> Optional[str]:
        with self._slot_lock:
            now = time.monotonic()
            for slot in self._rotation_slots():
                if slot not in tried and self._slot_available(slot, now):
                    return slot
        return None

    # A key whose project refuses the request (HTTP 401/403, for example "free
    # tier is not available for this project") will not recover in a minute.
    _REJECTED_KEY_COOLDOWN_SECONDS = 3600.0

    @staticmethod
    def _key_refused_by_project(error: LLMProviderError) -> bool:
        """HTTP 403 on a Gemini key: its project refuses it (no free tier, API off).

        A 401 means the key itself is wrong; that stays an operator error and
        is reported on the selected slot, never masked by rotation.
        """
        return (
            error.error_code == LLMErrorCode.INVALID_API_KEY
            and getattr(error, "http_status", None) == 403
        )

    def _cool_down_slot(self, slot: str, seconds: Optional[float] = None) -> None:
        with self._slot_lock:
            self._slot_cooldown_until[slot] = time.monotonic() + (
                self.settings.gemini_key_cooldown_seconds
                if seconds is None
                else seconds
            )
            if self._preferred_gemini_slot == slot:
                self._preferred_gemini_slot = None

    def _remember_working_slot(self, slot: str) -> None:
        with self._slot_lock:
            self._preferred_gemini_slot = slot
            self._slot_cooldown_until.pop(slot, None)

    def _targets_gemini(self, request: LLMGenerationRequest) -> bool:
        raw = request.provider_override
        if raw is None or not raw.strip():
            raw = self.settings.default_llm_provider or ""
        return raw.strip().lower() == LLMProviderName.GEMINI.value

    def _can_fallback(
        self, err: LLMProviderError, primary_provider: str, primary_model: str
    ) -> bool:
        if not self.settings.llm_fallback_enabled:
            return False
        if not err.retryable:
            return False
        if (
            err.error_code == LLMErrorCode.RATE_LIMIT
            and not self.settings.llm_fallback_on_rate_limit
        ):
            return False
        fb_provider = (self.settings.llm_fallback_provider or "").strip().lower()
        if not fb_provider:
            return False
        if not self.settings.is_provider_enabled(fb_provider):
            return False
        fb_model = (
            self.settings.llm_fallback_model
            or self._default_model_for_provider(fb_provider)
            or ""
        ).strip()
        return not (fb_provider == primary_provider and fb_model == primary_model)

    @staticmethod
    def _estimate_input_tokens(request: LLMGenerationRequest) -> int:
        combined = f"{request.system_prompt or ''}\n{request.prompt}".strip()
        return max(1, math.ceil(len(combined) / 4))

    def _validate_request_bounds(
        self,
        request: LLMGenerationRequest,
        provider: str,
        model: str,
    ) -> tuple[LLMGenerationRequest, int, int, Optional[float]]:
        """Validate token bounds and worst-case cost estimate before acquiring budget lock."""
        est_input = self._estimate_input_tokens(request)
        max_input = int(self.settings.llm_max_input_tokens)
        if est_input > max_input:
            raise CostLimitExceededError(
                provider,
                f"Estimated input tokens ({est_input}) exceed maximum allowed ({max_input}).",
                model=model,
            )

        max_output_cap = int(self.settings.llm_max_output_tokens)
        if request.max_tokens is not None and request.max_tokens > max_output_cap:
            raise CostLimitExceededError(
                provider,
                f"Requested max_tokens ({request.max_tokens}) exceeds maximum allowed ({max_output_cap}).",
                model=model,
            )
        effective_max_output = (
            request.max_tokens if request.max_tokens is not None else max_output_cap
        )
        if provider == LLMProviderName.GROQ.value and request.max_tokens is not None:
            effective_max_output = min(
                max_output_cap,
                math.ceil(
                    effective_max_output * self.settings.groq_output_token_multiplier
                ),
            )
        bounded_request = request.model_copy(
            update={"max_tokens": effective_max_output}
        )

        est_worst_cost = self.registry.estimate_cost_usd(
            model, est_input, effective_max_output
        )
        budget_cap = self.settings.llm_max_estimated_cost_per_case
        if budget_cap is not None and est_worst_cost is None:
            raise CostLimitExceededError(
                provider,
                f"Case budget cap configured (${budget_cap:.4f}), but pricing or token metadata "
                f"for '{model}' is unavailable; failing closed.",
                model=model,
            )
        if (
            not request.application_id
            and budget_cap is not None
            and est_worst_cost is not None
            and est_worst_cost > budget_cap + 1e-12
        ):
            raise CostLimitExceededError(
                provider,
                f"Request estimated cost (${est_worst_cost:.6f}) exceeds cap (${budget_cap:.6f}).",
                model=model,
            )
        return bounded_request, est_input, effective_max_output, est_worst_cost

    def _acquire_budget_reservation(
        self,
        *,
        request: LLMGenerationRequest,
        provider: str,
        model: str,
        est_input: int,
        est_output: int,
        worst_case_cost: Optional[float],
        idempotency_suffix: str,
        is_fallback: bool,
    ) -> Optional[BudgetReservationRecord]:
        """Atomically reserve call count + worst-case cost in SQLite (or in-memory fallback)."""
        if not request.application_id:
            return None

        budget_cap = self.settings.llm_max_estimated_cost_per_case
        reserve_amount = float(worst_case_cost) if worst_case_cost is not None else 0.0
        idemp_key = f"{request.request_id}:{idempotency_suffix}"

        if self._budget_db_path is not None:
            try:
                rec, created = reserve_llm_budget(
                    db_path=self._budget_db_path,
                    application_id=request.application_id,
                    provider=provider,
                    model=model,
                    reserved_cost_usd=reserve_amount,
                    max_calls_per_case=int(self.settings.llm_max_calls_per_case),
                    max_cost_per_case=budget_cap,
                    idempotency_key=idemp_key,
                    run_id=request.run_id,
                    estimated_input_tokens=est_input,
                    estimated_output_tokens=est_output,
                    is_fallback=is_fallback,
                )
                if not created:
                    raise CostLimitExceededError(
                        provider,
                        "This provider attempt already has a budget reservation.",
                        model=model,
                    )
                return rec
            except BudgetConstraintViolationError as exc:
                raise CostLimitExceededError(
                    provider, exc.message, model=model
                ) from exc

        with self._case_lock:
            calls_so_far = self._case_call_counts.get(request.application_id, 0)
            if calls_so_far >= int(self.settings.llm_max_calls_per_case):
                raise CostLimitExceededError(
                    provider,
                    f"Case '{request.application_id}' reached maximum LLM call limit "
                    f"({calls_so_far}/{self.settings.llm_max_calls_per_case}).",
                    model=model,
                )
            if budget_cap is not None:
                spent = self._case_estimated_costs.get(request.application_id, 0.0)
                if spent + reserve_amount > budget_cap + 1e-12:
                    raise CostLimitExceededError(
                        provider,
                        f"Case '{request.application_id}' estimated cost "
                        f"(${spent + reserve_amount:.6f}) would exceed cap (${budget_cap:.6f}).",
                        model=model,
                    )
                self._case_estimated_costs[request.application_id] = (
                    spent + reserve_amount
                )
            self._case_call_counts[request.application_id] = calls_so_far + 1
            return BudgetReservationRecord(
                idempotency_key=idemp_key,
                application_id=request.application_id,
                run_id=request.run_id,
                provider=provider,
                model=model,
                estimated_input_tokens=est_input,
                estimated_output_tokens=est_output,
                reserved_cost_usd=reserve_amount,
                is_fallback=is_fallback,
            )

    def _settle_budget_reservation(
        self,
        *,
        reservation: Optional[BudgetReservationRecord],
        request: LLMGenerationRequest,
        worst_case_cost: Optional[float],
        response: Optional[LLMGenerationResponse] = None,
        error: Optional[LLMProviderError] = None,
    ) -> tuple[Optional[float], str, Optional[str]]:
        """Settle or conservatively finalize reservation, releasing unused excess cost."""
        cost_basis = "UNAVAILABLE"
        settled_cost: Optional[float] = None
        target_status = BudgetReservationStatus.FAILED
        actual_in = response.input_tokens if response is not None else None
        actual_out = response.output_tokens if response is not None else None
        actual_total = response.total_tokens if response is not None else None
        err_code = error.error_code.value if error is not None else None

        if response is not None and response.success:
            target_status = BudgetReservationStatus.SETTLED
        if error is not None and error.error_code in (
            LLMErrorCode.MISSING_API_KEY,
            LLMErrorCode.PROVIDER_INITIALIZATION_ERROR,
            LLMErrorCode.PROVIDER_DISABLED,
            LLMErrorCode.UNSUPPORTED_MODEL,
            LLMErrorCode.UNSUPPORTED_PROVIDER,
        ):
            target_status = BudgetReservationStatus.RELEASED
            settled_cost = 0.0
            cost_basis = "CONSERVATIVE_ESTIMATE"
        elif response is not None:
            reported_cost = self.registry.estimate_cost_usd(
                response.model, actual_in, actual_out
            )
            if reported_cost is not None:
                settled_cost = reported_cost
                cost_basis = "PROVIDER_REPORTED_TOKENS"
            elif worst_case_cost is not None:
                settled_cost = worst_case_cost
                cost_basis = "WORST_CASE_ESTIMATE"

        if reservation is not None and self._budget_db_path is not None:
            settled_rec, _ = settle_llm_budget(
                db_path=self._budget_db_path,
                reservation_id=reservation.reservation_id,
                target_status=target_status,
                settled_cost_usd=settled_cost,
                cost_basis=cost_basis,
                actual_input_tokens=actual_in,
                actual_output_tokens=actual_out,
                actual_total_tokens=actual_total,
                error_code=err_code,
                settlement_idempotency_key=f"{reservation.reservation_id}:settle",
            )
            return (
                settled_rec.settled_cost_usd,
                settled_rec.cost_basis,
                settled_rec.status.value,
            )

        if (
            reservation is not None
            and request.application_id
            and settled_cost is not None
        ):
            with self._case_lock:
                # Adjust in-memory reserved amount to settled amount cleanly
                diff = float(settled_cost) - reservation.reserved_cost_usd
                cur = self._case_estimated_costs.get(request.application_id, 0.0)
                self._case_estimated_costs[request.application_id] = max(
                    0.0, cur + diff
                )
        return settled_cost, cost_basis, target_status.value if reservation else None

    def get_case_budget_summary(self, application_id: str) -> Dict[str, object]:
        """Return persistent or in-memory budget summary for diagnostics and telemetry."""
        if self._budget_db_path is not None:
            return get_case_budget_summary(application_id, db_path=self._budget_db_path)
        with self._case_lock:
            calls = self._case_call_counts.get(application_id, 0)
            spent = self._case_estimated_costs.get(application_id, 0.0)
        return {
            "application_id": application_id,
            "active_calls": calls,
            "reserved_open_usd": 0.0,
            "settled_total_usd": round(spent, 8),
            "committed_total_usd": round(spent, 8),
            "reservations": [],
        }

    def _record_telemetry(
        self,
        *,
        request: LLMGenerationRequest,
        response: LLMGenerationResponse,
        started_at: datetime,
        estimated_cost_usd: Optional[float] = None,
        cost_basis: Optional[str] = None,
        reservation_id: Optional[str] = None,
    ) -> None:
        self.telemetry.record(
            LLMTelemetryRecord(
                request_id=request.request_id,
                provider=response.provider,
                model=response.model,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=response.latency_ms,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                total_tokens=response.total_tokens,
                thinking_tokens=response.thinking_tokens,
                returned_model=response.returned_model,
                finish_reason=response.finish_reason,
                output_truncated=response.output_truncated,
                validation_diagnostic=response.validation_diagnostic,
                provider_error_diagnostic=response.provider_error_diagnostic,
                estimated_cost_usd=estimated_cost_usd,
                cost_basis=cost_basis,
                reservation_id=reservation_id,
                success=response.success,
                fallback_used=response.fallback_used,
                fallback_reason=response.fallback_reason,
                error_code=response.error_code,
                application_id=request.application_id,
                run_id=request.run_id,
            )
        )

    def _run_provider(
        self,
        request: LLMGenerationRequest,
        *,
        fallback_reason: Optional[str] = None,
        gemini_slot: Optional[str] = None,
        rotate_on_rate_limit: bool = False,
    ) -> tuple[LLMGenerationResponse, Optional[LLMProviderError]]:
        provider = request.provider_override or "unconfigured"
        model = request.model_override or "unconfigured"
        is_fallback = fallback_reason is not None

        def failure(error: LLMProviderError, started: float) -> LLMGenerationResponse:
            validation = (
                error if isinstance(error, StructuredOutputValidationError) else None
            )
            secrets = (*self.settings.gemini_api_keys(), self.settings.groq_api_key)
            return LLMGenerationResponse(
                success=False,
                provider=scrub_sensitive_text(error.provider or provider, secrets),
                model=scrub_sensitive_text(error.model or model, secrets),
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                request_id=request.request_id,
                error_code=error.error_code.value,
                error_message=scrub_sensitive_text(error.safe_message, secrets),
                validation_diagnostic=validation.diagnostic if validation else None,
                provider_error_diagnostic=error.provider_error_diagnostic,
                **(error.usage.model_dump() if error.usage else {}),
            )

        def record(response: LLMGenerationResponse, started_at: datetime) -> None:
            if response.provider == LLMProviderName.GEMINI.value:
                response.credential_slot = (
                    gemini_slot or self.settings.gemini_credential_slot
                )
            response.fallback_used = is_fallback
            response.fallback_reason = fallback_reason
            self._record_telemetry(
                request=request,
                response=response,
                started_at=started_at,
                estimated_cost_usd=response.estimated_cost_usd,
                cost_basis=response.cost_basis,
                reservation_id=response.reservation_id,
            )

        started_at = datetime.now(timezone.utc)
        started = time.perf_counter()
        try:
            provider, model = self.resolve_provider_and_model(
                provider_override=request.provider_override,
                model_override=request.model_override,
            )
            bounded, est_input, est_output, worst_cost = self._validate_request_bounds(
                request, provider, model
            )
            if provider == LLMProviderName.GROQ.value and bounded.response_schema:
                build_groq_strict_schema(bounded.response_schema)
            adapter = self.get_provider(
                provider_override=provider,
                model_override=model,
                timeout_seconds=request.timeout_seconds,
                gemini_slot=gemini_slot,
            )
        except LLMProviderError as error:
            response = failure(error, started)
            record(response, started_at)
            return response, error

        route = "fallback" if is_fallback else "primary"
        if (
            gemini_slot
            and gemini_slot != self.settings.gemini_credential_slot
            and provider == LLMProviderName.GEMINI.value
        ):
            route = f"{route}:key{gemini_slot}"
        if (
            provider == LLMProviderName.GEMINI.value
            and model != self.settings.gemini_model
        ):
            # A capacity retry on a sibling model is its own budget attempt.
            route = f"{route}:{model}"
        max_attempts = self.settings.llm_max_retries + 1
        for attempt in range(max_attempts):
            started_at = datetime.now(timezone.utc)
            started = time.perf_counter()
            error = None
            try:
                reservation = self._acquire_budget_reservation(
                    request=bounded,
                    provider=provider,
                    model=model,
                    est_input=est_input,
                    est_output=est_output,
                    worst_case_cost=worst_cost,
                    idempotency_suffix=f"{route}:{attempt + 1}" if attempt else route,
                    is_fallback=is_fallback,
                )
                try:
                    if bounded.response_schema is None:
                        response = adapter.generate_text(bounded)
                    else:
                        response = adapter.generate_structured(bounded)
                    self._redact_credential_echo(response)
                except LLMProviderError as exc:
                    error = exc
                    response = failure(exc, started)

                cost, basis, reservation_status = self._settle_budget_reservation(
                    reservation=reservation,
                    request=bounded,
                    worst_case_cost=worst_cost,
                    response=response,
                    error=error,
                )
                response.reservation_id = (
                    reservation.reservation_id if reservation else None
                )
                response.estimated_cost_usd = cost
                response.cost_basis = basis
                response.reservation_status = reservation_status
            except sqlite3.Error:
                error = CostLimitExceededError(
                    provider, "The SQLite budget ledger is unavailable.", model=model
                )
                response = failure(error, started)
            except LLMProviderError as exc:
                error = exc
                response = failure(exc, started)

            record(response, started_at)
            if (
                error is None
                or not error.retryable
                or attempt + 1 == max_attempts
                or (
                    rotate_on_rate_limit and error.error_code == LLMErrorCode.RATE_LIMIT
                )
            ):
                return response, error

            base_delay = self.settings.llm_retry_base_delay_seconds
            delay = (base_delay * (2**attempt)) + random.uniform(0.0, base_delay * 0.25)
            logger.warning(
                "Transient LLM failure for %s (%s) on attempt %d/%d [%s].",
                provider,
                model,
                attempt + 1,
                max_attempts,
                error.error_code.value,
            )
            if delay > 0:
                self._sleep(delay)

        raise AssertionError("Provider attempt loop exhausted without a result")

    def _redact_credential_echo(self, response: LLMGenerationResponse) -> None:
        """Keep a credential echoed by the provider out of downstream state and logs."""
        content = response.content or ""
        structured = response.structured_output
        fields = (
            structured.model_dump_json() if isinstance(structured, BaseModel) else ""
        )
        secrets = sorted(
            {
                (key or "").strip()
                for key in (
                    *self.settings.gemini_api_keys(),
                    self.settings.groq_api_key,
                )
            }
            - {""},
            key=len,
            reverse=True,
        )
        sanitized_content, sanitized_fields = content, fields
        for secret in secrets:
            sanitized_content = sanitized_content.replace(secret, "[REDACTED_SECRET]")
            sanitized_fields = sanitized_fields.replace(secret, "[REDACTED_SECRET]")
        if sanitized_content == content and sanitized_fields == fields:
            return
        if isinstance(structured, BaseModel):
            try:
                response.structured_output = type(structured).model_validate_json(
                    sanitized_fields, extra="forbid"
                )
            except ValidationError as exc:
                raise StructuredOutputValidationError(
                    response.provider,
                    "Structured output failed validation after credential redaction.",
                    model=response.model,
                    usage=LLMUsageMetadata.model_validate(
                        response.model_dump(include=set(LLMUsageMetadata.model_fields))
                    ),
                    diagnostic=describe_validation_error(type(structured), exc),
                ) from None
            response.content = sanitized_fields
        else:
            response.content = sanitized_content

    def generate(self, request: LLMGenerationRequest) -> LLMGenerationResponse:
        """Run the primary (rotating Gemini keys on HTTP 429), then at most one fallback.

        Every attempt reserves budget, so rotation stays inside the per-case call cap.
        """
        skipped = self._route_around_cooling_model(request)
        if skipped is not None:
            primary, error = skipped
        else:
            primary, error = self._run_primary_with_rotation(request)
            if (
                error is not None
                and error.error_code in self._CAPACITY_ERRORS
                and self._targets_gemini(request)
                and primary.model == self.settings.gemini_model
            ):
                self._cool_down_model(primary.model)
            if error is not None and request.allow_fallback:
                primary, error = self._try_gemini_capacity_model(
                    request, primary, error
                )
        if (
            error is None
            or not request.allow_fallback
            or not self._can_fallback(error, primary.provider, primary.model)
        ):
            return primary

        fallback_provider = str(self.settings.llm_fallback_provider).strip().lower()
        reason = (
            f"{primary.provider} ({primary.model}) failed with "
            f"{error.error_code.value}; switched to {fallback_provider}."
        )
        logger.warning("Executing controlled LLM fallback: %s", reason)
        fallback_request = request.model_copy(
            update={
                "provider_override": fallback_provider,
                "model_override": self.settings.llm_fallback_model,
            }
        )
        response, fallback_error = self._run_provider(
            fallback_request, fallback_reason=reason
        )
        if fallback_error is not None:
            response.error_message = (
                f"Primary ({primary.provider}) failed [{error.error_code.value}]; "
                f"Fallback ({response.provider}) failed [{fallback_error.error_code.value}]: "
                f"{fallback_error.safe_message}"
            )
        return response

    def _try_gemini_capacity_model(
        self,
        request: LLMGenerationRequest,
        primary: LLMGenerationResponse,
        error: LLMProviderError,
    ) -> tuple[LLMGenerationResponse, Optional[LLMProviderError]]:
        """On a Gemini 503, retry once on the configured capacity model.

        Capacity errors are per model, not per key, so a sibling lightweight
        model usually answers. Budget and call caps apply as for any attempt.
        """
        capacity_model = (self.settings.gemini_capacity_fallback_model or "").strip()
        if (
            error.error_code != LLMErrorCode.SERVICE_UNAVAILABLE
            or not capacity_model
            or not self._targets_gemini(request)
            or capacity_model == primary.model
            or primary.model != self.settings.gemini_model
        ):
            return primary, error
        reason = (
            f"gemini ({primary.model}) is at capacity (HTTP 503); "
            f"retried on {capacity_model}."
        )
        logger.warning("Gemini capacity fallback: %s", reason)
        retry = request.model_copy(
            update={"provider_override": "gemini", "model_override": capacity_model}
        )
        response, retry_error = self._run_primary_with_rotation(
            retry, fallback_reason=reason
        )
        if retry_error is None:
            return response, None
        return primary, error

    # A 503 or a timeout on a Gemini model means the model is overloaded, not
    # that the key or the request is wrong. Either one cools the model down;
    # only a 503 retries the same request on the capacity model at once.
    _CAPACITY_ERRORS = frozenset(
        {LLMErrorCode.SERVICE_UNAVAILABLE, LLMErrorCode.TIMEOUT}
    )

    def _cool_down_model(self, model: str) -> None:
        seconds = float(self.settings.gemini_model_cooldown_seconds)
        if seconds <= 0:
            return
        with self._slot_lock:
            self._model_cooldown_until[model] = time.monotonic() + seconds

    def _model_cooling(self, model: str) -> bool:
        with self._slot_lock:
            until = self._model_cooldown_until.get(model, 0.0)
            if until and until <= time.monotonic():
                self._model_cooldown_until.pop(model, None)
                return False
            return until > 0.0

    def _route_around_cooling_model(
        self, request: LLMGenerationRequest
    ) -> Optional[tuple[LLMGenerationResponse, Optional[LLMProviderError]]]:
        """Send a Gemini request straight to the capacity model while the
        configured model is cooling down after a capacity failure.

        Returns None when the request should take the normal primary path.
        """
        capacity_model = (self.settings.gemini_capacity_fallback_model or "").strip()
        primary_model = (self.settings.gemini_model or "").strip()
        if (
            not request.allow_fallback
            or not capacity_model
            or not self._targets_gemini(request)
            or capacity_model == primary_model
        ):
            return None
        requested = (request.model_override or "").strip() or primary_model
        if requested != primary_model or not self._model_cooling(primary_model):
            return None
        reason = (
            f"gemini ({primary_model}) failed for capacity earlier in this "
            f"workflow and is cooling down; routed to {capacity_model}."
        )
        logger.warning("Gemini capacity routing: %s", reason)
        routed = request.model_copy(
            update={"provider_override": "gemini", "model_override": capacity_model}
        )
        return self._run_primary_with_rotation(routed, fallback_reason=reason)

    def _run_primary_with_rotation(
        self,
        request: LLMGenerationRequest,
        *,
        fallback_reason: Optional[str] = None,
    ) -> tuple[LLMGenerationResponse, Optional[LLMProviderError]]:
        if not self._targets_gemini(request):
            return self._run_provider(request, fallback_reason=fallback_reason)
        slot = self._starting_gemini_slot()
        can_rotate = len(self._rotation_slots()) > 1
        response, error = self._run_provider(
            request,
            gemini_slot=slot,
            rotate_on_rate_limit=can_rotate,
            fallback_reason=fallback_reason,
        )
        tried = [slot]
        while (
            error is not None
            and (
                error.error_code == LLMErrorCode.RATE_LIMIT
                or self._key_refused_by_project(error)
            )
            and self.settings.gemini_key_rotation_enabled
        ):
            rejected = self._key_refused_by_project(error)
            self._cool_down_slot(
                slot, self._REJECTED_KEY_COOLDOWN_SECONDS if rejected else None
            )
            next_slot = self._next_gemini_slot(tried)
            if next_slot is None:
                break
            logger.warning(
                "Gemini key slot %s is %s; retrying with slot %s.",
                slot,
                "rejected by its project" if rejected else "rate-limited",
                next_slot,
            )
            slot = next_slot
            tried.append(slot)
            response, error = self._run_provider(
                request,
                gemini_slot=slot,
                rotate_on_rate_limit=True,
                fallback_reason=fallback_reason,
            )
        if error is None:
            self._remember_working_slot(slot)
        response.key_rotations = len(tried) - 1
        return response, error

    def generate_text(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        provider_override: Optional[str] = None,
        model_override: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        temperature: float = 0.0,
        max_tokens: Optional[int] = None,
        application_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> LLMGenerationResponse:
        """Convenience helper for normalized plain-text generation."""
        req = LLMGenerationRequest(
            prompt=prompt,
            system_prompt=system_prompt,
            provider_override=provider_override,
            model_override=model_override,
            timeout_seconds=timeout_seconds,
            temperature=temperature,
            max_tokens=max_tokens,
            application_id=application_id,
            run_id=run_id,
        )
        return self.generate(req)

    def generate_structured(
        self,
        prompt: str,
        response_schema: Type[TModel],
        *,
        system_prompt: Optional[str] = None,
        provider_override: Optional[str] = None,
        model_override: Optional[str] = None,
        allow_fallback: bool = True,
        timeout_seconds: Optional[float] = None,
        temperature: float = 0.0,
        max_tokens: Optional[int] = None,
        application_id: Optional[str] = None,
        run_id: Optional[str] = None,
        require_case_scope: bool = False,
    ) -> LLMGenerationResponse:
        """Convenience helper for normalized Pydantic-validated structured generation."""
        if require_case_scope:
            thread = (
                get_workflow_thread_by_run_id(run_id, db_path=self._budget_db_path)
                if run_id and application_id and self._budget_db_path is not None
                else None
            )
            if thread is None or thread["application_id"] != application_id:
                raise LLMProviderError(
                    "Specialist advice requires a persisted case and resource ledger.",
                    error_code=LLMErrorCode.ROUTING_UNAVAILABLE,
                    provider=provider_override,
                    model=model_override,
                )
        req = LLMGenerationRequest(
            prompt=prompt,
            system_prompt=system_prompt,
            response_schema=response_schema,
            provider_override=provider_override,
            model_override=model_override,
            allow_fallback=allow_fallback,
            timeout_seconds=timeout_seconds,
            temperature=temperature,
            max_tokens=max_tokens,
            application_id=application_id,
            run_id=run_id,
        )
        return self.generate(req)

    def check_provider_health(
        self, provider: str, *, verify_connectivity: bool = False
    ) -> LLMProviderHealth:
        """Check configuration and initialization status for one provider without leaking secrets."""
        try:
            norm_provider = self.registry.normalize_provider(provider)
        except RetiredProviderError as exc:
            return LLMProviderHealth(
                provider=RETIRED_LLM_PROVIDER,
                configured=False,
                client_initialized=False,
                status="RETIRED",
                details=exc.safe_message,
            )
        configured_model = self._default_model_for_provider(norm_provider)
        has_key = (
            self.settings.has_gemini_api_key()
            if norm_provider == LLMProviderName.GEMINI.value
            else self.settings.has_groq_api_key()
        )
        if not self.settings.is_provider_enabled(norm_provider) or not has_key:
            disabled = not self.settings.is_provider_enabled(norm_provider)
            return LLMProviderHealth(
                provider=norm_provider,
                configured=has_key,
                client_initialized=False,
                connectivity_verified=False,
                model=configured_model,
                status="DISABLED" if disabled else "UNAVAILABLE",
                details=(
                    f"Provider '{norm_provider}' is disabled by configuration."
                    if disabled
                    else f"No API key configured for '{norm_provider}'."
                ),
            )

        if not configured_model:
            return LLMProviderHealth(
                provider=norm_provider,
                configured=True,
                client_initialized=False,
                connectivity_verified=False,
                model=None,
                status="CONFIGURED",
                details=f"API key configured for '{norm_provider}', but no model is selected.",
            )

        try:
            self.registry.validate_model(norm_provider, configured_model)
            adapter = self.get_provider(
                provider_override=norm_provider,
                model_override=configured_model,
            )
            return adapter.health_check(verify_connectivity=verify_connectivity)
        except (
            MissingAPIKeyError,
            ProviderDisabledError,
            UnsupportedModelError,
            LLMProviderError,
        ) as exc:
            status = (
                "DISABLED" if isinstance(exc, ProviderDisabledError) else "UNAVAILABLE"
            )
            return LLMProviderHealth(
                provider=norm_provider,
                configured=has_key,
                client_initialized=False,
                connectivity_verified=False,
                model=configured_model,
                status=status,
                details=exc.safe_message,
            )

    def get_integration_summary(
        self, *, verify_connectivity: bool = False
    ) -> Dict[str, object]:
        """Build accurate multi-provider readiness summary without triggering LLM generations."""
        gemini_health = self.check_provider_health(
            LLMProviderName.GEMINI.value, verify_connectivity=verify_connectivity
        )
        groq_health = self.check_provider_health(
            LLMProviderName.GROQ.value, verify_connectivity=verify_connectivity
        )

        plan = self.workflow_routing()
        routes = set(plan.specialists.values())
        uniform = next(iter(routes)) if len(routes) == 1 else None
        configured_provider = uniform.provider if uniform else None
        active_provider = (
            configured_provider if configured_provider != RETIRED_LLM_PROVIDER else None
        )
        fallback_provider = self.settings.llm_fallback_provider
        active_model = uniform.model if uniform and active_provider else None
        route_errors = {route: self.routing_error(route, plan) for route in routes}
        return {
            "active_provider": active_provider,
            "active_model": active_model,
            "provider_profile": plan.profile or "legacy",
            "specialist_routes": {
                agent: {
                    **route.model_dump(mode="json"),
                    "readiness": (
                        route_errors[route].value
                        if route_errors[route]
                        else "CONFIGURED"
                    ),
                }
                for agent, route in plan.specialists.items()
            },
            "profile_ready": all(error is None for error in route_errors.values()),
            "gemini_enabled": bool(self.settings.gemini_enabled),
            "groq_enabled": bool(self.settings.groq_enabled),
            "configuration_error": (
                LLMErrorCode.PROVIDER_RETIRED.value
                if configured_provider == RETIRED_LLM_PROVIDER
                or (
                    self.settings.llm_fallback_enabled
                    and fallback_provider == RETIRED_LLM_PROVIDER
                )
                else None
            ),
            "lightweight_only_enforced": True,
            "fallback_enabled": bool(self.settings.llm_fallback_enabled),
            "fallback_provider": (
                fallback_provider if fallback_provider != RETIRED_LLM_PROVIDER else None
            ),
            "fallback_model": self.settings.llm_fallback_model,
            "cost_protection": {
                "max_input_tokens": self.settings.llm_max_input_tokens,
                "max_output_tokens": self.settings.llm_max_output_tokens,
                "max_calls_per_case": self.settings.llm_max_calls_per_case,
                "max_retries": self.settings.llm_max_retries,
                "max_estimated_cost_per_case": self.settings.llm_max_estimated_cost_per_case,
            },
            "providers": {
                "gemini": gemini_health.model_dump(mode="json"),
                "groq": groq_health.model_dump(mode="json"),
            },
        }
