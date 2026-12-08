# Offline line and conditional-edge coverage

> Historical record. The counts below are those of the date they were recorded. Current figures: [docs/STATUS.md](../STATUS.md).

Both collections used the project’s Python 3.14 virtual environment and a network-blocked disposable source copy. Neither coverage.py nor pytest-cov was available in that environment. A temporary Python 3.14 `sys.monitoring` runner collected executed source lines and left and right edges of compiled conditional jumps and FOR_ITER. Source totals come from the same CPython version’s compiled executable instructions. These metrics are specific to this run and renderer. They exclude exception-table edges, subprocess execution, tests, dependencies and live provider tests. Unmatched observed conditional edges were omitted from the ratio.

| Run | Tests | Measured modules | Lines observed | Conditional edges observed |
| --- | --- | --- | --- | --- |
| Before continuation | 679 passed, 9 skipped | 156 | 34,253/43,520 (78.71%) | 11,296/20,424 (55.31%) |
| After continuation | 701 passed, 9 skipped | 159 | 34,706/43,982 (78.91%) | 11,518/20,672 (55.72%) |

The original Phase 5 baseline was 76.71% line and 54.89% conditional-edge coverage across 155 modules, with 671 passed and 9 skipped.

Process-local collection understates script and migration behavior verified in separate commands. Branches exercised only during child processes or real HTTP service processes may also be absent. One observed baseline condition was outside the static opcode denominator.

Public callable candidates below are inferred from compiled function or method bodies without an observed body line. This is a triage list. Shared source lines, decorator and generator execution semantics limit attribution. Runtime package import or a covered line gives no proof of independently validated behavior.

## Critical subsystem targets

| Subsystem | Measured files | Final lines | Final conditional edges |
| --- | --- | --- | --- |
| Authentication | 6 | 780/848 (91.98%) | 147/322 (45.65%) |
| Workflow and review | 11 | 7,022/8,308 (84.52%) | 2,963/4,816 (61.52%) |
| Document integrity | 9 | 3,574/4,252 (84.05%) | 1,187/1,928 (61.57%) |
| Finances, deterministic eligibility and risk | 12 | 2,228/2,563 (86.93%) | 616/950 (64.84%) |
| Providers and budgets | 12 | 1,760/2,107 (83.53%) | 582/936 (62.18%) |
| Application storage | 12 | 2,717/3,153 (86.17%) | 711/1,270 (55.98%) |
| Streamlit and compatibility | 12 | 6,242/8,599 (72.59%) | 2,648/5,212 (50.81%) |
| Executable utilities | 17 | 1,800/4,761 (37.81%) | 283/1,608 (17.60%) |
| Migration implementation | 9 | 343/408 (84.07%) | 102/210 (48.57%) |

The project targets 90% line and 85% branch coverage in critical modules. The final aggregate is below both targets. The continuation exercised reconciliation faults, an exact DTI threshold, rotated PDFs and Streamlit recovery. Remaining high-value gaps include ownership and assignment combinations, other document I/O failures, more policy boundaries and browser-rendered interactions. Add behavior checks before chasing numeric thresholds.

## Modules with no observed executable lines in the suite process

- `app/processing/__init__.py`
- `app/processing/document_package.py`
- `app/processing/extractor.py`
- `app/processing/ocr.py`
- `app/processing/pdf_reader.py`
- `frontend/streamlit_app.py`
- `scripts/demo_cases.py`
- `scripts/evaluate_anomaly_detection.py`
- `scripts/evaluate_decisions.py`
- `scripts/evaluate_eligibility.py`
- `scripts/evaluate_end_to_end.py`
- `scripts/evaluate_extraction.py`
- `scripts/evaluate_orchestrator.py`
- `scripts/evaluate_risk_model.py`
- `scripts/migrate_sqlite_to_postgres.py`
- `scripts/seed_demo_users.py`
- `scripts/synthetic_demo.py`

## Per-module comparison

| Module | Initial lines | Final lines | Initial conditional edges | Final conditional edges | Unobserved callable candidates (final) |
| --- | --- | --- | --- | --- | --- |
| alembic/env.py | 47/48 (97.92%) | 47/48 (97.92%) | 7/22 (31.82%) | 9/22 (40.91%) | — |
| alembic/versions/0001_stage7_initial_schema.py | 41/69 (59.42%) | 41/69 (59.42%) | 9/26 (34.62%) | 9/26 (34.62%) | downgrade:97 |
| alembic/versions/0002_stage8_hardening.py | 26/39 (66.67%) | 26/39 (66.67%) | 9/24 (37.50%) | 9/24 (37.50%) | downgrade:78 |
| alembic/versions/0003_phase2d_langgraph_persistence.py | 29/42 (69.05%) | 29/42 (69.05%) | 8/26 (30.77%) | 8/26 (30.77%) | downgrade:69 |
| alembic/versions/0004_phase2e_workflow_ownership.py | 51/54 (94.44%) | 51/54 (94.44%) | 26/38 (68.42%) | 26/38 (68.42%) | — |
| alembic/versions/0005_phase3a_document_lifecycle.py | 69/70 (98.57%) | 69/70 (98.57%) | 13/24 (54.17%) | 13/24 (54.17%) | — |
| alembic/versions/0006_phase3c_conflict_reconciliation.py | 44/47 (93.62%) | 44/47 (93.62%) | 18/30 (60.00%) | 18/30 (60.00%) | — |
| alembic/versions/0007_phase3e_document_recovery.py | 17/19 (89.47%) | 17/19 (89.47%) | 3/8 (37.50%) | 3/8 (37.50%) | — |
| alembic/versions/0008_conflict_reconciliation.py | — | 19/20 (95.00%) | — | 7/12 (58.33%) | — |
| app/__init__.py | 2/2 (100.00%) | 2/2 (100.00%) | — | — | — |
| app/agents/__init__.py | 11/11 (100.00%) | 11/11 (100.00%) | — | — | — |
| app/agents/base.py | 425/501 (84.83%) | 425/501 (84.83%) | 226/366 (61.75%) | 226/366 (61.75%) | BaseHybridAgent.build_input_contract:106, BaseHybridAgent.run:110, BaseHybridAgent.apply_to_state:114 |
| app/agents/decision_agent.py | 587/659 (89.07%) | 587/659 (89.07%) | 196/302 (64.90%) | 196/302 (64.90%) | — |
| app/agents/document_agent.py | 82/116 (70.69%) | 82/116 (70.69%) | 33/68 (48.53%) | 33/68 (48.53%) | — |
| app/agents/eligibility_agent.py | 19/21 (90.48%) | 19/21 (90.48%) | 1/6 (16.67%) | 1/6 (16.67%) | — |
| app/agents/extraction_eval_agent.py | 337/367 (91.83%) | 337/367 (91.83%) | 103/138 (74.64%) | 103/138 (74.64%) | — |
| app/agents/financial_agent.py | 763/842 (90.62%) | 763/842 (90.62%) | 225/296 (76.01%) | 225/296 (76.01%) | — |
| app/agents/fraud_agent.py | 252/269 (93.68%) | 252/269 (93.68%) | 46/72 (63.89%) | 46/72 (63.89%) | — |
| app/agents/orchestrator.py | 41/66 (62.12%) | 41/66 (62.12%) | 3/22 (13.64%) | 3/22 (13.64%) | — |
| app/agents/risk_agent.py | 317/357 (88.80%) | 317/357 (88.80%) | 87/132 (65.91%) | 87/132 (65.91%) | — |
| app/agents/verification_agent.py | 835/914 (91.36%) | 835/914 (91.36%) | 333/436 (76.38%) | 333/436 (76.38%) | — |
| app/api/__init__.py | 1/1 (100.00%) | 1/1 (100.00%) | — | — | — |
| app/api/dependencies.py | 80/89 (89.89%) | 80/89 (89.89%) | 31/58 (53.45%) | 31/58 (53.45%) | — |
| app/api/main.py | 90/92 (97.83%) | 90/92 (97.83%) | 16/28 (57.14%) | 16/28 (57.14%) | — |
| app/api/routes/__init__.py | 1/1 (100.00%) | 1/1 (100.00%) | — | — | — |
| app/api/routes/applicants.py | 140/161 (86.96%) | 140/161 (86.96%) | 34/58 (58.62%) | 35/58 (60.34%) | — |
| app/api/routes/audit.py | 93/93 (100.00%) | 93/93 (100.00%) | 23/30 (76.67%) | 23/30 (76.67%) | — |
| app/api/routes/auth.py | 36/40 (90.00%) | 36/40 (90.00%) | 6/14 (42.86%) | 6/14 (42.86%) | — |
| app/api/routes/documents.py | 556/661 (84.11%) | 565/673 (83.95%) | 206/354 (58.19%) | 210/358 (58.66%) | — |
| app/api/routes/integrations.py | 14/14 (100.00%) | 14/14 (100.00%) | 1/2 (50.00%) | 1/2 (50.00%) | — |
| app/api/routes/reviews.py | 231/250 (92.40%) | 235/256 (91.80%) | 37/62 (59.68%) | 38/64 (59.38%) | — |
| app/api/routes/underwriting.py | 140/160 (87.50%) | 152/160 (95.00%) | 30/58 (51.72%) | 36/58 (62.07%) | — |
| app/api/routes/users.py | 51/68 (75.00%) | 51/68 (75.00%) | 11/28 (39.29%) | 11/28 (39.29%) | get_user:39, deactivate_user:78 |
| app/api/routes/workflows.py | 162/162 (100.00%) | 162/162 (100.00%) | 12/22 (54.55%) | 12/22 (54.55%) | — |
| app/api/workflow_coordinator.py | 1,597/2,025 (78.86%) | 1,650/2,066 (79.86%) | 763/1,324 (57.63%) | 788/1,338 (58.89%) | — |
| app/api/workflow_schemas.py | 460/472 (97.46%) | 461/473 (97.46%) | 34/70 (48.57%) | 34/70 (48.57%) | — |
| app/auth/__init__.py | 6/6 (100.00%) | 6/6 (100.00%) | — | — | — |
| app/auth/models.py | 158/164 (96.34%) | 158/164 (96.34%) | 7/16 (43.75%) | 7/16 (43.75%) | — |
| app/auth/permissions.py | 82/85 (96.47%) | 82/85 (96.47%) | 11/20 (55.00%) | 11/20 (55.00%) | — |
| app/auth/security.py | 77/90 (85.56%) | 77/90 (85.56%) | 9/32 (28.12%) | 9/32 (28.12%) | — |
| app/auth/service.py | 377/414 (91.06%) | 377/414 (91.06%) | 89/196 (45.41%) | 89/196 (45.41%) | — |
| app/database/__init__.py | 58/58 (100.00%) | 58/58 (100.00%) | — | — | — |
| app/database/applications.py | 299/360 (83.06%) | 299/360 (83.06%) | 75/146 (51.37%) | 75/146 (51.37%) | — |
| app/database/audit.py | 564/631 (89.38%) | 564/631 (89.38%) | 208/294 (70.75%) | 208/294 (70.75%) | — |
| app/database/db.py | 55/67 (82.09%) | 55/67 (82.09%) | 12/32 (37.50%) | 12/32 (37.50%) | — |
| app/database/dossier_schema.py | 2/2 (100.00%) | 2/2 (100.00%) | — | — | — |
| app/database/engine.py | 53/62 (85.48%) | 53/62 (85.48%) | 12/38 (31.58%) | 12/38 (31.58%) | get_dialect_name:84, is_sqlite:90, is_postgresql:95, db_transaction:100 |
| app/database/migration.py | 54/63 (85.71%) | 54/63 (85.71%) | 21/32 (65.62%) | 21/32 (65.62%) | — |
| app/database/reconciliation_schema.py | — | 2/2 (100.00%) | — | — | — |
| app/database/reconciliation_store.py | — | 165/184 (89.67%) | — | 39/76 (51.32%) | — |
| app/database/reviews.py | 229/260 (88.08%) | 229/260 (88.08%) | 74/128 (57.81%) | 74/128 (57.81%) | — |
| app/database/schema.py | 202/202 (100.00%) | 202/202 (100.00%) | — | — | — |
| app/database/workflow_store.py | 992/1,215 (81.65%) | 1,034/1,262 (81.93%) | 251/498 (50.40%) | 270/524 (51.53%) | release_linked_correction_slot:1408 |
| app/decision/__init__.py | 6/6 (100.00%) | 6/6 (100.00%) | — | — | — |
| app/decision/decision_agent.py | 176/206 (85.44%) | 176/206 (85.44%) | 75/94 (79.79%) | 75/94 (79.79%) | — |
| app/decision/policy.py | 114/114 (100.00%) | 114/114 (100.00%) | 2/8 (25.00%) | 2/8 (25.00%) | — |
| app/decision/reasoning.py | 34/46 (73.91%) | 34/46 (73.91%) | 15/22 (68.18%) | 15/22 (68.18%) | — |
| app/decision/rules.py | 627/651 (96.31%) | 627/651 (96.31%) | 266/346 (76.88%) | 266/346 (76.88%) | — |
| app/document_processing/__init__.py | 7/7 (100.00%) | 7/7 (100.00%) | — | — | — |
| app/document_processing/document_package.py | 727/859 (84.63%) | 727/859 (84.63%) | 296/420 (70.48%) | 296/420 (70.48%) | — |
| app/document_processing/dossier.py | 246/306 (80.39%) | 252/315 (80.00%) | 100/184 (54.35%) | 103/188 (54.79%) | — |
| app/document_processing/extractor.py | 1,224/1,340 (91.34%) | 1,224/1,340 (91.34%) | 291/414 (70.29%) | 305/414 (73.67%) | — |
| app/document_processing/ocr.py | 269/353 (76.20%) | 269/353 (76.20%) | 92/192 (47.92%) | 92/192 (47.92%) | OCRProcessor.ocr_page:393 |
| app/document_processing/pdf_reader.py | 172/238 (72.27%) | 172/238 (72.27%) | 29/74 (39.19%) | 29/74 (39.19%) | PDFReader.render_page_image:266 |
| app/document_processing/security.py | 214/252 (84.92%) | 214/252 (84.92%) | 85/154 (55.19%) | 85/154 (55.19%) | compute_bytes_sha256:245 |
| app/document_processing/validation.py | 144/215 (66.98%) | 144/215 (66.98%) | 67/128 (52.34%) | 67/128 (52.34%) | — |
| app/eligibility/__init__.py | 5/5 (100.00%) | 5/5 (100.00%) | — | — | — |
| app/eligibility/evaluator.py | 312/343 (90.96%) | 312/343 (90.96%) | 109/176 (61.93%) | 109/176 (61.93%) | — |
| app/eligibility/policy.py | 61/61 (100.00%) | 61/61 (100.00%) | 2/4 (50.00%) | 2/4 (50.00%) | — |
| app/eligibility/rules.py | 394/534 (73.78%) | 394/534 (73.78%) | 71/112 (63.39%) | 71/112 (63.39%) | — |
| app/fraud/__init__.py | 6/6 (100.00%) | 6/6 (100.00%) | — | — | — |
| app/fraud/anomaly_detection.py | 20/27 (74.07%) | 20/27 (74.07%) | 2/10 (20.00%) | 2/10 (20.00%) | — |
| app/fraud/detectors.py | 471/548 (85.95%) | 471/548 (85.95%) | 217/316 (68.67%) | 217/316 (68.67%) | — |
| app/fraud/rules.py | 63/64 (98.44%) | 63/64 (98.44%) | 15/24 (62.50%) | 15/24 (62.50%) | — |
| app/fraud/scoring.py | 40/48 (83.33%) | 40/48 (83.33%) | 23/30 (76.67%) | 23/30 (76.67%) | — |
| app/integrations/__init__.py | 8/8 (100.00%) | 8/8 (100.00%) | — | — | — |
| app/integrations/base.py | 40/40 (100.00%) | 40/40 (100.00%) | 0/2 (0.00%) | 0/2 (0.00%) | ExternalServiceAdapter.health_check:55 |
| app/integrations/credit_bureau.py | 29/29 (100.00%) | 29/29 (100.00%) | 0/6 (0.00%) | 0/6 (0.00%) | CreditBureauProvider.fetch_credit_report:21 |
| app/integrations/kyc_provider.py | 33/41 (80.49%) | 33/41 (80.49%) | 0/6 (0.00%) | 0/6 (0.00%) | KYCVerificationProvider.verify_identity:22 |
| app/integrations/llm_provider.py | 103/120 (85.83%) | 103/120 (85.83%) | 22/48 (45.83%) | 22/48 (45.83%) | LLMReasoningProvider.summarize_case:25, DisabledLocalLLMProvider.health_check:33 |
| app/integrations/registry.py | 23/23 (100.00%) | 23/23 (100.00%) | 5/12 (41.67%) | 5/12 (41.67%) | — |
| app/integrations/webhook.py | 32/38 (84.21%) | 32/38 (84.21%) | 0/6 (0.00%) | 0/6 (0.00%) | AuditWebhookPublisher.publish_event:25 |
| app/llm/__init__.py | 10/10 (100.00%) | 10/10 (100.00%) | — | — | — |
| app/llm/base.py | 135/166 (81.33%) | 135/166 (81.33%) | 50/82 (60.98%) | 50/82 (60.98%) | BaseLLMProvider.health_check:98, BaseLLMProvider.validate_no_secret_leak:226 |
| app/llm/exceptions.py | 196/237 (82.70%) | 196/237 (82.70%) | 14/48 (29.17%) | 14/48 (29.17%) | — |
| app/llm/gemini_provider.py | 145/197 (73.60%) | 145/197 (73.60%) | 55/96 (57.29%) | 55/96 (57.29%) | — |
| app/llm/grok_provider.py | 7/7 (100.00%) | 7/7 (100.00%) | 0/2 (0.00%) | 0/2 (0.00%) | — |
| app/llm/groq_errors.py | 86/90 (95.56%) | 86/90 (95.56%) | 49/58 (84.48%) | 49/58 (84.48%) | — |
| app/llm/groq_provider.py | 184/231 (79.65%) | 184/231 (79.65%) | 63/112 (56.25%) | 63/112 (56.25%) | — |
| app/llm/groq_schema.py | 54/60 (90.00%) | 54/60 (90.00%) | 41/56 (73.21%) | 41/56 (73.21%) | — |
| app/llm/model_registry.py | 132/140 (94.29%) | 132/140 (94.29%) | 38/60 (63.33%) | 38/60 (63.33%) | — |
| app/llm/provider_manager.py | 633/785 (80.64%) | 633/785 (80.64%) | 271/406 (66.75%) | 271/406 (66.75%) | — |
| app/llm/schemas.py | 137/137 (100.00%) | 137/137 (100.00%) | — | — | — |
| app/llm/telemetry.py | 41/47 (87.23%) | 41/47 (87.23%) | 1/16 (6.25%) | 1/16 (6.25%) | LLMTelemetryRecorder.clear:69 |
| app/main.py | 24/25 (96.00%) | 24/25 (96.00%) | 2/6 (33.33%) | 2/6 (33.33%) | — |
| app/orchestration/__init__.py | 31/37 (83.78%) | 31/37 (83.78%) | 6/10 (60.00%) | 6/10 (60.00%) | — |
| app/orchestration/consistency.py | 273/314 (86.94%) | 273/314 (86.94%) | 204/276 (73.91%) | 204/276 (73.91%) | — |
| app/orchestration/errors.py | 11/17 (64.71%) | 11/17 (64.71%) | 0/4 (0.00%) | 0/4 (0.00%) | — |
| app/orchestration/langgraph_state.py | 290/312 (92.95%) | 290/312 (92.95%) | 122/180 (67.78%) | 122/180 (67.78%) | — |
| app/orchestration/langgraph_workflow.py | 2,684/3,067 (87.51%) | 2,772/3,174 (87.33%) | 993/1,636 (60.70%) | 1,056/1,726 (61.18%) | LangGraphUnderwritingOrchestrator.documents_dir:271 |
| app/orchestration/legacy_projection.py | 620/709 (87.45%) | 620/709 (87.45%) | 306/454 (67.40%) | 307/454 (67.62%) | — |
| app/orchestration/orchestrator.py | 468/539 (86.83%) | 468/539 (86.83%) | 131/200 (65.50%) | 131/200 (65.50%) | UnderwritingOrchestrator.run:577 |
| app/orchestration/service.py | 437/590 (74.07%) | 453/595 (76.13%) | 114/310 (36.77%) | 123/312 (39.42%) | — |
| app/processing/__init__.py | 0/6 (0.00%) | 0/6 (0.00%) | — | — | — |
| app/processing/document_package.py | 0/3 (0.00%) | 0/3 (0.00%) | — | — | — |
| app/processing/extractor.py | 0/3 (0.00%) | 0/3 (0.00%) | — | — | — |
| app/processing/ocr.py | 0/3 (0.00%) | 0/3 (0.00%) | — | — | — |
| app/processing/pdf_reader.py | 0/3 (0.00%) | 0/3 (0.00%) | — | — | — |
| app/review/__init__.py | 3/3 (100.00%) | 3/3 (100.00%) | — | — | — |
| app/review/service.py | 451/542 (83.21%) | 451/542 (83.21%) | 226/316 (71.52%) | 226/316 (71.52%) | — |
| app/risk/__init__.py | 7/7 (100.00%) | 7/7 (100.00%) | — | — | — |
| app/risk/contract_version.py | 2/2 (100.00%) | 2/2 (100.00%) | — | — | — |
| app/risk/feature_contract.py | 379/422 (89.81%) | 379/422 (89.81%) | 86/158 (54.43%) | 86/158 (54.43%) | — |
| app/risk/features.py | 9/12 (75.00%) | 9/12 (75.00%) | 0/4 (0.00%) | 0/4 (0.00%) | get_feature_names:23 |
| app/risk/risk_model.py | 122/145 (84.14%) | 122/145 (84.14%) | 27/60 (45.00%) | 27/60 (45.00%) | — |
| app/risk/rules.py | 109/113 (96.46%) | 109/113 (96.46%) | 62/84 (73.81%) | 62/84 (73.81%) | — |
| app/risk/scoring.py | 65/77 (84.42%) | 65/77 (84.42%) | 34/56 (60.71%) | 34/56 (60.71%) | — |
| app/schemas/__init__.py | 73/73 (100.00%) | 73/73 (100.00%) | — | — | — |
| app/schemas/agent_contracts.py | 144/148 (97.30%) | 144/148 (97.30%) | 22/34 (64.71%) | 22/34 (64.71%) | — |
| app/schemas/anomaly.py | 92/97 (94.85%) | 92/97 (94.85%) | 33/44 (75.00%) | 33/44 (75.00%) | — |
| app/schemas/applicant.py | 432/436 (99.08%) | 432/436 (99.08%) | 72/86 (83.72%) | 72/86 (83.72%) | — |
| app/schemas/case_state.py | 528/568 (92.96%) | 528/568 (92.96%) | 100/152 (65.79%) | 100/152 (65.79%) | LoanCaseState.from_json_dict:622 |
| app/schemas/decision.py | 129/135 (95.56%) | 129/135 (95.56%) | 29/44 (65.91%) | 29/44 (65.91%) | — |
| app/schemas/persistence.py | 85/85 (100.00%) | 85/85 (100.00%) | — | — | — |
| app/schemas/provenance.py | 104/108 (96.30%) | 104/108 (96.30%) | 25/36 (69.44%) | 25/36 (69.44%) | — |
| app/schemas/review.py | 141/145 (97.24%) | 141/145 (97.24%) | 11/18 (61.11%) | 11/18 (61.11%) | — |
| app/schemas/underwriting.py | 119/120 (99.17%) | 119/120 (99.17%) | 18/24 (75.00%) | 18/24 (75.00%) | — |
| app/ui/__init__.py | 3/3 (100.00%) | 3/3 (100.00%) | — | — | — |
| app/ui/api_client.py | 345/444 (77.70%) | 345/444 (77.70%) | 82/208 (39.42%) | 82/208 (39.42%) | UnderwritingApiClient.logout:303, UnderwritingApiClient.resume_thread:410, UnderwritingApiClient.resolve_document_conflict:439, UnderwritingApiClient.list_audit_reviews:538, UnderwritingApiClient.get_audit_trends:568, UnderwritingApiClient.get_integration_statuses:572, UnderwritingApiClient.list_users:576 |
| app/ui/components.py | 619/669 (92.53%) | 619/669 (92.53%) | 219/364 (60.16%) | 222/364 (60.99%) | — |
| app/ui/dashboard.py | 303/357 (84.87%) | 303/357 (84.87%) | 90/170 (52.94%) | 90/170 (52.94%) | — |
| app/ui/services.py | 458/519 (88.25%) | 458/519 (88.25%) | 173/294 (58.84%) | 173/294 (58.84%) | — |
| app/ui/state.py | 315/381 (82.68%) | 315/381 (82.68%) | 149/264 (56.44%) | 149/264 (56.44%) | get_staged_uploads:341, get_workflow_snapshot:444, clear_workflow_cache:459 |
| app/ui/views_intake.py | 747/994 (75.15%) | 747/994 (75.15%) | 260/550 (47.27%) | 260/550 (47.27%) | — |
| app/ui/views_portfolio.py | 1,251/2,080 (60.14%) | 1,252/2,080 (60.19%) | 531/1,272 (41.75%) | 536/1,272 (42.14%) | render_portfolio_view:2542, render_controls_administration_view:2685 |
| app/ui/views_results.py | 1,132/1,609 (70.35%) | 1,132/1,609 (70.35%) | 636/1,108 (57.40%) | 636/1,108 (57.40%) | — |
| app/ui/views_review.py | 1,013/1,406 (72.05%) | 1,044/1,427 (73.16%) | 479/932 (51.39%) | 498/948 (52.53%) | — |
| app/utils/__init__.py | 3/3 (100.00%) | 3/3 (100.00%) | — | — | — |
| app/utils/helpers.py | 20/20 (100.00%) | 20/20 (100.00%) | 1/6 (16.67%) | 1/6 (16.67%) | — |
| config/__init__.py | 3/3 (100.00%) | 3/3 (100.00%) | — | — | — |
| config/settings.py | 198/205 (96.59%) | 198/205 (96.59%) | 86/130 (66.15%) | 86/130 (66.15%) | Settings.is_api_mode_enabled:237 |
| frontend/streamlit_app.py | 0/91 (0.00%) | 0/91 (0.00%) | 0/28 (0.00%) | 0/28 (0.00%) | — |
| scripts/demo_cases.py | 0/349 (0.00%) | 0/349 (0.00%) | 0/130 (0.00%) | 0/130 (0.00%) | write_pdf:25, prepare:32, Rehearsal:112, Rehearsal.call:117, Rehearsal.login:134, Rehearsal.upload:158, Rehearsal.review:178, Rehearsal.run_case:187, Rehearsal.summarize:326, main:382 |
| scripts/evaluate_anomaly_detection.py | 0/203 (0.00%) | 0/203 (0.00%) | 0/96 (0.00%) | 0/96 (0.00%) | evaluate_anomalies:32 |
| scripts/evaluate_decisions.py | 0/216 (0.00%) | 0/216 (0.00%) | 0/70 (0.00%) | 0/70 (0.00%) | evaluate_decisions:32 |
| scripts/evaluate_eligibility.py | 0/210 (0.00%) | 0/210 (0.00%) | 0/74 (0.00%) | 0/74 (0.00%) | evaluate_document_packages:41, evaluate_synthetic_applicants:98, print_evaluation_report:188, main:294 |
| scripts/evaluate_end_to_end.py | 0/242 (0.00%) | 0/242 (0.00%) | 0/116 (0.00%) | 0/116 (0.00%) | run_safety_probes:88, main:192 |
| scripts/evaluate_extraction.py | 0/342 (0.00%) | 0/342 (0.00%) | 0/188 (0.00%) | 0/188 (0.00%) | evaluate_applicant_package:105, run_evaluation:251 |
| scripts/evaluate_orchestrator.py | 0/224 (0.00%) | 0/224 (0.00%) | 0/72 (0.00%) | 0/72 (0.00%) | evaluate_orchestrator:33 |
| scripts/evaluate_risk_model.py | 0/275 (0.00%) | 0/275 (0.00%) | 0/62 (0.00%) | 0/62 (0.00%) | evaluate_models:209 |
| scripts/generate_documents.py | 854/887 (96.28%) | 854/887 (96.28%) | 83/112 (74.11%) | 83/112 (74.11%) | main:1294 |
| scripts/generate_synthetic_dataset.py | 373/396 (94.19%) | 373/396 (94.19%) | 51/70 (72.86%) | 51/70 (72.86%) | main:521 |
| scripts/migrate_sqlite_to_postgres.py | 0/26 (0.00%) | 0/26 (0.00%) | 0/6 (0.00%) | 0/6 (0.00%) | main:20 |
| scripts/reconcile_dossier.py | 117/200 (58.50%) | 121/207 (58.45%) | 46/140 (32.86%) | 47/142 (33.10%) | main:240 |
| scripts/seed_demo_users.py | 0/95 (0.00%) | 0/95 (0.00%) | 0/20 (0.00%) | 0/20 (0.00%) | main:66 |
| scripts/synthetic_demo.py | 0/224 (0.00%) | 0/224 (0.00%) | 0/90 (0.00%) | 0/90 (0.00%) | private_json:67, environment:73, initialize:104, validated_workspace:175, enable_gemini:204, main:220 |
| scripts/synthetic_evaluation.py | 48/49 (97.96%) | 48/49 (97.96%) | 3/8 (37.50%) | 3/8 (37.50%) | — |
| scripts/train_risk_model.py | 307/425 (72.24%) | 307/425 (72.24%) | 49/100 (49.00%) | 49/100 (49.00%) | — |
| scripts/validate_dataset.py | 97/391 (24.81%) | 97/391 (24.81%) | 50/252 (19.84%) | 50/252 (19.84%) | validate_model_artifact_consistency:222, run_validation:270 |

## Remaining-feature continuation

| Run | Measured modules | Lines | Conditional edges |
| --- | --- | --- | --- |
| Previous full run · 701 passed, 9 skipped | 159 | 34,706/43,982 (78.91%) | 11,518/20,672 (55.72%) |
| Latest full run · 727 passed, 9 skipped | 159 | 35,006/44,103 (79.37%) | 11,701/20,766 (56.35%) |

These are comparable process-local Python 3.14 measurements using the existing instrumentation. Per-module changes below show source files where executable lines or observed conditional edges changed. Child-process execution and manual browser acceptance remain outside this measurement.

| Subsystem | Latest lines | Latest conditional edges |
| --- | --- | --- |
| Authentication | 780/848 (91.98%) | 147/322 (45.65%) |
| Workflow and review | 7,082/8,358 (84.73%) | 3,032/4,870 (62.26%) |
| Document integrity | 3,651/4,288 (85.14%) | 1,223/1,938 (63.11%) |
| Finances, eligibility and risk | 2,228/2,563 (86.93%) | 616/950 (64.84%) |
| Providers and budgets | 1,763/2,107 (83.67%) | 583/936 (62.29%) |
| Application storage | 2,733/3,159 (86.51%) | 718/1,272 (56.45%) |
| Streamlit and compatibility | 6,292/8,609 (73.09%) | 2,690/5,228 (51.45%) |
| Utilities and migrations | 2,214/5,171 (42.82%) | 396/1,818 (21.78%) |

Meaningful gaps remain in document-family combinations, post-review workflow exception paths, audit filters, assignment workflow coverage and browser rendering. The critical-module conditional-edge measurements remain below the intended branch coverage target.

| Changed module | Previous lines | Latest lines | Previous conditional edges | Latest conditional edges |
| --- | --- | --- | --- | --- |
| app/agents/base.py | 425/501 (84.83%) | 431/501 (86.03%) | 226/366 (61.75%) | 233/366 (63.66%) |
| app/api/routes/audit.py | 93/93 (100.00%) | 100/100 (100.00%) | 23/30 (76.67%) | 29/38 (76.32%) |
| app/api/routes/reviews.py | 235/256 (91.80%) | 245/266 (92.11%) | 38/64 (59.38%) | 42/68 (61.76%) |
| app/api/workflow_coordinator.py | 1,650/2,066 (79.86%) | 1,686/2,095 (80.48%) | 788/1,338 (58.89%) | 830/1,366 (60.76%) |
| app/database/audit.py | 564/631 (89.38%) | 565/632 (89.40%) | 208/294 (70.75%) | 208/294 (70.75%) |
| app/database/reviews.py | 229/260 (88.08%) | 244/265 (92.08%) | 74/128 (57.81%) | 81/130 (62.31%) |
| app/document_processing/document_package.py | 727/859 (84.63%) | 745/862 (86.43%) | 296/420 (70.48%) | 306/424 (72.17%) |
| app/document_processing/extractor.py | 1,224/1,340 (91.34%) | 1,254/1,368 (91.67%) | 305/414 (73.67%) | 317/416 (76.20%) |
| app/document_processing/security.py | 214/252 (84.92%) | 214/252 (84.92%) | 85/154 (55.19%) | 86/154 (55.84%) |
| app/document_processing/validation.py | 144/215 (66.98%) | 173/220 (78.64%) | 67/128 (52.34%) | 80/132 (60.61%) |
| app/llm/provider_manager.py | 633/785 (80.64%) | 636/785 (81.02%) | 271/406 (66.75%) | 272/406 (67.00%) |
| app/orchestration/langgraph_workflow.py | 2,772/3,174 (87.33%) | 2,791/3,193 (87.41%) | 1,056/1,726 (61.18%) | 1,077/1,750 (61.54%) |
| app/review/service.py | 451/542 (83.21%) | 456/544 (83.82%) | 226/316 (71.52%) | 232/318 (72.96%) |
| app/ui/views_portfolio.py | 1,252/2,080 (60.19%) | 1,254/2,080 (60.29%) | 536/1,272 (42.14%) | 540/1,272 (42.45%) |
| app/ui/views_results.py | 1,132/1,609 (70.35%) | 1,132/1,609 (70.35%) | 636/1,108 (57.40%) | 637/1,108 (57.49%) |
| app/ui/views_review.py | 1,044/1,427 (73.16%) | 1,092/1,437 (75.99%) | 498/948 (52.53%) | 535/964 (55.50%) |
| scripts/seed_demo_users.py | 0/95 (0.00%) | 71/97 (73.20%) | 0/20 (0.00%) | 11/20 (55.00%) |

## Integrated failure-path continuation

| Run | Measured modules | Lines | Conditional edges |
| --- | --- | --- | --- |
| Previous full run · 727 passed, 9 skipped | 159 | 35,006/44,103 (79.37%) | 11,701/20,766 (56.35%) |
| Final run · 750 passed, 9 skipped | 159 | 35,331/44,211 (79.91%) | 11,832/20,828 (56.81%) |

Standard coverage tooling is unavailable in the project virtual environment. The same Python 3.14 process-local instrumentation observes executable lines and conditional edges. It excludes child-process execution and does not measure browser rendering or standard branch coverage.

| Subsystem | Final lines | Final conditional edges |
| --- | --- | --- |
| Authentication | 780/848 (91.98%) | 147/322 (45.65%) |
| Workflow and review | 7,183/8,394 (85.57%) | 3,084/4,902 (62.91%) |
| Document integrity | 3,656/4,288 (85.26%) | 1,229/1,938 (63.42%) |
| Finances, eligibility and risk | 2,245/2,575 (87.18%) | 617/950 (64.95%) |
| Providers and budgets | 1,763/2,107 (83.67%) | 583/936 (62.29%) |
| Application storage | 2,782/3,213 (86.59%) | 731/1,296 (56.40%) |
| Streamlit and compatibility | 6,296/8,609 (73.13%) | 2,694/5,228 (51.53%) |
| Utilities and migrations | 2,338/5,177 (45.16%) | 437/1,824 (23.96%) |

| Selected module | Prior lines | Final lines | Prior conditional edges | Final conditional edges |
| --- | --- | --- | --- | --- |
| `app/agents/financial_agent.py` | 763/842 (90.62%) | 766/845 (90.65%) | 225/296 (76.01%) | 220/292 (75.34%) |
| `app/api/workflow_coordinator.py` | 1,686/2,095 (80.48%) | 1,736/2,112 (82.20%) | 830/1,366 (60.76%) | 859/1,382 (62.16%) |
| `app/database/applications.py` | 299/360 (83.06%) | 308/369 (83.47%) | 75/146 (51.37%) | 78/152 (51.32%) |
| `app/database/workflow_store.py` | 1,034/1,262 (81.93%) | 1,074/1,307 (82.17%) | 270/524 (51.53%) | 280/542 (51.66%) |
| `app/document_processing/ocr.py` | 269/353 (76.20%) | 269/353 (76.20%) | 92/192 (47.92%) | 92/192 (47.92%) |
| `app/llm/provider_manager.py` | 636/785 (81.02%) | 636/785 (81.02%) | 272/406 (67.00%) | 272/406 (67.00%) |
| `app/orchestration/langgraph_workflow.py` | 2,791/3,193 (87.41%) | 2,829/3,210 (88.13%) | 1,077/1,750 (61.54%) | 1,093/1,764 (61.96%) |
| `app/orchestration/service.py` | 453/595 (76.13%) | 466/597 (78.06%) | 123/312 (39.42%) | 130/314 (41.40%) |
| `app/risk/feature_contract.py` | 379/422 (89.81%) | 391/431 (90.72%) | 86/158 (54.43%) | 91/162 (56.17%) |
| `app/risk/risk_model.py` | 122/145 (84.14%) | 124/145 (85.52%) | 27/60 (45.00%) | 28/60 (46.67%) |
| `app/ui/views_results.py` | 1,132/1,609 (70.35%) | 1,134/1,609 (70.48%) | 637/1,108 (57.49%) | 639/1,108 (57.67%) |
| `scripts/synthetic_demo.py` | 0/224 (0.00%) | 124/230 (53.91%) | 0/90 (0.00%) | 41/96 (42.71%) |

Full per-file statistics and unobserved callables are recorded in `/tmp/phase5integrated.hEJLWo/coverage-final.json`. The inventory retains 360 partial dispositions across source and artifacts. The critical conditional-edge targets and the remaining executable combinations are open.

## Recovery and callable continuation

| Full offline run | Modules | Line observations | Conditional edges |
| --- | --- | --- | --- |
| Previous · 750 passed, 9 live skips | 159 | 35,331/44,211 (79.91%) | 11,832/20,828 (56.81%) |
| Current · 780 passed, 9 live skips | 159 | 35,602/44,370 (80.24%) | 11,980/20,934 (57.23%) |

Comparable Python 3.14 process-local measurements were used because the project environment lacks standard coverage tooling. Child-process executions do not contribute to these totals. Conditional-edge coverage does not equal standard branch coverage and the critical targets remain open.

| Subsystem | Prior lines | Current lines | Prior edges | Current edges |
| --- | --- | --- | --- | --- |
| Authentication | 831/916 (90.72%) | 860/925 (92.97%) | 158/350 (45.14%) | 175/354 (49.44%) |
| Workflow and review | 7,183/8,394 (85.57%) | 7,275/8,498 (85.61%) | 3,084/4,902 (62.91%) | 3,134/4,962 (63.16%) |
| Document integrity | 3,656/4,288 (85.26%) | 3,683/4,288 (85.89%) | 1,229/1,938 (63.42%) | 1,237/1,938 (63.83%) |
| Finances, eligibility and risk | 2,245/2,575 (87.18%) | 2,250/2,575 (87.38%) | 617/950 (64.95%) | 621/950 (65.37%) |
| Providers and budgets | 1,763/2,107 (83.67%) | 1,766/2,107 (83.82%) | 583/936 (62.29%) | 584/936 (62.39%) |
| Application storage | 2,782/3,213 (86.59%) | 2,796/3,220 (86.83%) | 731/1,296 (56.40%) | 738/1,300 (56.77%) |
| Streamlit and compatibility | 6,296/8,609 (73.13%) | 6,336/8,648 (73.27%) | 2,694/5,228 (51.53%) | 2,732/5,266 (51.88%) |
| Utilities and migrations | 2,338/5,177 (45.16%) | 2,382/5,177 (46.01%) | 437/1,824 (23.96%) | 453/1,824 (24.84%) |

| Selected module | Prior lines | Current lines | Prior edges | Current edges |
| --- | --- | --- | --- | --- |
| `app/api/routes/users.py` | 51/68 (75.00%) | 72/77 (93.51%) | 11/28 (39.29%) | 19/32 (59.38%) |
| `app/api/workflow_coordinator.py` | 1,736/2,112 (82.20%) | 1,757/2,141 (82.06%) | 859/1,382 (62.16%) | 871/1,402 (62.13%) |
| `app/auth/models.py` | 158/164 (96.34%) | 162/164 (98.78%) | 7/16 (43.75%) | 9/16 (56.25%) |
| `app/auth/service.py` | 377/414 (91.06%) | 381/414 (92.03%) | 89/196 (45.41%) | 96/196 (48.98%) |
| `app/database/engine.py` | 53/62 (85.48%) | 60/62 (96.77%) | 12/38 (31.58%) | 15/38 (39.47%) |
| `app/database/workflow_store.py` | 1,074/1,307 (82.17%) | 1,081/1,314 (82.27%) | 280/542 (51.66%) | 284/546 (52.01%) |
| `app/document_processing/ocr.py` | 269/353 (76.20%) | 273/353 (77.34%) | 92/192 (47.92%) | 93/192 (48.44%) |
| `app/document_processing/pdf_reader.py` | 172/238 (72.27%) | 187/238 (78.57%) | 29/74 (39.19%) | 33/74 (44.59%) |
| `app/document_processing/security.py` | 214/252 (84.92%) | 219/252 (86.90%) | 86/154 (55.84%) | 88/154 (57.14%) |
| `app/integrations/llm_provider.py` | 103/120 (85.83%) | 114/120 (95.00%) | 22/48 (45.83%) | 26/48 (54.17%) |
| `app/llm/telemetry.py` | 41/47 (87.23%) | 44/47 (93.62%) | 1/16 (6.25%) | 2/16 (12.50%) |
| `app/orchestration/langgraph_workflow.py` | 2,829/3,210 (88.13%) | 2,898/3,283 (88.27%) | 1,093/1,764 (61.96%) | 1,131/1,804 (62.69%) |
| `app/orchestration/service.py` | 466/597 (78.06%) | 468/599 (78.13%) | 130/314 (41.40%) | 130/314 (41.40%) |
| `app/risk/features.py` | 9/12 (75.00%) | 10/12 (83.33%) | 0/4 (0.00%) | 0/4 (0.00%) |
| `app/risk/scoring.py` | 65/77 (84.42%) | 69/77 (89.61%) | 34/56 (60.71%) | 38/56 (67.86%) |
| `app/schemas/case_state.py` | 529/568 (93.13%) | 531/568 (93.49%) | 101/152 (66.45%) | 103/152 (67.76%) |
| `app/ui/views_results.py` | 1,134/1,609 (70.48%) | 1,174/1,648 (71.24%) | 639/1,108 (57.67%) | 677/1,146 (59.08%) |
| `scripts/reconcile_dossier.py` | 121/207 (58.45%) | 145/207 (70.05%) | 47/142 (33.10%) | 53/142 (37.32%) |
| `scripts/validate_dataset.py` | 97/391 (24.81%) | 117/391 (29.92%) | 50/252 (19.84%) | 60/252 (23.81%) |

Per-module callable data is in `/tmp/phase5-recovery.fgB3Yn/coverage-accepted.json`. The file inventory identifies remaining source gaps, including unobserved public callables.

## Final offline acceptance coverage

| Run | Measured source modules | Lines | Conditional edges |
| --- | --- | --- | --- |
| Historical · 780 passed, 9 skipped | 159 | 35,602/44,370 (80.24%) | 11,980/20,934 (57.23%) |
| Final · 809 passed, 9 skipped | 159 | 36,111/44,443 (81.25%) | 12,137/21,004 (57.78%) |

Standard branch coverage was unavailable. These are comparable process-local Python 3.14 measurements. Independent worker processes, CLI executions and localhost service runs contribute separate behavioral evidence. The 90% line and 85% standard branch goals remain engineering targets.

| Critical subsystem | Prior lines | Final lines | Prior conditional edges | Final conditional edges |
| --- | --- | --- | --- | --- |
| Authentication and session | 1,450/1,673 (86.67%) | 1,549/1,704 (90.90%) | 389/794 (48.99%) | 426/810 (52.59%) |
| Workflow and review | 7,275/8,498 (85.61%) | 7,325/8,541 (85.76%) | 3,134/4,962 (63.16%) | 3,172/5,008 (63.34%) |
| Document integrity | 3,683/4,288 (85.89%) | 3,696/4,287 (86.21%) | 1,237/1,938 (63.83%) | 1,252/1,946 (64.34%) |
| Financial, decision, anomaly and risk | 3,826/4,291 (89.16%) | 3,867/4,291 (90.12%) | 1,242/1,800 (69.00%) | 1,251/1,800 (69.50%) |
| Provider and local budget | 1,766/2,107 (83.82%) | 1,772/2,107 (84.10%) | 584/936 (62.39%) | 586/936 (62.61%) |
| Persistence | 2,796/3,220 (86.83%) | 2,808/3,220 (87.20%) | 738/1,300 (56.77%) | 745/1,300 (57.31%) |
| Application and utilities | 8,718/13,825 (63.06%) | 9,087/13,856 (65.58%) | 3,185/7,090 (44.92%) | 3,271/7,106 (46.03%) |

| Selected module | Prior lines | Final lines | Prior conditional edges | Final conditional edges |
| --- | --- | --- | --- | --- |
| `app/document_processing/ocr.py` | 273/353 (77.34%) | 270/350 (77.14%) | 93/192 (48.44%) | 95/196 (48.47%) |
| `app/document_processing/validation.py` | 173/220 (78.64%) | 186/222 (83.78%) | 80/132 (60.61%) | 92/136 (67.65%) |
| `app/eligibility/rules.py` | 394/534 (73.78%) | 434/534 (81.27%) | 71/112 (63.39%) | 78/112 (69.64%) |
| `app/fraud/detectors.py` | 490/548 (89.42%) | 491/548 (89.60%) | 223/316 (70.57%) | 225/316 (71.20%) |
| `app/llm/base.py` | 135/166 (81.33%) | 141/166 (84.94%) | 50/82 (60.98%) | 52/82 (63.41%) |
| `app/orchestration/langgraph_workflow.py` | 2,898/3,283 (88.27%) | 2,937/3,326 (88.30%) | 1,131/1,804 (62.69%) | 1,164/1,850 (62.92%) |
| `app/ui/api_client.py` | 347/444 (78.15%) | 391/449 (87.08%) | 84/208 (40.38%) | 95/214 (44.39%) |
| `app/ui/dashboard.py` | 303/357 (84.87%) | 306/357 (85.71%) | 90/170 (52.94%) | 93/170 (54.71%) |
| `app/ui/state.py` | 315/381 (82.68%) | 370/407 (90.91%) | 149/264 (56.44%) | 175/274 (63.87%) |
| `app/ui/views_portfolio.py` | 1,254/2,080 (60.29%) | 1,430/2,080 (68.75%) | 540/1,272 (42.45%) | 586/1,272 (46.07%) |
| `scripts/validate_dataset.py` | 117/391 (29.92%) | 117/391 (29.92%) | 60/252 (23.81%) | 60/252 (23.81%) |

Full per-module data is in `/tmp/phase5-closure.QGCu6I/coverage-closure.json`. The existing inventory accounts for 194 partial files, including 115 measured source modules. Coverage gaps retain the impact assessment in the inventory rather than being treated as implicit passing results.
