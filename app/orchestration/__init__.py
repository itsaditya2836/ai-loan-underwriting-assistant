"""Orchestration package for multi-agent loan underwriting workflow."""

from app.orchestration.consistency import (
    AUTHORITATIVE_SOURCES,
    check_cross_agent_consistency,
    validate_anomaly_output,
    validate_applicant_data,
    validate_document_output,
    validate_eligibility_output,
    validate_risk_output,
)
from app.orchestration.errors import (
    AgentExecutionError,
    ApplicantNotFoundError,
    OrchestrationError,
    PipelineConfigurationError,
)


def __getattr__(name: str):
    """Lazily expose orchestrator symbols to avoid circular imports with agents/decision."""
    if name in ("ORCHESTRATOR_VERSION", "UnderwritingOrchestrator"):
        from app.orchestration.orchestrator import (
            ORCHESTRATOR_VERSION,
            UnderwritingOrchestrator,
        )

        return {
            "ORCHESTRATOR_VERSION": ORCHESTRATOR_VERSION,
            "UnderwritingOrchestrator": UnderwritingOrchestrator,
        }[name]
    if name in (
        "InvalidHumanReviewResumeError",
        "LangGraphUnderwritingOrchestrator",
        "WorkflowConflictError",
        "WorkflowResumptionError",
    ):
        from app.orchestration.langgraph_workflow import (
            InvalidHumanReviewResumeError,
            LangGraphUnderwritingOrchestrator,
            WorkflowConflictError,
            WorkflowResumptionError,
        )

        return {
            "InvalidHumanReviewResumeError": InvalidHumanReviewResumeError,
            "LangGraphUnderwritingOrchestrator": LangGraphUnderwritingOrchestrator,
            "WorkflowConflictError": WorkflowConflictError,
            "WorkflowResumptionError": WorkflowResumptionError,
        }[name]
    if name in (
        "UnderwritingWorkflowService",
        "WorkflowExecutionResult",
        "get_workflow_service",
        "reset_workflow_service",
        "set_workflow_service",
    ):
        from app.orchestration.service import (
            UnderwritingWorkflowService,
            WorkflowExecutionResult,
            get_workflow_service,
            reset_workflow_service,
            set_workflow_service,
        )

        return {
            "UnderwritingWorkflowService": UnderwritingWorkflowService,
            "WorkflowExecutionResult": WorkflowExecutionResult,
            "get_workflow_service": get_workflow_service,
            "reset_workflow_service": reset_workflow_service,
            "set_workflow_service": set_workflow_service,
        }[name]
    if name in (
        "LANGGRAPH_PIPELINE_VERSION",
        "persist_legacy_audit_projection",
        "project_case_state_to_audit_run",
        "project_case_state_to_ui_context",
    ):
        from app.orchestration.legacy_projection import (
            LANGGRAPH_PIPELINE_VERSION,
            persist_legacy_audit_projection,
            project_case_state_to_audit_run,
            project_case_state_to_ui_context,
        )

        return {
            "LANGGRAPH_PIPELINE_VERSION": LANGGRAPH_PIPELINE_VERSION,
            "persist_legacy_audit_projection": persist_legacy_audit_projection,
            "project_case_state_to_audit_run": project_case_state_to_audit_run,
            "project_case_state_to_ui_context": project_case_state_to_ui_context,
        }[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AUTHORITATIVE_SOURCES",
    "AgentExecutionError",
    "ApplicantNotFoundError",
    "ORCHESTRATOR_VERSION",
    "OrchestrationError",
    "PipelineConfigurationError",
    "UnderwritingOrchestrator",
    "check_cross_agent_consistency",
    "validate_anomaly_output",
    "validate_applicant_data",
    "validate_document_output",
    "validate_eligibility_output",
    "validate_risk_output",
]
