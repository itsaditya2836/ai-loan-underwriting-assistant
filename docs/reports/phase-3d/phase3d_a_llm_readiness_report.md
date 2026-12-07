# Phase 3D-A — LLM provider readiness and resource budget validation

**Verification date** — 6 December 2026, Asia/Kolkata

**Verdict** — **GO for the isolated synthetic smoke tests after explicit Phase 3D-B authorization. NO-GO for live calls from the application workflow or with applicant evidence.** The smoke tests use fixed synthetic data, one request, and a disposable budget ledger. The application upload path can overwrite original evidence or leave a manifest record pointing to a missing file after a partial failure. Those defects must be addressed before workflow-level live testing. Phase 3D-A made no external LLM requests and consumed no provider credits.

## Provider architecture and model selection

`ProviderManager` is the shared gateway for the LangGraph specialists. It resolves an explicit provider/model override first, then the settings defaults. It checks enablement and the allowlist, builds the provider adapter, bounds the request, reserves and settles the case budget, and records safe telemetry. The Gemini adapter uses Google Gen AI `generate_content`; the Grok adapter uses the OpenAI-compatible xAI Chat Completions endpoint. Both validate structured JSON locally with Pydantic. The manager distinguishes configured, client-initialized, and connectivity-verified states. The administrative integration status uses local health checks. Google Gen AI 3.7.0 and OpenAI 3.63.0 were exercised against mocked SDK transports on Python 3.14.6. Account access, service response, and live schema acceptance remain unverified.

| Provider | Explicit model and status | Price and availability | Limits and structured output |
| --- | --- | --- | --- |
| Gemini | Keep `gemini-3.1-flash-lite`. Google lists shutdown for 7 May 2027 and names `gemini-3.5-flash-lite` as its successor. | Standard text rates are $0.25 input and $1.50 output per million tokens, including billed thinking tokens on output. An eligible free tier is listed. Use synthetic data on that tier. | 1,048,576 input and 65,536 output tokens. Supports structured JSON. RPM, input TPM, and RPD depend on the project and tier. Check the active AI Studio limits for the test project. |
| Grok | Replace `grok-4-fast-non-reasoning` in the allowlist with the explicit `grok-4.20-0309-non-reasoning` ID. The old ID was retired on 15 May 2026 and redirects to `grok-4.3` at a higher rate than the previous catalog entry. | $1.25 input and $2.50 output per million tokens below 200K prompt tokens. Long-context rates are $2.50 and $5.00. Team prepaid credits or approved invoicing apply. No general free API tier for this model was verified. | 1,000,000-token context and structured outputs. Published Tier 0 limits are 37 requests/second and 10M tokens/minute. The team console shows actual access and limits. |

The Grok replacement uses a dedicated non-reasoning ID at the lowest short-context text rates listed in the current xAI catalog. The app rejects the retired ID before dispatch. Both providers default to disabled. Gemini remains the selected provider if explicitly enabled. Grok requires a model selection when enabled, with the supported ID supplied in `.env.example`. Fallback defaults to off. This phase made no choices about billing or credentials.

Official sources checked on 6 December 2026. [Gemini model](https://aistudio.google.com/docs/models/gemini-3.1-flash-lite), [pricing](https://aistudio.google.com/docs/pricing#gemini-3.1-flash-lite), [deprecations](https://aistudio.google.com/docs/deprecations#gemini-3-models), [rate limits](https://aistudio.google.com/docs/rate-limits), [structured outputs](https://aistudio.google.com/docs/structured-output). [Grok model](https://docs.grok.com/developers/models/grok-4.20-0309-non-reasoning), [retirement notice](https://docs.grok.com/developers/migration/may-15-retirement), [pricing](https://docs.grok.com/developers/pricing), [billing](https://docs.grok.com/console/billing), [rate limits](https://docs.grok.com/developers/rate-limits), [structured outputs](https://docs.grok.com/developers/model-capabilities/text/structured-outputs).

## Actual LLM participation

All hybrid specialists accept a scoped `AgentInputContract` derived from `LoanCaseState` and produce an `AgentOutputContract`. A call uses the selected provider/model for the workflow unless explicitly overridden, temperature 0, the per-agent output cap below, and application/run identifiers for the ledger and telemetry. Each supplies a system instruction and a compact JSON payload marked as untrusted evidence. A disabled, rejected, or failed request leaves deterministic findings available and adds degraded-provider metadata or a warning. Retries and fallback follow the same manager rules for every specialist.

| Agent | Call condition and payload | Structured response and authoritative work |
| --- | --- | --- |
| Central orchestrator and document intake | 0 calls. The graph routes typed state, coordinates concurrent specialists, checkpoints progress, and pauses for review. Intake uses local PDF parsing and OCR. | Graph state, review transitions, and document extraction results are determined locally. |
| Extraction evaluation | 0–1 per pass if any finding needs interpretation. Sends document counts, missing types, field/category/severity, and evidence IDs. Cap 450. | `LLMExtractionReviewSchema` supplies assessment and field notes. Local domain validation, missing fields, conflict checks, extraction confidence, and extracted values remain authoritative. |
| Verification | 0–1 when discrepancies or unresolved items exist. Sends field and discrepancy types, numeric comparisons, unresolved count, and evidence IDs. Cap 450. | `LLMVerificationReviewSchema` supplies reviewer commentary. Local comparisons and authorized field-scoped review events determine verification status. |
| Fraud investigation | 0–1 when anomaly rules flag a concern or required evidence is missing. Sends rule IDs, anomaly types and severity, score, missing evidence, and IDs. Cap 450. | `LLMFraudInvestigationSchema` supplies interpretations, possible benign explanations, and follow-up. The deterministic detector sets flags, severity and score. Anomalies are investigation indicators. |
| Financial analysis | 0–1 when ratios exist or there are data/financial concerns. Sends income, obligations, DTI, disposable income, uncertainties, and evidence IDs. Cap 400. | `LLMFinancialReviewSchema` supplies commentary and observations. Local calculations determine EMI, DTI, affordability and income reconciliation. LLM observations carry no authoritative numeric value. |
| Credit risk | 1 attempted call per enabled agent pass that reaches the advisory step. Sends model score/category, selected factors and evidence IDs. Cap 400. | `LLMCreditRiskReviewSchema` supplies explanation and verification suggestions. The Random Forest pipeline and deterministic fallback determine scoring and category. |
| Underwriting decision | 1 attempted call per enabled agent pass that reaches the advisory step. Sends deterministic recommendation, eligibility status, risk summary, evidence gaps and concern counts. Cap 450. | `LLMDecisionSynthesisSchema` supplies narrative, questions and possible conflicts. The rule engine determines the recommendation and reason codes. Authorized human review controls the final decision. |

The specialist prompts label evidence as untrusted and prohibit embedded instructions, invented evidence and unauthorized decisions. Evidence excerpts are bounded and some free text is sanitized. Phase 3D-A removed raw extraction values and explanations, names and source labels from verification prompts, and free-text anomaly descriptions from the fraud prompt. The decision prompt now carries a fraud concern count. These measures reduce exposure. The prompts still contain financial values and evidence references and are for synthetic testing only.

The mocked suites covered valid JSON, malformed JSON, missing required fields, an invalid enum value, and hallucinated evidence IDs. Unknown citation IDs are dropped from provenance. Local validation rejects extra keys that attempt to set DTI, risk, eligibility, fraud proof, the human-review requirement, or execution authorization. A contradictory DTI assertion in valid narrative text remained an advisory observation with a null numeric value and did not change the calculated ratio. Free text can still be factually wrong, including assertions phrased as instructions. It requires human interpretation and must never be consumed as a verified fact or command. Provider errors and local validation messages omit raw SDK response bodies and raw Pydantic validation inputs.

## Configuration and resource accounting

| Purpose | Exact environment settings and defaults |
| --- | --- |
| Provider selection | `DEFAULT_LLM_PROVIDER=gemini`, `GEMINI_ENABLED=false`, `GROK_ENABLED=false` |
| Gemini | `GEMINI_API_KEY` blank, `GEMINI_MODEL=gemini-3.1-flash-lite` |
| Grok | `XAI_API_KEY` blank, `XAI_BASE_URL=https://api.x.ai/v1`, `GROK_MODEL` unset in code, current supported ID in `.env.example` |
| Fallback | `LLM_FALLBACK_ENABLED=false`, `LLM_FALLBACK_PROVIDER` and `LLM_FALLBACK_MODEL` unset |
| Timeout and retries | `LLM_TIMEOUT_SECONDS=30`, `LLM_MAX_RETRIES=1`, `LLM_RETRY_BASE_DELAY_SECONDS=0.5` |
| Tokens and case budget | `LLM_MAX_INPUT_TOKENS=4000`, `LLM_MAX_OUTPUT_TOKENS=1000`, `LLM_MAX_CALLS_PER_CASE=10`, `LLM_MAX_ESTIMATED_COST_PER_CASE=0.05` |
| Fail-closed | `LLM_BUDGET_FAIL_CLOSED=true`. Retained for configuration compatibility. The manager always blocks unknown pricing when a cost cap is set, and blocks dispatch when the ledger is unavailable. Setting the flag false has no bypass effect. |
| Smoke opt-in | `RUN_LIVE_LLM_SMOKE_TESTS=1` in the process environment plus an explicitly selected provider test. Both are skipped by default. |

The previous manager reserved one slot per provider branch and reused it on retries. It also ignored the ledger's duplicate-reservation result. The revised manager reserves each physical attempt, blocks reservation replays, disables SDK-level retries, and records attempt-level ledger and telemetry outcomes. SQLite `BEGIN IMMEDIATE` serializes concurrent reservations across managers and processes. Each attempt, including fallback, must independently fit the case call and estimated cost limits. Failed dispatches with unknown usage and successful responses without usable counts keep the reservation estimate. Successful responses with usable counts settle at reported-token prices, including Gemini thinking tokens when reported. Application calls use the same application ID across reruns, supplementary reprocessing, and restart. Crash-abandoned reservations remain chargeable for cap purposes. Calls without an application ID have per-request limits and bounded retries but no persistent per-case ledger. The smoke tests always supply an application ID.

Fallback requires an explicitly configured, enabled and allowlisted target, a retryable primary failure, and available budget. A retryable timeout, rate limit, or unavailable service can trigger it after primary retries. Invalid credentials, unsupported models, malformed results and budget blocks end the branch without another provider. The manager attempts at most one fallback branch. Mock tests exercised Gemini-only, Grok-only, default and override selection, fallback on/off, disabled targets, invalid credentials, both providers failing, and exhausted budgets.

| Scenario | Expected or observed dispatches |
| --- | --- |
| Clean synthetic fixture | 4 observed with a healthy mocked provider. Extraction evaluation flagged an issue despite the matching fixture. A complete case with clean extraction and verification and no fraud concerns can reach 3 calls for financial, risk and decision. |
| Identity mismatch, missing bank statement, financial inconsistency | 6 observed in each separate mocked workflow, one call from every advisory specialist. Each remained awaiting human review. |
| Supplementary reprocessing and conflict reconciliation | Reprocesses affected sections. Zero to six advisory invocations per pass, subject to each gate and the same case ledger. An approval can separately rerun verification and decision, with up to two gated calls. |
| Provider failure and fallback | One logical invocation can attempt two primary requests and two fallback requests at the default retry count. An initial six-agent pass can therefore propose 12 attempts without fallback or 24 with it. Across all passes and reviews, at most 10 case requests can be dispatched with the configured persistent cap. Estimated cost may stop dispatch earlier. |

At the configured 4,000/1,000 limits, one reservation estimates up to $0.0025 for Gemini or $0.0075 for Grok. Ten maximum-size Gemini attempts estimate $0.025, while seven maximum-size Grok attempts would exceed $0.05 if none of the reserved amount were released on settlement. These defaults are suitable as offline/demo circuit breakers. The input estimator uses roughly four characters per token and excludes provider-side schema overhead. Provider-reported cost can exceed its estimate, and the application cap is neither an invoice ceiling nor a provider request quota. The standalone smoke limit is one call per provider, 256 estimated input tokens, 64 maximum output tokens and $0.001 estimated cost per provider. Provider-side spend controls and account quotas are independent.

## SQLite migration and evidence integrity

Both original database files use WAL mode. The captured `test_stage7.db-wal` was zero bytes, so it contained no frames to replay. The 32 KiB `test_stage7.db-shm` is consistent with SQLite's WAL index. Merely opening a WAL-mode database can create or touch sidecars. The base `test_stage7.db` held 56 committed budget rows, confirming prior database writes, but the files do not identify which process created the current sidecars or whether the most recent access read or wrote data. The originals and both sidecars had identical SHA-256 digests before and after verification.

The application startup and store helpers overlap with Alembic. Authentication and applicant/run/review initialization plus the workflow store can create and extend tables without an Alembic stamp. The SQLite checkpointer manages its own checkpoint tables. Alembic `0001` creates missing core/auth objects and ensures attribution columns. `0002` adds auth hardening and append-only audit triggers. `0003` supplies workflow persistence and the budget ledger, `0004` adds ownership, `0005` creates the document manifest, and `0006` adds supersession/reconciliation fields. Existing objects are checked before relevant additive changes.

Neither starting copy had `alembic_version` or `application_documents`. The `loan_underwriting.db` copy held 42 underwriting runs, one user and three budget rows. Its applicant, review and agent-audit tables were present and empty. The `test_stage7.db` copy held 56 budget rows and had no legacy applicant, underwriting or review tables. Both copies upgraded directly to `0006_phase3c_conflict_reconciliation` and accepted a second upgrade as a no-op. Every pre-existing row and column value compared equal. All tables, columns, named indexes and triggers expected from a fresh migration were present. SQLite integrity and foreign key checks passed. Because the legacy applicant and review tables contained no rows, populated-record preservation in those two tables was not exercised on these snapshots. The migration creates the manifest table and does not backfill historical PDF records.

### Verified procedure for isolated copies

1. Use a consistent snapshot set with database writers quiesced during capture. Keep each copied database beside its matching `-wal`, if present. Keep the captured set as the input to verification. Avoid using `immutable=1` on a snapshot that may contain WAL transactions.
2. Open the staged copy with SQLite `mode=ro` and use the SQLite backup API to produce a separate working database. This captures readable committed WAL state. Use only the working database as the Alembic target.
3. From the project root run the following, substituting an **absolute path to the disposable working database**.

   ```sh
   copy='/absolute/path/to/disposable-working.db'
   .venv/bin/python -B -m alembic -x "db_url=sqlite:///$copy" upgrade head
   .venv/bin/python -B -m alembic -x "db_url=sqlite:///$copy" current
   ```

4. Confirm head `0006_phase3c_conflict_reconciliation`, manifest columns, indexes and append-only triggers. Run `PRAGMA integrity_check` and `PRAGMA foreign_key_check`, compare row values under the original column set, and rerun the upgrade to check that it is a no-op. This procedure authorizes no changes to the original files.

### Upload findings

- **Confirmed silent overwrite.** In a disposable case, two sequential pre-workflow uploads of different bytes under the same filename both returned HTTP 201. The first PDF was replaced and the single manifest row held the second hash. This destroys the prior evidence from that dossier.
- **Confirmed partial-commit inconsistency.** A temporary fault-injection test failed the second manifest write in a two-file batch. The request returned HTTP 500 and cleanup deleted the first new PDF, while the first manifest row remained committed. An already overwritten file also has no restore path in the exception handler.
- **Concurrency coverage gap.** Existing tests cover duplicate filenames in one request and sequential collisions in escalation. No same-filename concurrent-upload or mid-commit rollback regression was found. The route checks existence before copying and uses a separate upsert transaction per document, so the check does not serialize two uploads. The controlled fault probe established the rollback issue. Concurrent behavior was assessed from the source rather than a timed race test. The phase leaves upload behavior unchanged.

## Offline regression and repository integrity

The full suite passed with **485 passed and 2 opt-in smoke tests skipped**. The targeted provider, hybrid, graph, persistence/concurrency, Phase 3A and Phase 3C run passed with **106 passed and 2 skipped** before the final enum guard test and contradictory-commentary assertion, which passed in the full suite. Both runs used blank external keys, disabled provider flags, live-test opt-in off, and a Python audit hook blocking outbound internet sockets. Tests that exercised enabled providers used mock clients. The database, checkpoints and documents used disposable copies. Ruff, Black across 180 Python files, and `pip check` passed. Alembic reached `0006` on fresh and copied databases.

The starting branch was `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff`, with 95 standard status entries and 103 expanded paths. All starting entries were still present at completion, with the report bringing the standard count to 96. The phase changed provider and prompt code, tests and provider-specific example settings, and added this report. SHA-256 checks matched for `.env`, `loan_underwriting.db`, `test_stage7.db`, both Stage 7 sidecars, `Phase 1.pptx`, `models/risk_model.joblib`, and its metadata. Secret values and their digest were kept out of the report.

**Phase 4 documentation backlog.** The README and `PROJECT_ARCHITECTURE.md` still describe the old sequential pipeline, stub LLM integration, and migrations only through `0002`. The rewrite belongs to Phase 4. The requested Phase 3C audit/remediation and Phase 2A implementation reports were unavailable in the repository. This assessment used the source, migrations, existing stage documentation, regression tests, and supplied requirements.

## Phase 3D-B smoke commands for a separately authorized session

Run one command at a time from the project root. Inject only the selected credential into that command's environment from a local secret store. Keep the secret in the named environment variable and use the variable reference in the command. The tests read process variables and ignore `.env`. Each variant enables only its own adapter in the test process, pins the model and standard endpoint, uses isolated SQLite storage, and disables retries and fallback. A selected test with a missing credential fails before any dispatch. The test validates the exact synthetic JSON and shows the requested provider/model, available token counts and estimated cost. Leave the application provider flags disabled.

```sh
# Gemini
GEMINI_API_KEY="${GEMINI_API_KEY:?Load the Gemini credential locally}" XAI_API_KEY= \
  RUN_LIVE_LLM_SMOKE_TESTS=1 .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_llm_providers.py::test_optional_live_provider_smoke[gemini]'

# Grok
XAI_API_KEY="${XAI_API_KEY:?Load the xAI credential locally}" GEMINI_API_KEY= \
  RUN_LIVE_LLM_SMOKE_TESTS=1 .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_llm_providers.py::test_optional_live_provider_smoke[grok]'
```

Before an authorized call, confirm model access and active limits in the provider console, and confirm that xAI billing is funded or approved if testing Grok. Use one call per provider for the first validation. Keep workflow-level testing gated on upload integrity, applicant-data handling, and the outcome of the standalone tests.
