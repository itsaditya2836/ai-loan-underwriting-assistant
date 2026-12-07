"""Inspect or reconcile one dossier with explicitly authorized historical evidence.

Run as a trusted local operator against a migrated database and the matching
document store. Inspection is the default. The operator must independently
establish the historical file's case ownership and expected hash.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from app.database.workflow_store import (
    open_sqlite_connection,
    pending_document_reconciliation,
    run_begin_immediate,
    upsert_application_document,
)
from app.document_processing.dossier import (
    DossierIntegrityError,
    _fingerprint,
    dossier_directory,
    locked_dossier,
    record_dossier_event,
    recover_locked,
    set_batch_state,
)
from app.document_processing.security import PDFProcessingError, validate_pdf_structure


def _require_operator(connection, actor_id: str) -> None:
    operator = connection.execute(
        "SELECT role, is_active, is_locked FROM users WHERE user_id = ?",
        (actor_id,),
    ).fetchone()
    if (
        operator is None
        or operator["role"] != "ADMINISTRATOR"
        or not operator["is_active"]
        or operator["is_locked"]
    ):
        raise DossierIntegrityError("An active authorized administrator is required.")


def _historical_file(folder_fd: int, filename: str, expected_hash: str) -> int:
    with tempfile.TemporaryDirectory(prefix="historical-proof-") as temporary:
        snapshot = Path(temporary) / "document.pdf"
        with snapshot.open("xb") as sink:
            _, size, digest = _fingerprint(folder_fd, filename, sink)
        if digest != expected_hash:
            raise DossierIntegrityError(
                "The file does not match the independently recorded historical hash."
            )
        validate_pdf_structure(str(snapshot))
    return size


def _inventory(connection, application_id: str, folder_fd: int | None) -> dict:
    manifest = {
        row["filename"]: row
        for row in connection.execute(
            "SELECT * FROM application_documents WHERE application_id = ?",
            (application_id,),
        )
    }
    on_disk = set(os.listdir(folder_fd)) if folder_fd is not None else set()
    pdfs = {name for name in on_disk if name.lower().endswith(".pdf")}
    batches = {
        row["batch_id"]: row
        for row in connection.execute(
            "SELECT * FROM document_upload_batches WHERE application_id = ?",
            (application_id,),
        )
    }
    return {
        "manifest": manifest,
        "batches": batches,
        "unknown": pdfs - manifest.keys(),
        "missing": manifest.keys() - pdfs,
        "orphan_staging": {name for name in on_disk if name.startswith(".loan-upload-")}
        - {row["staging_name"] for row in batches.values()},
    }


def reconcile(args: argparse.Namespace) -> dict:
    directory = dossier_directory(str(args.documents), args.application)
    database = str(args.database)
    if not args.database.is_file():
        raise DossierIntegrityError("The selected migrated database does not exist.")

    def require_mutable(connection):
        _require_operator(connection, args.actor)
        if pending_document_reconciliation(
            application_id=args.application, connection=connection
        ):
            raise DossierIntegrityError(
                "Recover the pending workflow reconciliation before modifying the dossier."
            )

    with locked_dossier(directory) as fd:
        if args.apply:
            with closing(open_sqlite_connection(database)) as connection:
                require_mutable(connection)
            if not args.clear_batch:
                recover_locked(fd, args.application, database, actor_id=args.actor)
        with closing(
            sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
        ) as connection:
            connection.row_factory = sqlite3.Row
            inventory = _inventory(connection, args.application, fd)
        manifest = inventory["manifest"]
        batches = inventory["batches"]
        report = {
            "manifest_count": len(manifest),
            "missing_count": len(inventory["missing"]),
            "unrecognized_count": len(inventory["unknown"]),
            "unattributed_private_staging_count": len(inventory["orphan_staging"]),
            "batch_states": {
                batch_id: row["state"] for batch_id, row in batches.items()
            },
        }
        if args.clear_batch:
            batch = batches.get(args.clear_batch)
            if batch is None or batch["state"] != "CONFLICT":
                raise DossierIntegrityError("Select a batch currently marked CONFLICT.")
            if fd is None:
                raise DossierIntegrityError(
                    "Restore the expected dossier directory before clearing the conflict."
                )
            for item in json.loads(batch["items_json"])["documents"]:
                name = item["filename"]
                if name in manifest:
                    _historical_file(fd, name, manifest[name]["sha256"])
                elif name in inventory["unknown"]:
                    raise DossierIntegrityError(
                        "A conflicting unrecognized file is still visible. Preserve it outside intake for investigation."
                    )

            if args.apply:

                def clear(conn):
                    require_mutable(conn)
                    set_batch_state(
                        conn,
                        args.application,
                        args.clear_batch,
                        args.actor,
                        "QUARANTINED",
                    )
                    record_dossier_event(
                        conn,
                        args.application,
                        args.actor,
                        "OPERATOR_CONFIRMED_DISPOSITION",
                        batch_id=args.clear_batch,
                        detail={"evidence_reference": args.provenance},
                    )

                run_begin_immediate(database, clear)
            report["conflict_disposition_verified"] = True
        if not args.file:
            return report

        expected = dict(args.file)
        if len(expected) != len(args.file) or fd is None:
            raise DossierIntegrityError("Specify distinct PDFs in an existing dossier.")
        interrupted_names = {
            item["filename"]
            for batch in batches.values()
            if batch["state"] != "COMMITTED"
            for item in json.loads(batch["items_json"])["documents"]
        }
        approved = []
        for filename, digest in expected.items():
            if filename in interrupted_names:
                raise DossierIntegrityError(
                    "An interrupted upload filename cannot be enrolled as historical evidence."
                )
            historical = manifest.get(filename)
            if historical is not None and historical["sha256"] != digest:
                raise DossierIntegrityError(
                    "Historical enrollment cannot replace a recorded hash."
                )
            size = _historical_file(fd, filename, digest)
            if historical is None:
                approved.append((filename, digest, size))

        def store(conn):
            require_mutable(conn)
            for filename, digest, size in approved:
                row = upsert_application_document(
                    application_id=args.application,
                    filename=filename,
                    file_path=str(directory / filename),
                    sha256=digest,
                    size_bytes=size,
                    uploaded_by_user_id=args.actor,
                    uploaded_by_role="ADMINISTRATOR",
                    connection=conn,
                    insert_only=True,
                )
                record_dossier_event(
                    conn,
                    args.application,
                    args.actor,
                    "HISTORICAL_DOCUMENT_ENROLLED",
                    detail={
                        "document_record_id": row["document_record_id"],
                        "evidence_reference": args.provenance,
                    },
                )

        if args.apply and approved:
            run_begin_immediate(database, store)
        report["verified_for_enrollment_count"] = len(approved)
        report["enrolled_count"] = len(approved) if args.apply else 0
        return report


def _document(value: str) -> tuple[str, str]:
    name, separator, digest = value.rpartition("=")
    if (
        not name
        or not separator
        or len(digest) != 64
        or any(c not in "0123456789abcdef" for c in digest)
    ):
        raise argparse.ArgumentTypeError(
            "Use a PDF filename and a lowercase SHA-256 separated by '='."
        )
    return name, digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--documents", type=Path, required=True)
    parser.add_argument("--application", required=True)
    parser.add_argument(
        "--actor", help="Active administrator ID attributed to an approved operation"
    )
    parser.add_argument(
        "--provenance", help="Non-sensitive approval or independent evidence reference"
    )
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument("--file", action="append", type=_document)
    operations.add_argument("--clear-batch")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply and (
        not args.actor or ((args.file or args.clear_batch) and not args.provenance)
    ):
        parser.error(
            "--apply requires --actor and any historical or conflict change requires --provenance"
        )
    if args.provenance and (
        len(args.provenance) > 160 or not args.provenance.isprintable()
    ):
        parser.error("Use a short, non-sensitive approval reference.")
    try:
        print(json.dumps(reconcile(args), sort_keys=True))
    except DossierIntegrityError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, PDFProcessingError, sqlite3.Error):
        print(
            "Dossier verification failed. Check the migrated database and approved evidence.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
