# Phase 3D-C1 — Secure Gemini credential selection and workflow readiness

**Verified 6 December 2026, Asia/Kolkata**

## Executive summary and verdict

**GO for one separately authorized, supervised, synthetic-only Gemini workflow in Phase 3D-C2.** Use the disposable harness and explicitly select slot 1, the only live-validated credential. The live run remains subject to a maximum of six HTTPS generation requests and a USD 0.02 estimated case budget. Phase 3D-C1 made no external provider requests and did not start Phase 3D-C2.

The complete synthetic fixture made four mocked requests and stopped at human review. A separate offline income-conflict fixture exercised all six specialist call gates and preserved deterministic stressed-income calculations. **NO-GO for real applicant data, unattended execution, or Grok.** Slots 2 and 3 have only been exercised with synthetic credentials.

## Credential selection and quota behavior

| Environment variable | Purpose |
| --- | --- |
| `GEMINI_API_KEY` | Primary credential in slot `1`. Existing primary-only configurations continue to work. |
| `GEMINI_API_KEY_2` | Optional backup in slot `2`. |
| `GEMINI_API_KEY_3` | Optional backup in slot `3`. |
| `GEMINI_CREDENTIAL_SLOT` | Explicit slot selection. Accepts `1`, `2`, or `3`. Defaults to `1` for the application. The live harness requires an explicit slot. |
| `RUN_LIVE_GEMINI_WORKFLOW_TEST` | Set to `1` to opt in to the standalone workflow test. |
| `GEMINI_WORKFLOW_AUTHORIZED` | Set to `1` only after separate authorization for the one supervised run. |

The existing Pydantic Settings object loads the keys and passes only the selected value through ProviderManager to the existing Gemini adapter. A missing or blank selected key returns `MISSING_API_KEY` before SDK construction. An invalid slot fails settings validation. The health check reflects the selected slot. Use a newly started process for an authorized credential change. Both providers remain disabled in application-wide defaults, and Grok configuration and behavior were preserved.

The credential fields are excluded from settings repr and serialization. Settings errors hide their input values, and fallback validation does not attach the entire settings object to the error. The adapter returns sanitized SDK error categories. ProviderManager redacts configured credential material echoed in Gemini responses and revalidates structured output before exposing it downstream. It preserves reported usage when the redacted response is valid. The harness asserts that no configured key appears in the transmitted body or the safe diagnostics, case state, telemetry, audit records, or disposable database and checkpoint files. It checks the expected authentication header without printing it.

Authentication failure and HTTP 429 retain their error categories. There is no automatic key switching, rotating, quota pooling or budget reset. Existing retry and fallback policies are independent of slot selection. The persistent budget is keyed by application ID and continues across provider manager instances, credential changes and run IDs. Mocked requests from two different slots settled in the same ledger and exhausted the case call cap. A third selected slot could initialize a client but was blocked before dispatch.

## Harness and isolation

The harness generates four PDF files in memory and uses the existing upload handler to stage, validate, publish and record the synthetic application, identity, salary and bank evidence. It runs in a temporary working directory with a fresh workflow database, a separate LangGraph checkpoint database, and a new dossier directory. The trained risk artifact and metadata are copied for the deterministic ML check. The harness uses no existing applicant files and only the test process enables Gemini. The optional live test uses the installed Gemini SDK and production adapter.

The applicant and all values are fabricated. The complete fixture has a declared monthly income and PDF net salary of INR 85,000, monthly EMI of INR 5,000, a requested INR 350,000 loan over 36 months, and self-reported score of 760. The separate offline stress fixture changes only the PDF net salary to INR 45,000 to exercise divergence handling.

Before the local baseline or the Gemini-enabled workflow processes its dossier, the harness checks the successful upload receipt and record IDs, exact file and manifest membership, manifest path, and SHA-256 against independently generated fixture bytes. It rejects missing or extra files, symlinks, hash differences, superseded records, leftover staging directories, and unconfirmed uploads. A process interruption between publication and SQLite commit can still leave unmanifested files outside this isolated harness. Durable recovery remains Phase 3E work. [Phase 3D-A.1 upload integrity report](phase3d_a1_upload_integrity_report.md)

The workflow starts once and stops at the human-review interrupt. It does not resume, reprocess evidence, or execute a final loan decision. Actual checkpoint history shows the verification, fraud and financial nodes scheduled together. Execution audit and agent metadata confirm which nodes ran, which call gates opened, and which provider results degraded. The local deterministic baseline runs separately with LLMs disabled. The harness compares extracted values and validity, verification status and discrepancies, fraud flags and severity, EMI, DTI, stressed income, ML score and category, eligibility rules, and human-authorization state. All mocked outcomes retained mandatory human review and `final_loan_execution_authorized == False`.

## Agent participation and resource limits

| Role | Complete fixture with a healthy mocked transport | Requested output cap |
| --- | --- | --- |
| Central orchestrator | Deterministic routing, checkpointing and review interrupt. Zero requests. | — |
| Extraction evaluation | One request. The PDF completeness and confidence checks opened the advisory gate. | 450 tokens |
| Verification | NOT INVOKED — Gate not satisfied. | 450 tokens |
| Fraud investigation | NOT INVOKED — Gate not satisfied. | 450 tokens |
| Financial analysis | One request for financial commentary. | 400 tokens |
| Credit risk | One request for ML risk commentary. | 400 tokens |
| Underwriting decision | One request for advisory synthesis. | 450 tokens |

Each role reports its gate, request attempt, requested and returned model where available, structured validation, evidence-reference validation, safe advisory summary, latency, tokens, estimated cost, reservation state, and fallback or degradation. LLM evidence stays tagged as inference. Invented evidence IDs were discarded in mocked runs, and contradictory model commentary did not replace calculated DTI. A role whose gate stays closed is recorded separately from a failed provider request.

The transport guard allows only POST requests for `gemini-3.1-flash-lite` to Google's Gemini HTTPS generation endpoint. It checks the selected key header, enforces each agent's existing output limit on the wire, and requires a matching open persistent reservation before dispatch. A shared lock enforces the session limit across agents. The guard rejects repeat dispatches using the same reservation, repeats for an already dispatched role, and calls for another application ID. New run IDs, credential changes and parallel execution cannot open a new call allowance inside the test process. The live test claims one workflow per process. Its terminal command targets one test and is intended for one supervised invocation, with no parallel worker or automatic rerun.

The harness disables ProviderManager and workflow retries, Gemini SDK retries and fallback. Estimated input is bounded at 4,000 tokens per request and the separate aggregate estimate is capped at USD 0.02. At the existing catalog rates, the six-agent input and output limits yield an estimated upper reservation total of USD 0.00990. The complete fixture's four observed gates have a corresponding estimate of USD 0.00655 at those maximum sizes. Actual payloads can be smaller. The input estimator is approximate and excludes provider-side schema overhead. Both the estimates and the SQLite ledger are distinct from provider quotas and actual billing.

## Mocked verification

| Scenario | Requests through mocked transport | Result |
| --- | ---: | --- |
| Complete fixture | 4 | Four validated structured responses and settled reservations, totaling USD 0.000512 at mocked token counts. |
| Income conflict | 6 | All specialist gates opened. The stressed DTI remained higher than declared-income DTI and matched the deterministic baseline. |
| Provider rate limit | 4 | HTTP 429 degraded advisory processing. There was no retry, key switch or fallback. |
| Provider response containing a synthetic credential | 4 | Redacted and revalidated at the decision stage. Usage accounting was preserved, and the credential did not enter outputs or persisted state. |
| Reduced call cap of one | 1 | A single settled request. Later requests were blocked by the persistent cap. |
| Zero estimated cost allowance | 0 | No request reached the transport. The deterministic graph still reached human review. |

Targeted credential and harness checks covered primary-only and three-key setups, both backups, missing and invalid slots, disabled Gemini, authentication failure, quota errors, cost and call limits, budget continuity, disclosure and persistence checks, dossier integrity failures and both required opt-ins. Existing provider tests covered Grok. Discrepancy, upload integrity and supplementary lifecycle tests used separate fixtures with outbound sockets blocked.

## Files changed

| File | Purpose |
| --- | --- |
| [config/settings.py](../../../config/settings.py) | Three secret fields through the existing settings architecture, validated slot selection and sanitized validation. |
| [app/llm/provider_manager.py](../../../app/llm/provider_manager.py) | Selects the active key, scopes the Gemini client cache by slot, and discards credential echoes. |
| [.env.example](../../../.env.example) | Lists the supported variables with empty credential placeholders and disabled opt-ins. |
| [tests/test_phase3dc1_gemini_credentials.py](../../../tests/test_phase3dc1_gemini_credentials.py) | Offline credential selection, error handling and cross-slot budget checks. |
| [tests/test_phase3dc1_gemini_workflow.py](../../../tests/test_phase3dc1_gemini_workflow.py) | Isolated synthetic workflow, offline transport cases, and one explicitly authorized live test. |

## Repository and validation

The full offline suite passed with **524 passed and 3 live tests skipped** in 70.01 seconds on Python 3.14.6. The targeted regression passed with **118 passed and 3 live tests skipped**. The skips were the two standalone provider smoke tests and the supervised Gemini workflow test. The starting branch was `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 99 standard Git status entries. All starting paths were retained. The two test modules and this report brought the count to 102. Before-and-after SHA-256 checks matched for `.env`, both original project databases, the Stage 7 WAL and SHM sidecars, `Phase 1.pptx`, the trained risk model and its metadata. Tests ran from copied source with temporary databases, documents and checkpoints. Their Python socket guard denied outbound internet connections, and the live opt-ins were disabled. The offline suite used only synthetic keys and mocked provider responses.

Ruff, Black across 183 Python files, dependency validation and `git diff --check` passed. A fresh private SQLite copy reached Alembic head `0006_phase3c_conflict_reconciliation` and passed integrity and foreign key checks. No new migration or dependency was needed.

## Phase 3D-C2 terminal command

Run only after explicit authorization for **one** supervised workflow. Load the previously validated primary credential into the VS Code terminal environment using the local secret store. Run from the project root with the operator present.

```sh
GEMINI_API_KEY="${GEMINI_API_KEY:?Load the primary Gemini credential locally}" \
  GEMINI_CREDENTIAL_SLOT=1 GEMINI_ENABLED=false GROK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=1 GEMINI_WORKFLOW_AUTHORIZED=1 \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_phase3dc1_gemini_workflow.py::test_live_supervised_gemini_workflow'
```

The command increments no persistent production budget and changes no provider defaults. It runs with a newly generated case and disposable ledger. If it fails or is interrupted, retain the safe terminal diagnostics and get fresh authorization before another run. Backup credential validity, real workflow latency, actual token usage, account quota headroom, and confidence in live advisory quality remain to be established.
