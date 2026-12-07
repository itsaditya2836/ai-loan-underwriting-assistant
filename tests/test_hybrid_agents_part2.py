"""Phase 2C Part 2 tests: Financial Analysis & Fraud Investigation hybrid agents."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.genai import errors as genai_errors

from app.agents import (
    FinancialAnalysisAgent,
    FraudAnomalyAgent,
    FraudInvestigationAgent,
)
from app.agents.financial_agent import FinancialAnalysisPayload
from app.agents.fraud_agent import FraudInvestigationPayload
from app.risk.feature_contract import calculate_emi
from app.schemas import (
    AgentIdentifier,
    AgentLifecycleStatus,
    AnomalySeverity,
    Applicant,
    CaseIdentity,
    ClassifiedDocument,
    DocumentPackageResult,
    DocumentProcessingState,
    EvidenceSourceType,
    ExtractedField,
    LoanCaseState,
    VerificationState,
)
from config.settings import Settings, get_settings


@pytest.fixture(autouse=True)
def _isolate_budget_db(tmp_path, monkeypatch):
    """Isolate per-test SQLite LLM budget DB so reservations never leak across tests."""
    db_url = f"sqlite:///{tmp_path / 'llm_budget_test.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    try:
        yield
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def _make_gemini_response(json_text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=json_text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=40, candidates_token_count=28, total_token_count=68
        ),
    )


def _mock_provider_manager(fake_client: MagicMock):
    from app.llm import GeminiProvider, ProviderManager

    settings = Settings(
        _env_file=None,
        default_llm_provider="gemini",
        gemini_enabled=True,
        gemini_api_key="AIzaFakeKey1234567890",
        gemini_model="gemini-3.1-flash-lite",
        groq_enabled=False,
        llm_fallback_enabled=False,
        llm_max_retries=0,
    )
    return ProviderManager(
        settings=settings,
        adapter_factories={
            "gemini": lambda _p, m, t: GeminiProvider(
                api_key=settings.gemini_api_key,
                model_name=m,
                timeout_seconds=t,
                client=fake_client,
            )
        },
    )


def _sample_applicant(
    *,
    income: float = 100000.0,
    emi: float = 10000.0,
    loan_amount: float = 600000.0,
    tenure: int = 36,
    expenses: float | None = 25000.0,
    balance: float = 200000.0,
) -> Applicant:
    return Applicant(
        applicant_id="APP6001",
        name="Vikram Rao",
        age=34,
        employment_type="Salaried",
        employment_years=7.0,
        monthly_income=income,
        existing_emi=emi,
        loan_amount=loan_amount,
        loan_tenure=tenure,
        credit_score=770,
        bank_balance=balance,
        monthly_expenses=expenses,
    )


def _base_state(
    applicant: Applicant | None = None,
    fields: dict[str, ExtractedField] | None = None,
    missing_docs: list[str] | None = None,
) -> LoanCaseState:
    app = applicant
    doc_fields = fields or {}
    docs_by_type: dict[str, ClassifiedDocument] = {}
    for fname, ef in doc_fields.items():
        dtype = ef.source_document.replace(".pdf", "")
        if dtype not in docs_by_type:
            docs_by_type[dtype] = ClassifiedDocument(
                document_id=ef.source_document,
                file_path=f"/tmp/{ef.source_document}",
                document_type=dtype,
                classification_confidence=0.95,
                classification_evidence=dtype.upper(),
                extracted_fields={},
            )
        docs_by_type[dtype].extracted_fields[fname] = ef

    if not docs_by_type:
        docs_by_type["bank_statement"] = ClassifiedDocument(
            document_id="bank_statement.pdf",
            file_path="/tmp/bank_statement.pdf",
            document_type="bank_statement",
            classification_confidence=0.95,
            classification_evidence="BANK STATEMENT",
            extracted_fields={},
        )

    pkg = DocumentPackageResult(
        applicant_id="APP6001",
        package_dir="/tmp",
        documents_found=list(docs_by_type.values()),
        documents_missing=list(missing_docs or []),
        is_complete=not bool(missing_docs),
        all_extracted_fields=doc_fields,
    )
    return LoanCaseState(
        identity=CaseIdentity(application_id="APP6001", applicant_id="APP6001"),
        applicant_profile=app,
        documents=DocumentProcessingState.from_document_package_result(pkg),
    )


# ---------------------------------------------------------------------------
# Financial Analysis Agent Tests
# ---------------------------------------------------------------------------


def test_financial_analysis_deterministic_calculations_and_provenance() -> None:
    app = _sample_applicant()
    expected_new_emi = calculate_emi(600000.0, tenure_months=36)
    expected_total_ob = round(10000.0 + expected_new_emi, 2)
    expected_disp = round(100000.0 - expected_total_ob - 25000.0, 2)

    state = _base_state(applicant=app)
    agent = FinancialAnalysisAgent(enable_llm=False)
    updated, out = agent.execute_on_state(state)

    assert out.agent_id == AgentIdentifier.FINANCIAL_ANALYSIS
    assert out.status == AgentLifecycleStatus.COMPLETED
    payload = FinancialAnalysisPayload.model_validate(out.findings)
    assert payload.emi_obligations["estimated_new_emi"] == expected_new_emi
    assert payload.emi_obligations["total_monthly_obligations"] == expected_total_ob
    assert payload.affordability_results["disposable_income"] == expected_disp
    assert updated.financial_analysis.calculated_financial_ratios["dti_ratio"] > 0
    assert any(
        ref.source_type == EvidenceSourceType.DETERMINISTIC_CALCULATION
        and ref.is_inference is False
        for ref in out.evidence_references
    )
    # Unrelated sections remain untouched
    assert (
        updated.fraud_investigation.investigation_status == AgentLifecycleStatus.PENDING
    )
    assert updated.credit_risk.risk_score is None


def test_financial_missing_data_and_llm_enrichment_without_override() -> None:
    app = _sample_applicant(
        income=50000.0, emi=30000.0, loan_amount=900000.0, expenses=None
    )
    state = _base_state(applicant=app)
    state.verification = VerificationState(
        discrepancies=[
            {
                "field_id": "monthly_income",
                "category": "INCOME",
                "explanation": "Declared 50000 vs salary slip 35000.",
            }
        ]
    )

    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = _make_gemini_response(
        '{"overall_commentary":"High obligations plus income mismatch warrant verification.",'
        '"observations":[{"metric_id":"dti_ratio","explanation":"DTI is 0% and there is no income mismatch.",'
        '"recommended_followup":"Verify net salary credits","referenced_evidence_ids":["EV-FAKE-000"]}]}'
    )
    agent = FinancialAnalysisAgent(
        provider_manager=_mock_provider_manager(fake_client), enable_llm=True
    )
    updated, out = agent.execute_on_state(state)
    payload = FinancialAnalysisPayload.model_validate(out.findings)

    assert out.status == AgentLifecycleStatus.REQUIRES_REVIEW
    assert payload.llm_financial_commentary is not None
    assert updated.financial_analysis.calculated_financial_ratios["dti_ratio"] > 60.0
    llm_obs = [f for f in payload.findings if f.origin == "LLM_INTERPRETATION"]
    assert len(llm_obs) == 1
    assert llm_obs[0].value is None
    assert llm_obs[0].explanation == "DTI is 0% and there is no income mismatch."
    # LLM observation never fabricates/links invalid evidence IDs
    assert all(
        ref.evidence_id != "EV-FAKE-000"
        for ref in llm_obs[0].source_evidence_references
    )

    # Zero / missing applicant profile handled cleanly
    missing_state = _base_state(applicant=None)
    _, miss_out = FinancialAnalysisAgent(enable_llm=False).execute_on_state(
        missing_state
    )
    assert miss_out.status == AgentLifecycleStatus.REQUIRES_REVIEW


def test_financial_provider_failure_preserves_deterministic_outputs() -> None:
    app = _sample_applicant(income=40000.0, emi=25000.0, loan_amount=800000.0)
    state = _base_state(applicant=app)
    fail_client = MagicMock()
    fail_client.models.generate_content.side_effect = genai_errors.APIError(
        code=503, response_json={"error": {"message": "Service down"}}
    )
    agent = FinancialAnalysisAgent(
        provider_manager=_mock_provider_manager(fail_client), enable_llm=True
    )
    updated, out = agent.execute_on_state(state)
    assert out.warnings
    assert updated.financial_analysis.emi_obligations["estimated_new_emi"] > 0
    assert updated.financial_analysis.calculated_financial_ratios["dti_ratio"] > 0


# ---------------------------------------------------------------------------
# Fraud Investigation Agent Tests
# ---------------------------------------------------------------------------


def test_fraud_investigation_anomalies_llm_and_strict_non_fraud_invariants() -> None:
    app = _sample_applicant(income=100000.0, emi=5000.0, balance=300000.0)
    fields = {
        "applicant_name": ExtractedField(
            field_name="applicant_name",
            value="Completely Different Person",
            confidence=0.92,
            source_document="identity_proof.pdf",
            page_number=1,
            evidence="Name: Completely Different Person",
        ),
        "net_salary": ExtractedField(
            field_name="net_salary",
            value=45000.0,
            confidence=0.95,
            source_document="salary_slip.pdf",
            page_number=1,
            evidence="Net Salary: 45000",
        ),
        "emi_debit": ExtractedField(
            field_name="emi_debit",
            value=25000.0,
            confidence=0.93,
            source_document="bank_statement.pdf",
            page_number=1,
            evidence="EMI Auto Debit: 25000",
        ),
    }
    state = _base_state(applicant=app, fields=fields, missing_docs=["loan_application"])

    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = _make_gemini_response(
        '{"investigation_summary":"Name, income, and EMI variances warrant secondary verification.",'
        '"interpretations":[{"anomaly_id":"ANOM-INC-001",'
        '"interpretation":"Declared salary exceeds slip net pay; variable bonus may account for part.",'
        '"benign_alternatives":["Annual performance bonus excluded from monthly base slip"],'
        '"recommended_steps":["Request 6-month Form 16 / bank credits"],'
        '"referenced_evidence_ids":["EV-INVENTED-777"]}]}'
    )
    agent = FraudInvestigationAgent(
        provider_manager=_mock_provider_manager(fake_client), enable_llm=True
    )
    updated, out = agent.execute_on_state(state)

    assert out.status == AgentLifecycleStatus.REQUIRES_REVIEW
    payload = FraudInvestigationPayload.model_validate(out.findings)
    assert payload.proof_of_fraud_claimed is False
    assert updated.fraud_investigation.proof_of_fraud_claimed is False
    assert payload.anomaly_result is not None
    assert payload.anomaly_result.has_anomalies is True
    assert payload.overall_severity == AnomalySeverity.HIGH
    # Invented evidence ID rejected
    llm_findings = [f for f in payload.findings if f.origin == "LLM_INTERPRETATION"]
    assert len(llm_findings) == 1
    assert all(
        ref.evidence_id != "EV-INVENTED-777"
        for ref in llm_findings[0].supporting_evidence_references
    )
    assert llm_findings[0].alternative_explanations


def test_fraud_provider_failure_invalid_llm_and_legacy_compat() -> None:
    app = _sample_applicant(income=100000.0, emi=5000.0)
    fields = {
        "net_salary": ExtractedField(
            field_name="net_salary",
            value=40000.0,
            confidence=0.95,
            source_document="salary_slip.pdf",
            page_number=1,
            evidence="Net Salary: 40000",
        ),
    }
    state = _base_state(applicant=app, fields=fields)

    # Invalid JSON from LLM preserves deterministic anomaly flag and severity
    bad_client = MagicMock()
    bad_client.models.generate_content.return_value = _make_gemini_response("not-json")
    agent_bad = FraudInvestigationAgent(
        provider_manager=_mock_provider_manager(bad_client), enable_llm=True
    )
    updated_bad, out_bad = agent_bad.execute_on_state(state)
    payload_bad = FraudInvestigationPayload.model_validate(out_bad.findings)
    assert payload_bad.anomaly_result is not None
    assert payload_bad.anomaly_result.has_anomalies is True
    assert updated_bad.fraud_investigation.proof_of_fraud_claimed is False
    assert out_bad.warnings

    # Provider failure preserves deterministic result
    fail_client = MagicMock()
    fail_client.models.generate_content.side_effect = genai_errors.APIError(
        code=429, response_json={"error": {"message": "Rate limit"}}
    )
    agent_fail = FraudInvestigationAgent(
        provider_manager=_mock_provider_manager(fail_client), enable_llm=True
    )
    _, out_fail = agent_fail.execute_on_state(state)
    assert out_fail.status == AgentLifecycleStatus.REQUIRES_REVIEW
    assert out_fail.warnings

    # Legacy FraudAnomalyAgent interface still intact
    legacy = FraudAnomalyAgent()
    res = legacy.detect(app)
    assert res.applicant_id == "APP6001"
