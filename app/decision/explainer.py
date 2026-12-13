"""Explain a verdict ("Why this verdict"): the factors behind a case's risk score and verdict.

Pure functions over the normalized case context (``ctx``) the UI already
builds from a run or a workflow thread. Nothing here is estimated or mocked:

- Model drivers are the risk agent's per-applicant occlusion attributions
  (``risk.local_attributions``, audit F-19): how many points of the 0-100 risk
  score each input adds or removes against the training median.
- The documents bar is the risk agent's documentary rescoring
  (``risk.documentary_basis.score_delta``, F-20): how far the score moves when
  the model is fed the figures found in the documents instead of the form.
- Verdict drivers are the decision engine's own blocking factors, failed
  policy rules and blocking consistency conflicts, so the officer sees what
  actually decided the recommendation, not only what moved the score.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

# Plain-language names for the model's inputs (app/risk/feature_contract.py).
FEATURE_LABELS: Dict[str, str] = {
    "age": "Age",
    "employment_years": "Income stability (years employed)",
    "monthly_income": "Monthly income",
    "existing_emi": "Existing EMIs",
    "loan_amount": "Loan amount",
    "loan_tenure": "Loan tenure",
    "credit_score": "Credit score (self-declared)",
    "bank_balance": "Bank balance",
    "monthly_expenses": "Monthly expenses",
    "number_of_dependents": "Dependents",
    "estimated_new_emi": "EMI of this loan",
    "dti_ratio": "Debt-to-income (DTI)",
    "loan_to_income_ratio": "Loan-to-income",
    "net_disposable_income": "Disposable income",
    "is_salaried": "Salaried employment",
}

DOCUMENTS_FACTOR_ID = "documents_vs_form"
# Attributions smaller than this are model noise, not a reason.
MIN_POINTS = 0.05


@dataclass(frozen=True)
class Factor:
    """One bar of the explainer chart. ``points`` > 0 raises risk."""

    factor_id: str
    label: str
    points: float
    source: str  # "model" or "documents"
    detail: str = ""

    @property
    def direction(self) -> str:
        return "raises risk" if self.points > 0 else "lowers risk"


@dataclass
class VerdictExplanation:
    """Everything the "Why this verdict" panel and the PDF report show."""

    recommendation: str
    risk_score: Optional[float]
    risk_category: str
    method: str
    factors: List[Factor] = field(default_factory=list)
    verdict_drivers: List[str] = field(default_factory=list)
    supporting: List[str] = field(default_factory=list)
    note: str = ""

    @property
    def has_chart(self) -> bool:
        return bool(self.factors)

    def chart_rows(self) -> List[Dict[str, Any]]:
        """Rows for a diverging bar chart, largest effect first."""
        return [
            {
                "factor": f.label,
                "points": round(f.points, 2),
                "effect": f.direction,
                "source": "Documents" if f.source == "documents" else "Risk model",
                "detail": f.detail,
            }
            for f in self.factors
        ]


def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # drop NaN


def feature_label(name: str) -> str:
    return FEATURE_LABELS.get(name, name.replace("_", " ").capitalize())


def model_factors(risk: Mapping[str, Any]) -> List[Factor]:
    """Per-applicant model drivers from the recorded local attributions."""
    out: List[Factor] = []
    for name, value in (risk.get("local_attributions") or {}).items():
        points = _num(value)
        if points is None or abs(points) < MIN_POINTS:
            continue
        out.append(
            Factor(
                factor_id=str(name),
                label=feature_label(str(name)),
                points=points,
                source="model",
                detail=(
                    f"{points:+.1f} points against an applicant at the training "
                    "median for this input, all other inputs unchanged"
                ),
            )
        )
    return out


def documents_factor(risk: Mapping[str, Any]) -> Optional[Factor]:
    """The score change when the model uses the documents' figures."""
    doc = risk.get("documentary_basis") or {}
    subs = [
        k
        for k in (doc.get("substituted_fields") or {})
        if not str((doc.get("substituted_fields") or {}).get(k, "")).startswith(
            "unverified"
        )
    ]
    delta = _num(doc.get("score_delta"))
    if not subs or delta is None or abs(delta) < MIN_POINTS:
        return None
    fields = ", ".join(feature_label(s).lower() for s in sorted(subs))
    return Factor(
        factor_id=DOCUMENTS_FACTOR_ID,
        label="Document mismatches",
        points=delta,
        source="documents",
        detail=(
            f"Scoring the documents' {fields} instead of the form moves the "
            f"score {delta:+.1f} points (to {_num(doc.get('risk_score')) or 0:.1f}, "
            f"{doc.get('risk_category') or 'n/a'})"
        ),
    )


def _failed_rule_lines(ctx: Mapping[str, Any]) -> List[str]:
    elig = ctx.get("eligibility") or {}
    lines: List[str] = []
    for rule in elig.get("rule_results") or []:
        status = str(rule.get("status") or "").upper()
        if status in {"FAIL", "FAILED"} or rule.get("passed") is False:
            name = rule.get("rule_name") or rule.get("rule_id")
            actual = rule.get("actual_value")
            expected = rule.get("expected_value")
            lines.append(f"Policy rule failed: {name} ({actual}, needs {expected})")
    return lines


def _conflict_lines(ctx: Mapping[str, Any]) -> List[str]:
    lines: List[str] = []
    for c in ctx.get("consistency_conflicts") or []:
        if not isinstance(c, Mapping):
            continue
        if str(c.get("severity") or "").upper() != "BLOCKING":
            continue
        cid = str(c.get("conflict_id") or "")
        # The summary conflict restates the field-level ones below it.
        if cid == "CONFLICT-ELIG-DOC":
            continue
        desc = str(c.get("description") or "").strip()
        if desc:
            lines.append(desc)
    return lines


def explain_verdict(ctx: Optional[Mapping[str, Any]]) -> Optional[VerdictExplanation]:
    """Build the explanation for one evaluated case, or None before evaluation."""
    if not ctx:
        return None
    risk = ctx.get("risk") or {}
    factors = model_factors(risk)
    doc_factor = documents_factor(risk)
    if doc_factor is not None:
        factors.append(doc_factor)
    factors.sort(key=lambda f: abs(f.points), reverse=True)

    drivers: List[str] = []
    for item in list(ctx.get("blocking_factors") or []):
        text = str(item).strip()
        if text and text not in drivers:
            drivers.append(text)
    # Blocking factors already restate the field-level conflicts; list the
    # conflicts themselves only when the decision engine recorded none.
    extra = _failed_rule_lines(ctx) + ([] if drivers else _conflict_lines(ctx))
    for text in extra:
        if text not in drivers:
            drivers.append(text)
    supporting = [str(p) for p in (ctx.get("positive_factors") or []) if str(p)]

    method = str(risk.get("method") or "")
    note = ""
    if not factors:
        note = "No per-applicant attributions were recorded for this run" + (
            " (baseline scorer)." if method == "BASELINE_WEIGHTED" else "."
        )
    return VerdictExplanation(
        recommendation=str(ctx.get("recommendation") or "NOT_EVALUATED"),
        risk_score=_num(ctx.get("risk_score") or risk.get("risk_score")),
        risk_category=str(ctx.get("risk_category") or risk.get("risk_category") or ""),
        method=method,
        factors=factors,
        verdict_drivers=drivers,
        supporting=supporting,
        note=note,
    )


__all__ = [
    "DOCUMENTS_FACTOR_ID",
    "FEATURE_LABELS",
    "Factor",
    "VerdictExplanation",
    "documents_factor",
    "explain_verdict",
    "feature_label",
    "model_factors",
]
