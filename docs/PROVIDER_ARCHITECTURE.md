# Provider architecture and validation history

## Routing and credential boundary

The configured default provider is Gemini. Both enable flags default to false. Standard demonstration requests use deterministic processing and send no external provider calls. ProviderManager and the model registry allow `gemini-3.1-flash-lite` through Gemini and `openai/gpt-oss-20b` through Groq. The registry is a source-controlled allowlist and cost catalog. Its entries do not establish account availability. **Grok** (xAI) is retired and its historical attribution is retained. **Groq** remains an active integration. [Settings](../config/settings.py) · [Registry](../app/llm/model_registry.py) · [Provider manager](../app/llm/provider_manager.py)

| Profile | Effective assignment |
| --- | --- |
| Legacy default with profile unset | Resolves the configured default for the six specialists. Legacy fallback has a separate explicit setting and route eligibility checks. It is off by default. |
| `gemini_only` | All six specialist routes target Gemini. |
| `groq_only` | All six target Groq. Experimental. |
| `mixed` | Financial Analysis and Credit Risk target Gemini. Extraction Evaluation, Verification, Fraud Investigation and Underwriting Decision target Groq. Experimental. |

The Orchestrator calculates and stores the route plan at initialization and never calls a provider itself. Explicit profiles disable cross-provider fallback. A checkpoint keeps the per-specialist provider/model mapping and Gemini slot. On a pinned-route mismatch, missing credential or disabled provider, advice degrades rather than silently switching routes or keys. Gemini slot 1 maps to `GEMINI_API_KEY`, slot 2 to `GEMINI_API_KEY_2` and slot 3 to `GEMINI_API_KEY_3`. Groq uses `GROQ_API_KEY`. The slot is explicit, with no automatic credential switching. Configuration status is checked without initiating an external connectivity probe through `GET /api/v1/integrations/status`.

### Diagram 6 · Provider routing

```mermaid
flowchart LR
    Config[Operator settings and credential slot] --> Plan[ProviderManager creates a route plan]
    Plan --> CP[(Case state and checkpoint)]
    CP --> Spec[Invoking hybrid specialist]
    Spec -->|Typed, bounded advisory request| Manager[ProviderManager]
    Manager -->|Validate route, bounds and persisted case| Reserve[(Application budget ledger)]
    Reserve -->|Capacity granted| Dispatch{Pinned provider}
    Dispatch -->|Gemini| G[Gemini adapter]
    Dispatch -->|Groq| Q[Groq adapter]
    G --> Validate[Canonical Pydantic output validation]
    Q --> Validate
    Validate --> Manager
    Manager -->|Settle or record failure| Reserve
    Manager -->|Validated advice or unavailable state| Spec
```

## Request validation and accounting

The specialists separate instructions and compact untrusted evidence. Adapters request structured output and validate against canonical Pydantic types. Specialists restrict references to known evidence IDs. A valid schema and reference ID confirm shape and reference resolution. They do not prove that generated prose follows from the evidence. Advisories can explain or raise questions. They leave authoritative verification status, anomaly severity, financial calculations, model predictions and eligibility unchanged. [Structured calls](../app/agents/base.py) · [Adapter validation](../app/llm/base.py) · [Groq schema](../app/llm/groq_schema.py)

Pinned case calls require a matching persisted case and resource ledger. The SQLite transaction reserves a call slot and a worst-case USD estimate before physical dispatch. Per-attempt idempotency keys guard duplicate reservations. Application-level limits span provider and credential changes. A validated response settles using the reported input and output counts when pricing inputs are complete. Missing usage falls back to an estimate. Rejected responses can retain a failed reservation and estimated charge. Provable preflight failures may release capacity. Reasoning tokens already included in completion totals are counted once. Application ledger charges are estimates and provider billing remains separate.

The demo launcher allows six application calls, an estimated USD 0.02 cap and zero retries in optional supervised Gemini mode. Regular configurable retries are bounded to eligible failures. HTTP 400 structured-generation failures are non-retryable, and rate limits do not trigger provider switching. Crash-abandoned rows may continue to hold conservative capacity. The generic diagnostic path can run outside a persisted applicant scope. Supervised harness pacing is separate from the production application ledger and cannot establish provider organization-wide quotas. [Ledger](../app/database/workflow_store.py) · [Reservation and settlement](../app/llm/provider_manager.py) · [Demo launcher](../scripts/synthetic_demo.py)

## Historical supervised synthetic results

| Validation | Observed outcome |
| --- | --- |
| Gemini standalone | PASS. The authorized request returned HTTP 200, validated structured output and settled the ledger. [Smoke report](reports/phase-3d/phase3d_b_live_provider_smoke_report.md) |
| Gemini complete case | PASS after earlier structured-response remediation. [Complete-case evidence](reports/phase-3d/phase3d_c3_live_discrepancy_validation_report.md) |
| Gemini six-specialist discrepancy workflow | First attempt failed with four valid responses and two truncated responses in Verification and Credit Risk. After output-budget remediation all six validated, with 4,221 reported tokens and USD 0.00335275 estimated. Human review remained mandatory. [Before and after](reports/phase-3d/phase3d_c3_live_discrepancy_validation_report.md) |
| Groq standalone | PASS on the authorized smoke request. [Smoke report](reports/phase-3d/phase3d_d2_groq_live_smoke_report.md) |
| Groq-only six-specialist workflow and follow-up | FAIL. Four responses validated and two HTTP 400s occurred. The Financial Analysis and Credit Risk isolated diagnostics also failed with `json_validate_failed`. [Groq workflow and diagnostics](reports/phase-3d/phase3d_d3_groq_request_remediation_report.md) |
| Mixed six-specialist workflow | FAIL. Six requests, two Gemini and four Groq. Gemini Financial Analysis and Credit Risk and Groq Verification validated. Groq Extraction Evaluation, Fraud Investigation and Underwriting Decision returned HTTP 400 with `json_validate_failed`. Three settled, three failed and none remained open. The ledger estimate was USD 0.00198097. [Mixed live report](reports/phase-3d/phase3d_d4_mixed_provider_live_validation_report.md) |

The exact Groq constraints violated remain unresolved. The mixed run’s 61,974.71 ms Financial Analysis reading was adapter-side elapsed time. An offline probe showed the shared harness lock could make Gemini wait during Groq pacing. The live contribution of that wait, network and generation remains unknown. These supervised samples are historical validation outcomes, with insufficient evidence for controlled comparisons of accuracy, reliability or latency. Prefer Gemini-only for a separately authorized synthetic demo. No external request was made during Phase 4B. [Latency investigation](reports/phase-3d/phase3d_d4_mixed_provider_live_validation_report.md#financial-analysis-latency) · [Optional operator steps](demo/FINAL_DEMO_RUNBOOK.md#optional-supervised-gemini-demonstration)
