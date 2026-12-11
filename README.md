# AI Loan Underwriting Assistant

Decision support for loan underwriters. The assistant reads an applicant's PDF dossier, checks the declared figures against the documents, runs policy, fraud and credit-risk analysis through a LangGraph multi-agent workflow, and hands every case to a human underwriter, who makes and records the decision.

It is an engineering prototype built as an AIML mini project. Every applicant, document and account in it is synthetic.

![Case summary for synthetic applicant APP9605: manual review recommended, credit risk gauge at 51.3 on the documents, policy checks eligible, post-loan FOIR 54.3% against a 60% cap](landing/assets/screens/case.webp)

## What it does

| Stage | What happens | Where |
| --- | --- | --- |
| Intake | A loan officer enters the declared profile and uploads the PDFs. Each file is hashed at upload and verified again before processing. | `app/ui/`, `app/api/` |
| Document intelligence | PDFs are classified (application, identity proof, salary slip, income statement, bank statement) and read with PyMuPDF, or with Tesseract OCR for scans. Producer, dates and re-save layers are kept as forensic indicators. | `app/document_processing/` |
| Verification | Declared income, EMIs and balances are compared with what the documents show, with tolerances. Mismatches become tracked discrepancies. | `app/agents/verification_agent.py` |
| Fraud and anomaly | Rule-based anomaly flags (for example `ANOM-INC-001`, `FIN-001`). HIGH and MEDIUM flags block automatic approval. | `app/fraud/`, `app/agents/fraud_agent.py` |
| Financial analysis | EMI, debt-to-income and post-loan FOIR on both the declared and the documentary figures. | `app/agents/financial_agent.py` |
| Policy | 12 eligibility rules, evaluated on both bases. | `app/eligibility/` |
| Credit risk | A Random Forest (`risk_model_rf_v2`) over a fixed 15-feature contract. Its SHA-256 is checked before it loads. | `app/risk/`, `models/` |
| Recommendation | Eligibility, evidence, risk and flags combine into APPROVE, REJECT or MANUAL_REVIEW, with reason codes. It is advisory. | `app/decision/` |
| Human review | The workflow pauses for an underwriter. Maker-Checker separation stops the submitter from deciding their own case. Every action is attributed and audited. | `app/review/`, `app/orchestration/` |

### The workflow

The Central Orchestrator is deterministic and makes no LLM calls. It runs this LangGraph `StateGraph`, checkpointing each step so a case can pause for review and resume:

```
initialize_case → document_intake → supplementary_intake → extraction_evaluation
  → verification ┐
  → fraud_investigation ├→ specialist_join → credit_risk → underwriting_decision
  → financial_analysis ┘
  → human_review_interrupt → post_review_verification → finalize_workflow
```

Six specialists are hybrid: rules and models decide, and an optional LLM adds a bounded, labelled interpretation. LLM text can never change a score, a rule result or the recommendation.

| Agent | Role |
| --- | --- |
| Central Orchestrator | Initializes the case, pins routes, executes graph edges, manages checkpoints and the review interrupt. |
| Extraction Evaluation | Scores extraction quality, missing fields, ambiguity and evidence gaps. |
| Verification | Compares declared and documentary evidence and tracks discrepancies. |
| Fraud Investigation | Applies anomaly rules and proposes follow-up questions. |
| Financial Analysis | Computes obligations, EMI, DTI and documentary income stress. |
| Credit Risk Assessment | Enforces the feature contract and returns the model score and class. |
| Underwriting Decision | Synthesizes everything into a reviewable recommendation and an AI case summary. |

LLM advice goes through a provider manager (Groq `openai/gpt-oss-20b`, Gemini `gemini-3.1-flash-lite`) with per-case budgets. Both providers are off by default, and the whole system runs offline. [Provider architecture](docs/PROVIDER_ARCHITECTURE.md) · [System architecture and diagrams](docs/architecture/PROJECT_ARCHITECTURE.md)

## Screens

Opening the workbench shows the project landing page first. **Launch application** opens the sign-in card. Four roles sign in: `LOAN_OFFICER`, `UNDERWRITER`, `SUPERVISOR` and `ADMINISTRATOR`, and each sees only the pages its permissions allow.

| Dashboard | Documents | Analysis |
| --- | --- | --- |
| ![Dashboard](landing/assets/screens/overview.webp) | ![Documents](landing/assets/screens/documents.webp) | ![Analysis](landing/assets/screens/analysis.webp) |
| **Applicant intake** | **Review queue** | **Workflow and audit** |
| ![Intake](landing/assets/screens/intake.webp) | ![Review queue](landing/assets/screens/review.webp) | ![Workflow and audit](landing/assets/screens/audit.webp) |

## Run it

Python 3.11 or newer is required. 3.14.6 is the verified version. Install [Tesseract](https://github.com/tesseract-ocr/tesseract) for scanned PDFs; without it, native-text PDFs still work and the OCR tests are skipped.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### Offline demo (recommended)

The demo launcher creates a private workspace with its own database, checkpoint store, document store, accounts and JWT secret. It does not read your `.env` and needs no provider keys.

```sh
DEMO_DIR=$(.venv/bin/python scripts/synthetic_demo.py init)
printf '%s\n' "$DEMO_DIR"
```

In two terminals, with `DEMO_DIR` set to the printed path:

```sh
.venv/bin/python scripts/synthetic_demo.py backend "$DEMO_DIR"
```

```sh
.venv/bin/python scripts/synthetic_demo.py frontend "$DEMO_DIR"
```

Open http://127.0.0.1:18782. Passwords for the generated accounts are in `$DEMO_DIR/demo-passwords.json`. Sign in as `demo_officer` to submit a case and as `demo_underwriter` to review it. The API health check is http://127.0.0.1:18781/api/v1/health.

`synthetic_demo.py cases "$DEMO_DIR"` runs three synthetic cases (complete, discrepant, incomplete) against the live services, and `synthetic_demo.py verify "$DEMO_DIR"` checks the migrated database and checkpoint store. Use `--api-port` (all commands) and `--ui-port` (frontend) if the default ports are taken. [Demo runbook](docs/demo/FINAL_DEMO_RUNBOOK.md)

### Against your own settings

Copy `.env.example` to `.env` and adjust it, then apply migrations, create local accounts and start both services:

```sh
.venv/bin/alembic upgrade head
```

```sh
ALLOW_DEMO_SEED=true DEMO_ADMIN_PASSWORD='…' DEMO_OFFICER_PASSWORD='…' \
DEMO_UNDERWRITER_PASSWORD='…' DEMO_SUPERVISOR_PASSWORD='…' \
.venv/bin/python scripts/seed_demo_users.py --confirm-local-demo
```

```sh
.venv/bin/uvicorn app.api.main:app --port 8001
```

```sh
API_BASE_URL=http://127.0.0.1:8001 .venv/bin/streamlit run app/main.py --server.port 8502
```

The API also serves the landing page on its own at http://127.0.0.1:8001/ (it redirects to `/landing/`).

### Configuration

| Setting | Purpose |
| --- | --- |
| `DATABASE_URL`, `LANGGRAPH_CHECKPOINT_DB_PATH`, `DOCUMENTS_BASE_DIR` | Where cases, checkpoints and uploaded PDFs are stored. |
| `API_BASE_URL`, `STREAMLIT_AUTH_REQUIRED`, `JWT_SECRET_KEY` | Connect the workbench to the API and require sign-in. |
| `STREAMLIT_LANDING_FIRST` | Show the landing page before sign-in (default `true`). |
| `WORKBENCH_URL` | Where the landing page served by the API sends **Launch application**. |
| `GEMINI_ENABLED`, `GROQ_ENABLED`, `LLM_PROVIDER_PROFILE`, `DEFAULT_LLM_PROVIDER` | Optional LLM advice. Off by default. |

`.env.example` lists every setting with its default. Live provider runs are experimental; see [provider validation history](docs/PROVIDER_ARCHITECTURE.md#historical-supervised-synthetic-results).

## Testing

```sh
GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false .venv/bin/pytest -q
```

The offline suite needs no network or keys. CI (`.github/workflows/ci.yml`) runs ruff, black, the model hash check, the Alembic and runtime schema parity check, and the offline suite. Current counts, model metrics and schema state are generated into [docs/STATUS.md](docs/STATUS.md) by `python scripts/project_status.py --run`.

Evaluation scripts in `scripts/` measure extraction, eligibility, anomaly detection, the risk model, decisions and the end-to-end workflow on synthetic data. [Testing and evaluation](docs/TESTING_AND_EVALUATION.md) · [Model methodology](docs/MODEL_AND_METHODOLOGY.md) · [Model benchmark](docs/reports/model_evaluation/BENCHMARK.md)

## Limits

- All data is synthetic. Risk labels are generator categories, not observed defaults, so model metrics do not predict real-world performance.
- The credit score is self-declared; no bureau is queried.
- LLM output is unverified interpretation and is labelled that way in the workbench.
- The AI never approves or rejects a loan. Processing real applicants, or running unattended, is out of scope.

[Security and limitations](docs/SECURITY_AND_LIMITATIONS.md)

## Repository

| Path | Contents |
| --- | --- |
| `app/api/`, `app/auth/` | FastAPI routes, JWT sign-in with refresh rotation, RBAC and ownership checks |
| `app/orchestration/`, `app/agents/`, `app/schemas/` | LangGraph workflow, agents and the Pydantic case state |
| `app/document_processing/` | PDF classification, text extraction, OCR and dossier integrity |
| `app/eligibility/`, `app/fraud/`, `app/risk/`, `app/decision/` | Policy rules, anomaly rules, risk model and recommendation logic |
| `app/review/`, `app/database/`, `alembic/` | Human review, storage and the 8 schema migrations |
| `app/llm/` | Provider manager, prompts, budgets and grounding checks |
| `app/main.py`, `app/ui/` | Streamlit workbench |
| `landing/` | Landing page (plain HTML, CSS and JavaScript) — [details](landing/README.md) |
| `config/` | Settings |
| `scripts/` | Demo launcher, evaluation, training and maintenance |
| `tests/` | Offline regression suite |
| `data/`, `models/`, `test-applicants/` | Synthetic data, the versioned risk model and test dossiers |
| `docs/` | Architecture, methodology, reports and academic material |

[Academic report outline](docs/academic/PROJECT_REPORT_OUTLINE.md) · [Phase reports](docs/reports/README.md) · [Stage history](docs/stages/README.md) · [Quality assurance](docs/quality_assurance/PROGRESS.md)
