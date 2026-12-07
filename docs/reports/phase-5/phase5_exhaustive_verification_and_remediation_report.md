# Phase 5 repository verification and remediation

**Phase 5 remains open.** The latest continuation fixed and retested ten confirmed defects, P5-07 through P5-16, and the full offline suite passed **727 tests** with **9 optional live tests skipped**. P5-01 through P5-06 retain their verified dispositions. The latest continuation results and remaining verification scope are below.

## Verification before the continuation

Phase 5 used synthetic fixtures and disposable application databases, checkpoints, documents and training outputs. It exercised the current FastAPI and Streamlit applications, legacy and LangGraph orchestration, deterministic eligibility and financial calculations, model inference, provider mocks, authorization, document recovery, SQLite migrations and utility commands. The inventory and matrices identify evidence and remaining gaps per item.

| Measure | Initial | Final |
| --- | --- | --- |
| Offline pytest | 671 passed, 9 skipped | 679 passed, 9 skipped |
| Process-local line coverage | 76.71% | 78.71% |
| Process-local conditional-edge coverage | 54.89% | 55.31% |
| Alembic revision under test | `0007_phase3e_document_recovery` | `0007_phase3e_document_recovery` |
| Protected artifact checksums | 125 captured | 125 unchanged |

The final suite includes eight additional collected cases across five new test functions, including four EMI boundary cases. One existing acceptance test gained persisted and returned review-state assertions. Coverage used Python 3.14 process-local instrumentation because coverage.py and pytest-cov were unavailable. It excludes subprocess observations and is below the 90% line and 85% branch targets for critical modules.

The file inventory records 423 paths and 201 Python files. Of the 423 paths, 7 passed their artifact checks, 12 were fixed and retested, 385 were partially verified and 19 were historical reports without executable behavior. The feature matrix has 43 rows, with 25 passing their stated checks, 5 fixed and retested, 11 partially verified, 1 failed and 1 blocked by offline scope. The frontend matrix maps 150 control call sites. Its AppTest evidence covers selected journeys. The script matrix accounts for all 16 executable utilities.

## Confirmed repairs

1. Reconciliation now respects an authorized return-to-pending request. The pre-fix scenario returned the previous escalation state.
2. Applicant creation and updates now reject nonfinite values with HTTP 422 and preserve stored records. The pre-fix create request accepted an amount that serialized as null.
3. API validation errors now omit the submitted value and error context. The pre-fix login validation response echoed the rejected field input.
4. EMI avoids overflow from long terms and cancellation at a near-zero rate. Four boundary cases now match a separate Decimal calculation.
5. The three legacy evaluators now generate and explicitly enroll their own isolated synthetic dossiers. All three reproduced provenance failures before the repair and ran successfully afterward.

The code changes span `app/api/main.py`, `app/schemas/applicant.py`, `app/orchestration/langgraph_workflow.py`, `app/risk/feature_contract.py`, five modules under `scripts/`, and three test files. The defect register details root causes and before-and-after evidence.

## Integration and protection results

- The API boundary test covered 39 registered business operations. A separate authenticated probe exercised 144 combinations of protected operation and role. Its 41 expected permission denials returned 403. Existing integration tests exercised ownership and Maker-Checker. Authenticated success, populated ownership and error combinations remain open per operation.
- All three established synthetic cases completed through the isolated localhost backend. Streamlit health also responded. The authorized Underwriter approved Case A. Cases B and C returned to pending after corrected or supplementary evidence. No provider-budget reservation activity occurred.
- SQLite integrity and foreign-key checks passed. Sequential upgrades, repeated upgrade and safe recovery-schema downgrade rules passed in disposable stores. The two SQLite stores remained separate.
- Ruff, Black, Python compilation, dependency consistency and Git whitespace checks passed. The branch and HEAD remained `main` and `736378940d97f01d93ee9ce9e638799cbafc7aff`. All 125 protected checksums matched, and all pre-existing Git status paths were retained.
- No external LLM requests occurred. The historical Gemini and Groq results remain historical. Browser-rendered actions remain unverified because the browser control host was unavailable and the earlier headless startup failed before DOM access.

## Readiness at the initial Phase 5 handoff

At that handoff, P5-06 blocked technical closure. The continuation that follows records its resolution. Per-function boundary verification, per-operation role and ownership checks, and real-browser acceptance remain incomplete. The offline evidence supports the isolated, supervised synthetic scenarios exercised here. It provides no approval for real applicant processing or unattended operation.

[Resume tracker](../../quality_assurance/PROGRESS.md) · [Defect register](../../quality_assurance/DEFECT_REGISTER.md) · [File inventory](../../quality_assurance/FILE_INVENTORY_AND_VERIFICATION.md) · [Feature matrix](../../quality_assurance/FEATURE_TEST_MATRIX.md) · [API matrix](../../quality_assurance/API_ENDPOINT_TEST_MATRIX.md) · [Streamlit matrix](../../quality_assurance/UI_INTERACTION_TEST_MATRIX.md) · [Coverage](../../quality_assurance/COVERAGE_REPORT.md) · [Script checks](../../quality_assurance/SCRIPT_AND_CONFIGURATION_VERIFICATION.md) · [Regression evidence](../../quality_assurance/FINAL_REGRESSION_REPORT.md)

## P5-06 continuation

The preceding Phase 5 results and failure observations are historical. The original reproduction remains in `/tmp/phase5.TVYjxU6f/reconciliation-fault.log`. In that run, an independent Checker received HTTP 500 after manifest supersession had committed and before the corresponding checkpoint resolution existed.

### Durable operation and completion

Revision `0008_conflict_reconciliation` adds a case-scoped journal. A SQLite writer transaction claims the paused thread and records `PREPARED`, including an operation ID, authorizing Checker, case and run, exact original and replacement document record IDs and hashes, fields, rationale, expected review state and original checkpoint and interrupt IDs. A partial unique index allows one incomplete operation per case. Identical completed requests and requests to repeat the same fields with the same evidence return a conflict without adding a second resolution.

`ADVANCING` and `RECOVERING` indicate dispatch and recovery. The graph writes the operation identity into its verification state through supported checkpoint execution, using synchronous durability. Recovery compares the saved operation with the original interrupt or the advanced checkpoint and accounts for cached LangGraph task writes. It verifies that a committed checkpoint has the exact operation and run, the expected review state and a new human-review interrupt before publishing the result.

The application database then commits the manifest update, one logical reconciliation audit, the final state snapshot and thread metadata, and `COMPLETE` with the checkpoint ID in one SQLite transaction. The checkpoint store commits separately. A loss of HTTP response after completion is recoverable by inspecting the thread. A loss before completion leaves a pending operation. Attempt diagnostics can exist before completion. They do not constitute the reviewer’s outcome.

### Safeguards and failure evidence

- One OS file lock per application in the shared SQLite database directory serializes dispatch and recovery across workers. The worker acquires the lock before opening its checkpoint scope. SQLite write transactions are brief. Dossier verification uses the existing dossier lock before its storage recovery transaction. The kernel releases the worker lock on exit, so elapsed time alone does not allow a second worker to take ownership. A surviving worker continues to hold the lock.
- Until completion, workflow and document access paths reject operations that would expose or mutate partial evidence. The Checker queue shows the pending operation and can invoke the authorized recovery route. Both the recovery actor and the original stored Checker are revalidated for role, activity and independence. Document snapshots are reverified with original hashes.
- Recovery preserves the original operation, reviewer and rationale. It retains completed specialist state and uses deterministic processing for retried specialist steps. Uncertain provider reservations retain their original budget state. No external calls were made.
- Scenario B tests cover pre-intent failure, pending intent, checkpoints, application transaction rollback, post-commit response loss, operation replay, concurrent requests, both review-state outcomes, missing and changed files, disabled original authorization, Officer rejection, AppTest recovery, and subprocess exit. The localhost rehearsal preserved the two evidence records and returned stressed DTI to 19.27%, with both fraud proof and loan execution authority false.
- The SQLite migration preserves existing state and append-only audit history. It refuses downgrade when reconciliation journal history exists. The PostgreSQL workflow runtime and automatic reconstruction of a partial pre-0008 reconciliation remain outside the verified recovery scope. Older partial rows have no provable operation identity and require authorized review.

Browser-rendered acceptance, exhaustive control coverage, and the remaining partially verified endpoint and document combinations remain open. The continuation does not establish readiness for real applicant processing or unattended operation.

### Continuation results and readiness

| Metric | Before continuation | After continuation |
| --- | --- | --- |
| Offline tests | 679 passed, 9 skipped | 701 passed, 9 skipped |
| Process-local line coverage | 78.71% | 78.91% |
| Process-local conditional-edge coverage | 55.31% | 55.72% |
| Inventory | 423 paths, 201 Python files | 426 paths, 204 Python files |
| File dispositions | 385 partially verified | 375 partially verified, 25 fixed and retested, 7 artifact checks passed and 19 historical reports without executable behavior |
| Feature matrix | 43 rows, one failure | 43 rows, six fixed and retested, 25 passed their stated checks, 11 partially verified and one live-provider item outside offline scope |
| UI control call sites | 150 | 151, including a connected AppTest recovery check |

**P5-06 is closed for journaled SQLite operations. Overall Phase 5 acceptance remains open.** The tested synthetic workflows and the regression suite pass. Follow-up checks exercised four populated read paths and missing or conflicting evidence in three additional document families. Remaining per-endpoint success and ownership coverage remains incomplete, browser visuals are postponed, and the process-local conditional-edge results are below the critical-module branch target. Continue with the next test cases in the tracker.

## Remaining-feature continuation

The continuation added 26 collected tests and strengthened existing assertions. Populated API cases covered merged queue filters, reviewer criteria, combined date/status selection, pagination, ordering and audited Officer scope. The OpenAPI refresh again enumerated 39 business operations. Reconciliation recovery remains on the existing workflow recovery route.

Document tests ran against local Tesseract as well as controlled failure responses. Malformed currency tokens, nonfinite values, missing or empty page results and contradictory repeated salary pages now retain a failed, missing or ambiguous disposition as appropriate. An unsupported reconciliation field is rejected before durable preparation. In the successful localhost rehearsal the independently authorized corrective salary slip restored stressed DTI to 19.27% and kept review mandatory. The anchored EMI and declared/stressed DTI expectations were computed independently with Decimal.

Mocked Gemini and Groq requests exercised failed and settled reservations, unknown usage, blocked dispatch after storage failure, mixed and legacy budgets, and the distinction between pinned recovery and a new workflow profile. The Financial Analysis specialist preserved deterministic output when structured advice failed. The demo-account CLI now reports database backend type while preserving credential privacy, and the Streamlit fallback applies the requested date window.

| Measure | Previous continuation | Latest continuation |
| --- | --- | --- |
| Full offline tests | 701 passed, 9 skipped | 727 passed, 9 skipped |
| Process-local line coverage | 78.91% | 79.37% |
| Process-local conditional edges | 55.72% | 56.35% |
| Files inventoried | 426 | 426, with 37 fixed and retested, 363 partially verified, 7 artifact checks passed and 19 with no executable verification applicable |
| Business operations and UI controls | 39 and 151 | 39 and 151, with new populated API and connected AppTest evidence |
| Protected checksums | 125 | 125 matched |

**Readiness remains limited to the observed synthetic and offline scope.** Broader endpoint mutation, workflow failure and document combinations still need verification. Browser-rendered checks are postponed and critical-module coverage targets remain unmet. The tracker identifies the next connected supplementary-processing and recovery case.

## Integrated failure-path continuation

This continuation reproduced and repaired P5-17 through P5-24. The connected synthetic case reached mandatory review under failed Gemini structured advice, retained the original provider routes and case budget across restart, and applied the new profile to the next permitted run. The one-call cap prevented all supplementary and subsequent dispatch. The exact no-op replay did not add any provider call. Mixed tests completed the specialist join with two failed Gemini calls and four successful Groq calls.

Concurrent start and profile update probes now preserve a single authoritative workflow and applicant profile. Supplementary recovery completes interrupted pending writes once. After approval, faults at the re-verification node and its checkpoint boundary both recover the original Checker decision and single verification audit. An active worker excludes concurrent advancement. The reconciliation journal and its regressions remain intact.

Tesseract returned empty text for severe blur, `NET SALARY PAYABLE: INR 72,00` for the clipped amount, and garbled text for the sparse rotation on this host. None furnished reliable payroll income. The downstream workflow withheld stressed income, retained deterministic declared ratios and preserved the reviewed evidence hashes. Both payroll conflict arrival orders and repeat upload retained the unresolved discrepancy. The test accepts platform variation only when independently valid evidence supports the stress result.

| Measure | Previous continuation | Integrated continuation |
| --- | --- | --- |
| Offline regression | 727 passed, 9 skipped | 750 passed, 9 skipped |
| Process-local line coverage | 35,006/44,103 (79.37%) | 35,331/44,211 (79.91%) |
| Process-local conditional edges | 11,701/20,766 (56.35%) | 11,832/20,828 (56.81%) |
| Inventory | 426 paths, 363 partial | 426 paths, 360 partial |
| Guarded localhost demonstration | 3 synthetic cases | 3 synthetic cases, Alembic 0008 and both SQLite stores verified |
| Protected checksums | 125 matched | 125 matched |

**Overall Phase 5 verification remains open.** Some populated correction and workflow transition combinations, callable-level coverage, provider presentation in AppTest and browser visual acceptance are outstanding. Live providers were disabled and external access was blocked for the suite. The progress tracker records the next disposable recovery probe.

## Recovery, concurrent corrections and callable verification

P5-25 through P5-30 were reproduced and repaired. Eight real process exits exercised an authorized supplementary return-to-pending action, including an abandoned claim, a mirrored review event with a stalled checkpoint, intake and evidence verification, a checkpoint write, the next review interrupt and the response boundary. Recovery preserved the original mixed pin and all six original reservations, including two conservatively settled failures with unknown usage. Disabling Groq kept the mixed plan closed to both transports. It preserved one Checker action, one logical verification outcome and the original evidence hashes. A concurrent recovery while the real worker held the checkpoint lock was rejected.

Competing Checkers could neither publish replacement evidence nor advance review during the first journal operation. Corrective evidence that already lost authority for a field can no longer be used to reverse that reconciliation. The per-document manifest continues to represent one corrective destination.

Connected AppTest distinguishes successful structured output, disabled or unconfigured providers, timeouts, validation failures, exhausted budgets and unknown usage. Broader calls covered user lifecycle, token invalidation, managed transactions, PDF and OCR utilities, risk boundaries, artifact compatibility, typed state deserialization, offline adapters, telemetry and safe CLI validation.

| Measure | Previous run | Current run |
| --- | --- | --- |
| Offline tests | 750 passed, 9 skipped | 780 passed, 9 skipped |
| Line coverage | 35,331/44,211 (79.91%) | 35,602/44,370 (80.24%) |
| Conditional edges | 11,832/20,828 (56.81%) | 11,980/20,934 (57.23%) |
| Inventory | 426 paths, 360 partial | 426 paths, 357 partial |
| Protected artifacts and Git work | 125 hashes, 179 status entries | All matched |
| Guarded synthetic demonstrations | All three passed | All three passed |

**Phase 5 remains open.** A separate fault probe also killed the first recovery worker after its SQLite claim. A third process recovered the original review, document and ledger without new dispatch. Correction order on two genuinely distinct conflicts, more invalid-session controls and callable-level gaps remain. Manual browser testing and external provider experiments remain postponed.

## Final Phase 5 offline technical acceptance

**Phase 5 offline technical verification is complete within its tested scope.** This is the acceptance decision for synthetic, isolated, offline execution.

P5-31 through P5-36 were reproduced and repaired. In two populated dossiers, opposite corrective upload orders gave the same authoritative identity and bank balance, deterministic ratios, separate journal operations and hashes. A replacement worker completed the original reviewer action after a recovery worker exited immediately following saved specialist writes. Older pending authorizations without durable identities and manifest-only supersession records fail closed for authorized inspection. Linked-correction rollback, connected session revocation, document period validation and OCR image lifetime are covered by regression tests.

| Measure | Final result |
| --- | --- |
| Offline regression | **809 passed, 0 failed, 9 optional live tests skipped** |
| Defects | **36 confirmed, 36 repaired**. No known unresolved Critical, High, Medium or Low defect in the verified offline scope. |
| Critical coverage | 36,111/44,443 (81.25%) overall lines and 12,137/21,004 (57.78%) conditional edges. See per-subsystem values in the coverage report. |
| Repository inventory | 426 paths, 204 Python files and 159 measured source modules. 194 partial dispositions include 115 measured source modules. |
| API and UI | 39 registered business operations matched the QA matrix. Connected AppTest exercised actual session invalidation, protected callback access and administrative and portfolio navigation. |
| Utilities and fixtures | All supported utility entry points accounted for. The fresh dataset check verified 100 profiles, 30 documentary ground truths and the model contract. Three known synthetic plausibility warnings remain. |
| SQLite and synthetic acceptance | Alembic `0008_conflict_reconciliation`, zero foreign-key violations in both stores, and all three localhost rehearsals passed. Case B returned to pending at 19.27% stressed DTI. |
| Preservation | All 125 protected digests and 181 starting Git status entries matched. Zero external LLM requests. |

The evidence is bounded to the validated inputs and environments. Process-local coverage includes unobserved defensive branches and excludes child-process executions from its denominator. Standard branch coverage was unavailable. The remaining exercised and unobserved behaviors are recorded in the inventory and QA matrices.

Manual browser visual acceptance, live Gemini and Groq validation, PostgreSQL runtime validation, real applicant processing and inspection of incomplete historical records remain separate. Academic reports, presentations and viva preparation remain deferred.
