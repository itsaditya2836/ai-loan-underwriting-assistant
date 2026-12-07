"""Process-boundary regression coverage for dossier and session reliability."""

from __future__ import annotations

import hashlib
import multiprocessing
import os
from pathlib import Path
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.api.routes import documents as route
from app.auth.models import Role, UserCreate
from app.auth.service import AuthenticationError, AuthService
from app.database.workflow_store import (
    init_phase2d_tables,
    list_application_documents,
    open_sqlite_connection,
)
from app.document_processing import dossier as integrity
from tests.test_phase3c_remediation import _isolate_phase3c as _isolate_phase3c
from tests.test_phase3d_upload_integrity import APPLICATION_ID, UPLOAD_URL
from tests.test_phase3d_upload_integrity import dossier as dossier


def _upload_in_child(headers, contents, boundary):
    count = 0
    link = os.link
    open_db = route.open_sqlite_connection
    insert = route.record_dossier_event

    def interrupt_link(src, dst, **kwargs):
        nonlocal count
        if boundary == "before_publication":
            os._exit(73)
        link(src, dst, **kwargs)
        count += 1
        if count == (1 if boundary == "partial" else 2) and boundary in {
            "partial",
            "all",
        }:
            os._exit(73)

    class InterruptAfterCommit:
        def __init__(self, *args, **kwargs):
            self.connection = open_db(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, query, *args):
            result = self.connection.execute(query, *args)
            if query == "COMMIT;" and boundary == "committed":
                os._exit(73)
            return result

    def interrupt_intent(*args, **kwargs):
        insert(*args, **kwargs)
        if boundary == "before_intent":
            os._exit(73)

    with (
        patch.object(route.os, "link", interrupt_link),
        patch.object(route, "open_sqlite_connection", InterruptAfterCommit),
        patch.object(route, "record_dossier_event", interrupt_intent),
    ):
        with TestClient(create_app()) as client:
            client.post(
                UPLOAD_URL,
                headers=headers | {"Idempotency-Key": "crash-receipt-key"},
                files=[
                    ("files", (name, data, "application/pdf"))
                    for name, data in zip(
                        ("pay.pdf", "bank.pdf"), contents, strict=True
                    )
                ],
            )
    os._exit(75)


def _recover_in_child(directory, database):
    unlink = os.unlink

    def interrupt_unlink(path, *args, **kwargs):
        unlink(path, *args, **kwargs)
        if path.endswith(".pdf"):
            os._exit(74)

    with patch.object(integrity.os, "unlink", interrupt_unlink):
        integrity.recover_dossier(
            directory, APPLICATION_ID, database, actor_id="synthetic-recovery"
        )
    os._exit(75)


def _spawn(target, *args, exit_code):
    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(target=target, args=args)
    process.start()
    process.join(timeout=35)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == exit_code


@pytest.mark.parametrize(
    "boundary, public_count",
    [
        ("before_intent", 0),
        ("before_publication", 0),
        ("partial", 1),
        ("all", 2),
        ("committed", 2),
    ],
)
def test_upload_intent_recovers_across_real_process_exit(
    dossier, _isolate_phase3c, boundary, public_count
):
    client, owner, _, directory, first, second = dossier
    db = str(_isolate_phase3c["db_file"])
    _spawn(_upload_in_child, owner, (first, second), boundary, exit_code=73)
    assert len(list(directory.glob("*.pdf"))) == public_count
    committed = boundary == "committed"
    assert len(list_application_documents(APPLICATION_ID, db_path=db)) == (
        2 if committed else 0
    )

    if boundary == "all":
        _spawn(_recover_in_child, directory, db, exit_code=74)
        assert len(list(directory.glob("*.pdf"))) == 1
    if committed:
        replay = client.post(
            UPLOAD_URL,
            headers=owner | {"Idempotency-Key": "crash-receipt-key"},
            files=[
                ("files", ("pay.pdf", first, "application/pdf")),
                ("files", ("bank.pdf", second, "application/pdf")),
            ],
        )
        assert replay.status_code == 201
        ids = {
            row["document_record_id"]
            for row in list_application_documents(APPLICATION_ID, db_path=db)
        }
        assert ids == {row["document_record_id"] for row in replay.json()["files"]}

    for _ in range(2):
        integrity.recover_dossier(
            directory, APPLICATION_ID, db, actor_id="synthetic-recovery"
        )
    with integrity.verified_dossier(directory, APPLICATION_ID, db) as (snapshot, rows):
        assert (
            len(list(Path(snapshot).glob("*.pdf")))
            == len(rows)
            == (2 if committed else 0)
        )

    with open_sqlite_connection(db) as conn:
        events = [
            row[0]
            for row in conn.execute(
                "SELECT event_type FROM document_dossier_events ORDER BY event_id"
            )
        ]
        if boundary == "before_intent":
            assert not events
        else:
            assert events == [
                "PREPARED",
                "PUBLISHING",
                "COMMITTED" if committed else "QUARANTINED",
            ]
            with pytest.raises(Exception, match="append-only"):
                conn.execute("DELETE FROM document_dossier_events")


@pytest.mark.parametrize(
    "change, error_code",
    [
        ("replace", "DOCUMENT_HASH_MISMATCH"),
        ("missing", "DOCUMENT_MISSING"),
        ("unrecognized", "DOCUMENT_PROVENANCE_REQUIRED"),
        ("symlink", "DOCUMENT_INTEGRITY_ERROR"),
    ],
)
def test_workflow_blocks_unverified_evidence(dossier, change, error_code):
    client, owner, _, directory, first, second = dossier
    assert (
        client.post(
            UPLOAD_URL,
            headers=owner,
            files={"files": ("income.pdf", first, "application/pdf")},
        ).status_code
        == 201
    )
    pdf = directory / "income.pdf"
    if change == "replace":
        pdf.write_bytes(second)
    elif change == "missing":
        pdf.unlink()
    elif change == "unrecognized":
        (directory / "external.pdf").write_bytes(second)
    else:
        other = directory.parent / "another.pdf"
        other.write_bytes(first)
        pdf.unlink()
        pdf.symlink_to(other)
    response = client.post(
        f"/api/v1/workflows/applications/{APPLICATION_ID}/start",
        headers=owner,
        json={"thread_id": "wf-integrity-regression"},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["error_code"] == error_code
    assert str(directory) not in response.text
    assert (
        list_application_documents(APPLICATION_ID)[0]["sha256"]
        == hashlib.sha256(first).hexdigest()
    )


def test_snapshot_is_the_verified_bytes_even_if_source_changes(
    dossier, _isolate_phase3c
):
    client, owner, _, directory, first, second = dossier
    assert (
        client.post(
            UPLOAD_URL,
            headers=owner,
            files={"files": ("income.pdf", first, "application/pdf")},
        ).status_code
        == 201
    )
    with integrity.verified_dossier(
        directory, APPLICATION_ID, str(_isolate_phase3c["db_file"])
    ) as (snapshot, _):
        (directory / "income.pdf").write_bytes(second)
        assert (Path(snapshot) / "income.pdf").read_bytes() == first


def _refresh_in_process(url, token, start, results):
    auth = AuthService(sa.create_engine(url))
    start.wait(timeout=25)
    try:
        auth.refresh(token)
    except AuthenticationError:
        results.put("rejected")
    else:
        results.put("accepted")


def test_refresh_has_at_most_one_successor_across_processes(tmp_path):
    url = f"sqlite:///{tmp_path / 'auth.db'}"
    engine = sa.create_engine(url)
    auth = AuthService(engine)
    auth.init_tables()
    auth.create_user(
        UserCreate(
            username="phase3e-check",
            email="check@example.invalid",
            full_name="Synthetic Tester",
            role=Role.LOAN_OFFICER,
            password="SyntheticRefresh!31",
        )
    )
    pair = auth.login("phase3e-check", "SyntheticRefresh!31")
    ctx = multiprocessing.get_context("spawn")
    start, results = ctx.Barrier(2), ctx.Queue()
    workers = [
        ctx.Process(
            target=_refresh_in_process, args=(url, pair.refresh_token, start, results)
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
        if worker.is_alive():
            worker.kill()
            worker.join()
        assert worker.exitcode == 0
    assert sorted(results.get(timeout=2) for _ in workers) == ["accepted", "rejected"]
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM refresh_tokens").scalar() == 2
        assert (
            conn.exec_driver_sql(
                "SELECT count(*) FROM refresh_tokens WHERE NOT revoked"
            ).scalar()
            == 0
        )
    with pytest.raises(AuthenticationError):
        auth.get_current_user(pair.access_token)


def test_refresh_failure_rolls_back_predecessor_consumption(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'auth.db'}")
    auth = AuthService(engine)
    auth.init_tables()
    auth.create_user(
        UserCreate(
            username="phase3e-rollback",
            email="rollback@example.invalid",
            full_name="Synthetic Tester",
            role=Role.LOAN_OFFICER,
            password="SyntheticRefresh!31",
        )
    )
    pair = auth.login("phase3e-rollback", "SyntheticRefresh!31")
    with patch.object(
        auth,
        "_insert_refresh_token",
        side_effect=RuntimeError("synthetic write failure"),
    ):
        with pytest.raises(RuntimeError, match="synthetic write failure"):
            auth.refresh(pair.refresh_token)
    rotated = auth.refresh(pair.refresh_token)
    assert rotated.refresh_token != pair.refresh_token


def test_conflicting_interrupted_publication_preserves_unknown_file(
    dossier, _isolate_phase3c
):
    client, owner, _, directory, first, second = dossier
    db = str(_isolate_phase3c["db_file"])
    _spawn(_upload_in_child, owner, (first, second), "partial", exit_code=73)
    live = directory / "pay.pdf"
    live.unlink()
    live.write_bytes(second)
    for _ in range(2):
        response = client.post(
            f"/api/v1/workflows/applications/{APPLICATION_ID}/start",
            headers=owner,
            json={"thread_id": "wf-recovery-conflict"},
        )
        if _ == 0:
            assert response.status_code == 409
            assert (
                response.json()["detail"]["error_code"] == "DOCUMENT_RECOVERY_REQUIRED"
            )
        assert live.read_bytes() == second
        assert not list_application_documents(APPLICATION_ID)
    with open_sqlite_connection(db) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM document_dossier_events WHERE event_type = 'CONFLICT'"
            ).fetchone()[0]
            == 1
        )


def test_historical_enrollment_needs_explicit_hash_and_admin(dossier, _isolate_phase3c):
    import argparse

    from app.api.dependencies import get_auth_service
    from scripts.reconcile_dossier import reconcile

    _, _, _, directory, first, second = dossier
    db = _isolate_phase3c["db_file"]
    init_phase2d_tables(db_path=str(db))
    directory.mkdir()
    original = directory / "known.pdf"
    original.write_bytes(first)
    unrelated = directory / "unknown.pdf"
    unrelated.write_bytes(second)
    auth = get_auth_service()
    admin = auth.get_user_by_username("admin1")
    args = argparse.Namespace(
        documents=directory.parent,
        database=db,
        application=APPLICATION_ID,
        file=[("known.pdf", hashlib.sha256(first).hexdigest())],
        clear_batch=None,
        apply=False,
        actor=admin.user_id,
        provenance="SYNTHETIC-ARCHIVE-INDEX",
    )
    assert reconcile(args)["verified_for_enrollment_count"] == 1
    assert list_application_documents(APPLICATION_ID) == []
    args.apply = True
    args.actor = auth.get_user_by_username("lo1").user_id
    with pytest.raises(integrity.DossierIntegrityError, match="administrator"):
        reconcile(args)
    args.actor = admin.user_id
    assert reconcile(args)["enrolled_count"] == 1
    assert reconcile(args)["enrolled_count"] == 0
    assert original.read_bytes() == first and unrelated.read_bytes() == second
    with pytest.raises(integrity.DossierIntegrityError, match="unrecognized"):
        with integrity.verified_dossier(directory, APPLICATION_ID, str(db)):
            pytest.fail("Unrecognized file entered a verified snapshot")


def test_manifest_path_cannot_point_to_another_application(dossier, _isolate_phase3c):
    client, owner, _, directory, first, _ = dossier
    assert (
        client.post(
            UPLOAD_URL,
            headers=owner,
            files={"files": ("income.pdf", first, "application/pdf")},
        ).status_code
        == 201
    )
    database = str(_isolate_phase3c["db_file"])
    with open_sqlite_connection(database) as conn:
        conn.execute(
            "UPDATE application_documents SET file_path = ? WHERE application_id = ?",
            (str(directory.parent / "APP-OTHER" / "income.pdf"), APPLICATION_ID),
        )
    with pytest.raises(integrity.DossierIntegrityError, match="ownership"):
        with integrity.verified_dossier(directory, APPLICATION_ID, database):
            pytest.fail("A foreign manifest location entered a snapshot")


def test_case_advisory_requires_registered_persistent_scope(tmp_path):
    from pydantic import BaseModel

    from app.llm.exceptions import LLMErrorCode, LLMProviderError
    from app.llm.provider_manager import ProviderManager
    from config.settings import Settings

    class Shape(BaseModel):
        summary: str

    manager = ProviderManager(
        Settings(_env_file=None), budget_db_path=str(tmp_path / "cases.db")
    )
    with patch.object(manager, "generate") as generate:
        for app_id in (None, "APP-UNREGISTERED"):
            with pytest.raises(LLMProviderError) as raised:
                manager.generate_structured(
                    "synthetic",
                    Shape,
                    application_id=app_id,
                    run_id="RUN-UNKNOWN",
                    require_case_scope=True,
                )
            assert raised.value.error_code is LLMErrorCode.ROUTING_UNAVAILABLE
        generate.assert_not_called()


def test_active_resume_claim_blocks_supplementary_publication(
    dossier, _isolate_phase3c
):
    from app.database.workflow_store import (
        claim_workflow_thread_for_resume,
        upsert_workflow_thread,
    )

    client, owner, _, directory, first, _ = dossier
    db = str(_isolate_phase3c["db_file"])
    upsert_workflow_thread(
        thread_id="wf-active-claim",
        case_id="synthetic-case",
        application_id=APPLICATION_ID,
        latest_run_id="synthetic-run",
        workflow_status="escalated",
        human_review_status="ADDITIONAL_INFO_REQUESTED",
        db_path=db,
    )
    claim_workflow_thread_for_resume(thread_id="wf-active-claim", db_path=db)
    response = client.post(
        UPLOAD_URL,
        headers=owner,
        files={"files": ("new.pdf", first, "application/pdf")},
    )
    assert response.status_code == 409
    assert not list_application_documents(APPLICATION_ID)
    assert not list(directory.glob("*.pdf"))


def test_recovery_serializes_with_publication(dossier, _isolate_phase3c):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    client, owner, _, directory, first, _ = dossier
    database = str(_isolate_phase3c["db_file"])
    published, release, recovery_started = Event(), Event(), Event()
    link = os.link

    def pause_publication(src, dst, **kwargs):
        link(src, dst, **kwargs)
        published.set()
        assert release.wait(timeout=10)

    def recover():
        recovery_started.set()
        integrity.recover_dossier(
            directory, APPLICATION_ID, database, actor_id="synthetic-recovery"
        )

    with (
        patch.object(route.os, "link", pause_publication),
        ThreadPoolExecutor(2) as pool,
    ):

        def send():
            return client.post(
                UPLOAD_URL,
                headers=owner,
                files={"files": ("known.pdf", first, "application/pdf")},
            )

        upload = pool.submit(send)
        try:
            assert published.wait(timeout=10)
            recovery = pool.submit(recover)
            assert recovery_started.wait(timeout=10)
            assert not recovery.done()
        finally:
            release.set()
        assert upload.result(timeout=10).status_code == 201
        recovery.result(timeout=10)
    assert (directory / "known.pdf").read_bytes() == first
    assert len(list_application_documents(APPLICATION_ID)) == 1


def test_training_cli_imports_in_fresh_process():
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    process = subprocess.run(
        [sys.executable, str(root / "scripts" / "train_risk_model.py"), "--help"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    assert "usage: train_risk_model.py" in process.stdout
