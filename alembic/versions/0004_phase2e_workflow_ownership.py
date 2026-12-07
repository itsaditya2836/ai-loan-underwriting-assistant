"""Phase 2E-B1 migration: add workflow thread ownership attribution columns.

Revision ID: 0004_phase2e_workflow_ownership
Revises: 0003_phase2d_langgraph_persistence
Create Date: 2026-12-04

Adds nullable ownership columns (`initiated_by_user_id`, `initiated_by_username`,
`initiated_by_role`) and index `idx_wf_threads_initiator` to `workflow_threads`.
Downgrade uses `op.batch_alter_table` so SQLite and SQLAlchemy dialects drop
added index/columns cleanly without disturbing prior Phase 2D tables or triggers.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0004_phase2e_workflow_ownership"
down_revision: Union[str, Sequence[str], None] = "0003_phase2d_langgraph_persistence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OWNERSHIP_COLUMNS = (
    ("initiated_by_user_id", sa.String(64)),
    ("initiated_by_username", sa.String(64)),
    ("initiated_by_role", sa.String(32)),
)
_INITIATOR_INDEX = "idx_wf_threads_initiator"


def upgrade() -> None:
    """Add nullable workflow initiator ownership columns and index idempotently."""
    bind = op.get_bind()
    if op.get_context().as_sql:
        # Offline DDL compilation runs 0001's create_all() against current schema.py.
        return

    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "workflow_threads" not in tables:
        return

    existing_cols = {col["name"] for col in inspector.get_columns("workflow_threads")}
    for col_name, col_type in _OWNERSHIP_COLUMNS:
        if col_name not in existing_cols:
            op.add_column(
                "workflow_threads",
                sa.Column(col_name, col_type, nullable=True),
            )

    existing_indexes = {
        idx["name"] for idx in inspector.get_indexes("workflow_threads")
    }
    if _INITIATOR_INDEX not in existing_indexes:
        op.create_index(
            _INITIATOR_INDEX,
            "workflow_threads",
            ["initiated_by_user_id"],
            unique=False,
        )


def downgrade() -> None:
    """Safely remove Phase 2E workflow ownership index and columns."""
    bind = op.get_bind()
    if op.get_context().as_sql:
        return

    inspector = sa.inspect(bind)
    if "workflow_threads" not in set(inspector.get_table_names()):
        return

    existing_indexes = {
        idx["name"] for idx in inspector.get_indexes("workflow_threads")
    }
    if _INITIATOR_INDEX in existing_indexes:
        op.drop_index(_INITIATOR_INDEX, table_name="workflow_threads")

    existing_cols = {col["name"] for col in inspector.get_columns("workflow_threads")}
    cols_to_drop = [
        name for name, _ in reversed(_OWNERSHIP_COLUMNS) if name in existing_cols
    ]
    if cols_to_drop:
        with op.batch_alter_table("workflow_threads") as batch_op:
            for col_name in cols_to_drop:
                batch_op.drop_column(col_name)
