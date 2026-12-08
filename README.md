# AI Loan Underwriting Assistant

A local engineering prototype for loan underwriting decision support. It combines PDF extraction and OCR, deterministic financial and policy checks, a Random Forest risk estimate, and an authenticated human-review workflow. All demonstrated applicants and documents are synthetic.

## Problem and objectives

Underwriters need to compare declared information with heterogeneous documents, handle incomplete or contradictory evidence, and explain how a recommendation or human decision was reached. This project brings those steps into one case workflow. Its objectives are to reproduce financial calculations, trace evidence to source documents, separate model advice from authoritative results, and record review decisions with attributed ownership.

- **Document intelligence** classifies PDFs, uses native text or local OCR, tracks evidence, and verifies committed content before processing.
- **Underwriting analysis** calculates EMI and DTI, compares declared and documentary income, applies eligibility rules, identifies anomaly indicators, and estimates a synthetic risk class.
- **Case governance** enforces authenticated roles, application ownership and Maker-Checker separation, with audited supplementary processing and conflict reconciliation.
- **Optional advice** uses six structured-output specialist integrations. Gemini and Groq are disabled by default.

## Architecture and technology

The connected Streamlit workbench calls FastAPI. The API authenticates users with JWTs, applies RBAC and ownership checks, and invokes a LangGraph workflow with Pydantic case state. Local services process documents and own policy calculations. The random forest runs in scikit-learn. SQLite stores application, review, audit, manifest and budget data. LangGraph uses a separate checkpoint database in the demo. PyMuPDF handles PDFs and Tesseract handles OCR. Alembic manages application migrations. [System architecture and nine technical diagrams](docs/architecture/PROJECT_ARCHITECTURE.md)

| Role | Responsibility |
| --- | --- |
| Central Orchestrator | Deterministically initializes the case, pins routes, executes graph edges and manages checkpoints and review. It makes no LLM requests. |
| Extraction Evaluation | Evaluates extraction quality, missing fields, ambiguity and evidence gaps. |
| Verification | Compares declared and documentary evidence and tracks discrepancies and verification status. |
| Fraud Investigation | Applies anomaly rules and produces investigative indicators and follow-up. |
| Financial Analysis | Computes obligations, EMI, declared DTI and documentary income stress. |
| Credit Risk Assessment | Enforces the feature contract and returns a local model score and class. |
| Underwriting Decision | Synthesizes eligibility, evidence, risk and anomaly results into a reviewable recommendation. |

The last six are hybrid specialists. Their optional LLM responses provide bounded, unverified interpretation. Human decisions and loan execution authority are distinct from automated results. [Advisory boundaries](docs/PROVIDER_ARCHITECTURE.md) · [Security and limits](docs/SECURITY_AND_LIMITATIONS.md)

| Area | Location |
| --- | --- |
| Streamlit and connected client | `app/main.py`, `app/ui/` |
| FastAPI, authorization and JWT | `app/api/`, `app/auth/` |
| Workflow, shared state and agents | `app/orchestration/`, `app/schemas/`, `app/agents/` |
| PDFs, OCR and dossier verification | `app/document_processing/` |
| Policy, anomaly and model logic | `app/eligibility/`, `app/decision/`, `app/fraud/`, `app/risk/` |
| Storage and schema history | `app/database/`, `alembic/` |
| Providers, tests and demo | `app/llm/`, `tests/`, `scripts/` |
| Synthetic data and reviewed model files | `data/synthetic_data/`, `models/` |

## Install and start an offline demo

Python **3.14.6** is the verified environment. Install Tesseract for scanned-PDF OCR and make its executable available locally. The trained risk model is versioned in `models/`, and its SHA-256 is checked against `models/risk_model_metadata.json` before it loads. From the repository root:

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
DEMO_DIR=$(.venv/bin/python scripts/synthetic_demo.py init)
printf '%s\n' "$DEMO_DIR"
```

The initializer provisions a private temporary workspace, generated local accounts, a verified model copy, and a fresh application database at `0008_conflict_reconciliation`. It selects a separate checkpoint path, an empty document store and a connected API URL. It neither uses the repository’s `.env` nor requires provider credentials. In separate terminals from the repository root, set `DEMO_DIR` to the printed path and start the respective services.

```sh
.venv/bin/python scripts/synthetic_demo.py backend "$DEMO_DIR"
.venv/bin/python scripts/synthetic_demo.py frontend "$DEMO_DIR"
```

Open [the local workbench](http://127.0.0.1:18782). The generated password file is `$DEMO_DIR/demo-passwords.json`. Sign in as `demo_officer` to submit a case and as `demo_underwriter` to review it. The API health endpoint is `http://127.0.0.1:18781/api/v1/health`. In an unused workspace, `.venv/bin/python scripts/synthetic_demo.py cases "$DEMO_DIR"` runs the three cases against the live localhost services, and `.venv/bin/python scripts/synthetic_demo.py verify "$DEMO_DIR"` checks the migrated database and populated checkpoint store. Stop both services with Ctrl+C. [Manual and scripted demo instructions](docs/demo/FINAL_DEMO_RUNBOOK.md)

| Settings group | Configuration |
| --- | --- |
| Storage | `DATABASE_URL`, `LANGGRAPH_CHECKPOINT_DB_PATH` and `DOCUMENTS_BASE_DIR` point to isolated data. |
| Connected session | `API_BASE_URL`, `STREAMLIT_AUTH_REQUIRED` and a workspace-specific `JWT_SECRET_KEY` are set by the launcher. |
| Provider routing | `DEFAULT_LLM_PROVIDER=gemini` designates the default. `GEMINI_ENABLED` and `GROQ_ENABLED` default to false. `LLM_PROVIDER_PROFILE` can select Gemini-only, Groq-only or mixed. |

For port conflicts, set the same `--api-port` on the backend, frontend and case commands. Change `--ui-port` separately. If Streamlit cannot connect, check the API health endpoint and matching ports. If a demo ID already exists, start a fresh workspace. A document integrity error calls for restoring verified evidence or authorized reconciliation.

Existing databases and old dossiers require a separately authorized backup, migration and provenance review. [Migration and historical dossier procedure](docs/SECURITY_AND_LIMITATIONS.md#migration-and-historical-enrollment)

The optional synthetic Gemini demonstration requires separate authorization. Use the runbook’s `--authorized-gemini-slot` command with one locally configured credential. It selects `gemini_only` and `gemini-3.1-flash-lite`, uses application budgets and disables retries and provider fallback. Groq-only and mixed have failed historical end-to-end live acceptance and remain experimental. [Provider validation history](docs/PROVIDER_ARCHITECTURE.md#historical-supervised-synthetic-results)

## Verified results and boundaries

| Evidence | Result |
| --- | --- |
| Current figures | Test counts, model metrics, schema parity and screenshot freshness live in one generated, dated page: [docs/STATUS.md](docs/STATUS.md) (`python scripts/project_status.py --run`). GitHub Actions (`.github/workflows/ci.yml`) runs ruff, black, the model hash check, the schema parity check and the offline suite. Without Tesseract, real-OCR tests are skipped instead of failing. |
| Synthetic demos | Complete, discrepant and incomplete cases completed through localhost with zero provider requests. The material income case moved from 19.27% declared DTI to 36.39% stressed DTI before authorized reconciliation. |
| Synthetic model evaluation | The 20-row held-out figure is too small to rank models. Repeated cross-validation with baselines and 95% confidence intervals on the v1 data and on a 3,000-row fresh synthetic cohort is in the [model benchmark](docs/reports/model_evaluation/BENCHMARK.md). Labels are generator categories, not observed defaults. |
| Visual acceptance | Open. Committed screenshots predate the current interface; [docs/STATUS.md](docs/STATUS.md) reports whether they are stale. |

The project implements atomic refresh rotation, replay revocation, Maker-Checker authorization, durable upload recovery and verified document snapshots. The test and model results apply to the recorded synthetic conditions. Unattended operation and real applicant processing remain NO-GO. [Testing commands, metrics and case outcomes](docs/TESTING_AND_EVALUATION.md) · [Model methodology](docs/MODEL_AND_METHODOLOGY.md) · [Limits and safeguards](docs/SECURITY_AND_LIMITATIONS.md)

The Phase 5 report records the final offline test results, database checks and remaining acceptance scope. [Phase 5 verification](docs/reports/phase-5/phase5_exhaustive_verification_and_remediation_report.md)

[Academic report foundation](docs/academic/PROJECT_REPORT_OUTLINE.md) · [Phase 4A acceptance](docs/reports/phase-4/phase4a_final_application_acceptance_report.md) · [Phase 4B documentation verification](docs/reports/phase-4/phase4b_documentation_completion_report.md) · [Historical implementation reports](docs/stages/README.md)

## Repository map

- `app/` contains the FastAPI backend, connected Streamlit workbench and underwriting logic. `frontend/` contains the historical UI shell.
- `config/` and `alembic/` contain runtime settings and application migrations.
- `scripts/` contains demo, validation, training and maintenance commands. `tests/` contains the offline regression suite.
- `data/` and `models/` contain synthetic fixtures and the local risk model.
- [Stage documentation](docs/stages/README.md), [implementation reports](docs/reports/README.md) and [quality assurance](docs/quality_assurance/PROGRESS.md) are indexed under `docs/`.
