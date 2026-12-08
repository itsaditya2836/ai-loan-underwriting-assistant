"""Tests for Risk Assessment Agent, ML Model, Rules Engine, and Scoring.

Verifies:
- RiskResult schema validation, field defaults, and legacy syncing
- Financial feature engineering and amortization calculations
- Deterministic explainable factor extraction (adverse and protective)
- Baseline weighted risk scoring
- ML model inference, feature importances, and reproducibility
- RiskAgent evaluation with structured Applicant and Stage 3 DocumentPackageResult
- Explicit absence of loan approval decisions or fraud labeling
"""

import json
import math
import os
from decimal import Decimal, localcontext

import joblib
import numpy as np
import pytest
from pydantic import ValidationError
from sklearn.dummy import DummyClassifier

from app.agents.document_agent import DocumentIntakeAgent
from app.agents.risk_agent import RiskAgent
from app.orchestration.orchestrator import UnderwritingOrchestrator
from app.risk.feature_contract import (
    FEATURE_CONTRACT_VERSION,
    RISK_FEATURE_CONTRACT,
    FeatureValidationError,
)
from app.risk.features import (
    RISK_FEATURE_NAMES,
    calculate_emi,
    extract_features,
)
from app.risk.risk_model import (
    DEFAULT_METADATA_PATH,
    DEFAULT_MODEL_PATH,
    MLRiskModel,
    RiskModelContractError,
    RiskModelIntegrityError,
    RiskModelLoadError,
    compute_artifact_sha256,
)
from app.risk.rules import RiskRulesEngine
from app.risk.scoring import RiskScorer
from app.schemas.applicant import (
    Applicant,
    DocumentPackageResult,
    ExtractedField,
    RiskLevel,
    RiskResult,
)


@pytest.fixture
def sample_applicant() -> Applicant:
    """Fixture providing a standard valid Applicant instance."""
    return Applicant(
        applicant_id="app_002",
        name="Jordan Lee",
        age=28,
        employment_type="Self-Employed",
        employment_years=3.0,
        monthly_income=90000.0,
        existing_emi=20000.0,
        loan_amount=1000000.0,
        loan_tenure=60,
        credit_score=780,
        bank_balance=250000.0,
    )


@pytest.fixture
def high_risk_applicant() -> Applicant:
    """Applicant with adverse financial indicators."""
    return Applicant(
        applicant_id="app_high",
        name="High Risk User",
        age=24,
        employment_type="Salaried",
        employment_years=1.0,
        monthly_income=35000.0,
        existing_emi=18000.0,
        loan_amount=1500000.0,
        loan_tenure=36,
        credit_score=570,
        bank_balance=15000.0,
    )


# ---------------------------------------------------------------------------
# Schema and Data Contract Tests
# ---------------------------------------------------------------------------


def test_risk_result_schema():
    """Verify RiskResult schema instantiation, defaults, and legacy field sync."""
    result = RiskResult(
        risk_score=24.5,
        risk_level=RiskLevel.LOW,
        risk_factors=["Self-employed profile"],
        model_version="rule_v1",
        remarks="Low probability of default.",
    )
    assert result.risk_score == 24.5
    assert result.risk_level == RiskLevel.LOW
    assert result.risk_category == RiskLevel.LOW
    assert len(result.risk_factors) == 1
    assert result.explanation == "Low probability of default."
    assert result.remarks == "Low probability of default."


def test_risk_level_enum():
    """Verify RiskLevel contains all 4 tiers including BORDERLINE."""
    assert RiskLevel.LOW.value == "LOW"
    assert RiskLevel.MEDIUM.value == "MEDIUM"
    assert RiskLevel.HIGH.value == "HIGH"
    assert RiskLevel.BORDERLINE.value == "BORDERLINE"


# ---------------------------------------------------------------------------
# Feature Engineering and EMI Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("annual_rate", "months"),
    [(0.105, 1), (0.105, 480), (0.105, 100_000), (1e-15, 36), (-0.03, 36), (0.0, 36)],
)
def test_emi_matches_decimal_at_numerical_boundaries(annual_rate, months):
    principal = 350_000.0
    with localcontext() as context:
        context.prec = 50
        rate = Decimal(str(annual_rate)) / 12
        amount = Decimal(str(principal))
        if rate:
            expected = amount * rate / (1 - (1 + rate) ** -months)
        else:
            expected = amount / months

    assert calculate_emi(principal, annual_rate, months) == float(round(expected, 2))


def test_calculate_emi_standard():
    """Verify standard monthly amortization formula against known values."""
    # 500,000 INR at 10.5% p.a. for 60 months
    # r = 0.105 / 12 = 0.00875
    # EMI should be approx 10,746.95 INR
    emi = calculate_emi(500000.0, annual_rate=0.105, tenure_months=60)
    assert 10740.0 < emi < 10755.0

    # Zero principal or tenure
    assert calculate_emi(0.0, 0.105, 60) == 0.0
    assert calculate_emi(500000.0, 0.105, 0) == 0.0


def test_extract_features_from_applicant(sample_applicant: Applicant):
    """Verify feature vector extraction and derived ratio computation."""
    feats = extract_features(sample_applicant)

    assert set(RISK_FEATURE_NAMES).issubset(set(feats.keys()))
    assert feats["credit_score"] == 780.0
    assert feats["monthly_income"] == 90000.0
    assert feats["existing_emi"] == 20000.0
    assert feats["loan_amount"] == 1000000.0
    assert feats["dti_ratio"] > 0.0
    assert feats["loan_to_income_ratio"] > 0.0
    assert feats["is_salaried"] == 0.0  # Self-employed


def test_extract_features_from_document_package():
    """Verify feature extraction from Stage 3 DocumentPackageResult."""
    package = DocumentPackageResult(
        applicant_id="APP_TEST",
        package_dir="/dummy",
        documents_found=[],
        all_extracted_fields={
            "age": ExtractedField(
                field_name="age",
                value=42,
                confidence=0.95,
                source_document="app.pdf",
                evidence="42",
            ),
            "declared_monthly_income": ExtractedField(
                field_name="declared_monthly_income",
                value=80000.0,
                confidence=0.95,
                source_document="app.pdf",
                evidence="80000",
            ),
            "credit_score": ExtractedField(
                field_name="credit_score",
                value=720,
                confidence=0.95,
                source_document="app.pdf",
                evidence="720",
            ),
            "loan_amount": ExtractedField(
                field_name="loan_amount",
                value=600000.0,
                confidence=0.95,
                source_document="app.pdf",
                evidence="600000",
            ),
            "loan_tenure": ExtractedField(
                field_name="loan_tenure",
                value=48,
                confidence=0.95,
                source_document="app.pdf",
                evidence="48",
            ),
        },
    )
    feats = extract_features(package)
    assert feats["age"] == 42.0
    assert feats["monthly_income"] == 80000.0
    assert feats["credit_score"] == 720.0
    assert feats["loan_amount"] == 600000.0


# ---------------------------------------------------------------------------
# Deterministic Rules and Factor Extraction Tests
# ---------------------------------------------------------------------------


def test_risk_rules_engine(sample_applicant: Applicant, high_risk_applicant: Applicant):
    """Verify explainable factor generation from applicant features."""
    engine = RiskRulesEngine()

    res_sample = engine.evaluate_rules(sample_applicant)
    assert "risk_factors" in res_sample
    assert "protective_factors" in res_sample
    # Prime credit score (780) should generate protective factor
    assert any("credit score" in f.lower() for f in res_sample["protective_factors"])

    res_high = engine.evaluate_rules(high_risk_applicant)
    # Low score (570) and high DTI should generate risk factors
    assert any("credit score" in f.lower() for f in res_high["risk_factors"])
    assert any("debt-to-income" in f.lower() for f in res_high["risk_factors"])


# ---------------------------------------------------------------------------
# Baseline Scorer Tests
# ---------------------------------------------------------------------------


def test_baseline_risk_scorer(
    sample_applicant: Applicant, high_risk_applicant: Applicant
):
    """Verify Baseline Weighted Scorer outputs bounded score and relative ordering."""
    scorer = RiskScorer()

    score_sample, level_sample = scorer.calculate_score(sample_applicant)
    assert 0.0 <= score_sample <= 100.0
    assert isinstance(level_sample, RiskLevel)

    score_high, level_high = scorer.calculate_score(high_risk_applicant)
    assert 0.0 <= score_high <= 100.0

    # High risk applicant must receive higher numerical risk score than prime applicant
    assert score_high > score_sample
    assert level_high in (RiskLevel.HIGH, RiskLevel.BORDERLINE)


# ---------------------------------------------------------------------------
# ML Risk Model Tests
# ---------------------------------------------------------------------------


def test_ml_risk_model_inference(sample_applicant: Applicant):
    """Verify ML Risk Model inference, probability outputs, and score boundaries."""
    model = MLRiskModel()
    score, category, probs = model.predict_risk(sample_applicant)

    assert 0.0 <= score <= 100.0
    assert isinstance(category, RiskLevel)
    assert sum(probs.values()) == pytest.approx(1.0, abs=1e-3)

    # Legacy probability method
    prob = model.predict_default_probability(sample_applicant)
    assert 0.0 <= prob <= 1.0


def test_ml_risk_model_reproducibility(sample_applicant: Applicant):
    """Verify ML Risk Model produces deterministic, identical outputs for identical inputs."""
    model = MLRiskModel()
    score1, cat1, probs1 = model.predict_risk(sample_applicant)
    score2, cat2, probs2 = model.predict_risk(sample_applicant)

    assert score1 == score2
    assert cat1 == cat2
    assert probs1 == probs2


def test_ml_risk_model_explain_prediction(sample_applicant: Applicant):
    """Verify feature importances and top features are populated."""
    model = MLRiskModel()
    explanation = model.explain_prediction(sample_applicant)

    assert "risk_score" in explanation
    assert "feature_importances" in explanation
    assert len(explanation["feature_importances"]) > 0
    assert "credit_score" in explanation["top_features"]


# ---------------------------------------------------------------------------
# Risk Agent End-to-End Tests
# ---------------------------------------------------------------------------


def test_risk_agent_assess_applicant(sample_applicant: Applicant):
    """Verify RiskAgent assess method returns complete, valid RiskResult."""
    agent = RiskAgent()
    result = agent.assess(sample_applicant)

    assert isinstance(result, RiskResult)
    assert result.applicant_id == "app_002"
    assert 0.0 <= result.risk_score <= 100.0
    assert result.risk_category in (
        RiskLevel.LOW,
        RiskLevel.MEDIUM,
        RiskLevel.BORDERLINE,
        RiskLevel.HIGH,
    )
    assert len(result.features_used) == len(RISK_FEATURE_NAMES)
    assert len(result.feature_importance) > 0
    assert len(result.evidence) > 0
    assert result.explanation is not None
    assert result.model_version is not None


def test_risk_agent_no_loan_decision(sample_applicant: Applicant):
    """Verify that RiskAgent produces risk categorization only, not loan approval decisions."""
    agent = RiskAgent()
    result = agent.assess(sample_applicant)

    # Risk result must not contain approval decisions
    res_dict = result.model_dump()
    assert "recommendation" not in res_dict
    assert result.risk_category.value in ["LOW", "MEDIUM", "HIGH", "BORDERLINE"]
    assert result.risk_category.value not in ["APPROVE", "REJECT", "MANUAL_REVIEW"]


def test_risk_agent_with_synthetic_documents():
    """Verify RiskAgent integrates with Stage 3 Document Intake on synthetic packages."""
    doc_dir = "data/documents/APP0003"
    if not os.path.exists(doc_dir):
        pytest.skip(f"Document directory {doc_dir} not found.")

    intake = DocumentIntakeAgent()
    package = intake.process_package(applicant_id="APP0003", package_dir=doc_dir)

    agent = RiskAgent()
    result = agent.assess(package)

    assert result.applicant_id == "APP0003"
    assert 0.0 <= result.risk_score <= 100.0
    assert result.risk_category in (
        RiskLevel.LOW,
        RiskLevel.MEDIUM,
        RiskLevel.BORDERLINE,
        RiskLevel.HIGH,
    )
    assert len(result.features_used) > 0


def test_risk_agent_with_missing_document_package():
    """Verify that an applicant with missing documents is assessed on available financials without fraud flags."""
    doc_dir = "data/documents/APP0016"
    if not os.path.exists(doc_dir):
        pytest.skip(f"Document directory {doc_dir} not found.")

    intake = DocumentIntakeAgent()
    package = intake.process_package(applicant_id="APP0016", package_dir=doc_dir)

    agent = RiskAgent()
    result = agent.assess(package)

    assert result.applicant_id == "APP0016"
    assert 0.0 <= result.risk_score <= 100.0
    # No fraud or anomaly terms in risk explanation
    assert "fraud" not in result.explanation.lower()


def test_applicant_preserves_expenses_dependents_and_zeros():
    """Applicant schema and feature contract preserve monthly_expenses, dependents, and explicit zeros."""
    applicant = Applicant(
        applicant_id="APP_ZERO_01",
        name="Zero Edge Case",
        age=35,
        employment_type="SALARIED",
        employment_years=0.0,
        monthly_income=80000.0,
        existing_emi=0.0,
        loan_amount=400000.0,
        loan_tenure=48,
        credit_score=740,
        bank_balance=0.0,
        monthly_expenses=0.0,
        number_of_dependents=0,
    )
    feats = extract_features(applicant)
    assert feats["employment_years"] == 0.0
    assert feats["existing_emi"] == 0.0
    assert feats["bank_balance"] == 0.0
    assert feats["monthly_expenses"] == 0.0
    assert feats["number_of_dependents"] == 0.0
    assert feats["is_salaried"] == 1.0


def test_applicant_rejects_negative_expenses_or_dependents():
    """Negative monthly_expenses or number_of_dependents fail Applicant validation."""
    with pytest.raises(ValidationError):
        Applicant(
            applicant_id="APP_BAD_01",
            name="Bad Expenses",
            age=30,
            employment_type="SALARIED",
            employment_years=3.0,
            monthly_income=50000.0,
            existing_emi=0.0,
            loan_amount=200000.0,
            loan_tenure=24,
            credit_score=700,
            monthly_expenses=-100.0,
        )

    with pytest.raises(ValidationError):
        Applicant(
            applicant_id="APP_BAD_02",
            name="Bad Dependents",
            age=30,
            employment_type="SALARIED",
            employment_years=3.0,
            monthly_income=50000.0,
            existing_emi=0.0,
            loan_amount=200000.0,
            loan_tenure=24,
            credit_score=700,
            number_of_dependents=-1,
        )


def test_orchestrator_applicant_training_serving_feature_parity():
    """Runtime Applicant loaded from JSON extracts identical features as training CSV row."""
    import pandas as pd

    csv_path = "data/synthetic_data/applicants.csv"
    df = pd.read_csv(csv_path)
    row = df[df["applicant_id"] == "APP0001"].iloc[0].to_dict()

    applicant = UnderwritingOrchestrator().load_applicant("APP0001")
    assert applicant is not None
    assert applicant.monthly_expenses == float(row["monthly_expenses"])
    assert applicant.number_of_dependents == int(row["number_of_dependents"])

    serving_feats = RISK_FEATURE_CONTRACT.extract(applicant)
    training_feats = RISK_FEATURE_CONTRACT.extract(row)
    assert serving_feats == training_feats


def test_sparse_document_package_uses_none_and_pipeline_imputation():
    """Missing optional fields extract as None and are handled cleanly by ML Pipeline imputer."""

    def _ef(name: str, val) -> ExtractedField:
        return ExtractedField(
            field_name=name,
            value=val,
            confidence=0.9,
            source_document="app.pdf",
            evidence=str(val),
        )

    pkg = DocumentPackageResult(
        applicant_id="APP_SPARSE_01",
        package_dir="/dummy",
        documents_found=[],
        all_extracted_fields={
            "age": _ef("age", 34),
            "declared_monthly_income": _ef("declared_monthly_income", 95000.0),
            "credit_score": _ef("credit_score", 745),
            "loan_amount": _ef("loan_amount", 500000.0),
            "loan_tenure": _ef("loan_tenure", 48),
        },
    )

    feats = RISK_FEATURE_CONTRACT.extract(pkg)
    assert feats["monthly_expenses"] is None
    assert feats["number_of_dependents"] is None
    assert feats["employment_years"] is None
    assert feats["bank_balance"] is None
    assert feats["net_disposable_income"] is None

    df = RISK_FEATURE_CONTRACT.to_dataframe([feats])
    assert math.isnan(df.iloc[0]["monthly_expenses"])
    assert math.isnan(df.iloc[0]["bank_balance"])

    ml_model = MLRiskModel()
    score, level, probs = ml_model.predict_risk(pkg)
    assert 0.0 <= score <= 100.0
    assert isinstance(level, RiskLevel)
    assert abs(sum(probs.values()) - 1.0) < 1e-4

    # Scorer & rules handle None optional values safely without crashing
    scorer = RiskScorer()
    base_score, base_level, breakdown = scorer.score_features(feats)
    assert 0.0 <= base_score <= 100.0
    assert isinstance(base_level, RiskLevel)
    assert breakdown["liquidity_risk"] == 50.0

    rules = RiskRulesEngine()
    risk_factors, protective_factors = rules.evaluate_factors(feats)
    assert isinstance(risk_factors, list)
    assert isinstance(protective_factors, list)


@pytest.mark.parametrize(
    "bad_record",
    [
        {
            "age": 30,
            "monthly_income": 50000.0,
            "loan_amount": 200000.0,
            "loan_tenure": 24,
        },  # missing credit_score
        {
            "age": 16,
            "monthly_income": 50000.0,
            "loan_amount": 200000.0,
            "loan_tenure": 24,
            "credit_score": 720,
        },  # age below 18
        {
            "age": 30,
            "monthly_income": 0.0,
            "loan_amount": 200000.0,
            "loan_tenure": 24,
            "credit_score": 720,
        },  # non-positive income
        {
            "age": 30,
            "monthly_income": 50000.0,
            "loan_amount": 200000.0,
            "loan_tenure": 24,
            "credit_score": 200,
        },  # invalid credit score
    ],
)
def test_feature_contract_rejects_missing_or_invalid_required_fields(bad_record):
    """Feature contract raises FeatureValidationError on missing or invalid required inputs."""
    with pytest.raises(FeatureValidationError):
        RISK_FEATURE_CONTRACT.extract(bad_record)


def test_ml_risk_model_fails_loudly_on_missing_or_corrupt_artifact(tmp_path):
    """MLRiskModel refuses silent auto-training or hardcoded fallback on broken artifacts."""
    missing_model = tmp_path / "does_not_exist.joblib"
    missing_meta = tmp_path / "does_not_exist.json"
    with pytest.raises(RiskModelLoadError):
        MLRiskModel(model_path=str(missing_model), metadata_path=str(missing_meta))

    corrupt_model = tmp_path / "corrupt.joblib"
    corrupt_model.write_text("not a valid joblib pickle", encoding="utf-8")
    with pytest.raises(RiskModelLoadError):
        MLRiskModel(model_path=str(corrupt_model), metadata_path=str(missing_meta))


def test_ml_risk_model_rejects_feature_contract_mismatch(tmp_path):
    """MLRiskModel rejects artifacts or metadata whose feature contract differs."""
    dummy = DummyClassifier(strategy="most_frequent")
    wrong_X = np.array([[1.0, 2.0], [3.0, 4.0]])
    dummy.fit(wrong_X, ["LOW", "HIGH"])
    dummy.feature_names_in_ = np.array(["wrong_a", "wrong_b"])

    bad_model_path = tmp_path / "bad_contract_model.joblib"
    joblib.dump(dummy, bad_model_path)

    with pytest.raises(RiskModelContractError):
        MLRiskModel(
            model_path=str(bad_model_path),
            metadata_path=str(tmp_path / "no_meta.json"),
        )

    # Now test valid artifact paired with reversed feature order in metadata
    real_model_path = "models/risk_model.joblib"
    bad_meta_path = tmp_path / "bad_meta.json"
    bad_meta = {
        "feature_contract_version": FEATURE_CONTRACT_VERSION,
        "feature_names": list(reversed(RISK_FEATURE_NAMES)),
    }
    bad_meta_path.write_text(json.dumps(bad_meta), encoding="utf-8")

    with pytest.raises(RiskModelContractError):
        MLRiskModel(model_path=real_model_path, metadata_path=str(bad_meta_path))


def test_versioned_model_artifact_matches_metadata_sha256():
    """The committed model artifact is byte-identical to the one its metadata records."""
    with open(DEFAULT_METADATA_PATH, "r", encoding="utf-8") as f:
        meta = json.load(f)
    assert meta.get("artifact_sha256"), "metadata must record artifact_sha256"
    assert compute_artifact_sha256(DEFAULT_MODEL_PATH) == meta["artifact_sha256"]
    model = MLRiskModel()
    assert model.model is not None


def test_ml_risk_model_rejects_tampered_artifact_before_unpickling(
    tmp_path, monkeypatch
):
    """A model file whose SHA-256 differs from metadata is refused before joblib.load."""
    tampered = tmp_path / "tampered.joblib"
    tampered.write_bytes(open(DEFAULT_MODEL_PATH, "rb").read() + b"\x00")
    with open(DEFAULT_METADATA_PATH, "r", encoding="utf-8") as f:
        meta = json.load(f)
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    def _must_not_load(*_args, **_kwargs):
        raise AssertionError("joblib.load must not run on an unverified artifact")

    monkeypatch.setattr("app.risk.risk_model.joblib.load", _must_not_load)
    with pytest.raises(RiskModelIntegrityError, match="SHA-256"):
        MLRiskModel(model_path=str(tampered), metadata_path=str(meta_path))


def test_risk_agent_baseline_mode_skips_ml_loading(tmp_path):
    """RiskAgent(use_ml=False) operates purely deterministically without loading ML model."""
    agent = RiskAgent(use_ml=False)
    assert agent.ml_model is None

    applicant = Applicant(
        applicant_id="APP_BASE_01",
        name="Baseline Test",
        age=36,
        employment_type="SALARIED",
        employment_years=6.0,
        monthly_income=110000.0,
        existing_emi=10000.0,
        loan_amount=500000.0,
        loan_tenure=60,
        credit_score=775,
        bank_balance=450000.0,
        monthly_expenses=30000.0,
        number_of_dependents=1,
    )
    res = agent.assess(applicant)
    assert res.model_version == "baseline_weighted_v1"
    assert res.risk_category == RiskLevel.LOW


@pytest.mark.parametrize(
    "bad_income",
    [float("nan"), float("inf"), -float("inf"), 10**400],
    ids=["nan", "positive-infinity", "negative-infinity", "oversized-integer"],
)
def test_untrusted_internal_income_is_rejected_before_inference(
    sample_applicant, bad_income
):
    payload = sample_applicant.model_dump() | {"monthly_income": bad_income}
    with pytest.raises(FeatureValidationError, match="monthly_income"):
        RISK_FEATURE_CONTRACT.extract(payload)


def test_large_finite_income_preserves_loan_to_income_ratio(sample_applicant):
    payload = sample_applicant.model_dump() | {
        "loan_amount": 1e308,
        "monthly_income": 1e308,
    }
    features = RISK_FEATURE_CONTRACT.extract(payload)
    assert features["loan_to_income_ratio"] == float(round(Decimal(1) / 12, 2))


def test_credit_risk_inference_error_surfaces_without_fabricated_result(
    sample_applicant, monkeypatch
):
    from app.risk.risk_model import RiskModelError

    model = MLRiskModel()

    def unavailable(_vector):
        raise ArithmeticError("Synthetic inference failure")

    monkeypatch.setattr(model.model, "predict_proba", unavailable)
    with pytest.raises(RiskModelError, match="inference failed") as failure:
        RiskAgent(ml_model=model).assess(sample_applicant)
    assert isinstance(failure.value.__cause__, ArithmeticError)


@pytest.mark.parametrize(
    ("credit", "dti", "lti", "balance", "expected", "tier"),
    [
        (700, 30, 2.6, 0, 40.0, RiskLevel.MEDIUM),
        (700, 30, 2.6, 30_000, 36.0, RiskLevel.MEDIUM),
        (700, 30, 2.6, 60_000, 33.0, RiskLevel.LOW),
        (760, 50, 1, 0, 35.0, RiskLevel.MEDIUM),
        (700, 50, 3, 30_000, 54.0, RiskLevel.MEDIUM),
        (700, 50, 3, None, 55.0, RiskLevel.BORDERLINE),
        (580, 50, 2, 30_000, 72.0, RiskLevel.HIGH),
        (580, 50, 2, 60_000, 69.0, RiskLevel.BORDERLINE),
    ],
)
def test_baseline_risk_categories_use_inclusive_upper_tier_cutoffs(
    credit, dti, lti, balance, expected, tier
):
    score, category, factors = RiskScorer().score_features(
        {
            "credit_score": credit,
            "dti_ratio": dti,
            "loan_to_income_ratio": lti,
            "bank_balance": balance,
            "existing_emi": 5_000,
            "estimated_new_emi": 5_000,
        }
    )
    assert score == expected
    assert category is tier
    assert factors["liquidity_risk"] == (
        50 if balance is None else {0: 80, 30_000: 40, 60_000: 10}[balance]
    )


def test_public_feature_order_and_dataset_artifact_consistency(tmp_path):
    import shutil
    from hashlib import sha256
    from pathlib import Path

    from app.risk.features import get_feature_names
    from scripts.validate_dataset import validate_model_artifact_consistency

    ordered = get_feature_names()
    assert ordered[0] == "age" and ordered[-1] == "is_salaried"
    ordered.reverse()
    assert get_feature_names() == RISK_FEATURE_NAMES
    dataset = tmp_path / "sample.csv"
    dataset.write_text("applicant_id\nSYN-TRAIN\nSYN-TEST\n")
    model = tmp_path / "risk.joblib"
    shutil.copyfile("models/risk_model.joblib", model)
    metadata = tmp_path / "metadata.json"
    original_metadata = json.loads(Path("models/risk_model_metadata.json").read_text())
    baseline = original_metadata | {
        "dataset_sha256": sha256(dataset.read_bytes()).hexdigest(),
        "train_applicant_ids": ["SYN-TRAIN"],
        "test_applicant_ids": ["SYN-TEST"],
    }
    metadata.write_text(json.dumps(baseline))

    def verify():
        return validate_model_artifact_consistency(
            str(dataset), str(model), str(metadata)
        )

    assert verify() == ([], [])
    metadata.write_text(json.dumps(baseline | {"test_applicant_ids": ["SYN-TRAIN"]}))
    errors, warnings = verify()
    assert not warnings and any("overlapping" in error for error in errors)
    dataset.write_text("applicant_id\nSYN-CHANGED\n")
    errors, warnings = verify()
    assert not warnings and any("dataset_sha256" in error for error in errors)
