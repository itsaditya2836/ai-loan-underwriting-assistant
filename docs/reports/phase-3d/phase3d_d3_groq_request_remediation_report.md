# Phase 3D-D3-R — Groq HTTP 400 request compatibility investigation

**Recorded 7 December 2026, Asia/Kolkata**

**Phase 3D-D3-B remains FAILED.** The first supervised Groq discrepancy workflow validated four specialist responses. Financial Analysis and Credit Risk returned HTTP 400. The original error bodies are unavailable, and offline inspection found no concrete request incompatibility. The remediation preserves the strict request contracts and adds safe HTTP diagnostics for two separately authorized, single-request tests.

Both separately authorized specialist diagnostics subsequently failed. The user selected mixed-provider routing instead of further Groq-specific remediation or completion-cap increases. The successful standalone Groq smoke test and six-specialist Gemini live workflow remain distinct evidence. [Groq smoke validation](phase3d_d2_groq_live_smoke_report.md) · [Gemini live discrepancy validation](phase3d_c3_live_discrepancy_validation_report.md) · [Mixed-provider readiness](phase3d_d4_mixed_provider_readiness_report.md)

## User-executed isolated Groq diagnostics — FAIL

| Specialist | HTTP / physical requests | Provider code and category | Completion cap | Transport to response headers (ms) | Quota wait / lock wait (ms) | Estimated USD | Reservation | Pytest |
| --- | --- | --- | ---: | ---: | --- | ---: | --- | --- |
| Financial Analysis | 400 / 1 | `json_validate_failed` / `provider_structured_generation_failure` | 400 | 976.47 | 0 / 0 | 0.00018378 | `FAILED` | 1 failed in 3.56 s |
| Credit Risk | 400 / 1 | `json_validate_failed` / `provider_structured_generation_failure` | 600 | 814.10 | 0 / 0 | 0.00029182 | `FAILED` | 1 failed in 3.05 s |

Neither run involved quota pacing, fallback or retry. The isolated diagnostics establish the provider’s reported generation-validation category for these two attempts. The exact JSON constraints violated remain unknown. The original six-specialist run lacked those provider details and remains a separate failure. The estimated ledger amounts remain separate from actual provider billing.

## Original supervised Groq workflow — FAIL

The user ran the synthetic income conflict with `openai/gpt-oss-20b` at low reasoning effort. Six physical requests produced four HTTP 200 responses and two HTTP 400 responses. Four reservations settled and two failed. There were zero open reservations. The parallel specialist checkpoint was present and the workflow reached mandatory human review. Pytest reported **1 failed in 126.25 seconds**, including intentional quota pacing.

| Specialist | HTTP / finish | Completion cap | Input | Completion | Reasoning subset | Total | Reported latency (ms) | Explicit quota wait (ms) | Estimated USD | Ledger |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Extraction Evaluation | 200 / `stop` | 450 | 596 | 203 | 60 | 799 | 435.24 | 0 | 0.00017440 | `SETTLED` |
| Verification | 200 / `stop` | 650 | 663 | 231 | 61 | 894 | 62943.94 | 60575.54 | 0.00019587 | `SETTLED` |
| Fraud Investigation | 200 / `stop` | 450 | 627 | 401 | 38 | 1028 | 872.45 | 0 | 0.00025095 | `SETTLED` |
| Financial Analysis | 400 / unavailable | 400 | — | — | — | — | 61696.26 | 419.16 | 0.00018378 | `FAILED` |
| Credit Risk | 400 / unavailable | 600 | — | — | — | — | 59465.17 | 58596.75 | 0.00029182 | `FAILED` |
| Underwriting Decision | 200 / `stop` | 450 | 629 | 333 | 8 | 962 | 793.40 | 0 | 0.00022681 | `SETTLED` |
| **Total** | **4 passed, 2 failed** | **3,000** | **2515 known** | **1168 known** | **167 known** | **3683 known** | — | — | **0.00132363** | **4 settled, 2 failed** |

Verification resolved two of two evidence citations, Fraud Investigation seven of seven and Underwriting Decision twelve of twelve. Financial Analysis and Credit Risk were degraded with `INVALID_REQUEST`. Their returned model, finish reason, usage and structured-validation diagnostic were unavailable. The recorded truncation flags were false and the results supplied no affirmative evidence of truncation.

| Failed specialist | Locally estimated input tokens | Schema bytes | Serialized request bytes | Estimated local quota charge |
| --- | ---: | ---: | ---: | ---: |
| Financial Analysis | 234 | 907 | 2212 | 2868 |
| Credit Risk | 446 | 578 | 2762 | 3618 |

The four successful responses contributed USD 0.00084803 estimated from reported input and completion. The two conservative reservations contributed USD 0.00047560. The USD 0.00132363 ledger total includes both components. Reasoning tokens are included in reported completion tokens. Actual provider billing remains unverified.

## Request and schema investigation

Each specialist builds a compact untrusted evidence packet with a separate system message and its canonical Pydantic DTO. The ProviderManager checks request bounds and Groq schema compatibility, then reserves an application-level budget slot. The adapter creates the strict provider schema, sends it through OpenAI SDK Chat Completions, and the workflow transport guard verifies the actual serialized request against the expected route, model, body and reservation. On HTTP 200, Groq usage and finish metadata are normalized and canonical Pydantic validation runs locally. The two failed requests reached the SDK’s HTTP error handling, where the previous adapter reduced the rejection to a fixed `INVALID_REQUEST` without safe structured details or usage from the response envelope. Existing ledger rules finalized both with the reservation estimate. [Groq adapter](../../../app/llm/groq_provider.py) · [ProviderManager](../../../app/llm/provider_manager.py) · [Structured response validation](../../../app/llm/base.py)

Offline inspection captured all six serialized requests through mocked HTTP transport. An independent JSON Schema Draft 2020-12 validator checked each transmitted schema and validated its corresponding synthetic response. Each schema name matched its DTO identifier. Every object declared all its properties required and disallowed additional properties. The depth below counts nested schema nodes from the root, including definition nodes and union branches.

| Specialist | Schema bytes / depth | Schema comparison |
| --- | --- | --- |
| Extraction Evaluation | 970 / 3 | Two required wire properties, an array item using local `$defs`, and string and array length constraints. |
| Verification | 1047 / 3 | Two required wire properties, an array item using local `$defs`, string and array length constraints, and a nullable nested `anyOf`. |
| Fraud Investigation | 1027 / 3 | Two required wire properties, an array item using local `$defs`, and string and array length constraints. |
| Financial Analysis | 907 / 3 | Required `overall_commentary` and `observations`. Up to eight nested observations via a local reference. Observation strings have bounds and each object includes its evidence ID list. |
| Credit Risk | 578 / 2 | Four required wire properties. The explanation is bounded, recommendations are limited to four, and `uncertainty_summary` uses string-or-null `anyOf`. The evidence ID list is a typed array. |
| Underwriting Decision | 557 / 2 | Four required wire properties with string and array length constraints and no local reference or union. |

None of the six wire schemas sent default annotations, numeric range keywords or unrestricted object properties. Financial Analysis uses the same nested and local-reference pattern as three successful specialists. Credit Risk uses the same nullable union shape as Verification. All six shared the model, separated message roles, low reasoning, strict mode, suppressed reasoning text and non-streaming SDK options. Their completion caps differed as intended. The prompts asked for advisory interpretation without conflicting with the typed properties or requesting values forbidden by the schema.

Groq documents strict JSON Schema support for GPT-OSS 20B and requires closed objects and fully required properties. Its examples cover arrays, `anyOf`, nullable values and local references. The published subset descriptions do not establish acceptance of every combination of length constraints. OpenAI compatibility documentation lists unsupported features such as log probabilities and message names. The inspected requests did not use them. The Chat Completions API documents `max_completion_tokens` and the reasoning guide documents low reasoning and `include_reasoning=false` for GPT-OSS. [Structured outputs](https://console.groq.com/docs/structured-outputs) · [OpenAI compatibility](https://console.groq.com/docs/openai) · [API reference](https://console.groq.com/docs/api-reference) · [Reasoning](https://console.groq.com/docs/reasoning)

**Confirmed defect:** The old error bridge discarded the distinctions and usable metadata available on the SDK exception. **Unconfirmed hypotheses:** Groq may have rejected a schema or parameter, rejected its own structured generation, or encountered another provider-side condition. HTTP 400 alone cannot identify which. A generic standards validator confirms the emitted schema and synthetic response shape. Live Groq behavior remains a separate question. The normalizer, canonical DTOs, specialist prompts, Gemini adapter, model, reasoning effort and completion caps were preserved. [Groq migration design](phase3d_d1_groq_migration_report.md)

## Safe HTTP diagnostics and accounting

The Groq adapter now emits an allowlisted error diagnostic with HTTP status, known error type and code, request parameter category, validation stage and presence of a failed-generation indicator. It differentiates recognized request parameter, reasoning, schema and provider generation validation errors. Known schema field paths are emitted only when an explicit structured path can be resolved entirely against declared local properties. Array indices become `[]`. Unknown codes, parameter names, paths and free-form messages are omitted. Unknown errors remain categorized as unknown. Groq documents the error object’s `type` and `message`; the optional code, path and generation-marker fields are consumed defensively only when present. [Groq HTTP errors](https://console.groq.com/docs/errors) · [Diagnostic normalization](../../../app/llm/groq_errors.py)

The adapter extracts only typed nonnegative usage fields and an exact allowlisted returned model from the error envelope, when available. The requested model is already in the normalized response. A missing count or breakdown remains unavailable. Raw error strings, private reasoning, failed-generation contents, response-controlled field names, document text and credentials are excluded from telemetry, SQLite and terminal diagnostics. The safe exception is raised outside the SDK exception handler so ordinary traceback formatting cannot expose the raw exception chain.

HTTP 400 remains non-retryable and never triggers fallback or provider switching. A physical attempt retains its slot and a `FAILED` ledger row. Complete reported input and completion counts price the attempt without adding the reasoning subset again. Partial valid counts are retained, and incomplete pricing metadata preserves the conservative reservation estimate. Mocked tests exercised both paths and rejected unusable token counts. [Usage and budget settlement](../../../app/llm/provider_manager.py)

## Pacing and latency

The historical adapter or manager measurement spans the SDK call, including the transport hook. The hook acquires the shared dispatch lock before its per-request quota timer begins. A parallel specialist can wait for another specialist holding the lock during pacing. Financial Analysis recorded 61,696.26 ms overall and 419.16 ms inside its own explicit quota wait. Its lock wait and transport time were not measured in that run, so the difference cannot establish either duration.

Groq harness diagnostics now record the total specialist elapsed time, dispatch lock wait, explicit quota pacing and transport call-to-response-headers time separately. The transport measure includes network and upstream handling up to the response headers. The existing latency field remains available for comparison. The harness retains its rolling organization quota guard and LangGraph retains its parallel scheduling. [Workflow harness](../../../tests/test_phase3dc1_gemini_workflow.py) · [Quota and pacing design](phase3d_d3_groq_workflow_readiness_report.md)

## Isolated readiness and verification

Each isolated test builds and verifies the same synthetic discrepancy dossier, runs a deterministic baseline through human review and captures the target agent’s actual input contract at its graph boundary. It reruns only the production target specialist with the Groq adapter. The guard accepts one eligible HTTPS request for that specialist and case only, with strict output, the original completion cap, an open persistent reservation, no SDK, manager or workflow retries, no fallback and no provider switching. Separate opt-in pairs select the specialists, and the harness rejects simultaneous authorizations and parallel workers.

| Diagnostic | Physical requests | Completion cap | Local reservation at 4,000 estimated input tokens | Estimated diagnostic case cap | Previous local quota charge |
| --- | ---: | ---: | ---: | ---: | ---: |
| Financial Analysis | 1 | 400 | USD 0.000824 | USD 0.002 | 2868 units |
| Credit Risk | 1 | 600 | USD 0.000896 | USD 0.002 | 3618 units |

The operator should check organization headroom for the intended one request before each invocation, including other organization traffic and account-specific limits. The previous local quota charges are planning estimates, and each isolated synthetic replay has fresh evidence IDs. Provider limits and charges can differ from the local estimates. No authenticated quota probes were made. A successful diagnostic validates only its exercised specialist and does not replace six-specialist workflow revalidation. [Groq rate limits](https://console.groq.com/docs/rate-limits)

The healthy six-specialist mocked run still validated all Groq responses. A separate mocked run reproduced four settled calls and two failed HTTP 400 calls, with zero open reservations and failed workflow acceptance. The isolated tests proved both strict success and HTTP 400 rejection with one physical request per specialist. Gemini mocked workflows passed. In the workflow comparisons, extracted values, verification discrepancies and human verification status, fraud severity, EMI, declared and stressed DTI, Random Forest inputs, score and category, and deterministic eligibility matched the LLM-disabled baseline. The unresolved income discrepancy remained visible at mandatory human review. `proof_of_fraud_claimed == False` and `final_loan_execution_authorized == False` remained in force.

## Files changed

- [Groq adapter](../../../app/llm/groq_provider.py) and [Groq error normalization](../../../app/llm/groq_errors.py) preserve safe HTTP diagnostics and valid usage while keeping raw SDK exceptions out of tracebacks.
- [ProviderManager](../../../app/llm/provider_manager.py), [exceptions](../../../app/llm/exceptions.py), [response contracts](../../../app/llm/schemas.py), [telemetry](../../../app/llm/telemetry.py) and [schema-path helper](../../../app/llm/base.py) carry allowlisted metadata and reuse existing settlement rules.
- [Workflow harness](../../../tests/test_phase3dc1_gemini_workflow.py), [provider regressions](../../../tests/test_phase3dd1_groq.py) and the [environment example](../../../.env.example) add two independently gated diagnostics, pacing timing, failure and privacy regressions. The actual `.env` was preserved.

## Offline checks and artifact integrity

On Python 3.14.6, the full offline suite finished with **623 passed and 8 optional live tests skipped** in 70.13 seconds. The focused provider, credential, structured-output, budget, workflow, API and Streamlit suite finished with **211 passed and 8 optional live tests skipped** in 21.35 seconds.

Ruff, Black across 188 Python files, dependency validation and Git whitespace checks passed. A fresh disposable database reached Alembic head `0006_phase3c_conflict_reconciliation` and passed SQLite integrity and foreign-key checks. Tests used copied sources, synthetic documents and credentials, disposable checkpoints and application databases, disabled live opt-ins and a verified guard blocking internet sockets and DNS resolution. Zero external LLM requests were made.

The workspace started on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 112 standard Git status entries. Pre-existing work and paths were preserved. All nine SHA-256 checks matched for `.env`, original databases and SQLite sidecars, model and metadata, and both presentations.

## Historical diagnostic commands

These were the separately gated commands prepared by this remediation phase. The user ran them subsequently and reported the failures recorded above. They are retained for the historical record.

**Financial Analysis only**

```sh
GROQ_API_KEY="${GROQ_API_KEY:?Load the Groq credential locally}" \
  GEMINI_API_KEY= GEMINI_API_KEY_2= GEMINI_API_KEY_3= \
  GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=0 RUN_LIVE_GEMINI_EXTRACTION_TEST=0 \
  RUN_LIVE_GEMINI_DISCREPANCY_TEST=0 RUN_LIVE_GROQ_SMOKE_TEST=0 RUN_LIVE_GROQ_WORKFLOW_TEST=0 \
  RUN_LIVE_GROQ_FINANCIAL_ANALYSIS_DIAGNOSTIC=1 GROQ_FINANCIAL_ANALYSIS_DIAGNOSTIC_AUTHORIZED=1 \
  RUN_LIVE_GROQ_CREDIT_RISK_DIAGNOSTIC=0 GROQ_CREDIT_RISK_DIAGNOSTIC_AUTHORIZED=0 PYTEST_ADDOPTS= \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_phase3dc1_gemini_workflow.py::test_live_groq_specialist_diagnostic[financial_analysis]'
```

**Credit Risk only**

```sh
GROQ_API_KEY="${GROQ_API_KEY:?Load the Groq credential locally}" \
  GEMINI_API_KEY= GEMINI_API_KEY_2= GEMINI_API_KEY_3= \
  GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=0 RUN_LIVE_GEMINI_EXTRACTION_TEST=0 \
  RUN_LIVE_GEMINI_DISCREPANCY_TEST=0 RUN_LIVE_GROQ_SMOKE_TEST=0 RUN_LIVE_GROQ_WORKFLOW_TEST=0 \
  RUN_LIVE_GROQ_FINANCIAL_ANALYSIS_DIAGNOSTIC=0 GROQ_FINANCIAL_ANALYSIS_DIAGNOSTIC_AUTHORIZED=0 \
  RUN_LIVE_GROQ_CREDIT_RISK_DIAGNOSTIC=1 GROQ_CREDIT_RISK_DIAGNOSTIC_AUTHORIZED=1 PYTEST_ADDOPTS= \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_phase3dc1_gemini_workflow.py::test_live_groq_specialist_diagnostic[credit_risk]'
```

The root cause of the earlier HTTP 400 responses remains unconfirmed. A rejection without structured diagnostics may still remain unknown. Fresh isolated responses cannot recover the original error bodies or establish production reliability. Durable upload crash recovery remains Phase 3E work. [Upload integrity report](phase3d_a1_upload_integrity_report.md)
