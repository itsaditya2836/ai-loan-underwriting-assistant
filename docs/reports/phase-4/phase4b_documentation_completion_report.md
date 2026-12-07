# Phase 4B — Technical documentation completion

**7 December 2026, Asia/Kolkata**

## Outcome

The technical documentation and academic report foundation describe the current connected application, actual LangGraph routing, seven roles, deterministic underwriting, model methodology, advisory providers, document integrity and review boundaries. The technical docs record all three Phase 4A synthetic cases, their measured results and the persistent human-review requirement. Historical provider failures and the unresolved browser gap remain visible.

## Documents updated

| Document | Delivered material |
| --- | --- |
| [README](../../../README.md) | Project overview, roles and stack, isolated setup, configuration and operator links, test evidence and readiness limits. |
| [Architecture](../../architecture/PROJECT_ARCHITECTURE.md) | Connected domain, local compatibility, exact graph as implemented, typed sharing, persistence and migration chain. |
| [Model and methodology](../../MODEL_AND_METHODOLOGY.md) | Synthetic generator and target, fifteen-feature contract, split, imputation and model, recorded metrics and interpretation boundaries. |
| [Testing and evaluation](../../TESTING_AND_EVALUATION.md) | Functional baseline, tests, three measured cases and the prior audit dispositions. |
| [Security and limits](../../SECURITY_AND_LIMITATIONS.md) | Sign-in and atomic rotation, Maker-Checker, dossier recovery, safe rehearsal migration and limitations. |
| [Provider architecture](../../PROVIDER_ARCHITECTURE.md) | Models, pinned profiles and slot selection, structured output, budget controls, and historical successes and failures. |
| [Academic report outline](../../academic/PROJECT_REPORT_OUTLINE.md) | Twenty-two chapter assignments with authored evidence, figures, metrics and open reference needs. |

The [final demo runbook](../../demo/FINAL_DEMO_RUNBOOK.md), executable sources and settings, historical reports, existing screenshots and presentation files were preserved.

## Claim-to-evidence index

| Claim | Owning source | Evidence and qualification |
| --- | --- | --- |
| Connected Streamlit calls FastAPI and LangGraph uses typed shared state | [API client](../../../app/ui/api_client.py) · [Graph](../../../app/orchestration/langgraph_workflow.py) · [Case state](../../../app/schemas/case_state.py) | [Phase 4A acceptance](phase4a_final_application_acceptance_report.md). Local sequential compatibility remains documented. |
| Seven roles, six optional hybrid specialists and no LLM calls from the Central Orchestrator | [Agent identifiers](../../../app/schemas/agent_contracts.py) · [Shared advisory path](../../../app/agents/base.py) · [Graph](../../../app/orchestration/langgraph_workflow.py) | Named roles and exact initial fan-out, join, review routes and supplementary paths are in the [architecture](../../architecture/PROJECT_ARCHITECTURE.md). |
| Standard demo interrupts for review and never authorizes execution | [Start schema](../../../app/api/workflow_schemas.py) · [Workflow coordinator](../../../app/api/workflow_coordinator.py) · [Typed safeguards](../../../app/schemas/case_state.py) | Case A retained `MANUAL_REVIEW` after Checker approval. The explicit no-interrupt option remains an analytical execution choice. |
| Durable upload intent, immutable hashes, atomic refresh and attributed review | [Dossier service](../../../app/document_processing/dossier.py) · [Auth service](../../../app/auth/service.py) · [Reliability regressions](../../../tests/test_phase3e_reliability.py) | [Phase 3E-B](../phase-3e/phase3e_b_final_remediation_report.md) verifies process-level recovery and concurrent rotation. Host power-loss remains unverified. |
| Actual SQL relationships and revision `0007` | [Migrations](../../../alembic/versions) · [Application schema](../../../app/database/schema.py) · [Auth schema](../../../app/auth/models.py) | The migrated disposable SQLite file confirms the three declared foreign keys in the diagram. The checkpoint file contains saver tables. |
| Fifteen model inputs, held-out accuracy 95%, macro-F1 0.9365 | [Feature contract](../../../app/risk/feature_contract.py) · [Model metadata](../../../models/risk_model_metadata.json) · [Model wrapper](../../../app/risk/risk_model.py) | 19 of 20 synthetic holdout cases. Real-world model performance and default calibration remain unverified. |
| Measured synthetic case results | [Demo rehearsal](../../../scripts/demo_cases.py) · [Phase 4A measured cases](phase4a_final_application_acceptance_report.md#measured-deterministic-cases) | Case A was consistent with Checker approval, Case B moved from 19.27% to 36.39% stressed DTI and back after reconciliation, and Case C recovered missing bank evidence. Zero external provider calls in those cases. |
| Provider capability and reliability | [Settings](../../../config/settings.py) · [Manager](../../../app/llm/provider_manager.py) · [Registry](../../../app/llm/model_registry.py) | [Gemini discrepancy pass](../phase-3d/phase3d_c3_live_discrepancy_validation_report.md), [Groq diagnostic failures](../phase-3d/phase3d_d3_groq_request_remediation_report.md), and [mixed live failure](../phase-3d/phase3d_d4_mixed_provider_live_validation_report.md). Historical samples do not form a controlled provider benchmark. |
| Regression and visual coverage | [Phase 4A verification](phase4a_final_application_acceptance_report.md#regression-verification-and-protected-files) · [Browser evidence](phase4a_final_application_acceptance_report.md#browser-ui-and-screenshot-evidence) | Prior executable baseline of 671 passes and 9 skips, lint and SQLite checks. Current visual acceptance and screenshots remain open. |

## Diagrams and consistency checks

Nine maintainable Mermaid diagrams cover the system, workflow, agent communication, SQLite entities, supplementary lifecycle, provider routing, upload recovery, Maker-Checker and refresh rotation. Diagrams remain in the repository documentation. All graph node labels and 21 graph edges matched the builder. Table names and foreign keys were checked against the migrated disposable Phase 4A databases. The local check verified 194 relative links, including section anchors and source references, plus code fences, Mermaid block structure and whitespace across eight Markdown files. No Mermaid renderer was available, so parser-based rendering and diagram images remain unverified.

Documentation checks also reconciled the Phase 4A metrics, model metadata checksum provenance, exact API routes, profile and model distinctions, configuration commands and revision chain. The audit summary retains the historical Phase 3E-B count of six resolved, two partially resolved and eight deferred findings. Phase 4B addresses the deferred documentation drift item without altering the archived disposition record.

Phase 4B changed Markdown only. The 671-test baseline, 9 optional skips, Ruff, Black across 198 files, dependency and runtime SQLite results belong to Phase 4A. The executable regression was not rerun for this documentation-only update. No external LLM requests were made.

## Protected files and repository work

Work began on `main` at `736378940d97f01d93ee9ce9e638799cbafc7aff` with 147 expanded Git status entries and finished with 155, reflecting only the eight intended documentation paths. All 125 protected SHA-256 values matched at capture and completion. Existing development paths and historical evidence were preserved. No original database was migrated, and no repository reset, clean, stash, commit or push took place.

## Remaining evidence and readiness

**GO for academic drafting using the verified technical foundation. NO-GO for a final university submission at this point.** The approved template, required institutional details, reference style and verified academic bibliography are still pending. A genuine current screenshot set and browser visual checks also remain outstanding. Historical UI screenshots are design references only. No final university report, presentation edits or viva preparation was started.
