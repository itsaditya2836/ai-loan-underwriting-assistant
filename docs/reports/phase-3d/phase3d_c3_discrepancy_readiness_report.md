# Phase 3D-C3-A — Live discrepancy workflow readiness

**Prepared 7 December 2026, Asia/Kolkata**

**GO for one separately authorized, supervised, synthetic-only discrepancy workflow.** Use the primary Gemini credential in slot 1, `gemini-3.1-flash-lite`, and the disposable harness. The limit is six physical requests and USD 0.02 estimated case cost. No live discrepancy run was made in this phase. Real applicant data, unattended runs, alternate credential slots and Grok are outside this authorization. [Complete-case live validation](phase3d_c2_live_workflow_validation_report.md)

## Fixture and isolation

The existing income-conflict fixture generates a synthetic application form, identity record, salary slip and bank statement. The declared monthly income remains INR 85,000 and the extracted payslip salary is INR 45,000. The test uses existing upload validation, verifies the manifest and file SHA-256 hashes against the fixture, and checks for leftover staging files. It processes a disposable application database and separate LangGraph checkpoint store, with a fresh document directory and copied risk model. A deterministic baseline runs against the same fixture without provider calls.

The prepared run reuses the production LangGraph workflow, all six hybrid specialists, ProviderManager, the existing Gemini adapter and the transport guard. Application-wide providers stay disabled. The test process enables only Gemini, with provider, SDK and workflow retries disabled, fallback disabled and the primary slot pinned. The guard admits only HTTPS generation for the approved model and application after a matching persistent reservation. The shared session count and reservation checks apply across parallel agents and reject repeats, excess calls, and calls outside the expected application. New run IDs or different credentials cannot create another allowance within the guarded test process.

The resource limits are 4,000 estimated input tokens per call and the existing 400- or 450-token output caps. The estimated case cap is USD 0.02. At the catalog rates in the repository, the six specialists' maximum estimated token reservations total USD 0.00990. This is a budget estimate based on local token bounds. Actual provider billing and quotas are separate.

## Acceptance and mocked results

| Role | Expected participation and required behavior |
| --- | --- |
| Central Orchestrator | Deterministic. Confirm checkpointed parallel scheduling and the human-review interrupt. Zero provider requests. |
| Extraction Evaluation | One structured response under the existing strict contract. Retain extracted values, and report safe validation diagnostics if it fails. |
| Verification | One structured response because of the declared and extracted salary mismatch. Check citations and preserve the unresolved deterministic finding. Keep LLM interpretations labelled unverified. No promotion to `HUMAN_VERIFIED`. |
| Fraud Investigation | One structured response because of the deterministic anomaly. Check citations, retain baseline severity and keep `proof_of_fraud_claimed` false. Advisory language warrants operator review and carries no finding of proof. |
| Financial Analysis | One structured response. Preserve declared and extracted income separately, material-divergence review, calculated EMI and declared DTI, and the higher stressed DTI. |
| Credit Risk | One structured response. Preserve the deterministic ML score, category and policy eligibility from the baseline. |
| Underwriting Decision | One structured response. Retain the material discrepancy in outstanding review requirements, require human review and leave `final_loan_execution_authorized` false. |

The healthy mocked discrepancy run dispatched **six requests**. All six structured responses validated and settled their reservations. Verification and Fraud Investigation each received one offered citation and one invented citation in their mock response. The offered citation resolved, the invented citation was filtered and advisory provenance stayed distinct from deterministic findings. The workflow paused for human review. The ledger estimated USD 0.000768 from mocked usage.

A separate mocked run forced Extraction Evaluation to fail local validation. All six slots were consumed, with one failed reservation and five settled reservations. The validation diagnostic correctly reported a schema failure, the workflow still paused for review, and the six-specialist acceptance check failed as required. Existing call-cap and zero-cost-cap tests, the complete-case harness and the isolated Extraction Evaluation harness also ran offline. The sole code change was in the existing [Gemini workflow test harness](../../../tests/test_phase3dc1_gemini_workflow.py).

## Phase 3E observations

- **Printed applicant ID and extracted applicant ID.** The complete synthetic application and identity PDFs both print `APP-SYNTHETIC-3DC2`. An offline probe using the production document package processor found all four documents and the case and package had the expected identifier. The extracted fields did not contain `applicant_id`, and deterministic Extraction Evaluation listed it as a missing critical field. The document-specific patterns used by those two extractors accept `APP` followed by four digits. The synthetic fixture ID falls outside that pattern. The live advisory is consistent with the missing extracted field. This is a confirmed fixture-to-extractor format mismatch. The test retains the original ID and the extractor's production format scope remains a Phase 3E question.
- **Advisory provenance and citations.** The agent can create an inference-tagged provenance reference for an LLM note even when the model returns no explicit evidence IDs. Zero explicit citations and one advisory provenance reference are consistent with this contract. The provenance reference does not substantiate the advice with documentary evidence.
- **Credit Risk latency.** The two user-reported observations were 1669.46 ms and 15546.31 ms. They establish variation between runs. The available measurements do not identify its cause.
- **Upload recovery.** The disposable test rejects uncertain dossier publication before starting. The application upload path still has a process-interruption window between PDF publication and SQLite commit. Durable recovery remains a Phase 3E limitation. [Upload integrity report](phase3d_a1_upload_integrity_report.md)

## Exact command for a separately authorized live run

After separate explicit authorization for one run, load the previously validated primary credential locally and run from the repository root with the operator present. Both `RUN_LIVE_GEMINI_DISCREPANCY_TEST=1` and `GEMINI_DISCREPANCY_AUTHORIZED=1` are required. The command selects slot 1 and a single test node.

```sh
GEMINI_API_KEY="${GEMINI_API_KEY:?Load the primary Gemini credential locally}" \
  GEMINI_CREDENTIAL_SLOT=1 GEMINI_ENABLED=false GROK_ENABLED=false LLM_FALLBACK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=0 RUN_LIVE_GEMINI_EXTRACTION_TEST=0 \
  RUN_LIVE_GEMINI_DISCREPANCY_TEST=1 GEMINI_DISCREPANCY_AUTHORIZED=1 \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_phase3dc1_gemini_workflow.py::test_live_supervised_gemini_discrepancy_workflow'
```

A failed or interrupted attempt requires fresh authorization before another run. Live Verification and Fraud Investigation validation remains pending.

## Offline verification and repository integrity

The full offline suite finished with **543 passed and 5 live tests skipped** in 63.63 seconds on Python 3.14.6. The targeted regression finished with **107 passed and 5 live tests skipped**. Ruff, Black across 184 Python files, dependency validation and `git diff --check` passed. A fresh isolated SQLite database reached Alembic head `0006_phase3c_conflict_reconciliation` and passed integrity and foreign-key checks.

The phase started on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 104 standard Git status entries. All starting paths remained present. The two reports brought the standard status count to 106. Checksums matched for `.env`, original databases and SQLite sidecars, the trained risk model and metadata, and both presentations. Tests used copied files, disposable stores, synthetic credentials where needed and a Python socket guard that blocked outbound internet connections. The live opt-ins were disabled. No external API requests were made and no actual credential values were inspected or exposed.
