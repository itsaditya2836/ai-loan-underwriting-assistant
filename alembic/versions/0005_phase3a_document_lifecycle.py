"""Phase 3A migration: add application_documents manifest table for supplementary lifecycle.

Revision ID: 0005_phase3a_document_lifecycle
Revises: 0004_phase2e_workflow_ownership
Create Date: 2026-12-06

Adds idempotent `application_documents` table and indexes to track original and
supplementary uploaded PDFs, deduplication hashes, extraction outcomes, uploader
attribution, and workflow incorporation lineage.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0005_phase3a_document_lifecycle"
down_revision: Union[str, Sequence[str], None] = "0004_phase2e_workflow_ownership"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create application_documents table and indexes idempotently."""
    bind = op.get_bind()
    if op.get_context().as_sql:
        return

    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "application_documents" not in tables:
        op.create_table(
            "application_documents",
            sa.Column("document_record_id", sa.String(80), primary_key=True),
            sa.Column("application_id", sa.String(64), nullable=False),
            sa.Column("filename", sa.String(255), nullable=False),
            sa.Column("file_path", sa.String(512), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False),
            sa.Column(
                "origin_type", sa.String(32), nullable=False, server_default="ORIGINAL"
            ),
            sa.Column("document_type", sa.String(64), nullable=True),
            sa.Column("classification_status", sa.String(32), nullable=True),
            sa.Column("classification_confidence", sa.Float(), nullable=True),
            sa.Column(
                "processing_status",
                sa.String(32),
                nullable=False,
                server_default="UPLOADED",
            ),
            sa.Column("processing_error", sa.Text(), nullable=True),
            sa.Column("uploaded_by_user_id", sa.String(64), nullable=True),
            sa.Column("uploaded_by_username", sa.String(64), nullable=True),
            sa.Column("uploaded_by_role", sa.String(32), nullable=True),
            sa.Column("source_thread_id", sa.String(128), nullable=True),
            sa.Column("source_review_id", sa.String(128), nullable=True),
            sa.Column("incorporated_in_run_id", sa.String(128), nullable=True),
            sa.Column("incorporated_in_thread_id", sa.String(128), nullable=True),
            sa.Column("incorporated_at", sa.String(64), nullable=True),
            sa.Column("uploaded_at", sa.String(64), nullable=False),
            sa.Column("updated_at", sa.String(64), nullable=False),
            sa.UniqueConstraint("application_id", "filename", name="uq_app_doc_name"),
        )
    existing_idx = {
        idx["name"] for idx in inspector.get_indexes("application_documents")
    }
    if "idx_app_docs_app" not in existing_idx:
        op.create_index(
            "idx_app_docs_app",
            "application_documents",
            ["application_id", "uploaded_at"],
        )
    if "idx_app_docs_sha" not in existing_idx:
        op.create_index(
            "idx_app_docs_sha",
            "application_documents",
            ["application_id", "sha256"],
        )


def downgrade() -> None:
    """Drop application_documents table and indexes safely."""
    bind = op.get_bind()
    if op.get_context().as_sql:
        return

    inspector = sa.inspect(bind)
    if "application_documents" in set(inspector.get_table_names()):
        existing_idx = {
            idx["name"] for idx in inspector.get_indexes("application_documents")
        }
        for idx_name in ("idx_app_docs_sha", "idx_app_docs_app"):
            if idx_name in existing_idx:
                op.drop_index(idx_name, table_name="application_documents")
        op.drop_table("application_documents")
