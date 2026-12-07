"""Orchestrator Agent module.

Coordinates the specialized multi-agent workflow, managing execution order,
data pipelines between agents, and state progression through the underwriting pipeline.
"""

from typing import TYPE_CHECKING, Any, List, Optional

from app.schemas.applicant import Applicant, Document
from app.schemas.underwriting import UnderwritingAnalysisResult
from app.utils.helpers import get_logger

if TYPE_CHECKING:
    from app.orchestration.orchestrator import UnderwritingOrchestrator

logger = get_logger(__name__)


class OrchestratorAgent:
    """Master orchestrator agent coordinating specialized underwriting agents.

    Provides a clean agent facade wrapping the UnderwritingOrchestrator engine.
    """

    def __init__(
        self,
        orchestrator: Optional["UnderwritingOrchestrator"] = None,
    ) -> None:
        """Initialize the OrchestratorAgent."""
        if orchestrator is None:
            from app.orchestration.orchestrator import UnderwritingOrchestrator

            self.orchestrator = UnderwritingOrchestrator()
        else:
            self.orchestrator = orchestrator
        logger.info("OrchestratorAgent initialized.")

    def run_pipeline(
        self,
        applicant: Applicant,
        documents: Optional[List[Document]] = None,
        package_dir: Optional[str] = None,
    ) -> UnderwritingAnalysisResult:
        """Execute the end-to-end multi-agent underwriting workflow.

        Args:
            applicant: Pre-loaded Applicant profile model.
            documents: Optional list of Document objects.
            package_dir: Optional path to physical document directory.

        Returns:
            UnderwritingAnalysisResult containing all analytical agent findings.
        """
        return self.orchestrator.run_pipeline(
            applicant=applicant, documents=documents, package_dir=package_dir
        )

    def process(
        self,
        application_id: str,
        package_dir: Optional[str] = None,
    ) -> UnderwritingAnalysisResult:
        """Process an application by identifier.

        Args:
            application_id: Unique application identifier (e.g. 'APP0001').
            package_dir: Optional path to document directory.

        Returns:
            UnderwritingAnalysisResult.
        """
        return self.orchestrator.process(
            application_id=application_id, package_dir=package_dir
        )

    def start_langgraph_workflow(
        self,
        application_id: str,
        *,
        applicant: Optional[Any] = None,
        initial_state: Optional[Any] = None,
        package_dir: Optional[str] = None,
        thread_id: Optional[str] = None,
        run_id: Optional[str] = None,
        interrupt_on_review: Optional[bool] = None,
        use_existing_documents: Optional[bool] = None,
        service: Optional[Any] = None,
        **service_kwargs: Any,
    ) -> Any:
        """Start a persistent Phase 2D LangGraph workflow while keeping legacy APIs intact."""
        from app.orchestration.service import UnderwritingWorkflowService

        workflow_service = service
        if workflow_service is None:
            kwargs = dict(service_kwargs)
            if "applicants_data_path" not in kwargs:
                applicants_path = getattr(
                    self.orchestrator, "applicants_data_path", None
                )
                if applicants_path is not None:
                    kwargs["applicants_data_path"] = applicants_path
            if "documents_dir" not in kwargs:
                docs_dir = getattr(self.orchestrator, "documents_dir", None)
                if docs_dir is not None:
                    kwargs["documents_dir"] = docs_dir
            workflow_service = UnderwritingWorkflowService(**kwargs)

        return workflow_service.start_workflow(
            application_id=application_id,
            applicant=applicant,
            initial_state=initial_state,
            package_dir=package_dir,
            thread_id=thread_id,
            run_id=run_id,
            interrupt_on_review=interrupt_on_review,
            use_existing_documents=use_existing_documents,
        )
