"""Explicit manifest enrollment of known synthetic evidence in disposable test stores."""

import hashlib
from pathlib import Path

import pymupdf

from app.database.workflow_store import (
    resolve_sqlite_db_path,
    run_begin_immediate,
    upsert_application_document,
)
from config.settings import get_settings


def copy_dossier_with_reference(
    source: Path, destination: Path, *, omit: tuple[str, ...] = ()
) -> None:
    """Copy native-text catalogue PDFs with IDs matching the test application."""
    destination.mkdir(parents=True, exist_ok=True)
    for pdf in source.glob("*.pdf"):
        if pdf.name in omit:
            continue
        with pymupdf.open(pdf) as document:
            for page in document:
                for xref in page.get_contents():
                    content = document.xref_stream(xref)
                    document.update_stream(
                        xref,
                        content.replace(
                            source.name.encode(), destination.name.encode()
                        ),
                    )
            document.save(destination / pdf.name)


def enroll_fixture_dossiers(*directories: Path, db_path: str | None = None) -> None:
    target = db_path or resolve_sqlite_db_path()

    def enroll(connection):
        for directory in directories:
            for pdf in sorted(directory.glob("*.pdf")):
                if connection.execute(
                    "SELECT 1 FROM application_documents WHERE application_id = ? AND filename = ?",
                    (directory.name, pdf.name),
                ).fetchone():
                    continue
                data = pdf.read_bytes()
                upsert_application_document(
                    application_id=directory.name,
                    filename=pdf.name,
                    file_path=str(pdf.resolve()),
                    sha256=hashlib.sha256(data).hexdigest(),
                    size_bytes=len(data),
                    connection=connection,
                    insert_only=True,
                )

    run_begin_immediate(target, enroll)


def enroll_catalogue(db_path, application_id=None):
    root = Path(get_settings().documents_base_dir)
    directories = (
        [root / application_id]
        if application_id
        else list(root.glob("APP[0-9][0-9][0-9][0-9]"))
    )
    enroll_fixture_dossiers(*directories, db_path=str(db_path))
