"""Tests for Stage 6 Fraud & Anomaly Detection Agent, Rules, Scorer, and Schemas."""

import os

import pytest

from app.agents.decision_agent import DecisionReasoningAgent
from app.agents.document_agent import DocumentIntakeAgent
from app.agents.fraud_agent import FraudAnomalyAgent
from app.agents.orchestrator import OrchestratorAgent
from app.database.db import get_database_connection
from app.fraud.anomaly_detection import AnomalyDetector
from app.fraud.detectors import CrossDocumentAnomalyDetector
from app.fraud.rules import (
    calculate_name_similarity,
    normalize_string,
)
from app.fraud.scoring import AnomalyScorer
from app.schemas.anomaly import AnomalyFlag, AnomalyResult, AnomalySeverity
from app.schemas.applicant import (
    Applicant,
    ClassifiedDocument,
    DecisionResult,
    DocumentPackageResult,
    EligibilityResult,
    ExtractedField,
    RecommendationType,
    RiskResult,
)
from config.settings import get_settings
from tests.ocr_support import requires_tesseract

DOCUMENTS_DIR = os.path.join("data", "documents")


@pytest.fixture
def sample_applicant() -> Applicant:
    """Fixture providing a standard valid Applicant instance."""
    return Applicant(
        applicant_id="APP0001",
        name="Harish Chauhan",
        age=45,
        employment_type="Salaried",
        employment_years=12.0,
        monthly_income=37500.0,
        existing_emi=16000.0,
        loan_amount=500000.0,
        loan_tenure=36,
        credit_score=680,
        bank_balance=140000.0,
    )


@pytest.fixture
def intake_agent() -> DocumentIntakeAgent:
    """Fixture providing DocumentIntakeAgent."""
    return DocumentIntakeAgent()


@pytest.fixture
def fraud_agent() -> FraudAnomalyAgent:
    """Fixture providing FraudAnomalyAgent."""
    return FraudAnomalyAgent()


# ==============================================================================
# SCHEMA & UNIT TESTS
# ==============================================================================


def test_anomaly_result_schema():
    """Verify AnomalyResult schema validation and default fields."""
    result = AnomalyResult(
        applicant_id="APP0001",
        has_anomalies=False,
        anomaly_score=0.0,
        severity=AnomalySeverity.NONE,
        flags=[],
        missing_evidence=[],
        confidence_score=0.95,
        summary="No cross-document inconsistencies detected.",
    )
    assert result.has_anomalies is False
    assert result.anomaly_score == 0.0
    assert result.severity == AnomalySeverity.NONE
    assert len(result.flags) == 0
    assert len(result.anomalies_detected) == 0  # Sync validator check


def test_anomaly_score_bounds_and_severity():
    """Verify scoring constraints, clamping to [0, 100], and severity tier mapping."""
    scorer = AnomalyScorer()

    # Empty flags -> Score 0, NONE
    score, sev = scorer.calculate_score([])
    assert score == 0.0
    assert sev == AnomalySeverity.NONE
    summary = scorer.synthesize_summary([], [], sev, score)
    assert "consistent" in summary.lower()

    # Single flag with score contribution 25 -> Score 25, LOW
    flag_low = AnomalyFlag(
        rule_id="ANOM-FIN-002",
        anomaly_type="BALANCE_SHORTFALL",
        severity=AnomalySeverity.LOW,
        description="Minor balance discrepancy",
        expected_value="200000.0",
        observed_value="180000.0",
        source_documents=["bank_statement"],
        evidence="Bank balance variance",
    )
    score, sev = scorer.calculate_score([flag_low])
    assert score == 25.0
    assert sev == AnomalySeverity.LOW

    # Flags accumulating to > 100 clamped at 100.0, HIGH
    flag_high1 = AnomalyFlag(
        rule_id="ANOM-ID-001",
        anomaly_type="NAME_MISMATCH",
        severity=AnomalySeverity.HIGH,
        description="Name discrepancy",
        expected_value="Alice",
        observed_value="Bob",
        source_documents=["salary_slip"],
        evidence="Identity mismatch",
    )
    flag_high2 = AnomalyFlag(
        rule_id="ANOM-INC-001",
        anomaly_type="INCOME_MISMATCH",
        severity=AnomalySeverity.HIGH,
        description="Income discrepancy",
        expected_value="100000",
        observed_value="40000",
        source_documents=["salary_slip"],
        evidence="Income mismatch",
    )
    flag_high3 = AnomalyFlag(
        rule_id="ANOM-FIN-001",
        anomaly_type="UNDISCLOSED_LIABILITY",
        severity=AnomalySeverity.HIGH,
        description="Undisclosed EMI",
        expected_value="10000",
        observed_value="35000",
        source_documents=["bank_statement"],
        evidence="EMI debit",
    )
    # Sum of weights: 40 + 35 + 35 = 110 -> clamped to 100.0
    score, sev = scorer.calculate_score([flag_high1, flag_high2, flag_high3])
    assert score == 100.0
    assert sev == AnomalySeverity.HIGH


def test_string_similarity_and_normalization():
    """Verify name normalization and token-based similarity."""
    assert normalize_string("  Dr. Rajesh   Kumar  ") == "DR RAJESH KUMAR"
    assert calculate_name_similarity("Rajesh Kumar", "Rajesh Kumar") == 1.0
    assert (
        calculate_name_similarity("Kumar Rajesh", "Rajesh Kumar") == 1.0
    )  # Token order invariant
    assert calculate_name_similarity("Rajesh Kumar", "Mukesh Kumar") < 0.85
    assert calculate_name_similarity("", "Rajesh") == 0.0


def test_no_duplicate_flags():
    """Verify that detectors produce unique, non-duplicative rule flags per applicant."""
    detector = CrossDocumentAnomalyDetector()
    pkg_dir = os.path.join(DOCUMENTS_DIR, "APP0006")
    intake = DocumentIntakeAgent()
    pkg = intake.process_package("APP0006", pkg_dir)
    res = detector.detect_anomalies(pkg)
    rule_ids = [f.rule_id for f in res.flags]
    assert len(rule_ids) == len(set(rule_ids))


def test_malformed_and_low_confidence_fields():
    """Verify detector handles missing or malformed fields gracefully without crashing."""
    detector = CrossDocumentAnomalyDetector()
    malformed_pkg = DocumentPackageResult(
        applicant_id="APP9999",
        package_dir="data/documents/dummy",
        documents_found=[],
        documents_missing=["loan_application"],
    )
    res = detector.detect_anomalies(malformed_pkg)
    assert res.has_anomalies is False
    assert res.anomaly_score == 0.0
    assert "loan_application" in res.missing_evidence


def test_empty_document_package(sample_applicant: Applicant):
    """Verify graceful handling when an empty DocumentPackageResult is passed."""
    agent = FraudAnomalyAgent()
    empty_pkg = DocumentPackageResult(
        applicant_id=sample_applicant.applicant_id,
        package_dir="data/documents/empty",
        documents_found=[],
        documents_missing=[
            "loan_application",
            "identity_proof",
            "salary_slip",
            "bank_statement",
        ],
    )
    res = agent.detect(empty_pkg)
    assert res.has_anomalies is False
    assert res.anomaly_score == 0.0
    assert res.severity == AnomalySeverity.NONE
    assert len(res.flags) == 0
    assert len(res.missing_evidence) == 4


def test_anomaly_detector_legacy_interface(sample_applicant: Applicant):
    """Verify AnomalyDetector backward-compatible detect_inconsistencies method."""
    detector = AnomalyDetector()
    results = detector.detect_inconsistencies(sample_applicant, [])
    assert isinstance(results, list)
    assert len(results) == 0


# ==============================================================================
# COHORT INTEGRATION TESTS (APP0001 - APP0030)
# ==============================================================================


@pytest.mark.parametrize(
    "app_num",
    [
        1,
        2,
        3,
        pytest.param(4, marks=requires_tesseract),
        pytest.param(5, marks=requires_tesseract),
    ],
)
def test_cohort_normal_applicants(
    app_num: int, intake_agent: DocumentIntakeAgent, fraud_agent: FraudAnomalyAgent
):
    """APP0001-APP0005: Normal / consistent applicants have no anomalies and no fraud flags."""
    app_id = f"APP{app_num:04d}"
    pkg_dir = os.path.join(DOCUMENTS_DIR, app_id)
    pkg = intake_agent.process_package(app_id, pkg_dir)
    res = fraud_agent.detect(pkg)

    assert res.has_anomalies is False
    assert res.anomaly_score == 0.0
    assert res.severity == AnomalySeverity.NONE
    assert len(res.flags) == 0
    assert len(res.missing_evidence) == 0


@pytest.mark.parametrize(
    "app_num", [6, 7, 8, 9, pytest.param(10, marks=requires_tesseract)]
)
def test_cohort_income_mismatch_applicants(
    app_num: int, intake_agent: DocumentIntakeAgent, fraud_agent: FraudAnomalyAgent
):
    """APP0006-APP0010: Income mismatch cohort triggers ANOM-INC-001 anomaly."""
    app_id = f"APP{app_num:04d}"
    pkg_dir = os.path.join(DOCUMENTS_DIR, app_id)
    pkg = intake_agent.process_package(app_id, pkg_dir)
    res = fraud_agent.detect(pkg)

    assert res.has_anomalies is True
    assert res.anomaly_score > 0.0
    assert any(f.rule_id == "ANOM-INC-001" for f in res.flags)
    # Ensure explainability evidence exists
    income_flag = next(f for f in res.flags if f.rule_id == "ANOM-INC-001")
    assert income_flag.expected_value is not None
    assert income_flag.observed_value is not None
    assert "Income discrepancy" in income_flag.description
    assert len(income_flag.evidence) > 0


@pytest.mark.parametrize("app_num", range(11, 16))
def test_cohort_name_mismatch_applicants(
    app_num: int, intake_agent: DocumentIntakeAgent, fraud_agent: FraudAnomalyAgent
):
    """APP0011-APP0015: Name mismatch cohort triggers ANOM-ID-001 identity anomaly."""
    app_id = f"APP{app_num:04d}"
    pkg_dir = os.path.join(DOCUMENTS_DIR, app_id)
    pkg = intake_agent.process_package(app_id, pkg_dir)
    res = fraud_agent.detect(pkg)

    assert res.has_anomalies is True
    assert res.anomaly_score > 0.0
    assert any(f.rule_id == "ANOM-ID-001" for f in res.flags)
    id_flag = next(f for f in res.flags if f.rule_id == "ANOM-ID-001")
    assert id_flag.expected_value != id_flag.observed_value


@pytest.mark.parametrize("app_num", range(16, 21))
def test_cohort_missing_documents_applicants(
    app_num: int, intake_agent: DocumentIntakeAgent, fraud_agent: FraudAnomalyAgent
):
    """APP0016-APP0020: Missing documents are tracked under missing_evidence, NOT as fraud/anomalies."""
    app_id = f"APP{app_num:04d}"
    pkg_dir = os.path.join(DOCUMENTS_DIR, app_id)
    pkg = intake_agent.process_package(app_id, pkg_dir)
    res = fraud_agent.detect(pkg)

    # Missing documents alone must NOT trigger anomaly flags or fraud classifications
    assert res.has_anomalies is False
    assert res.anomaly_score == 0.0
    assert res.severity == AnomalySeverity.NONE
    assert len(res.flags) == 0
    assert len(res.missing_evidence) >= 1


@pytest.mark.parametrize("app_num", range(21, 26))
def test_cohort_financial_inconsistency_applicants(
    app_num: int, intake_agent: DocumentIntakeAgent, fraud_agent: FraudAnomalyAgent
):
    """APP0021-APP0025: Financial inconsistency cohort triggers ANOM-FIN-001 or ANOM-FIN-002."""
    app_id = f"APP{app_num:04d}"
    pkg_dir = os.path.join(DOCUMENTS_DIR, app_id)
    pkg = intake_agent.process_package(app_id, pkg_dir)
    res = fraud_agent.detect(pkg)

    assert res.has_anomalies is True
    assert res.anomaly_score > 0.0
    assert any(f.rule_id in ["ANOM-FIN-001", "ANOM-FIN-002"] for f in res.flags)


@pytest.mark.parametrize("app_num", range(26, 31))
def test_cohort_borderline_applicants(
    app_num: int, intake_agent: DocumentIntakeAgent, fraud_agent: FraudAnomalyAgent
):
    """APP0026-APP0030: Borderline risk profile is NOT falsely flagged as an anomaly."""
    app_id = f"APP{app_num:04d}"
    pkg_dir = os.path.join(DOCUMENTS_DIR, app_id)
    pkg = intake_agent.process_package(app_id, pkg_dir)
    res = fraud_agent.detect(pkg)

    assert res.has_anomalies is False
    assert res.anomaly_score == 0.0
    assert res.severity == AnomalySeverity.NONE
    assert len(res.flags) == 0
    assert len(res.missing_evidence) == 0


# ==============================================================================
# BOUNDARY & STAGE 7/8 PLACEHOLDER TESTS
# ==============================================================================


def test_decision_agent_execution(sample_applicant: Applicant):
    """Verify DecisionReasoningAgent executes decision synthesis cleanly."""
    agent = DecisionReasoningAgent()
    assert agent is not None

    eligibility = EligibilityResult(is_eligible=True)
    risk = RiskResult()
    anomaly = AnomalyResult()

    result = agent.decide(sample_applicant, eligibility, risk, anomaly)
    assert result.recommendation.value in ["APPROVE", "REJECT", "MANUAL_REVIEW"]
    assert result.confidence >= 0.0


@pytest.mark.usefixtures("synthetic_catalogue_manifest")
def test_orchestrator_agent_execution(sample_applicant: Applicant):
    """Verify OrchestratorAgent executes the underwriting pipeline."""
    orchestrator = OrchestratorAgent()
    assert orchestrator is not None

    result = orchestrator.run_pipeline(sample_applicant)
    assert result.application_id == sample_applicant.applicant_id
    assert result.orchestration_status.value in ["SUCCESS", "PARTIAL_SUCCESS"]


def test_decision_result_schema():
    """Verify DecisionResult schema defaults and types."""
    decision = DecisionResult(
        recommendation=RecommendationType.APPROVE,
        confidence=0.92,
        reasoning=["All policy criteria passed", "Low risk profile"],
        summary="Applicant strongly qualifies for requested facility.",
    )
    assert decision.recommendation == RecommendationType.APPROVE
    assert decision.requires_manual_review is True


def test_configuration_loading():
    """Verify configuration loads cleanly with default development settings."""
    settings = get_settings()
    assert settings.app_env in ["development", "test", "production"]
    assert "sqlite" in settings.database_url


def test_database_connection(tmp_path, monkeypatch):
    """Verify SQLite database connection context manager functions cleanly."""
    db_file = tmp_path / "test_connection.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    get_settings.cache_clear()
    try:
        with get_database_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 AS alive;")
            row = cursor.fetchone()
            assert row["alive"] == 1
    finally:
        get_settings.cache_clear()


def _mk_ef(name: str, val, doc: str, status: str = "valid") -> ExtractedField:
    return ExtractedField(
        field_name=name,
        value=val,
        confidence=0.92,
        source_document=doc,
        evidence=f"{name}={val}",
        validation_status=status,
    )


def test_cross_document_salary_vs_bank_and_employer_formatting_checks():
    """Verify Task 7 cross-doc tolerance, salary vs bank, multi-slip, employer suffix, and missing/invalid safety."""
    detector = CrossDocumentAnomalyDetector()

    # 1. Clean formatting variance (corporate suffix dot + small <15% salary/credit variance)
    clean_pkg = DocumentPackageResult(
        applicant_id="APP_CROSS_OK",
        package_dir="/tmp/ok",
        documents_found=[
            ClassifiedDocument(
                document_id="D1",
                file_path="loan_application.pdf",
                document_type="loan_application",
                classification_confidence=0.95,
                classification_evidence="app",
                extracted_fields={
                    "applicant_name": _mk_ef(
                        "applicant_name", "Rohan Mehta", "loan_application.pdf"
                    ),
                    "employer_name": _mk_ef(
                        "employer_name",
                        "TechNova Solutions Pvt. Ltd.",
                        "loan_application.pdf",
                    ),
                    "monthly_income": _mk_ef(
                        "monthly_income", 100000.0, "loan_application.pdf"
                    ),
                },
            ),
            ClassifiedDocument(
                document_id="D2",
                file_path="salary_slip.pdf",
                document_type="salary_slip",
                classification_confidence=0.95,
                classification_evidence="slip",
                extracted_fields={
                    "employee_name": _mk_ef(
                        "employee_name", "Mr. Rohan Mehta", "salary_slip.pdf"
                    ),
                    "employer_name": _mk_ef(
                        "employer_name", "TechNova Solutions Pvt Ltd", "salary_slip.pdf"
                    ),
                    "net_salary": _mk_ef("net_salary", 100000.0, "salary_slip.pdf"),
                },
            ),
            ClassifiedDocument(
                document_id="D3",
                file_path="bank_statement.pdf",
                document_type="bank_statement",
                classification_confidence=0.95,
                classification_evidence="bank",
                extracted_fields={
                    "account_holder": _mk_ef(
                        "account_holder", "Rohan Mehta", "bank_statement.pdf"
                    ),
                    "salary_credit": _mk_ef(
                        "salary_credit", 92000.0, "bank_statement.pdf"
                    ),
                },
            ),
        ],
    )
    res_ok = detector.detect_anomalies(clean_pkg)
    assert res_ok.has_anomalies is False

    # 2. Direct salary slip vs bank credit discrepancy (without loan application)
    mismatch_pkg = DocumentPackageResult(
        applicant_id="APP_CROSS_DIFF",
        package_dir="/tmp/diff",
        documents_found=[
            ClassifiedDocument(
                document_id="D2",
                file_path="salary_slip.pdf",
                document_type="salary_slip",
                classification_confidence=0.95,
                classification_evidence="slip",
                extracted_fields={
                    "employee_name": _mk_ef(
                        "employee_name", "Rohan Mehta", "salary_slip.pdf"
                    ),
                    "employer_name": _mk_ef(
                        "employer_name", "Alpha Beta Corp", "salary_slip.pdf"
                    ),
                    "net_salary": _mk_ef("net_salary", 100000.0, "salary_slip.pdf"),
                },
            ),
            ClassifiedDocument(
                document_id="D3",
                file_path="bank_statement.pdf",
                document_type="bank_statement",
                classification_confidence=0.95,
                classification_evidence="bank",
                extracted_fields={
                    "account_holder": _mk_ef(
                        "account_holder", "Rohan Mehta", "bank_statement.pdf"
                    ),
                    "salary_credit": _mk_ef(
                        "salary_credit", 55000.0, "bank_statement.pdf"
                    ),
                },
            ),
            ClassifiedDocument(
                document_id="D4",
                file_path="employment_proof.pdf",
                document_type="employment_proof",
                classification_confidence=0.95,
                classification_evidence="emp",
                extracted_fields={
                    "applicant_name": _mk_ef(
                        "applicant_name", "Rohan Mehta", "employment_proof.pdf"
                    ),
                    "employer_name": _mk_ef(
                        "employer_name",
                        "Completely Different Enterprise",
                        "employment_proof.pdf",
                    ),
                },
            ),
        ],
    )
    res_diff = detector.detect_anomalies(mismatch_pkg)
    rule_ids = {f.rule_id for f in res_diff.flags}
    assert "ANOM-INC-001" in rule_ids
    assert "ANOM-DOC-001" in rule_ids

    # 3. Invalid fields are ignored cleanly without triggering bogus fraud flags
    invalid_pkg = DocumentPackageResult(
        applicant_id="APP_INVALID",
        package_dir="/tmp/inv",
        documents_found=[
            ClassifiedDocument(
                document_id="D2",
                file_path="salary_slip.pdf",
                document_type="salary_slip",
                classification_confidence=0.95,
                classification_evidence="slip",
                extracted_fields={
                    "net_salary": _mk_ef(
                        "net_salary", -1000.0, "salary_slip.pdf", status="invalid"
                    ),
                },
            )
        ],
        documents_missing=["bank_statement"],
    )
    res_inv = detector.detect_anomalies(invalid_pkg)
    assert res_inv.has_anomalies is False
    assert "bank_statement" in res_inv.missing_evidence


def test_fraud_signals_keep_distinct_evidence_and_never_establish_authority(
    sample_applicant,
):
    filename = "bank_statement.pdf"
    package = DocumentPackageResult(
        applicant_id=sample_applicant.applicant_id,
        package_dir="/tmp/synthetic-financial-anomalies",
        documents_found=[
            ClassifiedDocument(
                document_id="SYN-BANK",
                file_path=filename,
                document_type="bank_statement",
                classification_confidence=0.98,
                classification_evidence="Synthetic bank statement",
                extracted_fields={
                    "emi_debit": _mk_ef("emi_debit", 60_000.0, filename),
                    "closing_balance": _mk_ef("closing_balance", 5_000.0, filename),
                },
            )
        ],
        documents_missing=["salary_slip"],
    )
    result = CrossDocumentAnomalyDetector().detect_anomalies(package, sample_applicant)
    flags = {flag.rule_id: flag for flag in result.flags}
    assert set(flags) == {"ANOM-FIN-001", "ANOM-FIN-002"}
    assert all(flag.source_documents for flag in flags.values())
    assert result.has_anomalies and result.severity == AnomalySeverity.HIGH
    assert "salary_slip" in result.missing_evidence
    assert "guilty" not in result.summary.lower()
