# Phase 3D-D1 — GroqCloud provider migration

**Reviewed 7 December 2026, Asia/Kolkata**

**GO for one separately authorized, supervised Groq standalone smoke test with a fixed synthetic prompt.** Gemini remains the default. Gemini and Groq are both disabled by default. All six specialist contracts passed mocked Groq workflow testing. Groq account availability and live structured-output behavior are unverified. **NO-GO** for live Groq workflows, real applicant data and unattended execution in this phase. Phase 3E remains deferred. The user-reported successful Gemini discrepancy rerun is documented separately. [Gemini live discrepancy validation](phase3d_c3_live_discrepancy_validation_report.md)

## Official documentation and current catalog

| Catalog item | Verified public documentation |
| --- | --- |
| Model | `openai/gpt-oss-20b`, listed as a production GroqCloud model. The deprecations page lists it as a replacement for another model. |
| Published free limits | 30 requests per minute, 1,000 requests per day, 8,000 tokens per minute and 200,000 tokens per day. The operator's actual account limits and permissions are unverified. |
| Advertised speed and model bounds | Approximately 1,000 tokens per second, a 131,072-token context window and up to 65,536 completion tokens. Local application ceilings are much lower. |
| Published prices per million tokens | USD 0.17 uncached input, USD 0.09 cached input and USD 0.36 output. The local catalog uses uncached input and the published output rate for estimates. |
| Protocol | OpenAI-compatible Chat Completions over HTTPS. GPT-OSS 20B supports strict JSON Schema and low, medium and high reasoning effort. |

The current model card and models catalog agree on USD 0.17 input and USD 0.36 output, above the USD 0.075 and USD 0.30 in the brief. Older cached copies still showed the lower rates. The published free limits, advertised speed and context window agreed with the brief. Public documentation was accessed without an authenticated model lookup or generation request. [Models catalog](https://console.groq.com/docs/models) · [Model card](https://console.groq.com/docs/model/openai/gpt-oss-20b) · [Rate limits](https://console.groq.com/docs/rate-limits) · [Deprecations](https://console.groq.com/docs/deprecations) · [Structured outputs](https://console.groq.com/docs/structured-outputs) · [Reasoning](https://console.groq.com/docs/reasoning) · [OpenAI compatibility](https://console.groq.com/docs/openai) · [API reference](https://console.groq.com/docs/api-reference)

## Provider inventory and compatibility

| Surface | Impact |
| --- | --- |
| Settings, environment example and provider dispatch | Replaced xAI flags, credential and endpoint settings, the active Grok enum and the executable adapter factory with Groq equivalents. Gemini's three credential slots, model, caps and default routing remain intact. |
| Models and historical pricing | The active model list exposes Gemini and GPT-OSS 20B. Retired Grok metadata remains readable for prior pricing and attribution. The old adapter module is a retirement guard that raises `PROVIDER_RETIRED` on construction. |
| API and Streamlit | The existing permission-protected integration status endpoint returns Gemini and Groq readiness, and Streamlit's System Health view displays both providers from that registry. No provider-selection widget existed. Operators select providers through configuration. Status checks do not dispatch completions. Historical audit views display the stored provider and model strings. |
| SQLite and checkpoint state | Existing audit and ledger columns and checkpoint metadata store provider names as text. Existing Grok values remain readable under their original names and prices. Schema changes and a data migration were unnecessary. |
| Legacy config and recovery | Old xAI-specific variables are ignored. Choosing `grok` as the provider produces `PROVIDER_RETIRED`. A retired fallback cannot dispatch. A recovered checkpoint whose recorded route was Grok rejects new LLM calls through that route and can proceed deterministically to review. An authorized operator can explicitly configure a supported provider for a fresh run. |
| Regression harnesses | Adapted active Grok fixtures to Groq. Added historical attribution and recovery tests and separate Groq smoke opt-ins. Retained the individual Gemini smoke and workflow nodes. |

Provider, model, credential and run changes share the existing persistent application ledger. A new manager or process reuses the same ledger. Offline tests covered explicit Gemini-to-Groq selection across restart, a shared cost gate under simultaneous reservation attempts, and historical Grok audit and settled usage in a populated disposable database.

## Supported configuration

```dotenv
DEFAULT_LLM_PROVIDER=gemini
GEMINI_ENABLED=false
GEMINI_API_KEY=
GEMINI_API_KEY_2=
GEMINI_API_KEY_3=
GEMINI_CREDENTIAL_SLOT=1
GEMINI_MODEL=gemini-3.1-flash-lite
GROQ_ENABLED=false
GROQ_API_KEY=
GROQ_MODEL=openai/gpt-oss-20b
GROQ_BASE_URL=https://api.groq.com/openai/v1
GROQ_REASONING_EFFORT=low
LLM_FALLBACK_ENABLED=false
LLM_FALLBACK_PROVIDER=
LLM_FALLBACK_MODEL=
LLM_MAX_RETRIES=1
LLM_RETRY_BASE_DELAY_SECONDS=0.5
LLM_TIMEOUT_SECONDS=30.0
LLM_MAX_INPUT_TOKENS=4000
LLM_MAX_OUTPUT_TOKENS=1000
LLM_MAX_CALLS_PER_CASE=10
LLM_MAX_ESTIMATED_COST_PER_CASE=0.05
LLM_BUDGET_FAIL_CLOSED=true
```

To configure a separate Groq run, explicitly select `DEFAULT_LLM_PROVIDER=groq`, enable Groq for that run and provide the one local Groq credential. `GROQ_REASONING_EFFORT` accepts `low`, `medium` and `high`. Only the approved model and Groq HTTPS base URL are accepted. Groq credentials are excluded from settings repr and serialization. Old xAI credentials cannot activate Groq, and the manager rejects a configured key shared with Gemini. The actual `.env` was preserved. [Environment example](../../../.env.example) · [Settings](../../../config/settings.py)

## SDK and strict output

The Groq adapter uses the installed OpenAI SDK with SDK retries disabled, per-request timeout, non-streaming Chat Completions, `max_completion_tokens` and separate system and user messages. The HTTP client ignores environment proxies, checks the exact POST destination before sending and disables redirects. Requests suppress reasoning content with `include_reasoning=false`. The adapter reads only the assistant's final content and known usage metadata. It sends no tools, search, code execution or MCP configuration. Local errors carry normalized codes and fixed safe messages. [Groq adapter](../../../app/llm/groq_provider.py)

Groq-bound schemas mark every property required and set `additionalProperties: false` on objects, including nested items and local `$defs`. Nullable values preserve their null branch. Defaulted lists and Booleans keep their original types and meanings, with absent lists represented by empty arrays when the model has no items. Provider-facing schemas omit default annotations. The canonical Pydantic DTOs and their constraints remain intact. Unsupported constructs such as free-form dictionaries, untyped fields and nonlocal references fail preflight with `SCHEMA_INCOMPATIBLE`. A supported contract is always sent with `strict: true` and is revalidated locally with `extra="forbid"`. The offline suite exercised all six specialist schemas and the standalone smoke schema. Live acceptance of the six specialist shapes is still pending. [Strict schema conversion](../../../app/llm/groq_schema.py) · [Groq structured outputs](https://console.groq.com/docs/structured-outputs)

## Usage, limits and reservations

Groq describes its generated output as including reasoning. The adapter uses `completion_tokens` once as the output total and records `completion_tokens_details.reasoning_tokens`, when present, as a subset in normalized usage and telemetry. The smoke check reconciles input plus output with total tokens and checks the reported subset when available. The completion limit is treated as a combined generation allowance. An omitted reasoning breakdown stays unavailable, even when aggregate usage is reported. [Groq reasoning](https://console.groq.com/docs/reasoning) · [API reference](https://console.groq.com/docs/api-reference)

| Specialist | Gemini output cap | Groq completion cap | Groq reservation at 4,000 estimated input tokens (USD) |
| --- | ---: | ---: | ---: |
| Extraction Evaluation | 450 | 450 | 0.000842 |
| Verification | 650 | 650 | 0.000914 |
| Fraud Investigation | 450 | 450 | 0.000842 |
| Financial Analysis | 400 | 400 | 0.000824 |
| Credit Risk | 600 | 600 | 0.000896 |
| Underwriting Decision | 450 | 450 | 0.000842 |
| **Six specialists** | **3,000** | **3,000** | **0.005160** |

The global input and output limits remain 4,000 estimated input tokens and 1,000 output tokens by default. The supervised synthetic workflow retains six requests and USD 0.02 estimated case cost. The combined six-specialist estimate is USD 0.00516 for Groq and USD 0.01050 for Gemini. The four-call complete-case Groq estimate is USD 0.003404. These are maximum local reservation estimates at the configured token bounds. A reservation can underestimate provider usage because the local input estimator approximates token counts. The ledger is separate from actual billing and provider quotas.

The ledger checks eligibility before every physical attempt. Failed completions consume their slots. `length`, refusals, content filters, malformed JSON, unexpected fields, missing content and invalid model attribution fail closed. A rejected response keeps available usage. Complete reported counts can finalize above the opening estimate, and missing counts retain the conservative reservation. Quota, authentication, validation and budget failures cannot trigger fallback. The existing explicitly configured transient fallback remains bounded to a single alternate route when permitted. Supervised tests disable fallback and retries.

## Files changed

| Area | Files |
| --- | --- |
| Configuration | [.env.example](../../../.env.example), [settings](../../../config/settings.py) |
| Provider runtime | [Groq adapter](../../../app/llm/groq_provider.py), [strict schema conversion](../../../app/llm/groq_schema.py), [retired Grok import](../../../app/llm/grok_provider.py), [provider exports](../../../app/llm/__init__.py), [base contract](../../../app/llm/base.py), [error mapping](../../../app/llm/exceptions.py), [model catalog](../../../app/llm/model_registry.py), [manager](../../../app/llm/provider_manager.py), [typed contracts](../../../app/llm/schemas.py) |
| Workflow and presentation | [LangGraph workflow](../../../app/orchestration/langgraph_workflow.py), [provider health](../../../app/integrations/llm_provider.py), [integration registry](../../../app/integrations/registry.py), [Streamlit controls](../../../app/ui/views_portfolio.py) |
| Targeted regressions | [Groq migration tests](../../../tests/test_phase3dd1_groq.py), [provider regressions and smoke](../../../tests/test_llm_providers.py), [LangGraph and legacy recovery](../../../tests/test_phase2d_langgraph.py), [API status](../../../tests/test_phase2e_api.py), [workflow fixtures](../../../tests/test_phase3dc1_gemini_workflow.py), [structured diagnostics](../../../tests/test_phase3dc2_structured_output.py) |
| Other regression fixtures | Replaced retired settings in `test_hybrid_agents_part{1,2,3}.py`, `test_phase2c_hardening.py`, `test_phase2e_foundation.py`, `test_phase2e_streamlit.py`, `test_phase2f_b_readiness.py`, `test_phase2f_d_remediation.py`, `test_phase3a_supplementary_lifecycle.py`, `test_phase3b_ui_completion.py`, `test_phase3c_remediation.py` and `test_phase3dc1_gemini_credentials.py`. |
| Reports | [Gemini live discrepancy validation](phase3d_c3_live_discrepancy_validation_report.md) and this report. |

## Offline validation and repository integrity

The mocked complete-case and discrepancy workflows for both providers validated four and six responses respectively. They reached mandatory human review with deterministic extracted values, verification, fraud severity, affordability, credit risk and eligibility preserved. Invented citations were filtered. The fraud proof and final loan execution flags stayed false. Separate tests covered strict conversion, provider errors and redaction, truncation, above-reservation usage, no SDK retry or redirects, persistent concurrent and restarted budgets, historical checkpoint recovery and API permissions.

On Python 3.14.6, the full offline suite passed **595 tests with 5 optional live tests skipped** in 66.11 seconds. The focused provider, workflow, API and Streamlit suite passed **183 tests with 5 optional live tests skipped** in 19.13 seconds.

Ruff, Black across 187 Python files, dependency checks and Git whitespace checks passed. On a fresh disposable database, Alembic reached `0006_phase3c_conflict_reconciliation (head)` and SQLite integrity and foreign-key checks passed. Offline tests used copied sources, synthetic credentials and documents, disposable SQLite and checkpoint stores, disabled live tests and a network guard that blocked internet sockets and DNS resolution. Zero external LLM requests were made.

The workspace began on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 107 standard Git status entries. Pre-existing paths and work were preserved. All nine protected SHA-256 digests matched for the original `.env`, database files and SQLite sidecars, risk model and metadata, and both presentation files.

## Exact proposed Groq smoke-test command

Run once from the repository root after separate explicit authorization and with the Groq credential loaded locally. The guarded test uses one approved HTTPS completion, a small strict typed response, low reasoning, a disposable ledger, no SDK or manager retries and no fallback. It allows 256 estimated input tokens and 512 completion tokens including reasoning. The upper local reservation estimate is USD 0.00022784 against a USD 0.001 estimated case cap. It verifies HTTP 200, authenticated dispatch, model attribution, finish reason, structured output, usage and ledger settlement. The shell syntax check and the smoke test with mocked transport both passed. Groq was never called live during this phase.

```sh
GROQ_API_KEY="${GROQ_API_KEY:?Load the Groq credential locally}" \
  GROQ_MODEL=openai/gpt-oss-20b GROQ_BASE_URL=https://api.groq.com/openai/v1 GROQ_REASONING_EFFORT=low \
  GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=0 RUN_LIVE_GEMINI_EXTRACTION_TEST=0 \
  RUN_LIVE_GEMINI_DISCREPANCY_TEST=0 RUN_LIVE_GROQ_SMOKE_TEST=1 GROQ_SMOKE_AUTHORIZED=1 PYTEST_ADDOPTS= \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_llm_providers.py::test_optional_live_provider_smoke[groq]'
```

The standalone smoke test can establish live authentication, attribution, request syntax and behavior for one small contract. Wider schema acceptance, specialist completion reliability under the shared caps, account-specific quotas and actual provider billing remain unverified. The previously documented upload crash-recovery limitation remains Phase 3E work. [Upload integrity report](phase3d_a1_upload_integrity_report.md)
