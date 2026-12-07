"""Phase 2E-B1 verification tests: workflow ownership, service lifecycle,
Maker-Checker security, atomic resume concurrency, and legacy audit projection.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from app.auth.models import Role, User
from app.database.applications import save_submitted_application
from app.database.audit import get_audit_run_by_id
from app.database.reviews import (
    get_review_history_for_run,
    insert_human_review_event,
)
from app.database.workflow_store import (
    WorkflowThreadConflictError,
    claim_workflow_thread_for_resume,
    get_latest_case_state_snapshot,
    get_workflow_thread,
    init_phase2d_tables,
    list_workflow_threads,
    release_workflow_thread_resume_claim,
    upsert_workflow_thread,
)
from app.llm import GeminiProvider, ProviderManager
from app.orchestration import (
    LANGGRAPH_PIPELINE_VERSION,
    InvalidHumanReviewResumeError,
    UnderwritingWorkflowService,
    WorkflowConflictError,
    WorkflowResumptionError,
    get_workflow_service,
    persist_legacy_audit_projection,
    project_case_state_to_audit_run,
    project_case_state_to_ui_context,
    reset_workflow_service,
    set_workflow_service,
)
from app.review.service import submit_human_review
from app.schemas import (
    Applicant,
    CaseIdentity,
    ClassifiedDocument,
    DocumentPackageResult,
    DocumentProcessingState,
    EvidenceReference,
    EvidenceSourceType,
    ExtractedField,
    HumanReviewAction,
    LoanCaseState,
)
from config.settings import Settings, get_settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Local test fixtures & mock helpers (completely isolated per test tmp_path)
# ---------------------------------------------------------------------------


def _make_user(
    *,
    user_id: str,
    username: str,
    role: Role,
    is_active: bool = True,
    is_locked: bool = False,
) -> User:
    return User(
        user_id=user_id,
        username=username,
        full_name=f"User {username}",
        email=f"{username}@example.com",
        password_hash="not-used-in-test",
        role=role,
        is_active=is_active,
        is_locked=is_locked,
    )


def _sample_applicant(
    *,
    applicant_id: str = "APP2E01",
    name: str = "Aarav Menon",
    monthly_income: float = 120000.0,
    existing_emi: float = 12000.0,
    loan_amount: float = 480000.0,
    loan_tenure: int = 36,
    credit_score: int = 780,
) -> Applicant:
    return Applicant(
        applicant_id=applicant_id,
        name=name,
        age=33,
        employment_type="Salaried",
        employment_years=5.5,
        monthly_income=monthly_income,
        existing_emi=existing_emi,
        loan_amount=loan_amount,
        loan_tenure=loan_tenure,
        credit_score=credit_score,
        bank_balance=360000.0,
        monthly_expenses=25000.0,
        number_of_dependents=1,
    )


def _seed_case_state(app: Applicant) -> LoanCaseState:
    fields: Dict[str, ExtractedField] = {
        "applicant_id": ExtractedField(
            field_name="applicant_id",
            value=app.applicant_id,
            confidence=0.98,
            source_document="loan_application.pdf",
            page_number=1,
            evidence="Application form ID match",
        ),
        "applicant_name": ExtractedField(
            field_name="applicant_name",
            value=app.name,
            confidence=0.97,
            source_document="identity_proof.pdf",
            page_number=1,
            evidence="Government ID name match",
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
            evidence="Latest monthly payroll slip",
        ),
        "bank_balance": ExtractedField(
            field_name="bank_balance",
            value=app.bank_balance,
            confidence=0.95,
            source_document="bank_statement.pdf",
            page_number=2,
            evidence="Closing checking balance",
        ),
        "credit_score": ExtractedField(
            field_name="credit_score",
            value=app.credit_score,
            confidence=0.99,
            source_document="credit_report.pdf",
            page_number=1,
            evidence="Bureau summary score",
        ),
        "existing_emi": ExtractedField(
            field_name="existing_emi",
            value=app.existing_emi,
            confidence=0.94,
            source_document="credit_report.pdf",
            page_number=2,
            evidence="Reported monthly installments",
        ),
        "requested_loan_amount": ExtractedField(
            field_name="requested_loan_amount",
            value=app.loan_amount,
            confidence=0.97,
            source_document="loan_application.pdf",
            page_number=1,
            evidence="Requested principal",
        ),
        "loan_tenure": ExtractedField(
            field_name="loan_tenure",
            value=app.loan_tenure,
            confidence=0.97,
            source_document="loan_application.pdf",
            page_number=1,
            evidence="Requested tenure in months",
        ),
    }
    docs: List[ClassifiedDocument] = []
    for fname, dtype in [
        ("loan_application.pdf", "loan_application"),
        ("identity_proof.pdf", "identity_document"),
        ("salary_slip.pdf", "salary_slip"),
        ("bank_statement.pdf", "bank_statement"),
        ("credit_report.pdf", "credit_report"),
        ("employment_proof.pdf", "employment_letter"),
    ]:
        matching = {k: v for k, v in fields.items() if v.source_document == fname}
        docs.append(
            ClassifiedDocument(
                document_id=fname,
                file_path=f"/synthetic/{app.applicant_id}/{fname}",
                document_type=dtype,
                classification_confidence=0.97,
                classification_evidence=f"SYNTHETIC_{dtype.upper()}",
                extracted_fields=matching,
            )
        )
    pkg = DocumentPackageResult(
        applicant_id=app.applicant_id,
        package_dir=f"synthetic://{app.applicant_id}",
        documents_found=docs,
        documents_missing=[],
        all_extracted_fields=fields,
        is_complete=True,
        processing_status="completed",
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


def _schema_payload_for(
    schema_obj: Any, *, include_sensitive_note: bool = False
) -> Dict[str, Any]:
    name = getattr(schema_obj, "__name__", "") or str(schema_obj)
    sensitive_suffix = (
        " SSN 123-45-6789 email aarav@example.com phone +1-555-234-5678 "
        "Bearer sk-secret-token-123456 AIzaTestSecretKeyShouldNeverLeak987654 "
        "xai-TestSecretKeyShouldNeverLeak987654"
        if include_sensitive_note
        else ""
    )
    if "LLMExtractionReviewSchema" in name:
        return {
            "overall_assessment": f"Mocked extraction check.{sensitive_suffix}",
            "field_notes": [],
        }
    if "LLMVerificationReviewSchema" in name:
        return {
            "reviewer_summary": f"Mocked verification summary.{sensitive_suffix}",
            "discrepancy_interpretations": [],
        }
    if "LLMFinancialReviewSchema" in name:
        return {
            "overall_commentary": f"Mocked financial ratios commentary.{sensitive_suffix}",
            "observations": [],
        }
    if "LLMFraudInvestigationSchema" in name:
        return {
            "investigation_summary": f"Mocked anomaly review.{sensitive_suffix}",
            "interpretations": [],
        }
    if "LLMCreditRiskReviewSchema" in name:
        return {
            "underwriter_explanation": f"Mocked credit risk summary.{sensitive_suffix}",
            "verification_recommendations": ["Verify primary bank statement"],
            "uncertainty_summary": None,
            "referenced_evidence_ids": [],
        }
    if "LLMDecisionSynthesisSchema" in name:
        return {
            "executive_summary": f"Mocked executive synthesis.{sensitive_suffix}",
            "cross_agent_conflicts": [],
            "underwriter_questions": ["Confirm income credit"],
            "referenced_evidence_ids": [],
        }
    return {"status": "ok", "score": 0.95}


def _make_mock_gemini_client(*, include_sensitive_note: bool = False) -> MagicMock:
    fake_client = MagicMock()

    def _generate_content(*, model: str, contents: Any, config: Any = None):
        schema_obj = getattr(config, "response_schema", None)
        payload = json.dumps(
            _schema_payload_for(
                schema_obj, include_sensitive_note=include_sensitive_note
            )
        )
        return SimpleNamespace(
            text=payload,
            usage_metadata=SimpleNamespace(
                prompt_token_count=35,
                candidates_token_count=20,
                total_token_count=55,
            ),
        )

    fake_client.models.generate_content.side_effect = _generate_content
    return fake_client


def _make_settings(
    tmp_path: Path,
    *,
    db_name: str = "state.db",
    checkpoint_name: str = "checkpoints.db",
    interrupt_on_review: bool = True,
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
        groq_enabled=False,
        llm_fallback_enabled=False,
        llm_max_retries=0,
        llm_max_calls_per_case=25,
        llm_max_estimated_cost_per_case=0.05,
        llm_budget_fail_closed=True,
        workflow_interrupt_on_review=interrupt_on_review,
    )


def _make_service(
    tmp_path: Path,
    *,
    settings: Optional[Settings] = None,
    enable_llm: bool = True,
    include_sensitive_note: bool = False,
    state_db_path: Optional[str] = None,
) -> UnderwritingWorkflowService:
    resolved_settings = settings or _make_settings(tmp_path)
    state_db = state_db_path or str((tmp_path / "state.db").resolve())
    pm = ProviderManager(
        settings=resolved_settings,
        adapter_factories={
            "gemini": lambda _p, m, t: GeminiProvider(
                api_key=resolved_settings.gemini_api_key or "AIzaTestSecret",
                model_name=m,
                timeout_seconds=t,
                client=_make_mock_gemini_client(
                    include_sensitive_note=include_sensitive_note
                ),
            )
        },
    )
    return UnderwritingWorkflowService(
        settings=resolved_settings,
        provider_manager=pm,
        enable_llm=enable_llm,
        checkpoint_db_path=resolved_settings.langgraph_checkpoint_db_path,
        state_db_path=state_db,
    )


# ---------------------------------------------------------------------------
# 1. Persistence, Alembic 0004 Migration & Ownership Preservation
# ---------------------------------------------------------------------------


def test_alembic_0004_upgrade_downgrade_and_data_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Alembic upgrade 0003->0004 adds ownership columns+index; downgrade removes them cleanly."""
    from alembic.config import Config

    from alembic import command

    db_file = (tmp_path / "alembic_0004.db").resolve()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    get_settings.cache_clear()

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    command.upgrade(cfg, "head")

    conn = sqlite3.connect(str(db_file))
    try:
        cols_head = {
            r[1] for r in conn.execute("PRAGMA table_info(workflow_threads)").fetchall()
        }
        assert {
            "initiated_by_user_id",
            "initiated_by_username",
            "initiated_by_role",
        }.issubset(cols_head)
        conn.execute("""
            INSERT INTO workflow_threads (
                thread_id, case_id, application_id, latest_run_id, workflow_status,
                human_review_status, created_at, updated_at
            ) VALUES (
                'thr-pre-0004', 'CASE-MIG-1', 'APP-MIG-1', 'RUN-MIG-1', 'running',
                'PENDING', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            )
            """)
        conn.commit()
    finally:
        conn.close()

    # Downgrade to 0003 removes Phase 2E columns/index while preserving existing rows
    command.downgrade(cfg, "0003_phase2d_langgraph_persistence")
    conn = sqlite3.connect(str(db_file))
    try:
        cols_back = {
            r[1] for r in conn.execute("PRAGMA table_info(workflow_threads)").fetchall()
        }
        assert "initiated_by_user_id" not in cols_back
        assert "initiated_by_username" not in cols_back
        assert "initiated_by_role" not in cols_back
        idx_back = {
            r[1] for r in conn.execute("PRAGMA index_list(workflow_threads)").fetchall()
        }
        assert "idx_wf_threads_initiator" not in idx_back
        row = conn.execute(
            "SELECT application_id, latest_run_id FROM workflow_threads WHERE thread_id = 'thr-pre-0004'"
        ).fetchone()
        assert row == ("APP-MIG-1", "RUN-MIG-1")
    finally:
        conn.close()

    # Re-upgrading from Phase 2D DB to 0004 adds ownership columns+index non-destructively
    command.upgrade(cfg, "0004_phase2e_workflow_ownership")
    conn = sqlite3.connect(str(db_file))
    try:
        cols_0004 = {
            r[1] for r in conn.execute("PRAGMA table_info(workflow_threads)").fetchall()
        }
        assert {
            "initiated_by_user_id",
            "initiated_by_username",
            "initiated_by_role",
        }.issubset(cols_0004)
        idx_0004 = {
            r[1] for r in conn.execute("PRAGMA index_list(workflow_threads)").fetchall()
        }
        assert "idx_wf_threads_initiator" in idx_0004
        row = conn.execute(
            "SELECT application_id, initiated_by_user_id FROM workflow_threads WHERE thread_id = 'thr-pre-0004'"
        ).fetchone()
        assert row == ("APP-MIG-1", None)
    finally:
        conn.close()

    # Idempotent repeat upgrade at head succeeds cleanly
    command.upgrade(cfg, "head")


def test_workflow_thread_ownership_preserved_and_filtered(tmp_path: Path):
    """Upserts preserve existing initiator metadata and list_workflow_threads filters cleanly."""
    state_db = str((tmp_path / "ownership.db").resolve())
    init_phase2d_tables(db_path=state_db)

    upsert_workflow_thread(
        thread_id="thr-own-1",
        case_id="CASE-OWN-1",
        application_id="APP-OWN-1",
        latest_run_id="RUN-OWN-1",
        workflow_status="awaiting_human_review",
        human_review_status="PENDING",
        initiated_by_user_id="user_lo_1",
        initiated_by_username="lo_alice",
        initiated_by_role="LOAN_OFFICER",
        db_path=state_db,
    )
    # Subsequent upsert omitting initiator must preserve existing ownership
    updated = upsert_workflow_thread(
        thread_id="thr-own-1",
        case_id="CASE-OWN-1",
        application_id="APP-OWN-1",
        latest_run_id="RUN-OWN-1",
        workflow_status="completed",
        human_review_status="APPROVED",
        initiated_by_user_id=None,
        initiated_by_username=None,
        initiated_by_role=None,
        db_path=state_db,
    )
    assert updated["initiated_by_user_id"] == "user_lo_1"
    assert updated["initiated_by_username"] == "lo_alice"
    assert updated["initiated_by_role"] == "LOAN_OFFICER"

    upsert_workflow_thread(
        thread_id="thr-own-2",
        case_id="CASE-OWN-2",
        application_id="APP-OWN-2",
        latest_run_id="RUN-OWN-2",
        workflow_status="awaiting_human_review",
        human_review_status="PENDING",
        initiated_by_user_id="user_lo_2",
        initiated_by_username="lo_bob",
        initiated_by_role="LOAN_OFFICER",
        db_path=state_db,
    )

    by_user = list_workflow_threads(initiated_by_user_id="user_lo_1", db_path=state_db)
    assert [r["thread_id"] for r in by_user] == ["thr-own-1"]

    by_status = list_workflow_threads(
        workflow_status="awaiting_human_review", db_path=state_db
    )
    assert [r["thread_id"] for r in by_status] == ["thr-own-2"]

    all_rows = list_workflow_threads(db_path=state_db)
    assert len(all_rows) == 2


# ---------------------------------------------------------------------------
# 2. Shared Workflow Service Lifecycle & Import Side-Effect Safety
# ---------------------------------------------------------------------------


def test_workflow_service_lifecycle_singleton_concurrency_and_no_import_side_effects(
    tmp_path: Path,
):
    """Importing service has zero side effects; get/set/reset lifecycle is thread-safe."""
    # Fresh Python process import must not instantiate singleton or touch default DB
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import app.orchestration.service as s; "
                "assert s._WORKFLOW_SERVICE_INSTANCE is None; "
                "print('CLEAN_IMPORT')"
            ),
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_IMPORT" in probe.stdout

    reset_workflow_service()
    settings = _make_settings(tmp_path)
    state_db = str((tmp_path / "lifecycle.db").resolve())

    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            instances = list(
                pool.map(
                    lambda _i: get_workflow_service(
                        settings=settings,
                        enable_llm=False,
                        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
                        state_db_path=state_db,
                    ),
                    range(6),
                )
            )
        ids = {id(inst) for inst in instances}
        assert len(ids) == 1
        shared = instances[0]
        assert shared.state_db_path == state_db

        # Verify reset calls shutdown and clears adapter cache
        pm = shared.shared_provider_manager
        pm._adapter_cache["dummy"] = object()
        reset_workflow_service()
        assert "dummy" not in pm._adapter_cache

        custom = _make_service(tmp_path, settings=settings, enable_llm=False)
        set_workflow_service(custom)
        assert get_workflow_service() is custom
    finally:
        reset_workflow_service()


# ---------------------------------------------------------------------------
# 3. Initiator Attribution, RBAC, Maker-Checker & Concurrent Resume Guards
# ---------------------------------------------------------------------------


def test_initiator_attribution_rbac_and_maker_checker_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Server-side reviewer auth, Maker-Checker self-review blocking, RBAC, and status guards."""
    settings = _make_settings(tmp_path)
    state_db = str((tmp_path / "auth_mc.db").resolve())
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{state_db}")
    get_settings.cache_clear()
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=_make_service(
            tmp_path, settings=settings
        ).shared_provider_manager,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=state_db,
    )

    lo_submitter = _make_user(
        user_id="uid_submitter", username="submitter_lo", role=Role.LOAN_OFFICER
    )
    uw_initiator = _make_user(
        user_id="uid_uw_init", username="uw_init", role=Role.UNDERWRITER
    )
    uw_same_as_submitter = _make_user(
        user_id="uid_submitter", username="uw_also_submitter", role=Role.UNDERWRITER
    )
    uw_other = _make_user(
        user_id="uid_uw_other", username="uw_other", role=Role.UNDERWRITER
    )
    sup_reviewer = _make_user(
        user_id="uid_sup_1", username="sup_one", role=Role.SUPERVISOR
    )

    app = _sample_applicant(applicant_id="APP-MC-01")
    save_submitted_application(
        app,
        submitted_by_user_id=lo_submitter.user_id,
        submitted_by_username=lo_submitter.username,
        submitted_by_role=lo_submitter.role.value,
    )

    start_res = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=_seed_case_state(app),
        thread_id="thr-mc-01",
        use_existing_documents=True,
        initiator_user=uw_initiator,
    )
    assert start_res.interrupted is True
    assert start_res.initiated_by_user_id == uw_initiator.user_id
    assert start_res.initiated_by_username == uw_initiator.username
    assert start_res.initiated_by_role == Role.UNDERWRITER.value

    thread_rec = get_workflow_thread("thr-mc-01", db_path=state_db)
    assert thread_rec is not None
    assert thread_rec["initiated_by_user_id"] == uw_initiator.user_id

    snap = get_latest_case_state_snapshot(thread_id="thr-mc-01", db_path=state_db)
    assert snap is not None

    # 1) Unauthenticated reviewer rejected
    with pytest.raises(InvalidHumanReviewResumeError):
        service.resume_workflow(
            thread_id="thr-mc-01",
            review_submission={
                "application_id": app.applicant_id,
                "action": "APPROVE",
                "decision_reason": "No user passed",
            },
            reviewer_user=None,
        )

    # 2) Request-body role spoofing ignored; server-side LOAN_OFFICER rejected by RBAC
    with pytest.raises(InvalidHumanReviewResumeError):
        service.resume_workflow(
            thread_id="thr-mc-01",
            review_submission={
                "application_id": app.applicant_id,
                "reviewer_id": "uid_sup_1",
                "reviewer_role": "SUPERVISOR",
                "action": "APPROVE",
                "decision_reason": "Attempting role spoof via request body",
            },
            reviewer_user=lo_submitter,
        )

    # 3) Application submitter cannot self-review even if acting under UNDERWRITER role
    with pytest.raises(InvalidHumanReviewResumeError):
        service.resume_workflow(
            thread_id="thr-mc-01",
            review_submission={
                "application_id": app.applicant_id,
                "action": "APPROVE",
                "decision_reason": "Application submitter self-review attempt",
            },
            reviewer_user=uw_same_as_submitter,
        )

    # 4) Workflow initiator cannot self-review
    with pytest.raises(InvalidHumanReviewResumeError):
        service.resume_workflow(
            thread_id="thr-mc-01",
            review_submission={
                "application_id": app.applicant_id,
                "action": "APPROVE",
                "decision_reason": "Workflow initiator self-review attempt",
            },
            reviewer_user=uw_initiator,
        )

    # 5) Supervisor-only correction guard blocks non-supervisor
    with pytest.raises(InvalidHumanReviewResumeError):
        service.resume_workflow(
            thread_id="thr-mc-01",
            review_submission={
                "application_id": app.applicant_id,
                "action": "APPROVE",
                "is_correction": True,
                "decision_reason": "Underwriter correction attempt must fail",
            },
            reviewer_user=uw_other,
        )

    # 6) Stale expected_previous_status fails cleanly with WorkflowConflictError
    with pytest.raises(WorkflowConflictError):
        service.resume_workflow(
            thread_id="thr-mc-01",
            review_submission={
                "application_id": app.applicant_id,
                "action": "APPROVE",
                "expected_previous_status": "IN_REVIEW",
                "decision_reason": "Stale status precondition test",
            },
            reviewer_user=uw_other,
        )

    # 7) Independent SUPERVISOR completes review and legacy audit projection runs cleanly
    final_res = service.resume_workflow(
        thread_id="thr-mc-01",
        review_submission={
            "application_id": app.applicant_id,
            "action": HumanReviewAction.APPROVE.value,
            "expected_previous_status": "PENDING",
            "decision_reason": "Independent supervisor verified all documentary evidence",
        },
        reviewer_user=sup_reviewer,
    )
    assert final_res.interrupted is False
    assert final_res.status == "human_reviewed"
    assert final_res.legacy_run_id == final_res.run_id
    assert final_res.case_state is not None
    assert (
        final_res.case_state.decision_reasoning.final_loan_execution_authorized is False
    )

    audit_row = get_audit_run_by_id(final_res.run_id, db_path=state_db)
    assert audit_row is not None
    assert audit_row["pipeline_version"] == LANGGRAPH_PIPELINE_VERSION
    assert audit_row["initiated_by_user_id"] == uw_initiator.user_id

    rev_rows = get_review_history_for_run(final_res.run_id, db_path=state_db)
    assert len(rev_rows) == 1
    assert rev_rows[0]["reviewer_user_id"] == sup_reviewer.user_id
    assert rev_rows[0]["reviewer_role"] == Role.SUPERVISOR.value


def test_synthetic_applicant_initiator_cannot_self_review(tmp_path: Path):
    """Even without a submitted_applications row, workflow initiator cannot review own case."""
    settings = _make_settings(tmp_path)
    state_db = str((tmp_path / "synth_mc.db").resolve())
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=_make_service(
            tmp_path, settings=settings
        ).shared_provider_manager,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=state_db,
    )
    uw_init = _make_user(
        user_id="uid_uw_synth", username="uw_synth", role=Role.UNDERWRITER
    )
    sup_other = _make_user(
        user_id="uid_sup_synth", username="sup_synth", role=Role.SUPERVISOR
    )
    app = _sample_applicant(applicant_id="APP-SYNTH-01")
    start_res = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=_seed_case_state(app),
        thread_id="thr-synth-01",
        use_existing_documents=True,
        initiator_user=uw_init,
    )
    assert start_res.interrupted is True

    with pytest.raises(InvalidHumanReviewResumeError):
        service.resume_workflow(
            thread_id="thr-synth-01",
            review_submission={
                "application_id": app.applicant_id,
                "action": "APPROVE",
                "decision_reason": "Self review on synthetic workflow attempt",
            },
            reviewer_user=uw_init,
        )

    final_res = service.resume_workflow(
        thread_id="thr-synth-01",
        review_submission={
            "application_id": app.applicant_id,
            "action": "APPROVE",
            "decision_reason": "Independent supervisor approval on synthetic workflow",
        },
        reviewer_user=sup_other,
    )
    assert final_res.status == "human_reviewed"


def test_duplicate_submission_hash_and_concurrent_resume_race_protection(
    tmp_path: Path,
):
    """Duplicate submission hashes and concurrent resume threads fail closed safely."""
    settings = _make_settings(tmp_path)
    state_db = str((tmp_path / "race.db").resolve())
    service = UnderwritingWorkflowService(
        settings=settings,
        provider_manager=_make_service(
            tmp_path, settings=settings
        ).shared_provider_manager,
        enable_llm=True,
        checkpoint_db_path=settings.langgraph_checkpoint_db_path,
        state_db_path=state_db,
    )
    sup_1 = _make_user(user_id="uid_sup_r1", username="sup_r1", role=Role.SUPERVISOR)
    sup_2 = _make_user(user_id="uid_sup_r2", username="sup_r2", role=Role.SUPERVISOR)

    # Atomic resume claim lock test
    app1 = _sample_applicant(applicant_id="APP-LOCK-01")
    service.start_workflow(
        application_id=app1.applicant_id,
        applicant=app1,
        initial_state=_seed_case_state(app1),
        thread_id="thr-lock-01",
        use_existing_documents=True,
    )
    claimed = claim_workflow_thread_for_resume(
        thread_id="thr-lock-01", db_path=state_db
    )
    assert claimed is not None
    claimed_row = get_workflow_thread("thr-lock-01", db_path=state_db)
    assert claimed_row is not None and claimed_row["workflow_status"] == "resuming"
    with pytest.raises(WorkflowThreadConflictError):
        claim_workflow_thread_for_resume(thread_id="thr-lock-01", db_path=state_db)
    release_workflow_thread_resume_claim(
        thread_id="thr-lock-01",
        workflow_status="awaiting_human_review",
        db_path=state_db,
    )

    # Pre-seeded duplicate submission_hash in legacy reviews is rejected before resume
    app2 = _sample_applicant(applicant_id="APP-DUP-02")
    dup_start = service.start_workflow(
        application_id=app2.applicant_id,
        applicant=app2,
        initial_state=_seed_case_state(app2),
        thread_id="thr-dup-02",
        use_existing_documents=True,
    )
    # Create legacy run FK target so human_review_events insert succeeds
    assert dup_start.case_state is not None
    persist_legacy_audit_projection(
        dup_start.case_state,
        run_id="RUN-SEED-DUP",
        thread_id="thr-seed-dup",
        db_path=state_db,
    )
    dup_hash = "fixed-submission-hash-2e-001"
    insert_human_review_event(
        {
            "review_id": "REV-SEED-001",
            "application_id": app2.applicant_id,
            "source_run_id": "RUN-SEED-DUP",
            "original_ai_recommendation": "MANUAL_REVIEW",
            "reviewer_id": "seed_sup",
            "reviewer_role": "SUPERVISOR",
            "action": "START_REVIEW",
            "previous_review_status": "PENDING",
            "new_review_status": "IN_REVIEW",
            "decision_reason": "Pre-existing review submission",
            "submission_hash": dup_hash,
        },
        db_path=state_db,
    )
    with pytest.raises(WorkflowConflictError):
        service.resume_workflow(
            thread_id="thr-dup-02",
            review_submission={
                "application_id": app2.applicant_id,
                "action": "APPROVE",
                "decision_reason": "Duplicate hash attempt",
                "submission_hash": dup_hash,
            },
            reviewer_user=sup_1,
        )

    # Concurrent resume race across two supervisor threads: exactly one succeeds
    app3 = _sample_applicant(applicant_id="APP-RACE-03")
    race_start = service.start_workflow(
        application_id=app3.applicant_id,
        applicant=app3,
        initial_state=_seed_case_state(app3),
        thread_id="thr-race-03",
        use_existing_documents=True,
    )

    barrier = threading.Barrier(2)
    successes: List[str] = []
    conflicts: List[Exception] = []

    def _worker(user: User, suffix: str) -> None:
        barrier.wait(timeout=5.0)
        try:
            res = service.resume_workflow(
                thread_id="thr-race-03",
                review_submission={
                    "application_id": app3.applicant_id,
                    "action": "APPROVE",
                    "decision_reason": f"Concurrent supervisor approval {suffix}",
                },
                reviewer_user=user,
            )
            successes.append(res.status)
        except (WorkflowConflictError, WorkflowResumptionError) as exc:
            conflicts.append(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_worker, sup_1, "w1")
        f2 = pool.submit(_worker, sup_2, "w2")
        f1.result()
        f2.result()

    assert successes == ["human_reviewed"]
    assert len(conflicts) == 1
    events = get_review_history_for_run(race_start.run_id, db_path=state_db)
    assert len(events) == 1


# ---------------------------------------------------------------------------
# 4. Legacy Projection Bridge, Privacy Masking & Append-Only Integrity
# ---------------------------------------------------------------------------


def test_legacy_projection_masking_idempotency_append_only_and_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Legacy projection preserves run_id, masks secrets/PII, is idempotent, and handles failures."""
    settings = _make_settings(tmp_path)
    state_db = str((tmp_path / "proj.db").resolve())
    service = _make_service(
        tmp_path,
        settings=settings,
        include_sensitive_note=True,
        state_db_path=state_db,
    )

    lo_init = _make_user(
        user_id="uid_proj_lo", username="proj_lo", role=Role.LOAN_OFFICER
    )
    sup_rev = _make_user(
        user_id="uid_proj_sup", username="proj_sup", role=Role.SUPERVISOR
    )

    app = _sample_applicant(applicant_id="APP-PROJ-01")
    start_res = service.start_workflow(
        application_id=app.applicant_id,
        applicant=app,
        initial_state=_seed_case_state(app),
        thread_id="thr-proj-01",
        run_id="RUN-PROJ-EXACT-01",
        use_existing_documents=True,
        initiator_user=lo_init,
    )
    assert start_res.interrupted is True

    # Simulate legacy projection failure during resume: workflow must STILL complete
    with monkeypatch.context() as mp:
        mp.setattr(
            "app.orchestration.service.persist_legacy_audit_projection",
            MagicMock(side_effect=RuntimeError("Transient SQLite lock on projection")),
        )
        resumed = service.resume_workflow(
            thread_id="thr-proj-01",
            review_submission={
                "application_id": app.applicant_id,
                "action": "APPROVE",
                "decision_reason": (
                    "Verified SSN 123-45-6789 email meera@example.com phone +1-555-234-5678 "
                    "and token Bearer sk-secret-token-123456"
                ),
            },
            reviewer_user=sup_rev,
        )
    assert resumed.status == "human_reviewed"
    assert resumed.legacy_run_id is None
    assert get_audit_run_by_id("RUN-PROJ-EXACT-01", db_path=state_db) is None

    # Restore real persist_legacy_audit_projection and retry idempotently twice
    synced_id_1 = service.sync_legacy_projection(thread_id="thr-proj-01")
    synced_id_2 = service.sync_legacy_projection(thread_id="thr-proj-01")
    assert synced_id_1 == "RUN-PROJ-EXACT-01"
    assert synced_id_2 == "RUN-PROJ-EXACT-01"

    audit_row = get_audit_run_by_id("RUN-PROJ-EXACT-01", db_path=state_db)
    assert audit_row is not None
    assert audit_row["run_id"] == "RUN-PROJ-EXACT-01"
    assert audit_row["pipeline_version"] == LANGGRAPH_PIPELINE_VERSION
    assert audit_row["initiated_by_user_id"] == lo_init.user_id

    raw_snapshot = audit_row["details_snapshot_json"]
    snapshot_obj = (
        json.loads(raw_snapshot) if isinstance(raw_snapshot, str) else raw_snapshot
    )
    snapshot_blob = json.dumps(snapshot_obj)
    assert "123-45-6789" not in snapshot_blob
    assert "meera@example.com" not in snapshot_blob
    assert "aarav@example.com" not in snapshot_blob
    assert "555-234-5678" not in snapshot_blob
    assert "sk-secret-token-123456" not in snapshot_blob
    assert "AIzaTestSecretKeyShouldNeverLeak987654" not in snapshot_blob
    assert "xai-TestSecretKeyShouldNeverLeak987654" not in snapshot_blob

    proj_meta = snapshot_obj["langgraph_projection"]
    assert proj_meta["thread_id"] == "thr-proj-01"
    assert proj_meta["final_loan_execution_authorized"] is False
    assert proj_meta["fraud_summary"]["proof_of_fraud_claimed"] is False
    assert "advisory_llm_interpretations" in proj_meta

    # Human review rows must be mirrored once (idempotent) and masked
    revs = get_review_history_for_run("RUN-PROJ-EXACT-01", db_path=state_db)
    assert len(revs) == 1
    assert "123-45-6789" not in revs[0]["decision_reason"]
    assert "meera@example.com" not in revs[0]["decision_reason"]
    assert "sk-secret-token-123456" not in revs[0]["decision_reason"]

    # Append-only SQLite triggers remain intact
    conn = sqlite3.connect(state_db)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(
                "UPDATE underwriting_runs SET recommendation = 'APPROVE' WHERE run_id = 'RUN-PROJ-EXACT-01'"
            )
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(
                "DELETE FROM human_review_events WHERE source_run_id = 'RUN-PROJ-EXACT-01'"
            )
    finally:
        conn.close()

    # UI context bridge preserves pipeline version & safety invariants
    assert resumed.case_state is not None
    ui_ctx = project_case_state_to_ui_context(
        resumed.case_state,
        run_id="RUN-PROJ-EXACT-01",
        thread_id="thr-proj-01",
        audit_persisted=True,
    )
    assert ui_ctx["pipeline_version"] == LANGGRAPH_PIPELINE_VERSION
    assert ui_ctx["thread_id"] == "thr-proj-01"
    assert ui_ctx["run_id"] == "RUN-PROJ-EXACT-01"
    assert ui_ctx["final_loan_execution_authorized"] is False

    # Verification CONSISTENT without human verification never auto-promotes to HUMAN_VERIFIED
    unreviewed = _seed_case_state(app)
    _a, _d, unrev_meta = project_case_state_to_audit_run(
        unreviewed, run_id="RUN-CONSISTENT-CHECK"
    )
    assert unrev_meta["verification_summary"]["verification_state"] != "HUMAN_VERIFIED"
    assert unrev_meta["final_loan_execution_authorized"] is False


def test_legacy_human_review_flow_remains_compatible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Existing app.review.service.submit_human_review flow continues working unchanged."""
    state_db = str((tmp_path / "legacy_rev.db").resolve())
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{state_db}")
    get_settings.cache_clear()

    app = _sample_applicant(applicant_id="APP-LEG-01")
    state = _seed_case_state(app)
    persist_legacy_audit_projection(
        state,
        run_id="RUN-LEG-01",
        thread_id="thr-leg-01",
        initiated_by_user_id="lo_leg_1",
        db_path=state_db,
    )

    saved = submit_human_review(
        {
            "source_run_id": "RUN-LEG-01",
            "application_id": "APP-LEG-01",
            "reviewer_id": "uw_leg_1",
            "reviewer_role": "UNDERWRITER",
            "action": "START_REVIEW",
            "decision_reason": "Legacy review flow regression check",
        }
    )
    assert saved["source_run_id"] == "RUN-LEG-01"
    assert saved["new_review_status"] == "IN_REVIEW"
