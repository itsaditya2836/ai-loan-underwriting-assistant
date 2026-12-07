# Phase 3E-B — Data integrity, authentication and reliability remediation

**7 December 2026, Asia/Kolkata**

## Executive summary

Underwriting now processes verified copies of committed evidence. Uploads persist an intent before publishing a PDF and commit the manifest, receipt and history in one SQLite transaction. Recovery removes an incomplete publication from intake only when it can prove that the public link and retained private copy are the same recorded file. A missing or changed committed PDF blocks intake without replacing its manifest hash. Refresh rotation consumes the predecessor and inserts the successor in one transaction. Concurrent reuse follows the existing policy of revoking the session family.

The Central Orchestrator remains deterministic. The six hybrid specialist schemas, model choices and provider profiles remain intact. Both providers remain disabled by default. EMI, declared and stressed DTI, risk scores, fraud severity, eligibility and authorized human underwriting remain authoritative. `proof_of_fraud_claimed` and `final_loan_execution_authorized` remain false. The migrated files and all runtime evidence came from disposable or synthetic copies. Zero external LLM requests were made.

## Audit traceability and disposition

| Finding | Disposition | Correction or reason for deferral | Verification and acceptance |
| --- | --- | --- | --- |
| E-A-01 High | Resolved and independently reproduced | Persist batch milestones and receipt. Quarantine attributable uncommitted links and block uncertain ones. | Actual process death before intent, before publication, after one/all links, after commit and during recovery. No incomplete file entered the verified evidence set. |
| E-A-02 High | Resolved and independently reproduced | Verify a bounded snapshot against the committed hash and safe case path. Gate initial, supplementary and legacy intake and validate checkpoint references before further processing. | Before/after replacement, missing file, symlink, unknown file, wrong manifest path and changes after snapshot creation. The prior hash was retained. |
| E-A-03 Medium | Resolved and independently reproduced | Active claims take precedence over review status. Publication, recovery and evidence snapshot share a cross-process dossier lock. | May upload during eligible escalation. Active workflow writes reject new upload. Existing cross-process collision and concurrent distinct-filename tests still run. |
| E-A-04 High | Resolved and independently reproduced | One conditional consume and transactional successor insert. Preserve family revocation on replay. | Cross-process requests using independent connections produced at most one successful successor. Injected insert failure preserved the predecessor. Existing replay, expiry, revocation and logout coverage remains. |
| E-A-05 Medium | Partially resolved | Pinned workflow specialist calls require a persisted case/run match and persistent ledger. Explicit diagnostic and legacy generic manager calls retain existing optional scope. | Missing and unregistered workflow identity rejected before adapter dispatch. Mocked Gemini, Groq and mixed workflows exercise scoped reservations. |
| E-A-06 Medium | Deferred with explicit justification | Open reservations still retain conservative accounting after a crash. Safe automation needs reliable ownership/liveness for provider calls and late settlements. | Existing abandonment behavior retained. No automatic retry or refund for unknown execution. |
| E-A-07 Medium | Partially resolved | Connected results expressly present generated text as unverified interpretation and distinguish local verification status and deterministic risk/fraud. | Existing advisory and authority tests cover structure and isolation. Reliable semantic entailment of arbitrary free text remains outside this phase. |
| E-A-08 Medium | Deferred with explicit justification | Minimized payloads can include case-derived financial values. No new production privacy or approved external processing policy was authorized. | Real applicant data remains NO-GO. |
| E-A-09 Medium | Deferred with explicit justification | Groq-only and mixed live acceptance failed historically. Preserve the profiles as experimental. | Only offline provider mocks ran. |
| E-A-10 Medium | Deferred with explicit justification | The measured latency contains shared harness wait. Changing pacing or retry instrumentation in this integrity release would change the supervised experiment conditions. | Historic 61,974.71 ms remains an adapter-side observation with no live remote-generation timing. |
| E-A-11 Medium | Resolved and independently reproduced | Move the feature version into a dependency-light module shared by the feature contract and case schemas. | Clean Python training CLI `--help` reached argument parsing. No training or artifact replacement. |
| E-A-12 Medium | Deferred with explicit justification | Model metrics are synthetic cohort results. Real credit validation requires separately governed outcome data. | Risk model and metadata checksums unchanged. |
| E-A-13 Low | Deferred with explicit justification | The mixed synthetic identifier uses a format outside several printed-ID extractors. A production identifier/issuer contract has not been approved. | The known case ID remains authoritative. Missing documentary ID remains reviewable evidence. |
| E-A-14 Low | Resolved and independently reproduced | Explicit, dry-run-first historical inventory and enrollment using an independently established hash and approved operator attribution. | A selected known file enrolled once. The unknown file was preserved and still blocked intake. |
| E-A-15 Low | Deferred with explicit justification | Connected source PDF delivery needs a separate authorized content endpoint and browser validation. | Authorized metadata remains available. |
| E-A-16 Low | Deferred with explicit justification | System documentation rewrite belongs to Phase 4. | Historical reports and existing project documentation preserved. |

Source and regression paths follow in each section. The prior findings and acceptance criteria remain available in the Phase 3E-A audit. [Phase 3E-A audit](phase3e_a_comprehensive_technical_audit_report.md) · [Historical upload report](../phase-3d/phase3d_a1_upload_integrity_report.md) · [Historical mixed-provider results](../phase-3d/phase3d_d4_mixed_provider_live_validation_report.md)

## Baseline and before-and-after evidence

| Condition | Before | After |
| --- | --- | --- |
| Exit after one or all publication links and before commit | Reproduced against this phase’s source snapshot. One or four public PDFs, zero committed rows, then the old workflow consumed and manifested all published PDFs. | On restart, attributable links moved out of intake and the private bytes remained. A second reconciliation produced no additional transition. |
| Exit before any public link | Zero files and rows. A stale private directory remained. | Zero public evidence. If intent was durable, recovery recorded a terminal disposition. Unattributed private staging remains outside the evidence set and is counted in operator inventory. |
| Exit after SQLite commit and before acknowledgement | Files and rows survived. A retry under the old contract collided with existing names. | Committed files survived. Replaying the same authorized request with its original idempotency key returned the same receipt and record IDs. |
| Exit during recovery | No durable recovery state or quarantine proof was available to the baseline. | A process exited after one public unlink. A subsequent worker completed recovery and preserved the disposition history. |
| Unexpected content at interrupted destination | A directory file could be treated as evidence without proving its origin. | The unknown file was left intact and the case entered `CONFLICT`. New underwriting received a sanitized 409. |
| Replacement after a legitimate commit | Reproduced on an isolated case. The replacement hash appeared in workflow references while the original hash remained stored. | Initial intake returned `DOCUMENT_HASH_MISMATCH` and retained the recorded digest. Missing, symlinked, unrecognized and wrong-case records also failed verification. |
| Concurrent refresh | Phase 3E-A’s controlled audit observed two distinct active successors for one predecessor. This phase uses that verified audit evidence for the before result. | The independent cross-process regression produced one accepted response and one replay rejection, one successor row, and zero live refresh tokens after family revocation. |

The correction regressions use SHA-256 and explicit state checks. They assert the outcomes through the storage and application boundaries. No original PDF, credential or production session was used. [Process and integrity regressions](../../../tests/test_phase3e_reliability.py) · [Existing upload and transaction regressions](../../../tests/test_phase3d_upload_integrity.py)

## Durable upload intent and recovery

Each batch record holds the case, initiating actor, application-scoped request-key digest, content digest, private staging name and identity, and each PDF’s name, size, committed target hash and staging device/inode. An optional `Idempotency-Key` is scoped to actor and case. Replay checks the same set of filenames and digests and returns the stored receipt only for a committed request. Different content and terminal incomplete requests require a new key. Without a key, duplicate-name conflicts retain their existing behavior.

The route retains bounded streaming and structural PDF validation. Under an exclusive local dossier-directory lock, it publishes through no-overwrite links. The lock is released by the OS on process exit. SQLite writer transactions serialize durable publication decisions with workflow state. Before each link batch commits, the route checks the active case state and verifies the published file against the staged identity and hash. The final SQLite commit bundles manifest rows, the durable receipt and upload history. Recovery rechecks the directory and persisted metadata under the same lock and writer transaction.

| Durable state | Meaning and recovery |
| --- | --- |
| `PREPARED` | Validated bytes and identities were recorded. No publication step has started. Recovery reconciles the batch if its worker ended. |
| `PUBLISHING` | Intent is committed and the worker may have made zero or more public links. If no worker owns the lock, recovery examines the batch. |
| `COMMITTED` | Manifest rows and receipt committed together. Keep public evidence. Verified obsolete private staging may be cleaned. |
| `QUARANTINED` | Incomplete attributable public links were removed and their private staging links were retained. As with a pre-publication interruption, none of these documents enters the manifest. |
| `CONFLICT` | Unexpected destination bytes, missing identity proof or a conflicting manifest prevents automatic disposition. Workflow intake remains blocked until authorized reconciliation. |

Recovery checks identity and hash on the public file and the retained private slot before unlinking the public name. A crash between unlink and SQLite commit is repeatable because the private link survives and the public name is absent on the next pass. Unknown files are preserved. Unattributed staging created before durable intent stays private and requires operator inventory and disposition. An append-only table records batch transitions and authorized historical decisions. A service-owned local POSIX filesystem on one host is assumed, with the staging and public file on the same filesystem and the same document root configured for all workers. Verified behavior covers abrupt process termination. Host power-loss durability and shared network filesystems remain unverified. [Upload route](../../../app/api/routes/documents.py) · [Recovery and snapshot](../../../app/document_processing/dossier.py) · [Schema and triggers](../../../app/database/dossier_schema.py)

## Manifest content and historical dossier policy

The shared gate opens the dossier directory without following its leaf symlink and reads PDFs through bounded no-follow descriptors. It rejects unrecognized names, missing committed files, foreign manifest paths, nonregular or changed files and unresolved upload state. It hashes the same content it copies into a private snapshot. Classification, OCR and extraction read that snapshot. Provenance is rebound to the stable case document reference, and processing metadata updates cannot insert a manifest row or replace its stored hash. A filesystem edit after snapshot capture cannot substitute different bytes into that run. Further workflow operations recheck persisted evidence. Authorized supplementary documents use a new filename and their own original hash.

The local Streamlit submission path can supply the filenames, sizes and digests of its own validated, ephemeral uploads. It uses the same private snapshot verification with the actual staged filenames. Persisted local packages use the manifest gate. The historical operator command accepts only selected files with independently known ownership and digest. It validates a private copy, records the explicit approval reference and leaves all unknown files outside underwriting until reviewed. The command never adopts an interrupted batch file as historical evidence. Schema upgrade alone leaves older, untracked dossiers unenrolled. [Graph intake and checkpoints](../../../app/orchestration/langgraph_workflow.py) · [Legacy intake](../../../app/orchestration/orchestrator.py) · [Local staging](../../../app/ui/services.py) · [Operator tool](../../../scripts/reconcile_dossier.py)

## Refresh rotation and case-scoped provider advice

The first database write conditionally consumes the exact unexpired predecessor by token hash and user ID. In the same transaction, the service verifies the active account and session version, issues the pair and inserts the hashed successor. If insertion fails, consumption rolls back. A second concurrent or later presentation of the consumed token revokes all refresh tokens for that user and increments the session version. One response can therefore be accepted and then invalidated immediately by reuse detection. The Streamlit client’s existing single-refresh attempt and sign-in-on-invalid-session behavior remains appropriate for this policy. Raw tokens remain outside database and diagnostic records. [Auth service](../../../app/auth/service.py) · [Security regressions](../../../tests/test_phase3e_reliability.py)

The pinned specialist request now verifies its case/run relationship against the workflow store before it can reach a provider. It must have persistent budget storage. Provider/model selection, both enable defaults, checkpoint pinning, quota behavior, accounting and deterministic degradation are preserved. Generic standalone diagnostics still use their own caller-defined budget path. [Specialist dispatch](../../../app/agents/base.py) · [Provider scope and budget](../../../app/llm/provider_manager.py)

## Migration and operator commands

Revision `0007_phase3e_document_recovery` follows `0006_phase3c_conflict_reconciliation`. It adds the upload-batch and dossier-event tables, case/state lookup, actor/case/key uniqueness, state/receipt constraints and two append-only triggers. It alters no historical migration, authentication record, model or provider attribution field. Downgrade to `0006` succeeds with empty recovery tables and refuses to erase populated history. After actual production use, rollback means restoring a coordinated pre-upgrade backup of database, checkpoint and files after writers are quiesced and the rollback data-loss window is accepted.

| Isolated upgrade | Result |
| --- | --- |
| Fresh installation | Reached `0007`. Integrity and foreign-key checks passed. |
| Populated `0002`, `0005`, and `0006` | All original rows and values preserved, including application, review, audit and available manifest rows. |
| Unstamped copy of `loan_underwriting.db` | Preserved 42 underwriting runs, one user and three ledger reservations. |
| Unstamped copy of `test_stage7.db` | Preserved 56 ledger reservations. |

Each verified upgrade passed `integrity_check`, `foreign_key_check`, and the second `upgrade head` idempotence check. A populated `0006` fixture also preserved historic Grok ledger attribution and accepted normal rotation of a refresh token issued before the upgrade. The copies of the unstamped DBs started without manifests. They received empty manifests and require explicit legacy enrollment if previously accepted PDF evidence exists. [Migration](../../../alembic/versions/0007_phase3e_document_recovery.py) · [Runtime initialization](../../../app/database/workflow_store.py)

For a future authorized migration, stop all writers. Take coordinated copies of the application SQLite database, its matching WAL/SHM when present, the checkpoint database and its sidecars, and the dossier tree. Preserve their access controls and verify checksums. Use the SQLite backup API on the **copied** database family or use a verified quiesced backup that includes the WAL. Validate the restore on an isolated host before cutover. Use absolute paths for both the rehearsed DB and the matching document tree. Existing manifest paths must resolve under the configured case root. If a rehearsal relocates a dossier with already-manifested records, review that mapping explicitly. Historical records created by the previous directory scan may have uncertain provenance and need independent review before relying on them. The following commands operate on the supplied rehearsal paths.

```sh
.venv/bin/alembic -x "db_url=sqlite:///${REHEARSAL_DB}" upgrade head
.venv/bin/alembic -x "db_url=sqlite:///${REHEARSAL_DB}" current
sqlite3 "${REHEARSAL_DB}" 'PRAGMA integrity_check; PRAGMA foreign_key_check;'
```

A missing or changed committed PDF needs restoration from verified evidence. During an approved conflict investigation, preserve uncertain files outside the live dossier before recording disposition. Never enroll private staging as historical evidence or use a blind `alembic stamp`. Confirm operator authorization and use a non-sensitive approval reference. Inventory and enrollment preview omit `--apply` and do not change manifest or recovery state.

```sh
.venv/bin/python -m scripts.reconcile_dossier \
  --database "${REHEARSAL_DB}" --documents "${REHEARSAL_DOCUMENTS}" \
  --application "${APPLICATION_ID}"

.venv/bin/python -m scripts.reconcile_dossier \
  --database "${REHEARSAL_DB}" --documents "${REHEARSAL_DOCUMENTS}" \
  --application "${APPLICATION_ID}" --actor "${ADMINISTRATOR_ID}" --apply

.venv/bin/python -m scripts.reconcile_dossier \
  --database "${REHEARSAL_DB}" --documents "${REHEARSAL_DOCUMENTS}" \
  --application "${APPLICATION_ID}" --file "${PDF_NAME}=${INDEPENDENT_SHA256}"

.venv/bin/python -m scripts.reconcile_dossier \
  --database "${REHEARSAL_DB}" --documents "${REHEARSAL_DOCUMENTS}" \
  --application "${APPLICATION_ID}" --file "${PDF_NAME}=${INDEPENDENT_SHA256}" \
  --actor "${ADMINISTRATOR_ID}" --provenance "${APPROVAL_REFERENCE}" --apply

.venv/bin/python -m scripts.reconcile_dossier \
  --database "${REHEARSAL_DB}" --documents "${REHEARSAL_DOCUMENTS}" \
  --application "${APPLICATION_ID}" --clear-batch "${CONFLICT_BATCH_ID}" \
  --actor "${ADMINISTRATOR_ID}" --provenance "${APPROVAL_REFERENCE}" --apply
```

After restoration or reconciliation, an authorized user can retry the blocked operation through the existing workflow recovery path. Verify the case is using the expected manifest hashes and remains subject to human review before returning service to use.

## Changed files

| Area | Files and purpose |
| --- | --- |
| Publication and verified intake | `app/api/routes/documents.py`, `app/document_processing/dossier.py`, `app/orchestration/langgraph_workflow.py`, `app/orchestration/orchestrator.py`, `app/api/workflow_coordinator.py` and `app/ui/services.py` implement publication, verification and safe error propagation. |
| Durable storage and operator tools | `app/database/dossier_schema.py`, `app/database/workflow_store.py`, `alembic/versions/0007_phase3e_document_recovery.py` and `scripts/reconcile_dossier.py` add intent/event persistence and explicit recovery/enrollment. |
| Authentication | `app/auth/service.py` owns the atomic rotation and family invalidation transaction. No auth schema changes were required. |
| Advisory and ML | `app/agents/base.py`, `app/llm/provider_manager.py` and `app/ui/views_results.py` gate scoped advice and distinguish it from verified facts. `app/risk/contract_version.py`, `app/risk/feature_contract.py` and `app/schemas/case_state.py` remove the import cycle. |
| Regression coverage | `tests/test_phase3e_reliability.py` covers crash, evidence, authentication, budget and CLI outcomes. `tests/conftest.py` and `tests/dossier_fixtures.py` support explicit fixture enrollment. Updated existing tests configure matching document/checkpoint roots, give deterministic comparison cases their own committed copies, or exercise the parser with intentionally enrolled historical fixtures. |

## API and UI verification

Isolated FastAPI and Streamlit processes returned healthy over guarded localhost. The HTTP journey exercised login, refresh, logout, post-logout rejection, role-gated provider status, intake, upload and a sanitized 409 from a changed committed PDF. A second journey exercised the mandatory review interruption, denied an Officer’s conflict resolution, accepted the Checker’s authorized resolution after a supplementary upload and reprocessing, and checked the audit and historical hashes. Connected Streamlit `AppTest` exercised authenticated navigation, Underwriting Results and sign-out. The browser access host was unavailable. Visual checks of the light and dark themes, layout and error rendering in a real browser remain open.

Restoring the original synthetic bytes after a hash rejection allowed the same thread to recover over HTTP 200 to a mandatory human-review interrupt.

## Offline verification and protected artifacts

| Check | Result |
| --- | --- |
| Python and complete offline suite | Python **3.14.6**. **671 passed, 9 skipped** in a fresh isolated checkout. Historical baseline was 652 passed and 9 skipped. |
| Crash, upload, integrity and authentication | Process-boundary, reconciliation, ownership, immutable manifest, corrupt-PDF, cross-process refresh, replay, expiry, rollback and logout regressions passed in the complete suite. |
| Underwriting and provider behavior | Complete, discrepant and incomplete evidence cases, Maker-Checker, mandatory review, API/Streamlit authorization, Gemini/Groq/mixed mocked workflows, persistent budgets and checkpoint recovery passed. |
| Ruff, Black, dependencies, Git whitespace | Ruff and Black passed, including 196 Python files in the Black check. `pip check` reported no broken requirements. Git and new-report whitespace checks passed. |
| Alembic and SQLite | Six disposable upgrade scenarios reached revision `0007_phase3e_document_recovery`. Integrity and foreign-key checks passed. The historical attribution/authentication migration and the explicit downgrade checks passed. |
| External operations | **Zero external LLM requests.** Live opt-ins were disabled. The offline guard blocked outbound sockets and DNS. The UI/API probe allowed only local network destinations. |

The original branch was `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff`. All 128 pre-existing expanded Git status entries remained present. The final expanded inventory had 143 entries, including the scoped source, test and report changes. SHA-256 verification matched all **125 protected files**, including 116 files under the original document tree, both original databases and present SQLite sidecars, configuration, model and metadata, and presentations. The original database and checkpoint state were not upgraded. No reset, clean, stash, commit or push occurred.

## Readiness verdicts

| Scope | Verdict |
| --- | --- |
| Offline synthetic demonstration | **GO.** Use an isolated migrated environment and dossiers created through upload or explicitly enrolled synthetic fixtures. Retain Maker-Checker and human review. |
| Supervised Gemini synthetic demonstration | **CONDITIONAL GO.** Requires separate live authorization, one explicitly selected Gemini slot, a clean disposable environment, isolated synthetic evidence and persistent case budgeting. Existing historical Gemini validation supplies the live evidence. |
| Unattended processing | **NO-GO.** Authorized human decisions remain mandatory. |
| Real applicant data | **NO-GO.** Synthetic model evaluation, sensitive outbound values, and unverified production operational/privacy controls remain blockers. |
| Phase 4 | **GO for documentation and synthetic demonstration preparation.** Carry forward the visual browser gap, POSIX/process-crash durability boundary, pre-upgrade dossier reconciliation, and provider/advisory limitations. |

Phase 4 has not started. Groq-only and mixed profiles retain their experimental status.
