"""Persist document publication intents, receipts, and append-only recovery events."""

from alembic import op
from app.database.dossier_schema import DOSSIER_DDL

revision = "0007_phase3e_document_recovery"
down_revision = "0006_phase3c_conflict_reconciliation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for statement in DOSSIER_DDL:
        op.execute(statement)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.exec_driver_sql(
        "SELECT EXISTS(SELECT 1 FROM document_dossier_events) "
        "OR EXISTS(SELECT 1 FROM document_upload_batches)"
    ).scalar():
        raise RuntimeError(
            "Document recovery history exists. Restore a verified pre-upgrade backup instead."
        )
    op.execute("DROP TABLE document_dossier_events")
    op.execute("DROP TABLE document_upload_batches")
