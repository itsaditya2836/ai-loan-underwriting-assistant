"""Upload integrity through FastAPI with isolated PDFs, manifest, and checkpoints."""

from __future__ import annotations

import hashlib
import multiprocessing
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.api.routes import documents as documents_route
from app.database.workflow_store import (
    get_agent_execution_audit_history,
    list_application_documents,
)
from tests.test_phase3c_remediation import (
    _applicant_payload,
    _create_pdf,
    _hdr,
    _seed_users_and_login,
)
from tests.test_phase3c_remediation import _isolate_phase3c as _isolate_phase3c

APPLICATION_ID = "APP-DOC-INTEGRITY"
UPLOAD_URL = f"/api/v1/applicants/{APPLICATION_ID}/documents"


def _upload(client, headers, *files):
    return client.post(
        UPLOAD_URL,
        headers=headers,
        files=[
            ("files", (filename, payload, "application/pdf"))
            for filename, payload in files
        ],
    )


@pytest.fixture
def dossier(_isolate_phase3c, tmp_path: Path):
    client = TestClient(create_app(), raise_server_exceptions=False)
    tokens = _seed_users_and_login(client)
    owner = _hdr(tokens["lo1"])
    response = client.post(
        "/api/v1/applicants", json=_applicant_payload(APPLICATION_ID), headers=owner
    )
    assert response.status_code == 201, response.text
    directory = _isolate_phase3c["docs_dir"] / APPLICATION_ID
    first = _create_pdf(
        tmp_path / "source_1.pdf", ["Original synthetic evidence"]
    ).read_bytes()
    second = _create_pdf(
        tmp_path / "source_2.pdf", ["Correction with distinct bytes"]
    ).read_bytes()
    return client, owner, _hdr(tokens["uw1"]), directory, first, second


def _manifest():
    return {row["filename"]: row for row in list_application_documents(APPLICATION_ID)}


def _upload_audits():
    return [
        row
        for row in get_agent_execution_audit_history(application_id=APPLICATION_ID)
        if row["node_name"] == "supplementary_document_upload"
    ]


def _assert_evidence(directory, expected):
    manifest = _manifest()
    assert set(manifest) == set(expected)
    assert {
        path.name for path in directory.iterdir() if not path.name.startswith(".")
    } == set(expected)
    for filename, data in expected.items():
        assert (directory / filename).read_bytes() == data
        assert manifest[filename]["sha256"] == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("identical", [False, True])
def test_original_filename_is_immutable_and_renamed_duplicate_is_reported(
    dossier, identical
):
    client, owner, _, directory, first, second = dossier
    assert _upload(client, owner, ("pay slip.pdf", first)).status_code == 201
    original_row = _manifest()["pay_slip.pdf"]
    audit_before = _upload_audits()

    response = _upload(client, owner, ("pay_slip.pdf", first if identical else second))
    assert response.status_code == 409
    assert response.json()["detail"]["error_code"] == "DOCUMENT_FILENAME_CONFLICT"
    assert "different filename" in response.json()["detail"]["message"]
    _assert_evidence(directory, {"pay_slip.pdf": first})
    assert _manifest()["pay_slip.pdf"] == original_row
    assert _upload_audits() == audit_before

    duplicate = _upload(client, owner, ("copy.pdf", first))
    assert duplicate.status_code == 201
    assert duplicate.json()["files"][0]["duplicate_of"] == "pay_slip.pdf"
    _assert_evidence(directory, {"pay_slip.pdf": first, "copy.pdf": first})


@pytest.mark.parametrize("manifest_only", [False, True])
def test_mixed_batch_collision_leaves_existing_evidence_and_manifest_unchanged(
    dossier, manifest_only
):
    client, owner, _, directory, first, second = dossier
    assert _upload(client, owner, ("existing.pdf", first)).status_code == 201
    original_manifest = _manifest()
    if manifest_only:
        (directory / "existing.pdf").unlink()

    response = _upload(client, owner, ("new.pdf", second), ("existing.pdf", second))
    assert response.status_code == 409
    assert _manifest() == original_manifest
    assert not (directory / "new.pdf").exists()
    if manifest_only:
        assert not (directory / "existing.pdf").exists()
    else:
        _assert_evidence(directory, {"existing.pdf": first})


def test_untracked_pdf_also_blocks_overwrite(dossier):
    client, owner, _, directory, first, second = dossier
    directory.mkdir()
    path = directory / "imported.pdf"
    path.write_bytes(first)
    assert _upload(client, owner, ("imported.pdf", second)).status_code == 409
    assert path.read_bytes() == first
    assert _manifest() == {}


def _upload_worker(headers, original_name, data, barrier, results):
    commit_batch = documents_route._commit_upload_batch

    def synchronized_commit(*args, **kwargs):
        barrier.wait(timeout=25)
        return commit_batch(*args, **kwargs)

    with patch.object(documents_route, "_commit_upload_batch", synchronized_commit):
        with TestClient(create_app(), raise_server_exceptions=False) as client:
            result = _upload(client, headers, (original_name, data))
            results.put((original_name, result.status_code, result.json()))


def test_concurrent_normalized_collision_across_worker_processes(dossier):
    _, owner, _, directory, first, second = dossier
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    results = context.Queue()
    contenders = {"pay slip.pdf": first, "pay_slip.pdf": second}
    processes = [
        context.Process(
            target=_upload_worker, args=(owner, name, data, barrier, results)
        )
        for name, data in contenders.items()
    ]
    try:
        for process in processes:
            process.start()
        received = [results.get(timeout=40) for _ in processes]
        for process in processes:
            process.join(timeout=15)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        results.close()

    assert sorted(code for _, code, _ in received) == [201, 409], received
    winner = next(name for name, code, _ in received if code == 201)
    conflict = next(body for _, code, body in received if code == 409)
    assert conflict["detail"]["error_code"] == "DOCUMENT_FILENAME_CONFLICT"
    _assert_evidence(directory, {"pay_slip.pdf": contenders[winner]})


def test_concurrent_distinct_filenames_both_commit(dossier, monkeypatch):
    client, owner, _, directory, first, second = dossier
    commit_batch = documents_route._commit_upload_batch
    barrier = Barrier(2)

    def synchronized_commit(*args, **kwargs):
        barrier.wait(timeout=15)
        return commit_batch(*args, **kwargs)

    monkeypatch.setattr(documents_route, "_commit_upload_batch", synchronized_commit)
    with ThreadPoolExecutor(max_workers=2) as pool:
        uploads = [
            pool.submit(_upload, client, owner, ("one.pdf", first)),
            pool.submit(_upload, client, owner, ("two.pdf", second)),
        ]
        responses = [upload.result(timeout=20) for upload in uploads]
    assert all(response.status_code == 201 for response in responses)
    _assert_evidence(directory, {"one.pdf": first, "two.pdf": second})


@pytest.mark.parametrize("fault", ["manifest", "publication", "link_collision"])
def test_batch_rolls_back_on_intermediate_failure(dossier, monkeypatch, fault):
    client, owner, _, directory, first, second = dossier
    assert _upload(client, owner, ("original.pdf", first)).status_code == 201
    original_row = _manifest()["original.pdf"]
    original_upsert = documents_route.upsert_application_document
    original_link = os.link
    calls = []

    def insert_document(**kwargs):
        calls.append(kwargs["filename"])
        if kwargs["filename"] == "two.pdf":
            raise sqlite3.OperationalError("/private/test/internal manifest error")
        return original_upsert(**kwargs)

    def publish_document(source, destination, **link_options):
        calls.append(Path(destination).name)
        if Path(destination).name == "two.pdf":
            if fault == "link_collision":
                # Another writer owns the successful link which the batch may not remove.
                original_link(directory / "original.pdf", destination, **link_options)
                raise FileExistsError(destination)
            raise OSError("/private/test/internal link error")
        return original_link(source, destination, **link_options)

    if fault == "manifest":
        monkeypatch.setattr(
            documents_route, "upsert_application_document", insert_document
        )
    else:
        monkeypatch.setattr(documents_route.os, "link", publish_document)

    response = _upload(client, owner, ("one.pdf", second), ("two.pdf", second))
    assert calls == ["one.pdf", "two.pdf"]
    assert response.status_code == (409 if fault == "link_collision" else 500)
    assert "/private/test" not in response.text
    if fault == "link_collision":
        assert (directory / "two.pdf").read_bytes() == first
        assert "two.pdf" not in _manifest()
        (directory / "two.pdf").unlink()
    _assert_evidence(directory, {"original.pdf": first})
    assert _manifest()["original.pdf"] == original_row


@pytest.mark.parametrize("fault", ["audit", "commit", "commit_acknowledgement"])
def test_supplementary_upload_manifest_and_audit_share_commit(
    dossier, monkeypatch, fault
):
    client, owner, underwriter, directory, first, second = dossier
    assert _upload(client, owner, ("original.pdf", first)).status_code == 201
    thread_id = "wf-upload-integrity"
    started = client.post(
        f"/api/v1/workflows/applications/{APPLICATION_ID}/start",
        json={"thread_id": thread_id},
        headers=owner,
    )
    assert started.status_code == 201, started.text
    escalated = client.post(
        f"/api/v1/workflows/threads/{thread_id}/resume",
        json={
            "action": "REQUEST_ADDITIONAL_INFO",
            "decision_reason": "Need additional salary evidence.",
            "additional_info_request": "Provide a recent salary slip.",
            "confirmed": True,
        },
        headers=underwriter,
    )
    assert escalated.status_code == 200, escalated.text
    before = _manifest()
    original_save_audit = documents_route.save_agent_execution_audit
    original_open = documents_route.open_sqlite_connection

    def fail_audit(record, **kwargs):
        original_save_audit(record, **kwargs)
        if record.status == "COMPLETED":
            raise sqlite3.OperationalError("/private/test/internal audit error")

    class CommitFault:
        def __init__(self, db_path):
            self.connection = original_open(db_path)

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, statement, *args):
            if statement == "COMMIT;":
                if fault == "commit_acknowledgement":
                    self.connection.execute(statement, *args)
                raise sqlite3.OperationalError("/private/test/internal commit error")
            return self.connection.execute(statement, *args)

    if fault == "audit":
        monkeypatch.setattr(documents_route, "save_agent_execution_audit", fail_audit)
    else:
        monkeypatch.setattr(documents_route, "open_sqlite_connection", CommitFault)

    response = _upload(client, owner, ("correction.pdf", second), ("copy.pdf", second))
    assert "/private/test" not in response.text
    audit_statuses = [row["status"] for row in _upload_audits()]
    if fault == "commit_acknowledgement":
        assert response.status_code == 201, response.text
        assert audit_statuses == ["COMPLETED"]
        _assert_evidence(
            directory,
            {"original.pdf": first, "correction.pdf": second, "copy.pdf": second},
        )
    else:
        assert response.status_code == 500, response.text
        assert audit_statuses == ["FAILED"]
        _assert_evidence(directory, {"original.pdf": first})
        assert _manifest() == before
