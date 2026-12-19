"""Local contract checks. Uses a temporary database and no live providers."""

import json
import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import (
    get_auth_service,
    reset_auth_service,
    reset_workflow_service,
)
from app.api.main import app
from app.auth.models import Role, UserCreate
from app.database.engine import reset_engine
from config.settings import get_settings
from folio.server import actions, compact


@pytest.fixture()
def client(monkeypatch, tmp_path):
    for k, v in {
        "DATABASE_URL": f"sqlite:///{tmp_path}/db.sqlite",
        "LANGGRAPH_CHECKPOINT_DB_PATH": str(tmp_path / "cp.db"),
        "DOCUMENTS_BASE_DIR": str(tmp_path / "docs"),
        "PUBLIC_DEMO_MODE": "false",
        "JWT_SECRET_KEY": secrets.token_hex(36),
        "DEFAULT_ADMIN_PASSWORD": secrets.token_hex(16),
        "GEMINI_ENABLED": "false",
        "GROQ_ENABLED": "false",
        "LLM_FALLBACK_ENABLED": "false",
    }.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    reset_engine()
    reset_auth_service()
    reset_workflow_service()
    try:
        with TestClient(app) as c:
            yield c
    finally:
        reset_auth_service()
        reset_workflow_service()
        reset_engine()
        get_settings.cache_clear()


def login(client, name, role=Role.LOAN_OFFICER):
    pw = secrets.token_hex(24)
    get_auth_service().create_user(
        UserCreate(
            username=name,
            full_name="Synthetic Tester",
            email=name + "@demo.invalid",
            role=role,
            password=pw,
        )
    )
    response = client.post(
        "/api/v1/auth/login", json={"username": name, "password": pw}
    )
    return {"Authorization": "Bearer " + response.json()["access_token"]}


ROOT = "/api/v1/folio"


def test_private_workspace(client):
    assert client.get(ROOT + "/config").json() == {"demo": False}
    assert client.post(ROOT + "/demo/officer").status_code == 404
    assert client.post(ROOT + "/demo/admin").status_code == 422
    for path in [
        "session",
        "directory",
        "profile/APP0001",
        "thread/demo-app0001",
        "report/demo-app0001",
        "run/example",
    ]:
        assert client.get(ROOT + "/" + path).status_code in [401, 403]


def test_owner_and_review_boundaries(client):
    officer = login(client, "maker")
    other = login(client, "other")
    reviewer = login(client, "checker", Role.UNDERWRITER)
    case = json.loads(Path("data/demo_cases/APP9605/applicant.json").read_text())
    assert (
        client.post(ROOT + "/validate", headers=reviewer, json=case).status_code == 403
    )
    assert (
        client.post(ROOT + "/validate", headers=officer, json=case).status_code == 200
    )
    registration = officer | {"Idempotency-Key": secrets.token_hex(16)}
    initial = client.post("/api/v1/applicants", headers=registration, json=case)
    assert initial.status_code == 201, initial.text
    retry = client.post("/api/v1/applicants", headers=registration, json=case)
    assert retry.status_code == 201
    assert retry.json() == initial.json()
    assert (
        client.post(
            "/api/v1/applicants", headers=registration, json=case | {"age": 42}
        ).status_code
        == 409
    )
    assert (
        client.post("/api/v1/applicants", headers=officer, json=case).status_code == 409
    )
    scenario = {k: case[k] for k in ["loan_tenure", "monthly_income", "loan_amount"]}
    assert (
        client.post(
            ROOT + "/scenario/APP9605", headers=other, json=scenario
        ).status_code
        == 403
    )
    assert (
        client.post(
            ROOT + "/scenario/APP9605", headers=officer, json=scenario
        ).status_code
        == 200
    )
    assert client.get(ROOT + "/profile/APP9605", headers=other).status_code == 403
    rows = client.get(ROOT + "/directory", headers=other).json()["rows"]
    assert "APP9605" not in [r["applicant_id"] for r in rows]
    assert "monthly_income" not in rows[0]
    assert "submission_hash" not in rows[0]
    assert (
        client.post(
            ROOT + "/preview/APP9605",
            headers=officer,
            files={"files": ("bad.pdf", b"invalid")},
        ).status_code
        == 422
    )


def test_no_automatic_review():
    assert not actions("REJECTED", False)
    assert not actions("APPROVED", False)
    assert "REJECT" in actions("APPROVED", True)
    assert "RETURN_TO_PENDING" in actions("ADDITIONAL_INFO_REQUESTED", False)
    assert "START_REVIEW" in actions("PENDING", False)
    assert not actions("unknown", True)


def test_projection_keeps_both_bases():
    summary = {
        "recommendation": "RECOMMEND_REJECTION",
        "risk_category": "LOW",
        "risk_score": 30,
        "risk": {"documentary_basis": {"risk_category": "MEDIUM", "risk_score": 51}},
    }
    row = compact(
        {
            "thread": {
                "workflow_status": "awaiting_human_review",
                "human_review_status": "PENDING",
            },
            "state_summary": summary,
        }
    )
    assert row["risk_score"] == 30 and row["doc_score"] == 51
    assert row["recommendation"] == "REJECT"
    assert row["human_review_status"] == "PENDING"
    assert (
        compact({"thread": {"workflow_status": "evaluating"}})["recommendation"] is None
    )
