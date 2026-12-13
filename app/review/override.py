"""Officer override of the AI verdict.

An override is a final human decision that goes against a final AI
recommendation: approving a case the AI recommended rejecting, or rejecting
one it recommended approving. A MANUAL_REVIEW recommendation hands the case to
a human by design, so deciding it is not an override.

The review ledger already stores the AI recommendation and the human decision
on every append-only event, so an override is derived from that pair rather
than stored as a separate flag that could disagree with it. What this module
adds is the stricter rule for writing one: an override needs a substantive
reason (``OVERRIDE_MIN_REASON_LENGTH`` characters), enforced on the server for
both the API and the local review paths.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

OVERRIDE_MIN_REASON_LENGTH = 20

_TERMINAL_AI = {"APPROVE", "REJECT"}
_ACTION_TO_DECISION = {"APPROVE": "APPROVE", "REJECT": "REJECT"}


class OverrideReasonError(ValueError):
    """Raised when an override is submitted without a substantive reason."""


# The LangGraph workflow records the advisory vocabulary
# (app/agents/decision_agent.AIUnderwritingRecommendation); the rules engine
# and legacy runs record DecisionOutcome. Both name the same two final calls.
_ALIASES = {
    "RECOMMEND_APPROVAL": "APPROVE",
    "RECOMMEND_REJECTION": "REJECT",
    "APPROVED": "APPROVE",
    "REJECTED": "REJECT",
}


def _norm(value: Any) -> str:
    raw = getattr(value, "value", value)
    text = str(raw or "").strip().upper()
    return _ALIASES.get(text, text)


def normalize_recommendation(value: Any) -> str:
    """APPROVE / REJECT / other, whichever vocabulary recorded the verdict."""
    return _norm(value)


def decision_for_action(action: Any) -> Optional[str]:
    """APPROVE/REJECT for a terminal review action, None otherwise."""
    return _ACTION_TO_DECISION.get(_norm(action))


def is_ai_override(ai_recommendation: Any, human_decision: Any) -> bool:
    """True when a final human decision reverses a final AI recommendation."""
    ai = _norm(ai_recommendation)
    human = _norm(human_decision)
    return ai in _TERMINAL_AI and human in _TERMINAL_AI and ai != human


def is_override_action(ai_recommendation: Any, action: Any) -> bool:
    return is_ai_override(ai_recommendation, decision_for_action(action))


def validate_override_reason(
    ai_recommendation: Any, action: Any, decision_reason: Optional[str]
) -> None:
    """Require a substantive reason when the action overrides the AI verdict."""
    if not is_override_action(ai_recommendation, action):
        return
    reason = " ".join(str(decision_reason or "").split())
    if len(reason) < OVERRIDE_MIN_REASON_LENGTH:
        raise OverrideReasonError(
            f"This decision overrides the AI recommendation "
            f"({_norm(ai_recommendation).title()}). Give a reason of at least "
            f"{OVERRIDE_MIN_REASON_LENGTH} characters for the audit trail."
        )


def annotate_review_event(event: Mapping[str, Any]) -> dict:
    """Copy of a review event with ``is_ai_override`` derived from the ledger."""
    out = dict(event)
    out["is_ai_override"] = is_ai_override(
        event.get("original_ai_recommendation"), event.get("human_decision")
    )
    return out


__all__ = [
    "OVERRIDE_MIN_REASON_LENGTH",
    "OverrideReasonError",
    "annotate_review_event",
    "decision_for_action",
    "normalize_recommendation",
    "is_ai_override",
    "is_override_action",
    "validate_override_reason",
]
