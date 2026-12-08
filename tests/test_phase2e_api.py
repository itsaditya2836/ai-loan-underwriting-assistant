"""Phase 2E-B2 FastAPI integration tests: workflow lifecycle, RBAC, ownership,
unified review coordination, Maker-Checker security, concurrency, and masking.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api import routes as _routes_pkg  # noqa: F401
from app.api.dependencies import (
    get_auth_service,
    get_workflow_service,
    reset_auth_service,
    reset_workflow_service,
)
from app.api.main import create_app
from app.api.routes import documents as documents_route
from app.auth.models import Role, User, UserCreate
from app.database.audit import get_audit_run_by_id
from app.database.engine import reset_engine
from app.database.reviews import get_review_history_for_run
from app.llm import GeminiProvider, ProviderManager
from app.orchestration.legacy_projection import project_case_state_to_audit_run
from app.orchestration.service import UnderwritingWorkflowService
from app.schemas.applicant import Applicant
from config.settings import Settings, get_settings
from tests.dossier_fixtures import copy_dossier_with_reference, enroll_fixture_dossiers

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolate_b2_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DB, checkpoints, uploaded docs, and singletons per test."""
    db_file = (tmp_path / "api_b2.db").resolve()
    cp_file = (tmp_path / "api_b2_cp.db").resolve()
    docs_dir = (tmp_path / "docs").resolve()
    docs_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(cp_file))
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(docs_dir))
    monkeypatch.setattr(documents_route, "DOCUMENTS_BASE_DIR", str(docs_dir))

    get_settings.cache_clear()
    reset_engine()
    reset_auth_service()
    reset_workflow_service()
    yield tmp_path
    reset_workflow_service()
    reset_auth_service()
    reset_engine()
    get_settings.cache_clear()


def _schema_payload_for(schema_obj: Any, *, sensitive: bool = False) -> Dict[str, Any]:
    name = getattr(schema_obj, "__name__", "") or str(schema_obj)
    leak = (
        " SSN 123-45-6789 email applicant.secret@example.com "
        "phone +1-555-867-5309 Bearer sk-secret-jwt-leak-999999 "
        "AIzaTestSecretApiKey9999999 xai-TestSecretApiKey9999999"
        if sensitive
        else ""
    )
    if "LLMExtractionReviewSchema" in name:
        return {
            "overall_assessment": f"Extraction check completed.{leak}",
            "field_notes": [],
        }
    if "LLMVerificationReviewSchema" in name:
        return {
            "reviewer_summary": f"Verification consistency summary.{leak}",
            "discrepancy_interpretations": [],
        }
    if "LLMFinancialReviewSchema" in name:
        return {
            "overall_commentary": f"Financial ratios evaluated.{leak}",
            "observations": [],
        }
    if "LLMFraudInvestigationSchema" in name:
        return {
            "investigation_summary": f"Fraud screening summary.{leak}",
            "interpretations": [],
        }
    if "LLMCreditRiskReviewSchema" in name:
        return {
            "underwriter_explanation": f"Credit risk interpretation.{leak}",
            "verification_recommendations": ["Verify primary income credit"],
            "uncertainty_summary": None,
            "referenced_evidence_ids": [],
        }
    if "LLMDecisionSynthesisSchema" in name:
        return {
            "executive_summary": f"Decision synthesis for human reviewer.{leak}",
            "cross_agent_conflicts": [],
            "underwriter_questions": ["Verify income statement"],
            "referenced_evidence_ids": [],
        }
    return {"status": "ok", "score": 0.95}


def _make_mock_gemini_client(*, sensitive: bool = False) -> MagicMock:
    fake_client = MagicMock()
    captured_prompts: List[str] = []

    def _generate_content(*, model: str, contents: Any, config: Any = None):
        if contents is not None:
            captured_prompts.append(str(contents))
        schema_obj = getattr(config, "response_schema", None)
        payload = json.dumps(_schema_payload_for(schema_obj, sensitive=sensitive))
        return SimpleNamespace(
            text=payload,
            usage_metadata=SimpleNamespace(
                prompt_token_count=40,
                candidates_token_count=20,
                total_token_count=60,
            ),
        )

    fake_client.models.generate_content.side_effect = _generate_content
    fake_client._captured_prompts = captured_prompts
    return fake_client


def _build_test_workflow_service(
    tmp_path: Path,
    *,
    gemini_client: Optional[MagicMock] = None,
    sensitive: bool = False,
    interrupt_on_review: bool = True,
) -> UnderwritingWorkflowService:
    db_file = (tmp_path / "api_b2.db").resolve()
    cp_file = (tmp_path / "api_b2_cp.db").resolve()
    settings = Settings(
        _env_file=None,
        app_env="development",
        database_url=f"sqlite:///{db_file}",
        langgraph_checkpoint_db_path=str(cp_file),
        default_llm_provider="gemini",
        gemini_enabled=True,
        gemini_api_key="AIzaTestSecretApiKey9999999",
        gemini_model="gemini-3.1-flash-lite",
        groq_enabled=False,
        llm_fallback_enabled=False,
        llm_max_retries=0,
        llm_max_calls_per_case=25,
        llm_max_estimated_cost_per_case=0.10,
        llm_budget_fail_closed=True,
        workflow_interrupt_on_review=interrupt_on_review,
    )
    pm = ProviderManager(
        settings=settings,
        adapter_factories={
            "gemini": lambda _p, m, t: GeminiProvider(
                api_key=settings.gemini_api_key or "AIzaTest",
                model_name=m,
                timeout_seconds=t,
                client=gemini_client or _make_mock_gemini_client(sensitive=sensitive),
            )
        },
        budget_db_path=str(db_file),
    )
    return UnderwritingWorkflowService(
        settings=settings,
        provider_manager=pm,
        enable_llm=True,
        checkpoint_db_path=str(cp_file),
        state_db_path=str(db_file),
    )


def _setup_users_and_tokens(client: TestClient) -> Dict[str, Any]:
    """Create distinct users for Admin, LO1, LO2, UW1, UW2, SUP1 and return headers."""
    auth = get_auth_service()
    auth.init_tables()
    auth.seed_default_admin()
    settings = get_settings()

    def _login(username: str, password: str) -> str:
        resp = client.post(
            "/api/v1/auth/login", json={"username": username, "password": password}
        )
        assert resp.status_code == 200, resp.text
        return resp.json()["access_token"]

    admin_token = _login("admin", settings.default_admin_password)
    specs = [
        ("lo1", "Lo1Pass!1234", Role.LOAN_OFFICER),
        ("lo2", "Lo2Pass!1234", Role.LOAN_OFFICER),
        ("uw1", "Uw1Pass!1234", Role.UNDERWRITER),
        ("uw2", "Uw2Pass!1234", Role.UNDERWRITER),
        ("sup1", "Sup1Pass!1234", Role.SUPERVISOR),
    ]
    users_by_name: Dict[str, User] = {}
    tokens: Dict[str, str] = {"admin": admin_token}
    for uname, pw, role in specs:
        created = auth.create_user(
            UserCreate(
                username=uname,
                password=pw,
                full_name=f"Test {uname.upper()}",
                email=f"{uname}@example.com",
                role=role,
            )
        )
        users_by_name[uname] = auth.get_user_by_id(created.user_id)  # type: ignore[assignment]
        tokens[uname] = _login(uname, pw)

    headers = {k: {"Authorization": f"Bearer {tok}"} for k, tok in tokens.items()}
    return {"headers": headers, "users": users_by_name}


def _create_applicant_via_api(
    client: TestClient,
    headers: Dict[str, str],
    *,
    applicant_id: str,
    name: str = "Kavya Nair",
) -> None:
    payload = Applicant(
        applicant_id=applicant_id,
        name=name,
        age=31,
        employment_type="Salaried",
        employment_years=5.0,
        monthly_income=115000.0,
        existing_emi=10000.0,
        loan_amount=450000.0,
        loan_tenure=36,
        credit_score=775,
        bank_balance=320000.0,
        monthly_expenses=22000.0,
        number_of_dependents=1,
    ).model_dump()
    resp = client.post("/api/v1/applicants", json=payload, headers=headers)
    assert resp.status_code == 201, resp.text


# ---------------------------------------------------------------------------
# 1. Dependency Lifecycle & No Import-Time Side Effects
# ---------------------------------------------------------------------------


def test_fastapi_import_has_no_db_side_effects_and_reuses_singleton(tmp_path: Path):
    """Importing app.api.main does not initialize workflow singleton; lifespan reuses and shuts down cleanly."""
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import app.api.main; "
                "import app.orchestration.service as s; "
                "assert s._WORKFLOW_SERVICE_INSTANCE is None; "
                "print('NO_IMPORT_INIT')"
            ),
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "NO_IMPORT_INIT" in probe.stdout

    # Lifespan startup initializes shared service once and shutdown cleans up
    app = create_app()
    seen_service_ids: List[int] = []
    seen_pm_ids: List[int] = []

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        _create_applicant_via_api(
            client, ctx["headers"]["lo1"], applicant_id="APP-LIFE-1"
        )
        svc1 = get_workflow_service()
        seen_service_ids.append(id(svc1))
        seen_pm_ids.append(id(svc1.shared_provider_manager))

        # Subsequent lookup reuses identical service & ProviderManager instances
        svc2 = get_workflow_service()
        seen_service_ids.append(id(svc2))
        seen_pm_ids.append(id(svc2.shared_provider_manager))
        assert len(set(seen_service_ids)) == 1
        assert len(set(seen_pm_ids)) == 1

    # Lifespan shutdown cleanly reset process singleton
    import app.orchestration.service as svc_mod

    assert svc_mod._WORKFLOW_SERVICE_INSTANCE is None


# ---------------------------------------------------------------------------
# 2. Authentication, RBAC Matrix, Ownership Isolation & Request Spoof Blocking
# ---------------------------------------------------------------------------


def test_provider_integration_status_respects_rbac_and_reports_config_only(
    tmp_path, monkeypatch
):
    groq_key = "gsk_SyntheticApiStatusCredential"
    config = Settings(
        _env_file=None,
        groq_enabled=True,
        groq_api_key=groq_key,
        gemini_enabled=False,
    )
    monkeypatch.setattr("app.integrations.llm_provider.get_settings", lambda: config)
    app = create_app()
    svc = _build_test_workflow_service(tmp_path)
    app.dependency_overrides[get_workflow_service] = lambda: svc
    endpoint = "/api/v1/integrations/status"
    with TestClient(app) as client:
        headers = _setup_users_and_tokens(client)["headers"]
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint, headers=headers["lo1"]).status_code == 403
        response = client.get(endpoint, headers=headers["admin"])
        assert response.status_code == 200
        assert groq_key not in response.text
        statuses = {row["service_name"]: row for row in response.json()}
        assert "llm_grok" not in statuses
        assert statuses["llm_gemini"]["status"] == "DISABLED"
        groq = statuses["llm_groq"]
        assert groq["status"] == "CONFIGURED"
        assert groq["metadata"]["model"] == "openai/gpt-oss-20b"
        assert groq["metadata"]["connectivity_verified"] is False


def test_integration_status_exposes_mixed_profile_without_credentials(
    tmp_path, monkeypatch
):
    credentials = {
        "groq_api_key": "gsk_SyntheticMixedApiStatusCredential",
        "gemini_api_key": "SyntheticGeminiMixedApiStatusCredential",
    }
    config = Settings(
        _env_file=None,
        llm_provider_profile="mixed",
        gemini_enabled=True,
        groq_enabled=True,
        **credentials,
    )
    monkeypatch.setattr("app.integrations.llm_provider.get_settings", lambda: config)
    application = create_app()
    svc = _build_test_workflow_service(tmp_path)
    application.dependency_overrides[get_workflow_service] = lambda: svc
    with TestClient(application) as client:
        headers = _setup_users_and_tokens(client)["headers"]
        path = "/api/v1/integrations/status"
        assert client.get(path, headers=headers["lo1"]).status_code == 403
        response = client.get(path, headers=headers["admin"])
        assert response.status_code == 200
        assert all(key not in response.text for key in credentials.values())
        (reasoning,) = (
            row for row in response.json() if row["service_name"] == "llm_reasoning"
        )
        metadata = reasoning["metadata"]
        assert metadata["provider_profile"] == "mixed" and metadata["profile_ready"]
        assert metadata["specialist_routes"]["credit_risk"] == {
            "provider": "gemini",
            "model": "gemini-3.1-flash-lite",
            "readiness": "CONFIGURED",
        }
        assert (
            metadata["specialist_routes"]["underwriting_decision"]["provider"] == "groq"
        )
        assert all(
            not provider["connectivity_verified"]
            for provider in metadata["providers"].values()
        )


def test_workflow_auth_rbac_ownership_and_client_spoof_rejection(tmp_path: Path):
    """Enforces 401 unauthenticated, 403 RBAC/ownership, and 422 extra='forbid' spoof guards."""
    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-OWN-B2", name="Nikhil Rao"
        )
        _create_applicant_via_api(
            client, hdrs["lo2"], applicant_id="APP-OTH-B2", name="Riya Sen"
        )

        # Unauthenticated calls rejected cleanly
        assert (
            client.post("/api/v1/workflows/applications/APP-OWN-B2/start").status_code
            == 401
        )
        assert client.get("/api/v1/workflows/threads").status_code == 401
        assert client.get("/api/v1/workflows/threads/thr-none").status_code == 401
        assert (
            client.get("/api/v1/workflows/threads/thr-none/history").status_code == 401
        )
        assert (
            client.get("/api/v1/workflows/applications/APP-OWN-B2/budget").status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-none/resume",
                json={"action": "APPROVE", "decision_reason": "Unauth attempt"},
            ).status_code
            == 401
        )
        assert (
            client.post("/api/v1/workflows/threads/thr-none/recover").status_code == 401
        )

        # Client-supplied initiator/reviewer identity fields rejected with 422
        assert (
            client.post(
                "/api/v1/workflows/applications/APP-OWN-B2/start",
                headers=hdrs["lo1"],
                json={"initiated_by_user_id": "admin"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-any/resume",
                headers=hdrs["uw1"],
                json={
                    "action": "APPROVE",
                    "decision_reason": "Valid reason text",
                    "reviewer_role": "SUPERVISOR",
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-any/resume",
                headers=hdrs["uw1"],
                json={
                    "action": "APPROVE",
                    "decision_reason": "Valid reason text",
                    "reviewer_id": "spoofed_sup",
                },
            ).status_code
            == 422
        )

        # Role permissions: Underwriter & Supervisor cannot start; LO2 cannot start LO1's app
        assert (
            client.post(
                "/api/v1/workflows/applications/APP-OWN-B2/start",
                headers=hdrs["uw1"],
                json={"thread_id": "thr-uw-nope"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/workflows/applications/APP-OWN-B2/start",
                headers=hdrs["sup1"],
                json={"thread_id": "thr-sup-nope"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/workflows/applications/APP-OWN-B2/start",
                headers=hdrs["lo2"],
                json={"thread_id": "thr-lo2-nope"},
            ).status_code
            == 403
        )

        # Path traversal IDs rejected 400
        assert client.get(
            "/api/v1/workflows/threads/..%2F..%2Fetc",
            headers=hdrs["admin"],
        ).status_code in {400, 404}

        # LO1 starts APP-OWN-B2 cleanly; ADMIN starts another app without LO1 ownership
        start1 = client.post(
            "/api/v1/workflows/applications/APP-OWN-B2/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-lo1-b2"},
        )
        assert start1.status_code == 201, start1.text
        body1 = start1.json()
        assert body1["thread_id"] == "thr-lo1-b2"
        assert body1["interrupted"] is True
        assert body1["initiated_by_username"] == "lo1"
        assert body1["initiated_by_role"] == Role.LOAN_OFFICER.value

        start2 = client.post(
            "/api/v1/workflows/applications/APP-OTH-B2/start",
            headers=hdrs["admin"],
            json={"thread_id": "thr-admin-b2"},
        )
        assert start2.status_code == 201, start2.text

        # LO1 cannot access LO2's application/thread or ADMIN's thread
        assert (
            client.get(
                "/api/v1/workflows/threads/thr-admin-b2", headers=hdrs["lo1"]
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/workflows/threads/thr-admin-b2/history", headers=hdrs["lo1"]
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/workflows/applications/APP-OTH-B2/budget", headers=hdrs["lo1"]
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-admin-b2/recover", headers=hdrs["lo1"]
            ).status_code
            == 403
        )
        # LO2 cannot access LO1's thread even for reading state/history/budget
        assert (
            client.get(
                "/api/v1/workflows/threads/thr-lo1-b2", headers=hdrs["lo2"]
            ).status_code
            == 403
        )

        # Listing threads scopes LO1 strictly to own threads, while UW1/SUP1 see all
        list_lo1 = client.get("/api/v1/workflows/threads", headers=hdrs["lo1"])
        assert list_lo1.status_code == 200
        assert [t["thread_id"] for t in list_lo1.json()["threads"]] == ["thr-lo1-b2"]

        list_uw1 = client.get("/api/v1/workflows/threads", headers=hdrs["uw1"])
        assert list_uw1.status_code == 200
        assert {t["thread_id"] for t in list_uw1.json()["threads"]} == {
            "thr-lo1-b2",
            "thr-admin-b2",
        }
        assert (
            client.get(
                "/api/v1/workflows/threads?limit=9999", headers=hdrs["uw1"]
            ).status_code
            == 422
        )

        # LOAN_OFFICER cannot resume human review
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-lo1-b2/resume",
                headers=hdrs["lo1"],
                json={
                    "action": "APPROVE",
                    "decision_reason": "Loan officer cannot review",
                },
            ).status_code
            == 403
        )


# ---------------------------------------------------------------------------
# 3. Operations, Recovery, Privacy Masking & No Raw Prompts / Keys / Checkpoints
# ---------------------------------------------------------------------------


def test_workflow_operations_masking_budget_history_and_recovery(tmp_path: Path):
    """Verifies state, history, budget, recovery rules, 404/409 semantics, and strict masking."""
    gemini_mock = _make_mock_gemini_client(sensitive=True)
    svc = _build_test_workflow_service(
        tmp_path, gemini_client=gemini_mock, sensitive=True
    )
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-PRIV-B2", name="Meera Verma"
        )

        # Duplicate start check & safe execution
        start_resp = client.post(
            "/api/v1/workflows/applications/APP-PRIV-B2/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-priv-b2"},
        )
        assert start_resp.status_code == 201, start_resp.text
        assert (
            client.post(
                "/api/v1/workflows/applications/APP-PRIV-B2/start",
                headers=hdrs["lo1"],
                json={"thread_id": "thr-priv-b2"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/v1/workflows/applications/APP-PRIV-B2/start",
                headers=hdrs["lo1"],
                json={"thread_id": "thr-priv-b2-dup"},
            ).status_code
            == 409
        )

        state_resp = client.get(
            "/api/v1/workflows/threads/thr-priv-b2", headers=hdrs["lo1"]
        )
        assert state_resp.status_code == 200, state_resp.text
        state_json = state_resp.json()
        assert state_json["thread"]["workflow_status"] == "awaiting_human_review"
        assert state_json["human_review_required"] is True
        assert state_json["final_loan_execution_authorized"] is False
        assert state_json["state_summary"]["applicant_name_masked"] == "M**** V****"

        hist_resp = client.get(
            "/api/v1/workflows/threads/thr-priv-b2/history", headers=hdrs["uw1"]
        )
        assert hist_resp.status_code == 200, hist_resp.text
        hist_data = hist_resp.json()
        assert len(hist_data["execution_events"]) >= 4
        assert len(hist_data["timeline_events"]) >= 4

        budget_resp = client.get(
            "/api/v1/workflows/applications/APP-PRIV-B2/budget", headers=hdrs["lo1"]
        )
        assert budget_resp.status_code == 200, budget_resp.text
        budget_data = budget_resp.json()
        assert budget_data["active_calls"] >= 4
        assert budget_data["total_tokens"] > 0
        assert budget_data["committed_total_usd"] > 0.0
        assert budget_data["budget_status"] == "WITHIN_BUDGET"

        # Verify LLM prompts were actually sent internally, yet ZERO prompt text, keys, PII,
        # raw applicant numbers, or checkpoint internals appear in any response!
        assert gemini_mock._captured_prompts
        prompt_snippet = gemini_mock._captured_prompts[0][:40]
        assert len(prompt_snippet) >= 10
        combined_text = json.dumps(
            {
                "start": start_resp.json(),
                "state": state_json,
                "history": hist_data,
                "budget": budget_data,
            }
        )
        for forbidden in (
            "123-45-6789",
            "applicant.secret@example.com",
            "555-867-5309",
            "sk-secret-jwt-leak-999999",
            "AIzaTestSecretApiKey9999999",
            "xai-TestSecretApiKey9999999",
            prompt_snippet,
            "Meera Verma",
            "checkpoint_db_path",
            "channel_values",
            "115000",
            "320000",
        ):
            assert forbidden not in combined_text

        # Recovery of awaiting_human_review succeeds cleanly without losing checkpoint; unknown thread -> 404
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-does-not-exist/recover",
                headers=hdrs["sup1"],
            ).status_code
            == 404
        )
        rec_resp = client.post(
            "/api/v1/workflows/threads/thr-priv-b2/recover", headers=hdrs["lo1"]
        )
        assert rec_resp.status_code == 200, rec_resp.text
        assert rec_resp.json()["interrupted"] is True
        assert rec_resp.json()["status"] == "awaiting_human_review"

        # Unconfirmed APPROVE is rejected 422; confirmed APPROVE completes cleanly
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-priv-b2/resume",
                headers=hdrs["uw1"],
                json={
                    "action": "APPROVE",
                    "decision_reason": "Unconfirmed approval attempt must fail validation.",
                    "confirmed": False,
                },
            ).status_code
            == 422
        )
        res_resp = client.post(
            "/api/v1/workflows/threads/thr-priv-b2/resume",
            headers=hdrs["uw1"],
            json={
                "action": "APPROVE",
                "decision_reason": (
                    "Verified SSN 123-45-6789 and email applicant.secret@example.com directly."
                ),
                "confirmed": True,
            },
        )
        assert res_resp.status_code == 200, res_resp.text
        res_body = res_resp.json()
        assert res_body["status"] == "human_reviewed"
        assert res_body["legacy_projection_synced"] is True
        assert res_body["final_loan_execution_authorized"] is False
        assert "123-45-6789" not in json.dumps(res_body)
        assert "applicant.secret@example.com" not in json.dumps(res_body)

        # Already finalized and synchronized thread cannot be recovered again -> 409 Conflict
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-priv-b2/recover", headers=hdrs["sup1"]
            ).status_code
            == 409
        )


# ---------------------------------------------------------------------------
# 4. Unified Review Coordination, Legacy Preservation, Projection Recovery & Race Safety
# ---------------------------------------------------------------------------


def test_unified_reviews_submit_coordinates_langgraph_and_preserves_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """POST /reviews/submit coordinates LangGraph workflows, enforces Maker-Checker/409, and keeps legacy runs."""
    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-UNI-LG", name="Arjun Bhat"
        )
        _create_applicant_via_api(
            client, hdrs["lo2"], applicant_id="APP-UNI-LEG", name="Diya Nair"
        )

        # A) Historical pre-LangGraph audit row review compatibility remains intact
        from app.database.audit import save_underwriting_run
        from app.schemas.decision import DecisionOutcome, DecisionReasoningResult
        from app.schemas.underwriting import (
            OrchestrationStatus,
            UnderwritingAnalysisResult,
        )

        leg_run_id = save_underwriting_run(
            UnderwritingAnalysisResult(
                application_id="APP-UNI-LEG",
                applicant_id="APP-UNI-LEG",
                orchestration_status=OrchestrationStatus.SUCCESS,
            ),
            DecisionReasoningResult(
                application_id="APP-UNI-LEG",
                applicant_id="APP-UNI-LEG",
                recommendation=DecisionOutcome.MANUAL_REVIEW,
                confidence=74.0,
                human_review_required=True,
                requires_manual_review=True,
                summary="Historical legacy deterministic audit run.",
                document_verification_status="CONSISTENT",
            ),
            initiated_by_user_id=ctx["users"]["lo2"].user_id,
            initiated_by_username=ctx["users"]["lo2"].username,
            initiated_by_role=ctx["users"]["lo2"].role.value,
        )

        leg_rev = client.post(
            "/api/v1/reviews/submit",
            headers=hdrs["uw1"],
            json={
                "source_run_id": leg_run_id,
                "application_id": "APP-UNI-LEG",
                "action": "START_REVIEW",
                "decision_reason": "Starting legacy deterministic review flow.",
            },
        )
        assert leg_rev.status_code == 200, leg_rev.text
        assert leg_rev.json()["saved"] is True
        assert leg_rev.json().get("source_mode") is None
        assert leg_rev.json()["event"]["new_review_status"] == "IN_REVIEW"

        history_url = f"/api/v1/reviews/history/{leg_run_id}"
        for role in ("uw1", "sup1", "admin"):
            history = client.get(history_url, headers=hdrs[role])
            assert history.status_code == 200
            assert [entry["review_id"] for entry in history.json()] == [
                leg_rev.json()["event"]["review_id"]
            ]
        assert client.get(history_url, headers=hdrs["lo2"]).status_code == 403
        missing_history = client.get(
            "/api/v1/reviews/history/absent", headers=hdrs["uw1"]
        )
        assert missing_history.status_code == 200 and missing_history.json() == []
        assert len(get_review_history_for_run(leg_run_id)) == 1

        # B) LangGraph workflow run routed through unified POST /api/v1/reviews/submit
        lg_start = client.post(
            "/api/v1/workflows/applications/APP-UNI-LG/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-uni-lg"},
        )
        assert lg_start.status_code == 201, lg_start.text
        lg_run_id = lg_start.json()["run_id"]

        # Maker-Checker: LO1/submitter cannot review (EVEN IF role had permission); UW1 cannot approve with is_correction=True
        assert (
            client.post(
                "/api/v1/reviews/submit",
                headers=hdrs["lo1"],
                json={
                    "source_run_id": lg_run_id,
                    "application_id": "APP-UNI-LG",
                    "action": "APPROVE",
                    "decision_reason": "Self approval must fail.",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/reviews/submit",
                headers=hdrs["uw1"],
                json={
                    "source_run_id": lg_run_id,
                    "application_id": "APP-UNI-LG",
                    "action": "APPROVE",
                    "is_correction": True,
                    "decision_reason": "Underwriter correction forbidden.",
                },
            ).status_code
            == 403
        )
        # Stale expected_previous_status returns 409 and records ZERO events
        assert (
            client.post(
                "/api/v1/reviews/submit",
                headers=hdrs["uw1"],
                json={
                    "source_run_id": lg_run_id,
                    "application_id": "APP-UNI-LG",
                    "action": "APPROVE",
                    "expected_previous_status": "IN_REVIEW",
                    "decision_reason": "Stale status conflict check.",
                    "confirmed": True,
                },
            ).status_code
            == 409
        )
        assert get_review_history_for_run(lg_run_id, db_path=svc.state_db_path) == []

        # Simulate transient legacy projection failure on unified submit:
        # Workflow resumes and records event in workflow state, exposing recoverable sync status!
        with monkeypatch.context() as mp:
            mp.setattr(
                "app.orchestration.service.persist_legacy_audit_projection",
                MagicMock(side_effect=RuntimeError("Transient DB lock")),
            )
            uni_res = client.post(
                "/api/v1/reviews/submit",
                headers=hdrs["sup1"],
                json={
                    "source_run_id": lg_run_id,
                    "application_id": "APP-UNI-LG",
                    "action": "APPROVE",
                    "expected_previous_status": "PENDING",
                    "decision_reason": "Supervisor approved after verifying bank statement.",
                    "confirmed": True,
                },
            )
        assert uni_res.status_code == 200, uni_res.text
        uni_body = uni_res.json()
        assert uni_body["saved"] is True
        assert uni_body["source_mode"] == "langgraph"
        assert uni_body["workflow_status"] == "human_reviewed"
        assert uni_body["legacy_projection_synced"] is False
        assert uni_body["legacy_sync_recoverable"] is True
        assert uni_body["legacy_sync_status"] == "PENDING_RETRY"
        assert uni_body["event"]["reviewer_username"] == "sup1"
        assert get_audit_run_by_id(lg_run_id, db_path=svc.state_db_path) is None

        # Duplicate / repeat submit on completed LangGraph run returns 409 (never creates second history!)
        assert (
            client.post(
                "/api/v1/reviews/submit",
                headers=hdrs["sup1"],
                json={
                    "source_run_id": lg_run_id,
                    "application_id": "APP-UNI-LG",
                    "action": "APPROVE",
                    "decision_reason": "Duplicate submission must conflict.",
                    "confirmed": True,
                },
            ).status_code
            == 409
        )

        # Recover retries ONLY the unsynced legacy projection safely without duplicating reviews!
        rec_sync = client.post(
            "/api/v1/workflows/threads/thr-uni-lg/recover", headers=hdrs["sup1"]
        )
        assert rec_sync.status_code == 200, rec_sync.text
        assert rec_sync.json()["legacy_projection_synced"] is True
        assert get_audit_run_by_id(lg_run_id, db_path=svc.state_db_path) is not None
        mirrored_revs = get_review_history_for_run(lg_run_id, db_path=svc.state_db_path)
        assert len(mirrored_revs) == 1
        assert mirrored_revs[0]["reviewer_username"] == "sup1"


def test_self_review_initiator_correction_and_concurrent_api_resume_race(
    tmp_path: Path,
):
    """Covers workflow-initiator Maker-Checker block, Supervisor correction, and concurrent API race."""
    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]

        # 1) Supervisor/Admin cannot self-review a workflow they themselves initiated
        _create_applicant_via_api(
            client, hdrs["admin"], applicant_id="APP-SELF-ADM", name="Tara Roy"
        )
        adm_start = client.post(
            "/api/v1/workflows/applications/APP-SELF-ADM/start",
            headers=hdrs["admin"],
            json={"thread_id": "thr-self-adm"},
        )
        assert adm_start.status_code == 201, adm_start.text
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-self-adm/resume",
                headers=hdrs["admin"],
                json={
                    "action": "APPROVE",
                    "decision_reason": "Admin initiator cannot self-approve own workflow.",
                },
            ).status_code
            == 403
        )

        # Independent UNDERWRITER starts review -> stays paused at human_review_interrupt (IN_REVIEW)
        first_rev = client.post(
            "/api/v1/workflows/threads/thr-self-adm/resume",
            headers=hdrs["uw1"],
            json={
                "action": "START_REVIEW",
                "decision_reason": "Underwriter claimed case for documentary inspection.",
            },
        )
        assert first_rev.status_code == 200, first_rev.text
        assert first_rev.json()["interrupted"] is True
        assert first_rev.json()["human_review_status"] == "IN_REVIEW"
        parent_rev_id = first_rev.json()["state_summary"]["review_history"][0][
            "review_id"
        ]

        # UW2 cannot submit linked correction (403); SUP1 succeeds!
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-self-adm/resume",
                headers=hdrs["uw2"],
                json={
                    "action": "APPROVE",
                    "is_correction": True,
                    "parent_review_id": parent_rev_id,
                    "correction_explanation": "Attempting UW correction.",
                    "decision_reason": "UW linked correction blocked.",
                    "confirmed": True,
                },
            ).status_code
            == 403
        )
        sup_corr = client.post(
            "/api/v1/workflows/threads/thr-self-adm/resume",
            headers=hdrs["sup1"],
            json={
                "action": "APPROVE",
                "is_correction": True,
                "parent_review_id": parent_rev_id,
                "correction_explanation": "Supervisor verified original physical document.",
                "decision_reason": "Supervisor approved after physical document verification.",
                "confirmed": True,
            },
        )
        assert sup_corr.status_code == 200, sup_corr.text
        assert sup_corr.json()["status"] == "human_reviewed"

        # 2) Concurrent API resume race across /resume and /reviews/submit -> 1 wins (200), 1 loses (409)
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-RACE-API", name="Ravi Kumar"
        )
        race_start = client.post(
            "/api/v1/workflows/applications/APP-RACE-API/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-race-api"},
        )
        assert race_start.status_code == 201, race_start.text
        race_run_id = race_start.json()["run_id"]

        barrier = threading.Barrier(2)
        statuses: List[int] = []

        def _call_resume():
            barrier.wait(timeout=5.0)
            r = client.post(
                "/api/v1/workflows/threads/thr-race-api/resume",
                headers=hdrs["uw1"],
                json={
                    "action": "APPROVE",
                    "decision_reason": "Concurrent /resume attempt by underwriter.",
                    "confirmed": True,
                },
            )
            statuses.append(r.status_code)

        def _call_legacy_unified():
            barrier.wait(timeout=5.0)
            r = client.post(
                "/api/v1/reviews/submit",
                headers=hdrs["sup1"],
                json={
                    "source_run_id": race_run_id,
                    "application_id": "APP-RACE-API",
                    "action": "APPROVE",
                    "decision_reason": "Concurrent unified /reviews/submit by supervisor.",
                    "confirmed": True,
                },
            )
            statuses.append(r.status_code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_call_resume)
            f2 = pool.submit(_call_legacy_unified)
            f1.result()
            f2.result()

        assert sorted(statuses) == [200, 409]
        events = get_review_history_for_run(race_run_id, db_path=svc.state_db_path)
        assert len(events) == 1


def test_workflow_error_sanitization_no_stack_trace_leak(tmp_path: Path):
    """Internal exceptions and secrets inside failures are never disclosed to API clients."""
    svc = _build_test_workflow_service(tmp_path)
    svc.start_workflow = MagicMock(
        side_effect=RuntimeError(
            "sqlite error at /secret/internal/path with key AIzaLeakSecret987654321"
        )
    )
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        _create_applicant_via_api(
            client, ctx["headers"]["lo1"], applicant_id="APP-ERR-B2"
        )
        resp = client.post(
            "/api/v1/workflows/applications/APP-ERR-B2/start",
            headers=ctx["headers"]["lo1"],
        )
        assert resp.status_code == 503
        raw_text = resp.text
        assert "Traceback" not in raw_text
        assert "/secret/internal/path" not in raw_text
        assert "AIzaLeakSecret987654321" not in raw_text


def test_workflow_document_resolution_transitions_and_concurrent_recover_lock(
    tmp_path: Path,
):
    """Covers durable document path resolution, invalid transitions, and recover locking."""
    from app.database.workflow_store import claim_workflow_thread_for_recovery

    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-DOCS-B2", name="Neha Joshi"
        )
        # Durable doc directory exists under configured DOCUMENTS_BASE_DIR
        app_docs_dir = (
            Path(documents_route.DOCUMENTS_BASE_DIR) / "APP-DOCS-B2"
        ).resolve()
        app_docs_dir.mkdir(parents=True, exist_ok=True)

        # Path traversal start rejected 400/404
        assert client.post(
            "/api/v1/workflows/applications/..%2Fescape/start",
            headers=hdrs["lo1"],
        ).status_code in {400, 404}

        started = client.post(
            "/api/v1/workflows/applications/APP-DOCS-B2/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-docs-b2"},
        )
        assert started.status_code == 201, started.text

        # A claimed thread with an active checkpoint worker rejects recovery.
        from app.database.workflow_store import lock_workflow_progress

        with lock_workflow_progress(svc.orchestrator.checkpoint_db_path, "thr-docs-b2"):
            claim_workflow_thread_for_recovery(
                thread_id="thr-docs-b2", db_path=svc.state_db_path
            )
            assert (
                client.post(
                    "/api/v1/workflows/threads/thr-docs-b2/recover",
                    headers=hdrs["lo1"],
                ).status_code
                == 409
            )

        # Release lock back to awaiting_human_review, then test REQUEST_ADDITIONAL_INFO transition
        from app.database.workflow_store import release_workflow_thread_resume_claim

        release_workflow_thread_resume_claim(
            thread_id="thr-docs-b2",
            workflow_status="awaiting_human_review",
            db_path=svc.state_db_path,
        )
        # REQUEST_ADDITIONAL_INFO without reason >= 5 chars fails 422
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-docs-b2/resume",
                headers=hdrs["uw1"],
                json={
                    "action": "REQUEST_ADDITIONAL_INFO",
                    "additional_info_request": "hi",
                    "decision_reason": "Need clearer tax document.",
                    "confirmed": True,
                },
            ).status_code
            == 422
        )
        info_resp = client.post(
            "/api/v1/workflows/threads/thr-docs-b2/resume",
            headers=hdrs["uw1"],
            json={
                "action": "REQUEST_ADDITIONAL_INFO",
                "additional_info_request": "Upload Form 16 Part A and latest bank statement.",
                "decision_reason": "Requested mandatory financial documentation.",
                "confirmed": True,
            },
        )
        assert info_resp.status_code == 200, info_resp.text
        assert info_resp.json()["human_review_status"] == "ADDITIONAL_INFO_REQUESTED"
        assert info_resp.json()["status"] == "escalated"


def test_c2b_applicant_creation_only_409_and_owner_checked_patch_hardening(
    tmp_path: Path,
):
    """C2-B (F-01): POST /applicants rejects overwrites (409); PATCH enforces owner, lock, and schema."""
    from app.database.applications import (
        ApplicationAlreadyExistsError,
        ApplicationOwnershipError,
        create_submitted_application,
        get_submitted_application,
        save_submitted_application,
        update_submitted_application,
    )

    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        users = ctx["users"]
        lo1_id = users["lo1"].user_id

        base_payload = Applicant(
            applicant_id="APP-OWN-01",
            name="Aditi Rao",
            age=32,
            employment_type="Salaried",
            employment_years=6.0,
            monthly_income=120000.0,
            existing_emi=10000.0,
            loan_amount=500000.0,
            loan_tenure=36,
            credit_score=780,
            bank_balance=300000.0,
            monthly_expenses=25000.0,
            number_of_dependents=1,
        ).model_dump(mode="json")

        # 1. Loan Officer A creates application -> 201
        r_create = client.post(
            "/api/v1/applicants", json=base_payload, headers=hdrs["lo1"]
        )
        assert r_create.status_code == 201, r_create.text
        created_at = r_create.json()["created_at"]
        assert r_create.json()["submitted_by_user_id"] == lo1_id

        # Upload a valid PDF belonging to lo1
        sample_pdf = (
            PROJECT_ROOT / "data" / "documents" / "APP0002" / "loan_application.pdf"
        ).read_bytes()
        r_up = client.post(
            "/api/v1/applicants/APP-OWN-01/documents",
            files=[("files", ("loan_application.pdf", sample_pdf, "application/pdf"))],
            headers=hdrs["lo1"],
        )
        assert r_up.status_code == 201

        # 2. Loan Officer B attempts POST hijack with same applicant_id -> 409 Conflict
        hijack_payload = {
            **base_payload,
            "name": "Hijacked Name",
            "loan_amount": 9000000.0,
            "credit_score": 890,
        }
        r_hijack = client.post(
            "/api/v1/applicants", json=hijack_payload, headers=hdrs["lo2"]
        )
        assert r_hijack.status_code == 409
        assert (
            client.post(
                "/api/v1/applicants", json=base_payload, headers=hdrs["lo1"]
            ).status_code
            == 409
        )

        # 3. Verify original owner, profile data, and document access unchanged
        r_lo1_get = client.get("/api/v1/applicants/APP-OWN-01", headers=hdrs["lo1"])
        assert r_lo1_get.status_code == 200
        assert r_lo1_get.json()["name"] == "Aditi Rao"
        assert r_lo1_get.json()["loan_amount"] == 500000.0
        assert r_lo1_get.json()["submitted_by_user_id"] == lo1_id
        assert (
            client.get("/api/v1/applicants/APP-OWN-01", headers=hdrs["lo2"]).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/applicants/APP-OWN-01/documents", headers=hdrs["lo2"]
            ).status_code
            == 403
        )

        # 4. Unauthorized PATCH attempts blocked (lo2=403, uw1=403, sup1=403)
        for role_key in ("lo2", "uw1", "sup1"):
            r_deny = client.patch(
                "/api/v1/applicants/APP-OWN-01",
                json={"loan_amount": 600000.0},
                headers=hdrs[role_key],
            )
            assert r_deny.status_code == 403

        # Disallowed immutable/extra fields & empty payload rejected 422; unknown ID -> 404
        assert (
            client.patch(
                "/api/v1/applicants/APP-OWN-01",
                json={"submitted_by_user_id": users["lo2"].user_id},
                headers=hdrs["lo1"],
            ).status_code
            == 422
        )
        assert (
            client.patch(
                "/api/v1/applicants/APP-OWN-01", json={}, headers=hdrs["lo1"]
            ).status_code
            == 422
        )
        assert (
            client.patch(
                "/api/v1/applicants/APP-MISSING-99",
                json={"loan_amount": 600000.0},
                headers=hdrs["lo1"],
            ).status_code
            == 404
        )

        # 5. Authorized owner PATCH succeeds while unlocked; ownership & created_at preserved
        r_patch_lo1 = client.patch(
            "/api/v1/applicants/APP-OWN-01",
            json={"loan_amount": 550000.0},
            headers=hdrs["lo1"],
        )
        assert r_patch_lo1.status_code == 200, r_patch_lo1.text
        assert r_patch_lo1.json()["loan_amount"] == 550000.0
        assert r_patch_lo1.json()["submitted_by_user_id"] == lo1_id
        assert r_patch_lo1.json()["created_at"] == created_at

        # Admin update allowed while unlocked and NEVER transfers ownership away from lo1
        r_patch_adm = client.patch(
            "/api/v1/applicants/APP-OWN-01",
            json={"monthly_income": 125000.0},
            headers=hdrs["admin"],
        )
        assert r_patch_adm.status_code == 200
        assert r_patch_adm.json()["monthly_income"] == 125000.0
        assert r_patch_adm.json()["submitted_by_user_id"] == lo1_id

        # 6. Start workflow -> locks application against further PATCH updates (409)
        r_start = client.post(
            "/api/v1/workflows/applications/APP-OWN-01/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-own-lock-01"},
        )
        assert r_start.status_code == 201
        assert (
            client.patch(
                "/api/v1/applicants/APP-OWN-01",
                json={"loan_amount": 900000.0},
                headers=hdrs["lo1"],
            ).status_code
            == 409
        )
        assert (
            client.patch(
                "/api/v1/applicants/APP-OWN-01",
                json={"loan_amount": 900000.0},
                headers=hdrs["admin"],
            ).status_code
            == 409
        )

        # 7. Persistence-layer safeguards block ownership overwrite directly
        app_model = Applicant.model_validate(base_payload)
        with pytest.raises(ApplicationAlreadyExistsError):
            create_submitted_application(
                applicant=app_model,
                submitted_by_user_id=users["lo2"].user_id,
            )
        with pytest.raises(ApplicationOwnershipError):
            save_submitted_application(
                applicant=app_model,
                submitted_by_user_id=users["lo2"].user_id,
                submitted_by_username="lo2",
            )
        # Unattributed direct DB row cannot be edited by non-owner / non-admin
        unattr_app = app_model.model_copy(update={"applicant_id": "APP-UNATTR-DB"})
        save_submitted_application(applicant=unattr_app, submission_hash="unattr-h")
        with pytest.raises(ApplicationOwnershipError):
            update_submitted_application(
                "APP-UNATTR-DB",
                {"loan_amount": 400000.0},
                actor_user_id=lo1_id,
                allow_non_owner=False,
            )
        persisted = get_submitted_application("APP-OWN-01")
        assert persisted is not None
        assert persisted["submitted_by_user_id"] == lo1_id


def test_c2c_escalation_additional_info_investigation_and_resumption(tmp_path: Path):
    """C2-C Part A: Escalation actions keep valid interrupt, record info as evidence, and stay resumable."""
    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-ESC-C2C", name="Karan Mehta"
        )
        start_resp = client.post(
            "/api/v1/workflows/applications/APP-ESC-C2C/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-esc-c2c"},
        )
        assert start_resp.status_code == 201, start_resp.text
        run_id = start_resp.json()["run_id"]

        # Unauthorized role (Loan Officer) cannot escalate
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-esc-c2c/resume",
                headers=hdrs["lo1"],
                json={
                    "action": "REQUEST_ADDITIONAL_INFO",
                    "additional_info_request": "Please upload latest salary credit proof.",
                    "decision_reason": "Attempting unauthorized escalation.",
                    "confirmed": True,
                },
            ).status_code
            == 403
        )

        # 1. Underwriter requests additional info -> workflow stays interrupted in escalated/awaiting_additional_information
        info_payload = {
            "action": "REQUEST_ADDITIONAL_INFO",
            "additional_info_request": "Provide 3 months stamped bank statements and Form 16.",
            "decision_reason": "Need income continuity evidence prior to sign-off.",
            "confirmed": True,
        }
        r_info = client.post(
            "/api/v1/workflows/threads/thr-esc-c2c/resume",
            headers=hdrs["uw1"],
            json=info_payload,
        )
        assert r_info.status_code == 200, r_info.text
        info_data = r_info.json()
        assert info_data["status"] == "escalated"
        assert info_data["human_review_status"] == "ADDITIONAL_INFO_REQUESTED"
        assert info_data["interrupted"] is True
        assert info_data["final_loan_execution_authorized"] is False
        assert (
            info_data["state_summary"]["escalation_substatus"]
            == "awaiting_additional_information"
        )
        assert "Form 16" in (
            info_data["state_summary"]["additional_info_request"] or ""
        )
        assert info_data["legacy_projection_synced"] is True

        # Duplicate identical escalation blocked (409)
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-esc-c2c/resume",
                headers=hdrs["uw1"],
                json=info_payload,
            ).status_code
            == 409
        )

        # 2. Return for investigation preserves context while never claiming proof of fraud
        r_inv = client.post(
            "/api/v1/workflows/threads/thr-esc-c2c/resume",
            headers=hdrs["uw2"],
            json={
                "action": "RETURN_FOR_INVESTIGATION",
                "investigation_instructions": "Cross-check employer GST registration with salary credits.",
                "decision_reason": "Secondary employer verification requested.",
                "confirmed": True,
            },
        )
        assert r_inv.status_code == 200, r_inv.text
        inv_data = r_inv.json()
        assert inv_data["status"] == "escalated"
        assert inv_data["human_review_status"] == "INVESTIGATION_REQUIRED"
        assert inv_data["interrupted"] is True
        assert inv_data["state_summary"]["proof_of_fraud_claimed"] is False
        assert inv_data["interrupt_payload"]["proof_of_fraud_claimed"] is False
        assert "employer GST" in (
            inv_data["state_summary"]["investigation_instructions"] or ""
        )

        # 3. Supply additional information + RETURN_TO_PENDING -> resumes cleanly back to awaiting_human_review
        r_ret = client.post(
            "/api/v1/workflows/threads/thr-esc-c2c/resume",
            headers=hdrs["uw1"],
            json={
                "action": "RETURN_TO_PENDING",
                "decision_reason": "Requested employer docs and bank credits received.",
                "additional_info_response": "Verified Form 16 Part A and GST filing match net salary.",
                "confirmed": True,
            },
        )
        assert r_ret.status_code == 200, r_ret.text
        ret_data = r_ret.json()
        assert ret_data["status"] == "awaiting_human_review"
        assert ret_data["human_review_status"] == "PENDING"
        assert ret_data["interrupted"] is True
        # NEVER auto-approves upon receiving additional info
        assert ret_data["final_loan_execution_authorized"] is False
        assert ret_data["state_summary"]["additional_info_evidence_count"] == 1
        assert len(ret_data["state_summary"]["review_history"]) == 3

        # 4. Claim & finalize approval cleanly without duplicating prior review events
        r_claim = client.post(
            "/api/v1/workflows/threads/thr-esc-c2c/resume",
            headers=hdrs["uw2"],
            json={
                "action": "START_REVIEW",
                "decision_reason": "Re-claimed case after follow-up evidence verification.",
            },
        )
        assert r_claim.status_code == 200, r_claim.text
        assert r_claim.json()["human_review_status"] == "IN_REVIEW"
        assert r_claim.json()["interrupted"] is True

        r_approve = client.post(
            "/api/v1/workflows/threads/thr-esc-c2c/resume",
            headers=hdrs["uw2"],
            json={
                "action": "APPROVE",
                "decision_reason": "Approved after documentary escalation resolution.",
                "confirmed": True,
            },
        )
        assert r_approve.status_code == 200, r_approve.text
        app_data = r_approve.json()
        assert app_data["status"] == "human_reviewed"
        assert app_data["human_review_status"] == "APPROVED"
        assert app_data["interrupted"] is False
        assert app_data["final_loan_execution_authorized"] is False
        assert app_data["state_summary"]["human_decision_outcome"] == "approved"
        assert len(app_data["state_summary"]["review_history"]) == 5

        db_events = get_review_history_for_run(run_id, db_path=svc.state_db_path)
        assert len(db_events) == 5
        assert len({e["review_id"] for e in db_events}) == 5

        # 5. Restart persistence verification
        restarted_svc = UnderwritingWorkflowService(
            settings=svc.settings,
            checkpoint_db_path=svc.checkpoint_db_path,
            state_db_path=svc.state_db_path,
        )
        reloaded = restarted_svc.get_workflow_state(thread_id="thr-esc-c2c")
        assert reloaded is not None
        assert len(reloaded.workflow.human_review_events) == 5
        assert len(reloaded.workflow.additional_info_evidence) == 1
        assert (
            reloaded.workflow.additional_info_evidence[0]["application_id"]
            == "APP-ESC-C2C"
        )
        restarted_svc.shutdown()


def test_c2c_finalized_decision_linked_correction_and_constraints(tmp_path: Path):
    """C2-C Part B & C: Finalized decisions stay immutable; authorized Supervisors create linked corrections."""
    from app.schemas.case_state import (
        CaseWorkflowStatus,
        validate_workflow_status_transition,
    )

    # State machine transition guard unit checks
    with pytest.raises(ValueError):
        validate_workflow_status_transition(
            CaseWorkflowStatus.HUMAN_REVIEWED, CaseWorkflowStatus.EVALUATING
        )
    validate_workflow_status_transition(
        CaseWorkflowStatus.ESCALATED, CaseWorkflowStatus.AWAITING_HUMAN_REVIEW
    )
    validate_workflow_status_transition(
        CaseWorkflowStatus.HUMAN_REVIEWED, CaseWorkflowStatus.CORRECTED
    )

    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-CORR-01", name="Vikram Sen"
        )
        r_start = client.post(
            "/api/v1/workflows/applications/APP-CORR-01/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-corr-orig"},
        )
        assert r_start.status_code == 201
        orig_run_id = r_start.json()["run_id"]

        # Unfinalized active thread rejects /correct (409 Conflict)
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-corr-orig/correct",
                headers=hdrs["sup1"],
                json={
                    "action": "REJECT",
                    "parent_review_id": "REV-NONEXISTENT",
                    "correction_explanation": "Premature correction attempt.",
                    "decision_reason": "Cannot correct active unfinalized thread.",
                    "confirmed": True,
                },
            ).status_code
            == 409
        )

        # Finalize original thread via SUP1 APPROVE
        r_final = client.post(
            "/api/v1/workflows/threads/thr-corr-orig/resume",
            headers=hdrs["sup1"],
            json={
                "action": "APPROVE",
                "decision_reason": "Initial supervisor approval after document review.",
                "confirmed": True,
            },
        )
        assert r_final.status_code == 200
        orig_review_id = r_final.json()["state_summary"]["review_history"][-1][
            "review_id"
        ]

        # Normal /resume MUST fail 409 on finalized thread (even with is_correction=True)
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-corr-orig/resume",
                headers=hdrs["admin"],
                json={
                    "action": "REJECT",
                    "is_correction": True,
                    "parent_review_id": orig_review_id,
                    "correction_explanation": "Shortcut resume must still block.",
                    "decision_reason": "Shortcut check on finalized thread.",
                    "confirmed": True,
                },
            ).status_code
            == 409
        )

        # Underwriter lacks REVIEW_CORRECT_DECISION -> 403
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-corr-orig/correct",
                headers=hdrs["uw1"],
                json={
                    "action": "REJECT",
                    "parent_review_id": orig_review_id,
                    "correction_explanation": "Unauthorized underwriter override.",
                    "decision_reason": "Underwriter cannot correct finalized decision.",
                    "confirmed": True,
                },
            ).status_code
            == 403
        )

        # Maker-Checker: SUP1 (original decision-maker) CANNOT self-authorize their own correction -> 403
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-corr-orig/correct",
                headers=hdrs["sup1"],
                json={
                    "action": "REJECT",
                    "parent_review_id": orig_review_id,
                    "correction_explanation": "Self-correction attempt by original decision maker.",
                    "decision_reason": "Must fail Maker-Checker self-authorization check.",
                    "confirmed": True,
                },
            ).status_code
            == 403
        )

        # Missing/wrong parent_review_id -> 422
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-corr-orig/correct",
                headers=hdrs["admin"],
                json={
                    "action": "REJECT",
                    "parent_review_id": "REV-UNKNOWN-999",
                    "correction_explanation": "Invalid parent reference.",
                    "decision_reason": "Checking parent review validation.",
                    "confirmed": True,
                },
            ).status_code
            == 422
        )

        # Authorized independent ADMIN records linked correction via /correct -> 200
        r_corr = client.post(
            "/api/v1/workflows/threads/thr-corr-orig/correct",
            headers=hdrs["admin"],
            json={
                "action": "REJECT",
                "parent_review_id": orig_review_id,
                "correction_explanation": "Compliance post-audit found overstated bank balance.",
                "decision_reason": "Linked corrective rejection after compliance re-verification.",
                "confirmed": True,
            },
        )
        assert r_corr.status_code == 200, r_corr.text
        corr_body = r_corr.json()
        corr_tid = corr_body["thread_id"]
        corr_run_id = corr_body["run_id"]
        assert corr_tid != "thr-corr-orig"
        assert corr_run_id != orig_run_id
        assert corr_body["status"] == "corrected"
        assert corr_body["human_review_status"] == "REJECTED"
        assert corr_body["interrupted"] is False
        assert corr_body["final_loan_execution_authorized"] is False
        assert corr_body["parent_thread_id"] == "thr-corr-orig"
        assert corr_body["parent_run_id"] == orig_run_id
        assert corr_body["parent_review_id"] == orig_review_id
        assert corr_body["legacy_projection_synced"] is True
        latest_corr_ev = corr_body["state_summary"]["review_history"][-1]
        assert latest_corr_ev["is_correction"] is True
        assert latest_corr_ev["parent_review_id"] == orig_review_id

        # Duplicate correction on same parent_review_id rejected 409
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-corr-orig/correct",
                headers=hdrs["admin"],
                json={
                    "action": "APPROVE",
                    "parent_review_id": orig_review_id,
                    "correction_explanation": "Second correction against same parent review.",
                    "decision_reason": "Duplicate correction attempt must fail 409.",
                    "confirmed": True,
                },
            ).status_code
            == 409
        )

        # Original finalized thread, decision, and audit run remain 100% immutable!
        orig_state_after = client.get(
            "/api/v1/workflows/threads/thr-corr-orig", headers=hdrs["sup1"]
        )
        assert orig_state_after.status_code == 200
        assert orig_state_after.json()["thread"]["workflow_status"] == "human_reviewed"
        assert orig_state_after.json()["thread"]["human_review_status"] == "APPROVED"
        orig_db_events = get_review_history_for_run(
            orig_run_id, db_path=svc.state_db_path
        )
        assert len(orig_db_events) == 1
        assert orig_db_events[0]["new_review_status"] == "APPROVED"
        assert orig_db_events[0]["is_correction"] is False

        # Linked correction thread survives restart and exposes history cleanly
        restarted_svc = UnderwritingWorkflowService(
            settings=svc.settings,
            checkpoint_db_path=svc.checkpoint_db_path,
            state_db_path=svc.state_db_path,
        )
        corr_loaded = restarted_svc.get_workflow_state(thread_id=corr_tid)
        assert corr_loaded is not None
        assert corr_loaded.workflow.workflow_status == CaseWorkflowStatus.CORRECTED
        assert corr_loaded.workflow.parent_thread_id == "thr-corr-orig"
        assert corr_loaded.workflow.parent_run_id == orig_run_id
        assert corr_loaded.workflow.parent_review_id == orig_review_id
        assert corr_loaded.decision_reasoning.final_loan_execution_authorized is False
        restarted_svc.shutdown()


def test_c2c_concurrent_linked_correction_only_one_wins(tmp_path: Path):
    """C2-C concurrency: Two simultaneous linked corrections for same parent review serialize 200 vs 409."""
    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-CORR-RACE", name="Sanya Kapoor"
        )
        r_start = client.post(
            "/api/v1/workflows/applications/APP-CORR-RACE/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-corr-race"},
        )
        assert r_start.status_code == 201
        r_fin = client.post(
            "/api/v1/workflows/threads/thr-corr-race/resume",
            headers=hdrs["uw1"],
            json={
                "action": "APPROVE",
                "decision_reason": "Initial underwriter approval for race test.",
                "confirmed": True,
            },
        )
        assert r_fin.status_code == 200
        orig_rev_id = r_fin.json()["state_summary"]["review_history"][-1]["review_id"]

        barrier = threading.Barrier(2)
        codes: List[int] = []

        def _fire_corr(hdr: Dict[str, str], tag: str) -> None:
            barrier.wait(timeout=5.0)
            resp = client.post(
                "/api/v1/workflows/threads/thr-corr-race/correct",
                headers=hdr,
                json={
                    "action": "REJECT",
                    "parent_review_id": orig_rev_id,
                    "correction_explanation": f"Concurrent correction audit {tag}.",
                    "decision_reason": f"Concurrent correction ruling {tag}.",
                    "confirmed": True,
                },
            )
            codes.append(resp.status_code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_fire_corr, hdrs["sup1"], "sup")
            f2 = pool.submit(_fire_corr, hdrs["admin"], "adm")
            f1.result()
            f2.result()

        assert sorted(codes) == [200, 409]


def test_c2d_verification_status_semantics_across_all_outcomes(tmp_path: Path):
    """C2-D (F-03): Enforce strict distinction between CONSISTENT, CONFLICT, INCOMPLETE, UNAVAILABLE, and HUMAN_VERIFIED."""
    from app.agents.verification_agent import VerificationStatus
    from app.schemas import (
        CaseIdentity,
        CaseWorkflowStatus,
        DocumentProcessingState,
        DocumentReferenceSummary,
        HumanReviewAction,
        HumanReviewEvent,
        LoanCaseState,
        ReviewStatus,
        VerificationState,
    )

    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc
    sample_docs = PROJECT_ROOT / "data" / "documents" / "APP0001"
    docs_root = tmp_path / "docs"

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]

        def _create_harish_applicant(
            app_id: str, *, name: str = "Harish Chauhan", income: float = 37500.0
        ) -> None:
            payload = Applicant(
                applicant_id=app_id,
                name=name,
                age=24,
                employment_type="Salaried",
                employment_years=1.2,
                monthly_income=income,
                existing_emi=16000.0,
                loan_amount=500000.0,
                loan_tenure=60,
                credit_score=584,
                bank_balance=140000.0,
                monthly_expenses=13500.0,
                number_of_dependents=3,
            ).model_dump(mode="json")
            r = client.post("/api/v1/applicants", headers=hdrs["lo1"], json=payload)
            assert r.status_code == 201, r.text

        # 1. Clean complete package without human verification -> CONSISTENT (never VERIFIED / HUMAN_VERIFIED)
        shutil.copytree(sample_docs, docs_root / "APP0001", dirs_exist_ok=True)
        enroll_fixture_dossiers(docs_root / "APP0001")
        _create_harish_applicant("APP0001")
        r_clean = client.post(
            "/api/v1/workflows/applications/APP0001/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-c2d-clean"},
        )
        assert r_clean.status_code == 201, r_clean.text
        clean_body = r_clean.json()
        assert (
            clean_body["state_summary"]["document_verification_status"] == "CONSISTENT"
        )
        assert clean_body["final_loan_execution_authorized"] is False

        clean_get = client.get(
            "/api/v1/workflows/threads/thr-c2d-clean", headers=hdrs["uw1"]
        )
        assert clean_get.status_code == 200
        assert (
            clean_get.json()["state_summary"]["document_verification_status"]
            == "CONSISTENT"
        )

        # Check legacy audit projection preserves CONSISTENT and never auto-promotes
        clean_state = svc.get_workflow_state(thread_id="thr-c2d-clean")
        assert clean_state is not None
        _, proj_dec, proj_meta = project_case_state_to_audit_run(
            clean_state, run_id=clean_body["run_id"]
        )
        assert proj_dec.document_verification_status == "CONSISTENT"
        assert proj_meta["verification_summary"]["verification_state"] == "CONSISTENT"

        # 6. Unauthorized verification attempt (Loan Officer blocked 403; LLM/unprivileged text ignored)
        assert (
            client.post(
                "/api/v1/workflows/threads/thr-c2d-clean/resume",
                headers=hdrs["lo2"],
                json={
                    "action": "APPROVE",
                    "decision_reason": "Verified KYC applicant_name, monthly_income, existing_emi, bank_balance, employer_name.",
                    "confirmed": True,
                },
            ).status_code
            == 403
        )
        tampered_state = clean_state.model_copy(
            update={
                "verification": VerificationState(
                    verification_findings=[
                        "[LLM_INTERPRETATION | HUMAN_VERIFIED] Fake LLM verification claim.",
                        "[DETERMINISTIC | CONSISTENT] applicant_name: matched.",
                    ],
                    verified_fields={"applicant_name": "Harish Chauhan"},
                    status=clean_state.verification.status,
                ),
                "workflow": clean_state.workflow.model_copy(
                    update={
                        "human_review_events": [
                            HumanReviewEvent(
                                review_id="REV-UNAUTH-01",
                                source_run_id=clean_body["run_id"],
                                application_id="APP0001",
                                applicant_id="APP0001",
                                original_ai_recommendation="MANUAL_REVIEW",
                                original_pipeline_status="awaiting_human_review",
                                action=HumanReviewAction.APPROVE,
                                human_decision="APPROVE",
                                reviewer_id="lo_fake",
                                reviewer_role="LOAN_OFFICER",
                                decision_reason="Verified all fields illegally as loan officer",
                                previous_review_status=ReviewStatus.PENDING,
                                new_review_status=ReviewStatus.APPROVED,
                                submission_hash="unauth-hash-01",
                            )
                        ]
                    }
                ),
            }
        )
        _, unauth_dec, unauth_meta = project_case_state_to_audit_run(
            tampered_state, run_id="RUN-UNAUTH-CHECK"
        )
        assert unauth_dec.document_verification_status == "CONSISTENT"
        assert unauth_meta["verification_summary"]["verification_state"] == "CONSISTENT"

        # 5. Completed human verification via authorized review -> HUMAN_VERIFIED (still not auto-disbursed)
        r_ver = client.post(
            "/api/v1/workflows/threads/thr-c2d-clean/resume",
            headers=hdrs["uw1"],
            json={
                "action": "APPROVE",
                "decision_reason": (
                    "Verified KYC applicant_name, monthly_income, existing_emi obligations, "
                    "bank_balance liquidity, and employer_name directly against bank records. "
                    "Also verified credit_score with the bureau, applicant age, employment_type, "
                    "employment_years, loan_amount and loan_tenure."
                ),
                "confirmed": True,
            },
        )
        assert r_ver.status_code == 200, r_ver.text
        ver_body = r_ver.json()
        assert (
            ver_body["state_summary"]["document_verification_status"]
            == "HUMAN_VERIFIED"
        )
        assert ver_body["final_loan_execution_authorized"] is False
        ver_state = svc.get_workflow_state(thread_id="thr-c2d-clean")
        assert ver_state is not None
        assert VerificationStatus.HUMAN_VERIFIED.value in "\n".join(
            ver_state.verification.verification_findings
        )
        _, hv_dec, hv_meta = project_case_state_to_audit_run(
            ver_state, run_id=ver_body["run_id"]
        )
        assert hv_dec.document_verification_status == "HUMAN_VERIFIED"
        assert hv_meta["verification_summary"]["verification_state"] == "HUMAN_VERIFIED"

        # 2. Conflicting sources -> CONFLICT
        shutil.copytree(sample_docs, docs_root / "APP-C2D-CONF", dirs_exist_ok=True)
        enroll_fixture_dossiers(docs_root / "APP-C2D-CONF")
        _create_harish_applicant("APP-C2D-CONF", name="Harish Chauhan", income=99500.0)
        r_conf = client.post(
            "/api/v1/workflows/applications/APP-C2D-CONF/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-c2d-conf"},
        )
        assert r_conf.status_code == 201, r_conf.text
        assert (
            r_conf.json()["state_summary"]["document_verification_status"] == "CONFLICT"
        )
        conf_state = svc.get_workflow_state(thread_id="thr-c2d-conf")
        assert conf_state is not None
        _, conf_dec, conf_meta = project_case_state_to_audit_run(
            conf_state, run_id=r_conf.json()["run_id"]
        )
        assert conf_dec.document_verification_status == "CONFLICT"
        assert conf_meta["verification_summary"]["verification_state"] == "CONFLICT"

        # 3. Missing required document(s) -> INCOMPLETE
        inc_dir = docs_root / "APP-C2D-INC"
        copy_dossier_with_reference(sample_docs, inc_dir, omit=("salary_slip.pdf",))
        enroll_fixture_dossiers(inc_dir)
        _create_harish_applicant("APP-C2D-INC")
        r_inc = client.post(
            "/api/v1/workflows/applications/APP-C2D-INC/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-c2d-inc"},
        )
        assert r_inc.status_code == 201, r_inc.text
        assert (
            r_inc.json()["state_summary"]["document_verification_status"]
            == "INCOMPLETE"
        )
        inc_state = svc.get_workflow_state(thread_id="thr-c2d-inc")
        assert inc_state is not None
        _, inc_dec, inc_meta = project_case_state_to_audit_run(
            inc_state, run_id=r_inc.json()["run_id"]
        )
        assert inc_dec.document_verification_status == "INCOMPLETE"
        assert inc_meta["verification_summary"]["verification_state"] == "INCOMPLETE"

        # 4. OCR / unreadable documents -> UNAVAILABLE (API + Legacy projection)
        unavail_dir = docs_root / "APP-C2D-UNAVAIL"
        unavail_dir.mkdir(parents=True, exist_ok=True)
        (unavail_dir / "corrupted_scan.pdf").write_bytes(b"NOT_A_VALID_PDF_CONTENT")
        enroll_fixture_dossiers(unavail_dir)
        _create_harish_applicant("APP-C2D-UNAVAIL")
        r_unavail = client.post(
            "/api/v1/workflows/applications/APP-C2D-UNAVAIL/start",
            headers=hdrs["lo1"],
            json={"thread_id": "thr-c2d-unavail"},
        )
        assert r_unavail.status_code == 201, r_unavail.text
        assert (
            r_unavail.json()["state_summary"]["document_verification_status"]
            == "UNAVAILABLE"
        )
        unavail_state = LoanCaseState(
            identity=CaseIdentity(
                application_id="APP-C2D-UNAVAIL", applicant_id="APP-C2D-UNAVAIL"
            ),
            documents=DocumentProcessingState(
                document_references=[
                    DocumentReferenceSummary(
                        document_id="DOC-CORRUPT",
                        document_type="unknown",
                    )
                ],
                processing_status="failed",
                extraction_validation_results={
                    "processing_errors": ["OCR failed on scanned document"],
                    "failed_pages": 2,
                },
            ),
            workflow=clean_state.workflow.model_copy(
                update={"workflow_status": CaseWorkflowStatus.AWAITING_HUMAN_REVIEW}
            ),
        )
        _, unavail_dec, unavail_meta = project_case_state_to_audit_run(
            unavail_state, run_id="RUN-UNAVAIL-PROJ"
        )
        assert unavail_dec.document_verification_status == "UNAVAILABLE"
        assert (
            unavail_meta["verification_summary"]["verification_state"] == "UNAVAILABLE"
        )


def test_c2e_audit_run_ownership_fails_closed_for_unattributed_runs(tmp_path: Path):
    """C2-E (F-04): Loan Officers cannot read unattributed or foreign audit runs via GET /api/v1/audit/runs/{run_id}."""
    from app.database.audit import save_underwriting_run
    from app.schemas.decision import DecisionOutcome, DecisionReasoningResult
    from app.schemas.underwriting import OrchestrationStatus, UnderwritingAnalysisResult

    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        users = ctx["users"]

        def _seed_audit_run(app_id: str, owner_user: Optional[User]) -> str:
            analysis = UnderwritingAnalysisResult(
                application_id=app_id,
                applicant_id=app_id,
                orchestration_status=OrchestrationStatus.SUCCESS,
            )
            decision = DecisionReasoningResult(
                application_id=app_id,
                applicant_id=app_id,
                recommendation=DecisionOutcome.MANUAL_REVIEW,
                confidence=72.0,
                human_review_required=True,
                requires_manual_review=True,
                summary="Seeded audit run for ownership check.",
                document_verification_status="CONSISTENT",
            )
            return save_underwriting_run(
                analysis,
                decision,
                initiated_by_user_id=owner_user.user_id if owner_user else None,
                initiated_by_username=owner_user.username if owner_user else None,
                initiated_by_role=owner_user.role.value if owner_user else None,
            )

        own_run_id = _seed_audit_run("APP-C2E-OWN", users["lo1"])
        other_run_id = _seed_audit_run("APP-C2E-OTHER", users["lo2"])
        unattr_run_id = _seed_audit_run("APP-C2E-UNATTR", None)

        # 1. Loan Officer viewing own attributed run -> 200
        assert (
            client.get(
                f"/api/v1/audit/runs/{own_run_id}", headers=hdrs["lo1"]
            ).status_code
            == 200
        )

        # 2. Loan Officer viewing another user's attributed run -> 403
        assert (
            client.get(
                f"/api/v1/audit/runs/{other_run_id}", headers=hdrs["lo1"]
            ).status_code
            == 403
        )

        # 3. Loan Officer viewing unattributed legacy run -> fail closed 403
        assert (
            client.get(
                f"/api/v1/audit/runs/{unattr_run_id}", headers=hdrs["lo1"]
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/underwriting/{unattr_run_id}", headers=hdrs["lo1"]
            ).status_code
            == 403
        )

        for role in ("lo1", "uw1", "sup1", "admin"):
            result = client.get(
                f"/api/v1/underwriting/{own_run_id}", headers=hdrs[role]
            )
            assert result.status_code == 200
            payload = result.json()
            assert payload["application_id"] == "APP-C2E-OWN"
            status = client.get(
                f"/api/v1/underwriting/{own_run_id}/status", headers=hdrs[role]
            )
            assert status.status_code == 200
            assert status.json() == {
                "run_id": own_run_id,
                "application_id": "APP-C2E-OWN",
                "pipeline_status": payload["pipeline_status"],
                "workflow_status": payload.get("workflow_status"),
                "recommendation": "MANUAL_REVIEW",
                "timestamp": payload["timestamp"],
            }
        for suffix in ("", "/status"):
            assert (
                client.get(
                    f"/api/v1/underwriting/{other_run_id}{suffix}", headers=hdrs["lo1"]
                ).status_code
                == 403
            )
            assert (
                client.get(
                    f"/api/v1/underwriting/absent{suffix}", headers=hdrs["admin"]
                ).status_code
                == 404
            )
        assert (
            client.get("/api/v1/audit/runs/absent", headers=hdrs["admin"]).status_code
            == 404
        )

        # 4 & 5. Administrator and Supervisor can inspect both foreign and unattributed runs -> 200
        for priv_role in ("admin", "sup1"):
            for target_rid in (own_run_id, other_run_id, unattr_run_id):
                assert (
                    client.get(
                        f"/api/v1/audit/runs/{target_rid}", headers=hdrs[priv_role]
                    ).status_code
                    == 200
                )


def test_c2f_legacy_underwriting_run_delegates_to_langgraph_exclusively(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """C2-F (F-05): POST /api/v1/underwriting/{id}/run delegates solely to UnderwritingWorkflowService."""
    from app.orchestration.orchestrator import UnderwritingOrchestrator

    def _forbid_legacy_execute(*_args, **_kwargs):
        raise AssertionError(
            "UnderwritingOrchestrator.execute_end_to_end must NOT be called by /api/v1/underwriting/{id}/run."
        )

    monkeypatch.setattr(
        UnderwritingOrchestrator, "execute_end_to_end", _forbid_legacy_execute
    )

    svc = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: svc
    shutil.copytree(
        PROJECT_ROOT / "data" / "documents" / "APP0001",
        tmp_path / "docs" / "APP-C2F-01",
        dirs_exist_ok=True,
    )
    enroll_fixture_dossiers(tmp_path / "docs" / "APP-C2F-01")

    with TestClient(app) as client:
        ctx = _setup_users_and_tokens(client)
        hdrs = ctx["headers"]
        users = ctx["users"]
        _create_applicant_via_api(
            client, hdrs["lo1"], applicant_id="APP-C2F-01", name="Harish Chauhan"
        )

        # Foreign LO2 cannot invoke deprecated run endpoint on LO1's application (403)
        assert (
            client.post(
                "/api/v1/underwriting/APP-C2F-01/run", headers=hdrs["lo2"]
            ).status_code
            == 403
        )

        # LO1 invokes deprecated route -> delegates strictly to LangGraph workflow service
        r_run = client.post("/api/v1/underwriting/APP-C2F-01/run", headers=hdrs["lo1"])
        assert r_run.status_code == 201, r_run.text
        assert r_run.headers.get("deprecation") == "true"
        assert "/api/v1/workflows/applications/APP-C2F-01/start" in (
            r_run.headers.get("x-deprecated-endpoint") or ""
        )
        body = r_run.json()
        assert body["deprecated"] is True
        assert body["applicant_id"] == "APP-C2F-01"
        assert body["thread_id"] == "thread:APP-C2F-01"
        assert body["workflow_status"] == "awaiting_human_review"
        assert body["human_review_status"] == "PENDING"
        assert body["interrupted"] is True
        assert body["human_review_required"] is True
        assert body["final_loan_execution_authorized"] is False
        assert body["initiated_by"] == users["lo1"].user_id
        assert body["initiated_by_username"] == "lo1"

        # Exactly ONE LangGraph workflow thread created & active duplicate prevented (409)
        threads = svc.list_threads(application_id="APP-C2F-01")
        assert len(threads) == 1
        assert threads[0]["thread_id"] == body["thread_id"]
        assert threads[0]["initiated_by_user_id"] == users["lo1"].user_id
        assert (
            client.post(
                "/api/v1/underwriting/APP-C2F-01/run", headers=hdrs["lo1"]
            ).status_code
            == 409
        )

        # Run summary / status enforces LO ownership and returns LangGraph state while paused
        assert (
            client.get(
                f"/api/v1/underwriting/{body['run_id']}", headers=hdrs["lo2"]
            ).status_code
            == 403
        )
        r_own_get = client.get(
            f"/api/v1/underwriting/{body['run_id']}", headers=hdrs["lo1"]
        )
        assert r_own_get.status_code == 200
        assert r_own_get.json()["thread_id"] == "thread:APP-C2F-01"

        # Authorized underwriter completes review on the same delegated workflow thread cleanly
        r_rev = client.post(
            "/api/v1/reviews/submit",
            headers=hdrs["uw1"],
            json={
                "source_run_id": body["run_id"],
                "application_id": "APP-C2F-01",
                "action": "APPROVE",
                "decision_reason": "Approved delegated LangGraph run via unified review.",
                "confirmed": True,
            },
        )
        assert r_rev.status_code == 200, r_rev.text
        assert r_rev.json()["source_mode"] == "langgraph"
        assert r_rev.json()["workflow_status"] == "human_reviewed"
        assert len(svc.list_threads(application_id="APP-C2F-01")) == 1


def test_populated_review_queue_filters_merge_and_paginate(tmp_path, monkeypatch):
    from app.database.audit import save_underwriting_run
    from app.schemas.decision import DecisionOutcome, DecisionReasoningResult
    from app.schemas.underwriting import OrchestrationStatus, UnderwritingAnalysisResult

    svc = _build_test_workflow_service(tmp_path)
    api = create_app()
    api.dependency_overrides[get_workflow_service] = lambda: svc
    with TestClient(api) as client:
        ctx = _setup_users_and_tokens(client)
        headers = ctx["headers"]
        _create_applicant_via_api(
            client,
            headers["lo2"],
            applicant_id="APP-QA-WORK",
            name="Synthetic Cedar Case",
        )
        start = client.post(
            "/api/v1/workflows/applications/APP-QA-WORK/start",
            json={"thread_id": "qa-pending"},
            headers=headers["lo2"],
        )
        assert start.status_code == 201, start.text

        for app_id, owner, decision in [
            ("APP-QA-CLAIMED", "lo1", "START_REVIEW"),
            ("APP-QA-CLOSED", "lo2", "APPROVE"),
        ]:
            _create_applicant_via_api(client, headers[owner], applicant_id=app_id)
            run_id = save_underwriting_run(
                UnderwritingAnalysisResult(
                    application_id=app_id,
                    applicant_id=app_id,
                    orchestration_status=OrchestrationStatus.SUCCESS,
                ),
                DecisionReasoningResult(
                    application_id=app_id,
                    applicant_id=app_id,
                    recommendation=DecisionOutcome.MANUAL_REVIEW,
                    confidence=70.0,
                    summary="Synthetic review queue test.",
                ),
                initiated_by_user_id=ctx["users"][owner].user_id,
            )
            reviewer = "uw1" if decision == "START_REVIEW" else "sup1"
            response = client.post(
                "/api/v1/reviews/submit",
                json={
                    "source_run_id": run_id,
                    "application_id": app_id,
                    "action": decision,
                    "decision_reason": "Synthetic checker review",
                    "confirmed": True,
                },
                headers=headers[reviewer],
            )
            assert (
                response.status_code == 200 and response.json()["saved"]
            ), response.text

        def queue(role, **params):
            response = client.get(
                "/api/v1/reviews/queue", params=params, headers=headers[role]
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            return payload, [row["applicant_id"] for row in payload["queue"]]

        prefix = {"application_id": "APP-QA-"}
        assert queue("uw1", application_id="cedar", review_status="PENDING")[1] == [
            "APP-QA-WORK"
        ]
        expected = ["APP-QA-CLOSED", "APP-QA-CLAIMED", "APP-QA-WORK"]
        for role in ("admin", "sup1"):
            all_matches, identities = queue(role, **prefix)
            assert identities == expected
            first, page = queue(role, **prefix, limit=2, offset=0)
            second, tail = queue(role, **prefix, limit=2, offset=2)
            assert page + tail == expected
            assert first["total"] == second["total"] == 3
            assert first["metrics"] == second["metrics"] == all_matches["metrics"]
            assert (first["limit"], first["offset"], second["offset"]) == (2, 0, 2)
        assert (
            queue("uw1", **prefix, review_status="NEEDS_HUMAN_ACTION")[1]
            == expected[1:]
        )
        assert queue(
            "sup1", **prefix, assignment="UNASSIGNED", review_status="PENDING"
        )[1] == [expected[-1]]
        assert queue(
            "sup1",
            **prefix,
            assignment="ASSIGNED",
            reviewer_user_id=ctx["users"]["uw1"].user_id,
        )[1] == [expected[1]]
        assert (
            queue("sup1", **prefix, assignment="UNASSIGNED", review_status="APPROVED")[
                1
            ]
            == []
        )
        assert queue("sup1", **prefix, limit=2, offset=3)[1] == []
        assert (
            client.get("/api/v1/reviews/queue", headers=headers["lo1"]).status_code
            == 403
        )
        for bad in (
            {"review_status": "UNKNOWN"},
            {"assignment": "PENDING"},
            {"limit": 0},
            {"offset": -1},
            {"start_date": "2026-02-30"},
        ):
            assert (
                client.get(
                    "/api/v1/reviews/queue", params=bad, headers=headers["sup1"]
                ).status_code
                == 422
            )

        from contextlib import nullcontext
        from datetime import date

        from streamlit.testing.v1 import AppTest

        from app.api.routes import reviews as reviews_route
        from app.ui import api_client as ui_api_client

        full_queue = reviews_route.build_unified_review_queue_response

        def limited_default_queue(**parameters):
            result = full_queue(**parameters)
            # Simulate a thread visible on the thread list but outside the initial queue window.
            if (
                parameters["application_id"] is None
                and parameters["review_status"] is None
            ):
                result["queue"] = [
                    row
                    for row in result["queue"]
                    if row.get("thread_id") != "qa-pending"
                ]
            return result

        with monkeypatch.context() as ui:
            ui.setenv("API_BASE_URL", "http://testserver")
            ui.setenv("STREAMLIT_AUTH_REQUIRED", "true")
            ui.setattr(
                ui_api_client,
                "_CUSTOM_CLIENT_FACTORY",
                lambda **kwargs: nullcontext(client),
            )
            ui.setattr(
                reviews_route,
                "build_unified_review_queue_response",
                limited_default_queue,
            )
            get_settings.cache_clear()
            view = AppTest.from_file(str(PROJECT_ROOT / "app/main.py")).run(timeout=20)
            view.text_input(key="ui_login_username").set_value("uw1")
            view.text_input(key="ui_login_password").set_value("Uw1Pass!1234")
            view.button(key="ui_btn_sign_in").click().run(timeout=20)
            view.sidebar.radio(key="sidebar_nav_radio").set_value(
                "Underwriter Review Queue"
            ).run(timeout=20)
            view.text_input(key="rq_filter_app").set_value("cedar")
            view.selectbox(key="rq_filter_rev_status").set_value("PENDING").run(
                timeout=20
            )
            assert not view.exception
            assert view.selectbox(key="rq_selected_case_id").value == "APP-QA-WORK"
            view.selectbox(key="rq_filter_rev_status").set_value("IN_REVIEW").run(
                timeout=20
            )
            assert not view.exception
            assert "rq_selected_case_id" not in {item.key for item in view.selectbox}
            view.selectbox(key="rq_filter_rev_status").set_value("PENDING")
            view.text_input(key="rq_filter_app").set_value("APP-QA-WORK")
            view.checkbox(key="rq_use_dates").check().run(timeout=20)
            view.date_input(key="rq_start_date").set_value(date(2025, 1, 1))
            view.date_input(key="rq_end_date").set_value(date(2025, 12, 31)).run(
                timeout=20
            )
            assert not view.exception
            assert "rq_selected_case_id" not in {item.key for item in view.selectbox}
        get_settings.cache_clear()


def test_populated_review_audit_filters_and_officer_history_scope(monkeypatch):
    from datetime import datetime, timezone

    from app.database.audit import save_underwriting_run
    from app.schemas.decision import DecisionOutcome, DecisionReasoningResult
    from app.schemas.underwriting import OrchestrationStatus, UnderwritingAnalysisResult

    class ReviewClock(datetime):
        current = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return (
                cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)
            )

    monkeypatch.setattr("app.review.service.datetime", ReviewClock)
    monkeypatch.setattr("app.database.audit.datetime", ReviewClock)
    with TestClient(create_app()) as client:
        ctx = _setup_users_and_tokens(client)
        headers = ctx["headers"]
        created = {}
        for app_id, owner, reviewer, day in (
            ("APP-AUDIT-ALPHA", "lo1", "uw1", 1),
            ("APP-AUDIT-BETA", "lo2", "uw2", 2),
        ):
            ReviewClock.current = datetime(2026, 10, day, 12, tzinfo=timezone.utc)
            _create_applicant_via_api(client, headers[owner], applicant_id=app_id)
            run_id = save_underwriting_run(
                UnderwritingAnalysisResult(
                    application_id=app_id,
                    applicant_id=app_id,
                    orchestration_status=OrchestrationStatus.SUCCESS,
                ),
                DecisionReasoningResult(
                    application_id=app_id,
                    applicant_id=app_id,
                    recommendation=DecisionOutcome.MANUAL_REVIEW,
                    confidence=70.0,
                    summary="Synthetic audit history.",
                ),
                initiated_by_user_id=ctx["users"][owner].user_id,
            )
            ids = []
            for action in ("START_REVIEW", "APPROVE"):
                response = client.post(
                    "/api/v1/reviews/submit",
                    json={
                        "source_run_id": run_id,
                        "application_id": app_id,
                        "action": action,
                        "decision_reason": "Synthetic checker review",
                        "confirmed": True,
                    },
                    headers=headers[reviewer],
                )
                assert (
                    response.status_code == 200 and response.json()["saved"]
                ), response.text
                ids.append(response.json()["event"]["review_id"])
            created[app_id] = (run_id, *ids)
        alpha_run, alpha_started, alpha_approved = created["APP-AUDIT-ALPHA"]
        beta_run, beta_started, beta_approved = created["APP-AUDIT-BETA"]

        review_url = "/api/v1/audit/reviews"

        def audit(role, **params):
            response = client.get(review_url, params=params, headers=headers[role])
            assert response.status_code == 200, response.text
            return [row["review_id"] for row in response.json()]

        for role in ("admin", "sup1"):
            assert audit(role, action="START_REVIEW") == [beta_started, alpha_started]
            assert audit(
                role,
                reviewer_id="uw2",
                action="APPROVE",
                new_review_status="APPROVED",
                human_decision="APPROVE",
            ) == [beta_approved]
            assert audit(role, start_date="2026-10-01", end_date="2026-10-01") == [
                alpha_approved,
                alpha_started,
            ]
            assert audit(
                role, application_id_prefix="APP-AUDIT-A", limit=1, offset=1
            ) == [alpha_started]
            assert audit(role, application_id_prefix="AUDIT-A") == []
        assert audit("uw1", limit=1, offset=1) == [alpha_started]
        assert audit("uw1", reviewer_id="uw2") == []
        assert audit("uw2", application_id_prefix="APP-AUDIT-B") == [
            beta_approved,
            beta_started,
        ]
        assert client.get(review_url, headers=headers["lo1"]).status_code == 403

        run_url = "/api/v1/audit/runs"
        for role in ("lo1", "lo2", "uw1", "sup1", "admin"):
            response = client.get(run_url, headers=headers[role])
            assert response.status_code == 200, response.text
            expected = {"lo1": [alpha_run], "lo2": [beta_run]}.get(
                role, [beta_run, alpha_run]
            )
            assert [row["run_id"] for row in response.json()] == expected
        empty_page = client.get(
            run_url, params={"limit": 1, "offset": 1}, headers=headers["lo1"]
        )
        assert empty_page.status_code == 200 and empty_page.json() == []
        for url in (review_url, run_url):
            for bad in (
                {"limit": -1},
                {"limit": 0},
                {"offset": -1},
                {"start_date": "wrong"},
            ):
                assert (
                    client.get(url, params=bad, headers=headers["sup1"]).status_code
                    == 422
                )
        assert (
            client.get(
                review_url, params={"action": "BAD"}, headers=headers["sup1"]
            ).status_code
            == 422
        )


@pytest.mark.parametrize("fault", ["claim_transaction", "after_child_checkpoint"])
def test_linked_correction_failure_leaves_no_child_state_and_can_retry(
    tmp_path, monkeypatch, fault
):
    import sqlite3
    from contextlib import closing

    from app.database.workflow_store import (
        get_latest_case_state_snapshot,
        open_sqlite_connection,
    )

    service = _build_test_workflow_service(tmp_path)
    app = create_app()
    app.dependency_overrides[get_workflow_service] = lambda: service
    with TestClient(app) as client:
        headers = _setup_users_and_tokens(client)["headers"]
        application_id, parent_thread = (
            "APP-P5-CORRECTION-ROLLBACK",
            "p5-correction-parent",
        )
        _create_applicant_via_api(client, headers["lo1"], applicant_id=application_id)
        begin = client.post(
            f"/api/v1/workflows/applications/{application_id}/start",
            json={"thread_id": parent_thread},
            headers=headers["lo1"],
        )
        assert begin.status_code == 201
        thread_path = f"/api/v1/workflows/threads/{parent_thread}"
        approved = client.post(
            f"{thread_path}/resume",
            json={
                "action": "APPROVE",
                "confirmed": True,
                "decision_reason": "Independent approval for correction testing.",
            },
            headers=headers["uw1"],
        )
        assert approved.status_code == 200, approved.text
        parent = service.get_workflow_state(thread_id=parent_thread)
        review_id = parent.workflow.human_review_events[-1].review_id
        body = {
            "action": "REJECT",
            "parent_review_id": review_id,
            "correction_explanation": "Synthetic independent correction on retry.",
            "decision_reason": "Final outcome corrected by independent Supervisor.",
            "confirmed": True,
        }
        with (
            monkeypatch.context() as patch,
            closing(open_sqlite_connection(service.state_db_path)) as db,
        ):
            child_ids = []
            if fault == "claim_transaction":
                db.execute("""
                    CREATE TRIGGER simulated_slot_fault BEFORE INSERT ON workflow_threads
                    WHEN NEW.workflow_status='correcting'
                    BEGIN SELECT RAISE(ABORT, 'synthetic slot failure'); END;
                """)
            else:
                persist = service.orchestrator._persist_snapshot_safe

                def interrupt(case_state, **kwargs):
                    if kwargs["thread_id"] != parent_thread:
                        child_ids.append(kwargs["thread_id"])
                        raise sqlite3.OperationalError(
                            "synthetic snapshot write failure"
                        )
                    return persist(case_state, **kwargs)

                patch.setattr(service.orchestrator, "_persist_snapshot_safe", interrupt)
            failed = client.post(
                f"{thread_path}/correct", json=body, headers=headers["sup1"]
            )
            assert failed.status_code in (500, 503), failed.text
            assert "synthetic slot failure" not in failed.text
            assert "synthetic snapshot write failure" not in failed.text
            if fault == "claim_transaction":
                db.execute("DROP TRIGGER simulated_slot_fault")
            else:
                (child,) = child_ids
                assert service.get_checkpoint_history(thread_id=child) == []
                assert (
                    get_latest_case_state_snapshot(
                        thread_id=child, db_path=service.state_db_path
                    )
                    is None
                )
            assert [
                (row["thread_id"], row["workflow_status"])
                for row in service.list_threads(application_id=application_id)
            ] == [(parent_thread, "human_reviewed")]
            assert service.get_workflow_state(thread_id=parent_thread) == parent

        corrected = client.post(
            f"{thread_path}/correct", json=body, headers=headers["sup1"]
        )
        assert corrected.status_code == 200, corrected.text
        child_thread = corrected.json()["thread_id"]
        child = service.get_workflow_state(thread_id=child_thread)
        assert (
            child.workflow.human_review_events[:-1]
            == parent.workflow.human_review_events
        )
        assert child.workflow.human_review_events[-1].parent_review_id == review_id
        assert child.decision_reasoning.final_loan_execution_authorized is False
        assert child.fraud_investigation.proof_of_fraud_claimed is False
        assert service.get_workflow_state(thread_id=parent_thread) == parent
        assert (
            client.post(
                f"{thread_path}/correct", json=body, headers=headers["sup1"]
            ).status_code
            == 409
        )
