"""Live evaluation of APP9601: a slow run must read as running, not as a result.

Observed: Gemini returned 503s and 30 s timeouts, the run took about 90 s,
the browser's 30 s API read timeout fired ("backend API error"), and while
the workflow was still running the case page showed "Manual review, 0 %"
built from the projection's placeholder defaults.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from google.genai import errors

from app.auth.models import Role as UserRole
from app.llm import ProviderManager, gemini_provider
from app.risk.rules import RiskRulesEngine
from app.ui.api_client import UnderwritingApiClient
from app.ui.results_context import _context_from_workflow_state
from app.ui.viewmodels import Permissions, build_case_view
from config.settings import Settings

OFFICER = Permissions.for_role(UserRole.LOAN_OFFICER)
KEY = "synthetic-gemini-primary-credential"


def _thread(status: str, **summary):
    return {
        "thread": {
            "thread_id": "THR-1",
            "workflow_status": status,
            "human_review_status": "PENDING",
        },
        "state_summary": {"workflow_status": status, **summary},
    }


def _view(ctx):
    return build_case_view(
        application_id="APP9601",
        record={"name": "Synthetic Applicant"},
        ctx=ctx,
        case_summary={},
        perms=OFFICER,
        execution_status=(ctx or {}).get("execution_status"),
    )


# --- in-progress display ----------------------------------------------------


@pytest.mark.parametrize("status", ["evaluating", "intake_complete", "created"])
def test_running_workflow_is_not_shown_as_a_recommendation(status):
    ctx = _context_from_workflow_state(_thread(status))
    assert ctx["in_progress"] is True
    view = _view(ctx)
    assert view.in_progress and not view.evaluated
    assert view.ai_label == "Evaluating…"
    assert view.ai_confidence is None
    assert view.top_reasons == []
    assert dict(view.stages)["Evaluation"] == "current"
    assert dict(view.stages)["Human review"] == "todo"
    # No "Run underwriting" while one is already running.
    assert view.next_action.kind == "NONE"
    assert "running" in view.next_action.note.lower()


def test_finished_workflow_shows_its_recommendation():
    ctx = _context_from_workflow_state(
        _thread(
            "awaiting_human_review",
            recommendation="REJECT",
            confidence_pct=80.0,
        )
    )
    assert ctx["in_progress"] is False
    view = _view(ctx)
    assert view.ai_label == "Reject"
    assert view.ai_confidence == 80.0
    assert dict(view.stages)["Evaluation"] == "done"


def test_failed_workflow_is_not_treated_as_running():
    ctx = _context_from_workflow_state(_thread("failed"))
    assert ctx["in_progress"] is False
    assert _view(ctx).next_action.label == "Re-run evaluation"


# --- API read timeouts ---------------------------------------------------------


def _recording_client():
    seen = []

    def factory(*, base_url, timeout):
        seen.append(timeout.read)
        return httpx.Client(
            base_url=base_url,
            timeout=timeout,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"thread_id": "THR-1"})
            ),
        )

    client = UnderwritingApiClient(
        "http://127.0.0.1:8000",
        access_token="synthetic-token",
        read_timeout_seconds=30.0,
        workflow_read_timeout_seconds=300.0,
        client_factory=factory,
    )
    return client, seen


def test_workflow_start_waits_longer_than_ordinary_reads():
    client, seen = _recording_client()
    client.start_workflow("APP9601", thread_id="THR-1")
    client.get_thread_state("THR-1")
    client.reprocess_thread("THR-1")
    assert seen == [300.0, 30.0, 300.0]


def test_workflow_timeout_is_never_shorter_than_the_read_timeout():
    client = UnderwritingApiClient(
        "http://127.0.0.1:8000",
        read_timeout_seconds=60.0,
        workflow_read_timeout_seconds=10.0,
    )
    assert client.workflow_read_timeout_seconds == 60.0


# --- Gemini capacity cooldown --------------------------------------------------


@pytest.fixture
def sdk(monkeypatch):
    for name in ("GEMINI_API_KEY_2", "GEMINI_API_KEY_3", "GEMINI_CREDENTIAL_SLOT"):
        monkeypatch.delenv(name, raising=False)
    client = MagicMock()
    client.models.generate_content.return_value = SimpleNamespace(
        text="Synthetic answer", usage_metadata=None
    )
    monkeypatch.setattr(gemini_provider.genai, "Client", MagicMock(return_value=client))
    return client


def _manager(tmp_path, **kwargs):
    return ProviderManager(
        Settings(
            _env_file=None,
            default_llm_provider="gemini",
            gemini_enabled=True,
            gemini_api_key=KEY,
            groq_enabled=False,
            llm_fallback_enabled=False,
            llm_max_retries=0,
            **kwargs,
        ),
        budget_db_path=str(tmp_path / "budget.db"),
    )


def _models(client):
    return [c.kwargs["model"] for c in client.models.generate_content.call_args_list]


def test_overloaded_model_is_skipped_by_later_agents(tmp_path, sdk):
    ok = sdk.models.generate_content.return_value
    sdk.models.generate_content.side_effect = [
        errors.APIError(503, {"error": {"message": "Model overloaded"}}),
        ok,
        ok,
    ]
    manager = _manager(tmp_path)
    first = manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    second = manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    assert first.success and second.success
    assert second.model == "gemini-3.5-flash-lite"
    assert second.fallback_used and "cooling down" in second.fallback_reason
    # Without the cooldown the second agent would call the overloaded model again.
    assert _models(sdk) == [
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash-lite",
    ]
    assert manager.get_case_budget_summary("SYNTHETIC")["active_calls"] == 3


def test_timeout_cools_the_model_for_later_agents(tmp_path, sdk):
    ok = sdk.models.generate_content.return_value
    sdk.models.generate_content.side_effect = [TimeoutError("timed out"), ok]
    manager = _manager(tmp_path)
    first = manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    second = manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    assert not first.success and second.success
    assert _models(sdk) == ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]


def test_cooldown_can_be_disabled(tmp_path, sdk):
    ok = sdk.models.generate_content.return_value
    sdk.models.generate_content.side_effect = [
        errors.APIError(503, {"error": {"message": "Model overloaded"}}),
        ok,
        ok,
    ]
    manager = _manager(tmp_path, gemini_model_cooldown_seconds=0)
    manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    manager.generate_text("Synthetic prompt", application_id="SYNTHETIC")
    assert _models(sdk)[-1] == "gemini-3.1-flash-lite"


# --- DTI wording -----------------------------------------------------------


def test_risk_factor_names_the_post_loan_ratio():
    """The summary shows existing-EMI DTI (33.3 %); the risk factor is post-loan FOIR."""
    engine = RiskRulesEngine()
    factors, _ = engine.evaluate_factors({"dti_ratio": 94.74})
    assert any("post-loan" in f and "94.7%" in f for f in factors)
