# Loan Officer manual acceptance remediation

8 December 2026 · Connected synthetic environment · [Original acceptance audit](loan-officer-manual-acceptance-audit-2026-12-08.md)

## Outcome

Arjun Sharma’s four original synthetic PDFs passed through a fresh, authenticated FastAPI workflow in disposable storage. The corrected extractor found the generated reference. Both the stored decision and the API reported `CONSISTENT`. Safari displayed the same result and showed that human review was still pending. The original live application, its audit history and its evidence files were preserved.

The same check caught a real missing bank statement and real income and name discrepancies. The new safeguard identifies the evidence that needs review. It does not treat routine human sign-off as an evidence problem.

## Before and after

| Defects | Before | After and reproduction |
| --- | --- | --- |
| P5-37 · Reference parsing | The connected test accepted all four copied PDFs, then failed because the reloaded checkpoint had no extracted `applicant_id`. | Submit the copied profile and PDFs to a disposable API. Run the workflow, recreate the service and reload the thread. The same assertion passes. The parser also covers generated hexadecimal and fallback references, explicit custom IDs, known embedded IDs, malformed tokens and disagreements. [Parser](../../../app/document_processing/applicant_reference.py) · [Regression](../../../tests/test_manual_acceptance_remediation.py) |
| P5-38 to P5-40 · Readiness, eligibility and safeguards | A generic extraction lifecycle flag controlled decision reconstruction. Profile eligibility ran an assumed-document rule. The persisted and displayed verification statuses could disagree, and the safeguard gave no specific cause. | The document summary reports coverage and processing independently from decision-evidence completeness. Connected eligibility uses the profile rules and labels their scope. Verified discrepancies and validated evidence issues drive the stored and projected status. Results display one documentary safeguard and expandable safe evidence. [Reconstruction](../../../app/agents/base.py) · [Verification precedence](../../../app/document_processing/verification_status.py) · [Consistency diagnostics](../../../app/orchestration/consistency.py) |
| P5-41 to P5-42 · Workflow and audit presentation | Arjun’s evaluation existed in the checkpoint store while Results and Case Workspace said “Not Run.” Audit Trail showed an empty list without a link to the executed workflow. | A pending case displays “Awaiting human review” and indicates execution limitations when present. Overview identifies the distinct completed-audit KPI. Audit Trail and Case Workspace link to the scoped timeline. Safari verified the Audit Trail link expanded the correct timeline. No legacy audit row was fabricated. [Results](../../../app/ui/views_results.py) · [Case Workspace and Audit Trail](../../../app/ui/views_portfolio.py) |
| P5-43 and P5-45 · Locked intake and role routing | Officer document actions led to a locked wizard with submit controls. Human Review opened a queue that denied the officer. | Document Review explains the lock and offers Case Workspace. A locked draft cannot offer upload or submission controls. Officers land on the selected case’s read-only Human Review tab. Connected AppTest verified review navigation for Loan Officer, Underwriter, Supervisor and Administrator. Safari verified the officer route and locked document view. [Intake](../../../app/ui/views_intake.py) · [Navigation](../../../app/ui/state.py) |
| P5-44 and P5-46 · Uploader and layout | The uploader showed a 200 MB limit beside 25 MB form text. Verification metrics clipped and wide inventory columns had little indication of horizontal scrolling. | The uploader and API enforce 25 MiB. AppTest checked the widget’s actual configured limit and label, and API and form validation agreed one byte below, at and one byte above the cap. The supplied label replaces the widget’s abbreviated limit text. Verification uses responsive text cards. The inventory wraps its headers and provides a labelled, focusable horizontal scroll region. [Upload validation](../../../app/document_processing/security.py) · [Shared UI styles](../../../app/ui/components.py) |
| P5-47 to P5-49 · Cache, catalogue and DTI | The wizard preview key omitted the applicant reference and Document Review could pick another case’s latest preview. Catalogue evidence without manifest backing could appear ready to run. DTI labels did not identify their different inputs. | Preview lookup uses the same applicant and attachment signature in both views. Connected catalogue actions surface provenance problems and no longer offer a run where the inventory is unverified. The existing server guard remains in place. Results explain that eligibility DTI uses existing obligations and financial analysis DTI includes the proposed installment. [Preview and intake](../../../app/ui/views_intake.py) · [Results and catalogue guard](../../../app/ui/views_results.py) |

Verification precedence for current evidence is `CONFLICT` → `UNAVAILABLE` → `INCOMPLETE` → `UNVERIFIED` → `HUMAN_VERIFIED` or `CONSISTENT`. Explicit gaps take precedence over agreement in other fields. An authorized verification event must apply to the current evidence set. Historical saved decisions remain available through their existing records.

## Connected case results

The Arjun regression uses the copied application profile and the four live-audit PDFs when `ACCEPTANCE_REPRO_SOURCE` points at the private copy. The portable version creates equivalent native-text test PDFs. The six catalogue dossiers use their existing PDFs. The test submits and registers each case in its own temporary FastAPI store, then reloads the LangGraph checkpoint.

| Case | Profile eligibility | Stored and projected verification | Documentary conflict | Advisory outcome |
| --- | --- | --- | --- | --- |
| `APP-20261208-9059` | Eligible | Consistent | None. Four required categories present and the exact reference is extracted. | Manual Review in the provider-disabled localhost run. Human review pending. |
| `APP0002` | Eligible | Consistent | None | Approve in the deterministic regression. Human review pending. |
| `APP0001` | Ineligible | Consistent | None | Reject advisory. Human review pending. |
| `APP0026` | Eligible | Consistent | None | Manual Review on other grounds. |
| `APP0006` | Eligible | Conflict | Monthly income discrepancy | Manual Review |
| `APP0011` | Eligible | Conflict | Applicant name discrepancy | Manual Review |
| `APP0016` | Eligible | Incomplete | Missing required bank statement | Manual Review |

The expanded regression also covers a fallback reference produced by the wizard generator, labelled custom references, ambiguous and malformed references, an ID mismatch and file-size boundaries. The existing connected verification tests cover unreadable evidence and authorized verification. Mock-provider checks exercise the intended extraction-advisory path with a genuine missing reference. All case projections preserve `proof_of_fraud_claimed=false` and `final_loan_execution_authorized=false` where asserted.

## Verification

- The full offline suite passed **840 tests** with **9 optional live tests skipped**. All **31 focused regressions** passed, including the connected replay of Arjun’s four copied PDFs. The three standard localhost cases A, B and C passed. The isolated browser fixture also reported `CONSISTENT`, complete evidence and pending review.
- Ruff, Black, Python compilation, dependency validation and Git whitespace checks passed.
- Fresh migration reached `0008_conflict_reconciliation`. Both disposable SQLite stores passed integrity checks and had zero foreign-key violations. Both copied original stores also passed integrity and foreign-key checks. All 128 protected SHA-256 values matched.
- The original FastAPI and Streamlit processes stayed on ports 8000 and 8501 respectively. Existing uncommitted changes were preserved. The disposable test servers were stopped after verification. No originals, historical rows, trained model files, presentations or local credentials were overwritten. No external provider calls, commits or pushes were made.

### Safari evidence and limits

The remediation conversation contains sanitized screenshots of the corrected Results view in light mode and the read-only document inventory in dark mode. Safari also confirmed that the Officer’s Human Review button opens the case tab and Audit Trail opens the checkpoint execution timeline. The final uploader configuration was verified through AppTest and the connected upload boundary regression. A Safari capture of the fresh uploader and browser console or request inspection were unavailable. The final desktop inventory spacing change was checked through the stylesheet and suite, after the screenshot had been captured.

## Historical applications

The existing Arjun thread is already paused awaiting human review. The start endpoint rejects a parallel evaluation of a paused application. Recovery restores interrupted authorized work. It does not run a new extraction on an otherwise healthy pending case. The existing supplementary workflow is available when an authorized Checker formally requests follow-up and an authorized user uploads substantive new evidence. That workflow incorporates new evidence and preserves the prior decisions and hashes. It does not provide an unconditional re-extraction of the unchanged original PDFs. The linked correction path has separate authorization and audit requirements and is not a retry mechanism. There is no supported one-click reevaluation of Arjun’s healthy pending thread against the unchanged originals. [Workflow API](../../../app/api/routes/workflows.py) · [Coordinator](../../../app/api/workflow_coordinator.py)

## Restart and fresh synthetic submission

For a new test, start an isolated instance from the corrected checkout. It can run alongside the existing application.

An officer later submitted `APP-20261208-15B3` with four PDFs that still printed `APP-20261208-9059`. The copied checkpoint confirmed a genuine reference mismatch with no extraction or category-coverage errors. The intake review now warns before submission when a document preview detects this mismatch, and Results identifies the affected filenames from saved verification findings. Both historical cases were left intact.

```zsh
cd '/Users/aditya/Desktop/Stuff/Mini Project'
DEMO_DIR=$(.venv/bin/python scripts/synthetic_demo.py init)
printf '%s\n' "$DEMO_DIR"
```

In two terminals, use the printed workspace path as `DEMO_DIR`.

```zsh
# Terminal 1
.venv/bin/python scripts/synthetic_demo.py backend "$DEMO_DIR"

# Terminal 2
.venv/bin/python scripts/synthetic_demo.py frontend "$DEMO_DIR"
```

Open `http://127.0.0.1:18782` and sign in as `demo_officer` using the generated local credentials in that workspace. To prepare the synthetic manual fixtures without submitting them, run the following from the checkout in a third terminal.

```zsh
PROJECT_DIR="$PWD"
(cd "$DEMO_DIR" && PYTHONPATH="$PROJECT_DIR" "$PROJECT_DIR/.venv/bin/python" -c 'from scripts.demo_cases import prepare; prepare()')
```

Use the profile and PDFs in `$DEMO_DIR/fixture-pdfs/A` in the New Application wizard. Enter `APP9401` because that is the fixture’s printed reference. For a wizard-generated reference test, use synthetic PDFs that print the new reference. After submission, check that all required categories are present, Document Verification shows `CONSISTENT`, and the workflow waits for authorized review. For an alternative scripted rehearsal, use a separate unused workspace and run `.venv/bin/python scripts/synthetic_demo.py cases "$DEMO_DIR"` followed by `.venv/bin/python scripts/synthetic_demo.py verify "$DEMO_DIR"`. [Demo runbook](../../demo/FINAL_DEMO_RUNBOOK.md)

If you later choose to restart the existing ports, stop those processes from their original terminals and retain their existing environment and signing settings. From the checkout, run `.venv/bin/python -m uvicorn app.api.main:app --host 127.0.0.1 --port 8000` in the backend terminal. Run `API_BASE_URL=http://127.0.0.1:8000 .venv/bin/python -m streamlit run app/main.py --server.port 8501` in the frontend terminal. Confirm both still point to the intended stores before signing in. The isolated setup above is ready for a fresh manual submission.
