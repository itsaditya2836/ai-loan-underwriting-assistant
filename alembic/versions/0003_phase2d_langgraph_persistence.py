"""Phase 2D migration: LangGraph persistence, execution audit, and atomic budget ledger tables.

Revision ID: 0003_phase2d_langgraph_persistence
Revises: 0002_stage8_hardening
Create Date: 2026-12-04

NOTE: LangGraph's `SqliteSaver` manages its own internal `checkpoints` and `writes` tables
inside the configured SQLite database alongside these application-owned Alembic tables.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from app.database.schema import (
    agent_execution_audit_table,
    case_state_snapshots_table,
    llm_budget_reservations_table,
    workflow_threads_table,
)

revision: str = "0003_phase2d_langgraph_persistence"
down_revision: Union[str, Sequence[str], None] = "0002_stage8_hardening"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW_TABLES = (
    case_state_snapshots_table,
    agent_execution_audit_table,
    llm_budget_reservations_table,
    workflow_threads_table,
)


def upgrade() -> None:
    """Create Phase 2D snapshot, execution audit, budget reservation, and thread tracking tables."""
    bind = op.get_bind()
    if op.get_context().as_sql:
        for tbl in _NEW_TABLES:
            tbl.create(bind, checkfirst=False)
        return

    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for tbl in _NEW_TABLES:
        if tbl.name not in existing_tables:
            tbl.create(bind, checkfirst=True)

    if bind.dialect.name == "sqlite":
        op.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_agent_execution_audit_no_update
            BEFORE UPDATE ON agent_execution_audit
            BEGIN
                SELECT RAISE(ABORT, 'Audit table agent_execution_audit is append-only; UPDATE is prohibited.');
            END;
            """)
        op.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_agent_execution_audit_no_delete
            BEFORE DELETE ON agent_execution_audit
            BEGIN
                SELECT RAISE(ABORT, 'Audit table agent_execution_audit is append-only; DELETE is prohibited.');
            END;
            """)


def downgrade() -> None:
    """Drop Phase 2D triggers and persistence tables safely."""
    bind = op.get_bind()
    if not op.get_context().as_sql and bind.dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS trg_agent_execution_audit_no_update;")
        op.execute("DROP TRIGGER IF EXISTS trg_agent_execution_audit_no_delete;")

    if op.get_context().as_sql:
        for tbl in reversed(_NEW_TABLES):
            op.drop_table(tbl.name)
        return

    existing = set(sa.inspect(bind).get_table_names())
    for tbl in reversed(_NEW_TABLES):
        if tbl.name in existing:
            op.drop_table(tbl.name)
