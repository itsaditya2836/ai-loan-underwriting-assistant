# How Folio works

The detail behind the [README](../README.md): each stage, the agents, the screens, how to run it against your own settings, and the configuration.

## Stages

| Stage | What happens | Code |
| --- | --- | --- |
| Intake | A loan officer enters the declared profile and uploads the PDFs. Each file is hashed at upload and verified again before processing. | `app/ui/`, `app/api/` |
| Document intelligence | PDFs are classified (application, identity proof, salary slip, income statement, bank statement) and read with PyMuPDF, or with Tesseract OCR for scans. Producer, dates and re-save layers are kept as forensic indicators. | `app/document_processing/` |
| Verification | Declared income, EMIs and balances are compared with the documents, with tolerances. Mismatches become tracked discrepancies. | `app/agents/verification_agent.py` |
| Fraud and anomaly | Rule-based anomaly flags (for example `ANOM-INC-001`, `FIN-001`). HIGH and MEDIUM flags block automatic approval. | `app/fraud/`, `app/agents/fraud_agent.py` |
| Financial analysis | EMI, debt-to-income and post-loan FOIR, on both the declared and the documentary figures. | `app/agents/financial_agent.py` |
| Policy | 12 eligibility rules, evaluated on both bases. | `app/eligibility/` |
| Credit risk | A Random Forest (`risk_model_rf_v2`) over a fixed 15-feature contract. Its SHA-256 is checked before it loads. | `app/risk/`, `models/` |
| Recommendation | Eligibility, evidence, risk and flags combine into APPROVE, REJECT or MANUAL_REVIEW, with reason codes. The recommendation is advisory. | `app/decision/` |
| Human review | The workflow pauses for an underwriter. Maker-Checker separation stops the submitter from deciding their own case. Every action is attributed and audited. | `app/review/`, `app/orchestration/` |

## Agents

The Central Orchestrator is deterministic and makes no LLM calls. The six specialists are hybrid: rules and models decide, and an optional LLM adds a bounded interpretation that is labelled as unverified. LLM text cannot change a score, a rule result or the recommendation.

| Agent | Role |
| --- | --- |
| Central Orchestrator | Initializes the case, pins routes, runs the graph edges, and manages checkpoints and the review interrupt. |
| Extraction Evaluation | Scores extraction quality, missing fields, ambiguity and evidence gaps. |
| Verification | Compares declared and documentary evidence and tracks discrepancies. |
| Fraud Investigation | Applies anomaly rules and proposes follow-up questions. |
| Financial Analysis | Computes obligations, EMI, DTI and documentary income stress. |
| Credit Risk Assessment | Enforces the feature contract and returns the model score and class. |
| Underwriting Decision | Combines everything into a reviewable recommendation and an AI case summary. |

LLM advice goes through a provider manager (Groq `openai/gpt-oss-20b`, Gemini `gemini-3.1-flash-lite`) with per-case budgets. Both providers are off by default. [Provider architecture](PROVIDER_ARCHITECTURE.md)

## Human review actions

| Action | Where the workflow goes next |
| --- | --- |
| `START_REVIEW`, `REQUEST_ADDITIONAL_INFO`, `RETURN_FOR_INVESTIGATION`, `RETURN_TO_PENDING` | Stays paused at human review. |
| `APPROVE` | Post-review verification, then the decision is finalized. |
| `REJECT` | Finalized. |
| New documents uploaded | Supplementary intake, then the analysis runs again from extraction evaluation. |
| Conflict resolved | The analysis runs again from extraction evaluation. |

## Screens

Opening the workbench shows the [landing page](../landing/README.md) first. **Launch application** opens the sign-in card. There are four roles (`LOAN_OFFICER`, `UNDERWRITER`, `SUPERVISOR`, `ADMINISTRATOR`), and each one sees only the pages its permissions allow.

| Overview | Documents | Agent analysis |
| --- | --- | --- |
| ![Overview](../landing/assets/screens/overview.webp) | ![Documents](../landing/assets/screens/documents.webp) | ![Agent analysis](../landing/assets/screens/analysis.webp) |
| **Applicant intake** | **Review queue** | **Workflow and audit** |
| ![Intake](../landing/assets/screens/intake.webp) | ![Review queue](../landing/assets/screens/review.webp) | ![Workflow and audit](../landing/assets/screens/audit.webp) |

## Running against your own settings

Copy `.env.example` to `.env` and edit it. Then apply the migrations, create local accounts, and start both services:

```sh
.venv/bin/alembic upgrade head
ALLOW_DEMO_SEED=true DEMO_ADMIN_PASSWORD='…' DEMO_OFFICER_PASSWORD='…' \
DEMO_UNDERWRITER_PASSWORD='…' DEMO_SUPERVISOR_PASSWORD='…' \
.venv/bin/python scripts/seed_demo_users.py --confirm-local-demo
.venv/bin/uvicorn app.api.main:app --port 8001
API_BASE_URL=http://127.0.0.1:8001 .venv/bin/streamlit run app/main.py --server.port 8502
```

The API also serves the landing page by itself at `http://127.0.0.1:8001/`, which redirects to `/landing/`.

For the offline demo, `synthetic_demo.py cases "$DEMO_DIR"` runs three synthetic cases (complete, discrepant and incomplete) against the live services. `synthetic_demo.py verify "$DEMO_DIR"` checks the migrated database and the checkpoint store. If the default ports are taken, use `--api-port` (any command) and `--ui-port` (frontend).

## Configuration

| Setting | Purpose |
| --- | --- |
| `DATABASE_URL`, `LANGGRAPH_CHECKPOINT_DB_PATH`, `DOCUMENTS_BASE_DIR` | Where cases, checkpoints and uploaded PDFs are stored. |
| `API_BASE_URL`, `STREAMLIT_AUTH_REQUIRED`, `JWT_SECRET_KEY` | Connect the workbench to the API and require sign-in. |
| `STREAMLIT_LANDING_FIRST` | Show the landing page before sign-in (default `true`). |
| `WORKBENCH_URL` | Where the landing page served by the API sends **Launch application**. |
| `GEMINI_ENABLED`, `GROQ_ENABLED`, `LLM_PROVIDER_PROFILE`, `DEFAULT_LLM_PROVIDER` | Optional LLM advice. Off by default. |

`.env.example` lists every setting with its default.

## Code map

| Path | Contents |
| --- | --- |
| `app/api/`, `app/auth/` | FastAPI routes, JWT sign-in with refresh rotation, RBAC and ownership checks |
| `app/orchestration/`, `app/agents/`, `app/schemas/` | LangGraph workflow, agents and the Pydantic case state |
| `app/document_processing/` | PDF classification, text extraction, OCR and dossier integrity |
| `app/eligibility/`, `app/fraud/`, `app/risk/`, `app/decision/` | Policy rules, anomaly rules, risk model and recommendation logic |
| `app/review/`, `app/database/`, `alembic/` | Human review, storage and the 8 schema migrations |
| `app/llm/` | Provider manager, prompts, budgets and grounding checks |
| `app/main.py`, `app/ui/` | Earlier Streamlit interface |

[Academic report outline](academic/PROJECT_REPORT_OUTLINE.md) · [Phase reports](reports/README.md) · [Stage history](stages/README.md) · [Quality assurance](quality_assurance/PROGRESS.md)
