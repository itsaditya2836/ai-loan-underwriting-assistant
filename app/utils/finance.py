"""Pure amortization helpers shared by eligibility and the risk feature contract."""

from __future__ import annotations

import math


def amortized_emi(principal: float, annual_rate: float, tenure_months: int) -> float:
    """Monthly instalment for a fully amortizing loan, rounded to paise."""
    if principal <= 0 or tenure_months <= 0:
        return 0.0
    r = annual_rate / 12.0
    if r == 0:
        return round(principal / tenure_months, 2)
    log_factor = tenure_months * math.log1p(r)
    if r > 0:
        emi = principal * (r / -math.expm1(-log_factor))
    else:
        emi = principal * (r / math.expm1(log_factor)) * math.exp(log_factor)
    return round(emi, 2)


def principal_for_emi(emi: float, annual_rate: float, tenure_months: int) -> float:
    """Largest principal whose amortized EMI equals ``emi`` (inverse of the above)."""
    if emi <= 0 or tenure_months <= 0:
        return 0.0
    r = annual_rate / 12.0
    if r == 0:
        return emi * tenure_months
    factor = ((1.0 + r) ** tenure_months - 1.0) / (r * ((1.0 + r) ** tenure_months))
    return emi * factor


__all__ = ["amortized_emi", "principal_for_emi"]
