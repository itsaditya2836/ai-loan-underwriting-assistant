"""Durable reconciliation milestones and exclusive worker ownership."""

import fcntl
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.auth.models import Role
from app.auth.permissions import Permission, check_permission
from app.database.workflow_store import (
    WorkflowThreadConflictError,
    claim_workflow_thread_for_resume,
    init_phase2d_tables,
    open_sqlite_connection,
    record_document_conflict_supersession,
    run_begin_immediate,
    save_agent_execution_audit,
)
from app.schemas.agent_contracts import AgentLifecycleStatus
from app.schemas.persistence import AgentExecutionAuditRecord


class ReconciliationAuthorityError(PermissionError):
    """The recorded Checker or current recovery actor cannot authorize progression."""


@contextmanager
def lock_reconciliation(db_path: str, application_id: str):
    """Hold a non-expiring cross-process claim that the kernel releases at exit."""
    if db_path == ":memory:":
        raise WorkflowThreadConflictError("Reconciliation requires persistent storage.")
    db = Path(db_path).resolve()
    key = hashlib.sha256(application_id.encode()).hexdigest()
    name = db.with_name(f".{db.name}.reconciliation-{key}.lock")
    fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorkflowThreadConflictError(
                "Document reconciliation already has an active worker."
            ) from exc
        yield
    finally:
        os.close(fd)


def get_matching_reconciliation(db_path: str, request_key: str):
    init_phase2d_tables(db_path=db_path)
    conn = open_sqlite_connection(db_path)
    try:
        return conn.execute(
            "SELECT operation_id, stage FROM document_reconciliations WHERE request_key = ?",
            (request_key,),
        ).fetchone()
    finally:
        conn.close()


def validate_reconciliation_authority(
    connection: sqlite3.Connection, entry: dict, recovery_user_id: str
) -> None:
    """Recheck stored reviewer and current actor against current case ownership."""
    original = entry["reviewer_user_id"]
    for user_id in {original, recovery_user_id}:
        user = connection.execute(
            "SELECT role, is_active, is_locked FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if (
            user is None
            or not user["is_active"]
            or user["is_locked"]
            or not any(
                role.value == user["role"]
                and check_permission(role, Permission.REVIEW_SUBMIT_DECISION)
                for role in Role
            )
            or (user_id == original and user["role"] != entry["reviewer_role"])
        ):
            raise ReconciliationAuthorityError(
                "An authorized reconciliation reviewer is required."
            )
    thread = connection.execute(
        "SELECT application_id, initiated_by_user_id FROM workflow_threads WHERE thread_id = ?",
        (entry["thread_id"],),
    ).fetchone()
    if thread is None or thread["application_id"] != entry["application_id"]:
        raise WorkflowThreadConflictError("Reconciliation thread ownership changed.")
    tables = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'submitted_applications'"
    ).fetchone()
    submitter = (
        connection.execute(
            "SELECT submitted_by_user_id FROM submitted_applications WHERE applicant_id = ?",
            (entry["application_id"],),
        ).fetchone()
        if tables
        else None
    )
    owners = {thread["initiated_by_user_id"]}
    if submitter is not None:
        owners.add(submitter["submitted_by_user_id"])
    if owners & {original, recovery_user_id}:
        raise ReconciliationAuthorityError(
            "Maker-Checker requires an independent reviewer."
        )


def validate_reconciliation_documents(connection: sqlite3.Connection, entry: dict):
    for name in ("superseded", "corrective"):
        row = connection.execute(
            """SELECT document_record_id, sha256, processing_status FROM application_documents
            WHERE application_id = ? AND filename = ?""",
            (entry["application_id"], entry[f"{name}_filename"]),
        ).fetchone()
        if (
            row is None
            or row["document_record_id"] != entry[f"{name}_document_record_id"]
            or row["sha256"] != entry[f"{name}_sha256"]
            or (name == "corrective" and row["processing_status"] != "PROCESSED")
        ):
            raise WorkflowThreadConflictError("Reconciliation evidence changed.")


def prepare_reconciliation(
    db_path: str, operation: dict, expected_run_id: str, expected_review: str
):
    payload = operation["payload"]
    entry = payload["resolution_entry"]

    def prepare(conn):
        claim = claim_workflow_thread_for_resume(
            thread_id=entry["thread_id"],
            expected_human_review_status=expected_review,
            db_path=db_path,
            connection=conn,
        )
        if claim is None or claim["latest_run_id"] != expected_run_id:
            raise WorkflowThreadConflictError(
                "Reconciliation checkpoint changed before authorization."
            )
        unrelated_active = conn.execute(
            """SELECT 1 FROM workflow_threads WHERE application_id = ? AND thread_id <> ?
            AND workflow_status IN ('created', 'evaluating', 'running', 'resuming',
            'recovering', 'reprocessing', 'correcting', 'intake_complete', 'partial_complete')
            LIMIT 1""",
            (entry["application_id"], entry["thread_id"]),
        ).fetchone()
        if unrelated_active:
            raise WorkflowThreadConflictError(
                "Another workflow is active for this dossier."
            )
        validate_reconciliation_authority(conn, entry, entry["reviewer_user_id"])
        validate_reconciliation_documents(conn, entry)
        conn.execute(
            "UPDATE workflow_threads SET interrupt_reason = ? WHERE thread_id = ?",
            (
                "Pending document reconciliation. Authorized Checker recovery is available.",
                entry["thread_id"],
            ),
        )
        conn.execute(
            """INSERT INTO document_reconciliations (
                operation_id, application_id, thread_id, request_key, anchor_checkpoint_id,
                anchor_interrupt_id, payload_json, stage
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PREPARED')""",
            (
                operation["operation_id"],
                entry["application_id"],
                entry["thread_id"],
                operation["request_key"],
                operation["anchor_checkpoint_id"],
                operation["anchor_interrupt_id"],
                json.dumps(payload, sort_keys=True),
            ),
        )

    run_begin_immediate(db_path, prepare)


def begin_reconciliation_dispatch(
    db_path: str, operation: dict, actor_id: str, *, recovering: bool
):
    def advance(conn):
        entry = operation["payload"]["resolution_entry"]
        validate_reconciliation_authority(conn, entry, actor_id)
        validate_reconciliation_documents(conn, entry)
        stage = "RECOVERING" if recovering else "ADVANCING"
        changed = conn.execute(
            "UPDATE document_reconciliations SET stage = ? WHERE operation_id = ? AND stage <> 'COMPLETE'",
            (stage, operation["operation_id"]),
        )
        if changed.rowcount != 1:
            raise WorkflowThreadConflictError(
                "Reconciliation operation is no longer pending."
            )

    run_begin_immediate(db_path, advance)


def complete_reconciliation(
    db_path: str, operation: dict, actor_id: str, checkpoint_id: str, persist_state
):
    entry = operation["payload"]["resolution_entry"]

    def complete(conn):
        validate_reconciliation_authority(conn, entry, actor_id)
        validate_reconciliation_documents(conn, entry)
        updated = conn.execute(
            """UPDATE document_reconciliations SET stage = 'COMPLETE', checkpoint_id = ?
            WHERE operation_id = ? AND stage IN ('ADVANCING', 'RECOVERING')""",
            (checkpoint_id, operation["operation_id"]),
        )
        if updated.rowcount != 1:
            raise WorkflowThreadConflictError(
                "Reconciliation operation is no longer pending."
            )
        record_document_conflict_supersession(
            application_id=entry["application_id"],
            superseded_filename=entry["superseded_filename"],
            corrective_filename=entry["corrective_filename"],
            reconciled_fields=entry["reconciled_fields"],
            reviewer_user_id=entry["reviewer_user_id"],
            reviewer_username=entry["reviewer_username"],
            reviewer_role=entry["reviewer_role"],
            reason=entry["reason"],
            superseded_at=entry["timestamp"],
            db_path=db_path,
            connection=conn,
        )
        save_agent_execution_audit(
            AgentExecutionAuditRecord(
                execution_id=operation["operation_id"],
                case_id=entry["case_id"],
                application_id=entry["application_id"],
                run_id=entry["run_id"],
                thread_id=entry["thread_id"],
                node_name="conflict_reconciliation",
                agent_id="conflict_reconciliation",
                attempt_number=1,
                status=AgentLifecycleStatus.COMPLETED.value,
                routing_decision=json.dumps(entry, sort_keys=True),
            ),
            connection=conn,
        )
        persist_state(conn)

    run_begin_immediate(db_path, complete)
