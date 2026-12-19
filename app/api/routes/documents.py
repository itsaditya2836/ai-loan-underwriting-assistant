"""Document upload and retrieval API routes with Stage 3 security validation."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Dict, Iterator, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile, status
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import (
    get_workflow_service,
    require_permission,
    sanitize_applicant_id,
)
from app.auth.models import User
from app.auth.permissions import Permission, check_permission
from app.database.applications import get_submitted_application
from app.database.audit import get_applicant_run_history
from app.database.workflow_store import (
    ApplicationDocumentConflictError,
    get_latest_workflow_thread_for_application,
    init_phase2d_tables,
    list_application_documents,
    open_sqlite_connection,
    pending_document_reconciliation,
    run_begin_immediate,
    save_agent_execution_audit,
    upsert_application_document,
)
from app.document_processing.dossier import (
    DossierIntegrityError,
    identity,
    locked_dossier,
    record_dossier_event,
    recover_locked,
    set_batch_state,
    verify_published_pdf,
)
from app.document_processing.security import (
    DEFAULT_MAX_FILE_SIZE_BYTES,
    DEFAULT_MAX_FILE_SIZE_MIB,
    PDFProcessingError,
    PDFSizeLimitError,
    sanitize_processing_error,
    validate_pdf_structure,
)
from app.schemas.persistence import AgentExecutionAuditRecord
from app.ui.services import sanitize_upload_filename
from app.utils.helpers import get_logger
from config.settings import get_settings

logger = get_logger(__name__)

_DEFAULT_DOCUMENTS_BASE_DIR = os.path.join("data", "documents")
DOCUMENTS_BASE_DIR = _DEFAULT_DOCUMENTS_BASE_DIR
MAX_FILES_PER_UPLOAD = 10
UPLOAD_STREAM_CHUNK_BYTES = 65536


async def _stream_upload_to_file(
    upload_file: UploadFile,
    staged_path: str,
    *,
    max_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
    chunk_size: int = UPLOAD_STREAM_CHUNK_BYTES,
) -> int:
    """Stream an uploaded file in bounded chunks up to max_bytes + 1 without buffering it in RAM."""
    total_bytes = 0
    with open(staged_path, "wb") as out_file:
        while True:
            remaining = (max_bytes + 1) - total_bytes
            if remaining <= 0:
                raise PDFSizeLimitError(
                    f"PDF size exceeds maximum allowed ({max_bytes} bytes)"
                )
            to_read = min(chunk_size, remaining)
            chunk = await upload_file.read(to_read)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise PDFSizeLimitError(
                    f"PDF size exceeds maximum allowed ({max_bytes} bytes)"
                )
            out_file.write(chunk)
    return total_bytes


def resolve_documents_base_dir() -> str:
    """Resolve documents root directory honoring Settings.documents_base_dir or test monkeypatches."""
    if DOCUMENTS_BASE_DIR != _DEFAULT_DOCUMENTS_BASE_DIR:
        return DOCUMENTS_BASE_DIR
    return get_settings().documents_base_dir


router = APIRouter()


def _resolve_document_subject(
    applicant_id: str,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Resolve authoritative application record and synthetic catalog existence cleanly."""
    submitted = get_submitted_application(applicant_id)
    if submitted is not None:
        return submitted, True
    from app.orchestration.orchestrator import UnderwritingOrchestrator

    synthetic = UnderwritingOrchestrator().load_applicant(applicant_id)
    return None, synthetic is not None


def _enforce_document_access(
    applicant_id: str,
    user: User,
    *,
    require_known_applicant: bool = True,
    require_submitted_for_write: bool = False,
) -> Optional[Dict[str, Any]]:
    """Enforce existence + fail-closed Loan Officer ownership for applicant document endpoints."""
    submitted, exists = _resolve_document_subject(applicant_id)
    has_view_all = check_permission(user.role, Permission.APPLICANT_VIEW_ALL)

    if not has_view_all and submitted is not None:
        owner_id = submitted.get("submitted_by_user_id")
        if not owner_id or owner_id != user.user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to access documents for an unattributed or another user's application.",
            )

    if require_known_applicant:
        if not exists:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Applicant '{applicant_id}' not found.",
            )
        if require_submitted_for_write and not has_view_all and submitted is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to modify documents for an unsubmitted synthetic application.",
            )
    return submitted


def _enforce_document_dossier_mutable(
    applicant_id: str,
    workflow_service: Any,
    *,
    connection: Optional[sqlite3.Connection] = None,
) -> Optional[Dict[str, Any]]:
    """Block uploads (409 Conflict) once workflow started/finalized unless in active escalation.

    Return the active escalation thread, if present.
    """
    if pending_document_reconciliation(
        application_id=applicant_id,
        connection=connection,
        db_path=getattr(workflow_service, "state_db_path", None),
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The document dossier has a pending reconciliation.",
        )
    if connection is None:
        threads = workflow_service.list_threads(application_id=applicant_id, limit=1)
        latest = threads[0] if threads else None
    else:
        active = connection.execute(
            """
            SELECT 1 FROM workflow_threads WHERE application_id = ?
            AND workflow_status IN (
                'created', 'intake_complete', 'evaluating', 'partial_complete',
                'running', 'resuming', 'reprocessing', 'recovering', 'correcting'
            ) LIMIT 1
            """,
            (applicant_id,),
        ).fetchone()
        if active is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The document dossier is locked by an active workflow operation.",
            )
        latest = get_latest_workflow_thread_for_application(
            applicant_id, connection=connection
        )
    if latest is not None:
        wf_st = str(latest.get("workflow_status") or "").lower()
        rev_st = str(latest.get("human_review_status") or "").upper()
        is_escalated_active = wf_st in {
            "escalated",
            "awaiting_additional_information",
            "investigation_required",
        } and rev_st in {"ADDITIONAL_INFO_REQUESTED", "INVESTIGATION_REQUIRED"}
        if not is_escalated_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Document dossier for '{applicant_id}' is locked "
                    f"(workflow status: '{wf_st}', review status: '{rev_st}')."
                ),
            )
        return latest

    # The legacy audit check runs before taking the workflow store writer lock.
    if connection is not None:
        return None
    runs = get_applicant_run_history(applicant_id)
    if runs:
        latest_run = runs[0]
        run_rev = str(latest_run.get("human_review_status") or "").upper()
        if run_rev in {"APPROVED", "REJECTED"} or str(
            latest_run.get("pipeline_status") or ""
        ).upper() in {"SUCCESS", "PARTIAL_SUCCESS"}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Document dossier for '{applicant_id}' is locked after underwriting evaluation "
                    f"(review status: '{run_rev or 'RECORDED'}')."
                ),
            )
    return None


@dataclass(frozen=True)
class StagedDocument:
    filename: str
    source_path: str
    destination_path: str
    size_bytes: int
    sha256: str
    warnings: List[str]


def _filename_conflict_detail(filename: str) -> str:
    return f"Document '{filename}' already exists. Use a different filename for corrective evidence."


def _record_upload_audit(
    application_id: str,
    user: User,
    thread: Dict[str, Any],
    *,
    filenames: Tuple[str, ...] = (),
    error: Optional[str] = None,
    db_path: Optional[str] = None,
    connection: Optional[sqlite3.Connection] = None,
) -> None:
    save_agent_execution_audit(
        AgentExecutionAuditRecord(
            execution_id=f"EXEC-SUPUP-{uuid.uuid4().hex[:10]}",
            case_id=str(thread.get("case_id") or application_id),
            application_id=application_id,
            run_id=thread.get("latest_run_id") or None,
            thread_id=thread.get("thread_id") or None,
            node_name="supplementary_document_upload",
            agent_id="document_intake",
            attempt_number=1,
            status="COMPLETED" if error is None else "FAILED",
            routing_decision=(
                f"supplementary_upload:{user.username}({user.role.value}):"
                + ",".join(filenames)
            ),
            error_message=error,
        ),
        db_path=db_path,
        connection=connection,
    )


@contextmanager
def _upload_staging(directory: str, application_id: str, db_path: str) -> Iterator[str]:
    try:
        stage = tempfile.mkdtemp(prefix=".loan-upload-", dir=directory)
    except OSError:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not create private document staging.",
        ) from None
    try:
        yield stage
    finally:
        # If commit outcome cannot be read, leave the private evidence intact.
        try:
            with closing(open_sqlite_connection(db_path)) as conn:
                row = conn.execute(
                    "SELECT state FROM document_upload_batches "
                    "WHERE application_id = ? AND staging_name = ?",
                    (application_id, os.path.basename(stage)),
                ).fetchone()
            if row is None or row["state"] == "COMMITTED":
                shutil.rmtree(stage, ignore_errors=True)
        except sqlite3.Error:
            logger.warning("Private upload staging retained for recovery.")


def _commit_upload_batch(
    application_id: str,
    user: User,
    workflow_service: Any,
    documents: List[StagedDocument],
    db_path: str,
    idempotency_key: str | None = None,
) -> Dict[str, Any]:
    directory = Path(documents[0].destination_path).parent
    staging = Path(documents[0].source_path).parent.parent
    request_hash = (
        hashlib.sha256(idempotency_key.encode()).hexdigest()
        if idempotency_key
        else None
    )
    digest = hashlib.sha256(
        json.dumps(sorted((doc.filename, doc.sha256) for doc in documents)).encode()
    ).hexdigest()
    batch_id = f"UPLOAD-{uuid.uuid4().hex}"
    items = [
        {
            "filename": doc.filename,
            "slot": Path(doc.source_path).parent.name,
            "sha256": doc.sha256,
            "size_bytes": doc.size_bytes,
            "identity": identity(os.stat(doc.source_path, follow_symlinks=False)),
        }
        for doc in documents
    ]
    with locked_dossier(directory) as fd:
        if fd is None:
            raise DossierIntegrityError(
                "The upload dossier disappeared before publication."
            )
        recover_locked(fd, application_id, db_path)
        with closing(open_sqlite_connection(db_path)) as conn:
            if request_hash is not None:
                prior = conn.execute(
                    "SELECT state, content_digest, receipt_json FROM document_upload_batches "
                    "WHERE application_id = ? AND actor_id = ? AND request_key_hash = ?",
                    (application_id, user.user_id, request_hash),
                ).fetchone()
                if prior is not None:
                    if (
                        prior["content_digest"] == digest
                        and prior["state"] == "COMMITTED"
                    ):
                        return json.loads(prior["receipt_json"])
                    raise DossierIntegrityError(
                        "This upload request key cannot be reused. Check the dossier and use a new request key.",
                        "DOCUMENT_REQUEST_KEY_CONFLICT",
                    )
        _enforce_document_dossier_mutable(application_id, workflow_service)

        def prepare(conn: sqlite3.Connection) -> None:
            _enforce_document_dossier_mutable(
                application_id, workflow_service, connection=conn
            )
            known = {
                row[0]
                for row in conn.execute(
                    "SELECT filename FROM application_documents WHERE application_id = ?",
                    (application_id,),
                )
            }
            known.update(os.listdir(fd))
            for doc in documents:
                if doc.filename in known:
                    raise ApplicationDocumentConflictError(doc.filename)
            conn.execute(
                """
                INSERT INTO document_upload_batches (
                    batch_id, application_id, actor_id, staging_name, request_key_hash,
                    content_digest, items_json, state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PREPARED')
                """,
                (
                    batch_id,
                    application_id,
                    user.user_id,
                    staging.name,
                    request_hash,
                    digest,
                    json.dumps(
                        {"staging": identity(staging.stat()), "documents": items}
                    ),
                ),
            )
            record_dossier_event(
                conn, application_id, user.user_id, "PREPARED", batch_id=batch_id
            )

        run_begin_immediate(db_path, prepare)
        try:
            run_begin_immediate(
                db_path,
                lambda conn: set_batch_state(
                    conn, application_id, batch_id, user.user_id, "PUBLISHING"
                ),
            )
            with closing(open_sqlite_connection(db_path)) as conn:
                conn.execute("BEGIN IMMEDIATE;")
                receipt = _publish_upload(
                    fd,
                    application_id,
                    batch_id,
                    user,
                    workflow_service,
                    documents,
                    items,
                    conn,
                )
                conn.execute("COMMIT;")
                return receipt
        except Exception:
            with closing(open_sqlite_connection(db_path)) as conn:
                outcome = conn.execute(
                    "SELECT receipt_json FROM document_upload_batches WHERE batch_id = ?",
                    (batch_id,),
                ).fetchone()
                if outcome is not None and outcome["receipt_json"] is not None:
                    return json.loads(outcome["receipt_json"])
            try:
                recover_locked(fd, application_id, db_path)
            except DossierIntegrityError:
                # Preserve the operator-visible recovery state and the original response.
                pass
            raise


def _publish_upload(
    folder_fd: int,
    application_id: str,
    batch_id: str,
    user: User,
    workflow_service: Any,
    documents: List[StagedDocument],
    items: list[dict],
    conn: sqlite3.Connection,
) -> Dict[str, Any]:
    thread = _enforce_document_dossier_mutable(
        application_id, workflow_service, connection=conn
    )
    origin_type = "SUPPLEMENTARY" if thread is not None else "ORIGINAL"
    source_thread_id = (thread or {}).get("thread_id") or None
    known_hashes: Dict[str, str] = {}
    for row in conn.execute(
        "SELECT filename, sha256 FROM application_documents "
        "WHERE application_id = ? ORDER BY uploaded_at, rowid",
        (application_id,),
    ):
        if row["sha256"]:
            known_hashes.setdefault(row["sha256"], row["filename"])

    saved = []
    for document in documents:
        duplicate_of = known_hashes.get(document.sha256)
        row = upsert_application_document(
            application_id=application_id,
            filename=document.filename,
            file_path=document.destination_path,
            sha256=document.sha256,
            size_bytes=document.size_bytes,
            origin_type=origin_type,
            processing_error=(
                f"Exact binary duplicate of '{duplicate_of}'" if duplicate_of else None
            ),
            uploaded_by_user_id=user.user_id,
            uploaded_by_username=user.username,
            uploaded_by_role=user.role.value,
            source_thread_id=source_thread_id,
            connection=conn,
            insert_only=True,
        )
        known_hashes.setdefault(document.sha256, document.filename)
        saved.append(
            {
                "document_record_id": row["document_record_id"],
                "filename": document.filename,
                "size_bytes": document.size_bytes,
                "sha256": document.sha256,
                "origin_type": origin_type,
                "processing_status": "UPLOADED",
                "duplicate_of": duplicate_of,
                "security_warnings": document.warnings,
                "path": document.filename,
            }
        )

    if thread is not None:
        _record_upload_audit(
            application_id,
            user,
            thread,
            filenames=tuple(document.filename for document in documents),
            connection=conn,
        )

    for document, item in zip(documents, items, strict=True):
        try:
            os.link(
                document.source_path,
                document.filename,
                dst_dir_fd=folder_fd,
                follow_symlinks=False,
            )
        except FileExistsError:
            raise ApplicationDocumentConflictError(document.filename) from None
        verify_published_pdf(folder_fd, item)
    receipt = {
        "applicant_id": application_id,
        "uploaded": len(saved),
        "origin_type": origin_type,
        "files": saved,
        "errors": [],
    }
    set_batch_state(conn, application_id, batch_id, user.user_id, "COMMITTED", receipt)
    return receipt


@router.post(
    "/{applicant_id}/documents",
    response_model=Dict[str, Any],
    status_code=status.HTTP_201_CREATED,
)
async def upload_documents(
    applicant_id: str,
    files: List[UploadFile] = File(...),
    user: User = Depends(require_permission(Permission.DOCUMENT_UPLOAD)),
    workflow_service: Any = Depends(get_workflow_service),
    idempotency_key: Annotated[str | None, Header(max_length=128)] = None,
) -> Dict[str, Any]:
    """Upload and validate PDF documents for an applicant."""
    safe_app_id = sanitize_applicant_id(applicant_id)
    _enforce_document_access(safe_app_id, user, require_known_applicant=False)

    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one PDF file is required.",
        )
    if len(files) > MAX_FILES_PER_UPLOAD:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Maximum {MAX_FILES_PER_UPLOAD} documents allowed per upload request.",
        )

    _enforce_document_access(
        safe_app_id,
        user,
        require_known_applicant=True,
        require_submitted_for_write=True,
    )
    latest_thread = (
        _enforce_document_dossier_mutable(safe_app_id, workflow_service)
        if idempotency_key is None
        else None
    )
    state_db_path = init_phase2d_tables(
        db_path=getattr(workflow_service, "state_db_path", None)
    )
    existing_manifest_names = {
        row["filename"]
        for row in list_application_documents(safe_app_id, db_path=state_db_path)
    }

    base_real = os.path.realpath(resolve_documents_base_dir())
    doc_dir = os.path.join(base_real, safe_app_id)
    if os.path.realpath(doc_dir) != doc_dir:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid target document directory.",
        )

    staged_items: List[StagedDocument] = []
    batch_errors: List[str] = []
    collision_errors: List[str] = []
    oversized_errors: List[str] = []
    seen_batch_names: set[str] = set()

    def reject_upload(
        status_code: int, detail: str, *, error_code: Optional[str] = None
    ) -> HTTPException:
        if latest_thread is not None:
            try:
                _record_upload_audit(
                    safe_app_id,
                    user,
                    latest_thread,
                    error=detail,
                    db_path=state_db_path,
                )
            except Exception as exc:
                logger.warning(
                    "Could not record rejected upload (%s).", type(exc).__name__
                )
        return HTTPException(
            status_code=status_code,
            detail=(
                {"error_code": error_code, "message": detail} if error_code else detail
            ),
        )

    try:
        os.makedirs(doc_dir, exist_ok=True)
    except OSError:
        raise reject_upload(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Could not stage the document upload.",
        ) from None

    with _upload_staging(doc_dir, safe_app_id, state_db_path) as stage_dir:
        for idx, upload_file in enumerate(files):
            raw_name = upload_file.filename or "unknown.pdf"
            if ".." in raw_name or "/" in raw_name or "\\" in raw_name:
                batch_errors.append("Document filename contains invalid characters.")
                continue

            safe_name = sanitize_upload_filename(raw_name)
            dest_path = os.path.join(doc_dir, safe_name)

            if safe_name in seen_batch_names:
                batch_errors.append(
                    f"'{safe_name}': duplicate filename within the same upload batch."
                )
                continue
            seen_batch_names.add(safe_name)

            if idempotency_key is None and (
                os.path.lexists(dest_path) or safe_name in existing_manifest_names
            ):
                collision_errors.append(_filename_conflict_detail(safe_name))
                continue

            slot_dir = os.path.join(stage_dir, str(idx))
            staged_path = os.path.join(slot_dir, safe_name)

            try:
                os.makedirs(slot_dir, exist_ok=True)
                total_bytes = await _stream_upload_to_file(
                    upload_file,
                    staged_path,
                    max_bytes=DEFAULT_MAX_FILE_SIZE_BYTES,
                )
            except PDFSizeLimitError:
                oversized_errors.append(
                    f"'{safe_name}': file exceeds maximum size ({DEFAULT_MAX_FILE_SIZE_MIB} MiB)."
                )
                continue

            except OSError:
                raise reject_upload(
                    status.HTTP_500_INTERNAL_SERVER_ERROR,
                    "Could not stage the document upload.",
                ) from None

            if total_bytes <= 0:
                batch_errors.append(f"'{safe_name}': empty file (0 bytes).")
                continue

            try:
                file_size, sha256_hex, warnings = validate_pdf_structure(
                    staged_path,
                    max_file_size_bytes=DEFAULT_MAX_FILE_SIZE_BYTES,
                )
            except PDFSizeLimitError as exc:
                clean_err = sanitize_processing_error(
                    exc,
                    filename=safe_name,
                    known_paths=[staged_path, slot_dir, stage_dir],
                )
                oversized_errors.append(f"'{safe_name}': {clean_err}")
                continue
            except PDFProcessingError as exc:
                clean_err = sanitize_processing_error(
                    exc,
                    filename=safe_name,
                    known_paths=[staged_path, slot_dir, stage_dir],
                )
                batch_errors.append(f"'{safe_name}': {clean_err}")
                continue

            staged_items.append(
                StagedDocument(
                    safe_name, staged_path, dest_path, file_size, sha256_hex, warnings
                )
            )

        if oversized_errors:
            raise reject_upload(
                status.HTTP_413_CONTENT_TOO_LARGE, "; ".join(oversized_errors)
            )
        if collision_errors:
            raise reject_upload(
                status.HTTP_409_CONFLICT,
                "; ".join(collision_errors),
                error_code="DOCUMENT_FILENAME_CONFLICT",
            )
        if batch_errors:
            raise reject_upload(status.HTTP_400_BAD_REQUEST, "; ".join(batch_errors))

        try:
            return await run_in_threadpool(
                _commit_upload_batch,
                safe_app_id,
                user,
                workflow_service,
                staged_items,
                state_db_path,
                idempotency_key,
            )
        except ApplicationDocumentConflictError as exc:
            raise reject_upload(
                status.HTTP_409_CONFLICT,
                _filename_conflict_detail(exc.filename),
                error_code="DOCUMENT_FILENAME_CONFLICT",
            ) from None
        except DossierIntegrityError as exc:
            raise reject_upload(
                status.HTTP_409_CONFLICT, str(exc), error_code=exc.code
            ) from None
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("Document upload transaction failed (%s).", type(exc).__name__)
            raise reject_upload(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                "Could not complete the document upload.",
            ) from None


@router.get("/{applicant_id}/documents", response_model=List[Dict[str, Any]])
async def list_documents(
    applicant_id: str,
    user: User = Depends(require_permission(Permission.DOCUMENT_VIEW)),
    workflow_service: Any = Depends(get_workflow_service),
) -> List[Dict[str, Any]]:
    """List persisted documents and workflow incorporation metadata for an applicant."""
    safe_app_id = sanitize_applicant_id(applicant_id)
    _enforce_document_access(safe_app_id, user)

    state_db_path = getattr(workflow_service, "state_db_path", None)
    if pending_document_reconciliation(
        application_id=safe_app_id, db_path=state_db_path
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The document dossier has a pending reconciliation.",
        )
    manifest_by_name = {
        str(r["filename"]): r
        for r in list_application_documents(safe_app_id, db_path=state_db_path)
        if r.get("filename")
    }

    incorporated_by_name: Dict[str, Dict[str, Any]] = {}
    incorporated_by_sha: Dict[str, Dict[str, Any]] = {}
    latest_run_id: Optional[str] = None
    latest_thread_id: Optional[str] = None
    try:
        threads = workflow_service.list_threads(application_id=safe_app_id, limit=5)
        if threads:
            latest_thread_id = str(threads[0].get("thread_id") or "") or None
            latest_run_id = str(threads[0].get("latest_run_id") or "") or None
            if latest_thread_id:
                cs = workflow_service.get_workflow_state(thread_id=latest_thread_id)
                if cs is not None:
                    for ref in cs.documents.document_references:
                        r_name = ref.filename or next(
                            (
                                os.path.basename(ef.source_document)
                                for ef in ref.extracted_fields.values()
                                if getattr(ef, "source_document", None)
                            ),
                            None,
                        )
                        ref_info = {
                            "document_type": ref.document_type,
                            "classification_status": ref.classification_status,
                            "classification_confidence": float(
                                ref.classification_confidence or 0.0
                            ),
                            "origin_type": ref.origin_type or "ORIGINAL",
                            "sha256": ref.content_sha256,
                            "run_id": latest_run_id,
                            "thread_id": latest_thread_id,
                        }
                        if r_name:
                            incorporated_by_name[r_name] = ref_info
                        if ref.content_sha256:
                            incorporated_by_sha[ref.content_sha256] = ref_info
    except Exception:
        pass

    base_real = os.path.realpath(resolve_documents_base_dir())
    doc_dir = os.path.join(base_real, safe_app_id)
    disk_files: Dict[str, os.stat_result] = {}
    if os.path.realpath(doc_dir) == doc_dir and os.path.isdir(doc_dir):
        with os.scandir(doc_dir) as entries:
            for entry in entries:
                if entry.name.lower().endswith(".pdf"):
                    try:
                        disk_files[entry.name] = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue

    all_names = sorted(set(disk_files) | set(manifest_by_name))
    documents: List[Dict[str, Any]] = []
    for filename in all_names:
        m = manifest_by_name.get(filename) or {}
        info = disk_files.get(filename)
        filepath = filename if info is not None and stat.S_ISREG(info.st_mode) else None
        size_bytes = (
            info.st_size if filepath is not None else int(m.get("size_bytes") or 0)
        )
        if info is not None and filepath is None:
            integrity_status = "UNSAFE"
        elif not m:
            integrity_status = "UNRECOGNIZED"
        elif info is None:
            integrity_status = "MISSING"
        else:
            integrity_status = "MANIFEST_BACKED"
        sha256_val = str(m.get("sha256") or "") or None
        inc_info = incorporated_by_name.get(filename) or (
            incorporated_by_sha.get(sha256_val) if sha256_val else None
        )
        inc_run = m.get("incorporated_in_run_id") or (
            inc_info.get("run_id") if inc_info else None
        )
        inc_thr = m.get("incorporated_in_thread_id") or (
            inc_info.get("thread_id") if inc_info else None
        )
        proc_st = str(
            m.get("processing_status")
            or ("PROCESSED" if inc_info else ("ON_DISK" if filepath else "UNKNOWN"))
        ).upper()
        is_inc = bool(inc_run) or proc_st in {"PROCESSED", "DUPLICATE_SKIPPED"}

        documents.append(
            {
                "filename": filename,
                "size_bytes": size_bytes,
                "integrity_status": integrity_status,
                "applicant_id": safe_app_id,
                "document_record_id": m.get("document_record_id"),
                "origin_type": str(
                    m.get("origin_type")
                    or (inc_info.get("origin_type") if inc_info else None)
                    or "ORIGINAL"
                ).upper(),
                "document_type": m.get("document_type")
                or (inc_info.get("document_type") if inc_info else None),
                "classification_status": m.get("classification_status")
                or (inc_info.get("classification_status") if inc_info else None),
                "classification_confidence": float(
                    m.get("classification_confidence")
                    if m.get("classification_confidence") is not None
                    else (
                        inc_info.get("classification_confidence") if inc_info else 0.0
                    )
                ),
                "processing_status": proc_st,
                "processing_error": (
                    sanitize_processing_error(
                        m.get("processing_error"), filename=filename
                    )
                    if m.get("processing_error")
                    else None
                ),
                "sha256": sha256_val,
                "uploaded_by_username": m.get("uploaded_by_username"),
                "uploaded_by_role": m.get("uploaded_by_role"),
                "uploaded_at": m.get("uploaded_at"),
                "source_thread_id": m.get("source_thread_id"),
                "incorporated_in_run_id": inc_run,
                "incorporated_in_thread_id": inc_thr,
                "incorporated_at": m.get("incorporated_at"),
                "is_incorporated": is_inc,
                "superseded_by_filename": m.get("superseded_by_filename"),
                "superseded_fields": list(m.get("superseded_fields") or []),
                "superseded_by_username": m.get("superseded_by_username"),
                "superseded_by_role": m.get("superseded_by_role"),
                "superseded_reason": m.get("superseded_reason"),
                "superseded_at": m.get("superseded_at"),
            }
        )
    return documents


@router.get(
    "/{applicant_id}/documents/{filename}/pages/{page}",
    response_model=Dict[str, Any],
)
async def get_document_page_preview(
    applicant_id: str,
    filename: str,
    page: int,
    user: User = Depends(require_permission(Permission.DOCUMENT_VIEW)),
) -> Dict[str, Any]:
    """One page of a stored PDF, rendered on the server as a base64 PNG.

    Same access rules as the document list (DOCUMENT_VIEW plus Loan Officer
    ownership). The PDF itself is never sent to the browser.
    """
    import base64

    from app.document_processing.page_preview import (
        DocumentPreviewError,
        render_page,
        resolve_document_path,
    )

    safe_app_id = sanitize_applicant_id(applicant_id)
    _enforce_document_access(safe_app_id, user)
    try:
        path = resolve_document_path(
            resolve_documents_base_dir(), safe_app_id, filename
        )
        preview = await run_in_threadpool(render_page, path, page)
    except DocumentPreviewError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return {
        "applicant_id": safe_app_id,
        "filename": preview.filename,
        "page": preview.page,
        "page_count": preview.page_count,
        "image_png_base64": base64.b64encode(preview.png).decode("ascii"),
    }
