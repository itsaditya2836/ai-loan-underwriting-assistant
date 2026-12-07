"""Persistent SQLite workflow store for Phase 2D: snapshots, audit log, and atomic budget ledger.

Uses explicit `BEGIN IMMEDIATE` SQLite transactions with bounded lock-contention retries
so concurrent threads, multiple `ProviderManager` instances, and restarted processes cannot
bypass per-case call limits or monetary budget caps.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import re
import sqlite3
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Optional,
    Tuple,
    TypeVar,
)

from pydantic import ValidationError

from app.database.db import _get_sqlite_path_from_url
from app.database.dossier_schema import DOSSIER_DDL
from app.database.reconciliation_schema import RECONCILIATION_DDL
from app.document_processing.security import sanitize_processing_error
from app.llm.exceptions import scrub_sensitive_text
from app.llm.schemas import WorkflowProviderAudit
from app.schemas.persistence import (
    AgentExecutionAuditRecord,
    BudgetReservationRecord,
    BudgetReservationStatus,
    CaseStateSnapshotRecord,
)
from app.utils.helpers import get_logger
from config.settings import Settings, get_settings

logger = get_logger(__name__)

T = TypeVar("T")

_INIT_LOCK = Lock()
_MEMORY_START_LOCK = Lock()
_MEMORY_PROGRESS_LOCK = Lock()
_INITIALIZED_PATHS: set[str] = set()
_SHARED_MEM_ANCHORS: Dict[str, sqlite3.Connection] = {}


class BudgetConstraintViolationError(RuntimeError):
    """Raised atomically when a call limit or monetary budget cap would be exceeded."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message


class DuplicateSettlementError(ValueError):
    """Raised when attempting conflicting duplicate settlement of an already finalized reservation."""


class ApplicationDocumentConflictError(ValueError):
    """An insert-only upload attempted to replace an existing manifest record."""

    def __init__(self, filename: str) -> None:
        super().__init__(filename)
        self.filename = filename


class WorkflowThreadConflictError(RuntimeError):
    """Raised atomically when concurrent or stale workflow thread state blocks resume."""


def resolve_sqlite_db_path(
    database_url: Optional[str] = None, settings: Optional[Settings] = None
) -> str:
    """Resolve SQLite filesystem path from configuration without silent cross-backend errors."""
    cfg = settings or get_settings()
    url = database_url or cfg.database_url
    if not url.startswith("sqlite"):
        raise RuntimeError(
            f"SQLite workflow store requires a sqlite DATABASE_URL, got '{url.split('://', 1)[0]}'."
        )
    db_path = _get_sqlite_path_from_url(url)
    if db_path == ":memory:":
        return ":memory:"
    parent_dir = os.path.dirname(db_path)
    if parent_dir and not os.path.exists(parent_dir):
        os.makedirs(parent_dir, exist_ok=True)
    return db_path


def resolve_checkpoint_db_path(settings: Optional[Settings] = None) -> str:
    """Resolve SQLite database path for LangGraph SqliteSaver checkpoints."""
    cfg = settings or get_settings()
    if cfg.langgraph_checkpoint_db_path:
        cp_path = cfg.langgraph_checkpoint_db_path
        if cp_path.startswith("sqlite:"):
            cp_path = _get_sqlite_path_from_url(cp_path)
        if cp_path != ":memory:":
            parent_dir = os.path.dirname(cp_path)
            if parent_dir and not os.path.exists(parent_dir):
                os.makedirs(parent_dir, exist_ok=True)
        return cp_path
    return resolve_sqlite_db_path(settings=cfg)


def open_sqlite_connection(
    db_path: str, *, timeout: float = 10.0
) -> sqlite3.Connection:
    """Open a thread-safe SQLite connection configured for WAL and explicit transaction control."""
    use_uri = False
    target = db_path
    if db_path == ":memory:":
        target = "file:loan_underwriting_shared_mem?mode=memory&cache=shared"
        use_uri = True
        with _INIT_LOCK:
            if target not in _SHARED_MEM_ANCHORS:
                anchor = sqlite3.connect(
                    target, timeout=timeout, check_same_thread=False, uri=True
                )
                _SHARED_MEM_ANCHORS[target] = anchor
    elif db_path.startswith("file:"):
        use_uri = True

    conn = sqlite3.connect(
        target,
        timeout=timeout,
        isolation_level=None,
        check_same_thread=False,
        uri=use_uri,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    if not use_uri:
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
        except sqlite3.OperationalError:
            pass
    return conn


def run_begin_immediate(
    db_path: str,
    operation: Callable[[sqlite3.Connection], T],
    *,
    max_lock_retries: int = 8,
) -> T:
    """Execute `operation` inside `BEGIN IMMEDIATE` with bounded SQLite lock-contention retries."""
    init_phase2d_tables(db_path=db_path)
    last_err: Optional[sqlite3.OperationalError] = None
    for attempt in range(max_lock_retries):
        conn = open_sqlite_connection(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            result = operation(conn)
            conn.execute("COMMIT;")
            return result
        except sqlite3.OperationalError as exc:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and attempt + 1 < max_lock_retries:
                last_err = exc
                backoff = (0.01 * (2 ** min(attempt, 4))) + random.uniform(0.0, 0.015)
                time.sleep(backoff)
                continue
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    assert last_err is not None
    raise last_err


def init_phase2d_tables(
    *, db_path: Optional[str] = None, settings: Optional[Settings] = None
) -> str:
    """Create Phase 2D persistence tables and append-only audit triggers idempotently."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    if target != ":memory:":
        abs_key = os.path.abspath(target)
        if abs_key in _INITIALIZED_PATHS and os.path.exists(abs_key):
            return target
    else:
        abs_key = ":memory:"

    with _INIT_LOCK:
        if (
            target != ":memory:"
            and abs_key in _INITIALIZED_PATHS
            and os.path.exists(abs_key)
        ):
            return target

        conn = open_sqlite_connection(target)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS case_state_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL,
                    application_id TEXT NOT NULL,
                    thread_id TEXT,
                    run_id TEXT,
                    checkpoint_id TEXT,
                    schema_version TEXT NOT NULL,
                    state_version INTEGER NOT NULL,
                    workflow_status TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_snapshots_app_ver ON case_state_snapshots (application_id, state_version);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_snapshots_case ON case_state_snapshots (case_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_snapshots_thread ON case_state_snapshots (thread_id);"
            )

            conn.execute("""
                CREATE TABLE IF NOT EXISTS agent_execution_audit (
                    audit_id TEXT PRIMARY KEY,
                    execution_id TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    application_id TEXT NOT NULL,
                    run_id TEXT,
                    thread_id TEXT,
                    node_name TEXT,
                    agent_id TEXT NOT NULL,
                    attempt_number INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL,
                    provider TEXT,
                    model TEXT,
                    fallback_used INTEGER NOT NULL DEFAULT 0,
                    input_tokens INTEGER,
                    output_tokens INTEGER,
                    total_tokens INTEGER,
                    estimated_cost_usd REAL,
                    cost_basis TEXT NOT NULL DEFAULT 'UNAVAILABLE',
                    duration_ms REAL,
                    routing_decision TEXT,
                    error_code TEXT,
                    error_message TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    created_at TEXT NOT NULL
                );
                """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_audit_app ON agent_execution_audit (application_id, created_at);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_audit_thread ON agent_execution_audit (thread_id, created_at);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_audit_run ON agent_execution_audit (run_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_audit_exec ON agent_execution_audit (execution_id);"
            )
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_agent_execution_audit_no_update
                BEFORE UPDATE ON agent_execution_audit
                BEGIN
                    SELECT RAISE(ABORT, 'Audit table agent_execution_audit is append-only; UPDATE is prohibited.');
                END;
                """)
            conn.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_agent_execution_audit_no_delete
                BEFORE DELETE ON agent_execution_audit
                BEGIN
                    SELECT RAISE(ABORT, 'Audit table agent_execution_audit is append-only; DELETE is prohibited.');
                END;
                """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS llm_budget_reservations (
                    reservation_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    application_id TEXT NOT NULL,
                    run_id TEXT,
                    execution_id TEXT,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    estimated_input_tokens INTEGER,
                    estimated_output_tokens INTEGER,
                    actual_input_tokens INTEGER,
                    actual_output_tokens INTEGER,
                    actual_total_tokens INTEGER,
                    reserved_cost_usd REAL NOT NULL,
                    settled_cost_usd REAL,
                    cost_basis TEXT NOT NULL DEFAULT 'WORST_CASE_ESTIMATE',
                    status TEXT NOT NULL,
                    is_fallback INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    settlement_idempotency_key TEXT,
                    created_at TEXT NOT NULL,
                    settled_at TEXT
                );
                """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_budget_app_status ON llm_budget_reservations (application_id, status);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_budget_idemp ON llm_budget_reservations (idempotency_key);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_budget_run ON llm_budget_reservations (run_id);"
            )

            conn.execute("""
                CREATE TABLE IF NOT EXISTS workflow_threads (
                    thread_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL,
                    application_id TEXT NOT NULL,
                    latest_run_id TEXT,
                    workflow_status TEXT NOT NULL,
                    human_review_status TEXT NOT NULL,
                    current_node TEXT,
                    interrupt_reason TEXT,
                    checkpoint_db_path TEXT,
                    initiated_by_user_id TEXT,
                    initiated_by_username TEXT,
                    initiated_by_role TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """)
            existing_wf_cols = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(workflow_threads);"
                ).fetchall()
            }
            for col_name, col_type in (
                ("initiated_by_user_id", "TEXT"),
                ("initiated_by_username", "TEXT"),
                ("initiated_by_role", "TEXT"),
            ):
                if col_name not in existing_wf_cols:
                    conn.execute(
                        f"ALTER TABLE workflow_threads ADD COLUMN {col_name} {col_type};"
                    )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_wf_threads_app ON workflow_threads (application_id, updated_at);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_wf_threads_case ON workflow_threads (case_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_wf_threads_status ON workflow_threads (workflow_status);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_wf_threads_initiator ON workflow_threads (initiated_by_user_id);"
            )

            conn.execute("""
                CREATE TABLE IF NOT EXISTS application_documents (
                    document_record_id TEXT PRIMARY KEY,
                    application_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    origin_type TEXT NOT NULL DEFAULT 'ORIGINAL',
                    document_type TEXT,
                    classification_status TEXT,
                    classification_confidence REAL DEFAULT 0.0,
                    processing_status TEXT NOT NULL DEFAULT 'UPLOADED',
                    processing_error TEXT,
                    uploaded_by_user_id TEXT,
                    uploaded_by_username TEXT,
                    uploaded_by_role TEXT,
                    source_thread_id TEXT,
                    source_review_id TEXT,
                    incorporated_in_run_id TEXT,
                    incorporated_in_thread_id TEXT,
                    incorporated_at TEXT,
                    superseded_by_filename TEXT,
                    superseded_fields_json TEXT,
                    superseded_by_user_id TEXT,
                    superseded_by_username TEXT,
                    superseded_by_role TEXT,
                    superseded_reason TEXT,
                    superseded_at TEXT,
                    uploaded_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(application_id, filename)
                );
                """)
            for statement in DOSSIER_DDL:
                conn.execute(statement)
            existing_doc_cols = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(application_documents);"
                ).fetchall()
            }
            for col_name, col_type in (
                ("superseded_by_filename", "TEXT"),
                ("superseded_fields_json", "TEXT"),
                ("superseded_by_user_id", "TEXT"),
                ("superseded_by_username", "TEXT"),
                ("superseded_by_role", "TEXT"),
                ("superseded_reason", "TEXT"),
                ("superseded_at", "TEXT"),
            ):
                if col_name not in existing_doc_cols:
                    conn.execute(
                        f"ALTER TABLE application_documents ADD COLUMN {col_name} {col_type};"
                    )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_app_docs_app ON application_documents (application_id, uploaded_at);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_app_docs_sha ON application_documents (application_id, sha256);"
            )
            for statement in RECONCILIATION_DDL:
                conn.execute(statement)
            conn.execute("COMMIT;")
            _INITIALIZED_PATHS.add(abs_key)
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
    return target


def _row_to_budget_record(row: sqlite3.Row) -> BudgetReservationRecord:
    return BudgetReservationRecord(
        reservation_id=row["reservation_id"],
        idempotency_key=row["idempotency_key"],
        application_id=row["application_id"],
        run_id=row["run_id"],
        execution_id=row["execution_id"],
        provider=row["provider"],
        model=row["model"],
        estimated_input_tokens=row["estimated_input_tokens"],
        estimated_output_tokens=row["estimated_output_tokens"],
        actual_input_tokens=row["actual_input_tokens"],
        actual_output_tokens=row["actual_output_tokens"],
        actual_total_tokens=row["actual_total_tokens"],
        reserved_cost_usd=float(row["reserved_cost_usd"]),
        settled_cost_usd=(
            float(row["settled_cost_usd"])
            if row["settled_cost_usd"] is not None
            else None
        ),
        cost_basis=row["cost_basis"],
        status=BudgetReservationStatus(row["status"]),
        is_fallback=bool(row["is_fallback"]),
        error_code=row["error_code"],
        settlement_idempotency_key=row["settlement_idempotency_key"],
        created_at=datetime.fromisoformat(row["created_at"]),
        settled_at=(
            datetime.fromisoformat(row["settled_at"])
            if row["settled_at"] is not None
            else None
        ),
    )


def reserve_llm_budget(
    *,
    db_path: str,
    application_id: str,
    provider: str,
    model: str,
    reserved_cost_usd: float,
    max_calls_per_case: int,
    max_cost_per_case: Optional[float],
    idempotency_key: str,
    run_id: Optional[str] = None,
    execution_id: Optional[str] = None,
    estimated_input_tokens: Optional[int] = None,
    estimated_output_tokens: Optional[int] = None,
    is_fallback: bool = False,
) -> Tuple[BudgetReservationRecord, bool]:
    """Atomically reserve call slot and worst-case cost using SQLite `BEGIN IMMEDIATE`."""

    def _op(conn: sqlite3.Connection) -> Tuple[BudgetReservationRecord, bool]:
        existing = conn.execute(
            "SELECT * FROM llm_budget_reservations WHERE idempotency_key = ? LIMIT 1;",
            (idempotency_key,),
        ).fetchone()
        if existing is not None:
            return _row_to_budget_record(existing), False

        row = conn.execute(
            """
            SELECT
                COUNT(CASE WHEN status IN ('RESERVED', 'SETTLED', 'FAILED', 'ABANDONED') THEN 1 END) AS active_calls,
                COALESCE(SUM(
                    CASE
                        WHEN status = 'RESERVED' THEN reserved_cost_usd
                        WHEN status IN ('SETTLED', 'FAILED', 'ABANDONED') THEN COALESCE(settled_cost_usd, reserved_cost_usd)
                        ELSE 0.0
                    END
                ), 0.0) AS committed_cost
            FROM llm_budget_reservations
            WHERE application_id = ?;
            """,
            (application_id,),
        ).fetchone()
        active_calls = int(row["active_calls"] or 0)
        committed_cost = float(row["committed_cost"] or 0.0)

        if active_calls >= int(max_calls_per_case):
            raise BudgetConstraintViolationError(
                "CALL_LIMIT_EXCEEDED",
                f"Case '{application_id}' reached persistent LLM call limit ({active_calls}/{max_calls_per_case}).",
            )

        if max_cost_per_case is not None and (
            committed_cost + float(reserved_cost_usd) > float(max_cost_per_case) + 1e-12
        ):
            raise BudgetConstraintViolationError(
                "BUDGET_EXCEEDED",
                f"Case '{application_id}' committed+reserved cost "
                f"(${committed_cost + float(reserved_cost_usd):.6f}) would exceed cap (${float(max_cost_per_case):.6f}).",
            )

        rec = BudgetReservationRecord(
            idempotency_key=idempotency_key,
            application_id=application_id,
            run_id=run_id,
            execution_id=execution_id,
            provider=provider,
            model=model,
            estimated_input_tokens=estimated_input_tokens,
            estimated_output_tokens=estimated_output_tokens,
            reserved_cost_usd=round(float(reserved_cost_usd), 8),
            cost_basis="WORST_CASE_ESTIMATE",
            status=BudgetReservationStatus.RESERVED,
            is_fallback=bool(is_fallback),
        )
        conn.execute(
            """
            INSERT INTO llm_budget_reservations (
                reservation_id, idempotency_key, application_id, run_id, execution_id,
                provider, model, estimated_input_tokens, estimated_output_tokens,
                reserved_cost_usd, cost_basis, status, is_fallback, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                rec.reservation_id,
                rec.idempotency_key,
                rec.application_id,
                rec.run_id,
                rec.execution_id,
                rec.provider,
                rec.model,
                rec.estimated_input_tokens,
                rec.estimated_output_tokens,
                rec.reserved_cost_usd,
                rec.cost_basis,
                rec.status.value,
                1 if rec.is_fallback else 0,
                rec.created_at.isoformat(),
            ),
        )
        return rec, True

    return run_begin_immediate(db_path, _op)


def settle_llm_budget(
    *,
    db_path: str,
    reservation_id: str,
    target_status: BudgetReservationStatus,
    settled_cost_usd: Optional[float],
    cost_basis: str,
    actual_input_tokens: Optional[int] = None,
    actual_output_tokens: Optional[int] = None,
    actual_total_tokens: Optional[int] = None,
    error_code: Optional[str] = None,
    settlement_idempotency_key: Optional[str] = None,
    raise_on_duplicate: bool = False,
) -> Tuple[BudgetReservationRecord, bool]:
    """Atomically settle or release a reservation, preventing duplicate settlement."""
    if target_status == BudgetReservationStatus.RESERVED:
        raise ValueError("Target settlement status cannot remain RESERVED.")

    def _op(conn: sqlite3.Connection) -> Tuple[BudgetReservationRecord, bool]:
        existing = conn.execute(
            "SELECT * FROM llm_budget_reservations WHERE reservation_id = ? LIMIT 1;",
            (reservation_id,),
        ).fetchone()
        if existing is None:
            raise ValueError(f"Unknown budget reservation '{reservation_id}'.")

        rec = _row_to_budget_record(existing)
        if rec.status != BudgetReservationStatus.RESERVED:
            if raise_on_duplicate and (
                settlement_idempotency_key is None
                or rec.settlement_idempotency_key != settlement_idempotency_key
            ):
                raise DuplicateSettlementError(
                    f"Budget reservation '{reservation_id}' was already finalized with status '{rec.status.value}'."
                )
            return rec, False

        now_iso = datetime.now(timezone.utc).isoformat()
        final_settled = (
            round(float(settled_cost_usd), 8)
            if settled_cost_usd is not None
            else rec.reserved_cost_usd
        )
        cur = conn.execute(
            """
            UPDATE llm_budget_reservations
            SET status = ?,
                settled_cost_usd = ?,
                actual_input_tokens = ?,
                actual_output_tokens = ?,
                actual_total_tokens = ?,
                cost_basis = ?,
                error_code = ?,
                settlement_idempotency_key = ?,
                settled_at = ?
            WHERE reservation_id = ? AND status = 'RESERVED';
            """,
            (
                target_status.value,
                final_settled,
                actual_input_tokens,
                actual_output_tokens,
                actual_total_tokens,
                cost_basis,
                error_code,
                settlement_idempotency_key,
                now_iso,
                reservation_id,
            ),
        )
        updated_row = conn.execute(
            "SELECT * FROM llm_budget_reservations WHERE reservation_id = ? LIMIT 1;",
            (reservation_id,),
        ).fetchone()
        assert updated_row is not None
        return _row_to_budget_record(updated_row), cur.rowcount == 1

    return run_begin_immediate(db_path, _op)


def mark_abandoned_reservations(
    *,
    db_path: str,
    application_id: Optional[str] = None,
    older_than_seconds: float = 300.0,
) -> int:
    """Transition orphaned RESERVED rows older than threshold to ABANDONED safely."""
    cutoff_ts = datetime.now(timezone.utc).timestamp() - max(0.0, older_than_seconds)
    cutoff_iso = datetime.fromtimestamp(cutoff_ts, tz=timezone.utc).isoformat()

    def _op(conn: sqlite3.Connection) -> int:
        params: List[Any] = [
            BudgetReservationStatus.ABANDONED.value,
            datetime.now(timezone.utc).isoformat(),
            cutoff_iso,
        ]
        sql = (
            "UPDATE llm_budget_reservations "
            "SET status = ?, settled_cost_usd = reserved_cost_usd, settled_at = ?, error_code = COALESCE(error_code, 'ABANDONED') "
            "WHERE status = 'RESERVED' AND created_at <= ?"
        )
        if application_id:
            sql += " AND application_id = ?"
            params.append(application_id)
        cur = conn.execute(sql + ";", params)
        return int(cur.rowcount)

    return run_begin_immediate(db_path, _op)


def get_case_budget_summary(
    application_id: str,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Return persistent call count, reserved cost, settled cost, and reservations for application_id."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    init_phase2d_tables(db_path=target)
    conn = open_sqlite_connection(target)
    try:
        rows = conn.execute(
            "SELECT * FROM llm_budget_reservations WHERE application_id = ? ORDER BY created_at ASC, rowid ASC;",
            (application_id,),
        ).fetchall()
    finally:
        conn.close()

    records = [_row_to_budget_record(r) for r in rows]
    active_calls = sum(
        1
        for r in records
        if r.status
        in (
            BudgetReservationStatus.RESERVED,
            BudgetReservationStatus.SETTLED,
            BudgetReservationStatus.FAILED,
            BudgetReservationStatus.ABANDONED,
        )
    )
    reserved_open = sum(
        r.reserved_cost_usd
        for r in records
        if r.status == BudgetReservationStatus.RESERVED
    )
    settled_total = sum(
        float(
            r.settled_cost_usd
            if r.settled_cost_usd is not None
            else r.reserved_cost_usd
        )
        for r in records
        if r.status
        in (
            BudgetReservationStatus.SETTLED,
            BudgetReservationStatus.FAILED,
            BudgetReservationStatus.ABANDONED,
        )
    )
    return {
        "application_id": application_id,
        "active_calls": active_calls,
        "reserved_open_usd": round(reserved_open, 8),
        "settled_total_usd": round(settled_total, 8),
        "committed_total_usd": round(reserved_open + settled_total, 8),
        "reservations": [r.model_dump(mode="json") for r in records],
    }


def save_case_state_snapshot(
    record: CaseStateSnapshotRecord,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
    connection: Optional[sqlite3.Connection] = None,
) -> CaseStateSnapshotRecord:
    """Persist a validated, raw-text-free LoanCaseState snapshot cleanly."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    safe_json = scrub_sensitive_text(record.state_json)

    def _op(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO case_state_snapshots (
                snapshot_id, case_id, application_id, thread_id, run_id,
                checkpoint_id, schema_version, state_version, workflow_status,
                state_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                record.snapshot_id,
                record.case_id,
                record.application_id,
                record.thread_id,
                record.run_id,
                record.checkpoint_id,
                record.schema_version,
                int(record.state_version),
                record.workflow_status,
                safe_json,
                record.created_at.isoformat(),
            ),
        )

    if connection is None:
        run_begin_immediate(target, _op)
    else:
        _op(connection)
    return record


def get_latest_case_state_snapshot(
    *,
    application_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Optional[CaseStateSnapshotRecord]:
    """Retrieve the latest persisted CaseStateSnapshotRecord by thread_id or application_id."""
    if not application_id and not thread_id:
        raise ValueError("Provide either application_id or thread_id.")
    target = db_path or resolve_sqlite_db_path(settings=settings)
    init_phase2d_tables(db_path=target)
    conn = open_sqlite_connection(target)
    try:
        if thread_id:
            row = conn.execute(
                "SELECT * FROM case_state_snapshots WHERE thread_id = ? ORDER BY state_version DESC, created_at DESC, rowid DESC LIMIT 1;",
                (thread_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM case_state_snapshots WHERE application_id = ? ORDER BY state_version DESC, created_at DESC, rowid DESC LIMIT 1;",
                (application_id,),
            ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None
    return CaseStateSnapshotRecord(
        snapshot_id=row["snapshot_id"],
        case_id=row["case_id"],
        application_id=row["application_id"],
        thread_id=row["thread_id"],
        run_id=row["run_id"],
        checkpoint_id=row["checkpoint_id"],
        schema_version=row["schema_version"],
        state_version=int(row["state_version"]),
        workflow_status=row["workflow_status"],
        state_json=row["state_json"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


_ROUTING_AUDIT_PREFIX = "llm-routing-v1:"


def save_agent_execution_audit(
    record: AgentExecutionAuditRecord,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
    connection: Optional[sqlite3.Connection] = None,
    idempotent: bool = False,
) -> AgentExecutionAuditRecord:
    """Append an immutable agent/node execution audit record to SQLite."""
    safe_err = (
        scrub_sensitive_text(record.error_message)
        if record.error_message is not None
        else None
    )
    routing_decision = record.routing_decision
    if record.provider_audit:
        # Preserve the existing column and its public text value through the history reader.
        routing_decision = _ROUTING_AUDIT_PREFIX + json.dumps(
            {
                "decision": routing_decision,
                "provider_audit": record.provider_audit.model_dump(
                    mode="json", exclude_none=True
                ),
            },
            separators=(",", ":"),
        )

    def _op(conn: sqlite3.Connection) -> None:
        if (
            idempotent
            and conn.execute(
                "SELECT 1 FROM agent_execution_audit WHERE audit_id = ?;",
                (record.audit_id,),
            ).fetchone()
        ):
            return
        conn.execute(
            """
            INSERT INTO agent_execution_audit (
                audit_id, execution_id, case_id, application_id, run_id, thread_id,
                node_name, agent_id, attempt_number, status, provider, model,
                fallback_used, input_tokens, output_tokens, total_tokens,
                estimated_cost_usd, cost_basis, duration_ms, routing_decision,
                error_code, error_message, started_at, completed_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                record.audit_id,
                record.execution_id,
                record.case_id,
                record.application_id,
                record.run_id,
                record.thread_id,
                record.node_name,
                record.agent_id,
                int(record.attempt_number),
                record.status,
                record.provider,
                record.model,
                1 if record.fallback_used else 0,
                record.input_tokens,
                record.output_tokens,
                record.total_tokens,
                record.estimated_cost_usd,
                record.cost_basis,
                record.duration_ms,
                routing_decision,
                record.error_code,
                safe_err,
                record.started_at.isoformat() if record.started_at else None,
                record.completed_at.isoformat() if record.completed_at else None,
                record.created_at.isoformat(),
            ),
        )

    if connection is None:
        run_begin_immediate(db_path or resolve_sqlite_db_path(settings=settings), _op)
    else:
        _op(connection)
    return record


def get_agent_execution_audit_history(
    *,
    application_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    run_id: Optional[str] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> List[Dict[str, Any]]:
    """Query append-only execution audit records ordered chronologically."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    init_phase2d_tables(db_path=target)

    clauses: List[str] = []
    params: List[Any] = []
    if application_id:
        clauses.append("application_id = ?")
        params.append(application_id)
    if thread_id:
        clauses.append("thread_id = ?")
        params.append(thread_id)
    if run_id:
        clauses.append("run_id = ?")
        params.append(run_id)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    conn = open_sqlite_connection(target)
    try:
        rows = conn.execute(
            f"SELECT * FROM agent_execution_audit {where_sql} ORDER BY created_at ASC, rowid ASC;",
            params,
        ).fetchall()
    finally:
        conn.close()

    history = []
    for row in rows:
        entry = {**dict(row), "fallback_used": bool(row["fallback_used"])}
        routing_decision = entry["routing_decision"]
        if isinstance(routing_decision, str) and routing_decision.startswith(
            _ROUTING_AUDIT_PREFIX
        ):
            try:
                payload = json.loads(
                    routing_decision.removeprefix(_ROUTING_AUDIT_PREFIX)
                )
                audit = WorkflowProviderAudit.model_validate(payload["provider_audit"])
                entry["routing_decision"] = payload["decision"]
                entry["provider_audit"] = audit.model_dump(mode="json")
            except (ValidationError, ValueError, KeyError, TypeError):
                entry["routing_decision"] = None
        history.append(entry)
    return history


def _clean_optional_ownership_str(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    cleaned = str(val).strip()
    return cleaned if cleaned else None


def lock_workflow_start(
    db_path: str, application_id: str, thread_id: Optional[str] = None
):
    """Exclude competing starts and profile edits while the input is captured."""
    scopes = [("start-application", application_id)]
    if thread_id is not None:
        scopes.append(("start-thread", thread_id))
    return _lock_workflow_scopes(
        db_path,
        scopes,
        _MEMORY_START_LOCK,
        "A workflow start or profile update is already in progress for this application or thread.",
    )


def lock_workflow_progress(checkpoint_path: str, thread_id: str):
    """Keep another worker from advancing the same checkpoint concurrently."""
    return _lock_workflow_scopes(
        checkpoint_path,
        [("progress", thread_id)],
        _MEMORY_PROGRESS_LOCK,
        "This workflow thread already has an active execution.",
    )


@contextmanager
def _lock_workflow_scopes(
    db_path: str, scopes: list[tuple[str, str]], memory_lock: Lock, message: str
) -> Iterator[None]:
    if db_path == ":memory:":
        if not memory_lock.acquire(blocking=False):
            raise WorkflowThreadConflictError(message)
        try:
            yield
        finally:
            memory_lock.release()
        return

    db = Path(db_path).resolve()
    with ExitStack() as handles:
        for scope, identifier in scopes:
            key = hashlib.sha256(identifier.encode()).hexdigest()
            lock_file = db.with_name(f".{db.name}.workflow-{scope}-{key}.lock")
            fd = os.open(lock_file, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            handles.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorkflowThreadConflictError(message) from exc
        yield


def upsert_workflow_thread(
    *,
    thread_id: str,
    case_id: str,
    application_id: str,
    latest_run_id: Optional[str],
    workflow_status: str,
    human_review_status: str,
    current_node: Optional[str] = None,
    interrupt_reason: Optional[str] = None,
    checkpoint_db_path: Optional[str] = None,
    initiated_by_user_id: Optional[str] = None,
    initiated_by_username: Optional[str] = None,
    initiated_by_role: Optional[str] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
    connection: Optional[sqlite3.Connection] = None,
) -> Dict[str, Any]:
    """Create or update workflow thread metadata cleanly while preserving known ownership."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    now_iso = datetime.now(timezone.utc).isoformat()
    safe_reason = (
        scrub_sensitive_text(interrupt_reason) if interrupt_reason is not None else None
    )
    clean_uid = _clean_optional_ownership_str(initiated_by_user_id)
    clean_uname = _clean_optional_ownership_str(initiated_by_username)
    clean_urole = _clean_optional_ownership_str(initiated_by_role)
    if clean_urole is not None:
        clean_urole = clean_urole.upper()

    def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
        if pending_document_reconciliation(
            connection=conn, application_id=application_id
        ):
            raise WorkflowThreadConflictError(
                "Document reconciliation is pending for this application."
            )

        existing = conn.execute(
            "SELECT created_at FROM workflow_threads WHERE thread_id = ? LIMIT 1;",
            (thread_id,),
        ).fetchone()
        created_at = existing["created_at"] if existing is not None else now_iso
        conn.execute(
            """
            INSERT INTO workflow_threads (
                thread_id, case_id, application_id, latest_run_id, workflow_status,
                human_review_status, current_node, interrupt_reason, checkpoint_db_path,
                initiated_by_user_id, initiated_by_username, initiated_by_role,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                case_id = excluded.case_id,
                application_id = excluded.application_id,
                latest_run_id = excluded.latest_run_id,
                workflow_status = excluded.workflow_status,
                human_review_status = excluded.human_review_status,
                current_node = excluded.current_node,
                interrupt_reason = excluded.interrupt_reason,
                checkpoint_db_path = COALESCE(excluded.checkpoint_db_path, workflow_threads.checkpoint_db_path),
                initiated_by_user_id = COALESCE(workflow_threads.initiated_by_user_id, excluded.initiated_by_user_id),
                initiated_by_username = COALESCE(workflow_threads.initiated_by_username, excluded.initiated_by_username),
                initiated_by_role = COALESCE(workflow_threads.initiated_by_role, excluded.initiated_by_role),
                updated_at = excluded.updated_at;
            """,
            (
                thread_id,
                case_id,
                application_id,
                latest_run_id,
                workflow_status,
                human_review_status,
                current_node,
                safe_reason,
                checkpoint_db_path,
                clean_uid,
                clean_uname,
                clean_urole,
                created_at,
                now_iso,
            ),
        )
        row = conn.execute(
            "SELECT * FROM workflow_threads WHERE thread_id = ? LIMIT 1;",
            (thread_id,),
        ).fetchone()
        assert row is not None
        return dict(row)

    return (
        _op(connection) if connection is not None else run_begin_immediate(target, _op)
    )


def list_workflow_threads(
    *,
    application_id: Optional[str] = None,
    initiated_by_user_id: Optional[str] = None,
    workflow_status: Optional[str] = None,
    human_review_status: Optional[str] = None,
    limit: int = 200,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> List[Dict[str, Any]]:
    """List persisted workflow threads ordered by most recently updated with optional filters."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    init_phase2d_tables(db_path=target)

    safe_limit = max(1, min(int(limit), 1000))
    clauses: List[str] = []
    params: List[Any] = []
    if application_id:
        clauses.append("application_id = ?")
        params.append(application_id)
    if initiated_by_user_id:
        clauses.append("initiated_by_user_id = ?")
        params.append(initiated_by_user_id)
    if workflow_status:
        clauses.append("workflow_status = ?")
        params.append(workflow_status)
    if human_review_status:
        clauses.append("human_review_status = ?")
        params.append(human_review_status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(safe_limit)

    conn = open_sqlite_connection(target)
    try:
        rows = conn.execute(
            f"""SELECT *, EXISTS (
                SELECT 1 FROM document_reconciliations AS reconciliation
                WHERE reconciliation.thread_id = workflow_threads.thread_id
                  AND reconciliation.stage <> 'COMPLETE'
            ) AS reconciliation_pending
            FROM workflow_threads {where_sql} ORDER BY updated_at DESC, rowid DESC LIMIT ?;""",
            params,
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


_INFLIGHT_LOCK_STATUSES = frozenset({"resuming", "recovering"})
_RESUMABLE_THREAD_STATUSES = frozenset(
    {
        "awaiting_human_review",
        "escalated",
        "awaiting_additional_information",
    }
)
_DEFAULT_RECOVERABLE_STATUSES = frozenset(
    {
        "created",
        "intake_complete",
        "evaluating",
        "partial_complete",
        "awaiting_human_review",
        "escalated",
        "awaiting_additional_information",
        "failed",
        "running",
    }
)


def pending_document_reconciliation(
    *,
    application_id: str,
    db_path: Optional[str] = None,
    connection: Optional[sqlite3.Connection] = None,
) -> Optional[Dict[str, Any]]:
    """Read the case-wide reconciliation barrier."""

    def read(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
        row = conn.execute(
            "SELECT * FROM document_reconciliations WHERE application_id = ? AND stage <> 'COMPLETE'",
            (application_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    if connection is not None:
        return read(connection)
    target = db_path or resolve_sqlite_db_path()
    init_phase2d_tables(db_path=target)
    conn = open_sqlite_connection(target)
    try:
        return read(conn)
    finally:
        conn.close()


def _claim_workflow_thread_lock(
    *,
    thread_id: str,
    target_lock_status: str,
    allowed_statuses: Iterable[str],
    expected_human_review_status: Optional[str] = None,
    conflict_action_label: str = "operation",
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
    connection: Optional[sqlite3.Connection] = None,
) -> Optional[Dict[str, Any]]:
    """Atomically claim a workflow thread under BEGIN IMMEDIATE before exclusive execution."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    now_iso = datetime.now(timezone.utc).isoformat()
    allowed_set = set(allowed_statuses)

    def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
        row = conn.execute(
            "SELECT * FROM workflow_threads WHERE thread_id = ? LIMIT 1;",
            (thread_id,),
        ).fetchone()
        if row is None:
            return None

        if pending_document_reconciliation(
            connection=conn, application_id=row["application_id"]
        ):
            raise WorkflowThreadConflictError(
                "Document reconciliation is pending for this application."
            )

        cur_wf = str(row["workflow_status"] or "")
        cur_rev = str(row["human_review_status"] or "")
        if cur_wf in _INFLIGHT_LOCK_STATUSES:
            raise WorkflowThreadConflictError(
                f"Concurrent {cur_wf} already in progress for workflow thread '{thread_id}'."
            )
        if cur_wf not in allowed_set:
            raise WorkflowThreadConflictError(
                f"Workflow thread '{thread_id}' is in status '{cur_wf}' and is not eligible for {conflict_action_label}."
            )
        if (
            expected_human_review_status is not None
            and cur_rev != expected_human_review_status
        ):
            raise WorkflowThreadConflictError(
                f"Stale review submission on thread '{thread_id}': expected status "
                f"'{expected_human_review_status}', found '{cur_rev}'."
            )

        conn.execute(
            "UPDATE workflow_threads SET workflow_status = ?, updated_at = ? WHERE thread_id = ?;",
            (target_lock_status, now_iso, thread_id),
        )
        return dict(row)

    return (
        _op(connection) if connection is not None else run_begin_immediate(target, _op)
    )


def claim_workflow_thread_for_resume(
    *,
    thread_id: str,
    expected_human_review_status: Optional[str] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
    connection: Optional[sqlite3.Connection] = None,
) -> Optional[Dict[str, Any]]:
    """Atomically claim an interrupted workflow thread under BEGIN IMMEDIATE before resume.

    Prevents concurrent resume calls across threads/instances from advancing the same
    paused interrupt twice, and validates optimistic expected_human_review_status.
    """
    return _claim_workflow_thread_lock(
        thread_id=thread_id,
        target_lock_status="resuming",
        allowed_statuses=tuple(_RESUMABLE_THREAD_STATUSES),
        expected_human_review_status=expected_human_review_status,
        conflict_action_label="human review resume",
        db_path=db_path,
        settings=settings,
        connection=connection,
    )


def claim_workflow_thread_for_recovery(
    *,
    thread_id: str,
    allowed_statuses: Optional[Iterable[str]] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Optional[Dict[str, Any]]:
    """Atomically claim a recoverable workflow thread under BEGIN IMMEDIATE before recovery."""
    return _claim_workflow_thread_lock(
        thread_id=thread_id,
        target_lock_status="recovering",
        allowed_statuses=(
            tuple(allowed_statuses)
            if allowed_statuses is not None
            else tuple(_DEFAULT_RECOVERABLE_STATUSES)
        ),
        conflict_action_label="workflow recovery",
        db_path=db_path,
        settings=settings,
    )


def release_workflow_thread_resume_claim(
    *,
    thread_id: str,
    workflow_status: str = "awaiting_human_review",
    human_review_status: Optional[str] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> None:
    """Restore workflow_threads status if pre-resume/recovery lock must be released safely."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    now_iso = datetime.now(timezone.utc).isoformat()

    def _op(conn: sqlite3.Connection) -> None:
        reconciliation = conn.execute(
            "SELECT 1 FROM document_reconciliations WHERE thread_id = ? AND stage <> 'COMPLETE'",
            (thread_id,),
        ).fetchone()
        if reconciliation is not None:
            return
        if human_review_status is not None:
            conn.execute(
                "UPDATE workflow_threads SET workflow_status = ?, human_review_status = ?, updated_at = ? "
                "WHERE thread_id = ? AND workflow_status IN ('resuming', 'recovering');",
                (workflow_status, human_review_status, now_iso, thread_id),
            )
        else:
            conn.execute(
                "UPDATE workflow_threads SET workflow_status = ?, updated_at = ? "
                "WHERE thread_id = ? AND workflow_status IN ('resuming', 'recovering');",
                (workflow_status, now_iso, thread_id),
            )

    run_begin_immediate(target, _op)


def claim_linked_correction_slot(
    *,
    correction_thread_id: str,
    case_id: str,
    application_id: str,
    correction_run_id: str,
    parent_thread_id: str,
    parent_review_id: str,
    human_review_status: str,
    interrupt_reason: str,
    checkpoint_db_path: Optional[str] = None,
    initiated_by_user_id: Optional[str] = None,
    initiated_by_username: Optional[str] = None,
    initiated_by_role: Optional[str] = None,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Atomically reserve an immutable linked-correction thread under BEGIN IMMEDIATE.

    Prevents concurrent correction requests targeting the same `parent_review_id`
    from racing past non-atomic read checks and both succeeding.
    """
    target = db_path or resolve_sqlite_db_path(settings=settings)
    now_iso = datetime.now(timezone.utc).isoformat()
    safe_reason = scrub_sensitive_text(interrupt_reason)
    clean_uid = _clean_optional_ownership_str(initiated_by_user_id)
    clean_uname = _clean_optional_ownership_str(initiated_by_username)
    clean_urole = _clean_optional_ownership_str(initiated_by_role)
    if clean_urole is not None:
        clean_urole = clean_urole.upper()
    rev_pattern = re.compile(rf"(?:^|\s)review={re.escape(parent_review_id)}(?:$|\s)")

    def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
        has_rev_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='human_review_events' LIMIT 1;"
        ).fetchone()
        if has_rev_tbl is not None:
            existing_rev = conn.execute(
                "SELECT review_id FROM human_review_events WHERE parent_review_id = ? AND is_correction = 1 LIMIT 1;",
                (parent_review_id,),
            ).fetchone()
            if existing_rev is not None:
                raise WorkflowThreadConflictError(
                    f"Duplicate correction blocked: review '{parent_review_id}' already corrected by '{existing_rev['review_id']}'."
                )

        existing_rows = conn.execute(
            "SELECT thread_id, interrupt_reason FROM workflow_threads WHERE application_id = ?;",
            (application_id,),
        ).fetchall()
        for existing_row in existing_rows:
            existing_tid = str(existing_row["thread_id"] or "")
            if existing_tid == correction_thread_id:
                raise WorkflowThreadConflictError(
                    f"Linked correction thread '{correction_thread_id}' already exists."
                )
            reason_txt = str(existing_row["interrupt_reason"] or "")
            if rev_pattern.search(reason_txt):
                raise WorkflowThreadConflictError(
                    f"Duplicate correction blocked: review '{parent_review_id}' already claimed by thread '{existing_tid}'."
                )

        conn.execute(
            """
            INSERT INTO workflow_threads (
                thread_id, case_id, application_id, latest_run_id, workflow_status,
                human_review_status, current_node, interrupt_reason, checkpoint_db_path,
                initiated_by_user_id, initiated_by_username, initiated_by_role,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                correction_thread_id,
                case_id,
                application_id,
                correction_run_id,
                "correcting",
                human_review_status,
                "linked_correction",
                safe_reason,
                checkpoint_db_path,
                clean_uid,
                clean_uname,
                clean_urole,
                now_iso,
                now_iso,
            ),
        )
        claimed = conn.execute(
            "SELECT * FROM workflow_threads WHERE thread_id = ? LIMIT 1;",
            (correction_thread_id,),
        ).fetchone()
        assert claimed is not None
        return dict(claimed)

    return run_begin_immediate(target, _op)


def release_linked_correction_slot(
    *,
    correction_thread_id: str,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> None:
    """Remove an uncommitted 'correcting' claim row if correction execution aborted early."""
    target = db_path or resolve_sqlite_db_path(settings=settings)

    def _op(conn: sqlite3.Connection) -> None:
        conn.execute(
            "DELETE FROM workflow_threads WHERE thread_id = ? AND workflow_status = 'correcting';",
            (correction_thread_id,),
        )

    run_begin_immediate(target, _op)


def get_workflow_thread(
    thread_id: str,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Optional[Dict[str, Any]]:
    """Retrieve workflow thread metadata row cleanly."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    init_phase2d_tables(db_path=target)
    conn = open_sqlite_connection(target)
    try:
        row = conn.execute(
            "SELECT * FROM workflow_threads WHERE thread_id = ? LIMIT 1;",
            (thread_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row is not None else None


def get_workflow_thread_by_run_id(
    run_id: str,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Optional[Dict[str, Any]]:
    """Retrieve workflow thread associated with a workflow run_id (latest_run_id or snapshot)."""
    if not run_id:
        return None
    target = db_path or resolve_sqlite_db_path(settings=settings)
    init_phase2d_tables(db_path=target)
    conn = open_sqlite_connection(target)
    try:
        row = conn.execute(
            "SELECT * FROM workflow_threads WHERE latest_run_id = ? ORDER BY updated_at DESC, rowid DESC LIMIT 1;",
            (run_id,),
        ).fetchone()
        if row is not None:
            return dict(row)
        snap_row = conn.execute(
            "SELECT thread_id FROM case_state_snapshots WHERE run_id = ? ORDER BY state_version DESC, rowid DESC LIMIT 1;",
            (run_id,),
        ).fetchone()
        if snap_row is not None and snap_row["thread_id"]:
            t_row = conn.execute(
                "SELECT * FROM workflow_threads WHERE thread_id = ? LIMIT 1;",
                (snap_row["thread_id"],),
            ).fetchone()
            if t_row is not None:
                return dict(t_row)
    finally:
        conn.close()
    return None


def get_latest_workflow_thread_for_application(
    application_id: str,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
    connection: Optional[sqlite3.Connection] = None,
) -> Optional[Dict[str, Any]]:
    """Retrieve most recently updated workflow thread for application_id."""

    def read(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
        row = conn.execute(
            "SELECT * FROM workflow_threads WHERE application_id = ? ORDER BY updated_at DESC, rowid DESC LIMIT 1;",
            (application_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    if connection is not None:
        return read(connection)
    target = init_phase2d_tables(db_path=db_path, settings=settings)
    conn = open_sqlite_connection(target)
    try:
        return read(conn)
    finally:
        conn.close()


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
                raise ApplicationDocumentConflictError(clean_name)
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
                    _clean_optional_ownership_str(uploaded_by_user_id),
                    _clean_optional_ownership_str(uploaded_by_username),
                    _clean_optional_ownership_str(uploaded_by_role),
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
                    _clean_optional_ownership_str(uploaded_by_user_id),
                    _clean_optional_ownership_str(uploaded_by_username),
                    _clean_optional_ownership_str(uploaded_by_role),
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
        return run_begin_immediate(
            db_path or resolve_sqlite_db_path(settings=settings), _op
        )
    return _op(connection)


def list_application_documents(
    application_id: str,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> List[Dict[str, Any]]:
    """Return ordered document manifest rows for an applicant."""
    target = db_path or resolve_sqlite_db_path(settings=settings)
    init_phase2d_tables(db_path=target)
    conn = open_sqlite_connection(target)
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
    target = db_path or resolve_sqlite_db_path(settings=settings)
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
        _op(connection) if connection is not None else run_begin_immediate(target, _op)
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
    target = db_path or resolve_sqlite_db_path(settings=settings)
    init_phase2d_tables(db_path=target)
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
                raise ApplicationDocumentConflictError(fname)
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

    return run_begin_immediate(target, _op)


__all__ = [
    "BudgetConstraintViolationError",
    "DuplicateSettlementError",
    "WorkflowThreadConflictError",
    "claim_linked_correction_slot",
    "claim_workflow_thread_for_recovery",
    "claim_workflow_thread_for_resume",
    "get_agent_execution_audit_history",
    "get_case_budget_summary",
    "get_latest_case_state_snapshot",
    "get_latest_workflow_thread_for_application",
    "get_unincorporated_application_documents",
    "get_workflow_thread",
    "get_workflow_thread_by_run_id",
    "init_phase2d_tables",
    "list_application_documents",
    "list_workflow_threads",
    "mark_abandoned_reservations",
    "mark_application_documents_processed",
    "open_sqlite_connection",
    "release_linked_correction_slot",
    "release_workflow_thread_resume_claim",
    "reserve_llm_budget",
    "resolve_checkpoint_db_path",
    "resolve_sqlite_db_path",
    "run_begin_immediate",
    "save_agent_execution_audit",
    "save_case_state_snapshot",
    "settle_llm_budget",
    "upsert_application_document",
    "upsert_workflow_thread",
]
