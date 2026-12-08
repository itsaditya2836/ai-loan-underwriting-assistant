"""Application Intake Persistence Module for Submitted Loan Applications.

Provides isolated SQLite storage for user-submitted applications created via
the Streamlit UI without mutating the read-only synthetic reference dataset.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.database.db import get_database_connection
from app.schemas.applicant import Applicant
from app.utils.helpers import get_logger

logger = get_logger(__name__)

_APPLICATION_EXTRA_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("submitted_by_user_id", "TEXT"),
    ("submitted_by_username", "TEXT"),
    ("submitted_by_role", "TEXT"),
)

_UPDATABLE_APPLICANT_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "age",
        "employment_type",
        "employment_years",
        "monthly_income",
        "existing_emi",
        "loan_amount",
        "loan_tenure",
        "credit_score",
        "bank_balance",
        "monthly_expenses",
        "number_of_dependents",
    }
)


class ApplicationAlreadyExistsError(ValueError):
    """Raised when create-only persistence detects an existing applicant_id."""


class ApplicationNotFoundError(LookupError):
    """Raised when an application record does not exist."""


class ApplicationOwnershipError(PermissionError):
    """Raised when a caller attempts to claim or mutate another owner's application."""


class ApplicationLockedError(RuntimeError):
    """Raised when mutating an application locked by workflow or human review state."""


def init_applications_table(*, db_path: Optional[str] = None) -> None:
    """Create the submitted_applications table and indexes if absent."""
    create_sql = """
    CREATE TABLE IF NOT EXISTS submitted_applications (
        applicant_id TEXT PRIMARY KEY NOT NULL,
        name TEXT NOT NULL,
        employment_type TEXT NOT NULL,
        loan_amount REAL NOT NULL,
        loan_tenure INTEGER NOT NULL,
        credit_score INTEGER NOT NULL,
        monthly_income REAL NOT NULL,
        application_status TEXT NOT NULL DEFAULT 'SUBMITTED',
        submission_hash TEXT NOT NULL,
        latest_run_id TEXT,
        applicant_json TEXT NOT NULL,
        uploaded_files_json TEXT NOT NULL DEFAULT '[]',
        validation_warnings_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        submitted_by_user_id TEXT,
        submitted_by_username TEXT,
        submitted_by_role TEXT
    );
    """
    idx_updated_sql = """
    CREATE INDEX IF NOT EXISTS idx_submitted_apps_updated
    ON submitted_applications (updated_at DESC);
    """
    idx_hash_sql = """
    CREATE INDEX IF NOT EXISTS idx_submitted_apps_hash
    ON submitted_applications (submission_hash);
    """
    idx_submitter_sql = """
    CREATE INDEX IF NOT EXISTS idx_submitted_apps_submitter
    ON submitted_applications (submitted_by_user_id);
    """
    with (
        get_database_connection()
        if db_path is None
        else get_database_connection(db_path=db_path)
    ) as conn:
        cursor = conn.cursor()
        cursor.execute(create_sql)
        cursor.execute("PRAGMA table_info(submitted_applications);")
        existing_cols = {row[1] for row in cursor.fetchall()}
        for col_name, col_def in _APPLICATION_EXTRA_COLUMNS:
            if col_name not in existing_cols:
                cursor.execute(
                    f"ALTER TABLE submitted_applications ADD COLUMN {col_name} {col_def};"
                )
        cursor.execute(idx_updated_sql)
        cursor.execute(idx_hash_sql)
        cursor.execute(idx_submitter_sql)


def _row_to_application_dict(row: Any) -> Dict[str, Any]:
    """Decode an sqlite3.Row from submitted_applications into a clean dict."""
    d = dict(row)
    try:
        profile = json.loads(d.get("applicant_json") or "{}")
    except Exception:
        profile = {}
    try:
        uploads = json.loads(d.get("uploaded_files_json") or "[]")
    except Exception:
        uploads = []
    try:
        warnings = json.loads(d.get("validation_warnings_json") or "[]")
    except Exception:
        warnings = []

    merged = dict(profile)
    merged.update(
        {
            "applicant_id": d["applicant_id"],
            "name": d["name"],
            "employment_type": d["employment_type"],
            "loan_amount": d["loan_amount"],
            "loan_tenure": d["loan_tenure"],
            "credit_score": d["credit_score"],
            "monthly_income": d["monthly_income"],
            "application_status": d["application_status"],
            "submission_hash": d["submission_hash"],
            "latest_run_id": d.get("latest_run_id"),
            "uploaded_files": uploads,
            "validation_warnings": warnings,
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
            "submitted_by_user_id": d.get("submitted_by_user_id"),
            "submitted_by_username": d.get("submitted_by_username"),
            "submitted_by_role": d.get("submitted_by_role"),
            "source": "submitted",
        }
    )
    return merged


def _check_application_lock_reason(
    conn: sqlite3.Connection, row_dict: Dict[str, Any]
) -> Optional[str]:
    """Return a non-empty lock reason if workflow or review state freezes profile edits."""
    applicant_id = str(row_dict["applicant_id"])
    if row_dict.get("latest_run_id"):
        return f"Application '{applicant_id}' is locked by existing underwriting run '{row_dict['latest_run_id']}'."

    app_status = str(row_dict.get("application_status") or "SUBMITTED").upper()
    if app_status not in ("SUBMITTED", "DRAFT"):
        return f"Application '{applicant_id}' is locked in status '{app_status}'."

    cur = conn.cursor()
    cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name IN ('workflow_threads', 'underwriting_runs', 'human_review_events');"
    )
    present_tables = {str(r[0]) for r in cur.fetchall()}

    if "workflow_threads" in present_tables:
        cur.execute(
            "SELECT thread_id, workflow_status FROM workflow_threads WHERE application_id = ? LIMIT 1;",
            (applicant_id,),
        )
        wf_row = cur.fetchone()
        if wf_row is not None:
            return (
                f"Application '{applicant_id}' is locked by workflow thread "
                f"'{wf_row['thread_id']}' (status={wf_row['workflow_status']})."
            )

    if "underwriting_runs" in present_tables:
        cur.execute(
            "SELECT run_id FROM underwriting_runs WHERE application_id = ? LIMIT 1;",
            (applicant_id,),
        )
        run_row = cur.fetchone()
        if run_row is not None:
            return f"Application '{applicant_id}' is locked by audit run '{run_row['run_id']}'."

    if "human_review_events" in present_tables:
        cur.execute(
            "SELECT review_id FROM human_review_events WHERE application_id = ? LIMIT 1;",
            (applicant_id,),
        )
        rev_row = cur.fetchone()
        if rev_row is not None:
            return f"Application '{applicant_id}' is locked by human review '{rev_row['review_id']}'."

    return None


def _build_insert_params(
    applicant: Applicant,
    *,
    uploaded_files_meta: Optional[List[Dict[str, Any]]],
    submission_hash: str,
    application_status: str,
    latest_run_id: Optional[str],
    validation_warnings: Optional[List[str]],
    created_at: str,
    updated_at: str,
    submitted_by_user_id: Optional[str],
    submitted_by_username: Optional[str],
    submitted_by_role: Optional[str],
) -> Tuple[Any, ...]:
    return (
        applicant.applicant_id,
        applicant.name,
        str(applicant.employment_type),
        float(applicant.loan_amount),
        int(applicant.loan_tenure),
        int(applicant.credit_score),
        float(applicant.monthly_income),
        application_status,
        submission_hash,
        latest_run_id,
        json.dumps(applicant.model_dump(), sort_keys=True),
        json.dumps(uploaded_files_meta or [], sort_keys=True),
        json.dumps(validation_warnings or [], sort_keys=True),
        created_at,
        updated_at,
        submitted_by_user_id,
        submitted_by_username,
        submitted_by_role,
    )


def create_submitted_application(
    applicant: Applicant,
    uploaded_files_meta: Optional[List[Dict[str, Any]]] = None,
    submission_hash: str = "",
    application_status: str = "SUBMITTED",
    latest_run_id: Optional[str] = None,
    validation_warnings: Optional[List[str]] = None,
    submitted_by_user_id: Optional[str] = None,
    submitted_by_username: Optional[str] = None,
    submitted_by_role: Optional[str] = None,
    *,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically insert a new submitted application; reject existing applicant_id with conflict."""
    init_applications_table(db_path=db_path)
    now_utc = datetime.now(timezone.utc).isoformat()
    insert_sql = """
    INSERT INTO submitted_applications (
        applicant_id,
        name,
        employment_type,
        loan_amount,
        loan_tenure,
        credit_score,
        monthly_income,
        application_status,
        submission_hash,
        latest_run_id,
        applicant_json,
        uploaded_files_json,
        validation_warnings_json,
        created_at,
        updated_at,
        submitted_by_user_id,
        submitted_by_username,
        submitted_by_role
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
    """
    params = _build_insert_params(
        applicant,
        uploaded_files_meta=uploaded_files_meta,
        submission_hash=submission_hash,
        application_status=application_status,
        latest_run_id=latest_run_id,
        validation_warnings=validation_warnings,
        created_at=now_utc,
        updated_at=now_utc,
        submitted_by_user_id=submitted_by_user_id,
        submitted_by_username=submitted_by_username,
        submitted_by_role=submitted_by_role,
    )
    try:
        with (
            get_database_connection()
            if db_path is None
            else get_database_connection(db_path=db_path)
        ) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(insert_sql, params)
    except sqlite3.IntegrityError as exc:
        raise ApplicationAlreadyExistsError(
            f"Submitted application '{applicant.applicant_id}' already exists."
        ) from exc

    logger.info(
        "Created submitted application '%s' (owner=%s, status=%s).",
        applicant.applicant_id,
        submitted_by_user_id,
        application_status,
    )
    saved = get_submitted_application(applicant.applicant_id, db_path=db_path)
    assert saved is not None
    return saved


def update_submitted_application(
    applicant_id: str,
    updates: Dict[str, Any],
    *,
    actor_user_id: Optional[str] = None,
    allow_non_owner: bool = False,
    allow_locked: bool = False,
    validation_warnings: Optional[List[str]] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Update mutable profile fields for an owned, unlocked submitted application."""
    from app.database.workflow_store import (
        WorkflowThreadConflictError,
        lock_workflow_start,
        resolve_sqlite_db_path,
    )

    disallowed = sorted(set(updates.keys()) - _UPDATABLE_APPLICANT_FIELDS)
    if disallowed:
        raise ValueError(
            f"Unsupported or immutable fields cannot be updated: {', '.join(disallowed)}."
        )

    init_applications_table(db_path=db_path)
    now_utc = datetime.now(timezone.utc).isoformat()
    with (
        ExitStack() as locks,
        (
            get_database_connection()
            if db_path is None
            else get_database_connection(db_path=db_path)
        ) as conn,
    ):
        conn.execute("BEGIN IMMEDIATE;")
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM submitted_applications WHERE applicant_id = ?;",
            (applicant_id,),
        )
        row = cursor.fetchone()
        if row is None:
            raise ApplicationNotFoundError(
                f"Submitted application '{applicant_id}' not found."
            )

        existing = _row_to_application_dict(row)
        owner_id = existing.get("submitted_by_user_id")
        if not allow_non_owner and (
            not actor_user_id or not owner_id or owner_id != actor_user_id
        ):
            raise ApplicationOwnershipError(
                f"Actor '{actor_user_id}' is not authorized to update application '{applicant_id}'."
            )

        if not allow_locked:
            try:
                locks.enter_context(
                    lock_workflow_start(
                        db_path or resolve_sqlite_db_path(), applicant_id
                    )
                )
            except WorkflowThreadConflictError as exc:
                raise ApplicationLockedError(str(exc)) from exc
            lock_reason = _check_application_lock_reason(conn, existing)
            if lock_reason:
                raise ApplicationLockedError(lock_reason)

        try:
            current_profile = json.loads(row["applicant_json"] or "{}")
        except Exception:
            current_profile = {}
        merged_profile = dict(current_profile)
        merged_profile["applicant_id"] = applicant_id
        for key, value in updates.items():
            merged_profile[key] = value
        validated_applicant = Applicant.model_validate(merged_profile)

        warnings_json = (
            json.dumps(validation_warnings, sort_keys=True)
            if validation_warnings is not None
            else row["validation_warnings_json"]
        )
        cursor.execute(
            """
            UPDATE submitted_applications
            SET name = ?,
                employment_type = ?,
                loan_amount = ?,
                loan_tenure = ?,
                credit_score = ?,
                monthly_income = ?,
                applicant_json = ?,
                validation_warnings_json = ?,
                updated_at = ?
            WHERE applicant_id = ?;
            """,
            (
                validated_applicant.name,
                str(validated_applicant.employment_type),
                float(validated_applicant.loan_amount),
                int(validated_applicant.loan_tenure),
                int(validated_applicant.credit_score),
                float(validated_applicant.monthly_income),
                json.dumps(validated_applicant.model_dump(), sort_keys=True),
                warnings_json,
                now_utc,
                applicant_id,
            ),
        )

    logger.info(
        "Updated submitted application '%s' by actor '%s'.",
        applicant_id,
        actor_user_id,
    )
    updated = get_submitted_application(applicant_id, db_path=db_path)
    assert updated is not None
    return updated


def save_submitted_application(
    applicant: Applicant,
    uploaded_files_meta: Optional[List[Dict[str, Any]]] = None,
    submission_hash: str = "",
    application_status: str = "SUBMITTED",
    latest_run_id: Optional[str] = None,
    validation_warnings: Optional[List[str]] = None,
    submitted_by_user_id: Optional[str] = None,
    submitted_by_username: Optional[str] = None,
    submitted_by_role: Optional[str] = None,
) -> Dict[str, Any]:
    """Insert or update a persisted applicant submission while preserving existing ownership."""
    init_applications_table()
    now_utc = datetime.now(timezone.utc).isoformat()
    existing = get_submitted_application(applicant.applicant_id)
    if existing is not None:
        existing_owner = existing.get("submitted_by_user_id")
        if (
            existing_owner
            and submitted_by_user_id
            and existing_owner != submitted_by_user_id
        ):
            raise ApplicationOwnershipError(
                f"Submitted application '{applicant.applicant_id}' is owned by another user and cannot be reassigned."
            )
    created_at = existing["created_at"] if existing else now_utc
    effective_uploads = (
        existing.get("uploaded_files", [])
        if (existing is not None and uploaded_files_meta is None)
        else (uploaded_files_meta or [])
    )

    upsert_sql = """
    INSERT INTO submitted_applications (
        applicant_id,
        name,
        employment_type,
        loan_amount,
        loan_tenure,
        credit_score,
        monthly_income,
        application_status,
        submission_hash,
        latest_run_id,
        applicant_json,
        uploaded_files_json,
        validation_warnings_json,
        created_at,
        updated_at,
        submitted_by_user_id,
        submitted_by_username,
        submitted_by_role
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(applicant_id) DO UPDATE SET
        name = excluded.name,
        employment_type = excluded.employment_type,
        loan_amount = excluded.loan_amount,
        loan_tenure = excluded.loan_tenure,
        credit_score = excluded.credit_score,
        monthly_income = excluded.monthly_income,
        application_status = excluded.application_status,
        submission_hash = excluded.submission_hash,
        latest_run_id = COALESCE(excluded.latest_run_id, submitted_applications.latest_run_id),
        applicant_json = excluded.applicant_json,
        uploaded_files_json = excluded.uploaded_files_json,
        validation_warnings_json = excluded.validation_warnings_json,
        updated_at = excluded.updated_at,
        submitted_by_user_id = COALESCE(submitted_applications.submitted_by_user_id, excluded.submitted_by_user_id),
        submitted_by_username = COALESCE(submitted_applications.submitted_by_username, excluded.submitted_by_username),
        submitted_by_role = COALESCE(submitted_applications.submitted_by_role, excluded.submitted_by_role);
    """
    params = _build_insert_params(
        applicant,
        uploaded_files_meta=effective_uploads,
        submission_hash=submission_hash,
        application_status=application_status,
        latest_run_id=latest_run_id,
        validation_warnings=validation_warnings,
        created_at=created_at,
        updated_at=now_utc,
        submitted_by_user_id=submitted_by_user_id,
        submitted_by_username=submitted_by_username,
        submitted_by_role=submitted_by_role,
    )
    with get_database_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(upsert_sql, params)

    logger.info(
        "Persisted submitted application '%s' (status=%s).",
        applicant.applicant_id,
        application_status,
    )
    saved = get_submitted_application(applicant.applicant_id)
    assert saved is not None
    return saved


def get_submitted_application(
    applicant_id: str, *, db_path: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Fetch a single submitted application record by applicant_id."""
    init_applications_table(db_path=db_path)
    with (
        get_database_connection()
        if db_path is None
        else get_database_connection(db_path=db_path)
    ) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM submitted_applications WHERE applicant_id = ?;",
            (applicant_id,),
        )
        row = cursor.fetchone()
        return _row_to_application_dict(row) if row else None


def list_submitted_applications(
    limit: int = 500,
    submitted_by_user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """List submitted application records ordered by most recently updated."""
    init_applications_table()
    query = "SELECT * FROM submitted_applications WHERE 1=1"
    params: List[Any] = []
    if submitted_by_user_id:
        query += " AND submitted_by_user_id = ?"
        params.append(submitted_by_user_id)
    query += " ORDER BY updated_at DESC LIMIT ?;"
    params.append(limit)
    with get_database_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(query, params)
        return [_row_to_application_dict(r) for r in cursor.fetchall()]


def find_duplicate_submission(submission_hash: str) -> Optional[Dict[str, Any]]:
    """Return an existing application matching the given exact submission fingerprint."""
    if not submission_hash:
        return None
    init_applications_table()
    with get_database_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM submitted_applications WHERE submission_hash = ? LIMIT 1;",
            (submission_hash,),
        )
        row = cursor.fetchone()
        return _row_to_application_dict(row) if row else None


def count_submitted_applications() -> int:
    """Count total unique submitted application records in SQLite."""
    init_applications_table()
    with get_database_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM submitted_applications;")
        return int(cursor.fetchone()[0])


__all__ = [
    "ApplicationAlreadyExistsError",
    "ApplicationLockedError",
    "ApplicationNotFoundError",
    "ApplicationOwnershipError",
    "count_submitted_applications",
    "create_submitted_application",
    "find_duplicate_submission",
    "get_submitted_application",
    "init_applications_table",
    "list_submitted_applications",
    "save_submitted_application",
    "update_submitted_application",
]
