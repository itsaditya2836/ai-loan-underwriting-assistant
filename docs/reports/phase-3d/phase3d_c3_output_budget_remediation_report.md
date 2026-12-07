# Phase 3D-C3-R — Specialist output budget and structured-response remediation

**Verified 7 December 2026, Asia/Kolkata**

**GO for one separately authorized, supervised, synthetic-only Gemini discrepancy rerun.** Verification and Credit Risk passed offline with revised output limits and more concise prompts. **Phase 3D-C3-B remains FAILED.** Live reliability with the revised configuration remains unverified. Real applicant data, unattended execution, backup credentials and Grok are **NO-GO** for this rerun. Phase 3E has not started.

## Original Phase 3D-C3-B live discrepancy run — FAIL

The user ran the supervised workflow with `gemini-3.1-flash-lite` and a synthetic applicant who declared INR 85,000 in monthly income. The payslip showed INR 45,000. All six physical requests received HTTP 200. Four responses passed structured validation and their reservations settled. Two failed validation and their reservations remained `FAILED`. The run confirmed parallel specialist scheduling and reached the mandatory human-review interrupt with zero open reservations. Pytest reported **1 failed in 10.31 seconds**. The prior complete-case workflow passed on its own fixture. [Complete-case live validation](phase3d_c2_live_workflow_validation_report.md)

| Specialist | Input | Output | Total | Latency (ms) | Finish reason | Structured validation | Estimated USD | Ledger |
| --- | ---: | ---: | ---: | ---: | --- | --- | ---: | --- |
| Extraction Evaluation | 337 | 151 | 488 | 1640.24 | `STOP` | PASS | 0.00031075 | `SETTLED` |
| Verification | 367 | 434 | 801 | 2392.76 | `MAX_TOKENS` | FAIL | 0.00074275 | `FAILED` |
| Fraud Investigation | 315 | 289 | 604 | 1838.50 | `STOP` | PASS, 3 of 3 citations resolved | 0.00051225 | `SETTLED` |
| Financial Analysis | 336 | 348 | 684 | 1929.49 | `STOP` | PASS, 12 of 12 citations resolved | 0.000606 | `SETTLED` |
| Credit Risk | 496 | 385 | 881 | 1672.04 | `MAX_TOKENS` | FAIL | 0.0007015 | `FAILED` |
| Underwriting Decision | 469 | 399 | 868 | 1961.58 | `STOP` | PASS, 12 of 12 citations resolved | 0.00071575 | `SETTLED` |
| **Total** | **2320** | **2006** | **4326** | — | — | **4 passed, 2 failed** | **0.003589** | **4 settled, 2 failed** |

Both failed responses had `output_truncated=true`, `STRUCTURED_OUTPUT_VALIDATION_ERROR`, diagnostic stage `output_truncated` and a degraded advisory result. Fraud Investigation produced its first successful live structured response. The costs are application estimates derived from provider-reported tokens. Actual provider billing was not verified.

## Truncation findings and prompt changes

Gemini explicitly reported `MAX_TOKENS` for Verification and Credit Risk. That finish reason establishes truncation even though their reported output totals were below the old configured caps of 450 and 400. The raw responses are unavailable, so the missing content and the reason for the gap between reported counts and configured limits are unknown.

Both agents send a compact JSON evidence packet in `<UNTRUSTED_EVIDENCE_DATA>` and a separate system instruction. ProviderManager estimates input as the character length of the combined prompt and instruction divided by four, rounded up. It rejects requests above the input limit or global output ceiling before dispatch. A request within those limits keeps its specialist cap. Gemini's SDK sends the cap as `generationConfig.maxOutputTokens` with the JSON response MIME type and provider-native schema. The SDK transformation preserved required properties for both contracts and Verification's nested items. [Common hybrid agent](../../../app/agents/base.py) · [ProviderManager](../../../app/llm/provider_manager.py) · [Gemini adapter](../../../app/llm/gemini_provider.py)

| Specialist | Potential output pressure | Prompt change |
| --- | --- | --- |
| Verification | Required summary up to 450 characters and up to ten optional nested interpretations. Each item requires a field ID, explanation up to 320 characters and follow-up up to 140 characters. It may also include a question up to 200 characters and a list of evidence IDs. The packet can supply up to six discrepancies and 15 evidence IDs. Repeating explanations or IDs in each item and restating document amounts can consume a large part of the old allowance. | Ask for concise explanations of material discrepancies and short, actionable evidence checks. Request complete required JSON, compact optional lists and no repeated explanations, citations or numbers. Preserve the restriction on declaring evidence verified. |
| Credit Risk | Required explanation up to 420 characters, up to four verification recommendations without individual length caps, an optional uncertainty summary up to 200 characters and up to 12 offered evidence IDs. The narrative and recommendations can repeat the same uncertainty, score, category and citations. | Ask for a brief plain-language explanation of the authoritative Random Forest result, focused on material uncertainty and actionable verification. Apply the same instructions on required JSON and repetition. Preserve restrictions on changing scores or categories, inventing feature importance, claiming causal proof or issuing a decision. |

The live Fraud Investigation summary used “verified evidence” while the income discrepancy was unresolved. The prompt now describes extracted documentary evidence as extracted and reserves “human-verified” for evidence supported by a human verification record. Fraud severity, proof safeguards and the 450-token cap stay in force. The two specialist schemas and the strict Pydantic `extra="forbid"` contract are intact. Gemini `MAX_TOKENS` is rejected before JSON parsing, including when the response appears complete. [Verification](../../../app/agents/verification_agent.py) · [Credit Risk](../../../app/agents/risk_agent.py) · [Fraud Investigation](../../../app/agents/fraud_agent.py) · [Structured validation](../../../app/llm/base.py)

## Request limits and persistent accounting

| Specialist | Previous output cap | Revised output cap | Revised estimated reservation at 4,000 input tokens (USD) |
| --- | ---: | ---: | ---: |
| Extraction Evaluation | 450 | 450 | 0.001675 |
| Verification | 450 | 650 | 0.001975 |
| Fraud Investigation | 450 | 450 | 0.001675 |
| Financial Analysis | 400 | 400 | 0.001600 |
| Credit Risk | 400 | 600 | 0.001900 |
| Underwriting Decision | 450 | 450 | 0.001675 |
| **Six-request total** | **2600** | **3000** | **0.010500** |

The repository catalog prices this Gemini model at USD 0.25 per million input tokens and USD 1.50 per million output tokens. Six requests at the 4,000-token estimated input limit contribute USD 0.00600. The output allowances contribute USD 0.00390 before and USD 0.00450 after, increasing the total from **USD 0.00990 to USD 0.01050**. The four-call complete-case estimate moves from USD 0.00655 to USD 0.00685. The harness retains the 1,000-token global output ceiling, 4,000-token estimated input limit, six physical requests and USD 0.02 estimated case cap. A lower configured global output ceiling still blocks an over-limit request before it receives a reservation or reaches Gemini. [Model registry](../../../app/llm/model_registry.py) · [Workflow harness](../../../tests/test_phase3dc1_gemini_workflow.py)

The transport guard verifies the actual SDK wire limit and its matching persistent reservation for every physical request and rejects duplicate reservations and specialist dispatches. An offline concurrency test held one revised-size reservation open. A second manager could not dispatch for the same case when the combined estimates exceeded the remaining allowance. Credential changes and run IDs use the existing case ledger. The healthy and failure workflow runs finished with zero open reservations.

A truncated response consumes its request slot and keeps a `FAILED` ledger status. The adapter retains reported counts, including thinking tokens in the output count when candidate counts are available. The ledger uses reported input and output counts when both are available and keeps the full reservation estimate when those counts are incomplete. In the original run, the user reported that both failed requests finalized slightly above their initial reservations. The precise initial values were unavailable. The offline truncation test reproduced above-reservation finalization on both specialists with explicit usage. This follows the existing design. The persistent gate limits the estimates used to admit new calls, while finalization records reported usage even when it exceeds an individual reservation. The estimate excludes items such as provider-side schema overhead and is separate from actual billing. Retries, fallback and automatic credential switching are disabled for the supervised run. [ProviderManager](../../../app/llm/provider_manager.py) · [Persistent concurrency test](../../../tests/test_phase2d_langgraph.py) · [Credential continuity regression](../../../tests/test_phase3dc1_gemini_credentials.py)

## Offline evidence and deterministic safeguards

- The mocked complete case and healthy income-conflict case passed with four and six structured responses respectively. The six-request test independently asserts each specialist's exact wire cap. The transport guard matches each wire cap to the reserved output count, and the test verifies the reserve price against the ledger token estimates.
- The new truncation regression returns `MAX_TOKENS` with complete-looking Verification JSON and incomplete Credit Risk JSON. Both fail with the truncation diagnostic, retain reported usage and consume their slots. The other four responses settle, and six-specialist acceptance fails. The transport guard rules out repeated requests and the results show no fallback. Existing diagnostics tests cover strict rejection of unexpected authoritative properties and conservative accounting when usage is missing.
- The harness filters invented citations, checks offered evidence IDs and keeps advisory references inference-tagged. It checks that credential values do not appear in the request body, safe diagnostics, telemetry, audit records, case state or disposable databases. Offline provider tests use synthetic credentials.
- The mocked workflows match their LLM-disabled baseline on extracted values and validation status, verified fields and discrepancies, fraud flags and severity, EMI, declared and stressed DTI, Random Forest inputs, score and category, and deterministic eligibility. The conflict remains unresolved and requires human review. The parallel checkpoint and human-review interrupt are confirmed. `proof_of_fraud_claimed == False` and `final_loan_execution_authorized == False` are preserved. [Workflow regressions](../../../tests/test_phase3dc1_gemini_workflow.py) · [Structured-output regressions](../../../tests/test_phase3dc2_structured_output.py)

## Files changed

| File | Change |
| --- | --- |
| [app/agents/verification_agent.py](../../../app/agents/verification_agent.py) | Concise discrepancy instructions and 650-token cap. |
| [app/agents/risk_agent.py](../../../app/agents/risk_agent.py) | Concise credit-risk instructions and 600-token cap. |
| [app/agents/fraud_agent.py](../../../app/agents/fraud_agent.py) | Clarify extracted evidence and human verification in the prompt. |
| [tests/test_phase3dc1_gemini_workflow.py](../../../tests/test_phase3dc1_gemini_workflow.py) | Guard the revised caps and cover wire limits, reservations and two forms of truncation in the graph. |
| [tests/test_phase2d_langgraph.py](../../../tests/test_phase2d_langgraph.py) | Verify the global ceiling and concurrent persistent cost enforcement using both revised caps. |
| [phase3d_c3_output_budget_remediation_report.md](phase3d_c3_output_budget_remediation_report.md) | Record the live failure, offline remediation and one proposed rerun. |

## Offline validation and repository integrity

The full offline suite finished with **546 passed and 5 optional live tests skipped** in 64.35 seconds on Python 3.14.6. The focused suite finished with **144 passed and 5 optional live tests skipped** in 9.19 seconds. It covered Verification, Credit Risk, the hybrid agents, Gemini provider, structured-output diagnostics, credential selection, persistent budgets, discrepancy safeguards and both workflow fixtures. Ruff, Black across 184 Python files, dependency validation and `git diff --check` passed. Alembic upgraded a fresh disposable SQLite database to `0006_phase3c_conflict_reconciliation (head)`. The database passed integrity and foreign-key checks.

The workspace began on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 106 standard Git status entries. Pre-existing work was preserved. The nine protected SHA-256 checks matched for `.env`, the original SQLite databases and sidecars, the trained risk model and metadata, and both presentations. Tests ran on copied sources and fixtures with disposable state, checkpoint and document stores. Live opt-ins were disabled and a Python socket guard blocked internet connections during offline validation. No external provider requests were made and no actual credential values were inspected or recorded.

## Exact command for one separately authorized live rerun

After separate authorization, load the primary credential locally and run this command once from the repository root with the operator present. It selects the existing synthetic conflict fixture, primary slot 1 and `gemini-3.1-flash-lite` in the disposable harness. The guard applies the six-request maximum and USD 0.02 estimated case cap. Every specialist must satisfy the existing acceptance criteria. An interrupted or failed attempt requires fresh authorization. This command was not run in Phase 3D-C3-R. [Discrepancy readiness report](phase3d_c3_discrepancy_readiness_report.md)

```sh
GEMINI_API_KEY="${GEMINI_API_KEY:?Load the primary Gemini credential locally}" \
  GEMINI_CREDENTIAL_SLOT=1 GEMINI_ENABLED=false GROK_ENABLED=false LLM_FALLBACK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=0 RUN_LIVE_GEMINI_EXTRACTION_TEST=0 \
  RUN_LIVE_GEMINI_DISCREPANCY_TEST=1 GEMINI_DISCREPANCY_AUTHORIZED=1 PYTEST_ADDOPTS= \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_phase3dc1_gemini_workflow.py::test_live_supervised_gemini_discrepancy_workflow'
```

The offline results verify the revised request and validation behavior. The separately authorized rerun is needed to determine whether Gemini can complete both structured responses under the revised caps. The Phase 3E upload crash-recovery limitation remains open. [Upload integrity report](phase3d_a1_upload_integrity_report.md)
