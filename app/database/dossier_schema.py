"""SQLite schema shared by runtime initialization and Alembic revision 0007."""

DOSSIER_DDL = (
    """
    CREATE TABLE IF NOT EXISTS document_upload_batches (
        batch_id TEXT PRIMARY KEY,
        application_id TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        staging_name TEXT NOT NULL,
        request_key_hash TEXT,
        content_digest TEXT NOT NULL,
        items_json TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN (
            'PREPARED', 'PUBLISHING', 'COMMITTED', 'QUARANTINED', 'CONFLICT'
        )),
        receipt_json TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (application_id, actor_id, request_key_hash),
        CHECK ((state = 'COMMITTED') = (receipt_json IS NOT NULL))
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_document_upload_batches_case_state
        ON document_upload_batches (application_id, state)
    """,
    """
    CREATE TABLE IF NOT EXISTS document_dossier_events (
        event_id INTEGER PRIMARY KEY,
        application_id TEXT NOT NULL,
        batch_id TEXT REFERENCES document_upload_batches (batch_id),
        actor_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_document_dossier_events_no_update
        BEFORE UPDATE ON document_dossier_events
        BEGIN SELECT RAISE(ABORT, 'Document dossier events are append-only'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_document_dossier_events_no_delete
        BEFORE DELETE ON document_dossier_events
        BEGIN SELECT RAISE(ABORT, 'Document dossier events are append-only'); END
    """,
)
