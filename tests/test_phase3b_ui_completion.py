"""Phase 3B UI/UX completion and regression test suite."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app.api import dependencies as api_deps
from app.api.main import app as fastapi_app
from app.auth.models import Role, UserCreate
from app.database import init_db
from app.ui import api_client as ui_api_client
from app.ui.components import (
    format_compact_status,
    format_structured_conflicts,
    status_variant_for,
)
from app.ui.state import (
    STATE_AUTH_ACCESS_TOKEN,
    STATE_AUTH_REFRESH_TOKEN,
    STATE_CURRENT_PAGE,
    STATE_SELECTED_APP_ID,
    STATE_SELECTED_RUN_ID,
    STATE_SELECTED_THREAD_ID,
    logout_ui_session,
)
from app.ui.views_results import _context_from_workflow_state
from config.settings import get_settings

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_phase3b_env(tmp_path, monkeypatch):
    """Configure isolated SQLite DB, checkpoints, and FastAPI services for Phase 3B UI tests."""
    db_file = tmp_path / "phase3b_ui.db"
    cp_file = tmp_path / "phase3b_checkpoints.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("LANGGRAPH_CHECKPOINT_DB_PATH", str(cp_file))
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    monkeypatch.setenv("GROQ_ENABLED", "false")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("WORKFLOW_INTERRUPT_ON_REVIEW", "true")
    get_settings.cache_clear()
    api_deps.reset_auth_service()
    api_deps.reset_workflow_service()
    init_db()

    auth = api_deps.get_auth_service()
    auth.init_tables()
    for uname, role in (
        ("p3b_officer", Role.LOAN_OFFICER),
        ("p3b_uw", Role.UNDERWRITER),
    ):
        auth.create_user(
            UserCreate(
                username=uname,
                full_name=f"User {uname}",
                email=f"{uname}@example.com",
                password="StrongPassword!1",
                role=role,
            )
        )

    yield {"db_file": db_file, "cp_file": cp_file}

    monkeypatch.setattr(ui_api_client, "_CUSTOM_CLIENT_FACTORY", None)
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.delenv("STREAMLIT_AUTH_REQUIRED", raising=False)
    api_deps.reset_workflow_service()
    api_deps.reset_auth_service()
    get_settings.cache_clear()


def test_empty_login_shows_friendly_warning_without_api_422(
    isolated_phase3b_env, monkeypatch
):
    """Submitting blank login inputs warns cleanly client-side instead of leaking 422 validation errors."""
    monkeypatch.setenv("API_BASE_URL", "http://testserver")
    monkeypatch.setenv("STREAMLIT_AUTH_REQUIRED", "true")
    get_settings.cache_clear()

    with TestClient(fastapi_app) as tc:
        monkeypatch.setattr(
            ui_api_client, "_CUSTOM_CLIENT_FACTORY", lambda **_kw: nullcontext(tc)
        )
        at = AppTest.from_file(str(PROJECT_ROOT / "app" / "main.py")).run(timeout=20)
        assert not at.exception

        at.button(key="ui_btn_sign_in").click().run(timeout=20)
        assert not at.exception
        warnings = [str(w.value) for w in at.warning]
        errors = [str(e.value) for e in at.error]
        assert any("enter both username and password" in w.lower() for w in warnings)
        assert not any("body.username" in e or "422" in e for e in errors)


def test_logout_resets_selected_application_and_page(isolated_phase3b_env, monkeypatch):
    """Signing out clears tokens and resets active page/case to prevent cross-session carryover."""
    import streamlit as st

    fake_state: Dict[str, Any] = {
        STATE_AUTH_ACCESS_TOKEN: "tok-a",
        STATE_AUTH_REFRESH_TOKEN: "tok-r",
        STATE_SELECTED_APP_ID: "APP-0099",
        STATE_SELECTED_RUN_ID: "RUN-0099",
        STATE_SELECTED_THREAD_ID: "wf-0099",
        STATE_CURRENT_PAGE: "Review Queue",
    }
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.setattr(st, "session_state", fake_state)

    logout_ui_session()

    assert STATE_AUTH_ACCESS_TOKEN not in fake_state
    assert STATE_AUTH_REFRESH_TOKEN not in fake_state
    assert fake_state[STATE_SELECTED_APP_ID] is None
    assert fake_state[STATE_CURRENT_PAGE] == "Dashboard"
    assert fake_state[STATE_SELECTED_RUN_ID] is None
    assert fake_state[STATE_SELECTED_THREAD_ID] is None


def test_phase3b_status_tokens_and_structured_conflict_formatting():
    """Phase 3A/3B tokens map to semantic labels/tones and conflict payloads never dump raw dicts."""
    assert format_compact_status("PROCESSED") == "Processed"
    assert format_compact_status("UPLOADED") == "Uploaded"
    assert format_compact_status("DUPLICATE_SKIPPED") == "Duplicate Skipped"
    assert format_compact_status("SUPPLEMENTARY") == "Supplementary"
    assert format_compact_status("ORIGINAL") == "Original"

    assert status_variant_for("PROCESSED") == "success"
    assert status_variant_for("UPLOADED") == "warning"
    assert status_variant_for("SUPPLEMENTARY") == "info"
    assert status_variant_for("Pending Reprocessing") == "warning"

    conflicts = {
        "monthly_income": [
            {"source": "loan_application.pdf", "value": 90000},
            {"source": "salary_slip.pdf", "value": 60000},
        ]
    }
    formatted = format_structured_conflicts(conflicts)
    assert "monthly_income" in formatted
    assert "loan_application.pdf: 90000" in formatted
    assert "salary_slip.pdf: 60000" in formatted
    assert "{" not in formatted and "[" not in formatted


def test_apply_fintech_styles_emits_responsive_and_react_aria_rules(monkeypatch):
    """Light/Dark theme stylesheet injects React-Aria selectors, sidebar contrast, and responsive breakpoints."""
    import streamlit as st

    from app.ui import components

    captured: List[str] = []
    monkeypatch.setattr(
        st,
        "markdown",
        lambda body, **_kw: captured.append(str(body)),
    )

    components.apply_fintech_styles("light")
    components.apply_fintech_styles("dark")

    assert len(captured) == 2
    light_css, dark_css = captured[0], captured[1]
    light_bg = components.get_theme_tokens("light")["bg"]
    dark_bg = components.get_theme_tokens("dark")["bg"]
    assert light_bg != dark_bg
    assert f"--bank-bg: {light_bg};" in light_css
    assert f"--bank-bg: {dark_bg};" in dark_css
    for css in (light_css, dark_css):
        assert ".react-aria-ComboBox" in css
        assert '[data-testid="stTextInputRootElement"]' in css
        assert '[role="tab"][aria-selected="true"]' in css
        assert "@media (max-width: 960px)" in css
        assert "@media (max-width: 640px)" in css


def test_document_review_honestly_shows_pending_reprocessing_and_duplicates(
    isolated_phase3b_env, monkeypatch
):
    """Document Verification shows Pending Reprocessing, duplicates, and avoids claiming Verified for extracted docs."""
    from app.ui import views_results

    fake_state: Dict[str, Any] = {
        "ui_selected_application_id": "APP-P3B-TEST",
        "ui_selected_run_id": "RUN-1",
        "ui_selected_thread_id": "wf-test",
    }
    rendered_html: List[str] = []
    rendered_kpis: List[List[Dict[str, Any]]] = []
    rendered_tables: List[Dict[str, Any]] = []
    rendered_alerts: List[Dict[str, Any]] = []
    monkeypatch.setattr("streamlit.session_state", fake_state)
    monkeypatch.setattr(views_results, "is_api_mode_enabled", lambda: True)
    monkeypatch.setattr(views_results, "get_authenticated_ui_user", lambda: None)

    class _FakeClient:
        def list_applicants(self, limit: int = 500):
            return [
                {
                    "applicant_id": "APP-P3B-TEST",
                    "name": "Aarav Sharma",
                    "source": "submitted",
                    "loan_amount": 500000.0,
                }
            ]

        def get_applicant(self, app_id: str):
            return self.list_applicants()[0]

        def list_audit_runs(self, application_id: str = "", limit: int = 25):
            return [{"run_id": "RUN-1"}]

        def get_audit_run(self, run_id: str):
            return {
                "run_id": "RUN-1",
                "application_id": "APP-P3B-TEST",
                "workflow_thread_id": "wf-test",
                "recommendation": "MANUAL_REVIEW",
                "pipeline_status": "PARTIAL_SUCCESS",
                "document_verification_status": "CONSISTENT",
                "details_snapshot": {
                    "document_package": {
                        "verification_status": "CONSISTENT",
                        "documents_found": [
                            {
                                "filename": "loan_application.pdf",
                                "document_type": "loan_application",
                                "classification_status": "CLASSIFIED",
                                "extraction_status": "EXTRACTED",
                                "validation_status": "VALID",
                                "origin_type": "ORIGINAL",
                                "is_incorporated": True,
                            }
                        ],
                        "documents_missing": ["bank_statement"],
                        "unclassified_documents": [],
                        "duplicate_documents": [
                            {
                                "duplicate_file": "dup_app.pdf",
                                "original_file": "loan_application.pdf",
                            }
                        ],
                        "field_conflicts": {},
                        "invalid_fields": {},
                    }
                },
            }

        def list_threads(self, application_id: str = "", limit: int = 25):
            return {
                "threads": [
                    {
                        "thread_id": "wf-test",
                        "application_id": "APP-P3B-TEST",
                        "human_review_status": "ADDITIONAL_INFO_REQUESTED",
                        "workflow_status": "awaiting_human_review",
                    }
                ]
            }

        def get_thread_state(self, thread_id: str):
            return {
                "thread": {
                    "thread_id": thread_id,
                    "application_id": "APP-P3B-TEST",
                    "human_review_status": "ADDITIONAL_INFO_REQUESTED",
                },
                "state_summary": {
                    "unincorporated_supplementary_count": 1,
                    "unincorporated_supplementary_files": ["salary_slip_followup.pdf"],
                },
            }

        def list_documents(self, application_id: str):
            return [
                {
                    "document_id": "DOC-1",
                    "filename": "loan_application.pdf",
                    "origin_type": "ORIGINAL",
                    "document_type": "loan_application",
                    "processing_status": "PROCESSED",
                    "is_incorporated": True,
                    "incorporated_in_run_id": "RUN-1",
                    "uploaded_by_username": "demo_lo1",
                },
                {
                    "document_id": "DOC-2",
                    "filename": "salary_slip_followup.pdf",
                    "origin_type": "SUPPLEMENTARY",
                    "document_type": "UNCLASSIFIED",
                    "processing_status": "UPLOADED",
                    "is_incorporated": False,
                    "uploaded_by_username": "demo_lo1",
                },
                {
                    "document_id": "DOC-3",
                    "filename": "dup_app.pdf",
                    "origin_type": "SUPPLEMENTARY",
                    "document_type": "UNCLASSIFIED",
                    "processing_status": "DUPLICATE_SKIPPED",
                    "is_incorporated": False,
                    "uploaded_by_username": "demo_lo1",
                },
            ]

    monkeypatch.setattr(views_results, "build_ui_api_client", lambda: _FakeClient())
    monkeypatch.setattr(
        views_results, "render_kpi_row", lambda kpis: rendered_kpis.append(kpis)
    )
    monkeypatch.setattr(
        views_results,
        "render_banking_table",
        lambda **kw: rendered_tables.append(kw),
    )
    monkeypatch.setattr(
        views_results,
        "render_alert_box",
        lambda title, body, variant="info": rendered_alerts.append(
            {"title": title, "body": body, "variant": variant}
        ),
    )
    monkeypatch.setattr(
        "streamlit.columns",
        lambda spec, **_kw: [
            nullcontext() for _ in range(spec if isinstance(spec, int) else len(spec))
        ],
    )
    monkeypatch.setattr(
        "streamlit.selectbox",
        lambda _lbl, options, index=0, **_kw: options[index] if options else None,
    )
    monkeypatch.setattr("streamlit.tabs", lambda names: [nullcontext() for _ in names])
    monkeypatch.setattr("streamlit.expander", lambda *_a, **_kw: nullcontext())
    monkeypatch.setattr(
        "streamlit.markdown", lambda text, **_kw: rendered_html.append(str(text))
    )
    monkeypatch.setattr("streamlit.button", lambda *a, **kw: False)
    monkeypatch.setattr("streamlit.caption", lambda *a, **kw: None)
    monkeypatch.setattr("streamlit.json", lambda *a, **kw: None)
    monkeypatch.setattr("streamlit.info", lambda *a, **kw: None)
    monkeypatch.setattr("streamlit.warning", lambda *a, **kw: None)

    views_results.render_document_review_view()

    assert rendered_kpis
    pkg_kpi = rendered_kpis[0][0]
    assert pkg_kpi["value"] == "Pending Reprocessing"
    assert pkg_kpi["value"] != "Completed"

    alert_titles = [a["title"] for a in rendered_alerts]
    assert "Supplementary Documents Awaiting Reprocessing" in alert_titles
    assert "Duplicate Binary Documents Identified" in alert_titles

    checklist_table = next(
        t for t in rendered_tables if t["headers"][0] == "Document Category"
    )
    statuses = [row[2] for row in checklist_table["rows"]]
    assert "Verified" not in statuses
    assert any(s == "Pending Reprocessing" for s in statuses)


def test_context_from_workflow_state_and_live_thread_preference():
    """Reprocessed workflow thread summary formats cleanly without raw backticks or stale flags."""
    thread_state = {
        "thread": {
            "thread_id": "wf-live-1",
            "workflow_status": "awaiting_human_review",
            "human_review_status": "PENDING",
            "ai_recommendation": "APPROVE",
            "pipeline_status": "COMPLETED",
        },
        "state_summary": {
            "recommendation": "APPROVE",
            "eligibility_status": "ELIGIBLE",
            "risk_category": "LOW",
            "risk_score": 18.0,
            "fraud_severity": "LOW",
            "document_verification_status": "CONSISTENT",
            "reprocessed_supplementary_count": 2,
            "reasons": ["Income verified across salary slip and bank statement"],
        },
    }
    ctx = _context_from_workflow_state(thread_state)
    assert ctx["recommendation"] == "APPROVE"
    assert ctx["pipeline_status"] == "SUCCESS"
    assert "`wf-live-1`" not in ctx["summary"]
    assert "wf-live-1" in ctx["summary"]


def test_followup_intake_receipt_surfaces_reprocess_outcome_and_warning(monkeypatch):
    """Follow-up supplementary upload receipt shows reprocessed run ID or clear retry guidance."""
    from app.ui import views_intake

    alerts: List[tuple[str, str]] = []
    monkeypatch.setattr(
        "streamlit.success", lambda msg, **_kw: alerts.append(("success", str(msg)))
    )
    monkeypatch.setattr(
        "streamlit.warning", lambda msg, **_kw: alerts.append(("warning", str(msg)))
    )
    monkeypatch.setattr(
        "streamlit.info", lambda msg, **_kw: alerts.append(("info", str(msg)))
    )
    monkeypatch.setattr(
        "streamlit.caption", lambda msg, **_kw: alerts.append(("caption", str(msg)))
    )
    monkeypatch.setattr("streamlit.button", lambda *a, **kw: False)
    monkeypatch.setattr(
        "streamlit.columns",
        lambda spec, **_kw: [
            nullcontext() for _ in range(spec if isinstance(spec, int) else len(spec))
        ],
    )

    monkeypatch.setattr(
        "streamlit.session_state",
        {
            views_intake.STATE_LAST_SUBMISSION_RECEIPT: {
                "mode": "followup_upload",
                "applicant_id": "APP-P3B-F1",
                "filename_list": ["salary_slip_update.pdf"],
                "uploaded_count": 1,
                "duplicate_count": 0,
                "rejected_count": 0,
                "reprocessed": True,
                "run_id": "RUN-REPROC-9",
                "thread_id": "wf-f1",
                "workflow_status": "awaiting_human_review",
            }
        },
    )
    views_intake._render_intake_receipt()
    assert any("RUN-REPROC-9" in msg for kind, msg in alerts if kind == "success")

    alerts.clear()
    monkeypatch.setattr(
        "streamlit.session_state",
        {
            views_intake.STATE_LAST_SUBMISSION_RECEIPT: {
                "mode": "followup_upload",
                "applicant_id": "APP-P3B-F2",
                "filename_list": ["salary_slip_update.pdf"],
                "uploaded_count": 1,
                "duplicate_count": 0,
                "rejected_count": 0,
                "reprocessed": False,
                "reprocess_warning": "Workflow checkpoint lock busy; retry via Document Verification.",
                "thread_id": "wf-f2",
            }
        },
    )
    views_intake._render_intake_receipt()
    assert any(
        "re-trigger reprocessing" in msg.lower()
        for kind, msg in alerts
        if kind == "warning"
    )
