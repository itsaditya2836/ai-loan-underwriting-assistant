# Phase 3D-A.1 — Document upload integrity and transactional consistency

**Verified 6 December 2026, Asia/Kolkata**

## Readiness verdict

**GO for the separately authorized Phase 3D-B standalone smoke tests. GO for subsequent supervised, synthetic-only workflow testing after the selected provider passes its standalone smoke test.** Use a disposable database, checkpoint store and dossier directory. If an upload is interrupted or its result is uncertain, stop processing that test dossier until its files and manifest are checked. **NO-GO for unattended workflow testing or live processing of applicant records.** The filesystem and SQLite still have a crash recovery window.

The two Phase 3D-A blockers were reproduced and remediated. Providers remained disabled for this work, the two optional live smoke tests were skipped, and Phase 3D-B was not started.

## Reproduction and root causes

Both reproductions ran against a disposable copy of the pre-change code and used real FastAPI requests with isolated SQLite and synthetic PDFs.

| Defect | Observed result and root cause |
| --- | --- |
| Silent original overwrite | Two pre-workflow uploads of different bytes to `same.pdf` returned HTTP 201. The destination contained the second PDF, and the original manifest record now carried the second hash. The route checked for collisions only during escalation, then used `shutil.copyfile` on the final pathname and upserted the existing row. |
| Partial batch commit | A fault injected on the second manifest write returned HTTP 500. Cleanup removed the first new PDF, but its manifest record remained. Each upsert opened and committed a separate SQLite transaction. The file cleanup could not roll back a committed row. |

## Filename policy and batch consistency

An existing normalized filename returns HTTP 409 with a `DOCUMENT_FILENAME_CONFLICT` error and advice to use a different filename for corrective evidence. The policy applies before workflow start and during supplementary upload. A manifest-only name and a disk-only name also block reuse. Duplicate normalized names within a single request return HTTP 400. Existing normalization is used throughout. Atomic publication also respects the case and name equivalence rules of the underlying filesystem. Different filenames containing identical bytes still receive duplicate-content metadata. Only the existing reviewer-authorized reconciliation can mark evidence superseded.

1. The route checks ownership and dossier status. It streams in bounded 64 KiB reads into a private, hidden staging directory on the dossier filesystem. All candidates must pass structural PDF validation before publication.
2. A worker thread acquires a SQLite `BEGIN IMMEDIATE` writer transaction. The route rechecks the current LangGraph dossier state, manifest and destination names under the transaction. It inserts manifest rows without updating existing evidence and adds the supplementary success audit on the same connection.
3. The route publishes complete staged PDFs using `os.link`, which creates the final name atomically and fails if the destination already exists. It commits the manifest rows and supplementary success audit together once all links succeed. Original uploads retain the prior behavior of having no supplementary audit event.
4. On a normal failure before the commit finishes, SQLite rolls back the batch. Filesystem compensation removes only successfully published links belonging to the failed request. It confirms the destination and the private staged file have the same inode before unlinking. Rejected or failed supplementary uploads may record a separate failed event. Responses carry safe error text instead of database or filesystem exceptions.

The Streamlit intake distinguishes an upload filename collision from an applicant or workflow conflict. It directs the user to rename corrective evidence while keeping the current application ID.

## Concurrency and recovery boundaries

Workers sharing the same SQLite workflow store serialize the manifest check, write and publication section. The database uniqueness constraint on application ID and filename protects the manifest. The filesystem link operation protects existing bytes even if another writer creates a destination after the preflight check. The verified deployment boundary is application workers sharing one local SQLite database and one trusted, hard-link-capable local document store. Separate database replicas, network filesystems with incompatible link or locking semantics, and direct external modification of the dossier are outside that guarantee.

| Failure boundary | Verified or expected outcome |
| --- | --- |
| Manifest insert or supplementary audit insert fails | Entire SQL transaction rolls back. Publication has not started. Prior files, rows and audits stay intact. |
| Later file publication fails or a destination appears | Earlier links created by the failed request are removed and all new rows roll back. The request leaves the other writer's file alone. |
| Commit fails with an open transaction | The request compensates its links while still holding the writer lock, then rolls back. |
| Commit succeeds but raises on acknowledgement | The request checks its inserted record IDs and returns success when it confirms the whole batch committed. It preserves the published PDFs and success audit. If the database outcome cannot be determined, it retains the files for verification. |
| Process stops after publishing a link but before SQLite commit | SQLite can roll back the uncommitted rows while final PDF names remain on disk. Private staging can also remain. The legacy directory scan can see unmanifested PDFs, so a dossier with an interrupted upload must be reconciled before processing it. |
| Process stops after SQLite commit | The committed manifest, success audit and linked PDFs remain under ordinary process termination. Temporary links may remain in the hidden staging directory and the client may miss the receipt. A retry with the same filename returns 409. Whole-host power loss, storage failure and rollback cleanup I/O errors were outside fault testing. |

The smallest follow-on for automatic crash recovery is a durable per-batch intent in the private staging directory, with pre-commit record IDs, destination names and expected hashes. On startup or before dossier use, a reconciler holding the same writer lock can verify which links belong to the intent, quarantine its uncommitted links, and clear staging for committed batches. This should gate intake for unresolved intents and preserve legacy disk-only evidence outside those intents. This phase exercised ordinary failure compensation and commit acknowledgement. It does not claim atomicity across SQLite and the filesystem on process interruption.

## Changes and verification

| File | Purpose |
| --- | --- |
| [app/api/routes/documents.py](../../../app/api/routes/documents.py) | Uniform conflict handling, private staging, no-overwrite links, transactional publication, rollback, and safe errors. |
| [app/database/workflow_store.py](../../../app/database/workflow_store.py) | Transaction-aware manifest and audit writes, insert-only upload semantics, and the lifecycle read on the writer connection. |
| [app/ui/views_intake.py](../../../app/ui/views_intake.py) | Name-specific conflict guidance in the existing intake workflow. |
| [tests/test_phase3d_upload_integrity.py](../../../tests/test_phase3d_upload_integrity.py) | API regressions, synchronized races, and controlled storage and commit failures. |
| [tests/test_phase3c_remediation.py](../../../tests/test_phase3c_remediation.py) | Adds original filename collision rejection to the existing upload, workflow start, review escalation, corrective upload, reprocessing and authorized conflict reconciliation scenario. |

All 13 new upload-integrity cases passed. They covered differing and identical bytes at the same normalized name, a renamed binary duplicate, mixed batches, both manifest-only and filesystem-only collisions, simultaneous uploads from separate worker processes, concurrent distinct names, a second manifest insert failure, and publication, commit, audit and post-commit acknowledgement failures. The synchronized same-name race produced exactly one HTTP 201 and one 409, with the winning manifest hash matching the winning PDF. The targeted regression run passed with **169 passed and 2 skipped**. It included ownership and finalized-dossier restrictions, supplementary reprocessing and verification reset, reconciliation, traversal, oversized, corrupt, encrypted and zero-page PDFs, Streamlit, hybrid agents, and provider and budget checks.

The full offline suite finished with **498 passed, 2 skipped** in 62.22 seconds on Python 3.14.6. Both skips were optional live-provider smoke tests. Ruff, Black across 181 Python files, and `pip check` passed. A fresh isolated SQLite database upgraded through `0006_phase3c_conflict_reconciliation` and passed SQLite integrity, foreign-key and manifest uniqueness checks. The existing isolated upgrade/downgrade regression also passed. No migration was needed.

## Repository and protected artifacts

Branch `main` remained at `736378940d97f01d93ee9ce9e638799cbafc7aff`. The initial standard Git status contained 96 entries. All remained present at completion. The new tests and this report brought the total to 98. Existing changes were retained and the provider, prompt, privacy and budget code from Phase 3D-A was left intact.

| Protected artifact | Before/after SHA-256 comparison |
| --- | --- |
| `.env` | Match |
| `loan_underwriting.db` | Match |
| `test_stage7.db` and its `-wal` and `-shm` sidecars | All matched |
| `Phase 1.pptx` | Match |
| `models/risk_model.joblib` and `models/risk_model_metadata.json` | Both matched |

Tests used copied documents, isolated SQLite state and a Python audit hook that blocks outgoing internet sockets. External credentials were blank, provider flags were disabled, and live-test opt-in was off. No external requests or provider credits were used.
