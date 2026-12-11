"""Recoverable dossier publication and integrity-checked PDF snapshots.

The document store is a service-owned local POSIX filesystem. A dossier directory
lock serializes staging publication, recovery, and snapshot capture across workers.
SQLite commits record intent before any public link and receipt after all links.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator, Mapping

from app.database.workflow_store import (
    init_phase2d_tables,
    list_application_documents,
    pending_document_reconciliation,
    run_begin_immediate,
)
from app.document_processing.security import DEFAULT_MAX_FILE_SIZE_BYTES

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_BATCH_STAGING_NAME = re.compile(r"\.loan-upload-[a-zA-Z0-9_\-]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class DossierIntegrityError(RuntimeError):
    """A safe message and stable error code for the API and local workbench."""

    def __init__(self, message: str, code: str = "DOCUMENT_INTEGRITY_ERROR") -> None:
        super().__init__(message)
        self.code = code


def dossier_directory(base: str, application_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", application_id):
        raise DossierIntegrityError("Invalid application document location.")
    return Path(base).resolve() / application_id


@contextmanager
def locked_dossier(directory: Path) -> Iterator[int | None]:
    """Lock the actual directory inode, using an exclusive cross-process lock."""
    parent = directory.parent.resolve()
    try:
        base_fd = os.open(parent, _DIRECTORY_FLAGS)
    except FileNotFoundError:
        yield None
        return
    try:
        try:
            fd = os.open(directory.name, _DIRECTORY_FLAGS, dir_fd=base_fd)
        except FileNotFoundError:
            yield None
            return
        except OSError:
            raise DossierIntegrityError(
                "The application document directory is unsafe. Contact the dossier operator."
            ) from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if identity(
                os.stat(directory.name, dir_fd=base_fd, follow_symlinks=False)
            ) != identity(os.fstat(fd)):
                raise DossierIntegrityError(
                    "The application document directory changed."
                )
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(base_fd)


def identity(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino]


def _safe_pdf_name(name: str) -> bool:
    return (
        bool(name)
        and name == os.path.basename(name)
        and not name.startswith(".")
        and "\\" not in name
        and "\0" not in name
        and name.lower().endswith(".pdf")
    )


def _fingerprint(
    folder_fd: int, name: str, sink: BinaryIO | None = None
) -> tuple[list[int], int, str]:
    """Read a bounded, stable regular file through a no-follow descriptor."""
    if not _safe_pdf_name(name):
        raise DossierIntegrityError("The manifest contains an invalid PDF filename.")
    with os.fdopen(os.open(name, _FILE_FLAGS, dir_fd=folder_fd), "rb") as source:
        before = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size > DEFAULT_MAX_FILE_SIZE_BYTES
        ):
            raise DossierIntegrityError(
                "A dossier PDF is unsafe or exceeds the size limit."
            )
        digest = hashlib.sha256()
        size = 0
        while chunk := source.read(65536):
            size += len(chunk)
            if size > DEFAULT_MAX_FILE_SIZE_BYTES:
                raise DossierIntegrityError("A dossier PDF exceeds the size limit.")
            digest.update(chunk)
            if sink is not None:
                sink.write(chunk)
        after = os.fstat(source.fileno())
        visible = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
        if (
            before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
            or before.st_size != size
            or identity(visible) != identity(after)
        ):
            raise DossierIntegrityError(
                "A dossier PDF changed while it was being verified."
            )
    return identity(after), size, digest.hexdigest()


def verify_published_pdf(folder_fd: int, item: dict) -> None:
    if _fingerprint(folder_fd, item["filename"]) != (
        item["identity"],
        item["size_bytes"],
        item["sha256"],
    ):
        raise DossierIntegrityError(
            "The staged PDF changed before publication committed."
        )


def record_dossier_event(
    connection: sqlite3.Connection,
    application_id: str,
    actor_id: str,
    event_type: str,
    *,
    batch_id: str | None = None,
    detail: Mapping[str, object] | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO document_dossier_events
            (application_id, batch_id, actor_id, event_type, detail_json)
        VALUES (?, ?, ?, ?, ?)
        """,
        (application_id, batch_id, actor_id, event_type, json.dumps(detail or {})),
    )


def set_batch_state(
    connection: sqlite3.Connection,
    application_id: str,
    batch_id: str,
    actor_id: str,
    state: str,
    receipt: Mapping[str, object] | None = None,
) -> None:
    connection.execute(
        """
        UPDATE document_upload_batches
        SET state = ?, receipt_json = ?, updated_at = CURRENT_TIMESTAMP
        WHERE batch_id = ? AND application_id = ?
        """,
        (
            state,
            json.dumps(receipt) if receipt is not None else None,
            batch_id,
            application_id,
        ),
    )
    record_dossier_event(connection, application_id, actor_id, state, batch_id=batch_id)


def _open_staging(folder_fd: int, name: str, expected: list[int]) -> int | None:
    if not _BATCH_STAGING_NAME.fullmatch(name):
        raise DossierIntegrityError("The upload staging record is invalid.")
    try:
        fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=folder_fd)
    except FileNotFoundError:
        return None
    info = os.fstat(fd)
    if (
        identity(info) != expected
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        os.close(fd)
        raise DossierIntegrityError(
            "The upload staging identity could not be verified."
        )
    return fd


def _quarantine_pdf(folder_fd: int, stage_fd: int, item: dict) -> None:
    name = item["filename"]
    expected = (item["identity"], item["size_bytes"], item["sha256"])
    try:
        actual = _fingerprint(folder_fd, name)
    except FileNotFoundError:
        return
    if actual != expected:
        raise DossierIntegrityError(
            "An interrupted upload conflicts with existing evidence."
        )

    slot_fd = os.open(str(item["slot"]), _DIRECTORY_FLAGS, dir_fd=stage_fd)
    try:
        if _fingerprint(slot_fd, name) != expected:
            raise DossierIntegrityError(
                "The interrupted upload could not be attributed."
            )
        # The private staging link already holds the identical inode. Removing the
        # public name moves it out of intake without destroying the uploaded bytes.
        if (
            identity(os.stat(name, dir_fd=folder_fd, follow_symlinks=False))
            != expected[0]
        ):
            raise DossierIntegrityError(
                "The interrupted upload changed during recovery."
            )
        os.unlink(name, dir_fd=folder_fd)
    finally:
        os.close(slot_fd)


def recover_locked(
    folder_fd: int | None,
    application_id: str,
    db_path: str,
    *,
    actor_id: str = "SYSTEM",
    reconciliation_id: str | None = None,
) -> None:
    """Reconcile durable intents under the dossier lock and a SQLite writer lock."""

    def reconcile(connection: sqlite3.Connection) -> bool:
        operation = pending_document_reconciliation(
            application_id=application_id, connection=connection
        )
        if operation and operation["operation_id"] != reconciliation_id:
            raise DossierIntegrityError(
                "The dossier has a pending document reconciliation.",
                "DOCUMENT_RECONCILIATION_PENDING",
            )
        batches = connection.execute(
            """
            SELECT * FROM document_upload_batches WHERE application_id = ?
            AND state IN ('PREPARED', 'PUBLISHING', 'COMMITTED', 'CONFLICT')
            ORDER BY created_at, batch_id
            """,
            (application_id,),
        ).fetchall()
        conflict = False
        for batch in batches:
            state = batch["state"]
            info = json.loads(batch["items_json"])
            names = {item["filename"] for item in info["documents"]}
            batch_id = batch["batch_id"]
            if state == "COMMITTED":
                if folder_fd is not None:
                    try:
                        staging_fd = _open_staging(
                            folder_fd, batch["staging_name"], info["staging"]
                        )
                        if staging_fd is not None:
                            os.close(staging_fd)
                            shutil.rmtree(batch["staging_name"], dir_fd=folder_fd)
                    except (DossierIntegrityError, OSError):
                        # Committed bytes are checked independently. Leave unexpected
                        # private artifacts for the operator.
                        pass
                continue
            if state == "CONFLICT":
                conflict = True
                continue
            stage_fd = None
            try:
                if folder_fd is not None:
                    stage_fd = _open_staging(
                        folder_fd, batch["staging_name"], info["staging"]
                    )
                manifested = {
                    row[0]
                    for row in connection.execute(
                        "SELECT filename FROM application_documents WHERE application_id = ?",
                        (application_id,),
                    )
                }
                if names & manifested:
                    raise DossierIntegrityError(
                        "An interrupted upload conflicts with the manifest."
                    )
                if folder_fd is not None:
                    visible = set(os.listdir(folder_fd))
                    for item in info["documents"]:
                        if item["filename"] in visible:
                            if stage_fd is None:
                                raise DossierIntegrityError(
                                    "An interrupted upload lacks its staging proof."
                                )
                            _quarantine_pdf(folder_fd, stage_fd, item)
            except (DossierIntegrityError, OSError):
                set_batch_state(
                    connection, application_id, batch_id, actor_id, "CONFLICT"
                )
                conflict = True
            else:
                set_batch_state(
                    connection, application_id, batch_id, actor_id, "QUARANTINED"
                )
            finally:
                if stage_fd is not None:
                    os.close(stage_fd)
        return conflict

    if run_begin_immediate(db_path, reconcile):
        raise DossierIntegrityError(
            "An interrupted upload needs authorized reconciliation before underwriting.",
            "DOCUMENT_RECOVERY_REQUIRED",
        )


def recover_dossier(
    directory: Path, application_id: str, db_path: str, *, actor_id: str
) -> None:
    init_phase2d_tables(db_path=db_path)
    with locked_dossier(directory) as fd:
        recover_locked(fd, application_id, db_path, actor_id=actor_id)


def bind_snapshot_provenance(package, snapshot: str, directory: str):
    """Return evidence references to the permanent case names, not transient paths."""
    prefix = snapshot + os.sep

    def rebind(value):
        if isinstance(value, str):
            if value == snapshot:
                return directory
            return value.replace(prefix, directory + os.sep)
        if isinstance(value, dict):
            return {key: rebind(item) for key, item in value.items()}
        if isinstance(value, list):
            return [rebind(item) for item in value]
        return value

    return type(package).model_validate(rebind(package.model_dump(mode="python")))


@contextmanager
def verified_dossier(
    directory: Path,
    application_id: str,
    db_path: str,
    *,
    expected: Mapping[str, tuple[int, str]] | None = None,
    reconciliation_id: str | None = None,
) -> Iterator[tuple[str, list[dict]]]:
    """Build a private, bounded-memory snapshot from verified bytes.

    Only the local Streamlit staging path supplies an explicit expected set. All
    persistent dossiers use the committed manifest and automatic crash recovery.
    """
    # Normalize root aliases (for example macOS /var) without following the dossier leaf.
    directory = directory.parent.resolve() / directory.name
    init_phase2d_tables(db_path=db_path)
    with tempfile.TemporaryDirectory(prefix="loan-verified-") as snapshot:
        with locked_dossier(directory) as fd:
            if expected is None:
                recover_locked(
                    fd, application_id, db_path, reconciliation_id=reconciliation_id
                )
                manifest = list_application_documents(application_id, db_path=db_path)
            else:
                manifest = [
                    {
                        "filename": name,
                        "file_path": str(directory / name),
                        "size_bytes": size,
                        "sha256": sha,
                    }
                    for name, (size, sha) in expected.items()
                ]
            on_disk = (
                {name for name in os.listdir(fd) if name.lower().endswith(".pdf")}
                if fd is not None
                else set()
            )
            known = {row["filename"] for row in manifest}
            if on_disk - known:
                raise DossierIntegrityError(
                    "The dossier contains unrecognized PDFs. Ask an authorized operator to reconcile them.",
                    "DOCUMENT_PROVENANCE_REQUIRED",
                )
            if known - on_disk:
                raise DossierIntegrityError(
                    "Committed document evidence is missing. Restore verified evidence before underwriting.",
                    "DOCUMENT_MISSING",
                )
            for row in manifest:
                name, sha = row["filename"], row["sha256"]
                if (
                    not _safe_pdf_name(name)
                    or not _SHA256.fullmatch(sha)
                    or Path(os.path.abspath(row["file_path"]))
                    != directory.resolve() / name
                ):
                    raise DossierIntegrityError(
                        "A manifest entry has invalid ownership or content metadata."
                    )
                try:
                    with open(Path(snapshot) / name, "xb") as dest:
                        _, size, digest = _fingerprint(fd, name, dest)
                except OSError:
                    raise DossierIntegrityError(
                        "Committed evidence could not be verified. Restore the recorded PDF before underwriting."
                    ) from None
                if (size, digest) != (row["size_bytes"], sha):
                    raise DossierIntegrityError(
                        "A committed PDF differs from its recorded hash. Restore the recorded evidence before underwriting and submit corrections as separate authorized uploads.",
                        "DOCUMENT_HASH_MISMATCH",
                    )
        yield (
            (snapshot if fd is not None else str(Path(snapshot) / "missing")),
            manifest,
        )
