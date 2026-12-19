"""What-if simulator: re-score a case with a different loan amount, tenure or income.

Runs the same deterministic engines the agents use, in-process and without any
LLM call: the eligibility evaluator (post-loan FOIR, proposed EMI, policy
rules) and the versioned ML risk model (falling back to the baseline scorer
when the model artifact is unavailable, as the risk agent would be configured
to). The baseline is recomputed with the same code on the unchanged profile,
so the deltas compare like with like.

Results are a simulation for the officer. They are never written to the case,
the audit trail or the workflow state.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from functools import lru_cache
from typing import Any, Dict, List, Mapping, Optional

from app.eligibility.evaluator import EligibilityEvaluator
from app.eligibility.policy import EligibilityPolicy
from app.schemas.applicant import Applicant
from app.utils.finance import amortized_emi
from app.utils.helpers import get_logger

logger = get_logger(__name__)

# Slider bounds, kept inside the Applicant schema and the eligibility policy.
MIN_TENURE_MONTHS = 6
MAX_TENURE_MONTHS = 360


@dataclass(frozen=True)
class Scenario:
    loan_amount: float
    loan_tenure: int
    monthly_income: float


@dataclass
class ScenarioResult:
    """Figures for one scenario."""

    loan_amount: float
    loan_tenure: int
    monthly_income: float
    emi: float
    post_loan_foir: Optional[float]
    foir_cap: float
    risk_score: float
    risk_category: str
    risk_method: str
    eligibility_status: str
    rules_failed: List[str] = field(default_factory=list)
    max_eligible_amount: Optional[float] = None

    @property
    def over_foir_cap(self) -> bool:
        return self.post_loan_foir is not None and self.post_loan_foir > self.foir_cap

    def as_dict(self) -> Dict[str, Any]:
        out = asdict(self)
        out["over_foir_cap"] = self.over_foir_cap
        return out


@dataclass
class WhatIfComparison:
    baseline: ScenarioResult
    scenario: ScenarioResult

    @property
    def emi_delta(self) -> float:
        return round(self.scenario.emi - self.baseline.emi, 2)

    @property
    def risk_delta(self) -> float:
        return round(self.scenario.risk_score - self.baseline.risk_score, 2)

    @property
    def foir_delta(self) -> Optional[float]:
        if self.scenario.post_loan_foir is None or self.baseline.post_loan_foir is None:
            return None
        return round(self.scenario.post_loan_foir - self.baseline.post_loan_foir, 2)

    @property
    def changed(self) -> bool:
        b, s = self.baseline, self.scenario
        return (b.loan_amount, b.loan_tenure, b.monthly_income) != (
            s.loan_amount,
            s.loan_tenure,
            s.monthly_income,
        )


@lru_cache(maxsize=1)
def _ml_model() -> Any:
    """Load the versioned risk model once per process (None if unavailable)."""
    from app.risk.risk_model import MLRiskModel

    try:
        return MLRiskModel()
    except Exception as exc:  # artifact missing or failed integrity check
        logger.warning("What-if: ML risk model unavailable (%s); using baseline.", exc)
        return None


@lru_cache(maxsize=1)
def _evaluator() -> EligibilityEvaluator:
    return EligibilityEvaluator(EligibilityPolicy.default_policy())


def base_applicant(record: Mapping[str, Any]) -> Applicant:
    """The declared applicant profile, validated by the same schema as intake."""
    return Applicant.model_validate(dict(record))


def default_scenario(record: Mapping[str, Any]) -> Scenario:
    app = base_applicant(record)
    return Scenario(
        loan_amount=float(app.loan_amount),
        loan_tenure=int(app.loan_tenure),
        monthly_income=float(app.monthly_income),
    )


def _score(applicant: Applicant) -> tuple[float, str, str]:
    model = _ml_model()
    if model is not None:
        score, category, _ = model.predict_risk(applicant)
        return float(score), category.value, "ML_RANDOM_FOREST"
    from app.risk.features import extract_features
    from app.risk.scoring import RiskScorer

    score, category, _ = RiskScorer().score_features(extract_features(applicant))
    return float(score), category.value, "BASELINE_WEIGHTED"


def evaluate_scenario(
    record: Mapping[str, Any], scenario: Optional[Scenario] = None
) -> ScenarioResult:
    """Score the declared profile with the scenario's loan amount, tenure and income."""
    base = base_applicant(record)
    sc = scenario or default_scenario(record)
    if sc.loan_amount <= 0:
        raise ValueError("Loan amount must be positive.")
    if not MIN_TENURE_MONTHS <= int(sc.loan_tenure) <= MAX_TENURE_MONTHS:
        raise ValueError(
            f"Tenure must be between {MIN_TENURE_MONTHS} and {MAX_TENURE_MONTHS} months."
        )
    if sc.monthly_income < 0:
        raise ValueError("Monthly income cannot be negative.")
    applicant = base.model_copy(
        update={
            "loan_amount": float(sc.loan_amount),
            "loan_tenure": int(sc.loan_tenure),
            "monthly_income": float(sc.monthly_income),
        }
    )
    evaluator = _evaluator()
    elig = evaluator.evaluate_applicant(applicant, profile_only=True)
    policy = evaluator.policy
    emi = (
        float(elig.proposed_emi)
        if elig.proposed_emi is not None
        else amortized_emi(
            applicant.loan_amount,
            policy.benchmark_annual_interest_rate,
            applicant.loan_tenure,
        )
    )
    score, category, method = _score(applicant)
    return ScenarioResult(
        loan_amount=float(applicant.loan_amount),
        loan_tenure=int(applicant.loan_tenure),
        monthly_income=float(applicant.monthly_income),
        emi=round(emi, 2),
        post_loan_foir=(
            round(float(elig.post_loan_dti_ratio), 2)
            if elig.post_loan_dti_ratio is not None
            else None
        ),
        foir_cap=float(policy.max_post_loan_dti_ratio),
        risk_score=round(score, 2),
        risk_category=category,
        risk_method=method,
        eligibility_status=(
            elig.status.value if hasattr(elig.status, "value") else str(elig.status)
        ),
        rules_failed=list(elig.rules_failed),
        max_eligible_amount=(
            float(elig.max_eligible_amount)
            if elig.max_eligible_amount is not None
            else None
        ),
    )


def compare(record: Mapping[str, Any], scenario: Scenario) -> WhatIfComparison:
    """Baseline (declared profile) next to the scenario, scored the same way."""
    return WhatIfComparison(
        baseline=evaluate_scenario(record), scenario=evaluate_scenario(record, scenario)
    )


__all__ = [
    "MAX_TENURE_MONTHS",
    "MIN_TENURE_MONTHS",
    "Scenario",
    "ScenarioResult",
    "WhatIfComparison",
    "base_applicant",
    "compare",
    "default_scenario",
    "evaluate_scenario",
]
