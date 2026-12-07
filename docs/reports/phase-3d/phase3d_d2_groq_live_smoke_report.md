# Phase 3D-D2 — Live Groq standalone smoke validation

**Recorded 7 December 2026, Asia/Kolkata**

**PASS for the standalone synthetic contract.** The user manually executed the authorized Groq smoke test with the existing strict JSON Schema, low reasoning effort and a disposable persistent ledger. The supervisor observed one physical request. Phase 3D-D3-A made no external LLM requests.

| Measurement | User-reported result |
| --- | --- |
| Provider | Groq |
| Requested model | `openai/gpt-oss-20b` |
| Returned model | `openai/gpt-oss-20b` |
| Reasoning effort | Low |
| HTTP status and physical requests | 200, one request |
| Provider latency | 468.54 ms |
| Input tokens | 174 |
| Output tokens | 37 |
| Reasoning tokens | 8, included in the 37 output tokens |
| Total tokens | 211 |
| Estimated API cost | USD 0.0000429 |
| Cost basis | `PROVIDER_REPORTED_TOKENS` |
| Ledger status | `SETTLED` |
| Ledger settled estimated cost | USD 0.0000429 |
| Structured JSON | PASS |
| Pydantic validation | PASS |
| Ledger settlement | PASS |
| Pytest | **1 passed in 1.38 seconds** |

The repository rates are USD 0.17 per million input tokens and USD 0.36 per million output tokens. The input estimate is USD 0.00002958 and the completion estimate is USD 0.00001332, totaling **USD 0.00004290**. The calculation counts the 37 completion tokens once, including the eight reasoning tokens. Actual provider billing remains unverified. [Model registry](../../../app/llm/model_registry.py) · [Groq model catalog](https://console.groq.com/docs/models)

This result establishes the requested and returned model, structured validation and settlement for the small standalone synthetic contract. Six-specialist Groq workflow behavior and account-level quota headroom remain unverified. [Groq workflow readiness](phase3d_d3_groq_workflow_readiness_report.md)
