# Security, integrity and operating limits

## Document upload and recovery

The authorized upload API streams bounded batches into private staging, checks PDF structure and size, and normalizes case-local filenames. Under a dossier lock, durable intent precedes file publication. Publication uses non-overwriting links. A later SQLite transaction records committed manifest rows, receipt and history. Recovery removes a public link only when the retained staged file and its identity and hash establish attribution. Unknown contents stay intact. Unresolved state blocks underwriting. [Upload route](../app/api/routes/documents.py) · [Dossier service](../app/document_processing/dossier.py) · [Recovery verification](reports/phase-3e/phase3e_b_final_remediation_report.md)

### Diagram 7 · Upload and recovery sequence

```mermaid
sequenceDiagram
    participant O as Authenticated uploader
    participant A as Application upload and dossier service
    participant S as Private staging and dossier filesystem
    participant D as Application SQLite
    O->>A: Upload PDFs for owned or permitted case
    A->>S: Stream and validate staged files
    A->>D: Commit PREPARED then PUBLISHING intent
    A->>S: Publish non-overwriting links
    alt Publication and database commit complete
        A->>D: Commit manifest, receipt and event
        A-->>O: Return receipt
    else Process stops before commit
        A->>D: Recovery reads pending intent
        A->>S: Verify public and staged identity and hash
        alt Incomplete publication attributable
            A->>S: Remove attributed public links, keep staged bytes
            A->>D: Record QUARANTINED
        else Attribution uncertain
            A->>D: Record CONFLICT and refuse intake
        end
    end
```

A keyed retry of the same authorized committed batch can replay its receipt. Before initial or supplementary processing, the service copies bounded bytes from no-follow descriptors into a private snapshot and compares them to committed SHA-256 values. Classification, OCR and extraction read the verified copy. Missing, unknown, foreign, symlinked, changed or unresolved content is refused. Processing cannot rewrite a committed hash or silently add an unknown manifest item. Source paths, user IDs, review IDs and corrective-file provenance are attributed where applicable. [Dossier verification](../app/document_processing/dossier.py) · [Manifest updates](../app/database/workflow_store.py)

## Ownership and Maker-Checker

FastAPI evaluates permissions and object ownership using the authenticated identity, including access to documents, workflows and history. Workflow claims coordinate concurrent changes. A Maker cannot act as Checker on their own initiation or submission. The review endpoint checks permitted actions, attribution and expected state. The workflow retains automated recommendation, execution status, review status and the human decision as distinct values. Approval can rerun post-review verification before finalizing. Corrections and reconciliation are attributed and append history. [Permissions](../app/auth/permissions.py) · [API authorization](../app/api/dependencies.py) · [Workflow coordinator](../app/api/workflow_coordinator.py)

### Diagram 8 · Human review and Maker-Checker

```mermaid
sequenceDiagram
    participant M as Maker
    participant A as FastAPI
    participant G as LangGraph
    participant C as Checker
    participant D as Persistence and audit
    M->>A: Start owned application workflow
    A->>G: Start case and attribute initiator
    G->>D: Persist state and review interrupt
    M->>A: Attempt own-case approval
    A-->>M: Reject Maker self-review
    C->>A: Submit authorized action and reason
    A->>G: Claim and resume checkpoint with server actor
    G->>D: Record review event and state transitions
    G-->>A: Return human status and automated recommendation separately
```

## Authentication and refresh

Passwords are hashed with Argon2id. The login path checks account status and rate controls, and issues JWT access and refresh tokens. Bearer validation checks the active user and token version. The database stores refresh hashes. Rotation claims one unexpired, unrevoked predecessor conditionally and inserts its successor in the same transaction. Reuse revokes the user’s refresh family and increments token version. Logout also revokes the family. A concurrent losing client can trigger revocation of the winner’s freshly issued pair under the replay policy. [Auth service](../app/auth/service.py) · [Token helpers](../app/auth/security.py) · [Auth endpoints](../app/api/routes/auth.py)

### Diagram 9 · Authentication and refresh sequence

```mermaid
sequenceDiagram
    participant U as Client
    participant A as FastAPI AuthService
    participant D as Auth database
    U->>A: Login with local account credentials
    A->>D: Check account, password hash and rate state
    A->>D: Store refresh token hash
    A-->>U: Issue access and refresh tokens
    U->>A: Refresh using valid signed token
    A->>D: Conditionally consume predecessor in transaction
    alt Valid predecessor consumed
        A->>D: Verify account version and insert hashed successor atomically
        A-->>U: Return successor pair after transaction
    else Reuse of consumed predecessor detected
        A->>D: Revoke refresh family and increment version
        A-->>U: Reject and require sign-in
    end
    U->>A: Logout with valid bearer
    A->>D: Revoke refresh family and increment version
```

## Migration and historical enrollment

Use the synthetic initializer for fresh demos. For any separately authorized migration, stop writers and take coordinated backups of application and checkpoint databases, matching WAL/SHM files, dossier tree and configuration. Preserve access controls and checksum the backup. Recover from the *copied* database family with its matching WAL when present, or use a verified quiesced backup. Rehearse against isolated storage before a cutover.

```sh
.venv/bin/alembic -x "db_url=sqlite:///${REHEARSAL_DB}" upgrade head
.venv/bin/alembic -x "db_url=sqlite:///${REHEARSAL_DB}" current
sqlite3 "${REHEARSAL_DB}" 'PRAGMA integrity_check; PRAGMA foreign_key_check;'
```

Confirm revision `0008_conflict_reconciliation`, `ok` integrity, an empty foreign-key error result, and known row and audit preservation. Do not stamp an old database blindly. A migrated schema does not establish historical PDF provenance. The enrollment tool defaults to inspection. It may enroll a historical file only when an authorized operator independently verifies the case association and expected hash and records a non-sensitive approval reference. Unknown or interrupted files require disposition. Restore a coordinated verified backup for rollback when recovery history exists, since the migration refuses to downgrade populated recovery tables. The original project databases are outside this rehearsal. [Upgrade and command details](reports/phase-3e/phase3e_b_final_remediation_report.md#migration-and-operator-commands) · [Reconciliation tool](../scripts/reconcile_dossier.py)

## Workflow recovery and historical records

The authorized `POST /api/v1/workflows/threads/{thread_id}/recover` operation reclaims a paused or abandoned workflow only after excluding an active writer. Replay preserves a validated review identity saved before dispatch and retains the original provider pin and consumption ledger. A migration creates the reconciliation journal for new authorizations. An old pending review without a durable identity, or a manifest supersession that disagrees with the checkpoint, returns 409 and requires authorized inspection. Preserve both stores and the original evidence when reviewing those records.

## Limits and safe use

| Area | Implemented boundary and remaining gap |
| --- | --- |
| Visual verification | API and connected widget tests passed. Browser access failed and no Phase 4A screenshots were captured. Theme rendering, viewport sizing and accessibility in a browser remain open. |
| Document durability | Process interruptions were tested. The design assumes a service-owned local POSIX filesystem with staging and public names on the same filesystem. Host power-loss and shared network filesystem durability remain unverified. |
| Historical evidence | Independent enrollment is required for unrecognized legacy PDFs. An old manifest row alone cannot establish the integrity of undocumented earlier provenance. |
| Identifier and document delivery | Several printed-ID parsers expect `APP` plus four digits, while the workflow accepts a wider case-ID format. Missing documentary ID remains reviewable. Connected mode supplies authorized metadata and source references. Local PDF preview is not available in connected mode. |
| Provider controls | Logs and diagnostics sanitize known credential values and retained errors. Pinned case requests require persistent scope. Generic diagnostics can have optional scope, and crash-abandoned reservations may retain capacity pending reconciliation. |
| Semantic grounding and privacy | Structured output and evidence IDs do not prove semantic grounding. Even minimized prompts may contain income, obligations, ratios and risk values. Real-data privacy handling has not been validated. |
| Provider reliability and measurement | Groq structured-generation failures remain unresolved. Shared harness pacing can inflate measurements. Reported tokens and ledger estimates do not establish actual billing or remote generation latency. |
| Synthetic evaluation | The Random Forest is evaluated on synthetic cohorts, without empirical credit outcomes, real-population fairness, or probability calibration. |

The verified scope is isolated synthetic decision support with authorized review. The project makes no regulatory compliance claim. Unattended underwriting and real applicant processing remain NO-GO. [Technical audit](reports/phase-3e/phase3e_a_comprehensive_technical_audit_report.md) · [Remediation](reports/phase-3e/phase3e_b_final_remediation_report.md) · [Provider limitations](PROVIDER_ARCHITECTURE.md)
