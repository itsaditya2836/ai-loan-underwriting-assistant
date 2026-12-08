# Phase 5 regression evidence

> Historical record. The counts below are those of the date they were recorded. Current figures: [docs/STATUS.md](../STATUS.md).

| Run or check | Result |
| --- | --- |
| Initial Python environment | Python 3.14.6 from `.venv` |
| Plain offline baseline | 671 passed, 9 optional live tests skipped in 183.69 seconds |
| Instrumented offline baseline | 671 passed, 9 skipped in 192.16 seconds |
| Regressions against unchanged production source | 5 failures and 2 passing controls. The captured defects were stale review state, nonfinite write, echoed validation input and two EMI exceptions. |
| Related auth, graph, applicant, risk and supplementary suites after fixes | 113 passed |
| API boundary and isolated legacy evaluator fixture regression | 2 passed. One test exercised all 39 registered business operations. |
| Authenticated API role probe | 144 requests across 36 protected operations and four roles. All 41 expected denials returned 403. |
| Final instrumented offline regression | **679 passed, 9 optional live tests skipped** in 186.16 seconds |
| Syntax and imports | 201 Python files compiled. A static top-level import scan found zero cycles across 156 production modules. Dynamic import paths were sampled through the suite and script entry points. |
| Ruff, Black, pip and Git whitespace | Passed. Black checked 201 Python files. |
| Sequential migrations | Every revision 0001 to 0007 passed SQLite integrity and foreign-key checks after upgrade. Repeat head upgrade and empty 0007 downgrade/re-upgrade passed. |
| Historical and populated-state migration | Existing migration cases and the disposable sequential test suite passed. A copy of populated synthetic recovery storage explicitly refused the 0007-to-0006 downgrade and retained its revision and integrity. |
| Synthetic connected demo | Backend API and Streamlit health responded. The three case rehearsals and both database integrity checks passed. No foreign-key violations or case budget reservations. |
| Test strength | The original focused tests observed five failures against unchanged source. An isolated mutation of the DTI policy comparison made `test_max_dti_ratio_rule` fail on its passing-side assertion. The mutation was removed. |
| Confirmed exception-path defect | P5-06. A synthetic checkpoint failure left the manifest committed and no resolved-conflict checkpoint entry. This was an exploratory reproduction, separate from the passing offline suite. |

## Synthetic lifecycle

| Case | Initial evidence | Final evidence | Final review and recommendation |
| --- | --- | --- | --- |
| A | Consistent dossier | Consistent. The independent Underwriter approved after an Officer denial and an empty-reason rejection. | Human decision `APPROVED`. Advisory `MANUAL_REVIEW`. |
| B | Material income discrepancy and conflict | Corrective salary slip was processed and independently reconciled. Original PDF bytes retained. | Returned to pending. Advisory `MANUAL_REVIEW`. |
| C | Incomplete dossier with no bank statement | The altered-PDF probe was rejected before start. The original was restored, and supplementary bank evidence completed the dossier. | Returned to pending. Advisory `MANUAL_REVIEW`. |

The standard suite exercises authorized review outcomes, Maker-Checker, degraded providers, parallel budget accounting, refresh rotation, subprocess upload recovery, dossier mutation rejection and Streamlit AppTest. All three localhost workflows paused for review before their next operations. Case A recorded an approval by the authorized Underwriter. Cases B and C returned to pending after follow-up. Browser rendering remains unverified.

The run blocked external network access. No external provider requests were made. All 125 protected artifact checksums matched. The suite evidence used mock or disabled providers and isolated synthetic data.

## Continuation results

| Run or check | Result |
| --- | --- |
| Full offline continuation | 701 passed, 9 optional live tests skipped in 111.63 seconds |
| Focused cross-store, migration, previous repair, document, eligibility and ML regressions | 110 passed |
| Strengthened mock advisory gate | Passed in the full suite and in a separate focused run. Verified that the specialist reached the recovery routing gate, no transport dispatch occurred and the existing reservation remained `RESERVED`. |
| Additional authenticated and extraction checks | Five passed, covering underwriting result and status, review history, audit detail, and three evidence families with missing or conflicting fields. |
| Repeated recovery after completion | Two additional recovery calls kept the same run, checkpoint ID, resolution and reviewer audit count. Verified separately after the full run began. |
| Continuation integration | Revision 0008 passed fresh startup and populated 0007 migration. The three synthetic localhost cases and both SQLite integrity checks passed. |
| Case B | Original income conflict remained visible before reviewer action. Correction returned stressed DTI to 19.27% and review to `PENDING`. Both evidence records remained present. Fraud proof and final loan execution authorization were false. |
| Document, policy and UI boundary additions | Rotated PDFs at 90°, 180° and 270° preserved native evidence and image dimensions. The exact DTI cap accepted equality. A connected AppTest Checker recovered a journaled operation. |
| Protected artifacts and offline scope | 125 protected checksums matched. Zero external provider requests. |
| Static verification | Ruff, Black, dependency validation, compilation of 204 Python files and Git whitespace checks passed. |

## Remaining-feature continuation

| Check | Result |
| --- | --- |
| Final instrumented regression | **727 passed, 9 optional live tests skipped** in 112.78 seconds |
| Coverage | 79.37% process-local lines and 56.35% process-local conditional edges |
| Targeted queue/audit, routing, DTI and timestamp regressions | 12 passed, with follow-up connected UI and legacy review suite of 4 passing tests |
| Real OCR, document extraction and mocked profile controls | 64 passed before additional conflict-retention and specialist assertions. The later full suite included all additions. |
| Reconciliation corrective-field and supplementary regression | 42 passed. Unsupported fields produced no journal or manifest update. |
| Provisioning and migration checks | Four focused tests passed. Guarded SQLite provisioning created four accounts, skipped them on replay, and rejected production configuration before creating a database. |
| Localhost synthetic scenarios | All three completed at revision 0008, with application and checkpoint integrity OK and zero foreign-key violations. Case B stressed DTI was 19.27% and human review was pending. |
| Static and preservation | Ruff, Black, Python compilation, dependency consistency and Git whitespace checks passed. All 125 protected artifact hashes matched. No external LLM requests occurred. |

## Integrated failure-path continuation

| Check | Evidence |
| --- | --- |
| Full offline regression | 750 passed and 9 optional live cases skipped in 128.23 seconds. The preceding first pass ran 747 tests before the final post-approval cases. |
| Coverage | 35,331/44,211 (79.91%) lines and 11,832/20,828 (56.81%) conditional edges over 159 measured modules. |
| Fault and concurrency cases | The final focused workflow batch passed seven tests. It covers supplementary recovery, concurrent starts, startup edits and post-approval failure and overlap. The earlier broad subsystem batch passed 133 tests. |
| Worker exclusion across processes | Four conflicting claims were rejected in separate processes. An unrelated application and thread could advance, and both claims were available again after the holding process exited. |
| Static validation | Ruff, Black across 204 Python files, compilation of the same files, dependency validation and both Git whitespace checks passed. |
| Migrations and SQLite | Sequential upgrades from 0001 through 0008, the repeated head upgrade, and the existing populated 0007 migration regression passed. Integrity was OK and foreign-key violations were zero after every upgrade. |
| Guarded localhost cases | All three passed again. Application and checkpoint integrity passed at 0008. Corrected Case B returned to pending with stressed DTI 19.27%. |
| Preservation and scope | All 125 protected SHA-256 digests matched and all 179 starting Git status entries remained present. No external provider requests. Browser visual acceptance postponed. |

The final suite log is `/tmp/phase5integrated.hEJLWo/regression-final.log`. The rehearsal log is `/tmp/phase5integrated.hEJLWo/verified-demo/acceptance.log` and the migration sequence is `/tmp/phase5integrated.hEJLWo/migration-sequence.log`.

## Recovery and callable continuation

| Check | Actual result |
| --- | --- |
| Full offline suite | **780 passed, 9 live opt-ins skipped** in 155.08 seconds. |
| Focused verification | 211 passed and 2 optional live skips in the broad subsystem batch. Eleven further targeted tests covered the final durable review replay and live worker exclusion changes. |
| Double process exit | A separate probe killed the reviewer before intake and the first recovery worker immediately after its claim. The third process recovered the same review, evidence and budget once. |
| Comparable instrumentation | 35,602/44,370 (80.24%) lines and 11,980/20,934 (57.23%) conditional edges over 159 source modules. |
| Static checks | Ruff, Black, compilation of 204 Python files, dependency consistency and both Git whitespace checks passed. |
| SQLite and migrations | Sequential revisions 0001 through 0008 and an idempotent head upgrade passed with integrity OK and zero foreign-key violations. The populated migration regression also passed. |
| Guarded localhost demos | All three synthetic cases passed after the final fix. Both application and checkpoint stores were verified at revision 0008. Case B returned to pending with stressed DTI 19.27%. |
| Preservation and scope | 125 protected hashes and all 179 starting Git status entries matched. Two newly edited tracked files brought the total to 181. External provider requests were zero. Browser visual acceptance remains postponed. |

The final suite, instrumentation, migration and localhost logs are in `/tmp/phase5-recovery.fgB3Yn`.

## Final Phase 5 offline acceptance

| Check | Final result |
| --- | --- |
| Fresh comprehensive pytest | **809 passed, 0 failed, 9 optional live tests skipped** in 169.45 seconds. |
| Prior focused evidence | 127 passed in the major workflow, API, OCR and AppTest subsystem run. The final suite included the remaining connected controlled and multiple-anomaly cases. |
| Coverage | 36,111/44,443 (81.25%) lines and 12,137/21,004 (57.78%) conditional edges over 159 modules. |
| API and frontend | OpenAPI and the QA matrix agreed on 39 business operations. The suite exercised connected navigation, authenticated client calls and revocation/logout cleanup. |
| Static and dependency checks | Ruff, Black, compilation of 204 Python files, dependency consistency and Git whitespace checks passed. |
| Migrations and SQLite | Fresh sequential upgrades 0001 through 0008 and idempotent head verification passed. Both demo databases passed integrity and foreign-key checks. |
| Synthetic acceptance | All three localhost cases completed. Case B returned to pending with stressed DTI **19.27%** after Checker correction. The harness checks mandatory review, false fraud-proof and false final-execution authorization. |
| Artifacts and preservation | 115 synthetic PDFs and five intentionally absent manifest entries matched fixture relationships. All 26 historical PNG files passed format checks. All 125 protected digests and 181 starting Git status entries were preserved. |
| Network and deferred scope | Zero external LLM requests. Browser visual acceptance, live providers, PostgreSQL runtime and real applicant processing remain separate. |

Evidence is under `/tmp/phase5-closure.QGCu6I`.
