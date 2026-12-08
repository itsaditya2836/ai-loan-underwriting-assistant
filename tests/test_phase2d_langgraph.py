"""Comprehensive Phase 2D verification tests: LangGraph orchestration, persistence,
human-review interrupts, crash recovery, atomic SQLite budget enforcement, and concurrency.
"""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest
from google.genai import errors as genai_errors
from pydantic import BaseModel, Field

from app.agents import VerificationAgent
from app.agents.orchestrator import OrchestratorAgent
from app.agents.risk_agent import CREDIT_RISK_MAX_OUTPUT_TOKENS
from app.agents.verification_agent import (
    VERIFICATION_MAX_OUTPUT_TOKENS,
    VerificationStatus,
)
from app.auth.models import Role, User
from app.database.workflow_store import (
    DuplicateSettlementError,
    get_case_budget_summary,
    mark_abandoned_reservations,
    reserve_llm_budget,
    settle_llm_budget,
)
from app.llm import (
    GeminiProvider,
    GroqProvider,
    LLMGenerationRequest,
    ProviderManager,
)
from app.llm.exceptions import LLMErrorCode
from app.orchestration import (
    InvalidHumanReviewResumeError,
    LangGraphUnderwritingOrchestrator,
    UnderwritingWorkflowService,
    WorkflowExecutionResult,
    WorkflowResumptionError,
)
from app.orchestration.langgraph_state import (
    _merge_workflow_metadata,
    build_allowed_msgpack_modules,
    build_checkpoint_serializer,
)
from app.schemas import (
    AgentExecutionMetadata,
    AgentIdentifier,
    AgentLifecycleStatus,
    Applicant,
    BudgetReservationStatus,
    CaseIdentity,
    CaseWorkflowStatus,
    ClassifiedDocument,
    DocumentPackageResult,
    DocumentProcessingState,
    EvidenceReference,
    EvidenceSourceType,
    ExtractedField,
    HumanReviewAction,
    LoanCaseState,
    ReviewStatus,
    WorkflowMetadataState,
)
from config.settings import Settings

# ---------------------------------------------------------------------------
# Local test schemas & deterministic schema-aware mock adapters
# ---------------------------------------------------------------------------


class _SyntheticCheck(BaseModel):
    status: str = Field(..., min_length=1)
    score: float = 0.9


def _sample_applicant(
    *,
    applicant_id: str = "APP9001",
    name: str = "Meera Nair",
    monthly_income: float = 125000.0,
    existing_emi: float = 10000.0,
    loan_amount: float = 500000.0,
    loan_tenure: int = 36,
    credit_score: int = 785,
) -> Applicant:
    return Applicant(
        applicant_id=applicant_id,
        name=name,
        age=32,
        employment_type="Salaried",
        employment_years=6.0,
        monthly_income=monthly_income,
        existing_emi=existing_emi,
        loan_amount=loan_amount,
        loan_tenure=loan_tenure,
        credit_score=credit_score,
        bank_balance=420000.0,
        monthly_expenses=24000.0,
        number_of_dependents=1,
    )


def _consistent_fields(app: Applicant) -> Dict[str, ExtractedField]:
    return {
        "applicant_id": ExtractedField(
            field_name="applicant_id",
            value=app.applicant_id,
            confidence=0.98,
            source_document="loan_application.pdf",
            page_number=1,
            evidence="Applicant ID verified on application form",
        ),
        "applicant_name": ExtractedField(
            field_name="applicant_name",
            value=app.name,
            confidence=0.97,
            source_document="identity_proof.pdf",
            page_number=1,
            evidence="Applicant name matches identity card",
        ),
        "age": ExtractedField(
            field_name="age",
            value=app.age,
            confidence=0.96,
            source_document="identity_proof.pdf",
            page_number=1,
            evidence="DOB yields consistent age",
        ),
        "employment_type": ExtractedField(
            field_name="employment_type",
            value=app.employment_type,
            confidence=0.95,
            source_document="employment_proof.pdf",
            page_number=1,
            evidence="Employer verification letter",
        ),
        "net_salary": ExtractedField(
            field_name="net_salary",
            value=app.monthly_income,
            confidence=0.96,
            source_document="salary_slip.pdf",
            page_number=1,
            evidence="Monthly net pay on salary slip",
        ),
        "bank_balance": ExtractedField(
            field_name="bank_balance",
            value=app.bank_balance,
            confidence=0.95,
            source_document="bank_statement.pdf",
            page_number=1,
            evidence="Closing balance in statement",
        ),
        "existing_emi": ExtractedField(
            field_name="existing_emi",
            value=app.existing_emi,
            confidence=0.94,
            source_document="bank_statement.pdf",
            page_number=1,
            evidence="Observed EMI debit",
        ),
        "loan_amount": ExtractedField(
            field_name="loan_amount",
            value=app.loan_amount,
            confidence=0.97,
            source_document="loan_application.pdf",
            page_number=1,
            evidence="Requested principal amount",
        ),
        "loan_tenure": ExtractedField(
            field_name="loan_tenure",
            value=app.loan_tenure,
            confidence=0.97,
            source_document="loan_application.pdf",
            page_number=1,
            evidence="Requested loan tenure months",
        ),
        "credit_score": ExtractedField(
            field_name="credit_score",
            value=app.credit_score,
            confidence=0.96,
            source_document="credit_report.pdf",
            page_number=1,
            evidence="Bureau score summary",
        ),
    }


def _seed_case_state(
    app: Applicant,
    *,
    documents_missing: Optional[List[str]] = None,
    low_confidence_salary: bool = False,
) -> LoanCaseState:
    fields = _consistent_fields(app)
    if low_confidence_salary:
        fields["net_salary"] = ExtractedField(
            field_name="net_salary",
            value=app.monthly_income * 0.45,
            confidence=0.52,
            source_document="salary_slip.pdf",
            page_number=1,
            evidence="Blurred salary figure",
        )
    missing = list(documents_missing or [])
    docs: List[ClassifiedDocument] = []
    for fname, dtype in [
        ("loan_application.pdf", "loan_application"),
        ("identity_proof.pdf", "identity_document"),
        ("salary_slip.pdf", "salary_slip"),
        ("bank_statement.pdf", "bank_statement"),
        ("credit_report.pdf", "credit_report"),
        ("employment_proof.pdf", "employment_letter"),
    ]:
        if dtype in missing:
            continue
        matching_fields = {
            k: v for k, v in fields.items() if v.source_document == fname
        }
        docs.append(
            ClassifiedDocument(
                document_id=fname,
                file_path=f"/synthetic/{app.applicant_id}/{fname}",
                document_type=dtype,
                classification_confidence=0.97,
                classification_evidence=f"SYNTHETIC_{dtype.upper()}",
                extracted_fields=matching_fields,
            )
        )
    pkg = DocumentPackageResult(
        applicant_id=app.applicant_id,
        package_dir=f"synthetic://{app.applicant_id}",
        documents_found=docs,
        documents_missing=missing,
        all_extracted_fields=fields,
        is_complete=not missing,
        processing_status="completed" if not missing else "partial",
    )
    doc_state = DocumentProcessingState.from_document_package_result(pkg)
    doc_state.evidence_references.append(
        EvidenceReference(
            evidence_id=f"EV-DOC-{app.applicant_id}",
            source_type=EvidenceSourceType.ORIGINAL_DOCUMENT,
            source_document="loan_application.pdf",
            document_id="loan_application.pdf",
            page_number=1,
            field_or_section="applicant_id",
            extracted_value_ref=app.applicant_id,
        )
    )
    return LoanCaseState(
        identity=CaseIdentity(
            application_id=app.applicant_id,
            applicant_id=app.applicant_id,
        ),
        applicant_profile=app,
        documents=doc_state,
    )


def _schema_payload_for(schema_obj: Any) -> Dict[str, Any]:
    name = getattr(schema_obj, "__name__", "") or str(schema_obj)
    if "LLMExtractionReviewSchema" in name:
        return {
            "overall_assessment": "Mocked extraction evaluation completed cleanly.",
            "field_notes": [],
        }
    if "LLMVerificationReviewSchema" in name:
        return {
            "reviewer_summary": "Mocked verification comparison completed.",
            "discrepancy_interpretations": [],
        }
    if "LLMFinancialReviewSchema" in name:
        return {
            "overall_commentary": "Mocked financial metrics reviewed.",
            "observations": [],
        }
    if "LLMFraudInvestigationSchema" in name:
        return {
            "investigation_summary": "Mocked anomaly triage completed.",
            "interpretations": [],
        }
    if "LLMCreditRiskReviewSchema" in name:
        return {
            "underwriter_explanation": "Mocked credit risk drivers summarized.",
            "verification_recommendations": ["Verify primary income credit"],
            "uncertainty_summary": None,
            "referenced_evidence_ids": [],
        }
    if "LLMDecisionSynthesisSchema" in name:
        return {
            "executive_summary": "Mocked decision synthesis recommends human review.",
            "cross_agent_conflicts": [],
            "underwriter_questions": ["Confirm original bank statement balance"],
            "referenced_evidence_ids": [],
        }
    return {"status": "ok", "score": 0.95}


def _make_schema_aware_gemini_client(call_log: Optional[List[str]] = None) -> MagicMock:
    fake_client = MagicMock()

    def _generate_content(*, model: str, contents: Any, config: Any = None):
        schema_obj = getattr(config, "response_schema", None)
        schema_name = getattr(schema_obj, "__name__", str(schema_obj))
        if call_log is not None:
            call_log.append(schema_name)
        payload = json.dumps(_schema_payload_for(schema_obj))
        return SimpleNamespace(
            text=payload,
            usage_metadata=SimpleNamespace(
                prompt_token_count=40,
                candidates_token_count=20,
                total_token_count=60,
            ),
        )

    fake_client.models.generate_content.side_effect = _generate_content
    return fake_client


def _make_schema_aware_groq_client() -> MagicMock:
    fake_client = MagicMock()

    def _create(**kwargs: Any):
        fmt = kwargs.get("response_format", {})
        schema_name = (fmt.get("json_schema") or {}).get("name", "")
        payload = json.dumps(_schema_payload_for(schema_name))
        return SimpleNamespace(
            model="openai/gpt-oss-20b",
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=payload), finish_reason="stop"
                )
            ],
            usage=SimpleNamespace(
                prompt_tokens=30,
                completion_tokens=15,
                total_tokens=45,
            ),
        )

    fake_client.chat.completions.create.side_effect = _create
    return fake_client


def _make_settings(
    tmp_path: Path,
    *,
    db_name: str = "state.db",
    checkpoint_name: str = "checkpoints.db",
    max_calls: int = 25,
    max_cost: float = 0.05,
    groq_enabled: bool = False,
    fallback_enabled: bool = False,
    fail_closed: bool = True,
) -> Settings:
    db_path = (tmp_path / db_name).resolve()
    cp_path = (tmp_path / checkpoint_name).resolve()
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{db_path}",
        langgraph_checkpoint_db_path=str(cp_path),
        default_llm_provider="gemini",
        gemini_enabled=True,
        gemini_api_key="AIzaTestSecretKeyShouldNeverLeak987654",
        gemini_model="gemini-3.1-flash-lite",
        groq_enabled=groq_enabled,
        groq_api_key="gsk_TestSecretKeyShouldNeverLeak987654" if groq_enabled else None,
        groq_model="openai/gpt-oss-20b",
        llm_fallback_enabled=fallback_enabled,
        llm_fallback_provider="groq" if fallback_enabled else None,
        llm_fallback_model="openai/gpt-oss-20b" if fallback_enabled else None,
        llm_max_retries=0,
        llm_max_calls_per_case=max_calls,
        llm_max_estimated_cost_per_case=max_cost,
        llm_budget_fail_closed=fail_closed,
        workflow_interrupt_on_review=True,
    )


def _make_manager(
    settings: Settings,
    *,
    gemini_client: Optional[MagicMock] = None,
    groq_client: Optional[MagicMock] = None,
) -> ProviderManager:
    factories: Dict[str, Any] = {
        "gemini": lambda _p, m, t: GeminiProvider(
            api_key=settings.gemini_api_key or "AIzaTestSecret",
            model_name=m,
            timeout_seconds=t,
            client=gemini_client or _make_schema_aware_gemini_client(),
        )
    }
    if settings.groq_enabled:
        factories["groq"] = lambda _p, m, t: GroqProvider(
            api_key=settings.groq_api_key or "gsk_TestSecret",
            model_name=m,
            timeout_seconds=t,
            client=groq_client or _make_schema_aware_groq_client(),
        )
    return ProviderManager(settings=settings, adapter_factories=factories)


# ---------------------------------------------------------------------------
# 1. Graph execution, parallel branches & conditional routing
# ---------------------------------------------------------------------------


def test_end_to_end_seven_agent_graph_with_mocked_llm_and_shared_manager(
    tmp_path: Path,
):
    """All 7 specialists run via one shared ProviderManager and interrupt cleanly for review."""
    llm_calls: List[str] = []
    settings = _make_settings(tmp_path)
    pm = _make_manager(
        settings, gemini_client=_make_schema_aware_gemini_client(llm_calls)
    )
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    app = _sample_applicant(applicant_id="APP9101")
    seeded = _seed_case_state(app)

    result = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        use_existing_documents=True,
    )

    assert isinstance(result, WorkflowExecutionResult)
    assert result.interrupted is True
    assert result.status == "awaiting_human_review"
    assert result.case_state is not None
    assert result.case_state.decision_reasoning.human_review_required is True
    assert result.case_state.decision_reasoning.final_loan_execution_authorized is False

    # Every one of the 7 specialists shares the single ProviderManager instance
    for attr in (
        "extraction_agent",
        "verification_agent",
        "financial_agent",
        "fraud_agent",
        "credit_risk_agent",
        "decision_agent",
    ):
        assert getattr(service.orchestrator, attr).provider_manager is pm

    # All LLM-enabled specialists executed cleanly under one shared ProviderManager
    assert set(llm_calls) >= {
        "LLMExtractionReviewSchema",
        "LLMFinancialReviewSchema",
        "LLMCreditRiskReviewSchema",
        "LLMDecisionSynthesisSchema",
    }

    # Parallel fan-out statuses merged deterministically without clobbering siblings
    statuses = result.case_state.workflow.agent_execution_statuses
    for agent_id in (
        AgentIdentifier.ORCHESTRATOR,
        AgentIdentifier.EXTRACTION_EVALUATION,
        AgentIdentifier.VERIFICATION,
        AgentIdentifier.FRAUD_INVESTIGATION,
        AgentIdentifier.FINANCIAL_ANALYSIS,
        AgentIdentifier.CREDIT_RISK,
        AgentIdentifier.UNDERWRITING_DECISION,
    ):
        assert agent_id.value in statuses

    budget = service.get_budget_summary(application_id=app.applicant_id)
    assert budget["active_calls"] == len(llm_calls)
    assert budget["settled_total_usd"] > 0.0


def test_conditional_routing_missing_documents_and_extraction_conflicts(
    tmp_path: Path,
):
    """Missing documents and low-confidence fields trigger explicit conditional routing."""
    settings = _make_settings(tmp_path)
    pm = _make_manager(settings)
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    app = _sample_applicant(applicant_id="APP9102")
    seeded = _seed_case_state(
        app,
        documents_missing=["salary_slip"],
        low_confidence_salary=True,
    )

    result = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        use_existing_documents=True,
    )

    assert result.interrupted is True
    assert result.case_state is not None
    assert "salary_slip" in result.case_state.documents.documents_missing
    assert any(
        "missing_docs:" in r or "route_cond:" in r for r in result.routing_decisions
    )
    assert result.case_state.decision_reasoning.final_loan_execution_authorized is False


def test_specialist_failure_preserved_and_no_premature_approval(tmp_path: Path):
    """If VerificationAgent fails inside parallel fan-out, state stays failed/partial and never approves."""

    class _ExplodingVerificationAgent(VerificationAgent):
        def run(self, input_contract: Any, **kwargs: Any):
            raise RuntimeError("Simulated verification subsystem failure")

    settings = _make_settings(tmp_path)
    pm = _make_manager(settings)
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        enable_llm=True,
        verification_agent=_ExplodingVerificationAgent(
            provider_manager=pm, enable_llm=True
        ),
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    app = _sample_applicant(applicant_id="APP9103")
    seeded = _seed_case_state(app)

    result = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        use_existing_documents=True,
    )

    assert result.interrupted is True
    assert result.case_state is not None
    ver_meta = result.case_state.workflow.agent_execution_statuses.get(
        AgentIdentifier.VERIFICATION.value
    )
    assert ver_meta is not None
    assert ver_meta.status == AgentLifecycleStatus.FAILED
    assert result.case_state.verification.status == AgentLifecycleStatus.FAILED
    assert "route_cond:specialist_failure_detected" in ",".join(
        result.routing_decisions
    )
    assert result.case_state.decision_reasoning.final_loan_execution_authorized is False
    # Failed step must NOT be promoted to completed or auto-approved
    assert result.case_state.decision_reasoning.recommendation is not None
    assert result.case_state.decision_reasoning.recommendation.value != "APPROVE"


def test_unexpected_node_exception_returns_typed_failure_with_partial_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Unexpected graph exceptions yield typed failure Result without losing prior SQLite snapshot."""
    settings = _make_settings(tmp_path)
    pm = _make_manager(settings)

    def _boom(_self, _state):
        raise ValueError("Injected fatal graph step exception")

    monkeypatch.setattr(LangGraphUnderwritingOrchestrator, "_node_credit_risk", _boom)

    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        enable_llm=False,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )
    app = _sample_applicant(applicant_id="APP9104")
    seeded = _seed_case_state(app)

    res = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        thread_id="thread-boom-9104",
        use_existing_documents=True,
    )
    assert res.status == "failed"
    assert res.error_code == "ValueError"
    assert "Injected fatal graph step exception" in (res.error_message or "")
    # Earlier specialists persisted to snapshot store must still be recoverable!
    recovered = service.get_workflow_state(application_id=app.applicant_id)
    assert recovered is not None
    assert recovered.identity.application_id == app.applicant_id


def test_parallel_workflow_metadata_reducer_preserves_siblings_and_dedupes():
    """WorkflowMetadataState reducer combines parallel branches without losing sibling statuses."""
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    left = WorkflowMetadataState(
        workflow_status=CaseWorkflowStatus.EVALUATING,
        state_version=2,
        agent_execution_statuses={
            AgentIdentifier.VERIFICATION.value: AgentExecutionMetadata(
                execution_id="ex-v",
                agent_id=AgentIdentifier.VERIFICATION,
                status=AgentLifecycleStatus.COMPLETED,
                completed_at=t0,
            )
        },
        execution_history=[
            AgentExecutionMetadata(
                execution_id="ex-v",
                agent_id=AgentIdentifier.VERIFICATION,
                status=AgentLifecycleStatus.COMPLETED,
            )
        ],
        errors=["err-a"],
    )
    right = WorkflowMetadataState(
        workflow_status=CaseWorkflowStatus.EVALUATING,
        state_version=2,
        agent_execution_statuses={
            AgentIdentifier.FRAUD_INVESTIGATION.value: AgentExecutionMetadata(
                execution_id="ex-f",
                agent_id=AgentIdentifier.FRAUD_INVESTIGATION,
                status=AgentLifecycleStatus.COMPLETED,
                completed_at=t0,
            )
        },
        execution_history=[
            AgentExecutionMetadata(
                execution_id="ex-f",
                agent_id=AgentIdentifier.FRAUD_INVESTIGATION,
                status=AgentLifecycleStatus.COMPLETED,
            )
        ],
        errors=["err-a", "err-b"],
    )
    merged = _merge_workflow_metadata(left, right)
    assert set(merged.agent_execution_statuses.keys()) == {
        AgentIdentifier.VERIFICATION.value,
        AgentIdentifier.FRAUD_INVESTIGATION.value,
    }
    assert len(merged.execution_history) == 2
    assert merged.errors == ["err-a", "err-b"]
    assert merged.state_version == 3
    assert merged.human_review_required is True


# ---------------------------------------------------------------------------
# 2. Checkpointing, process-restart recovery & human review interrupt/resume
# ---------------------------------------------------------------------------


def test_checkpoint_strict_msgpack_and_human_review_interrupt_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Strict msgpack SqliteSaver checkpoints survive process restart, reject invalid resume, and resume selectively."""
    monkeypatch.setenv("LANGGRAPH_STRICT_MSGPACK", "true")
    serializer = build_checkpoint_serializer()
    allowed = build_allowed_msgpack_modules()
    assert ("app.schemas.case_state", "LoanCaseState") in allowed
    assert serializer is not None

    llm_calls: List[str] = []
    settings = _make_settings(tmp_path)
    pm1 = _make_manager(
        settings, gemini_client=_make_schema_aware_gemini_client(llm_calls)
    )
    service1 = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm1,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    app = _sample_applicant(applicant_id="APP9201")
    seeded = _seed_case_state(app)

    start_res = service1.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        thread_id="thread-restart-9201",
        use_existing_documents=True,
    )
    assert start_res.interrupted is True
    assert start_res.status == "awaiting_human_review"
    assert start_res.interrupt_payload is not None
    assert start_res.interrupt_payload["application_id"] == "APP9201"
    assert start_res.interrupt_payload["human_review_required"] is True
    assert start_res.interrupt_payload["final_loan_execution_authorized"] is False
    assert "LLMDecisionSynthesisSchema" in llm_calls
    assert len(llm_calls) >= 4

    supervisor_user = User(
        user_id="uw_senior_1",
        username="uw_senior_1",
        full_name="Senior Underwriter",
        email="uw_senior_1@example.com",
        password_hash="not-used-in-test",
        role=Role.SUPERVISOR,
        is_active=True,
        is_locked=False,
    )

    loan_officer_user = User(
        user_id="lo1",
        username="lo1",
        full_name="Loan Officer One",
        email="lo1@example.com",
        password_hash="not-used-in-test",
        role=Role.LOAN_OFFICER,
        is_active=True,
        is_locked=False,
    )

    # Reject invalid / unauthorized / wrong-application / generic resume payloads WITHOUT corrupting checkpoint
    for bad_payload, bad_user in (
        ("approved", supervisor_user),
        (True, supervisor_user),
        (
            {
                "application_id": "APP9201",
                "reviewer_role": "SUPERVISOR",
                "action": "APPROVE",
                "decision_reason": "Unauthorized role spoofing via body",
            },
            loan_officer_user,
        ),
        (
            {
                "application_id": "APP9201",
                "action": "APPROVE",
                "decision_reason": "Unauthenticated resume attempt",
            },
            None,
        ),
        (
            {
                "application_id": "APP_OTHER",
                "action": "APPROVE",
                "decision_reason": "Wrong application target",
            },
            supervisor_user,
        ),
    ):
        with pytest.raises(InvalidHumanReviewResumeError):
            service1.resume_workflow(
                thread_id="thread-restart-9201",
                review_submission=bad_payload,  # type: ignore[arg-type]
                reviewer_user=bad_user,
            )

    # Simulate process restart with brand-new ProviderManager & UnderwritingWorkflowService
    resumed_calls: List[str] = []
    pm2 = _make_manager(
        settings, gemini_client=_make_schema_aware_gemini_client(resumed_calls)
    )
    service2 = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm2,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    recovered = service2.recover_workflow(thread_id="thread-restart-9201")
    assert recovered.interrupted is True
    assert recovered.status == "awaiting_human_review"

    cp_history = service2.get_checkpoint_history(thread_id="thread-restart-9201")
    assert len(cp_history) >= 3

    # Authorized SUPERVISOR resume selectively runs ONLY post_review_verification -> underwriting_decision -> finalize_workflow
    final_res = service2.resume_workflow(
        thread_id="thread-restart-9201",
        review_submission={
            "application_id": "APP9201",
            "reviewer_id": "uw_senior_1",
            "reviewer_role": "SUPERVISOR",
            "action": HumanReviewAction.APPROVE.value,
            "decision_reason": "Verified bank statement and identity documents directly",
        },
        reviewer_user=supervisor_user,
    )

    assert final_res.interrupted is False
    assert final_res.status == "human_reviewed"
    assert final_res.case_state is not None
    assert final_res.case_state.decision_reasoning.human_review_required is True
    assert (
        final_res.case_state.decision_reasoning.final_loan_execution_authorized is False
    )
    assert final_res.case_state.workflow.human_review_status == ReviewStatus.APPROVED
    assert len(final_res.case_state.workflow.human_review_events) == 1

    # Only post-review VerificationAgent & UnderwritingDecisionAgent ran on resume;
    # Extraction/Financial/Fraud/CreditRisk MUST NOT re-run LLM calls!
    assert "LLMDecisionSynthesisSchema" in resumed_calls
    assert "LLMExtractionReviewSchema" not in resumed_calls
    assert "LLMFinancialReviewSchema" not in resumed_calls
    assert "LLMFraudInvestigationSchema" not in resumed_calls
    assert "LLMCreditRiskReviewSchema" not in resumed_calls

    # Verify DB execution audit records show exact selective nodes and no duplicate execution of intake/fraud/financial/risk
    audit_rows = service2.get_execution_history(thread_id="thread-restart-9201")
    node_counts: Dict[str, int] = {}
    for row in audit_rows:
        node_counts[row["node_name"]] = node_counts.get(row["node_name"], 0) + 1
    assert node_counts["document_intake"] == 1
    assert node_counts["extraction_evaluation"] == 1
    assert node_counts["financial_analysis"] == 1
    assert node_counts["fraud_investigation"] == 1
    assert node_counts["credit_risk"] == 1
    assert node_counts["post_review_verification"] == 1
    assert node_counts["finalize_workflow"] == 1


def test_consistent_status_not_auto_promoted_to_human_verified_without_review(
    tmp_path: Path,
):
    """Consistent sources alone remain CONSISTENT and NEVER become HUMAN_VERIFIED without review."""
    settings = _make_settings(tmp_path)
    pm = _make_manager(settings)
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    app = _sample_applicant(applicant_id="APP9202")
    seeded = _seed_case_state(app)

    res = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        thread_id="thread-consistent-9202",
        interrupt_on_review=False,
        use_existing_documents=True,
    )
    assert res.interrupted is False
    assert res.case_state is not None
    findings_blob = "\n".join(res.case_state.verification.verification_findings)
    assert VerificationStatus.HUMAN_VERIFIED.value not in findings_blob
    assert VerificationStatus.CONSISTENT.value in findings_blob


def test_resume_unknown_or_non_interrupted_thread_raises_resumption_error(
    tmp_path: Path,
):
    settings = _make_settings(tmp_path)
    service = UnderwritingWorkflowService(
        settings=settings,
        enable_llm=False,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )
    supervisor_user = User(
        user_id="uw_senior_1",
        username="uw_senior_1",
        full_name="Senior Underwriter",
        email="uw_senior_1@example.com",
        password_hash="not-used-in-test",
        role=Role.SUPERVISOR,
        is_active=True,
        is_locked=False,
    )
    with pytest.raises(WorkflowResumptionError):
        service.recover_workflow(thread_id="does-not-exist")
    with pytest.raises(WorkflowResumptionError):
        service.resume_workflow(
            thread_id="does-not-exist",
            review_submission={"action": "APPROVE"},
            reviewer_user=supervisor_user,
        )


def test_orchestrator_agent_wrapper_preserves_legacy_api_and_starts_langgraph(
    tmp_path: Path,
):
    settings = _make_settings(tmp_path)
    pm = _make_manager(settings)
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        enable_llm=False,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )
    wrapper = OrchestratorAgent()
    app = _sample_applicant(applicant_id="APP9203")
    res = wrapper.start_langgraph_workflow(
        app.applicant_id,
        applicant=app,
        initial_state=_seed_case_state(app),
        service=service,
        use_existing_documents=True,
    )
    assert res.interrupted is True
    assert res.application_id == "APP9203"


# ---------------------------------------------------------------------------
# 3. Persistent SQLite budget safety, reservations, concurrency & privacy
# ---------------------------------------------------------------------------


def test_atomic_budget_reservation_settlement_headroom_release_and_duplicate_guard(
    tmp_path: Path,
):
    """Unused reserved headroom is released upon settlement, and duplicate settlement is rejected."""
    db_path = str((tmp_path / "budget.db").resolve())
    res, created = reserve_llm_budget(
        db_path=db_path,
        idempotency_key="idem-1",
        application_id="APP9301",
        run_id="RUN1",
        execution_id="EX1",
        provider="gemini",
        model="gemini-3.1-flash-lite",
        estimated_input_tokens=1000,
        estimated_output_tokens=1000,
        reserved_cost_usd=0.01,
        max_calls_per_case=5,
        max_cost_per_case=0.012,
    )
    assert created is True

    # Before settlement, reserving another $0.005 violates committed+reserved <= $0.012!
    from app.database.workflow_store import BudgetConstraintViolationError

    with pytest.raises(BudgetConstraintViolationError):
        reserve_llm_budget(
            db_path=db_path,
            idempotency_key="idem-too-high",
            application_id="APP9301",
            run_id="RUN1",
            execution_id="EX2",
            provider="gemini",
            model="gemini-3.1-flash-lite",
            estimated_input_tokens=500,
            estimated_output_tokens=500,
            reserved_cost_usd=0.005,
            max_calls_per_case=5,
            max_cost_per_case=0.012,
        )

    # Settle EX1 at actual $0.001, freeing $0.009 unused headroom!
    settled, did_settle = settle_llm_budget(
        db_path=db_path,
        reservation_id=res.reservation_id,
        target_status=BudgetReservationStatus.SETTLED,
        settled_cost_usd=0.001,
        cost_basis="PROVIDER_REPORTED_TOKENS",
        actual_input_tokens=100,
        actual_output_tokens=50,
        actual_total_tokens=150,
        settlement_idempotency_key="settle-1",
        raise_on_duplicate=True,
    )
    assert did_settle is True
    assert settled.settled_cost_usd == pytest.approx(0.001)

    # Duplicate settlement with different key must fail cleanly
    with pytest.raises(DuplicateSettlementError):
        settle_llm_budget(
            db_path=db_path,
            reservation_id=res.reservation_id,
            target_status=BudgetReservationStatus.SETTLED,
            settled_cost_usd=0.001,
            cost_basis="PROVIDER_REPORTED_TOKENS",
            settlement_idempotency_key="settle-different",
            raise_on_duplicate=True,
        )

    # Now $0.005 reservation fits cleanly inside $0.012 cap!
    res2, created2 = reserve_llm_budget(
        db_path=db_path,
        idempotency_key="idem-now-fits",
        application_id="APP9301",
        run_id="RUN1",
        execution_id="EX2",
        provider="gemini",
        model="gemini-3.1-flash-lite",
        estimated_input_tokens=500,
        estimated_output_tokens=500,
        reserved_cost_usd=0.005,
        max_calls_per_case=5,
        max_cost_per_case=0.012,
    )
    assert created2 is True
    assert res2.status == BudgetReservationStatus.RESERVED

    # Abandoned cleanup preserves conservative reserved cost toward cap
    abandoned_count = mark_abandoned_reservations(
        db_path=db_path,
        application_id="APP9301",
        older_than_seconds=0.0,
    )
    assert abandoned_count == 1
    summary = get_case_budget_summary("APP9301", db_path=db_path)
    assert (
        sum(
            1
            for r in summary["reservations"]
            if r["status"] == BudgetReservationStatus.ABANDONED.value
        )
        == 1
    )
    assert summary["committed_total_usd"] == pytest.approx(0.001 + 0.005)


def test_cross_manager_and_concurrent_threadpool_budget_enforcement(tmp_path: Path):
    """Persistent SQLite budget holds across separate ProviderManagers and ThreadPoolExecutor workers."""
    settings = _make_settings(tmp_path, max_calls=3, max_cost=0.05)

    def _worker(idx: int) -> str:
        pm = _make_manager(settings)
        req = LLMGenerationRequest(
            prompt=f"Check item {idx}",
            response_schema=_SyntheticCheck,
            max_tokens=100,
            application_id="APP-CONCUR-1",
            request_id=f"exec-concur-{idx}",
        )
        resp = pm.generate(req)
        if resp.success:
            return "OK"
        assert resp.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
        return "BLOCKED"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(_worker, range(8)))

    assert outcomes.count("OK") == 3
    assert outcomes.count("BLOCKED") == 5

    # Brand-new ProviderManager after restart still respects persistent call count cap
    fresh_pm = _make_manager(settings)
    blocked_resp = fresh_pm.generate(
        LLMGenerationRequest(
            prompt="After restart call",
            response_schema=_SyntheticCheck,
            max_tokens=100,
            application_id="APP-CONCUR-1",
            request_id="exec-post-restart",
        )
    )
    assert blocked_resp.success is False
    assert blocked_resp.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value

    summary = fresh_pm.get_case_budget_summary("APP-CONCUR-1")
    assert summary["active_calls"] == 3
    assert summary["committed_total_usd"] <= 0.05


def test_concurrent_specialist_limits_respect_persistent_cost_cap(tmp_path: Path):
    # Each reservation fits alone. Holding one open leaves too little for the other.
    settings = _make_settings(tmp_path, max_calls=6, max_cost=0.0011)
    client = _make_schema_aware_gemini_client()
    generate_content = client.models.generate_content.side_effect
    allow_settlement = Event()

    def hold_provider_response(**kwargs):
        assert allow_settlement.wait(timeout=20)
        return generate_content(**kwargs)

    client.models.generate_content.side_effect = hold_provider_response
    managers = [_make_manager(settings, gemini_client=client) for _ in range(2)]

    def generate(manager, max_tokens):
        return manager.generate(
            LLMGenerationRequest(
                prompt="Check",
                response_schema=_SyntheticCheck,
                max_tokens=max_tokens,
                application_id="APP-SPECIALIST-BUDGET",
                request_id=f"specialist-budget-{max_tokens}",
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            pool.submit(generate, managers[0], VERIFICATION_MAX_OUTPUT_TOKENS),
            pool.submit(generate, managers[1], CREDIT_RISK_MAX_OUTPUT_TOKENS),
        }
        try:
            done, pending = wait(futures, timeout=10, return_when=FIRST_COMPLETED)
            assert len(done) == len(pending) == 1
            rejected = done.pop().result()
            assert rejected.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
            summary = managers[0].get_case_budget_summary("APP-SPECIALIST-BUDGET")
            assert summary["active_calls"] == 1
            (reservation,) = summary["reservations"]
            assert reservation["status"] == "RESERVED"
            assert 0 < summary["reserved_open_usd"] <= 0.0011
        finally:
            allow_settlement.set()
        assert pending.pop().result(timeout=10).success

    assert client.models.generate_content.call_count == 1
    summary = managers[1].get_case_budget_summary("APP-SPECIALIST-BUDGET")
    assert summary["active_calls"] == 1 and summary["reserved_open_usd"] == 0
    assert summary["committed_total_usd"] <= 0.0011


def test_specialist_limits_cannot_bypass_global_output_ceiling(tmp_path: Path):
    settings = _make_settings(tmp_path).model_copy(
        update={"llm_max_output_tokens": 500}
    )
    client = _make_schema_aware_gemini_client()
    manager = _make_manager(settings, gemini_client=client)
    for max_tokens in (VERIFICATION_MAX_OUTPUT_TOKENS, CREDIT_RISK_MAX_OUTPUT_TOKENS):
        response = manager.generate(
            LLMGenerationRequest(
                prompt="Check",
                response_schema=_SyntheticCheck,
                max_tokens=max_tokens,
                application_id="APP-GLOBAL-OUTPUT-CAP",
            )
        )
        assert response.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
    client.models.generate_content.assert_not_called()
    assert (
        manager.get_case_budget_summary("APP-GLOBAL-OUTPUT-CAP")["reservations"] == []
    )


def test_failed_provider_call_recorded_conservatively_and_fallback_budget_guarded(
    tmp_path: Path,
):
    """Failed primary calls count conservatively; enabled fallback checks independent budget & policy."""
    # Case 1: failed primary call counts toward call limit cleanly
    settings = _make_settings(tmp_path, max_calls=1, max_cost=0.05)
    failing_gemini = MagicMock()
    failing_gemini.models.generate_content.side_effect = genai_errors.APIError(
        503, {"error": {"message": "temporary upstream unavailable"}}
    )
    pm = _make_manager(settings, gemini_client=failing_gemini)

    fail_resp = pm.generate(
        LLMGenerationRequest(
            prompt="Trigger transient failure",
            response_schema=_SyntheticCheck,
            max_tokens=100,
            application_id="APP-FAIL-1",
            request_id="exec-fail-1",
        )
    )
    assert fail_resp.success is False

    summary = pm.get_case_budget_summary("APP-FAIL-1")
    assert summary["active_calls"] == 1
    assert (
        sum(
            1
            for r in summary["reservations"]
            if r["status"] == BudgetReservationStatus.FAILED.value
        )
        == 1
    )
    assert summary["committed_total_usd"] > 0.0

    # Because failed call consumed call limit (1/1), second call is rejected!
    cap_resp = pm.generate(
        LLMGenerationRequest(
            prompt="Second call after failed call",
            response_schema=_SyntheticCheck,
            max_tokens=100,
            application_id="APP-FAIL-1",
            request_id="exec-fail-2",
        )
    )
    assert cap_resp.success is False
    assert cap_resp.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value

    # Case 2: enabled fallback Groq executes cleanly ONLY when budget permits & is tracked
    fb_settings = _make_settings(
        tmp_path,
        db_name="fb_state.db",
        checkpoint_name="fb_cp.db",
        max_calls=5,
        max_cost=0.05,
        groq_enabled=True,
        fallback_enabled=True,
    )
    fb_pm = _make_manager(fb_settings, gemini_client=failing_gemini)
    resp = fb_pm.generate(
        LLMGenerationRequest(
            prompt="Fallback test",
            response_schema=_SyntheticCheck,
            max_tokens=100,
            application_id="APP-FB-1",
            request_id="exec-fb-1",
        )
    )
    assert resp.fallback_used is True
    assert resp.provider == "groq"
    assert resp.model == "openai/gpt-oss-20b"
    fb_summary = fb_pm.get_case_budget_summary("APP-FB-1")
    # Primary 503, the same-provider capacity model (also 503), then Groq:
    # every attempt is reserved, so the cap still bounds the chain.
    assert fb_summary["active_calls"] == 3
    assert (
        sum(
            1
            for r in fb_summary["reservations"]
            if r["status"] == BudgetReservationStatus.FAILED.value
        )
        == 2
    )


def test_missing_pricing_fails_closed_and_no_secrets_or_raw_prompts_persisted(
    tmp_path: Path,
):
    """Fail-closed rejects unpriced calls cleanly; SQLite tables contain no API keys or raw prompt blobs."""
    settings = _make_settings(tmp_path, fail_closed=True)
    pm = _make_manager(settings)
    # Remove pricing temporarily from model spec to verify fail-closed pricing guard
    spec = pm.registry.get_model_spec("gemini-3.1-flash-lite")
    assert spec is not None
    orig_in_cost = spec.input_cost_per_1m_usd
    object.__setattr__(spec, "input_cost_per_1m_usd", None)
    try:
        price_resp = pm.generate(
            LLMGenerationRequest(
                prompt="Sensitive applicant prompt text MUST NOT leak",
                response_schema=_SyntheticCheck,
                max_tokens=100,
                application_id="APP-PRICE-FAIL",
                request_id="exec-price-1",
            )
        )
        assert price_resp.success is False
        assert price_resp.error_code == LLMErrorCode.COST_LIMIT_EXCEEDED.value
        assert (
            "pricing" in (price_resp.error_message or "").lower()
            or "cost" in (price_resp.error_message or "").lower()
        )
    finally:
        object.__setattr__(spec, "input_cost_per_1m_usd", orig_in_cost)

    # Run clean workflow and inspect EVERY SQLite table for zero API key / raw prompt leakage
    clean_settings = _make_settings(
        tmp_path,
        db_name="privacy_state.db",
        checkpoint_name="privacy_cp.db",
    )
    clean_pm = _make_manager(clean_settings)
    svc = UnderwritingWorkflowService(
        settings=clean_settings,
        provider_manager=clean_pm,
        enable_llm=True,
        checkpoint_db_path=clean_settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "privacy_state.db"),
    )
    app = _sample_applicant(applicant_id="APP9401")
    seeded = _seed_case_state(app)
    svc.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        thread_id="thread-privacy-9401",
        use_existing_documents=True,
    )

    secret_token = "AIzaTestSecretKeyShouldNeverLeak987654"
    for db_file in (tmp_path / "privacy_state.db", tmp_path / "privacy_cp.db"):
        conn = sqlite3.connect(str(db_file))
        try:
            tables = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table';"
                ).fetchall()
            ]
            for tbl in tables:
                rows = conn.execute(f"SELECT * FROM {tbl};").fetchall()  # noqa: S608
                blob = repr(rows)
                assert secret_token not in blob
                assert "gsk_TestSecret" not in blob
                assert "api_key" not in blob.lower()
                assert "system_prompt" not in blob.lower()
                assert "You are assisting with" not in blob
                assert "Provide a concise" not in blob
        finally:
            conn.close()


def test_crash_recovery_resumes_from_checkpoint_without_duplicate_completed_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Process crash at credit_risk recovers cleanly via SqliteSaver without duplicating earlier nodes."""
    settings = _make_settings(tmp_path)
    pm1 = _make_manager(settings)
    calls_phase1: List[str] = []
    orig_node_credit_risk = LangGraphUnderwritingOrchestrator._node_credit_risk

    def _crash_once(self_orch, state):
        raise RuntimeError("Simulated worker crash mid-flight before credit_risk")

    monkeypatch.setattr(
        LangGraphUnderwritingOrchestrator, "_node_credit_risk", _crash_once
    )
    pm1 = _make_manager(
        settings, gemini_client=_make_schema_aware_gemini_client(calls_phase1)
    )
    svc1 = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm1,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    app = _sample_applicant(applicant_id="APP9501")
    seeded = _seed_case_state(app)
    crashed = svc1.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        thread_id="thread-crash-9501",
        use_existing_documents=True,
    )
    assert crashed.status == "failed"
    assert crashed.error_code == "RuntimeError"
    assert len(calls_phase1) >= 2

    # Restore healthy node and instantiate brand-new service simulating process restart
    monkeypatch.setattr(
        LangGraphUnderwritingOrchestrator, "_node_credit_risk", orig_node_credit_risk
    )
    calls_recovery: List[str] = []
    pm2 = _make_manager(
        settings, gemini_client=_make_schema_aware_gemini_client(calls_recovery)
    )
    svc2 = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm2,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    recovered = svc2.recover_workflow(thread_id="thread-crash-9501")
    assert recovered.interrupted is True
    assert recovered.status == "awaiting_human_review"

    # Recovery executed ONLY remaining nodes (credit_risk + underwriting_decision), NOT earlier specialists!
    assert set(calls_recovery) == {
        "LLMCreditRiskReviewSchema",
        "LLMDecisionSynthesisSchema",
    }

    audit_rows = svc2.get_execution_history(thread_id="thread-crash-9501")
    node_counts: Dict[str, int] = {}
    for row in audit_rows:
        node_counts[row["node_name"]] = node_counts.get(row["node_name"], 0) + 1
    for single_node in (
        "document_intake",
        "extraction_evaluation",
        "verification",
        "financial_analysis",
        "fraud_investigation",
        "credit_risk",
        "underwriting_decision",
    ):
        assert node_counts[single_node] == 1


def test_legacy_grok_checkpoint_and_ledger_remain_readable_without_provider_dispatch(
    tmp_path, monkeypatch
):
    settings = _make_settings(tmp_path, groq_enabled=True)
    old_settings = settings.model_copy(update={"default_llm_provider": "grok"})
    state_db = str(tmp_path / "state.db")
    case = _sample_applicant(applicant_id="APP9502")
    original_node = LangGraphUnderwritingOrchestrator._node_credit_risk

    def crash_on_credit_risk(self, state):
        raise RuntimeError("Synthetic crash at the credit risk checkpoint")

    monkeypatch.setattr(
        LangGraphUnderwritingOrchestrator, "_node_credit_risk", crash_on_credit_risk
    )
    legacy = UnderwritingWorkflowService(
        settings=old_settings,
        enable_llm=False,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=state_db,
    )
    result = legacy.start_workflow(
        application_id=case.applicant_id,
        applicant=case,
        initial_state=_seed_case_state(case),
        thread_id="legacy-grok",
        use_existing_documents=True,
    )
    assert result.status == "failed"
    legacy.shutdown()

    model = "grok-4.20-0309-non-reasoning"
    row, _ = reserve_llm_budget(
        db_path=state_db,
        idempotency_key="legacy",
        application_id=case.applicant_id,
        run_id="OLD-GROK",
        execution_id="OLD-EXEC",
        provider="grok",
        model=model,
        estimated_input_tokens=100,
        estimated_output_tokens=100,
        reserved_cost_usd=0.000375,
        max_calls_per_case=6,
        max_cost_per_case=0.02,
    )
    settle_llm_budget(
        db_path=state_db,
        reservation_id=row.reservation_id,
        target_status=BudgetReservationStatus.SETTLED,
        settled_cost_usd=0.00015,
        cost_basis="PROVIDER_REPORTED_TOKENS",
        actual_input_tokens=80,
        actual_output_tokens=20,
        actual_total_tokens=100,
        settlement_idempotency_key="legacy:settle",
    )

    monkeypatch.setattr(
        LangGraphUnderwritingOrchestrator, "_node_credit_risk", original_node
    )
    new_settings = settings.model_copy(update={"default_llm_provider": "groq"})
    groq = _make_schema_aware_groq_client()
    gemini = _make_schema_aware_gemini_client()
    active = _make_manager(new_settings, gemini_client=gemini, groq_client=groq)
    service = UnderwritingWorkflowService(
        settings=new_settings,
        provider_manager=active,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=state_db,
    )
    assert (
        service.get_workflow_state(thread_id="legacy-grok").workflow.provider == "grok"
    )
    recovered = service.recover_workflow(thread_id="legacy-grok")
    assert recovered.interrupted and recovered.status == "awaiting_human_review"
    assert (
        recovered.case_state.decision_reasoning.final_loan_execution_authorized is False
    )
    assert any(
        entry.provider == "grok" and entry.error_code == "PROVIDER_RETIRED"
        for entry in active.telemetry.list_records()
    )
    groq.chat.completions.create.assert_not_called()
    gemini.models.generate_content.assert_not_called()
    audit = service.get_execution_history(thread_id="legacy-grok")
    assert any(
        row["node_name"] == "initialize_case" and row["provider"] == "grok"
        for row in audit
    )
    (kept,) = service.get_budget_summary(application_id=case.applicant_id)[
        "reservations"
    ]
    assert kept["provider"] == "grok" and kept["model"] == model
    assert kept["status"] == "SETTLED" and kept["settled_cost_usd"] == 0.00015


def test_discrepancy_triggers_verification_and_fraud_llm_plus_append_only_audit(
    tmp_path: Path,
):
    """Discrepancies & anomalies invoke Verification + Fraud LLM synthesis; audit rows are append-only."""
    llm_calls: List[str] = []
    settings = _make_settings(tmp_path)
    pm = _make_manager(
        settings, gemini_client=_make_schema_aware_gemini_client(llm_calls)
    )
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=str(tmp_path / "state.db"),
    )

    # Applicant declared higher income & strong score, while extracted fields conflict strongly -> triggers both Verification & Fraud anomalies
    app = _sample_applicant(
        applicant_id="APP9601",
        monthly_income=180000.0,
        existing_emi=85000.0,
        credit_score=640,
    )
    seeded = _seed_case_state(app, low_confidence_salary=True)

    res = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=seeded,
        thread_id="thread-anomaly-9601",
        use_existing_documents=True,
    )
    assert res.interrupted is True
    assert "LLMVerificationReviewSchema" in llm_calls
    assert "LLMFraudInvestigationSchema" in llm_calls
    assert len(set(llm_calls)) == 6

    # SQLite trigger prevents tampering (UPDATE/DELETE) on agent_execution_audit
    conn = sqlite3.connect(str(tmp_path / "state.db"))
    try:
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute("DELETE FROM agent_execution_audit;")
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute("UPDATE agent_execution_audit SET status = 'TAMPERED';")
    finally:
        conn.close()
