"""Public demo deployment: shared accounts, sign-in card, seeding and bundles."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.auth.models import Role, UserCreate
from app.auth.service import AuthenticationError, AuthService, reset_engine
from config.settings import PUBLIC_DEMO_USERNAMES, Settings, get_settings

ROOT = Path(__file__).resolve().parents[1]
APP_MAIN = str(ROOT / "app" / "main.py")
DEMO_PASSWORD = "synthetic-demo-pass"


@pytest.fixture
def demo_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'demo.db'}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(tmp_path / "cp.db"))
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "true")
    monkeypatch.setenv("PUBLIC_DEMO_PASSWORD", DEMO_PASSWORD)
    monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
    monkeypatch.setenv("STREAMLIT_LANDING_FIRST", "true")
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    get_settings.cache_clear()
    reset_engine()
    yield monkeypatch
    get_settings.cache_clear()
    reset_engine()


def _auth_with(username: str, role: Role, password: str) -> AuthService:
    auth = AuthService()
    auth.init_tables()
    auth.create_user(
        UserCreate(
            username=username,
            full_name="Synthetic Person",
            email=f"{username}@demo.invalid",
            password=password,
            role=role,
        )
    )
    return auth


def test_public_demo_accounts_need_mode_and_password() -> None:
    off = Settings(_env_file=None)
    assert not off.is_public_demo_account("demo_officer")
    short = Settings(_env_file=None, public_demo_mode=True, public_demo_password="x")
    assert not short.is_public_demo_account("demo_officer")
    on = Settings(
        _env_file=None, public_demo_mode=True, public_demo_password=DEMO_PASSWORD
    )
    assert all(on.is_public_demo_account(name) for name in PUBLIC_DEMO_USERNAMES)
    assert not on.is_public_demo_account("demo_admin")
    assert not on.is_public_demo_account("admin")


def test_shared_demo_account_cannot_be_locked_out(demo_env) -> None:
    auth = _auth_with("demo_officer", Role.LOAN_OFFICER, DEMO_PASSWORD)
    for _ in range(get_settings().max_failed_login_attempts + 3):
        with pytest.raises(AuthenticationError, match="Invalid credentials"):
            auth.login("demo_officer", "wrong password", ip_address="127.0.0.1")
    user = auth.get_user_by_username("demo_officer")
    assert not user.is_locked and user.failed_login_count == 0
    assert auth.login("demo_officer", DEMO_PASSWORD, ip_address="127.0.0.1")


def test_other_accounts_keep_throttling_in_demo_mode(demo_env) -> None:
    auth = _auth_with("demo_admin", Role.ADMINISTRATOR, "admin-secret-value")
    limit = get_settings().login_rate_limit_max_attempts
    for _ in range(limit):
        with pytest.raises(AuthenticationError):
            auth.login("demo_admin", "wrong password")
    with pytest.raises(AuthenticationError, match="Too many"):
        auth.login("demo_admin", "admin-secret-value")


def _demo_buttons(at) -> list[str]:
    return [b.key for b in at.button if (b.key or "").startswith("ui_btn_demo_")]


def test_sign_in_card_offers_demo_accounts_and_signs_in(demo_env) -> None:
    _auth_with("demo_underwriter", Role.UNDERWRITER, DEMO_PASSWORD)
    at = AppTest.from_file(APP_MAIN)
    at.query_params["view"] = "signin"
    at.run(timeout=30)
    assert not at.exception
    assert _demo_buttons(at) == [
        f"ui_btn_demo_{name}" for name in PUBLIC_DEMO_USERNAMES
    ]
    assert any(DEMO_PASSWORD in c.value for c in at.caption)

    at.button(key="ui_btn_demo_demo_underwriter").click().run(timeout=30)
    assert not at.exception
    assert not any(b.key == "ui_btn_sign_in" for b in at.button)


def test_sign_in_card_hides_demo_accounts_by_default(demo_env) -> None:
    demo_env.setenv("PUBLIC_DEMO_MODE", "false")
    get_settings.cache_clear()
    at = AppTest.from_file(APP_MAIN)
    at.query_params["view"] = "signin"
    at.run(timeout=30)
    assert not at.exception
    assert _demo_buttons(at) == []


def _run(script: str, *args: str, env: dict | None = None):
    return subprocess.run(
        [sys.executable, script, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )


def test_seeder_refuses_outside_public_demo(tmp_path) -> None:
    result = _run(
        "deploy/seed_demo.py",
        "users",
        env={
            "PUBLIC_DEMO_MODE": "false",
            "DATABASE_URL": f"sqlite:///{tmp_path / 'x.db'}",
        },
    )
    assert result.returncode != 0
    assert "PUBLIC_DEMO_MODE" in result.stderr
    assert not (tmp_path / "x.db").exists()


def test_seeder_creates_shared_accounts_only(demo_env, tmp_path) -> None:
    result = _run(
        "deploy/seed_demo.py",
        "users",
        env={
            "DATABASE_URL": f"sqlite:///{tmp_path / 'demo.db'}",
            "PUBLIC_DEMO_MODE": "true",
            "PUBLIC_DEMO_PASSWORD": DEMO_PASSWORD,
        },
    )
    assert result.returncode == 0, result.stderr
    auth = AuthService()
    names = {user.username for user in auth.list_users()}
    assert names == set(PUBLIC_DEMO_USERNAMES)
    assert auth.login("demo_supervisor", DEMO_PASSWORD)


def test_landing_build_points_launch_links_at_workbench(tmp_path) -> None:
    landing = tmp_path / "landing"
    subprocess.run(["cp", "-R", str(ROOT / "landing"), str(landing)], check=True)
    failed = subprocess.run(
        ["sh", "build.sh"], cwd=landing, capture_output=True, text=True, env={}
    )
    assert failed.returncode != 0 and "WORKBENCH_URL" in failed.stderr

    url = "https://someone-demo.onrender.com"
    built = subprocess.run(
        ["sh", "build.sh"],
        cwd=landing,
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "WORKBENCH_URL": url},
    )
    assert built.returncode == 0, built.stderr
    dist = landing / "dist"
    assert f'"{url}/?view=signin"' in (dist / "landing-config.js").read_text()
    html = (dist / "index.html").read_text()
    assert "localhost:8501" not in html and f"{url}/?view=signin" in html
    assert (dist / "assets" / "mark.svg").is_file()


def test_docker_image_leaves_out_secrets_and_dev_files() -> None:
    ignored = (ROOT / ".dockerignore").read_text().split()
    for pattern in (".env", "*.db", ".venv/", ".git/", "tests/"):
        assert pattern in ignored, pattern
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert 'CMD ["bash", "deploy/start.sh"]' in dockerfile
    assert "GEMINI_ENABLED=false" in dockerfile and "GROQ_ENABLED=false" in dockerfile


def test_render_blueprint_runs_the_free_docker_service() -> None:
    import yaml

    blueprint = yaml.safe_load((ROOT / "render.yaml").read_text())
    (service,) = blueprint["services"]
    assert service["runtime"] == "docker" and service["plan"] == "free"
    assert service["healthCheckPath"] == "/_stcore/health"
    env = {item["key"]: item for item in service["envVars"]}
    assert env["JWT_SECRET_KEY"] == {"key": "JWT_SECRET_KEY", "generateValue": True}
    assert all("value" not in item for item in env.values())


def test_every_seed_case_has_a_profile_and_documents() -> None:
    import json

    sys.path.insert(0, str(ROOT / "deploy"))
    import seed_demo

    catalog = {
        row["applicant_id"]
        for row in json.loads(
            (ROOT / "data/synthetic_data/applicants.json").read_text()
        )
    }
    for applicant_id, _ in seed_demo.SEED_CASES:
        own = seed_demo.DEMO_CASES_DIR / applicant_id
        if own.is_dir():
            profile = json.loads((own / "applicant.json").read_text())
            assert profile["applicant_id"] == applicant_id
            assert len(list(own.glob("*.pdf"))) == 4, applicant_id
        else:
            assert applicant_id in catalog, applicant_id
            assert list((ROOT / "data/documents" / applicant_id).glob("*.pdf"))


def test_seeding_runs_every_case_with_the_llms_off(tmp_path) -> None:
    import sqlite3

    db = tmp_path / "seed.db"
    result = _run(
        "deploy/seed_demo.py",
        "all",
        env={
            "DATABASE_URL": f"sqlite:///{db}",
            "DOCUMENTS_BASE_DIR": str(tmp_path / "documents"),
            "LANGGRAPH_CHECKPOINT_DB_PATH": str(tmp_path / "cp.db"),
            "PUBLIC_DEMO_MODE": "true",
            "PUBLIC_DEMO_PASSWORD": DEMO_PASSWORD,
            "GROQ_ENABLED": "true",
            "GEMINI_ENABLED": "true",
            "GROQ_API_KEY": "synthetic-not-a-key",
            "GEMINI_API_KEY": "synthetic-not-a-key",
        },
    )
    assert result.returncode == 0, result.stderr
    assert "skipped" not in result.stdout
    with sqlite3.connect(db) as conn:
        statuses = dict(
            conn.execute("SELECT application_id, workflow_status FROM workflow_threads")
        )
        reservations = conn.execute(
            "SELECT count(*) FROM llm_budget_reservations"
        ).fetchone()[0]
    assert len(statuses) == 8 and statuses["APP0003"] == "human_reviewed"
    assert reservations == 0
