# Phase 3D-D3-A — Six-specialist Groq workflow readiness

**Prepared 7 December 2026, Asia/Kolkata**

**GO for one separately authorized, supervised, synthetic-only Groq discrepancy workflow, provided the operator verifies organization-level quota headroom before execution.** The mocked workflow accepted all six specialist responses and reached mandatory human review. The successful user-executed standalone smoke test confirmed one strict synthetic contract on `openai/gpt-oss-20b`. Live validation of the specialist contracts remains pending. **NO-GO** for real applicant data or unattended execution. Phase 3E remains deferred. [Standalone Groq smoke result](phase3d_d2_groq_live_smoke_report.md)

## Standalone evidence and workflow fixture

The standalone run made one physical request, returned HTTP 200 in 468.54 ms and passed strict JSON and Pydantic validation. The ledger settled at an estimated USD 0.0000429 using 174 input tokens and 37 completion tokens, including eight reasoning tokens. Pytest reported **1 passed in 1.38 seconds**. Actual provider billing remains unverified. The validated Gemini discrepancy workflow is a separate live result. [Groq smoke report](phase3d_d2_groq_live_smoke_report.md) · [Gemini discrepancy validation](phase3d_c3_live_discrepancy_validation_report.md)

The prepared workflow generates four synthetic PDFs for application, identity, salary and bank evidence. Declared monthly income is INR 85,000 and the payslip shows INR 45,000. The existing upload path creates the manifest in a disposable application database. The harness checks a confirmed upload receipt, the recorded document IDs, exact file and manifest membership, file SHA-256 hashes, expected paths and absence of staging files. It rejects an uncertain publication before running. The workflow uses a separate disposable LangGraph checkpoint store, a fresh dossier directory and copied risk model artifacts. The comparison run uses the same fixture with LLMs disabled. [Workflow and dossier safeguards](phase3d_c1_workflow_readiness_report.md)

## Specialist participation, strict output and cost

| Specialist | Expected advisory work | Groq completion cap | Estimated reservation at 4,000 input tokens (USD) |
| --- | --- | ---: | ---: |
| Central Orchestrator | Deterministic graph routing and checkpointing. Zero requests. | — | — |
| Extraction Evaluation | Review synthetic extraction completeness and reconciliation needs. | 450 | 0.000842 |
| Verification | Explain the material salary discrepancy and evidence checks. | 650 | 0.000914 |
| Fraud Investigation | Interpret the deterministic anomaly without claiming proof. | 450 | 0.000842 |
| Financial Analysis | Interpret affordability and the declared and stressed income scenarios. | 400 | 0.000824 |
| Credit Risk | Explain the authoritative Random Forest result and uncertainty. | 600 | 0.000896 |
| Underwriting Decision | Summarize findings for the mandatory human reviewer. | 450 | 0.000842 |
| **Total** | **Six physical attempts at most** | **3,000** | **0.005160** |

The harness retains the 4,000-token estimated input limit, 1,000-token global output ceiling and USD 0.02 estimated case cap. The registry estimate at the maximum local sizes is USD 0.00408 for input and USD 0.00108 for completion, using USD 0.17 and USD 0.36 per million tokens. This reservation estimate uses local token bounds. Actual usage can exceed an individual estimate, and provider billing is separate. [Model registry](../../../app/llm/model_registry.py) · [Groq model catalog](https://console.groq.com/docs/models)

The production Groq adapter sends the original specialist DTO through the existing normalization and SDK. When serialized, strict mode requires every declared property, including optional and defaulted properties the local DTO can accept as absent. Defaulted lists and Booleans retain their types, nullable properties retain a null branch, and nested objects and local definitions reject undeclared keys. For example, Verification may need to emit follow-up fields and evidence lists for each interpretation, and Credit Risk may need an explicit nullable uncertainty summary. This makes the larger specialist contracts more demanding than the standalone schema. The mocked transport verified each full strict schema and specialist limit in the actual request. Local Pydantic validation uses the canonical DTO and `extra="forbid"`. [Groq schema conversion](../../../app/llm/groq_schema.py) · [Strict structured outputs](https://console.groq.com/docs/structured-outputs)

The per-specialist cap covers combined reasoning and final output. The adapter records the reasoning-token subset when reported and uses reported completion tokens once for pricing. A missing reasoning breakdown remains unavailable. The mock run confirms wire behavior and validation. Live completion headroom at these caps remains to be tested. No separate Groq cap was justified by the offline evidence. [Groq reasoning](https://console.groq.com/docs/reasoning) · [Groq adapter](../../../app/llm/groq_provider.py)

## Free-tier quota and transport guard

Groq publishes 30 requests per minute, 1,000 per day, 8,000 tokens per minute and 200,000 per day for this model on the free plan. Quotas apply at organization level. Some organizations also have separate input or output per-minute limits. The operator must verify the account’s applicable limits and sufficient headroom for this run, including other organization traffic. No authenticated quota probe was made. The harness assumes no cache credit. [Groq rate limits](https://console.groq.com/docs/rate-limits) · [Groq prompt caching](https://console.groq.com/docs/prompt-caching)

Six requests at the supported ceilings could reserve allowance for 24,000 estimated input and 3,000 completion tokens. The measured offline discrepancy wire carried 1,840 locally estimated prompt tokens, 5,086 bytes of strict schema and 14,756 serialized request bytes across all six calls. The local prompt estimate excludes schema overhead. The largest individual estimated quota charge in that run was 3,618. The aggregate local quota charge was 19,292. These are measurements of the mocked fixture and local heuristics, and the actual Groq token count may differ.

The Groq live guard charges one unit per serialized request byte, adds the full completion cap and adds 256 units for protocol headroom. It rejects a request whose estimated charge alone exceeds 8,000 and admits remaining requests against a rolling 61-second window capped at 8,000 local units. The mocked discrepancy run advanced two full virtual windows in its observed schedule. A live run can wait longer depending on payload size and ordering. This byte-based estimate is conservative for the fixture. It does not replicate Groq’s tokenizer, organization traffic or quota enforcement. Pacing happens at dispatch inside the harness. The LangGraph checkpoint still shows parallel specialist scheduling.

Only a POST to the pinned Groq HTTPS completion endpoint can dispatch. The guard checks the selected credential header without printing it and compares the SDK body to its expected model, separated messages, low reasoning effort, hidden reasoning content, strict schema and completion cap. Before dispatch, including after any pacing wait, a matching open primary reservation must satisfy the persistent case cost and call limits. Duplicate specialist and reservation attempts and calls outside the designated application fail closed. The existing adapter disables SDK retries and redirects. The supervised harness disables ProviderManager retries, workflow retries, fallback and provider switching. It accepts only one supervised workflow in a process and rejects parallel pytest workers.

## Mocked results and deterministic safeguards

- The healthy discrepancy run dispatched six mocked HTTP 200 responses. All six returned the approved model, finished with `stop`, passed strict local validation and settled. Mock usage reported 200 input and 52 completion tokens per request, including four reasoning tokens. Total estimated settled cost was USD 0.00031632, with zero open reservations.
- The failure cases rejected `length` with otherwise valid-looking JSON, an unexpected authoritative field, a provider refusal, missing completion content and incorrect model attribution. A simulated HTTP 429 consumed its slot without retry or provider switching. Every rejected call prevented workflow acceptance. Complete usage was preserved when present, and HTTP 429 without usage retained the worst-case estimate.
- The transport and ledger tests verify the specialist caps, full strict schema and aggregate call and cost limits. Existing persistent SQLite tests verify concurrent admission, including across providers and manager instances. The diagnostics record the effective cap, safe validation stage, token counts, cost basis and estimated costs, reservation state, HTTP status, finish reason, truncation, evidence counts, latency, quota wait and fallback. Live Groq diagnostics suppress advisory text. Private reasoning and provider response bodies are excluded from those diagnostics.
- Mocked invented citations were filtered. A synthetic credential echo was redacted, with no credential in the safe artifacts. The workflow matched the deterministic baseline for extracted values and validation status, verification discrepancies and human-verification status, fraud flags and severity, EMI, declared and stressed DTI, Random Forest score and category, and deterministic eligibility.
- The income conflict remained unresolved and visible at mandatory human review. The workflow paused without resuming. Both `proof_of_fraud_claimed == False` and `final_loan_execution_authorized == False` held. The existing mocked Gemini workflows and regression tests continued to pass. [Workflow harness and regressions](../../../tests/test_phase3dc1_gemini_workflow.py) · [Groq provider regressions](../../../tests/test_phase3dd1_groq.py)

## Files and offline verification

- [Workflow harness](../../../tests/test_phase3dc1_gemini_workflow.py) adds the separately gated Groq live variant, full expected-wire checks, quota pacing and mocked workflow regressions. It reuses the Gemini dossier, deterministic comparison and acceptance infrastructure.
- [Environment example](../../../.env.example) documents the disabled Groq workflow opt-ins. The actual `.env` and application-wide provider configuration were preserved.
- [Standalone live smoke report](phase3d_d2_groq_live_smoke_report.md) finalizes Phase 3D-D2. This report prepares the separate six-specialist run.

On Python 3.14.6, the full offline suite finished with **608 passed and 6 optional live tests skipped** in 66.49 seconds. The focused provider, credential, budget, structured-output, workflow, API and Streamlit suite finished with **196 passed and 6 optional live tests skipped** in 20.38 seconds.

Ruff, Black across 187 Python files, dependency validation and Git whitespace checks passed. A fresh isolated SQLite database migrated to Alembic head `0006_phase3c_conflict_reconciliation` and passed integrity and foreign-key checks. Offline runs used copied source and fixtures, disposable databases, checkpoints and document directories, disabled live opt-ins and a verified Python guard that blocked internet sockets and DNS resolution. Zero external LLM requests were made.

The workspace started on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 110 standard Git status entries. Pre-existing work and paths were preserved. All nine SHA-256 checks matched for `.env`, original databases and sidecars, trained risk model and metadata, and both presentations.

## Exact command for one separately authorized live workflow

After separate explicit authorization, verify account quota headroom and load the Groq credential locally. Run once from the repository root with the operator present. The test targets the synthetic income-conflict fixture and enables Groq only inside the disposable test settings. The command was not executed in this phase. An interrupted or failed run requires fresh authorization before another attempt.

```sh
GROQ_API_KEY="${GROQ_API_KEY:?Load the Groq credential locally}" \
  GEMINI_API_KEY= GEMINI_API_KEY_2= GEMINI_API_KEY_3= \
  GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false \
  RUN_LIVE_LLM_SMOKE_TESTS=0 RUN_LIVE_GEMINI_WORKFLOW_TEST=0 RUN_LIVE_GEMINI_EXTRACTION_TEST=0 \
  RUN_LIVE_GEMINI_DISCREPANCY_TEST=0 RUN_LIVE_GROQ_SMOKE_TEST=0 GROQ_SMOKE_AUTHORIZED=0 \
  RUN_LIVE_GROQ_WORKFLOW_TEST=1 GROQ_WORKFLOW_AUTHORIZED=1 PYTEST_ADDOPTS= \
  .venv/bin/python -B -m pytest -q -s -p no:cacheprovider \
  'tests/test_phase3dc1_gemini_workflow.py::test_live_supervised_groq_discrepancy_workflow'
```

A successful run would validate the six specialist contracts for this synthetic fixture and its settings. Live reliability, account limits, real applicant suitability and provider billing remain unverified. Durable recovery for a crash between PDF publication and SQLite commit remains Phase 3E work. [Upload integrity report](phase3d_a1_upload_integrity_report.md)
