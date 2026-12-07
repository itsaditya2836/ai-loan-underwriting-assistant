"""Agents package containing specialized underwriting agent interfaces."""

from app.agents.decision_agent import (
    DecisionAgent,
    DecisionReasoningAgent,
    UnderwritingDecisionAgent,
)
from app.agents.document_agent import DocumentIntakeAgent
from app.agents.eligibility_agent import EligibilityAgent
from app.agents.extraction_eval_agent import ExtractionEvaluationAgent
from app.agents.financial_agent import FinancialAnalysisAgent
from app.agents.fraud_agent import FraudAnomalyAgent, FraudInvestigationAgent
from app.agents.orchestrator import OrchestratorAgent
from app.agents.risk_agent import CreditRiskAgent, RiskAgent
from app.agents.verification_agent import VerificationAgent

__all__ = [
    "CreditRiskAgent",
    "DecisionAgent",
    "DecisionReasoningAgent",
    "DocumentIntakeAgent",
    "EligibilityAgent",
    "ExtractionEvaluationAgent",
    "FinancialAnalysisAgent",
    "FraudAnomalyAgent",
    "FraudInvestigationAgent",
    "OrchestratorAgent",
    "RiskAgent",
    "UnderwritingDecisionAgent",
    "VerificationAgent",
]
