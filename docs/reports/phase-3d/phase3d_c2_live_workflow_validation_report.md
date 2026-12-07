# Phase 3D-C2 — Live Gemini workflow validation

**Finalized 7 December 2026, Asia/Kolkata**

**Phase 3D-C2 passed on complete-case revalidation.** The initial live workflow failed when Extraction Evaluation returned an HTTP 200 response that failed local structured-output validation. The user subsequently ran a successful isolated Extraction Evaluation diagnostic and a successful complete-case workflow. These are three separate runs. Verification and Fraud Investigation completed their deterministic tasks in the successful complete-case workflow, and their LLM gates stayed closed as expected. Their live Gemini validation remains pending.

The live results below come from the user's supervised runs. Phase 3D-C3-A made no external requests.

## Initial live workflow — FAIL

The workflow made four physical requests and received four HTTP 200 responses. Three responses passed local structured validation. The Extraction Evaluation response failed, degraded safely and retained a `FAILED` reservation with a USD 0.00073175 worst-case estimate. Its audit state was `requires_review` and the workflow still reached mandatory human review. Total estimated ledger cost was USD 0.00257525. Pytest reported **1 failed in 9.87 seconds**. The exact cause remains unknown because the original raw response and finish reason were unavailable. The original failure and the offline diagnostic and usage-accounting changes remain documented. [Phase 3D-C2 remediation report](phase3d_c2_structured_output_remediation_report.md)

## Isolated Extraction Evaluation diagnostic — PASS

| Measurement | Reported result |
| --- | --- |
| Provider and model | Gemini, requested and returned `gemini-3.1-flash-lite` |
| Physical requests and HTTP status | 1 request, HTTP 200 |
| Structured validation | Valid, no degraded result or fallback |
| Finish and truncation | `STOP`, truncation false |
| Tokens | 338 input, 141 output, 479 total |
| Latency | 1732.13 ms |
| Ledger | `SETTLED`, USD 0.000296 estimated |
| Pytest | **1 passed in 4.19 seconds** |

## Complete supervised synthetic workflow — PASS

All four requests returned HTTP 200 and `STOP`, with valid structured output, settled reservations, no truncated output, no degraded specialist and no fallback. The central orchestrator remained deterministic, and its checkpoint confirmed parallel specialist scheduling and the mandatory human-review interrupt.

| Specialist | Input | Output | Total | Latency | Estimated USD | Evidence and ledger |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Extraction Evaluation | 330 | 136 | 466 | 1645.86 ms | 0.0002865 | `requires_review`. One advisory provenance reference, zero explicit cited IDs and zero unknown citations. `SETTLED`. |
| Financial Analysis | 304 | 300 | 604 | 1948.89 ms | 0.000526 | Four of four citations resolved. `SETTLED`. |
| Credit Risk | 490 | 371 | 861 | 15546.31 ms | 0.000679 | Twelve of twelve citations resolved. `SETTLED`. |
| Underwriting Decision | 394 | 357 | 751 | 2111.95 ms | 0.000634 | Twelve of twelve citations resolved. `SETTLED`. |
| **Total** | **1518** | **1164** | **2682** | — | **0.0021255** | **Four settled reservations** |

The workflow used four of six authorized requests. Estimated cost stayed below the USD 0.02 cap. Actual provider billing was not verified. Pytest reported **1 passed in 23.64 seconds**. The Verification and Fraud Investigation live gates are addressed by the separate discrepancy harness. [Discrepancy readiness report](phase3d_c3_discrepancy_readiness_report.md)
