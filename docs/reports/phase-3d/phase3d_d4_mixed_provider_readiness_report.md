# Phase 3D-D4-A — Mixed-provider workflow readiness

**Prepared 7 December 2026, Asia/Kolkata**

**GO for one separately authorized, supervised, synthetic mixed-profile discrepancy workflow after the operator verifies provider quota headroom.** The mocked run made four Groq and two Gemini requests, validated all six responses, settled all six reservations and paused for mandatory human review. Mixed-profile live validation remains pending. **NO-GO** for treating Groq-only as live validated, for real applicant data or for unattended execution. Phase 3E remains deferred.

## Why specialist routing changed

All six specialists have validated live with Gemini. Groq validated its standalone smoke test and four specialists in the first supervised workflow. Financial Analysis and Credit Risk failed both that workflow and their subsequent isolated Groq diagnostics. Each isolated diagnostic made one HTTP 400 request and reported `json_validate_failed`, categorized as provider-side structured-generation failure. Neither involved quota pacing, fallback or retries. Financial Analysis reached response headers in 976.47 ms and retained USD 0.00018378. Credit Risk reached response headers in 814.10 ms and retained USD 0.00029182. Both reservations remained `FAILED`. The exact violated constraints remain unknown. The user chose intentional specialist assignment instead of further Groq remediation or completion-cap increases. The Groq-only workflow remains failed. [Historical Groq failures](phase3d_d3_groq_request_remediation_report.md) · [Gemini live validation](phase3d_c3_live_discrepancy_validation_report.md)

## Profiles, precedence and approved models

| `LLM_PROVIDER_PROFILE` | Effect on specialist calls |
| --- | --- |
| Unset or blank | Legacy `DEFAULT_LLM_PROVIDER` and approved configured model. The default environment still selects Gemini. |
| `gemini_only` | Every LLM-capable specialist uses Gemini `gemini-3.1-flash-lite`. |
| `groq_only` | Every LLM-capable specialist uses Groq `openai/gpt-oss-20b` at low reasoning effort. **Experimental** because two specialists failed live. |
| `mixed` | Four specialists use Groq at low reasoning effort. Financial Analysis and Credit Risk use Gemini. |

An explicit profile defines specialist routes even if the valid legacy default selects the other provider. Standalone ProviderManager callers still use their explicit overrides or the legacy default. Within a workflow, the recorded profile wins. A direct specialist call outside LangGraph also respects the configured profile and rejects an explicit override that conflicts with it. There is no operator-facing per-specialist override or ordinary-user selection control. Profiles reject unknown values, a retired default, enabled automatic fallback, an incompatible Gemini model, or a Groq reasoning setting other than low where that profile uses Groq.

For mixed runs both providers must be enabled and their credentials and models must pass local checks. Missing or invalid configuration prevents mixed advisory dispatch and allows deterministic processing into review. The check does not authenticate online. Unset profiles retain the existing explicitly configured legacy fallback policy. Explicit profiles disable fallback. HTTP 400 and 429 do not trigger provider switching. The Central Orchestrator stays deterministic. [Settings](../../../config/settings.py) · [Environment example](../../../.env.example) · [ProviderManager](../../../app/llm/provider_manager.py)

Relevant settings are `LLM_PROVIDER_PROFILE`, `DEFAULT_LLM_PROVIDER`, `GEMINI_ENABLED`, `GEMINI_MODEL`, `GEMINI_CREDENTIAL_SLOT`, `GEMINI_API_KEY`, `GEMINI_API_KEY_2`, `GEMINI_API_KEY_3`, `GROQ_ENABLED`, `GROQ_MODEL`, `GROQ_API_KEY`, `GROQ_BASE_URL`, `GROQ_REASONING_EFFORT` and `LLM_FALLBACK_ENABLED`. The approved Groq HTTPS base URL is `https://api.groq.com/openai/v1`. Both provider enable flags are false in application-wide defaults. The supervised harness enables both providers only in its disposable settings and uses Gemini slot 1.

## Mixed assignments and persistent case budget

| Specialist | Provider | Model | Completion cap | Estimated maximum USD |
| --- | --- | --- | ---: | ---: |
| Extraction Evaluation | Groq | `openai/gpt-oss-20b` | 450 | 0.000842 |
| Verification | Groq | `openai/gpt-oss-20b` | 650 | 0.000914 |
| Fraud Investigation | Groq | `openai/gpt-oss-20b` | 450 | 0.000842 |
| Financial Analysis | Gemini | `gemini-3.1-flash-lite` | 400 | 0.001600 |
| Credit Risk | Gemini | `gemini-3.1-flash-lite` | 600 | 0.001900 |
| Underwriting Decision | Groq | `openai/gpt-oss-20b` | 450 | 0.000842 |
| **Total** | **4 Groq, 2 Gemini** | | **3,000** | **0.006940** |

Estimates use up to 4,000 estimated input tokens per specialist. The repository rates per million tokens are USD 0.17 input and USD 0.36 output for Groq and USD 0.25 input and USD 1.50 output for Gemini. The global output ceiling stays at 1,000. The supervised workflow cap stays at six physical requests and USD 0.02 estimated case cost. These are local estimates used to admit calls. Actual provider billing is separate. Groq completion tokens include its reported reasoning subset. Existing provider-specific usage extraction and cost settlement remain intact. [Model registry](../../../app/llm/model_registry.py)

The workflow shares one ProviderManager and one SQLite ledger keyed by application. Each physical attempt has its own persistent reservation. Changing the profile, model, credential slot, manager, workflow run or supplementary processing pass does not create another case budget. Tests exercised budget continuity across explicit profiles and new managers, concurrent Gemini and Groq reservations, and aggregate request and cost blocks. Failed attempts keep their status and accounting. [SQLite workflow store](../../../app/database/workflow_store.py)

## Checkpoint recovery, credentials and audit

LangGraph stores the plan with the checkpoint and case state when initializing a run. The plan contains the profile, provider and model per specialist, selected Gemini slot index and Groq reasoning setting. It contains no credential values. Resuming or running a supplementary pass uses the recorded routes. A new independently initialized run can use a different profile while retaining the case ledger. If the recorded route cannot be used, the workflow preserves deterministic processing and review without switching providers. A recovered mixed checkpoint with an unavailable provider cannot dispatch mixed advisories. Changed Gemini slot or Groq reasoning settings can make a recorded route unavailable. For older checkpoints, the initial Orchestrator provider and model supply the historical route when known. Legacy Grok is rejected for dispatch and stays readable as Grok in history.

The audit reader decodes a versioned extension in the existing execution-audit routing field. It preserves the original routing-decision text and historical rows. Initialization records the plan. Each specialist row records the planned route and, when applicable, actual provider, requested and returned model, structured-output validity, degraded status, token usage, estimated cost and basis, reservation identity and status, and safe error diagnostics. Existing telemetry and the ledger retain individual physical attempts. No database migration was required.

Gemini and Groq use distinct credentials and unchanged production HTTPS adapters. The manager rejects recognizably cross-provider or shared credentials before dispatch. The mocked transport verified that Gemini used its own key header and Groq used its own Bearer credential. Neither request carried the other provider’s header or configured key in its body. The supervised test never tries backup credentials.

## API and Streamlit

The permission-protected integration status endpoint exposes the configured profile, effective specialist routes, models and local readiness. The Streamlit System Health view displays those routes. Existing authorized workflow history shows the actual provider and model used and now returns the structured provider audit details. Active configuration is separate from recorded execution. No health check or UI view automatically dispatches a generation request. Existing permissions remain in force. [Integration status](../../../app/integrations/llm_provider.py) · [Workflow history API](../../../app/api/workflow_schemas.py) · [Streamlit System Health](../../../app/ui/views_portfolio.py)

## Mocked workflow and deterministic safeguards

The harness verified four synthetic PDFs and their upload receipt, manifest and SHA-256 hashes. It reused the income-conflict fixture with INR 85,000 declared monthly income and INR 45,000 from the payslip. It ran a deterministic baseline using a disposable application database, checkpoint database and fresh document directory, with copied risk artifacts. The mixed run used the production LangGraph, profile and provider adapters. All six mocked responses passed strict local validation and settled for USD 0.00046688 estimated from mocked usage. No reservations remained open. It reached the parallel specialist checkpoint and mandatory human-review interrupt.

The transport guard pinned each specialist’s provider endpoint and credential header, checked the actual schema and token limits, required a matching open reservation, and enforced one request per specialist and six total. The Groq quota window charged only Groq dispatches. Gemini dispatches used their independent provider route and were outside that quota window. A simulated Groq HTTP 400 and Gemini HTTP 429 both retained failed reservations. Neither retried or switched providers, and six-specialist acceptance failed as required. The original Gemini and Groq harnesses continued to pass offline.

Compared with the LLM-disabled baseline, the workflow preserved extracted values, verification discrepancies and human verification status, fraud anomaly severity, EMI, declared and stressed DTI, Random Forest inputs, score and category, and deterministic eligibility. The unresolved discrepancy remained visible at review. `proof_of_fraud_claimed == False` and `final_loan_execution_authorized == False` held. The six agent source files, canonical response contracts and production provider adapters matched Phase 3D-D3-R. [Mixed workflow tests](../../../tests/test_phase3dc1_gemini_workflow.py) · [Profile and recovery tests](../../../tests/test_phase3dd4_routing.py)

## Files and verification

| Area | Files and changes |
| --- | --- |
| Configuration and dispatch | [.env.example](../../../.env.example), [settings](../../../config/settings.py), [ProviderManager](../../../app/llm/provider_manager.py), [LLM contracts](../../../app/llm/schemas.py) and [safe error codes](../../../app/llm/exceptions.py) define profiles, readiness, routing and normalized metadata. |
| Workflow and audit | [LangGraph workflow](../../../app/orchestration/langgraph_workflow.py), [state merge](../../../app/orchestration/langgraph_state.py), [agent base](../../../app/agents/base.py), [case state](../../../app/schemas/case_state.py), [agent contracts](../../../app/schemas/agent_contracts.py), [persistence contracts](../../../app/schemas/persistence.py) and [SQLite workflow store](../../../app/database/workflow_store.py) pin routes and preserve audit details. |
| API and UI | [Integration status](../../../app/integrations/llm_provider.py), [workflow API coordinator](../../../app/api/workflow_coordinator.py), [workflow API schemas](../../../app/api/workflow_schemas.py) and [Streamlit controls](../../../app/ui/views_portfolio.py) expose readiness and recorded attribution under existing permissions. |
| Tests and history | [Workflow harness](../../../tests/test_phase3dc1_gemini_workflow.py), [routing regressions](../../../tests/test_phase3dd4_routing.py), [API regressions](../../../tests/test_phase2e_api.py) and [updated Groq failure report](phase3d_d3_groq_request_remediation_report.md). |

On Python 3.14.6, the full offline suite finished with **652 passed and 9 optional live tests skipped** in 70.36 seconds. The focused provider, credential, structured-output, budget, routing, checkpoint, workflow, API and Streamlit suite finished with **240 passed and 9 optional live tests skipped** in 23.04 seconds.

Ruff, Black across 189 Python files, dependency validation and Git whitespace checks passed. Fresh isolated SQLite reached Alembic head `0006_phase3c_conflict_reconciliation` and passed integrity and foreign-key checks. Offline tests used copied sources, synthetic credentials and documents, disposable databases and checkpoints, disabled live opt-ins and a verified guard blocking internet sockets and DNS resolution. Zero external LLM requests were made.

The workspace began on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 113 standard Git status entries. Pre-existing work and paths were preserved. All nine protected SHA-256 checks matched for `.env`, the original SQLite databases and sidecars, trained model and metadata, and both presentations.

## Proposed command for one separately authorized live run

Verify the Groq organization’s quota headroom for the four Groq requests, including other organization traffic, and sufficient Gemini project quota for the two Gemini requests before execution. Groq dispatch retains the previously documented byte-based local quota guard. Account quotas, cache effects and billing remain unverified. Use the existing synthetic fixture with an operator present. The command targets one test, rejects parallel workers and disables retries and fallback within the harness. This command was not run in Phase 3D-D4-A. [Groq quota planning](phase3d_d3_groq_workflow_readiness_report.md)

```sh
GEMINI_API_KEY="${GEMINI_API_KEY:?Load the primary Gemini credential locally}" \
  GROQ_API_KEY="${GROQ_API_KEY:?Load the Groq credential locally}" \
  LLM_PROVIDER_PROFILE=mixed GEMINI_CREDENTIAL_SLOT=1 \
  GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=0 RUN_LIVE_GEMINI_EXTRACTION_TEST=0 \
  RUN_LIVE_GEMINI_DISCREPANCY_TEST=0 RUN_LIVE_GROQ_SMOKE_TEST=0 RUN_LIVE_GROQ_WORKFLOW_TEST=0 \
  RUN_LIVE_GROQ_FINANCIAL_ANALYSIS_DIAGNOSTIC=0 RUN_LIVE_GROQ_CREDIT_RISK_DIAGNOSTIC=0 \
  RUN_LIVE_MIXED_PROVIDER_WORKFLOW_TEST=1 MIXED_PROVIDER_WORKFLOW_AUTHORIZED=1 PYTEST_ADDOPTS= \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_phase3dc1_gemini_workflow.py::test_live_supervised_mixed_provider_workflow'
```

Live mixed-profile specialist reliability and organization quota availability remain to be established. The run stops at human review. Durable recovery for interruptions during upload publication remains Phase 3E work. [Upload integrity report](phase3d_a1_upload_integrity_report.md)
