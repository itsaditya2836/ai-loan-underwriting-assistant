# Final synthetic demonstration runbook

## Prepare a disposable environment

Run from the project root with the existing Python 3.14.6 virtual environment. The connected demo uses the checked-in Streamlit theme, FastAPI, SQLite and the existing trained model. The launcher creates a private workspace under the system temporary directory. Each initialization creates four local accounts, a workspace-specific JWT signing key, a fresh application database at revision `0008_conflict_reconciliation`, an empty document store, and a separate destination for LangGraph checkpoints. Synthetic source PDFs remain in `fixture-pdfs` until they enter the supported upload route. The launcher copies the model and verifies its bytes and metadata.

```sh
DEMO_DIR=$(.venv/bin/python scripts/synthetic_demo.py init)
printf '%s\n' "$DEMO_DIR"
```

Copy the printed path into each terminal where you run a demo command. The launcher supplies the database, checkpoint, document and connected API settings for both services. It accepts only its private temporary workspace and rejects linked files. It also blocks outbound sockets and DNS in standard mode and discards inherited provider credentials and configuration.

The accounts are `demo_officer`, `demo_underwriter`, `demo_supervisor` and `demo_admin`. Random development-only passwords are in `$DEMO_DIR/demo-passwords.json` with owner-only permissions. Read the chosen password locally and keep it out of recordings, shared logs and screenshots. The accounts and signing key are unique to the workspace. The Officer submits cases, the Underwriter checks them, and the Administrator can view provider status.

## Start the standard offline demonstration

Run in separate terminals from the repository root.

```sh
# Terminal 1
.venv/bin/python scripts/synthetic_demo.py backend "$DEMO_DIR"
```

```sh
# Terminal 2
.venv/bin/python scripts/synthetic_demo.py frontend "$DEMO_DIR"
```

Open `http://127.0.0.1:18782`. The frontend uses `API_BASE_URL=http://127.0.0.1:18781`. A custom `--api-port` must be the same in the backend, frontend and case commands. `--ui-port` changes only the Streamlit port.

```sh
curl --noproxy '*' -fsS http://127.0.0.1:18781/api/v1/health
curl --noproxy '*' -fsS http://127.0.0.1:18782/_stcore/health
```

Sign in as the Administrator and open **Controls · Administration**. Confirm that Gemini and Groq are disabled and the status is configuration-only. Sign out before switching to the Officer. The guided three-case sequence can be run manually below or seeded through actual HTTP requests in a separate fresh workspace.

```sh
# Optional automatic offline rehearsal in an otherwise unused workspace
.venv/bin/python scripts/synthetic_demo.py cases "$DEMO_DIR"
.venv/bin/python scripts/synthetic_demo.py verify "$DEMO_DIR"
```

This sends the synthetic case journeys to the running FastAPI service, asserts provider disablement and saves measured outcomes in the workspace as `case-acceptance.json`. It uses the same application IDs as the manual run. Use a fresh workspace to repeat the rehearsal or to demonstrate live intake from scratch. Once a workflow starts, the verification command checks both SQLite stores, the migration revision and foreign keys.

## Walk through the cases

The exact field values for each case are in `$DEMO_DIR/fixture-pdfs/{A,B,C}/applicant.json`. Enter them in **Workspace · New Intake** and use the specified applicant ID. Upload the PDFs in each case folder through the connected uploader. Leave any PDFs under `follow-up/` for the supplementary step. The PDF source folder is separate from the application document store. Use **Processing · Doc Verification** to inspect classified documents and extracted evidence, and **Processing · Underwriting** to inspect the automated recommendation and agent results. Connected mode provides evidence summaries and provenance. Use the known synthetic source PDFs in the fixture folder for side-by-side reading.

1. **Case A — `APP9401`, complete and consistent.** Upload all four initial PDFs and run underwriting. Show the extraction result, evidence status, EMI and DTI, Random Forest score, eligibility outcome and pending human review. A consistent complete case can still call for manual review. Switch from the Officer to `demo_underwriter`, open **Decisions · Human Review**, and record the synthetic Checker decision with a reason and confirmation. Show the decision and its audit event separately from the automated recommendation.
2. **Case B — `APP9402`, declared income INR 85,000 and payslip INR 45,000.** Upload all four initial PDFs and run underwriting. Show the declared and stressed DTI, the income discrepancy and fraud indicators. An anomaly calls for investigation. The verification state and evidence remain distinct from a finding of fraud. As the Underwriter, select **Request Additional Info** with a reason and a request for corrected payroll. As the Officer, upload `B/follow-up/salary_slip_corrected.pdf` under its distinct name and reprocess without returning to pending. Show the historical conflict that remains after reprocessing. As the Underwriter, resolve the historical conflict using the original payslip, the corrective payslip and the salary evidence field (`net_salary` in the API). Enter a reason and confirm. Reconciliation may leave the review at **Additional Info Requested**. Use the separate **Return to Pending** action with a reason and the additional-information response. Verify the original PDF and its hash remain recorded.
3. **Case C — `APP9403`, incomplete evidence.** Upload only the three initial PDFs. Show the missing bank statement, incomplete verification and review restriction. As the Underwriter, request more information. As the Officer, upload `C/follow-up/bank_statement.pdf`, reprocess and return the case to pending review. Show the new document, updated verification state and prior request in **Records · Audit Trail**.

Keep the recorded documentary values and human verification state distinct in each case. The Random Forest output is a synthetic risk score. The recommendation and Checker decision do not execute or disburse a loan.

## Optional supervised Gemini demonstration

Use this mode only after separate, explicit user authorization for a supervised synthetic run. Create a **fresh** workspace. Select one credential slot locally and supply only its corresponding environment variable without putting a value in shell history or the runbook.

| Selected slot | Read locally from |
| --- | --- |
| 1 | `GEMINI_API_KEY` |
| 2 | `GEMINI_API_KEY_2` |
| 3 | `GEMINI_API_KEY_3` |

For example, after authorization and local selection of slot 1, check presence without printing the value and explicitly start the supervised backend.

```sh
test -n "${GEMINI_API_KEY:-}"
.venv/bin/python scripts/synthetic_demo.py backend "$DEMO_DIR" --authorized-gemini-slot 1
```

The backend sets `LLM_PROVIDER_PROFILE=gemini_only`, `GEMINI_MODEL=gemini-3.1-flash-lite`, the selected `GEMINI_CREDENTIAL_SLOT`, six application-level calls and a USD 0.02 estimated budget cap. Groq, retries and provider fallback remain disabled. Use the same frontend command. The network guard permits the Gemini API destination in authorized mode. The status page displays configuration readiness without calling the provider. Run only one approved synthetic case through the UI. One role can be skipped when its advisory conditions are absent. A successful reply is a structured, unverified advisory interpretation. If advice is unavailable or the budget closes, show the deterministic result and continue to authorized human review. Stop after the authorized case. The automatic `cases` command is for the offline mode only.

Gemini-only previously passed supervised synthetic validation. Groq-only and mixed-provider workflows failed live acceptance and remain experimental. No optional live demonstration ran during Phase 4A. [Historical Gemini validation](../reports/phase-3d/phase3d_c3_live_discrepancy_validation_report.md) · [Mixed-provider validation](../reports/phase-3d/phase3d_d4_mixed_provider_live_validation_report.md)

## Shut down

Sign out. Press **Ctrl+C** in each service terminal. Save only sanitized evidence if needed, keeping the local password file private. Initialize a new workspace for the next demonstration. The original project database and document tree are outside this workflow.
