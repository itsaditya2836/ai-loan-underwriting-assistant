"""Persist authorized cross-store conflict reconciliation operations."""

from alembic import op
from app.database.reconciliation_schema import RECONCILIATION_DDL

revision = "0008_conflict_reconciliation"
down_revision = "0007_phase3e_document_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().dialect.name == "sqlite":
        for statement in RECONCILIATION_DDL:
            op.execute(statement)


def downgrade() -> None:
    if op.get_context().dialect.name != "sqlite":
        return
    if (
        op.get_bind()
        .exec_driver_sql("SELECT EXISTS(SELECT 1 FROM document_reconciliations)")
        .scalar()
    ):
        raise RuntimeError(
            "Reconciliation history exists. Restore a verified pre-upgrade backup instead."
        )
    op.execute("DROP TABLE document_reconciliations")
