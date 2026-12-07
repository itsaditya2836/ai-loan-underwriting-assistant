# Phase 3D-B — Controlled live LLM provider smoke testing

**Finalized on 6 December 2026, Asia/Kolkata**

## Executive summary

**Phase 3D-B is complete for the authorized Gemini-only scope.** The user manually ran the standalone Gemini smoke test from the VS Code terminal using the locally configured primary key. The supplied terminal output confirms one successful live request with structured-output validation and a settled budget reservation. The test used a fixed synthetic prompt and transmitted no applicant information.

- **Gemini standalone live smoke test** — PASS.
- **Grok standalone live smoke test** — NOT TESTED — Credentials unavailable. Grok remains disabled.
- **Phase 3D-C** — GO for explicitly authorized, supervised, synthetic-only Gemini workflow testing in an isolated disposable environment. Phase 3D-C has not started.
- **Real applicant data and unattended workflow execution** — NO-GO.

The user reports three locally configured Gemini environment variables, `GEMINI_API_KEY`, `GEMINI_API_KEY_2`, and `GEMINI_API_KEY_3`. The successful test used only `GEMINI_API_KEY`. The backup keys have not been live-tested, and the application does not implement automatic backup-key selection. No credential values were inspected or recorded while finalizing this report.

## Standalone test preflight

The prepared test selects one approved model and sends a fixed synthetic prompt for a JSON object with status `READY`, confidence band `low` and flags count `0`. No application workflow, applicant data, documents or provider health probe is involved. The test reads credentials from the process environment, ignores `.env`, and uses a temporary SQLite budget ledger under a synthetic application ID. Both adapters remain disabled in the application settings.

| Control | Verified configuration |
| --- | --- |
| Selected model | Gemini `gemini-3.1-flash-lite` or Grok `grok-4.20-0309-non-reasoning` |
| Request budget | One physical transport request per selected test. The smoke-only guard allows one HTTPS generation POST to the selected provider's approved endpoint and blocks additional calls or redirects. |
| Retry and fallback | ProviderManager retries 0, Gemini SDK attempts 1, OpenAI SDK retries 0, fallback disabled |
| Request timeout and token caps | 20 seconds, 256 estimated input tokens, 64 requested output tokens |
| Cost cap | USD 0.001 estimated per test. The ledger and displayed cost are estimates. |
| Structured output | Local Pydantic parsing plus an exact expected payload comparison |
| Success criteria | One successful HTTP response, matching requested provider/model attribution, valid payload, and one matching settled SQLite reservation within the limits |
| Safe diagnostics | HTTP status, counted requests, provider-returned model and thinking tokens when available, latency, normalized token usage, estimated cost, and ledger state. Errors report a category without raw provider error bodies. |

The preflight changes were confined to [tests/test_llm_providers.py](../../../tests/test_llm_providers.py). Both smoke-test variants validated the synthetic payload, counted one mocked request, and verified their disposable SQLite reservation and settlement against mocked SDK responses. The manually executed Gemini test below provides the live evidence.

## Live results

| Field | Gemini result |
| --- | --- |
| Provider | Gemini |
| Requested model | `gemini-3.1-flash-lite` |
| Returned model | `gemini-3.1-flash-lite` |
| HTTP status | 200 |
| Authentication | PASS |
| Connectivity | PASS |
| Physical provider requests | 1 |
| Structured JSON validation | PASS |
| Pydantic validation | PASS |
| Latency | 3603.32 milliseconds |
| Input tokens | 23 |
| Output tokens | 22 |
| Thinking tokens | Not reported |
| Total tokens | 45 |
| Estimated API cost | USD 0.00003875 |
| Cost basis | Provider-reported tokens (`PROVIDER_REPORTED_TOKENS`) |
| Ledger status | `SETTLED` |
| Ledger settled estimated cost | USD 0.00003875 |
| Pytest result | 1 passed in 4.51 seconds |

The API cost and ledger settlement are estimates calculated from provider-reported token counts. The actual provider charge was not verified. Grok made zero live requests and has no live measurements or ledger entries.

## Phase 3E crash-recovery limitation

The Phase 3D-A.1 upload fix still has a window between filesystem publication and SQLite commit. A process interruption in that window can leave a PDF on disk without its committed manifest row. A process interruption after commit can leave temporary staging links or prevent the client from receiving the receipt. Resolve an uncertain upload before processing that disposable test dossier. Durable upload intent and automatic reconciliation remain Phase 3E work. [Upload integrity report](phase3d_a1_upload_integrity_report.md)

## Offline verification and repository protection

The earlier full offline suite completed with **498 passed and 2 live tests skipped** in 65.32 seconds. The earlier provider and budget regression run completed with **42 passed and 2 live tests skipped**. Two additional smoke-harness checks passed with mocked SDK transports and outbound internet sockets blocked. Ruff, Black across 181 Python files, `pip check`, and `git diff --check` passed during preflight. The manual Gemini live result of **1 passed in 4.51 seconds** was a separate run.

The preflight started on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 98 standard Git status entries. It retained the existing modified and untracked paths. The report brought the standard status count to 99. Preflight SHA-256 checks matched for `.env`, both original project databases, the Stage 7 WAL and SHM sidecars, `Phase 1.pptx`, and the trained risk model and its metadata. The offline suite used copied fixtures, isolated SQLite state, blank external credentials and an outbound socket guard, with live-test opt-in off. This finalization changed only the report and made no additional live requests.
