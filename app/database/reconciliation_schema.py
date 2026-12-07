"""SQLite schema shared by runtime initialization and migration 0008."""

RECONCILIATION_DDL = (
    """
    CREATE TABLE IF NOT EXISTS document_reconciliations (
        operation_id TEXT PRIMARY KEY,
        application_id TEXT NOT NULL,
        thread_id TEXT NOT NULL REFERENCES workflow_threads(thread_id),
        request_key TEXT NOT NULL UNIQUE,
        anchor_checkpoint_id TEXT NOT NULL,
        anchor_interrupt_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        stage TEXT NOT NULL CHECK (stage IN ('PREPARED', 'ADVANCING', 'RECOVERING', 'COMPLETE')),
        checkpoint_id TEXT,
        CHECK ((stage = 'COMPLETE') = (checkpoint_id IS NOT NULL))
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_document_reconciliation_pending
    ON document_reconciliations(application_id) WHERE stage <> 'COMPLETE'
    """,
)
