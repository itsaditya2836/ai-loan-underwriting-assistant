"""Provider-independent Pydantic request, response, usage, and health contracts."""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Type

from pydantic import BaseModel, ConfigDict, Field

from config.settings import GroqReasoningEffort, LLMProviderProfile


class LLMProviderName(str, Enum):
    """Officially supported LLM providers."""

    GEMINI = "gemini"
    GROQ = "groq"


class LLMToolDefinition(BaseModel):
    """Extensible tool/function declaration metadata reserved for Phase 2B+ agents."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    description: str = Field(..., min_length=1, max_length=1024)
    parameters_schema: Dict[str, Any] = Field(default_factory=dict)


class LLMGenerationRequest(BaseModel):
    """Unified request model accepted by ProviderManager and all LLM adapters."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    prompt: str = Field(..., min_length=1, description="User/task prompt")
    system_prompt: Optional[str] = Field(
        default=None, description="Optional system instruction"
    )
    response_schema: Optional[Type[BaseModel]] = Field(
        default=None,
        description="Optional Pydantic BaseModel class for structured output validation",
    )
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, gt=0)
    timeout_seconds: Optional[float] = Field(default=None, gt=0.0, le=300.0)
    application_id: Optional[str] = Field(
        default=None,
        description="Optional application identifier for telemetry correlation",
    )
    run_id: Optional[str] = Field(
        default=None,
        description="Optional underwriting run ID for telemetry correlation",
    )
    provider_override: Optional[str] = Field(
        default=None, description="Explicit per-run/per-call provider override"
    )
    model_override: Optional[str] = Field(
        default=None, description="Explicit per-run/per-call model override"
    )
    allow_fallback: bool = True
    tools: Optional[List[LLMToolDefinition]] = Field(
        default=None,
        description="Reserved extensible tool declarations (inactive in Phase 2A)",
    )
    request_id: str = Field(default_factory=lambda: uuid.uuid4().hex)


class StructuredOutputIssue(BaseModel):
    category: str
    field_path: str


class StructuredOutputDiagnostic(BaseModel):
    """Safe validation categories and paths derived only from the local schema."""

    stage: Literal[
        "json_parsing",
        "schema_validation",
        "empty_response",
        "output_truncated",
        "provider_refusal",
        "unexpected_finish_reason",
        "model_attribution",
    ]
    error_count: int
    issues: list[StructuredOutputIssue] = Field(default_factory=list)


class ProviderErrorDiagnostic(BaseModel):
    """Allowlisted information from an upstream HTTP error."""

    http_status: int = Field(ge=100, le=599)
    category: Literal[
        "invalid_request_parameter",
        "unsupported_schema_construct",
        "invalid_strict_schema",
        "provider_structured_generation_failure",
        "unsupported_reasoning_configuration",
        "authentication",
        "rate_limit",
        "upstream_failure",
        "unknown_provider_rejection",
    ]
    provider_error_type: Optional[
        Literal[
            "invalid_request_error",
            "authentication_error",
            "rate_limit_error",
            "server_error",
        ]
    ] = None
    provider_error_code: Optional[
        Literal[
            "json_validate_failed",
            "invalid_json_schema",
            "invalid_schema",
            "unsupported_schema_keyword",
            "unsupported_schema_construct",
            "unsupported_parameter",
            "invalid_parameter",
            "unsupported_value",
            "invalid_api_key",
            "rate_limit_exceeded",
        ]
    ] = None
    parameter_category: Optional[
        Literal[
            "structured_output",
            "reasoning",
            "completion_limit",
            "model",
            "sampling",
            "messages",
            "streaming",
            "unsupported_openai_option",
        ]
    ] = None
    validation_stage: Optional[
        Literal[
            "request_parameter_validation",
            "provider_schema_validation",
            "provider_generation_validation",
        ]
    ] = None
    schema_field_path: Optional[str] = None
    failed_generation_present: bool = False


class LLMUsageMetadata(BaseModel):
    """Normalized token usage counts (strictly nullable when omitted by provider)."""

    input_tokens: Optional[int] = Field(default=None, ge=0)
    output_tokens: Optional[int] = Field(default=None, ge=0)
    total_tokens: Optional[int] = Field(default=None, ge=0)
    thinking_tokens: Optional[int] = Field(default=None, ge=0)
    returned_model: Optional[str] = None
    finish_reason: Optional[str] = None
    output_truncated: bool = False


class LLMGenerationResponse(LLMUsageMetadata):
    """Provider-independent response contract returned to application callers."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    success: bool
    provider: str
    model: str
    content: Optional[str] = None
    structured_output: Optional[Any] = None
    validation_diagnostic: Optional[StructuredOutputDiagnostic] = None
    provider_error_diagnostic: Optional[ProviderErrorDiagnostic] = None
    estimated_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    cost_basis: Optional[str] = None
    reservation_id: Optional[str] = None
    reservation_status: Optional[str] = None
    latency_ms: float = Field(default=0.0, ge=0.0)
    fallback_used: bool = False
    fallback_reason: Optional[str] = None
    credential_slot: Optional[str] = None
    key_rotations: int = 0
    request_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    error_code: Optional[str] = None
    error_message: Optional[str] = None


class SpecialistProviderRoute(BaseModel):
    """Configured provider and requested model, without credential material."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Optional[str] = None
    model: Optional[str] = None


class WorkflowProviderRouting(BaseModel):
    """Effective plan pinned for the workflow. Supplementary passes inherit it."""

    model_config = ConfigDict(extra="forbid")

    profile: Optional[LLMProviderProfile] = None
    specialists: dict[str, SpecialistProviderRoute]
    gemini_credential_slot: Optional[Literal["1", "2", "3", "4"]] = None
    groq_reasoning_effort: Optional[GroqReasoningEffort] = None
    fallback: Optional[SpecialistProviderRoute] = None


class AdvisoryCallAudit(BaseModel):
    """Normalized details for a specialist advisory attempt."""

    model_config = ConfigDict(extra="forbid")

    requested: SpecialistProviderRoute
    returned_model: Optional[str] = None
    structured_output_valid: bool
    degraded: bool
    reasoning_tokens: Optional[int] = Field(default=None, ge=0)
    reservation_id: Optional[str] = None
    reservation_status: Optional[str] = None
    cost_basis: Optional[str] = None
    validation_diagnostic: Optional[StructuredOutputDiagnostic] = None
    provider_error_diagnostic: Optional[ProviderErrorDiagnostic] = None


class WorkflowProviderAudit(BaseModel):
    """Structured extension to the existing execution-audit routing decision."""

    model_config = ConfigDict(extra="forbid")

    profile: Optional[LLMProviderProfile] = None
    route: Optional[SpecialistProviderRoute] = None
    plan: Optional[WorkflowProviderRouting] = None
    advisory: Optional[AdvisoryCallAudit] = None


class LLMProviderHealth(BaseModel):
    """Configuration and initialization readiness snapshot for an LLM provider."""

    provider: str
    configured: bool
    client_initialized: bool
    connectivity_verified: bool = False
    model: Optional[str] = None
    status: str = "DISABLED"
    details: str = ""
