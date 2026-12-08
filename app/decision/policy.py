"""Centralized Underwriting Decision Policy Configuration.

Defines configurable thresholds, precedence rules, and governance parameters
governing multi-agent decision synthesis.
"""

from typing import Dict, List, Set

from pydantic import BaseModel, Field

from app.schemas.anomaly import AnomalySeverity
from app.schemas.applicant import EligibilityStatus, RiskLevel
from app.schemas.decision import DecisionOutcome


class DecisionPolicy(BaseModel):
    """Centralized policy configuration for the Decision & Reasoning Agent."""

    policy_version: str = Field(
        default="decision_policy_v1",
        description="Version identifier of the decisioning policy",
    )
    permitted_approval_risk_tiers: List[RiskLevel] = Field(
        default_factory=lambda: [RiskLevel.LOW, RiskLevel.MEDIUM],
        description="Risk tiers permissible for automated APPROVE recommendation",
    )
    borderline_risk_action: DecisionOutcome = Field(
        default=DecisionOutcome.MANUAL_REVIEW,
        description="Action for applicants assessed in the BORDERLINE risk category",
    )
    high_risk_action: DecisionOutcome = Field(
        default=DecisionOutcome.REJECT,
        description="Action for applicants assessed in the HIGH risk category",
    )
    min_confidence_for_approval: float = Field(
        default=70.0,
        ge=0.0,
        le=100.0,
        description="Minimum evidence completeness confidence required for an APPROVE recommendation",
    )
    tolerated_anomaly_severities_for_approval: Set[AnomalySeverity] = Field(
        default_factory=lambda: {AnomalySeverity.NONE, AnomalySeverity.LOW},
        description="Anomaly severity levels that do not block an APPROVE recommendation",
    )
    blocking_anomaly_severities: Set[AnomalySeverity] = Field(
        default_factory=lambda: {AnomalySeverity.HIGH, AnomalySeverity.MEDIUM},
        description="Anomaly severities that mandate human underwriter MANUAL_REVIEW",
    )
    mandatory_eligibility_status_for_approval: EligibilityStatus = Field(
        default=EligibilityStatus.ELIGIBLE,
        description="Required Stage 4 status for an APPROVE recommendation",
    )
    decline_on_contradicted_documentary_ineligibility: bool = Field(
        default=True,
        description=(
            "If True, a HIGH identity or income anomaly together with documentary "
            "ineligibility yields a REJECT recommendation (human review still required)"
        ),
    )
    contradiction_anomaly_rule_prefixes: List[str] = Field(
        default_factory=lambda: ["ANOM-ID-", "ANOM-INC-"],
        description="Anomaly rule-id prefixes that contradict the declared identity or income",
    )
    enforce_complete_documents: bool = Field(
        default=True,
        description="If True, missing required documents block APPROVE and require MANUAL_REVIEW",
    )

    @classmethod
    def default_policy(cls) -> "DecisionPolicy":
        """Instantiate standard production underwriting decision policy."""
        return cls()


# Standard reason code constants
REASON_CODES: Dict[str, Dict[str, str]] = {
    "DEC-SYS-001": {
        "category": "SYSTEM",
        "severity": "BLOCKING",
        "description": "Pipeline execution failed or was aborted; manual verification required.",
    },
    "DEC-SYS-002": {
        "category": "SYSTEM",
        "severity": "WARNING",
        "description": "Pipeline completed with partial success; one or more analytical agents failed.",
    },
    "DEC-DOC-001": {
        "category": "DOCUMENT",
        "severity": "BLOCKING",
        "description": "Mandatory document evidence missing; complete verification cannot be performed.",
    },
    "DEC-DOC-002": {
        "category": "DOCUMENT",
        "severity": "INFO",
        "description": "All required application and supporting documents are present and verified.",
    },
    "DEC-ELIG-001": {
        "category": "ELIGIBILITY",
        "severity": "BLOCKING",
        "description": "Applicant is INELIGIBLE due to failure of mandatory underwriting policy rules.",
    },
    "DEC-ELIG-002": {
        "category": "ELIGIBILITY",
        "severity": "WARNING",
        "description": "Underwriting eligibility requires manual review under configured policy.",
    },
    "DEC-ELIG-003": {
        "category": "ELIGIBILITY",
        "severity": "INFO",
        "description": "All underwriting eligibility policy criteria are satisfied.",
    },
    "DEC-RISK-001": {
        "category": "RISK",
        "severity": "WARNING",
        "description": "Assessed credit risk is BORDERLINE; requires human credit underwriter review.",
    },
    "DEC-RISK-002": {
        "category": "RISK",
        "severity": "BLOCKING",
        "description": "Assessed credit risk profile is HIGH, exceeding acceptable lending tolerance.",
    },
    "DEC-RISK-003": {
        "category": "RISK",
        "severity": "INFO",
        "description": "Assessed repayment risk profile is within acceptable policy limits.",
    },
    "DEC-ANOM-001": {
        "category": "ANOMALY",
        "severity": "BLOCKING",
        "description": "High-severity cross-document identity or evidence inconsistency detected.",
    },
    "DEC-ANOM-002": {
        "category": "ANOMALY",
        "severity": "WARNING",
        "description": "Material cross-document discrepancy detected; human verification required.",
    },
    "DEC-ANOM-003": {
        "category": "ANOMALY",
        "severity": "INFO",
        "description": "No suspicious cross-document anomalies or discrepancies detected.",
    },
    "DEC-ANOM-004": {
        "category": "ANOMALY",
        "severity": "BLOCKING",
        "description": (
            "Documents contradict the declared identity or income and the application "
            "fails policy on its documented figures; decline recommended pending human review."
        ),
    },
    "DEC-APP-001": {
        "category": "SYNTHESIS",
        "severity": "INFO",
        "description": "Application satisfies all eligibility, risk, consistency, and documentation criteria for approval.",
    },
    "DEC-CON-001": {
        "category": "SYSTEM",
        "severity": "BLOCKING",
        "description": "Unresolved cross-agent output contradiction requires manual review.",
    },
    "DEC-FRAUD-001": {
        "category": "ANOMALY",
        "severity": "BLOCKING",
        "description": "Fraud and cross-document consistency verification failed or was unavailable.",
    },
    "DEC-RISK-004": {
        "category": "RISK",
        "severity": "BLOCKING",
        "description": "Credit risk assessment failed, was unavailable, or produced an invalid output.",
    },
    "DEC-ELIG-004": {
        "category": "ELIGIBILITY",
        "severity": "BLOCKING",
        "description": "Eligibility assessment failed or lacked valid policy-supported rules.",
    },
    "DEC-ELIG-005": {
        "category": "ELIGIBILITY",
        "severity": "BLOCKING",
        "description": (
            "Eligibility failed on inputs that are conflicting or lack documentary "
            "evidence; manual review replaces rejection until they are resolved."
        ),
    },
    "DEC-ELIG-006": {
        "category": "ELIGIBILITY",
        "severity": "BLOCKING",
        "description": (
            "Eligible on declared data but not on documentary data; approval blocked "
            "pending reconciliation."
        ),
    },
    "DEC-FIN-001": {
        "category": "AFFORDABILITY",
        "severity": "BLOCKING",
        "description": (
            "Severe affordability concern (negative disposable income or material "
            "documentary income divergence) blocks approval."
        ),
    },
}

# Eligibility rule -> applicant inputs the rule depends on (audit F-10).
ELIGIBILITY_RULE_INPUTS: Dict[str, tuple] = {
    "MIN_AGE": ("age", "dob"),
    "MAX_AGE": ("age", "dob"),
    "MIN_MONTHLY_INCOME": ("monthly_income",),
    "EMPLOYMENT_ELIGIBILITY": ("employment_type",),
    "LOAN_AMOUNT_LIMITS": ("loan_amount",),
    "LOAN_TENURE_LIMITS": ("loan_tenure",),
    "MIN_CREDIT_SCORE": ("credit_score",),
    "MAX_DTI_RATIO": ("monthly_income", "existing_emi"),
    "MAX_POST_LOAN_DTI": (
        "monthly_income",
        "existing_emi",
        "loan_amount",
        "loan_tenure",
    ),
    "REQUESTED_AMOUNT_WITHIN_CAPACITY": (
        "monthly_income",
        "existing_emi",
        "loan_amount",
        "loan_tenure",
    ),
}

# Rules whose failure cannot be cured by missing existing-EMI evidence: an
# absent bank statement can only reveal more obligations, never fewer.
OBLIGATION_MONOTONIC_RULES = frozenset(
    {"MAX_DTI_RATIO", "MAX_POST_LOAN_DTI", "REQUESTED_AMOUNT_WITHIN_CAPACITY"}
)

__all__ = [
    "DecisionPolicy",
    "ELIGIBILITY_RULE_INPUTS",
    "OBLIGATION_MONOTONIC_RULES",
    "REASON_CODES",
]
