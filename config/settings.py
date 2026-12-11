"""Application configuration module.

Loads configuration from environment variables and .env file using
Pydantic BaseSettings for type validation and secure defaults.
"""

from functools import lru_cache
from typing import List, Literal, Optional

from pydantic import Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_DEFAULT_JWT_SECRET = "DEV-ONLY-INSECURE-SECRET-CHANGE-IN-PRODUCTION"
DEV_DEFAULT_ADMIN_PASSWORD = "admin-dev-password-change-me"
ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
SUPPORTED_LLM_PROVIDERS = frozenset({"gemini", "groq"})
RETIRED_LLM_PROVIDER = "grok"
GEMINI_MODEL = "gemini-3.1-flash-lite"
# Used only when GEMINI_MODEL answers HTTP 503 (capacity), on the same key.
GEMINI_CAPACITY_FALLBACK_MODEL = "gemini-3.5-flash-lite"
GROQ_MODEL = "openai/gpt-oss-20b"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GroqReasoningEffort = Literal["low", "medium", "high"]
LLMProviderProfile = Literal["gemini_only", "groq_only", "mixed"]
# Shared accounts of the public demo. Their password is printed on the sign-in
# card, so login throttling and lockout would only let one visitor lock out the rest.
PUBLIC_DEMO_USERNAMES = ("demo_officer", "demo_underwriter", "demo_supervisor")


class Settings(BaseSettings):
    """Application settings schema backed by environment variables."""

    app_env: str = "development"
    log_level: str = "INFO"
    database_url: str = "sqlite:///./loan_underwriting.db"

    # --- Phase 2A: Centralized Dual LLM Provider Settings (Lightweight Allowlist + Cost Protection) ---
    # Default provider is configurable; recommended Gemini dev model is gemini-3.1-flash-lite.
    default_llm_provider: Optional[str] = "gemini"
    llm_provider_profile: Optional[LLMProviderProfile] = None
    gemini_enabled: bool = False
    gemini_api_key: Optional[str] = Field(default=None, repr=False, exclude=True)
    gemini_api_key_2: Optional[str] = Field(default=None, repr=False, exclude=True)
    gemini_api_key_3: Optional[str] = Field(default=None, repr=False, exclude=True)
    gemini_api_key_4: Optional[str] = Field(default=None, repr=False, exclude=True)
    gemini_credential_slot: Literal["1", "2", "3", "4"] = "1"
    # When the selected Gemini key is rate-limited (HTTP 429), retry the same request
    # with the next configured key slot before giving up or falling back.
    gemini_key_rotation_enabled: bool = True
    gemini_key_cooldown_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    gemini_model_cooldown_seconds: float = Field(default=120.0, ge=0.0, le=3600.0)
    gemini_model: Optional[str] = GEMINI_MODEL
    gemini_capacity_fallback_model: Optional[str] = GEMINI_CAPACITY_FALLBACK_MODEL
    groq_enabled: bool = False
    groq_api_key: Optional[str] = Field(default=None, repr=False, exclude=True)
    groq_base_url: str = GROQ_BASE_URL
    groq_model: str = GROQ_MODEL
    groq_reasoning_effort: GroqReasoningEffort = "low"
    # gpt-oss writes longer JSON than Gemini; a truncated reply fails Groq's strict
    # validation with HTTP 400 json_validate_failed. Scale the specialist cap for Groq,
    # bounded by LLM_MAX_OUTPUT_TOKENS.
    groq_output_token_multiplier: float = Field(default=2.0, ge=1.0, le=4.0)
    llm_fallback_enabled: bool = False
    llm_fallback_provider: Optional[str] = None
    llm_fallback_model: Optional[str] = None
    # Allow the configured fallback provider after every Gemini key is rate-limited.
    llm_fallback_on_rate_limit: bool = True
    llm_max_retries: int = Field(default=1, ge=0, le=5)
    llm_retry_base_delay_seconds: float = Field(default=0.5, ge=0.0, le=30.0)
    llm_timeout_seconds: float = Field(default=30.0, gt=0.0, le=300.0)
    llm_max_input_tokens: int = Field(default=4000, gt=0)
    llm_max_output_tokens: int = Field(default=1000, gt=0)
    llm_max_calls_per_case: int = Field(default=10, gt=0)
    llm_max_estimated_cost_per_case: Optional[float] = Field(default=0.05, ge=0.0)
    llm_budget_fail_closed: bool = True

    # --- Phase 2D: LangGraph Orchestration, Checkpointing & Recovery ---
    langgraph_checkpoint_db_path: Optional[str] = None
    workflow_max_retries: int = Field(default=1, ge=0, le=5)
    workflow_interrupt_on_review: bool = True
    workflow_persist_snapshots: bool = True

    # --- Stage 7/8: JWT / Auth Configuration ---
    # IMPORTANT: Override jwt_secret_key via environment variable in production.
    # The default below is for LOCAL DEVELOPMENT ONLY and is refused in production.
    jwt_secret_key: str = DEV_DEFAULT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "ai-loan-underwriting-assistant"
    jwt_audience: str = "underwriting-api"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # Brute-force rate limiting
    login_rate_limit_max_attempts: int = 5
    login_rate_limit_window_minutes: int = 15
    max_failed_login_attempts: int = 10

    # Default admin password (development/test seed only; never auto-seeded in production)
    default_admin_password: str = DEV_DEFAULT_ADMIN_PASSWORD

    # --- Stage 7/8: Database Pooling, CORS & UI Auth ---
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout: int = 30
    db_echo: bool = False
    streamlit_auth_required: bool = True
    cors_allowed_origins: str = ""
    documents_base_dir: str = "data/documents"

    # --- Phase 2E-B3: Streamlit-to-FastAPI Backend Integration ---
    # When unset/blank, Streamlit retains standalone local behavior.
    # When set (e.g. http://127.0.0.1:8000), FastAPI is the authoritative backend.
    api_base_url: Optional[str] = None
    api_connect_timeout_seconds: float = 5.0
    api_read_timeout_seconds: float = 30.0
    # Workflow start/resume/reprocess run the specialists synchronously; a live
    # run with provider retries can take minutes, so it waits longer.
    api_workflow_read_timeout_seconds: float = Field(default=300.0, gt=0.0, le=1800.0)

    # --- Landing page ---
    # Where the landing page's "Launch application" buttons send visitors.
    workbench_url: str = "http://localhost:8501"
    # Show the landing page before the sign-in card at the workbench entry point.
    streamlit_landing_first: bool = True

    # --- Public demo (hosted showcase) ---
    # Shows the shared demo accounts on the sign-in card and exempts only those
    # accounts from login throttling and lockout. Every other account keeps both.
    public_demo_mode: bool = False
    # Published password of the shared demo accounts; at least 8 characters.
    public_demo_password: str = ""
    # Shown on the sign-in card so visitors know the data is not kept.
    public_demo_reset_hours: int = Field(default=24, ge=0, le=720)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    @field_validator(
        "default_llm_provider",
        "llm_provider_profile",
        "llm_fallback_provider",
        "gemini_model",
        "llm_fallback_model",
        "langgraph_checkpoint_db_path",
        "api_base_url",
        mode="before",
    )
    @classmethod
    def _normalize_optional_llm_str(cls, val: object) -> Optional[str]:
        if val is None:
            return None
        cleaned = str(val).strip()
        return cleaned if cleaned else None

    @field_validator("documents_base_dir", mode="before")
    @classmethod
    def _normalize_documents_base_dir(cls, val: object) -> str:
        if val is None:
            return "data/documents"
        cleaned = str(val).strip()
        return cleaned if cleaned else "data/documents"

    @field_validator("default_llm_provider", "llm_fallback_provider", mode="after")
    @classmethod
    def _validate_llm_provider_name(cls, val: Optional[str]) -> Optional[str]:
        if val is None:
            return None
        normalized = val.lower()
        if (
            normalized not in SUPPORTED_LLM_PROVIDERS
            and normalized != RETIRED_LLM_PROVIDER
        ):
            raise ValueError("Unsupported LLM provider. Select gemini or groq.")
        return normalized

    @field_validator("groq_base_url", "groq_model", mode="before")
    @classmethod
    def _validate_groq_configuration(cls, val: object, info: ValidationInfo) -> str:
        if info.field_name == "groq_base_url":
            if isinstance(val, str) and val.strip() in {
                GROQ_BASE_URL,
                GROQ_BASE_URL + "/",
            }:
                return GROQ_BASE_URL
            raise ValueError("GROQ_BASE_URL must use the official Groq HTTPS endpoint.")
        if isinstance(val, str) and val.strip() == GROQ_MODEL:
            return GROQ_MODEL
        raise ValueError("GROQ_MODEL must be openai/gpt-oss-20b.")

    @field_validator("llm_fallback_model", mode="after")
    @classmethod
    def _validate_llm_fallback_policy(
        cls, model: Optional[str], info: ValidationInfo
    ) -> Optional[str]:
        settings = info.data
        default_provider = settings.get("default_llm_provider")
        if (
            settings.get("llm_fallback_enabled")
            and default_provider
            and settings.get("llm_fallback_provider") == default_provider
            and not model
        ):
            raise ValueError(
                "When LLM_FALLBACK_PROVIDER matches DEFAULT_LLM_PROVIDER, LLM_FALLBACK_MODEL must specify a distinct model."
            )
        return model

    @model_validator(mode="after")
    def _validate_provider_profile(self) -> "Settings":
        profile = self.llm_provider_profile
        if profile is None:
            return self
        if (
            self.default_llm_provider == RETIRED_LLM_PROVIDER
            or self.llm_fallback_enabled
        ):
            raise ValueError(
                "An explicit LLM provider profile requires fallback disabled and excludes retired providers."
            )
        if profile in ("gemini_only", "mixed") and self.gemini_model != GEMINI_MODEL:
            raise ValueError(
                "The selected LLM provider profile requires the approved Gemini model."
            )
        if profile in ("groq_only", "mixed") and self.groq_reasoning_effort != "low":
            raise ValueError(
                "The selected LLM provider profile requires low Groq reasoning effort."
            )
        return self

    def gemini_api_keys(self) -> tuple[Optional[str], ...]:
        """Expose configured credentials only for selection and redaction checks."""
        return (
            self.gemini_api_key,
            self.gemini_api_key_2,
            self.gemini_api_key_3,
            self.gemini_api_key_4,
        )

    def gemini_api_key_for_slot(self, slot: str) -> Optional[str]:
        """Return the stripped key in one slot ("1" to "4"), or None when empty."""
        keys = self.gemini_api_keys()
        index = int(slot) - 1
        if not 0 <= index < len(keys):
            return None
        return (keys[index] or "").strip() or None

    def configured_gemini_slots(self) -> tuple[str, ...]:
        """Slots holding a distinct key, starting at the selected slot."""
        order = [str(n) for n in range(1, len(self.gemini_api_keys()) + 1)]
        start = order.index(self.gemini_credential_slot)
        seen: set[str] = set()
        slots = []
        for slot in order[start:] + order[:start]:
            key = self.gemini_api_key_for_slot(slot)
            if key and key not in seen:
                seen.add(key)
                slots.append(slot)
        return tuple(slots)

    def selected_gemini_api_key(self) -> Optional[str]:
        """Resolve the operator's selected slot (rotation happens in ProviderManager)."""
        return self.gemini_api_key_for_slot(self.gemini_credential_slot)

    def has_gemini_api_key(self) -> bool:
        """Return True when the selected Gemini slot is configured."""
        return self.selected_gemini_api_key() is not None

    def has_groq_api_key(self) -> bool:
        """Return True when the Groq credential is configured."""
        return bool(self.groq_api_key and self.groq_api_key.strip())

    def is_provider_enabled(self, provider: str) -> bool:
        """Return True when provider execution is enabled by configuration."""
        norm = provider.strip().lower()
        if norm == "gemini":
            return bool(self.gemini_enabled)
        if norm == "groq":
            return bool(self.groq_enabled)
        return False

    def is_production(self) -> bool:
        """Return True when running in production mode."""
        return self.app_env.strip().lower() in {"prod", "production"}

    def is_public_demo_account(self, username: Optional[str]) -> bool:
        """Return True for a shared demo account whose password is published."""
        return (
            bool(self.public_demo_mode)
            and len(self.public_demo_password or "") >= 8
            and (username or "").strip() in PUBLIC_DEMO_USERNAMES
        )

    def is_streamlit_auth_enforced(self) -> bool:
        """Return True when Streamlit must enforce login (always True in production)."""
        return self.is_production() or bool(self.streamlit_auth_required)

    def get_normalized_api_base_url(self) -> Optional[str]:
        """Return normalized API base URL when configured, else None."""
        raw = (self.api_base_url or "").strip().rstrip("/")
        return raw or None

    def is_api_mode_enabled(self) -> bool:
        """Return True when Streamlit should route workflow/data operations via FastAPI."""
        return self.get_normalized_api_base_url() is not None

    def get_cors_origins(self) -> List[str]:
        """Parse configured CORS origins safely without wildcard+credentials issues."""
        if self.cors_allowed_origins and self.cors_allowed_origins.strip():
            return [
                origin.strip()
                for origin in self.cors_allowed_origins.split(",")
                if origin.strip()
            ]
        if self.is_production():
            return []
        return [
            "http://localhost:8501",
            "http://127.0.0.1:8501",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]

    def validate_production_security(self) -> None:
        """Fail closed if unsafe defaults or disallowed algorithms are configured."""
        if self.jwt_algorithm not in ALLOWED_JWT_ALGORITHMS:
            raise RuntimeError(
                f"Unsupported JWT algorithm '{self.jwt_algorithm}'. "
                f"Allowed: {sorted(ALLOWED_JWT_ALGORITHMS)}"
            )

        if not self.is_production():
            return

        errors: List[str] = []
        secret = (self.jwt_secret_key or "").strip()
        if not secret or secret == DEV_DEFAULT_JWT_SECRET or len(secret) < 32:
            errors.append(
                "JWT_SECRET_KEY must be overridden with a high-entropy secret of at least 32 characters in production."
            )

        if (self.default_admin_password or "").strip() == DEV_DEFAULT_ADMIN_PASSWORD:
            errors.append(
                "DEFAULT_ADMIN_PASSWORD must not retain the insecure development default in production."
            )

        if "*" in self.get_cors_origins():
            errors.append(
                "CORS_ALLOWED_ORIGINS must not contain wildcard '*' in production."
            )

        if errors:
            raise RuntimeError(
                "Production security configuration check failed: " + " ".join(errors)
            )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
