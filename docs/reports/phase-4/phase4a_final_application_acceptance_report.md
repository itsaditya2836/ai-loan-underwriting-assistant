# Phase 4A — Final application acceptance and synthetic demonstration

**7 December 2026, Asia/Kolkata**

## Executive summary

The isolated FastAPI and Streamlit services started successfully. All three synthetic cases completed the scripted HTTP rehearsal through the actual application. The complete case had consistent evidence and produced `MANUAL_REVIEW`. An authorized Checker later approved the synthetic case through human review. The income-discrepancy case produced a material increase in stressed DTI and was resolved through a separate corrective upload and authorized reconciliation. The incomplete case required the missing bank statement and a second evidence pass. All three retained mandatory human review and recorded zero external provider attempts.

Functional synthetic acceptance passed. Browser visual acceptance remains open. The browser access host was unavailable, and the isolated headless Chrome process aborted before rendering. No Phase 4A screenshots were captured. [Final demonstration runbook](../../demo/FINAL_DEMO_RUNBOOK.md)

## Isolated environment and launch

The launcher creates a new private temporary workspace with an application SQLite database, separate LangGraph checkpoint database, initially empty document store, independent signing key, four development-only demo accounts, copied synthetic catalog and copied model and metadata. It verifies model-copy hashes, runs Alembic `0007_phase3e_document_recovery`, reuses the existing demo-user seed procedure and rejects linked workspace paths. The synthetic PDFs are generated into a separate fixture directory, then uploaded using the authenticated FastAPI route. Startup uses the existing Uvicorn and Streamlit entry points. The standard process guard permits loopback traffic and rejects external DNS and network connections. [Launcher](../../../scripts/synthetic_demo.py) · [Scenario builder and HTTP rehearsal](../../../scripts/demo_cases.py) · [Existing demo-user seed](../../../scripts/seed_demo_users.py)

```sh
DEMO_DIR=$(.venv/bin/python scripts/synthetic_demo.py init)
```

Start the two foreground services in separate terminals from the repository root. Copy the printed workspace path into each shell.

```sh
.venv/bin/python scripts/synthetic_demo.py backend "$DEMO_DIR"
.venv/bin/python scripts/synthetic_demo.py frontend "$DEMO_DIR"
```

The defaults are FastAPI on `127.0.0.1:18781` and Streamlit on `127.0.0.1:18782`. The successful rehearsal used alternate ports `18783` and `18784` with the frontend pointing to `http://127.0.0.1:18783`. Both returned HTTP 200 through their respective health endpoints. The four identity accounts authenticated through the running API. Model readiness was verified by inference with the copied model and all 15 risk features. The application and checkpoint database passed integrity checks after real cases and the application database returned zero foreign-key violations.

```sh
.venv/bin/python scripts/synthetic_demo.py cases "$DEMO_DIR"
.venv/bin/python scripts/synthetic_demo.py verify "$DEMO_DIR"
```

Use Ctrl+C in each service terminal to shut down. A subsequent rehearsal uses a fresh initialization and needs no previous database or dossier. Exact operator steps, password handling and optional separately authorized Gemini configuration are in the runbook. [Final demonstration runbook](../../demo/FINAL_DEMO_RUNBOOK.md)

## Measured deterministic cases

All three fixtures used INR 350,000 in principal over 36 months, INR 85,000 declared monthly income, INR 5,000 existing monthly EMI and a synthetic input credit score of 760. Each run independently checked estimated new EMI **INR 11,375.86**, total EMI obligations **INR 16,375.86**, and declared DTI **19.27%** against the deterministic calculation. Each applied the 15-feature contract and scored **49.7 / LOW**. The score is a synthetic Random Forest estimate and is uncalibrated for real-world probability of default. Each initial automated result was **ELIGIBLE / MANUAL_REVIEW**. The policy and risk model were kept intact.

| Synthetic case | Initial result | Observed follow-up |
| --- | --- | --- |
| **A · APP9401** | Four committed and classified documents, no missing requirements, **CONSISTENT**, 34 section-level evidence references, no fraud anomaly. Mandatory review interrupted the workflow. | The Maker’s approval was rejected. The Checker’s authorized synthetic approval was recorded as **APPROVED** in human review. The original automated **MANUAL_REVIEW** remained visible. No disbursement was authorized. |
| **B · APP9402** | Four documents, **CONFLICT**, 35 section-level evidence references. The INR 45,000 extracted salary yielded **36.39%** stressed DTI, with **MEDIUM** anomaly `ANOM-INC-001`. | The INR 85,000 corrective payslip was uploaded under a new name. The conflict remained after reprocessing and cleared only after the Checker reconciled `net_salary`. Five documents remained, the original payslip retained its bytes and hash, one historical resolution was visible, and verification became **CONSISTENT**. Stressed DTI returned to **19.27%**. The immediate reconciliation response still reported `ADDITIONAL_INFO_REQUESTED`, even when return to pending was requested. The explicit **Return to Pending** action subsequently moved the case to `PENDING`. The Checker’s **Start Review** then recorded `IN_REVIEW` and reviewer identity. The runbook uses that separate action. |
| **C · APP9403** | Three documents, missing `bank_statement`, **INCOMPLETE**, 29 section-level evidence references. The workflow reached pending human review. | After the bank statement was uploaded and reprocessed, four documents were present, verification was **CONSISTENT**, no required documents remained missing and **PENDING** human review resumed. The earlier missing-evidence review action remained in the audit history. |

Case B’s anomaly remained an indicator. `proof_of_fraud_claimed` stayed false. `final_loan_execution_authorized` remained false for all three cases, including the Checker’s approval in Case A. All three had zero reserved or attempted provider calls. [Rehearsal assertions](../../../scripts/demo_cases.py) · [Prior integrity and human-review remediation](../phase-3e/phase3e_b_final_remediation_report.md)

## Security and integrity checks

The guarded HTTP rehearsal rejected invalid credentials, negative income, duplicate filenames, Maker approval, and the Officer’s attempt to view restricted integration status. An authorized Checker could approve with a reason, and an omitted reason was rejected. Logout invalidated the Officer’s bearer. The upload receipt and authorized manifest inventory matched the source PDF hashes and published bytes for initial and supplementary documents. The Case C hash-mismatch probe returned a sanitized 409 before underwriting continued. The exact bytes were then restored before the incomplete-evidence run.

A separate guarded localhost probe seeded an isolated unresolved-publication control and confirmed a sanitized HTTP 409 with `DOCUMENT_RECOVERY_REQUIRED`. The full offline suite also exercised actual process termination during upload and recovery, unresolved publication refusal, wrong-owner and symlink rejection, atomic refresh rotation, append-only audit, checkpoint recovery, fixture enrollment and populated migrations. Durable evidence is processed from the verified document snapshot. The recorded manifest digest remains authoritative. [Integrity and recovery regressions](../../../tests/test_phase3e_reliability.py) · [Dossier verification](../../../app/document_processing/dossier.py)

## Browser, UI and screenshot evidence

The in-app browser returned **“The browser access host is unavailable”** for the localhost URL. The separately installed Chrome executable was tried in a sandboxed headless session with a fresh profile, localhost-only proxy bypass and background networking disabled. It exited **134**, with no page DOM or screenshot. The API and Streamlit HTTP health checks still passed. Connected Streamlit AppTest against the running API verified Officer and Checker login, Results, Review Queue, Audit History, sign-out, and the light/dark preference states. Widget tests and code review establish application behavior only. They do not establish actual browser layout.

The historical light dashboard and dark application workspace screenshots were reviewed against the redesign reports. They show the existing Midnight Indigo direction and evidence/decision layout, and were kept as historical reference. The Phase 4A screenshot inventory is **empty**. No new screenshot directory was created. Desktop/tablet/narrow-screen layout, contrast, clipping, loading visuals, tables and the actual rendered error states remain open. There were no confirmed current rendering defects and no production UI or theme changes were made. [Light design reference](../../screenshots/ui_redesign/01_dashboard_light.png) · [Dark design reference](../../screenshots/ui_redesign/03_application_workspace_dark.png) · [Redesign report](../ui/UI_UX_REDESIGN_REPORT.md)

## Provider configuration

Both providers were disabled in the rehearsed services. The integrations endpoint reported configuration-only readiness. The launcher retained the application’s Gemini-only, Groq-only, mixed and legacy routing capabilities. The optional command selects the workspace-specific Gemini slot, `gemini_only` and `gemini-3.1-flash-lite`, with six persistent application calls and an estimated USD 0.02 cap, zero retries and fallback disabled. This command was neither started nor exercised against an external provider. Groq-only and mixed live workflow acceptance previously failed. [Historical supervised Gemini outcome](../phase-3d/phase3d_c3_live_discrepancy_validation_report.md) · [Mixed-provider failures](../phase-3d/phase3d_d4_mixed_provider_live_validation_report.md)

## Regression verification and protected files

| Check | Result |
| --- | --- |
| Full offline pytest | **671 passed, 9 skipped in 181.64 seconds**, matching the Phase 3E-B baseline. |
| Coverage | API, UI, authentication, upload recovery, document integrity, LangGraph, provider routing, persistent budgets and migration regressions ran as part of the full suite. |
| Ruff, Black, dependencies and whitespace | Ruff passed, Black passed across 198 Python files, `pip check` reported no broken requirements, and Git and new-report whitespace checks passed. |
| SQLite and migration | Disposable application and checkpoint integrity checks passed. Alembic revision `0007_phase3e_document_recovery`. Zero application foreign-key violations. |
| External LLM requests | **0**. Both providers were disabled in the actual services, all live pytest opt-ins were off, and the isolated case ledger contained zero reservations. |

The starting repository was `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 143 expanded Git status entries. The audit covers the original databases and their sidecars, original document tree, model, metadata, local configuration and presentation files. All **125 protected file hashes** matched, including all 116 original document-tree files. All 143 existing expanded Git status entries remained present. The final inventory contained 147 entries with only the two Phase 4A Markdown deliverables and the two demonstration scripts added. No Phase 4B artifacts were started.

## Phase 4B verdict

**GO for Phase 4B work based on verified functional evidence.** Keep visual acceptance and genuine screenshot capture open. The offline synthetic demonstration is ready on a private migrated workspace. An optional supervised Gemini demonstration still requires separate authorization. Unattended operation and real applicant processing remain **NO-GO**.
