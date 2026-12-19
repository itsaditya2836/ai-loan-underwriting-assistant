"""Regression checks for fixture preparation and the public API boundary."""

import os
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.database.workflow_store import list_application_documents
from app.orchestration.orchestrator import UnderwritingOrchestrator
from scripts.synthetic_evaluation import synthetic_evaluation_dossiers


def test_legacy_evaluation_uses_only_generated_and_enrolled_synthetic_evidence():
    original_url = os.environ.get("DATABASE_URL")
    with synthetic_evaluation_dossiers() as sources:
        evaluation_url = os.environ["DATABASE_URL"]
        assert evaluation_url != original_url
        dossier = Path(sources["documents_dir"]) / "APP0002"
        recorded = list_application_documents("APP0002")
        assert len(recorded) == 4
        assert {Path(row["file_path"]).parent for row in recorded} == {dossier}
        analysis = UnderwritingOrchestrator(**sources).process("APP0002")
        assert analysis.document_result is not None
        assert analysis.document_result.documents_missing == []
    assert os.environ.get("DATABASE_URL") == original_url
    assert not dossier.exists()


def test_every_registered_business_endpoint_requires_authentication():
    public_contract = {
        ("get", "/api/v1/health"): 200,
        ("post", "/api/v1/auth/login"): 422,
        ("post", "/api/v1/auth/refresh"): 422,
        ("get", "/api/v1/folio/config"): 200,
        ("post", "/api/v1/folio/demo/{role}"): 422,
    }
    api = create_app()
    operations = {
        (method, path)
        for path, routes in api.openapi()["paths"].items()
        for method in routes
        if method in {"get", "post", "patch", "delete"}
    }
    assert public_contract.keys() <= operations
    with TestClient(api) as client:
        for method, path in sorted(operations):
            concrete_path = re.sub(r"\{[^}]+\}", "PHASE5-SYNTHETIC", path)
            response = client.request(method, concrete_path, json={})
            expected = public_contract.get((method, path), 401)
            assert response.status_code == expected, (method, path, response.text)
            assert response.headers["cache-control"] == "no-store"


def test_reconciliation_migration_preserves_populated_0007_and_protects_intents(
    tmp_path,
):
    import sqlite3
    from contextlib import closing

    import pytest
    from alembic.config import Config

    from alembic import command

    old = "0007_phase3e_document_recovery"
    head = "0008_conflict_reconciliation"
    db = tmp_path / "migration.sqlite"
    configuration = Config("alembic.ini")
    configuration.set_main_option("sqlalchemy.url", f"sqlite:///{db}")
    command.upgrade(configuration, old)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("""INSERT INTO workflow_threads
            (thread_id, case_id, application_id, workflow_status, human_review_status,
             latest_run_id, created_at, updated_at)
            VALUES ('thread', 'case', 'app', 'escalated', 'ADDITIONAL_INFO_REQUESTED',
                    'legacy-run', 'synthetic-clock', 'synthetic-clock')""")
        conn.execute("""INSERT INTO agent_execution_audit
               (audit_id, execution_id, case_id, application_id, run_id, agent_id,
                attempt_number, status, fallback_used, cost_basis, created_at)
               VALUES ('audit', 'execution', 'case', 'app', 'legacy-run', 'conflict_reconciliation',
                       1, 'completed', 0, 'UNAVAILABLE', 'synthetic-clock')""")
        conn.commit()

    command.upgrade(configuration, head)
    command.downgrade(configuration, old)
    command.upgrade(configuration, "head")
    command.upgrade(configuration, "head")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT latest_run_id FROM workflow_threads"
        ).fetchone() == ("legacy-run",)
        assert conn.execute(
            "SELECT audit_id FROM agent_execution_audit"
        ).fetchone() == ("audit",)
        assert conn.execute(
            "SELECT COUNT(*) FROM document_reconciliations"
        ).fetchone() == (0,)
        conn.execute(
            """INSERT INTO document_reconciliations
               (operation_id, application_id, thread_id, request_key, anchor_checkpoint_id,
                anchor_interrupt_id, payload_json, stage)
               VALUES ('op', 'app', 'thread', 'request', 'checkpoint', 'interrupt', '{}', 'PREPARED')"""
        )
        conn.commit()
    with pytest.raises(RuntimeError, match="Reconciliation history exists"):
        command.downgrade(configuration, old)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT stage FROM document_reconciliations"
        ).fetchone() == ("PREPARED",)
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            head,
        )
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_demo_seed_reports_database_backend_without_printing_credentials(
    monkeypatch, capsys
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.auth.models import Role
    from scripts import seed_demo_users

    monkeypatch.setattr(
        seed_demo_users,
        "get_settings",
        lambda: SimpleNamespace(
            is_production=lambda: False,
            database_url="postgresql://demo_user:synthetic-password@synthetic.invalid/db?token=synthetic-query-value",
        ),
    )
    monkeypatch.setattr("sys.argv", ["seed_demo_users.py", "--confirm-local-demo"])
    monkeypatch.setenv("ALLOW_DEMO_SEED", "true")
    for _name, _full_name, _email, _role, variable in seed_demo_users.DEMO_ACCOUNTS:
        monkeypatch.setenv(variable, "synthetic-demo-only")
    store = Mock()
    store.get_user_by_username.return_value = SimpleNamespace(role=Role.LOAN_OFFICER)
    monkeypatch.setattr(seed_demo_users, "AuthService", lambda: store)

    assert seed_demo_users.main() == 0
    output = capsys.readouterr().out
    assert "postgresql" in output
    assert all(
        value not in output
        for value in (
            "synthetic-password",
            "synthetic-query-value",
            "synthetic.invalid",
        )
    )
    store.init_tables.assert_called_once()
    store.create_user.assert_not_called()


def test_synthetic_demo_errors_are_safe_and_verification_can_retry(
    tmp_path, monkeypatch, capsys
):
    import json
    import sqlite3
    from contextlib import closing

    import pytest

    from scripts import synthetic_demo

    monkeypatch.setattr(synthetic_demo, "TEMP_ROOT", tmp_path)
    workspace = tmp_path / f"{synthetic_demo.PREFIX}cli-test"
    workspace.mkdir(mode=0o700)

    def invoke(*args):
        monkeypatch.setattr("sys.argv", ["synthetic_demo.py", *args])
        return synthetic_demo.main()

    with pytest.raises(SystemExit) as invalid:
        invoke("unsupported-command")
    assert invalid.value.code == 2
    assert "invalid choice" in capsys.readouterr().err

    assert invoke("verify", str(tmp_path / "other-workspace")) == 1
    assert "private workspace" in capsys.readouterr().err
    assert invoke("verify", str(workspace)) == 1
    assert "missing its initialization files" in capsys.readouterr().err

    (workspace / synthetic_demo.MARKER).write_text(
        json.dumps(
            {
                "signing_key": "synthetic-signing-value",
                "default_admin_password": "synthetic-password-value",
            }
        )
    )
    with closing(sqlite3.connect(workspace / "application.sqlite")) as db:
        db.execute("CREATE TABLE alembic_version (version_num TEXT NOT NULL)")
        db.execute("INSERT INTO alembic_version VALUES (?)", (synthetic_demo.REVISION,))
        db.commit()

    assert invoke("verify", str(workspace)) == 1
    failed = capsys.readouterr()
    assert "checkpoint" in failed.err.lower()
    assert "synthetic-signing-value" not in failed.err
    assert "synthetic-password-value" not in failed.err
    assert not (workspace / "checkpoints.sqlite").exists()

    checkpoint = workspace / "checkpoints.sqlite"
    checkpoint.write_bytes(b"synthetic damaged checkpoint database")
    assert invoke("verify", str(workspace)) == 1
    assert capsys.readouterr().err == "Demo storage verification failed.\n"
    checkpoint.unlink()

    with closing(sqlite3.connect(checkpoint)) as db:
        db.execute("CREATE TABLE checkpoints (thread_id TEXT NOT NULL)")
    for _ in range(2):
        assert invoke("verify", str(workspace)) == 0
        result = capsys.readouterr()
        assert "zero foreign-key violations" in result.out
        assert not result.err


def test_shared_database_transaction_rolls_back_fk_failure(tmp_path):
    import pytest
    from sqlalchemy import create_mock_engine, text
    from sqlalchemy.exc import IntegrityError

    from app.database.engine import (
        create_configured_engine,
        db_transaction,
        get_dialect_name,
        is_postgresql,
        is_sqlite,
    )

    engine = create_configured_engine(f"sqlite:///{tmp_path / 'transaction.sqlite'}")
    try:
        assert get_dialect_name(engine) == "sqlite"
        assert is_sqlite(engine) and not is_postgresql(engine)
        postgres = create_mock_engine("postgresql://", lambda *args, **kwargs: None)
        assert is_postgresql(postgres) and not is_sqlite(postgres)
        with db_transaction(engine) as conn:
            conn.execute(text("CREATE TABLE parents (id INTEGER PRIMARY KEY)"))
            conn.execute(
                text("CREATE TABLE children (parent INTEGER REFERENCES parents (id))")
            )
            conn.execute(text("INSERT INTO parents VALUES (1)"))
        with pytest.raises(IntegrityError):
            with db_transaction(engine) as conn:
                conn.execute(text("INSERT INTO children VALUES (1)"))
                conn.execute(text("INSERT INTO children VALUES (2)"))
        with db_transaction(engine) as conn:
            assert conn.execute(text("SELECT * FROM parents")).scalars().all() == [1]
            assert conn.execute(text("SELECT * FROM children")).all() == []
    finally:
        engine.dispose()


def test_dossier_verifier_cli_rejects_missing_store_and_missing_authority(
    tmp_path, monkeypatch, capsys
):
    import pytest

    from scripts import reconcile_dossier

    workspace = tmp_path / "dossiers"
    workspace.mkdir()
    database = tmp_path / "missing.sqlite"
    arguments = [
        "reconcile_dossier.py",
        "--database",
        str(database),
        "--documents",
        str(workspace),
        "--application",
        "APP-SYNTHETIC",
    ]
    monkeypatch.setattr("sys.argv", arguments)
    assert reconcile_dossier.main() == 2
    output = capsys.readouterr()
    assert "database" in output.err.lower()
    assert not output.out and not database.exists() and list(workspace.iterdir()) == []

    monkeypatch.setattr("sys.argv", arguments + ["--apply"])
    with pytest.raises(SystemExit) as invalid:
        reconcile_dossier.main()
    assert invalid.value.code == 2
    assert "requires --actor" in capsys.readouterr().err
    assert not database.exists() and list(workspace.iterdir()) == []


def test_typed_case_rehydration_rejects_unapproved_authority_flags():
    import copy

    import pytest
    from pydantic import ValidationError

    from app.schemas.case_state import CaseIdentity, LoanCaseState

    state = LoanCaseState(
        identity=CaseIdentity(
            application_id="APP-SYNTHETIC",
            applicant_id="APP-SYNTHETIC",
        )
    )
    serialized = state.to_json_dict()
    assert LoanCaseState.from_json_dict(serialized) == state
    for section, field, value in [
        ("workflow", "human_review_required", False),
        ("fraud_investigation", "proof_of_fraud_claimed", True),
        ("decision_reasoning", "final_loan_execution_authorized", True),
    ]:
        candidate = copy.deepcopy(serialized)
        candidate[section][field] = value
        with pytest.raises(ValidationError):
            LoanCaseState.from_json_dict(candidate)
