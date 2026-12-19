"""Seed the hosted public demo with shared accounts and a few synthetic cases.

The host's disk is not kept between restarts (Render wipes it whenever a free
service sleeps), so the container seeds a fresh database on every start (see
``deploy/start.sh``):

- ``users``: the three shared demo accounts with the published
  PUBLIC_DEMO_PASSWORD, plus ``demo_admin`` only when the DEMO_ADMIN_PASSWORD
  secret is set. Runs in-process before the API starts.
- ``cases``: waits for the API, then registers eight synthetic applicants,
  uploads their documents and runs the agent workflow. Five come from
  ``data/synthetic_data`` with documents in ``data/documents``; three are the
  hand-built test dossiers in ``data/demo_cases/<id>/`` (``applicant.json`` plus
  PDFs). One case is approved by the underwriter; the rest wait for review.

Every value is synthetic. Refuses to run unless PUBLIC_DEMO_MODE is on.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

API = "/api/v1"
# Applicant id -> what the underwriter does after the agents finish (None: leave it).
SEED_CASES = (
    ("APP0003", "APPROVE"),  # low risk, full document set
    ("APP0002", None),  # medium risk
    ("APP0001", None),  # high risk
    ("APP0016", None),  # borderline, bank statement missing
    ("APP0017", None),  # salary slip missing
    # Hand-built test dossiers (data/demo_cases), last so they head the recent list.
    ("APP9601", None),  # Vikram Deshpande: weak affordability, high DTI
    ("APP9604", None),  # Rahul Sawant: document anomalies, decline path
    ("APP9605", None),  # Priya Kulkarni: strong profile, income over-declared
)
DEMO_CASES_DIR = ROOT / "data/demo_cases"
# Seconds to wait between seed cases when an LLM is switched on. The free Groq
# and Gemini tiers allow only a few calls a minute, and every case makes three
# to six, so eight cases back to back ran into HTTP 429 on both providers and
# the last cases were stored with no AI summary. SEED_CASE_PAUSE_SECONDS
# overrides it (0: no pause).
LLM_CASE_PAUSE_SECONDS = 40.0
DEMO_ACCOUNTS = (
    ("demo_officer", "Demo Loan Officer", "LOAN_OFFICER"),
    ("demo_underwriter", "Demo Underwriter", "UNDERWRITER"),
    ("demo_supervisor", "Demo Supervisor", "SUPERVISOR"),
)


def log(message: str) -> None:
    print(f"[seed] {message}", flush=True)


def _require_public_demo():
    from config.settings import get_settings

    settings = get_settings()
    if not settings.public_demo_mode:
        raise SystemExit("Refusing to seed: PUBLIC_DEMO_MODE is not on.")
    if len(settings.public_demo_password or "") < 8:
        raise SystemExit("Refusing to seed: PUBLIC_DEMO_PASSWORD needs 8+ characters.")
    return settings


def seed_users() -> None:
    """Create the shared demo accounts (and demo_admin when its secret is set)."""
    settings = _require_public_demo()
    from app.auth.models import Role, UserCreate
    from app.auth.service import AuthService
    from app.database import init_db

    if settings.database_url.startswith("sqlite"):
        init_db()
    auth = AuthService()
    auth.init_tables()

    accounts = [
        (username, name, Role[role], settings.public_demo_password)
        for username, name, role in DEMO_ACCOUNTS
    ]
    admin_password = os.environ.get("DEMO_ADMIN_PASSWORD", "")
    if len(admin_password) >= 8:
        accounts.append(
            ("demo_admin", "Demo Administrator", Role.ADMINISTRATOR, admin_password)
        )
    else:
        log("DEMO_ADMIN_PASSWORD is not set: no administrator account.")

    for username, full_name, role, password in accounts:
        if auth.get_user_by_username(username) is not None:
            log(f"{username} already exists")
            continue
        auth.create_user(
            UserCreate(
                username=username,
                full_name=full_name,
                email=f"{username}@demo.invalid",
                password=password,
                role=role,
            )
        )
        log(f"created {username} ({role.value})")


def _call(client, method, path, *, token=None, expected=(200, 201), **options):
    headers = {"Authorization": f"Bearer {token}"} if token else None
    response = client.request(method, path, headers=headers, **options)
    if response.status_code not in expected:
        raise RuntimeError(
            f"{method} {path} answered {response.status_code}: {response.text[:300]}"
        )
    return response.json() if response.content else {}


def _wait_for_api(client, timeout_seconds: float = 180.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            if client.get(f"{API}/health").status_code == 200:
                return
        except Exception:  # noqa: BLE001 - the API is still starting
            pass
        time.sleep(2)
    raise RuntimeError("The API did not become healthy in time.")


def seed_cases() -> None:
    """Register, document and run the synthetic seed cases through the API."""
    import httpx

    settings = _require_public_demo()
    base_url = settings.get_normalized_api_base_url()
    if not base_url:
        raise SystemExit("API_BASE_URL is not set.")
    profiles = {
        row["applicant_id"]: row
        for row in json.loads(
            (ROOT / "data/synthetic_data/applicants.json").read_text()
        )
    }
    for case in sorted(DEMO_CASES_DIR.glob("*/applicant.json")):
        profiles[case.parent.name] = json.loads(case.read_text())
    with httpx.Client(
        base_url=base_url,
        trust_env=False,
        timeout=settings.api_workflow_read_timeout_seconds,
    ) as client:
        _wait_for_api(client)
        tokens = {}
        for username, _, _ in DEMO_ACCOUNTS[:2]:
            tokens[username] = _call(
                client,
                "POST",
                f"{API}/auth/login",
                json={
                    "username": username,
                    "password": settings.public_demo_password,
                },
            )["access_token"]
        officer, underwriter = tokens["demo_officer"], tokens["demo_underwriter"]

        pause = _case_pause_seconds(settings)
        if pause:
            log(f"pausing {pause:.0f}s between cases to stay under LLM rate limits")
        for index, (applicant_id, review_action) in enumerate(SEED_CASES):
            if index and pause:
                time.sleep(pause)
            try:
                _seed_case(
                    client,
                    officer,
                    underwriter,
                    profiles[applicant_id],
                    review_action,
                )
            except (
                Exception
            ) as exc:  # noqa: BLE001 - one bad case must not stop the rest
                log(f"{applicant_id} skipped: {exc}")


def _case_pause_seconds(settings) -> float:
    """Pause between seed cases: none with the LLMs off, else a rate-limit gap."""
    configured = os.environ.get("SEED_CASE_PAUSE_SECONDS", "").strip()
    if configured:
        try:
            return max(0.0, float(configured))
        except ValueError:
            log(f"ignoring SEED_CASE_PAUSE_SECONDS={configured!r}")
    llm_on = settings.gemini_enabled or settings.groq_enabled
    return LLM_CASE_PAUSE_SECONDS if llm_on else 0.0


def _summary_status(client, token, thread_id) -> str:
    try:
        state = _call(
            client, "GET", f"{API}/workflows/threads/{thread_id}", token=token
        )
    except Exception:  # noqa: BLE001 - logging only
        return "UNKNOWN"
    summary = state.get("state_summary") or {}
    return str(summary.get("ai_case_summary_status") or "NONE")


def _seed_case(client, officer, underwriter, profile, review_action) -> None:
    applicant_id = profile["applicant_id"]
    created = _call(
        client,
        "POST",
        f"{API}/applicants",
        token=officer,
        expected=(201, 409),
        json=profile,
    )
    if created.get("detail"):
        log(f"{applicant_id} already registered")
        return
    folder = DEMO_CASES_DIR / applicant_id
    if not folder.is_dir():
        folder = ROOT / "data/documents" / applicant_id
    pdfs = sorted(folder.glob("*.pdf"))
    _call(
        client,
        "POST",
        f"{API}/applicants/{applicant_id}/documents",
        token=officer,
        expected=(201,),
        files=[("files", (p.name, p.read_bytes(), "application/pdf")) for p in pdfs],
    )
    thread_id = f"demo-{applicant_id.lower()}"
    started = time.monotonic()
    _call(
        client,
        "POST",
        f"{API}/workflows/applications/{applicant_id}/start",
        token=officer,
        json={"thread_id": thread_id},
    )
    log(
        f"{applicant_id}: {len(pdfs)} documents, agents finished in "
        f"{time.monotonic() - started:.1f}s, AI summary "
        f"{_summary_status(client, officer, thread_id)}"
    )
    if review_action:
        _call(
            client,
            "POST",
            f"{API}/workflows/threads/{thread_id}/resume",
            token=underwriter,
            json={
                "action": review_action,
                "confirmed": True,
                "decision_reason": "Demo underwriter reviewed the evidence and policy checks.",
            },
        )
        log(f"{applicant_id}: underwriter recorded {review_action}")


def main(argv: list[str]) -> int:
    step = argv[1] if len(argv) > 1 else ""
    if step == "users":
        seed_users()
    elif step == "cases":
        seed_cases()
    else:
        print("Usage: python deploy/seed_demo.py users|cases", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
