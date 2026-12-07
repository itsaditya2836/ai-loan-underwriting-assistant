"""Phase 3C-B migration: add document conflict reconciliation & supersession columns.

Revision ID: 0006_phase3c_conflict_reconciliation
Revises: 0005_phase3a_document_lifecycle
Create Date: 2026-12-06

Adds minimal nullable columns to `application_documents` to record authorized
historical document conflict reconciliation / supersession without modifying
or deleting original uploaded evidence bytes or SHA-256 hashes.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0006_phase3c_conflict_reconciliation"
down_revision: Union[str, Sequence[str], None] = "0005_phase3a_document_lifecycle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SUPERSESSION_COLUMNS = (
    ("superseded_by_filename", sa.String(255)),
    ("superseded_fields_json", sa.Text()),
    ("superseded_by_user_id", sa.String(64)),
    ("superseded_by_username", sa.String(64)),
    ("superseded_by_role", sa.String(32)),
    ("superseded_reason", sa.Text()),
    ("superseded_at", sa.String(64)),
)


def upgrade() -> None:
    """Add nullable document supersession / reconciliation columns idempotently."""
    bind = op.get_bind()
    if op.get_context().as_sql:
        return

    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "application_documents" not in tables:
        return

    existing_cols = {
        col["name"] for col in inspector.get_columns("application_documents")
    }
    for col_name, col_type in _SUPERSESSION_COLUMNS:
        if col_name not in existing_cols:
            op.add_column(
                "application_documents",
                sa.Column(col_name, col_type, nullable=True),
            )


def downgrade() -> None:
    """Safely remove Phase 3C-B document supersession columns."""
    bind = op.get_bind()
    if op.get_context().as_sql:
        return

    inspector = sa.inspect(bind)
    if "application_documents" not in set(inspector.get_table_names()):
        return

    existing_cols = {
        col["name"] for col in inspector.get_columns("application_documents")
    }
    cols_to_drop = [
        name for name, _ in reversed(_SUPERSESSION_COLUMNS) if name in existing_cols
    ]
    if cols_to_drop:
        with op.batch_alter_table("application_documents") as batch_op:
            for col_name in cols_to_drop:
                batch_op.drop_column(col_name)
