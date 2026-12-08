# System architecture

## Connected application

Streamlit uses the API client when `API_BASE_URL` is configured. FastAPI owns authentication, authorization, dossier mutations and workflow actions in this path. The local Streamlit mode and sequential `UnderwritingOrchestrator` remain compatibility paths. The connected legacy REST underwriting route delegates new execution to the workflow coordinator and projects compatible results for older views. [Entry point](../../app/main.py) · [API client](../../app/ui/api_client.py) · [Coordinator](../../app/api/workflow_coordinator.py) · [Legacy route](../../app/api/routes/underwriting.py) · [Sequential compatibility code](../../app/orchestration/orchestrator.py)

### 1. High-level system architecture

```mermaid
flowchart LR
    U[Officer, Checker or Administrator] --> UI[Streamlit connected workbench]
    UI -->|Authenticated HTTP| API[FastAPI routes]
    API --> Auth[JWT, RBAC and ownership]
    API --> Upload[Upload and manifest service]
    Upload --> Files[Case PDF store and private staging]
    Upload --> DB[(Application SQLite)]
    API --> WF[LangGraph workflow service]
    WF --> OCR[Local validation, classification, OCR and extraction]
    Files -->|Verified snapshot| OCR
    OCR --> WF
    WF --> Policy[Deterministic calculations, anomaly and eligibility rules]
    WF --> RF[Local Random Forest]
    WF -. Optional specialist advice .-> PM[ProviderManager]
    PM --> DB
    WF --> DB
    WF --> CP[(LangGraph SQLite checkpoints)]
    API --> Review[Authorized human review and audit history]
    Review --> WF
```

The connected demo uses separate application and checkpoint SQLite files. Snapshots and normalized execution rows in the application database serve inspection and audit. The LangGraph saver retains resumable execution state. The stores have distinct transaction boundaries. [Workflow store](../../app/database/workflow_store.py) · [Graph persistence and recovery](../../app/orchestration/langgraph_workflow.py) · [Service and legacy projection](../../app/orchestration/service.py)

## Agent roles and validation boundaries

The **Central Orchestrator** is deterministic and makes **no LLM requests**. It initializes case identity, pins provider routes for the run, coordinates graph execution and checkpoints, and handles review and resume routing. Local document intake uses PDF processing and OCR services. These services are not extra autonomous agent roles. The six specialists share typed input and output contracts. Optional advice uses canonical structured response types, bounded evidence and known evidence identifiers, and carries advisory provenance. Invalid or unavailable advice degrades the advisory path. Missing or conflicting authoritative evidence is reflected in the decision and review requirements. [Contracts](../../app/schemas/agent_contracts.py) · [Case state](../../app/schemas/case_state.py) · [Shared advisory boundary](../../app/agents/base.py)

| Specialist | Inputs and deterministic responsibility | Optional advisory and outputs | Validation and failure behavior |
| --- | --- | --- | --- |
| Extraction Evaluation | Intake evidence, extraction statuses, confidence and conflicts. Evaluates coverage, ambiguity and missing requirements. | Summarizes quality and follow-up. Emits extraction findings with provenance. | Suspect fields and missing evidence remain visible. Unavailable advice leaves local findings usable. [Source](../../app/agents/extraction_eval_agent.py) |
| Verification | Declared profile and documentary fields. Compares values and tracks discrepancies and authorized verification status. | Can contextualize follow-up. Emits verification findings, evidence and unresolved questions. | Source agreement is distinct from authorized human verification. Missing or conflicting evidence stays visible. [Source](../../app/agents/verification_agent.py) |
| Fraud Investigation | Applicant/document context and deterministic anomaly rules. | Can offer an investigative interpretation and follow-up. Emits anomaly findings and severity. | Advice cannot set deterministic severity or assert fraud proof. [Source](../../app/agents/fraud_agent.py) |
| Financial Analysis | Declared income, liabilities, request terms and source-linked income evidence. Computes amortized EMI, DTI, cash-flow and stressed scenarios. | Can summarize documented concerns. Emits typed financial state and separately attributed advice. | Advice cannot change calculated values. Missing, ambiguous and conflicting inputs remain explicit. [Source](../../app/agents/financial_agent.py) |
| Credit Risk Assessment | Typed applicant and financial features. Runs local Random Forest scoring, with guarded fallback/degraded handling. | Can summarize factors for review. Emits class, score, features used and advisory provenance. | The feature contract governs scoring. Advice cannot overwrite the score or prove individual causality. [Source](../../app/agents/risk_agent.py) |
| Underwriting Decision | Verified specialist state, eligibility policy and evidence. Applies deterministic precedence and assembles the recommendation and review requirements. | Can summarize the review rationale. Outputs recommendation and typed decision state. | Failed or unresolved authoritative evidence can require review. Advice cannot authorize execution or replace policy. [Source](../../app/agents/decision_agent.py) |

Connected underwriting screens the applicant profile separately from the dossier. Profile eligibility uses existing monthly obligations. Financial analysis DTI includes the proposed installment. Intake records coverage of required document categories and processing results. Decision reconstruction adds critical-field completeness, validated evidence quality and source provenance. The stored decision and connected projections share verification precedence. Active contradictions take priority, followed by unavailable evidence, missing requirements and unverified evidence. Consistency only establishes agreement between available sources. Human verification requires an authorized, attributable review of the current evidence. [Reference parser](../../app/document_processing/applicant_reference.py) · [Shared verification assessment](../../app/document_processing/verification_status.py) · [Manual acceptance remediation](../reports/ui/loan-officer-manual-acceptance-remediation-2026-12-08.md)

### 2. LangGraph workflow

Node names match `_build_graph`. Extraction evaluation routes to all three parallel branches. Its quality tags describe evidence conditions. The join waits for Verification, Fraud Investigation and Financial Analysis before Credit Risk and the Underwriting Decision.

```mermaid
flowchart TD
    Start([START]) --> Init[initialize_case]
    Init --> Intake[document_intake]
    Intake --> Extract[extraction_evaluation]
    Extract --> V[verification]
    Extract --> F[fraud_investigation]
    Extract --> Fin[financial_analysis]
    V --> Join[specialist_join]
    F --> Join
    Fin --> Join
    Join --> Risk[credit_risk]
    Risk --> Decision[underwriting_decision]
    Decision -->|Review interrupt requested and no final action| H[human_review_interrupt]
    Decision -->|Final review action already recorded or interrupt disabled| EndNode[finalize_workflow]
    H -->|Supplementary reprocessing| S[supplementary_intake]
    S --> Extract
    H -->|Authorized conflict reconciliation| Extract
    H -->|Approve| Post[post_review_verification]
    Post --> Decision
    H -->|Start review, return to pending, more evidence or investigation| H
    H -->|Reject or other terminal route| EndNode
    EndNode --> End([END])
```

The standard connected demo uses the interrupt. The public start contract also accepts `interrupt_on_review=false` to finalize analytical execution without pausing. That path does not supply a human decision or remove the typed review requirement. Throughout the workflow, fraud indicators cannot establish fraud and automated decision state cannot authorize loan execution. Recovery can return a paused or completed state, or continue pending work from a verified checkpoint under a workflow claim. [Graph routes](../../app/orchestration/langgraph_workflow.py#L3054) · [Start contract](../../app/api/workflow_schemas.py) · [Workflow routes](../../app/api/routes/workflows.py)

### 3. Agent communication

Agents receive their inputs from shared case state. Parallel specialists write their respective sections and LangGraph joins them. The diagram shows state exchange rather than agent-to-agent messaging.

```mermaid
flowchart LR
    C[Deterministic Central Orchestrator] -->|Identity, route plan and lifecycle| State[Typed case state]
    State <-->|Document quality and provenance| Ext[Extraction Evaluation]
    State <-->|Discrepancies and status| Ver[Verification]
    State <-->|Anomaly indicators| Fraud[Fraud Investigation]
    State <-->|Income and ratios| Fin[Financial Analysis]
    State <-->|Feature vector, class and score| Risk[Credit Risk Assessment]
    State <-->|Eligibility and recommendation| Dec[Underwriting Decision]
    State --> Review[Authorized human review API]
```

## Persistence and migration

The relational diagram is a selected view of the migrated Phase 4A SQLite schema. Solid connections below are declared foreign keys. Other workflow associations use shared identifiers and application checks. The checkpoint tables live in their own database and are addressed by thread metadata. [Application schema](../../app/database/schema.py) · [Runtime workflow schema](../../app/database/workflow_store.py) · [Auth schema](../../app/auth/models.py) · [Dossier schema](../../app/database/dossier_schema.py)

### 4. Database entity relationships

```mermaid
erDiagram
    users ||--o{ refresh_tokens : owns
    underwriting_runs ||--o{ human_review_events : source_run
    document_upload_batches o|--o{ document_dossier_events : batch_reference
    submitted_applications {
        string applicant_id PK
        string submitted_by_user_id
    }
    workflow_threads {
        string thread_id PK
        string application_id
        string latest_run_id
    }
    application_documents {
        string document_record_id PK
        string application_id
        string filename
        string sha256
    }
    case_state_snapshots {
        string snapshot_id PK
        string thread_id
        string checkpoint_id
    }
    agent_execution_audit {
        string audit_id PK
        string execution_id
        string application_id
    }
    llm_budget_reservations {
        string reservation_id PK
        string idempotency_key UK
        string application_id
    }
    login_attempts {
        string username
    }
```

- **Application identity and review.** `submitted_applications` stores submitted profiles and ownership. `underwriting_runs` stores run summaries. Append-only `human_review_events` records reviewer, action, reason and status history under a run. `users`, `refresh_tokens` and `login_attempts` hold identity, hashed refresh and sign-in controls.
- **Workflow and budget.** `workflow_threads` tracks active thread, case, latest run and actor. `case_state_snapshots` supports inspection, and append-only `agent_execution_audit` records node execution and attribution. `llm_budget_reservations` uses a unique idempotency key for reserved attempts. `checkpoints` and `writes` are LangGraph saver tables in the observed checkpoint database.
- **Document integrity.** `application_documents` holds unique application/filename pairs, committed hashes, processing state and supersession metadata. `document_upload_batches` records intent and receipt, with a scoped optional idempotency key. Append-only `document_dossier_events` records recovery and enrollment. Original and corrective documents retain separate manifest records.

| Revision | Schema responsibility |
| --- | --- |
| `0001_stage7_initial` | Baseline application, audit, review and authentication schema. |
| `0002_stage8_hardening` | Session version and append-only audit controls. |
| `0003_phase2d_langgraph_persistence` | Workflow threads, snapshots, agent audit and persistent provider reservations. |
| `0004_phase2e_workflow_ownership` | Workflow initiator and ownership metadata. |
| `0005_phase3a_document_lifecycle` | Application document manifest and incorporation metadata. |
| `0006_phase3c_conflict_reconciliation` | Manifest fields supporting supersession and conflict reconciliation. |
| `0007_phase3e_document_recovery` | Durable upload intents and receipts, recovery events and related constraints. |
| `0008_conflict_reconciliation` | Authorized conflict-reconciliation journal, one pending operation per application and a completion checkpoint reference. |

[Migration files](../../alembic/versions) · [Operator migration procedure](../SECURITY_AND_LIMITATIONS.md#migration-and-historical-enrollment)

Ordinary review replay uses the validated reviewer identity saved before dispatch. The recovery endpoint uses a per-thread worker lock and rejects active writers. An aborted linked correction rolls back an uncommitted child checkpoint and its slot. Conflicting or incomplete historical authorization requires an independent operator inspection. [Recovery and historical inspection](../SECURITY_AND_LIMITATIONS.md#workflow-recovery-and-historical-records)

### 5. Supplementary-document lifecycle

```mermaid
flowchart LR
    Pause[Eligible paused case] --> Esc[Checker requests evidence or investigation]
    Esc --> Upload[Officer submits new PDF under distinct name]
    Upload --> Commit[Verify upload and commit manifest with provenance]
    Commit --> Reprocess[Authorized reprocessing or return to pending]
    Reprocess --> Snapshot[Verify evidence snapshot]
    Snapshot --> Graph[Extraction evaluation and affected review workflow]
    Graph --> Conflict{Historical conflict remains?}
    Conflict -->|Yes| Resolve[Checker reconciles named evidence and field]
    Resolve -->|Preserve original and correction| Graph
    Conflict -->|No| Review[Continue authorized human review]
```

Reprocessing records new evidence and does not silently erase earlier disagreements. Authorized reconciliation attributes the actor, reason, affected field and document hashes, retains the original record, and returns through extraction evaluation. Phase 4A required a separate **Return to Pending** action for Case B. [Workflow endpoints](../../app/api/routes/workflows.py) · [Graph](../../app/orchestration/langgraph_workflow.py) · [Measured cases](../TESTING_AND_EVALUATION.md#synthetic-demonstration-outcomes)

For diagram 6, see [provider routing](../PROVIDER_ARCHITECTURE.md#routing-and-credential-boundary). Diagrams 7–9 document [upload and recovery](../SECURITY_AND_LIMITATIONS.md#document-upload-and-recovery), [human review](../SECURITY_AND_LIMITATIONS.md#ownership-and-maker-checker) and [authentication](../SECURITY_AND_LIMITATIONS.md#authentication-and-refresh).
