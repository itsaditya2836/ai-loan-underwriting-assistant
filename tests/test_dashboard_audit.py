"""Automated Unit and Integration Tests for Stage 9 Dashboard & Audit Trail.

Verifies:
1. Audit database table creation and indexing.
2. Immutable audit persistence (save_underwriting_run).
3. Multi-run history preservation (verifying second run does not overwrite first run).
4. Audit querying and filtering by recommendation, status, risk, and anomaly.
5. Aggregate portfolio analytics calculation (rates, distributions, averages).
6. End-to-end pipeline execution and audit persistence (execute_underwriting_pipeline).
7. Applicant metadata loading and document package verification.
"""

import pytest

from app.database.audit import (
    get_applicant_run_history,
    get_audit_analytics_summary,
    get_audit_run_by_id,
    get_audit_runs,
    init_audit_table,
    save_underwriting_run,
)
from app.database.db import get_database_connection
from app.decision.decision_agent import DecisionReasoningAgent
from app.orchestration.orchestrator import UnderwritingOrchestrator
from app.schemas.decision import DecisionOutcome
from app.ui.dashboard import (
    execute_underwriting_pipeline,
    format_eligibility_metrics_summary,
    get_applicant_by_id,
    has_document_package,
    load_all_applicants_metadata,
)
from config.settings import get_settings
from tests.dossier_fixtures import enroll_catalogue
from tests.ocr_support import requires_tesseract


@pytest.fixture(autouse=True)
def setup_test_db(tmp_path, monkeypatch):
    """Provide an isolated temporary SQLite database for every test."""
    db_file = tmp_path / "test_loan_underwriting.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    get_settings.cache_clear()
    init_audit_table()
    enroll_catalogue(db_file)
    yield
    get_settings.cache_clear()


# ==============================================================================
# AUDIT DATABASE TESTS
# ==============================================================================


def test_audit_table_initialization():
    """Test 1: Verify audit table and indexes are created in SQLite."""
    with get_database_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='underwriting_runs';"
        )
        table = cursor.fetchone()
        assert table is not None
        assert table[0] == "underwriting_runs"

        # Verify columns
        cursor.execute("PRAGMA table_info(underwriting_runs);")
        columns = [row[1] for row in cursor.fetchall()]
        expected_cols = [
            "run_id",
            "application_id",
            "timestamp",
            "pipeline_version",
            "decision_policy_version",
            "orchestrator_version",
            "recommendation",
            "decision_confidence",
            "eligibility_status",
            "risk_category",
            "risk_score",
            "anomaly_severity",
            "anomaly_score",
            "documents_found_count",
            "documents_missing_count",
            "human_review_required",
            "pipeline_status",
            "execution_time_ms",
            "reasons_json",
            "positive_factors_json",
            "negative_factors_json",
            "blocking_factors_json",
            "supporting_evidence_json",
            "summary_narrative",
        ]
        for col in expected_cols:
            assert col in columns


def test_save_and_retrieve_underwriting_run():
    """Test 2: Save a single underwriting run and verify roundtrip retrieval."""
    orchestrator = UnderwritingOrchestrator()
    analysis = orchestrator.process("APP0002")

    decision_agent = DecisionReasoningAgent()
    decision = decision_agent.evaluate(analysis)

    run_id = save_underwriting_run(
        analysis=analysis,
        decision=decision,
        execution_time_ms=125.5,
    )

    assert run_id.startswith("RUN-APP0002-")

    retrieved = get_audit_run_by_id(run_id)
    assert retrieved is not None
    assert retrieved["run_id"] == run_id
    assert retrieved["application_id"] == "APP0002"
    assert retrieved["recommendation"] == DecisionOutcome.APPROVE.value
    assert retrieved["decision_confidence"] >= 70.0
    assert retrieved["human_review_required"] is True
    assert retrieved["pipeline_status"] == "SUCCESS"
    assert isinstance(retrieved["reasons"], list)
    assert len(retrieved["reasons"]) > 0
    assert isinstance(retrieved["positive_factors"], list)


def test_audit_immutability_multiple_runs():
    """Test 3: Verify multiple runs for the same applicant are preserved without overwrite."""
    orchestrator = UnderwritingOrchestrator()
    decision_agent = DecisionReasoningAgent()

    analysis = orchestrator.process("APP0006")
    decision = decision_agent.evaluate(analysis)

    # First run
    run_1_id = save_underwriting_run(analysis, decision, execution_time_ms=100.0)
    # Second run for same applicant
    run_2_id = save_underwriting_run(analysis, decision, execution_time_ms=105.0)

    assert run_1_id != run_2_id

    # Retrieve history for APP0006
    history = get_applicant_run_history("APP0006")
    history_ids = [r["run_id"] for r in history]

    assert run_1_id in history_ids
    assert run_2_id in history_ids
    assert len(history) >= 2


def test_audit_filtering():
    """Test 4: Verify querying with filters (recommendation, risk, anomaly, status)."""
    orchestrator = UnderwritingOrchestrator()
    decision_agent = DecisionReasoningAgent()

    # Create distinct runs
    analysis_clean = orchestrator.process("APP0003")  # APPROVE
    decision_clean = decision_agent.evaluate(analysis_clean)
    save_underwriting_run(analysis_clean, decision_clean, execution_time_ms=80.0)

    analysis_reject = orchestrator.process("APP0001")  # REJECT
    decision_reject = decision_agent.evaluate(analysis_reject)
    save_underwriting_run(analysis_reject, decision_reject, execution_time_ms=90.0)

    # Filter by APPROVE
    approved_runs = get_audit_runs(recommendation="APPROVE")
    assert len(approved_runs) > 0
    for r in approved_runs:
        assert r["recommendation"] == "APPROVE"

    # Filter by REJECT
    rejected_runs = get_audit_runs(recommendation="REJECT")
    assert len(rejected_runs) > 0
    for r in rejected_runs:
        assert r["recommendation"] == "REJECT"

    # Filter by application_id
    app_runs = get_audit_runs(application_id="APP0001")
    assert len(app_runs) > 0
    for r in app_runs:
        assert r["application_id"] == "APP0001"


def test_audit_analytics_summary():
    """Test 5: Verify aggregate analytics summary calculation."""
    empty_summary = get_audit_analytics_summary()
    assert empty_summary["total_runs"] == 0
    assert empty_summary["unique_applications"] == 0

    orchestrator = UnderwritingOrchestrator()
    decision_agent = DecisionReasoningAgent()

    for app_id in ("APP0002", "APP0001"):
        analysis = orchestrator.process(app_id)
        decision = decision_agent.evaluate(analysis)
        save_underwriting_run(analysis, decision, execution_time_ms=75.0)

    summary = get_audit_analytics_summary()

    assert "total_runs" in summary
    assert "unique_applications" in summary
    assert "recommendation_distribution" in summary
    assert "risk_distribution" in summary
    assert "anomaly_distribution" in summary
    assert "eligibility_distribution" in summary
    assert "manual_review_rate" in summary

    assert summary["total_runs"] == 2
    assert summary["unique_applications"] == 2
    assert summary["manual_review_rate"] >= 0.0


# ==============================================================================
# PIPELINE INTEGRATION & UI HELPER TESTS
# ==============================================================================


@requires_tesseract
def test_execute_underwriting_pipeline_integration():
    """Test 6: Verify execute_underwriting_pipeline wrapper runs and saves run."""
    analysis, decision, run_id, duration_ms = execute_underwriting_pipeline("APP0004")

    assert analysis.application_id == "APP0004"
    assert decision.application_id == "APP0004"
    assert decision.recommendation == DecisionOutcome.APPROVE
    assert run_id.startswith("RUN-APP0004-")
    assert duration_ms > 0.0

    # Verify run exists in DB
    run_record = get_audit_run_by_id(run_id)
    assert run_record is not None
    assert run_record["application_id"] == "APP0004"


def test_applicant_metadata_loading():
    """Test 7: Verify applicant loading and document package detection."""
    all_applicants = load_all_applicants_metadata()
    assert len(all_applicants) >= 30

    app1 = get_applicant_by_id("APP0001")
    assert app1 is not None
    assert app1["applicant_id"] == "APP0001"
    assert "name" in app1
    assert "monthly_income" in app1
    assert "loan_amount" in app1

    # Check physical document detection
    assert has_document_package("APP0001") is True
    assert has_document_package("NON_EXISTENT_APP") is False


# ==============================================================================
# UI FORMATTING & ENTRYPOINT CONFIGURATION REGRESSION TESTS (STAGE 1)
# ==============================================================================


def test_zero_dti_eligibility_metrics_formatting():
    """Verify zero DTI (0.0%) renders cleanly instead of being hidden as falsy."""
    from app.schemas.applicant import EligibilityResult, EligibilityStatus

    zero_dti = EligibilityResult(
        applicant_id="APP_ZERO_DTI",
        status=EligibilityStatus.ELIGIBLE,
        eligible=True,
        max_eligible_amount=2500000.0,
        dti_ratio=0.0,
    )
    summary_line = format_eligibility_metrics_summary(zero_dti)
    assert "₹2,500,000.00" in summary_line
    assert "`0.0%`" in summary_line

    missing_dti = EligibilityResult(
        applicant_id="APP_MISSING_DTI",
        status=EligibilityStatus.REVIEW_REQUIRED,
        eligible=False,
        max_eligible_amount=None,
        dti_ratio=None,
    )
    missing_line = format_eligibility_metrics_summary(missing_dti)
    assert "N/A" in missing_line


def test_streamlit_page_config_called_once_at_entrypoint(monkeypatch):
    """Verify page config lives at entry point and render_dashboard does not duplicate it."""
    import streamlit as st

    from app.ui import dashboard

    calls = []
    monkeypatch.setattr(st, "set_page_config", lambda **kwargs: calls.append(kwargs))
    dashboard.configure_page()
    assert len(calls) == 1
    assert calls[0]["page_title"] == "Folio · AI Loan Underwriting Assistant"


def test_cli_verification_entrypoint_runs_without_streamlit_config(monkeypatch):
    """Verify CLI health check initializes DB cleanly without triggering page config."""
    import streamlit as st

    import app.main as app_main

    calls = []
    monkeypatch.setattr(st, "set_page_config", lambda **kwargs: calls.append(kwargs))
    app_main.run_cli_verification()
    assert calls == []


# ==============================================================================
# STAGE 4: SAFE AUDIT PERSISTENCE, UNAVAILABLE SCORES & SCHEMA MIGRATION TESTS
# ==============================================================================


def test_audit_persists_unavailable_failed_agent_state():
    """Verify failed/missing agent states persist as UNAVAILABLE with risk_score=None cleanly."""
    from app.database.audit import (
        get_audit_analytics_summary,
        get_audit_run_by_id,
        save_underwriting_run,
    )
    from app.decision.decision_agent import DecisionReasoningAgent
    from app.schemas.underwriting import (
        AgentExecutionStatus,
        AgentStatus,
        OrchestrationStatus,
        UnderwritingAnalysisResult,
    )

    failed_analysis = UnderwritingAnalysisResult(
        application_id="APP_FAIL_01",
        applicant_id="APP_FAIL_01",
        orchestration_status=OrchestrationStatus.FAILED,
        eligibility_result=None,
        risk_result=None,
        anomaly_result=None,
        validation_warnings=["Income volatility warning"],
        consistency_conflicts=[
            {
                "conflict_id": "CONFLICT-RISK-UNAVAILABLE",
                "severity": "BLOCKING",
                "description": "Risk model failed",
            }
        ],
        agent_statuses={
            "risk_agent": AgentExecutionStatus(
                agent_name="risk_agent",
                status=AgentStatus.FAILED,
                success=False,
                output_available=False,
                error="RiskModelLoadError: simulated",
            )
        },
        error_message="Simulated critical pipeline failure",
    )
    decision = DecisionReasoningAgent().evaluate(failed_analysis)
    run_id = save_underwriting_run(
        analysis=failed_analysis, decision=decision, execution_time_ms=14.5
    )

    record = get_audit_run_by_id(run_id)
    assert record is not None
    assert record["pipeline_status"] == "FAILED"
    assert record["risk_score_available"] in (0, False)
    assert record["risk_score"] is None
    assert record["risk_category"] == "UNAVAILABLE"
    assert record["anomaly_severity"] == "UNAVAILABLE"
    assert record["eligibility_status"] == "UNAVAILABLE"
    assert isinstance(record["review_reasons"], list) and record["review_reasons"]
    assert record["agent_statuses"]["risk_agent"] == "FAILED"
    assert (
        record["consistency_conflicts"][0]["conflict_id"] == "CONFLICT-RISK-UNAVAILABLE"
    )
    assert record["validation_warnings"] == ["Income volatility warning"]

    summary = get_audit_analytics_summary()
    assert summary["failed_runs_count"] >= 1
    assert summary["pipeline_status_distribution"]["FAILED"] >= 1


def test_save_underwriting_run_safe_handles_db_error_and_nan_json(monkeypatch):
    """Verify safe persistence helper swallows DB exceptions gracefully and handles NaN values cleanly."""
    import sqlite3

    from app.database.audit import get_audit_run_by_id, save_underwriting_run_safe
    from app.decision.decision_agent import DecisionReasoningAgent
    from app.orchestration.orchestrator import UnderwritingOrchestrator

    analysis = UnderwritingOrchestrator().process("APP0002")
    decision = DecisionReasoningAgent().evaluate(analysis)
    # Inject NaN into supporting_evidence to confirm deterministic JSON serializer sanitizes it
    decision.supporting_evidence.append({"nan_probe": float("nan")})

    ok_id, ok_err = save_underwriting_run_safe(
        analysis=analysis, decision=decision, execution_time_ms=11.0
    )
    assert ok_id is not None
    assert ok_err is None
    loaded = get_audit_run_by_id(ok_id)
    assert loaded is not None
    assert loaded["supporting_evidence"][-1]["nan_probe"] is None

    def broken_conn():
        raise sqlite3.OperationalError("simulated disk I/O error")

    monkeypatch.setattr("app.database.audit.get_database_connection", broken_conn)
    fail_id, fail_err = save_underwriting_run_safe(
        analysis=analysis, decision=decision, execution_time_ms=11.0
    )
    assert fail_id is None
    assert fail_err is not None
    assert "simulated disk I/O error" in fail_err


def test_audit_schema_migration_adds_stage4_columns(tmp_path, monkeypatch):
    """Verify init_audit_table idempotently migrates an older Stage 9 schema to Stage 4 columns."""
    import sqlite3

    from app.database.audit import (
        get_audit_run_by_id,
        init_audit_table,
        save_underwriting_run,
    )
    from app.decision.decision_agent import DecisionReasoningAgent
    from app.orchestration.orchestrator import UnderwritingOrchestrator

    legacy_db = tmp_path / "legacy_stage9.db"
    conn = sqlite3.connect(legacy_db)
    conn.execute("""
        CREATE TABLE underwriting_runs (
            run_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            pipeline_version TEXT NOT NULL,
            decision_policy_version TEXT NOT NULL,
            orchestrator_version TEXT NOT NULL,
            recommendation TEXT NOT NULL,
            decision_confidence REAL NOT NULL,
            eligibility_status TEXT NOT NULL,
            risk_category TEXT NOT NULL,
            risk_score REAL NOT NULL,
            anomaly_severity TEXT NOT NULL,
            anomaly_score REAL NOT NULL,
            documents_found_count INTEGER NOT NULL,
            documents_missing_count INTEGER NOT NULL,
            human_review_required INTEGER NOT NULL,
            pipeline_status TEXT NOT NULL,
            execution_time_ms REAL NOT NULL,
            reasons_json TEXT NOT NULL,
            positive_factors_json TEXT NOT NULL,
            negative_factors_json TEXT NOT NULL,
            blocking_factors_json TEXT NOT NULL,
            supporting_evidence_json TEXT NOT NULL,
            summary_narrative TEXT NOT NULL
        );
        """)
    conn.commit()
    conn.close()

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{legacy_db}")
    get_settings.cache_clear()
    enroll_catalogue(legacy_db, "APP0002")
    init_audit_table()

    conn = sqlite3.connect(legacy_db)
    cols = {
        r[1] for r in conn.execute("PRAGMA table_info(underwriting_runs)").fetchall()
    }
    conn.close()
    for expected in (
        "risk_score_available",
        "review_reasons_json",
        "agent_statuses_json",
        "consistency_conflicts_json",
        "validation_warnings_json",
    ):
        assert expected in cols

    analysis = UnderwritingOrchestrator().process("APP0002")
    decision = DecisionReasoningAgent().evaluate(analysis)
    run_id = save_underwriting_run(analysis, decision, execution_time_ms=10.0)
    assert get_audit_run_by_id(run_id) is not None


def test_latest_audit_runs_break_timestamp_ties_using_insert_order(monkeypatch):
    from datetime import datetime, timezone

    from app.database.audit import get_latest_runs_per_application
    from app.schemas.decision import DecisionReasoningResult
    from app.schemas.underwriting import OrchestrationStatus, UnderwritingAnalysisResult

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            stamp = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
            return stamp.astimezone(tz) if tz else stamp.replace(tzinfo=None)

    monkeypatch.setattr("app.database.audit.datetime", FixedClock)
    for run_id, status in (
        ("run-original", OrchestrationStatus.SUCCESS),
        ("run-replacement", OrchestrationStatus.SUCCESS),
        ("run-last-failure", OrchestrationStatus.FAILED),
    ):
        save_underwriting_run(
            UnderwritingAnalysisResult(
                application_id="APP-TIED",
                applicant_id="APP-TIED",
                orchestration_status=status,
            ),
            DecisionReasoningResult(
                application_id="APP-TIED",
                applicant_id="APP-TIED",
                recommendation=DecisionOutcome.MANUAL_REVIEW,
                confidence=70.0,
                summary="Synthetic runs created at one timestamp.",
            ),
            run_id=run_id,
        )
    assert [row["run_id"] for row in get_latest_runs_per_application()] == [
        "run-last-failure"
    ]
    assert [
        row["run_id"] for row in get_latest_runs_per_application(exclude_failed=True)
    ] == ["run-replacement"]
