# Phase 3D-D4 — Mixed-provider live validation

**Recorded 7 December 2026, Asia/Kolkata. Final verdict: FAILED.** The user executed the supervised synthetic mixed-provider test. Three of six specialist responses validated. The workflow reached mandatory human review, and the six-specialist acceptance test failed. Phase 3E-A reviewed the reported results and reproduced the latency measurement issue offline. It made zero external provider requests.

## Recorded live run

| Specialist | Provider | HTTP | Structured result | Reservation | Estimated USD |
| --- | --- | ---: | --- | --- | ---: |
| Extraction Evaluation | Groq | 400 | `json_validate_failed` | FAILED | 0.00020059 |
| Verification | Groq | 200 | Valid | SETTLED | 0.00026012 |
| Fraud Investigation | Groq | 400 | `json_validate_failed` | FAILED | 0.00020807 |
| Financial Analysis | Gemini | 200 | Valid | SETTLED | 0.00041350 |
| Credit Risk | Gemini | 200 | Valid | SETTLED | 0.00067175 |
| Underwriting Decision | Groq | 400 | `json_validate_failed` | FAILED | 0.00022694 |
| **Total** | **2 Gemini, 4 Groq** | **3 × 200, 3 × 400** | **3 valid** | **3 settled, 3 failed, 0 open** | **0.00198097** |

The six physical requests produced 1,525 known input tokens, 989 known output tokens and 2,514 known total tokens. The reported Groq reasoning subset of 120 is included in its completion counts. These counts cover reported usage. The ledger total is a local USD estimate that accounts for both settled and failed attempts under application accounting rules. Actual provider billing remains unverified.

The workflow resolved **30 of 30 explicit citations**, saved the parallel specialist checkpoint and reached its mandatory human-review interrupt. The user’s pytest result was **1 failed in 69.36 seconds**. All three Groq failures were categorized as `provider_structured_generation_failure` with `failed_generation_present=true`. The retained diagnostics do not identify the exact violated constraints. Schema, prompt, token cap and model changes would require additional evidence. [Historical mixed-provider readiness](phase3d_d4_mixed_provider_readiness_report.md) · [Safe error normalization](../../../app/llm/groq_errors.py)

## Provider validation history

| Validation | Result | Evidence |
| --- | --- | --- |
| Gemini standalone | PASS | The user recorded HTTP 200, structured Pydantic validation and a settled reservation. [Standalone report](phase3d_b_live_provider_smoke_report.md) |
| Gemini complete case and six-specialist discrepancy revalidation | PASS | Earlier six-specialist execution surfaced output failures and led to a guarded budget change. The later Gemini runs documented successful complete-case and discrepancy validation through the required human-review interrupt. [Extraction investigation](phase3d_c2_structured_output_remediation_report.md) · [Output budget investigation](phase3d_c3_output_budget_remediation_report.md) · [Final Gemini validation](phase3d_c3_live_discrepancy_validation_report.md) |
| Groq standalone | PASS | One supervised application-adapter smoke request validated and settled. [Groq smoke report](phase3d_d2_groq_live_smoke_report.md) |
| Groq-only specialist workflow | FAIL | Extraction Evaluation, Verification, Fraud Investigation and Underwriting Decision passed. Financial Analysis and Credit Risk returned HTTP 400. Four settled, two failed and zero remained open. Pytest reported 1 failed in 126.25 seconds. [Groq workflow and diagnostics](phase3d_d3_groq_request_remediation_report.md) |
| Isolated Groq specialist diagnostics | FAIL | Financial Analysis and Credit Risk each returned HTTP 400 with `json_validate_failed` and `provider_structured_generation_failure`. Each made one physical request. [Groq workflow and diagnostics](phase3d_d3_groq_request_remediation_report.md) |
| Mixed-provider specialist workflow | FAIL | Both Gemini roles and Groq Verification passed. The other three Groq roles returned HTTP 400. Verification was the only Groq role that passed in both six-specialist runs. |

## Financial Analysis latency

The mixed run reported **61,974.71 ms** for successful Gemini Financial Analysis. In the harness, Gemini and Groq use a shared request lock. The Groq path can hold it during quota sleep and SQLite ledger verification. That wrapper records detailed timings only for Groq. The adapter’s successful `latency_ms` measures around the provider method and includes everything the SDK call waits for inside the wrapped transport. The manager’s reservation and settlement sit outside that adapter timer, and the graph times the wider specialist execution separately. [Harness lock and timing](../../../tests/test_phase3dc1_gemini_workflow.py#L744-L824) · [Adapter timer](../../../app/llm/base.py#L169-L186) · [Manager attempt lifecycle](../../../app/llm/provider_manager.py#L649-L697)

Phase 3E-A synchronized synthetic parallel Gemini and Groq branches under the real harness wrapper and used an in-process fake transport with outbound networking blocked. A **275.07 ms** Groq pacing wait coincided with a **281.8 ms** Gemini adapter measurement and **0.084 ms** in the fake Gemini transport. Gemini’s harness timing breakdown was absent. This demonstrates cross-provider waiting inside this measurement. The live evidence cannot establish how much of the 61,974.71 ms came from the shared lock, SQLite rechecks, SDK behavior, network or remote generation. The Groq pacing wrapper is test harness instrumentation. Normal application execution uses the persistent application-level admission ledger, which has a different purpose.

## Demonstration decision

Keep Gemini as the configured default provider and use the explicit `gemini_only` profile for any separately authorized, supervised synthetic LLM demonstration. Keep both providers disabled in application-wide defaults and use deterministic execution for the standard offline demonstration. Retain Groq-only and mixed profiles as experimental capabilities with documented live failures. Further experimental Groq live testing is closed for this audit. Unattended processing and real applicant data remain out of scope. [Phase 3E-A readiness and blockers](../phase-3e/phase3e_a_comprehensive_technical_audit_report.md)
