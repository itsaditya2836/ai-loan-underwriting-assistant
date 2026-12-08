"""Application document ledger: uploads, supersession and processing marks (split from workflow_store, audit F-22)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import (
    Any,
    Dict,
    List,
    Optional,
)

# Shared primitives stay in workflow_store; imported as a module so either
# module can be imported first without a circular-import failure.
from app.database import workflow_store as _ws  # noqa: E402
from app.database.llm_budget_store import (  # noqa: F401  (re-exported, audit F-22)
    _row_to_budget_record,
    get_case_budget_summary,
    mark_abandoned_reservations,
    reserve_llm_budget,
    settle_llm_budget,
)
from app.document_processing.security import sanitize_processing_error
from app.utils.helpers import get_logger
from config.settings import Settings

logger = get_logger("app.database.workflow_store")


def upsert_application_document(
    *,
    application_id: str,
    filename: str,
    file_path: str,
    sha256: str,
    size_bytes: int,
    origin_type: str = "ORIGINAL",
    document_type: Optional[str] = None,
    classification_status: Optional[str] = None,
    classification_confidence: float = 0.0,
    processing_status: str = "UPLOADED",
    processing_error: Optional[str] = None,
    uploaded_by_user_id: Optional[str] = None,
    uploaded_by_username: Optional[str] = None,
    uploaded_by_role: Optional[str] = None,
    source_thread_id: Optional[str] = None,
    source_review_id: Optional[str] = None,
    incorporated_in_run_id: Optional[str] = None,
    incorporated_in_thread_id: Optional[str] = None,
    incorporated_at: Optional[str] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
    connection: Optional[sqlite3.Connection] = None,
    insert_only: bool = False,
) -> Dict[str, Any]:
    """Insert or update persisted document manifest metadata cleanly under SQLite lock."""
    now_iso = datetime.now(timezone.utc).isoformat()
    clean_app = str(application_id or "").strip()
    clean_name = str(filename or "").strip()
    clean_origin = str(origin_type or "ORIGINAL").strip().upper() or "ORIGINAL"
    clean_proc = str(processing_status or "UPLOADED").strip().upper() or "UPLOADED"
    clean_proc_err = (
        sanitize_processing_error(
            processing_error,
            filename=clean_name,
            known_paths=[file_path] if file_path else None,
        )
        if processing_error
        else None
    )

    def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
        existing = conn.execute(
            "SELECT * FROM application_documents WHERE application_id = ? AND filename = ?;",
            (clean_app, clean_name),
        ).fetchone()
        if existing is not None:
            if insert_only or (
                existing["sha256"],
                existing["size_bytes"],
                existing["file_path"],
            ) != (sha256, int(size_bytes), file_path):
                raise _ws.ApplicationDocumentConflictError(clean_name)
            rec_id = str(existing["document_record_id"])
            conn.execute(
                """
                UPDATE application_documents
                SET file_path = ?,
                    sha256 = ?,
                    size_bytes = ?,
                    origin_type = COALESCE(?, origin_type),
                    document_type = COALESCE(?, document_type),
                    classification_status = COALESCE(?, classification_status),
                    classification_confidence = COALESCE(?, classification_confidence),
                    processing_status = ?,
                    processing_error = ?,
                    uploaded_by_user_id = COALESCE(?, uploaded_by_user_id),
                    uploaded_by_username = COALESCE(?, uploaded_by_username),
                    uploaded_by_role = COALESCE(?, uploaded_by_role),
                    source_thread_id = COALESCE(?, source_thread_id),
                    source_review_id = COALESCE(?, source_review_id),
                    incorporated_in_run_id = COALESCE(?, incorporated_in_run_id),
                    incorporated_in_thread_id = COALESCE(?, incorporated_in_thread_id),
                    incorporated_at = COALESCE(?, incorporated_at),
                    updated_at = ?
                WHERE document_record_id = ?;
                """,
                (
                    file_path,
                    sha256,
                    int(size_bytes),
                    clean_origin if origin_type else None,
                    document_type,
                    classification_status,
                    float(classification_confidence),
                    clean_proc,
                    clean_proc_err,
                    _ws._clean_optional_ownership_str(uploaded_by_user_id),
                    _ws._clean_optional_ownership_str(uploaded_by_username),
                    _ws._clean_optional_ownership_str(uploaded_by_role),
                    source_thread_id,
                    source_review_id,
                    incorporated_in_run_id,
                    incorporated_in_thread_id,
                    incorporated_at,
                    now_iso,
                    rec_id,
                ),
            )
        else:
            rec_id = f"DOCREC-{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO application_documents (
                    document_record_id, application_id, filename, file_path, sha256, size_bytes,
                    origin_type, document_type, classification_status, classification_confidence,
                    processing_status, processing_error, uploaded_by_user_id,
                    uploaded_by_username, uploaded_by_role, source_thread_id, source_review_id,
                    incorporated_in_run_id, incorporated_in_thread_id, incorporated_at,
                    uploaded_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    rec_id,
                    clean_app,
                    clean_name,
                    file_path,
                    sha256,
                    int(size_bytes),
                    clean_origin,
                    document_type,
                    classification_status or "PENDING",
                    float(classification_confidence),
                    clean_proc,
                    clean_proc_err,
                    _ws._clean_optional_ownership_str(uploaded_by_user_id),
                    _ws._clean_optional_ownership_str(uploaded_by_username),
                    _ws._clean_optional_ownership_str(uploaded_by_role),
                    source_thread_id,
                    source_review_id,
                    incorporated_in_run_id,
                    incorporated_in_thread_id,
                    incorporated_at,
                    now_iso,
                    now_iso,
                ),
            )
        row = conn.execute(
            "SELECT * FROM application_documents WHERE document_record_id = ?;",
            (rec_id,),
        ).fetchone()
        return dict(row) if row is not None else {}

    if connection is None:
        return _ws.run_begin_immediate(
            db_path or _ws.resolve_sqlite_db_path(settings=settings), _op
        )
    return _op(connection)


def list_application_documents(
    application_id: str,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> List[Dict[str, Any]]:
    """Return ordered document manifest rows for an applicant."""
    target = db_path or _ws.resolve_sqlite_db_path(settings=settings)
    _ws.init_phase2d_tables(db_path=target)
    conn = _ws.open_sqlite_connection(target)
    try:
        rows = conn.execute(
            "SELECT * FROM application_documents WHERE application_id = ? ORDER BY uploaded_at ASC, rowid ASC;",
            (str(application_id or "").strip(),),
        ).fetchall()
    finally:
        conn.close()
    out: List[Dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        raw_sf = item.get("superseded_fields_json")
        if raw_sf:
            try:
                parsed_sf = json.loads(str(raw_sf))
                item["superseded_fields"] = (
                    [str(x) for x in parsed_sf] if isinstance(parsed_sf, list) else []
                )
            except (json.JSONDecodeError, TypeError):
                item["superseded_fields"] = []
        else:
            item["superseded_fields"] = []
        out.append(item)
    return out


def record_document_conflict_supersession(
    *,
    application_id: str,
    superseded_filename: str,
    corrective_filename: str,
    reconciled_fields: List[str],
    reviewer_user_id: str,
    reviewer_username: str,
    reviewer_role: str,
    reason: str,
    superseded_at: Optional[str] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
    connection: Optional[sqlite3.Connection] = None,
) -> Dict[str, Any]:
    """Record auditable conflict supersession on application_documents without deleting originals."""
    target = db_path or _ws.resolve_sqlite_db_path(settings=settings)
    clean_app = str(application_id or "").strip()
    orig_name = str(superseded_filename or "").strip()
    corr_name = str(corrective_filename or "").strip()
    ts_iso = superseded_at or datetime.now(timezone.utc).isoformat()
    clean_fields = [str(f).strip() for f in reconciled_fields if str(f).strip()]
    if not clean_fields:
        raise ValueError("At least one conflicting field_id must be specified.")
    if not orig_name or not corr_name or orig_name == corr_name:
        raise ValueError(
            "Superseded and corrective document filenames must be distinct and non-empty."
        )

    def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
        orig_row = conn.execute(
            "SELECT * FROM application_documents WHERE application_id = ? AND filename = ?;",
            (clean_app, orig_name),
        ).fetchone()
        corr_row = conn.execute(
            "SELECT * FROM application_documents WHERE application_id = ? AND filename = ?;",
            (clean_app, corr_name),
        ).fetchone()
        if orig_row is None:
            raise ValueError(
                f"Superseded document '{orig_name}' does not exist in application manifest."
            )
        if corr_row is None:
            raise ValueError(
                f"Corrective document '{corr_name}' does not exist in application manifest."
            )
        if str(corr_row["processing_status"] or "").upper() != "PROCESSED":
            raise ValueError(
                f"Corrective document '{corr_name}' must be PROCESSED before resolving conflicts (current status: {corr_row['processing_status']})."
            )

        existing_fields: List[str] = []
        if orig_row["superseded_fields_json"]:
            try:
                parsed = json.loads(str(orig_row["superseded_fields_json"]))
                if isinstance(parsed, list):
                    existing_fields = [str(x) for x in parsed if str(x).strip()]
            except (json.JSONDecodeError, TypeError):
                existing_fields = []
        merged_fields = list(dict.fromkeys([*existing_fields, *clean_fields]))

        conn.execute(
            """
            UPDATE application_documents
            SET superseded_by_filename = ?,
                superseded_fields_json = ?,
                superseded_by_user_id = ?,
                superseded_by_username = ?,
                superseded_by_role = ?,
                superseded_reason = ?,
                superseded_at = ?,
                updated_at = ?
            WHERE document_record_id = ?;
            """,
            (
                corr_name,
                json.dumps(merged_fields),
                str(reviewer_user_id),
                str(reviewer_username),
                str(reviewer_role),
                str(reason),
                ts_iso,
                ts_iso,
                str(orig_row["document_record_id"]),
            ),
        )
        updated_orig = conn.execute(
            "SELECT * FROM application_documents WHERE document_record_id = ?;",
            (str(orig_row["document_record_id"]),),
        ).fetchone()
        return {
            "superseded_row": dict(updated_orig) if updated_orig else dict(orig_row),
            "corrective_row": dict(corr_row),
            "reconciled_fields": merged_fields,
            "superseded_at": ts_iso,
        }

    return (
        _op(connection)
        if connection is not None
        else _ws.run_begin_immediate(target, _op)
    )


def get_unincorporated_application_documents(
    application_id: str,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> List[Dict[str, Any]]:
    """Return uploaded/pending document manifest rows not yet incorporated into a workflow run."""
    rows = list_application_documents(
        application_id, db_path=db_path, settings=settings
    )
    return [
        r
        for r in rows
        if not r.get("incorporated_in_run_id")
        and str(r.get("processing_status") or "").upper()
        in {"UPLOADED", "PROCESSING", "PENDING"}
    ]


def mark_application_documents_processed(
    application_id: str,
    updates: List[Dict[str, Any]],
    *,
    run_id: str,
    thread_id: str,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> List[Dict[str, Any]]:
    """Update manifest classification/processing/incorporation state after pipeline intake."""
    target = db_path or _ws.resolve_sqlite_db_path(settings=settings)
    _ws.init_phase2d_tables(db_path=target)
    now_iso = datetime.now(timezone.utc).isoformat()
    clean_app = str(application_id or "").strip()

    def _op(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
        out_rows: List[Dict[str, Any]] = []
        for item in updates:
            fname = str(item.get("filename") or "").strip()
            if not fname:
                continue
            existing = conn.execute(
                "SELECT * FROM application_documents WHERE application_id = ? AND filename = ?;",
                (clean_app, fname),
            ).fetchone()
            proc_st = str(item.get("processing_status") or "PROCESSED").upper()
            doc_type = item.get("document_type")
            clf_st = item.get("classification_status")
            clf_conf = float(item.get("classification_confidence") or 0.0)
            raw_proc_err = item.get("processing_error")
            proc_err = (
                sanitize_processing_error(
                    raw_proc_err,
                    filename=fname,
                    known_paths=(
                        [str(item.get("file_path"))] if item.get("file_path") else None
                    ),
                )
                if raw_proc_err
                else None
            )
            inc_run = (
                run_id
                if proc_st in {"PROCESSED", "DUPLICATE_SKIPPED", "FAILED"}
                else None
            )
            inc_thr = thread_id if inc_run else None
            inc_at = now_iso if inc_run else None

            if existing is None:
                raise _ws.ApplicationDocumentConflictError(fname)
            rec_id = str(existing["document_record_id"])
            conn.execute(
                """
                UPDATE application_documents
                SET document_type = COALESCE(?, document_type),
                    classification_status = COALESCE(?, classification_status),
                    classification_confidence = ?,
                    processing_status = ?,
                    processing_error = ?,
                    incorporated_in_run_id = COALESCE(incorporated_in_run_id, ?),
                    incorporated_in_thread_id = COALESCE(incorporated_in_thread_id, ?),
                    incorporated_at = COALESCE(incorporated_at, ?),
                    updated_at = ?
                WHERE document_record_id = ?;
                """,
                (
                    doc_type,
                    clf_st,
                    clf_conf,
                    proc_st,
                    proc_err,
                    inc_run,
                    inc_thr,
                    inc_at,
                    now_iso,
                    rec_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM application_documents WHERE document_record_id = ?;",
                (rec_id,),
            ).fetchone()
            if updated is not None:
                out_rows.append(dict(updated))
        return out_rows

    return _ws.run_begin_immediate(target, _op)
