"""Atomic LLM budget reservations and settlement (split from workflow_store, audit F-22)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Tuple,
)

# Shared primitives stay in workflow_store; imported as a module so either
# module can be imported first without a circular-import failure.
from app.database import workflow_store as _ws  # noqa: E402
from app.schemas.persistence import (
    BudgetReservationRecord,
    BudgetReservationStatus,
)
from app.utils.helpers import get_logger
from config.settings import Settings

logger = get_logger("app.database.workflow_store")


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
            raise _ws.BudgetConstraintViolationError(
                "CALL_LIMIT_EXCEEDED",
                f"Case '{application_id}' reached persistent LLM call limit ({active_calls}/{max_calls_per_case}).",
            )

        if max_cost_per_case is not None and (
            committed_cost + float(reserved_cost_usd) > float(max_cost_per_case) + 1e-12
        ):
            raise _ws.BudgetConstraintViolationError(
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

    return _ws.run_begin_immediate(db_path, _op)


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
                raise _ws.DuplicateSettlementError(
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

    return _ws.run_begin_immediate(db_path, _op)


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

    return _ws.run_begin_immediate(db_path, _op)


def get_case_budget_summary(
    application_id: str,
    *,
    db_path: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> Dict[str, Any]:
    """Return persistent call count, reserved cost, settled cost, and reservations for application_id."""
    target = db_path or _ws.resolve_sqlite_db_path(settings=settings)
    _ws.init_phase2d_tables(db_path=target)
    conn = _ws.open_sqlite_connection(target)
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
