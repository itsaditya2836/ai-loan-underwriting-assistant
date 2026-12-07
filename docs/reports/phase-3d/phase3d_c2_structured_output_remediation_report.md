# Phase 3D-C2-R — Extraction Evaluation structured-output remediation

**Verified 7 December 2026, Asia/Kolkata**

## Verdict

**GO for one separately authorized live Extraction Evaluation diagnostic, using the primary Gemini credential and synthetic evidence in the disposable harness.** The original Phase 3D-C2 workflow remains **FAILED**. The exact cause of the Extraction Evaluation response failure is unconfirmed. Phase 3D-C3 has not started.

Offline remediation now distinguishes response format, schema failures, and provider-reported truncation without retaining response bodies. It also preserves reported token usage when local validation fails. The model, 450-token Extraction Evaluation output limit, prompt, and response schema were retained.

## Original supervised workflow

The user-reported run made four requests and received four HTTP 200 responses. Three passed local structured-output validation. Pytest reported **1 failed in 9.87 seconds**. The parallel specialist checkpoint and mandatory human-review interruption were confirmed. No fallback occurred. The ledger retained or settled **USD 0.00257525 in estimated cost**, within the six-request and USD 0.02 estimated limits. These amounts are estimates. Actual provider billing was not verified.

| Role | Live outcome | Tokens, latency and ledger |
| --- | --- | --- |
| Central Orchestrator | Completed deterministic routing. Parallel specialist checkpoint and human-review interrupt confirmed. | No provider request. |
| Extraction Evaluation | HTTP 200 from requested and returned `gemini-3.1-flash-lite`. `STRUCTURED_OUTPUT_VALIDATION_ERROR`. Degraded, audit `requires_review`, zero advisory provenance references. | Input, output and thinking counts unavailable in the original diagnostics. 2202.34 ms. `FAILED`, USD 0.00073175 retained as `WORST_CASE_ESTIMATE`. |
| Financial Analysis | HTTP 200. Structured output valid, four citations resolved. | 302 input, 316 output. 1420.63 ms. `SETTLED`, USD 0.00054950 estimated. |
| Credit Risk | HTTP 200. Structured output valid, twelve citations resolved. | 488 input, 375 output. 1669.46 ms. `SETTLED`, USD 0.00068450 estimated. |
| Underwriting Decision | HTTP 200. Structured output valid, twelve citations resolved. | 392 input, 341 output. 1750 ms. `SETTLED`, USD 0.00060950 estimated. |
| Verification and Fraud Investigation | Completed deterministic processing. Advisory gates stayed closed as expected. | No provider requests. |

## Root-cause investigation

Extraction Evaluation first runs deterministic checks. When its advisory gate opens, it constructs a compact packet of missing document types, flagged field IDs, categories, severities and evidence IDs. The common hybrid agent wraps it as untrusted evidence, supplies a system instruction and sends the typed schema through the shared manager. The Gemini adapter specifies `response_mime_type="application/json"` and a provider-native schema. The response text is then parsed and validated locally with Pydantic `extra="forbid"`. Only a validated result reaches evidence-reference resolution and advisory construction. Unknown citations are dropped, and advisory findings cannot replace the deterministic extracted values.

The installed Google SDK's offline schema transformation retained the required top-level fields for all four response contracts and the nested required fields on both schemas that have object arrays. No provider request was needed for this inspection.

| Contract | Local requirements and Gemini schema shape |
| --- | --- |
| Extraction Evaluation | Required `overall_assessment` string, 1–400 characters. Optional `field_notes` array of up to 12 nested objects. Each note requires `field_id`, `contextual_explanation` and `suggested_next_action`, capped at 64, 320 and 120 characters. A Boolean review recommendation and citation list have defaults. |
| Financial Analysis | Required `overall_commentary` string, 1–420 characters. Optional `observations` array of up to eight nested objects. Each observation has three required strings and an optional citation list. |
| Credit Risk | Required `underwriter_explanation`, up to 420 characters. Optional advisory lists and a nullable uncertainty summary, with no array of nested objects. |
| Underwriting Decision | Required `executive_summary`, up to 450 characters. Optional string arrays for conflicts, questions and citations, with no array of nested objects. |

The Extraction Evaluation response DTO contains no enum. The extraction finding categories and severities are used in input and deterministic state. The regression tests exercise enum diagnostics with a typed test schema and leave the production DTO unchanged. The native schema did not explicitly express the local extra-field prohibition for any of the four contracts. Strict local validation continues to reject unexpected fields, including attempts to add authoritative output properties.

**Confirmed defects.** The old adapter extracted usage before local Pydantic validation, but the validation exception dropped it before settlement. The exception also hid every validation category, validation path, returned model and finish reason. The failure therefore retained its full reservation estimate. The original diagnostics cannot establish whether Gemini reported usage on that response.

**Plausible explanations.** Truncation is possible because the optional note list allows 12 notes with bounded but sizeable text and uses a 450-token output cap. Malformed JSON, missing required fields, invalid nested types or lengths, and unexpected properties also fit the reported error. The original response and finish reason were unavailable. The local SDK transformation showed no missing or incorrectly represented required field and provided no evidence for changing the schema, prompt or cap. A separately authorized live diagnostic is needed to gather discriminating evidence.

## Diagnostics and accounting

Validation diagnostics distinguish JSON parsing, schema validation, empty output and provider-reported output truncation. Details include the total failure count and up to eight normalized categories with paths built only from declared local schema properties. Array indices appear as `[]` and an unexpected key is represented by its known parent path. The Gemini adapter records a recognized finish reason, a `MAX_TOKENS` truncation indicator, and a sanitized model identifier when available. The verification harness associates these values with the affected role and records latency and usage. An explicit `MAX_TOKENS` result is rejected even when its prefix could parse as a valid JSON object. Malformed JSON without a finish signal remains a parsing failure with no confirmed truncation.

The diagnostics contain no raw response, input value, applicant details, provider exception string, credential or response-controlled field name. They are available in normalized responses, in-memory telemetry and harness output. The existing persistent budget ledger records standard usage fields with its failed or settled status. Available thinking tokens are reported separately in metadata and included in the Gemini output total when candidate counts are present.

A locally rejected structured response remains `FAILED` and consumes its request slot. Valid reported input and output counts are used to calculate and settle an estimate. Available partial counts are retained, and the reservation estimate is retained for pricing when required counts are missing. Validation errors remain non-retryable and trigger no fallback or credential change.

## Implementation and offline coverage

| File | Purpose |
| --- | --- |
| [app/llm/gemini_provider.py](../../../app/llm/gemini_provider.py) | Normalize reported counts, model identifier and finish reason. |
| [app/llm/base.py](../../../app/llm/base.py) | Preserve usage on local failure, classify diagnostics and reject known truncation. |
| [app/llm/schemas.py](../../../app/llm/schemas.py), [app/llm/exceptions.py](../../../app/llm/exceptions.py), [app/llm/telemetry.py](../../../app/llm/telemetry.py) | Carry privacy-safe diagnostics and usage across validation, responses and telemetry. |
| [app/llm/provider_manager.py](../../../app/llm/provider_manager.py) | Settle usage for locally rejected responses and preserve conservative estimates when required counts are absent. |
| [tests/test_phase3dc2_structured_output.py](../../../tests/test_phase3dc2_structured_output.py) | Cover valid, missing, enum, extra, invalid nested, malformed and truncated outputs, privacy and accounting. |
| [tests/test_phase3dc1_gemini_workflow.py](../../../tests/test_phase3dc1_gemini_workflow.py) | Reproduce an HTTP 200 Extraction Evaluation validation failure in the graph and prepare the single-request specialist diagnostic. |

Mocked offline cases verified failure accounting both with and without usage, the absence of retries and fallback, and safe rendering of a malicious field name and raw body. Existing extraction tests verify citation rejection and authoritative extraction invariants. The mocked workflow still reached human review with unchanged authoritative results when the Extraction Evaluation response failed. The other three invoked specialists still validated. The isolated specialist diagnostic passed with a mocked transport.

The full offline suite passed with **538 passed and 4 live tests skipped** in 63.68 seconds. The targeted suite passed with **102 passed and 4 live tests skipped**. Ruff, Black across 184 Python files, dependency checks and `git diff --check` passed. Isolated Alembic migration reached `0006_phase3c_conflict_reconciliation`, and SQLite integrity and foreign-key checks passed.

The workspace started on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 102 standard Git status entries. The pre-existing work remained present. SHA-256 digests matched for `.env`, original SQLite databases and sidecars, both presentation files, and the trained model and metadata. Verification used copied fixtures, disposable state and checkpoint databases, synthetic documents, disabled live opt-ins and a Python audit hook blocking outbound internet sockets. No external provider requests were made.

## Proposed separately authorized diagnostic command

This prepares the same synthetic fixture using the existing upload and deterministic LangGraph baseline. It captures the Extraction Evaluation input at the point of invocation and runs the real specialist alone through the existing Gemini adapter. This reproduces the same prompt-building, type, configured model and 450-token output contract. New evidence IDs and model generation may differ. It cannot recreate the missing original response or replace full workflow validation.

The scope is **one physical request**, primary slot only, a persistent disposable case ledger, maximum estimated input of 4,000 tokens, maximum output of 450 tokens and an estimated **USD 0.002** cap. At the repository's catalog rates the maximum request estimate is USD 0.001675. SDK, manager and workflow retries and fallback stay disabled. The HTTPS guard pins the Gemini endpoint and requires an open eligible reservation before dispatch.

Run only after separate explicit authorization and with the primary credential loaded locally. The command was prepared and was not run live in Phase 3D-C2-R.

```sh
GEMINI_API_KEY="${GEMINI_API_KEY:?Load the primary Gemini credential locally}" \
  GEMINI_CREDENTIAL_SLOT=1 GEMINI_ENABLED=false GROK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=0 \
  RUN_LIVE_GEMINI_EXTRACTION_TEST=1 GEMINI_EXTRACTION_AUTHORIZED=1 \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_phase3dc1_gemini_workflow.py::test_live_extraction_diagnostic'
```

A successful specialist diagnostic would validate this contract on one live response. Full workflow validation would still be pending. The Phase 3E upload crash-recovery limitation remains open. [Upload integrity report](phase3d_a1_upload_integrity_report.md)
