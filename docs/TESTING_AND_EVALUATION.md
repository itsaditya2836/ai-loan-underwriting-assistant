# Testing and evaluation

## Latest verified functional baseline

Current figures (tests collected and passed, model metrics, schema parity) are generated into [STATUS.md](STATUS.md) by `scripts/project_status.py`; this page no longer repeats them. The model benchmark with baselines and confidence intervals is in [reports/model_evaluation/BENCHMARK.md](reports/model_evaluation/BENCHMARK.md).

Historical record: Phase 4A recorded **671 offline tests passed and 9 optional live tests skipped** in 181.64 seconds under Python 3.14.6. Ruff, Black across 198 Python files, dependency validation and Git whitespace checks passed. Both disposable database files passed integrity checks. The application reached Alembic `0007_phase3e_document_recovery` and passed foreign-key checks. All 125 protected file hashes matched, including original documents, databases and sidecars, model and metadata, local configuration and presentations. The three synthetic scenarios used real localhost API calls, an isolated checkpoint database and zero provider reservations or requests. Phase 4B reuses this executable baseline and records its documentation-only checks separately. [Phase 4A acceptance](reports/phase-4/phase4a_final_application_acceptance_report.md) · [Phase 4B checks](reports/phase-4/phase4b_documentation_completion_report.md)

| Test layer | Coverage and source |
| --- | --- |
| Unit and contract | Validation of applicants, typed case state and outputs, evidence citations, financial inputs, deterministic rules and scoring. [Case contracts](../tests/test_case_state_contracts.py) · [Hybrid specialist tests](../tests/test_hybrid_agents_part2.py) |
| Integration and API | Authenticated ownership, role permissions, case intake, workflow start/review, supplementary operations and conflict resolution. [Workflow API](../tests/test_phase2e_api.py) · [Conflict regression](../tests/test_phase3c_remediation.py) |
| Streamlit widgets | Connected authentication, role navigation, results, review and recovery-related states. AppTest does not establish browser rendering. [Connected Streamlit](../tests/test_phase2e_streamlit.py) · [UI regressions](../tests/test_ui_redesign.py) |
| LangGraph | Typed state, parallel join, interrupts, resumed and recovered checkpoints and authorized review. [Graph tests](../tests/test_phase2d_langgraph.py) |
| Providers and budgets | Mocked Gemini, Groq and mixed profiles, scoped reservations, strict output validation, failure settlement, checkpoint-pinned routes and cross-provider limits. [Adapters](../tests/test_llm_providers.py) · [Mixed routes](../tests/test_phase3dd4_routing.py) · [Mocked workflow](../tests/test_phase3dc1_gemini_workflow.py) |
| Session concurrency and document integrity | Cross-process refresh, replay and logout, conditional claims, actual process termination, interrupted recovery, tamper and unknown file rejection, and provenance. [Phase 3E regressions](../tests/test_phase3e_reliability.py) · [Upload regressions](../tests/test_phase3d_upload_integrity.py) |
| Migration and storage | Fresh and historical disposable schema upgrades, retained populated rows, checkpoint storage, integrity and foreign key checks. [Remediation evidence](reports/phase-3e/phase3e_b_final_remediation_report.md#migration-and-operator-commands) |
| Loopback synthetic acceptance | Three deterministic cases, approved Checker action, supplementary documents and historical reconciliation. [Rehearsal](../scripts/demo_cases.py) |

## Reproducible checks

Run the standard offline demo rehearsal or a full regression in an isolated copy. Keep executable test copies separate from the original worktree. For full regression, preserve the source, checked-in synthetic PDF fixtures and model in the test copy, omit `.env` and the original databases, and point `DATABASE_URL`, `LANGGRAPH_CHECKPOINT_DB_PATH` and `DOCUMENTS_BASE_DIR` to disposable paths. Disable `GEMINI_ENABLED`, `GROQ_ENABLED`, fallback and all optional live test flags. Run offline with outbound sockets and DNS blocked, allowing loopback only where local services are required.

```sh
# In the isolated test copy with the environment above
python -m pytest -q
ruff check --no-cache app config scripts tests alembic
black --check app config scripts tests alembic
python -m pip check
```

`git diff --check` from the actual working tree checks tracked diff whitespace. Also check added Markdown files directly because untracked files are outside that diff. Use the disposable launcher for the supported end-to-end demo and its SQLite/checkpoint verification. Newly rendered visual evidence is pending. [Final demo commands](demo/FINAL_DEMO_RUNBOOK.md)

## Synthetic demonstration outcomes

Shared inputs and measurements for `APP9401`–`APP9403` were INR **350,000** principal, **36** months, INR **85,000** declared monthly income, INR **5,000** existing EMI and **760** supplied credit score. Estimated new EMI was **INR 11,375.86**, total EMI **INR 16,375.86**, and declared DTI **19.27%**. The local Random Forest score was **49.7 / LOW**, initial eligibility **ELIGIBLE** and initial automated recommendation **MANUAL_REVIEW**.

| Case | Initial evidence and result | Observed follow-up |
| --- | --- | --- |
| A · `APP9401` | Four committed documents, CONSISTENT, 34 section-level evidence references, no fraud anomaly, and mandatory review. | Maker self-approval was rejected. The authorized Checker recorded approval and the original `MANUAL_REVIEW` remained. Final loan execution authorization stayed false. |
| B · `APP9402` | Four initial documents, CONFLICT, 35 section-level evidence references. INR 45,000 extracted payslip salary conflicted with INR 85,000 declared income. Stressed DTI was **36.39%**. Initial anomaly `ANOM-INC-001` had MEDIUM severity. | A separately uploaded corrective payslip left the historical discrepancy visible after reprocessing. Authorized reconciliation of `net_salary` made verification CONSISTENT and stressed DTI returned to **19.27%**. Five documents remained, with original payslip bytes and hash preserved. A separate Return to Pending action restored PENDING review, and Checker Start Review recorded IN_REVIEW. |
| C · `APP9403` | Three initial documents, missing bank statement, INCOMPLETE with 29 section-level evidence references and mandatory pending human review. | Supplementary bank statement upload and reprocessing produced four documents, CONSISTENT verification and no remaining omissions. The earlier information request remained in audit history. |

There were **zero external provider calls** in these three cases. Deterministic results, synthetic model inference and attributed human review explain the outcomes. `proof_of_fraud_claimed` and `final_loan_execution_authorized` remained false. [Measurements and methodology](reports/phase-4/phase4a_final_application_acceptance_report.md#measured-deterministic-cases) · [Model metrics](MODEL_AND_METHODOLOGY.md#training-evaluation-and-inference) · [Historical live-provider evidence](PROVIDER_ARCHITECTURE.md#historical-supervised-synthetic-results)

## Audit disposition and coverage limits

Phase 3E-B classified **six resolved**, **two partially resolved** and **eight deferred** findings. These are the recorded Phase 3E-B dispositions, including E-A-16, the documentation drift addressed by Phase 4B. The original register remains unchanged.

- Resolved E-A-01, E-A-02, E-A-03, E-A-04, E-A-11, E-A-14. Upload crash recovery, content integrity, active claim handling, concurrent refresh, training CLI import, and historical enrollment.
- Partially resolved E-A-05 and E-A-07. Case-scoped provider budgets and advisory presentation improved. Generic diagnostic scope and arbitrary-text grounding remain limited.
- Deferred in Phase 3E-B E-A-06, E-A-08, E-A-09, E-A-10, E-A-12, E-A-13, E-A-15 and E-A-16. Abandoned reservations, payload privacy, Groq validation, latency, model evaluation, printed identifier format, connected PDF delivery and documentation drift.

Passing tests establish behavior under the tested fixtures and environment. Complete defect absence, rendered browser layouts, real-data outcomes, process behavior under host power loss, and current provider-wide reliability remain unestablished. Existing screenshots are historical design evidence. **Placeholder slots** for final browser screenshots remain open until genuine, sanitized captures are available. [Audit findings](reports/phase-3e/phase3e_a_comprehensive_technical_audit_report.md) · [Historical dispositions](reports/phase-3e/phase3e_b_final_remediation_report.md#audit-traceability-and-disposition) · [Operating limits](SECURITY_AND_LIMITATIONS.md)

## Phase 5 offline acceptance

The Phase 5 report and QA directory contain the final offline suite, actual local OCR, connected AppTest, process-exit recovery, migration and synthetic demo evidence. Process-local conditional edges are recorded separately from standard branch coverage. [Phase 5 report](reports/phase-5/phase5_exhaustive_verification_and_remediation_report.md) · [Final regression evidence](quality_assurance/FINAL_REGRESSION_REPORT.md)
