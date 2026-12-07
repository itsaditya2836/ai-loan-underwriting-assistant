# Feature to source and verification matrix

| Feature | Owning source | Executed evidence | Disposition |
| --- | --- | --- | --- |
| Public health and security response headers | `app/api/main.py` | All 39 business paths in `test_phase5_verification.py`, plus real HTTP health | PASS |
| Login, hashing, throttling and unsuccessful lookup | `app/auth/security.py`, `app/auth/service.py` | `test_stage7_auth_api.py`, `test_stage8_hardening.py` | PASS for asserted cases |
| Access and refresh expiry, signature rejection and disabled accounts | `app/auth/` | Token tests, role-change and expired refresh tests | PASS for asserted cases |
| Refresh rotation, replay, logout and concurrent predecessor claim | `app/auth/service.py` | Atomic rotation, replay revocation, rollback and cross-process predecessor claim tests | PASS for asserted cases |
| Input validation errors and credential privacy | `app/api/main.py` | Non-echo regression and API-wide 422/401 contract | FIXED AND RETESTED |
| Role assignment and user administration | `app/auth/permissions.py`, `app/api/routes/users.py` | Four-role boundary matrix, user creation and role-change tests | PARTIALLY VERIFIED. All per-role operation/state combinations remain open. |
| Applicant catalogue and authorized owner retrieval | `app/api/routes/applicants.py` | Applicant endpoints, ownership and duplicate tests | PASS for asserted cases |
| Applicant creation and editable-field updates | `app/schemas/applicant.py`, `app/api/routes/applicants.py` | Existing mounted endpoints plus independent create and patch nonfinite regression and persistence checks | FIXED AND RETESTED |
| Dossier upload, duplicate handling and receipt idempotency | `app/api/routes/documents.py`, `app/document_processing/dossier.py` | `test_phase3d_upload_integrity.py`, `test_phase3e_reliability.py`, loopback cases | PASS for asserted cases |
| Recovery after partial publication, persistence and competing publishes | `app/document_processing/dossier.py` | Actual subprocess termination, application restart and concurrent publish/recovery tests | PASS for asserted cases |
| Historical enrollment and verified byte snapshots | `scripts/reconcile_dossier.py`, `app/document_processing/dossier.py` | Explicit hashes and role enforcement, unknown/damaged files, snapshot provenance and isolated demo mutation | PASS for asserted cases |
| PDF native text, scanned pages and OCR fallback | `app/document_processing/pdf_reader.py`, `ocr.py` | Digital, rasterized and mixed-page tests, extraction evaluation | PASS for tested formats |
| Malformed, oversized, encrypted, rotated and otherwise unusual PDF evidence | `app/document_processing/security.py`, `pdf_reader.py` | Reader reliability and upload-validation tests | PARTIALLY VERIFIED. Continuation added native PDFs at 90°, 180° and 270°. New probes cover clean and low-contrast payroll rasters, missing fields and failed OCR. Severe blur, crop combinations, and broader encryption cases remain open. |
| Document classification and documentary field extraction | `app/document_processing/extractor.py`, `validation.py` | `test_document_package.py`, reader tests, `evaluate_extraction.py` | PARTIALLY VERIFIED. Continuation checked missing and contradictory fields for address proof, employment proof and income statements. Actual malformed OCR amounts and repeated conflicting pages now fail closed. Additional bank and supplementary document combinations remain open. |
| Supplementary extraction without re-reading original evidence | `app/agents/document_agent.py`, `app/orchestration/langgraph_workflow.py` | `test_phase3a_supplementary_lifecycle.py`, loopback Cases B and C | PASS for asserted cases |
| Deterministic EMI and base installment | `app/risk/feature_contract.py` | Independent Decimal expected amounts and ordinary risk/financial suite | FIXED AND RETESTED |
| Total obligations, declared/stressed DTI, expenses and affordability | `app/agents/financial_agent.py`, `app/risk/feature_contract.py` | Financial divergence end-to-end, hybrid specialist and risk contract tests | PARTIALLY VERIFIED. Existing-obligation DTI at the exact policy cap and its adjacent floating-point values are verified. Other exact policy thresholds and very large aggregates remain open. |
| Eligibility policy and precedence | `app/eligibility/policy.py`, `rules.py`, `evaluator.py` | Rule-by-rule `test_eligibility.py`, evaluator command, synthetic DTI mutation check | PASS for asserted cases |
| Identity, income, liabilities, balance and employer anomalies | `app/fraud/detectors.py`, `rules.py`, `scoring.py` | `test_fraud.py`, `test_phase3c_remediation.py`, anomaly evaluator | PARTIALLY VERIFIED. Not every combined severity boundary exercised independently. |
| Synthetic dataset generation and independent split validation | `scripts/generate_synthetic_dataset.py`, `validate_dataset.py` | Both normal commands and `test_synthetic_data.py` | PASS for tested dataset |
| ML inputs, imputation, training and model metadata | `app/risk/feature_contract.py`, `risk_model.py`, `scripts/train_risk_model.py` | Isolated 15-feature training, model load, malformed artifact and training-serving parity tests | PASS for synthetic contract cases |
| ML score, categories and evaluation | `app/risk/risk_model.py`, `scoring.py`, `scripts/evaluate_risk_model.py` | Deterministic inference tests, persisted model reload and held-out evaluation | PARTIALLY VERIFIED. Synthetic evidence gives no real-applicant evaluation. |
| Central Orchestrator and shared graph state | `app/orchestration/langgraph_workflow.py`, `langgraph_state.py` | Multi-agent graph, conditional routing, strict serialization, parallel reducer and recovery tests | PARTIALLY VERIFIED. Reconciliation crash behavior is covered separately below. |
| Extraction Evaluation specialist | `app/agents/extraction_eval_agent.py` | Structured response mocks and seven-agent integration | PASS for asserted offline cases |
| Verification specialist | `app/agents/verification_agent.py` | Verification contracts, cross-document mismatches and human verification tests | PASS for asserted offline cases |
| Fraud Investigation specialist | `app/agents/fraud_agent.py` | Specialist tests, deterministic cohort analysis and mocked advisory routes | PASS for asserted offline cases |
| Financial Analysis specialist | `app/agents/financial_agent.py` | Hybrid input/output tests and deterministic discrepancy case | PASS for asserted offline cases |
| Credit Risk specialist | `app/agents/risk_agent.py` | Risk model, risk state, deterministic feature and mocked routing tests | PASS for asserted offline cases |
| Underwriting Decision specialist | `app/agents/decision_agent.py`, `app/decision/` | Decision-policy tests, risk-load/fraud-failure conflict probes and workflow states | PASS for asserted offline cases |
| Human review, authority, escalation and correction | `app/review/`, `app/api/workflow_coordinator.py` | Maker-Checker, approve/reject, supplementary, correction, no-interrupt and invariant tests | PASS for tested actions |
| Conflict reconciliation and return to pending | `app/orchestration/langgraph_workflow.py`, `app/database/workflow_store.py` | Phase 3C Scenario B regression, isolated real HTTP Case B | FIXED AND RETESTED for successful completion |
| Reconciliation manifest and checkpoint consistency after failure | `app/orchestration/langgraph_workflow.py`, `app/database/reconciliation_store.py` | Authorized Scenario B interruption matrix, real process exit, idempotent recovery and original evidence preservation | FIXED AND RETESTED for journaled operations. Pre-0008 partial writes require inspection. |
| Graph and application recovery, repeat operations and audit projection | `app/orchestration/service.py`, `app/api/workflow_coordinator.py`, `app/database/` | Checkpoint crash restart, repeated event and supplementary recovery tests | PARTIALLY VERIFIED. Broader legacy projection and workflow exception combinations remain open. |
| Provider settings, credential isolation and model allowlists | `config/settings.py`, `app/llm/` | Gemini three-slot synthetic settings tests, Groq validation, allowlist and disabled routes | PASS for mocked cases |
| Provider route choice and route persistence | `app/llm/provider_manager.py`, `app/orchestration/langgraph_workflow.py` | Gemini-only, Groq-only, mixed and legacy profile tests, restart and pinned-route checks | PASS for mocked cases |
| Structured output and transport failure behavior | `app/llm/` and hybrid adapters | Mock transport with invalid output, error status codes, network failures, retry and fallback guards | PASS for asserted offline cases |
| Persistent resource accounting | `app/llm/provider_manager.py`, `app/database/workflow_store.py` | Usage and cost, shared budget, concurrency, duplicate attempt and reservations tests | PASS for asserted offline cases |
| Live provider acceptance | Historical provider reports and optional live tests | Every live test skipped. Earlier Gemini and Groq/mixed outcomes remain historical. | BLOCKED for Phase 5 by offline scope |
| Audit trails, exports, summary and trends | `app/database/audit.py`, `app/api/routes/audit.py`, `app/ui/` | Dashboard, audit, role matrix and append-only event tests | PARTIALLY VERIFIED. Populated queue and audit filters, reviewer scope and pagination are covered. Export interactions and additional combinations remain open. |
| Database initialization and schema evolution | `app/database/`, `alembic/versions/` | Sequential and repeat upgrades to 0007, downgrade rules, migrations and SQLite integrity checks | PASS for tested SQLite paths |
| Streamlit authenticated connection, session and navigation | `app/main.py`, `app/ui/`, `frontend/` | AppTest, role visibility, API client state and loopback health | PARTIALLY VERIFIED. Browser rendering and control-by-control behavior remain open. |
| Legacy orchestration, decisions and end-to-end evaluators | `scripts/evaluate_orchestrator.py`, `evaluate_decisions.py`, `evaluate_end_to_end.py` | Three commands reproduced CLI failures and passed after isolated manifest repair | FIXED AND RETESTED |
| Other utility and configuration paths | `scripts/`, config files, examples | Script and configuration verification matrix | PARTIALLY VERIFIED. See command and input gaps. |

## Source-level state and domain inventories

- **Document families** Loan application, identity proof with legacy identity-verification alias, address proof, salary slip, income statement, employment proof, bank statement and generic/unknown fallback. Both employment-specific required document sets are defined in `app/document_processing/document_package.py`. Evidence sources include native PDF text, per-page OCR, filename hints, classification signals and verified dossier provenance.
- **Eligibility evaluators** Required documents, minimum and maximum age, monthly income, employment eligibility, loan amount, tenure, credit score, DTI and data completeness. Verify input provenance and rule precedence in `test_eligibility.py`.
- **Anomaly categories** Identity, income, liability/debt, balance, employer, missing evidence and package contradictions. `test_fraud.py` and the anomaly evaluation cover representative independent cohorts.
- **Review actions** Start review, approve, reject, request additional information, return for investigation and return to pending. Corrections use a linked path. Review states are pending, in review, approved, rejected, additional info requested and investigation required.
- **Workflow states** Created, intake complete, evaluating, partial complete, awaiting human review, escalated, awaiting additional information, human reviewed, approved, rejected, corrected and failed. Allowed transitions are in `app/schemas/case_state.py` and `app/schemas/review.py`.
- **Graph edges** Start → initialize case → document intake → extraction evaluation. Extraction may route to verification, fraud investigation and financial analysis, which join before credit risk → underwriting decision. The decision either interrupts for review or routes to finalization → end. Review can route to supplementary intake → extraction, directly to extraction for reconciliation, to post-review verification → decision, back to review, or to finalization. The graph is registered in `app/orchestration/langgraph_workflow.py`.
- **Application tables at migrated head** `agent_execution_audit`, `alembic_version`, `application_documents`, `case_state_snapshots`, `document_dossier_events`, `document_upload_batches`, `human_review_events`, `llm_budget_reservations`, `login_attempts`, `refresh_tokens`, `submitted_applications`, `underwriting_runs`, `users` and `workflow_threads`. Revision 0008 adds `document_reconciliations`. Checkpoint storage is separate.
- **Migration sequence** Stage 7 initial schema (0001), Stage 8 hardening (0002), LangGraph persistence (0003), workflow ownership (0004), document lifecycle (0005), conflict reconciliation (0006) document recovery (0007) and conflict reconciliation journal (0008).

The current README and technical documentation describe provider profiles, optional live execution, SQLite and separate graph persistence, and the human authorization boundary. The main documentation gaps from this phase are the newly observed reconciliation failure and the remaining independent API and browser verification. Historical reports were retained as historical evidence.

## Remaining-feature continuation evidence

- Gemini invalid structured output with no usage remained charged at the reservation estimate. Groq in a fresh manager shared that budget and settled reported tokens. Mixed and legacy profile requests stayed blocked once the case budget was exhausted. A simulated reservation write failure never dispatched. A failed Financial Analysis advisory preserved deterministic obligations, ratios and human-review status.
- A recovered workflow retained its checkpoint profile while a newly started workflow selected the configured Groq-only route. Mocked transports covered both paths. Historical Groq live failures remain separate.
- A synthetic lossy OCR outcome produced an explicit missing financial field. Empty and omitted page results became empty and failed respectively. Payroll page 2 evidence retained the scan provenance for readable amounts.
- The stressed DTI regression uses an independent Decimal EMI calculation. It covers declared and stressed DTI without relying on the same installment helper. Additional tests at one and 480 months check the established amortization formula.

- A corrective field unsupported by the original and replacement checkpoint evidence now fails before journal creation. The valid salaried-income reconciliation and supplementary flows still complete.
- The demo account utility reports the database backend without the configured URL. The scope of PostgreSQL behavior is a mocked CLI test. The real provisioning smoke used disposable SQLite only.

## Integrated failure-path additions

| Feature | Evidence | Disposition |
| --- | --- | --- |
| Restart with failed structured provider advice | Actual FastAPI, LangGraph and SQLite over mocked Gemini and Groq. Gemini-only, mixed and legacy start profiles preserve pins when the running configuration changes. The subsequent eligible run uses the new configuration and the same application ledger. | Verified for four profile and call-cap combinations. |
| Specialist fan-out and accounting | Mixed initial run dispatched two invalid Gemini calls and four successful Groq calls before the join. Failed calls remained charged at the reservation estimate. One-call budget exhaustion blocked all supplementary and new-run dispatch. A replay caused zero new dispatches. | Verified with exact mock call counts and persistent reservation accounting. |
| Supplementary interruption and recovery | Fault at a real checkpoint persistence boundary. Recovery consumes durable writes once, preserves the information request and evidence, and returns to review. | P5-18 fixed and retested. |
| Degraded and conflicting scanned payroll | Blur, clipped amounts and rotated text passed through Tesseract and the actual review workflow. Two orders of contradictory payroll and a repeated file preserved both source hashes and the unresolved discrepancy. | P5-19 fixed and retested. |
| Deterministic risk and financial boundaries | Independent Decimal installments and DTI, extreme finite loan-to-income ratio, invalid internal vectors and model inference failure. | P5-20 and P5-21 fixed and retested. |
| Concurrent workflow and profile operations | Duplicate starts and application edits during startup exercise two owned synthetic cases. | P5-17 and P5-23 fixed and retested. |
| Post-approval progression | Both failure boundaries preserve one durable Checker decision after recovery. A concurrent recovery does not re-run active verification. | P5-24 fixed and retested. |

## Recovery and callable breadth

| Feature | Newly verified behavior |
| --- | --- |
| Supplementary return-to-pending | Original mixed pin degrades as a unit once Groq is disabled. Zero resumed provider calls, unchanged failed and settled reservations, preserved hashes and one authorized Checker action through eight worker-exit boundaries. |
| Concurrent correction | Competing Checkers, alternate evidence, overlapping and distinct-field requests, publication and review mutation during active recovery. A superseded field cannot become corrective authority. |
| Provider reporting | Connected application traces separate validated advisory data, failure reasons, unavailable output, deterministic findings and human authority. Reported usage and budget estimates are shown independently. |
| User lifecycle and persistence | Actual API soft deletion revokes old access and refresh tokens after a failed duplicate update preserved their validity. Managed SQLite transactions roll back partial inserts on foreign-key failure. |
| OCR and provenance | Single-page selection, actual Tesseract text, uncached timeout propagation, release of PDF handles and chunked SHA-256 against a known digest. |
| Financial and artifact contracts | Weighted risk category cutoffs, independent expected scores, exposed feature order, isolated artifact/data hash and split validation, and typed checkpoint-state safety invariants. |

## Final offline acceptance additions

| Feature | Evidence |
| --- | --- |
| Independent documentary correction | Two populated dossiers were reconciled with opposite corrective upload order. Both retained the authoritative name, bank balance, unchanged deterministic ratios and two distinct completed journal operations. |
| Recovery and historical safety | Real worker exit after saved verification writes, old authorization without durable identity, manifest-only historical supersession and linked correction rollback tested with isolated stores. |
| Session isolation | API logout and deactivation, Streamlit revalidation, draft and cache removal, another user signing in, and malformed refresh replies verified. |
| OCR, eligibility and anomaly boundaries | Date bounds and image cleanup during repeated OCR, inclusive decision thresholds and simultaneous liability and balance anomalies verified. |
| Provider contracts | Offline test confirms unknown upstream exceptions are normalized without leaking their messages. Existing structured output, pricing, fallback, reservation and mixed-routing tests run in the acceptance suite. |
