# AI Loan Underwriting Assistant

**An AI assistant that helps a loan underwriter decide on a loan application, without making the decision for them.**

When someone applies for a loan, an underwriter has to check that what the applicant wrote on the form matches their documents (salary slips, bank statements, ID), work out whether they can afford the loan, look for signs of fraud and then decide. This project does the checking and the arithmetic and explains what it found. The underwriter still makes and signs off the decision.

Given an application and its PDF documents, the assistant:

1. **Reads the documents.** It classifies each PDF and extracts the figures, using OCR for scanned pages.
2. **Compares the form with the documents.** It flags any income, EMI or bank balance that doesn't match.
3. **Analyses the case.** It applies 12 policy rules, runs anomaly and fraud checks, computes EMI, DTI and FOIR, and estimates credit risk with a Random Forest model.
4. **Recommends** approve, reject or manual review, and gives the reasons.
5. **Stops for a human.** An underwriter reviews the evidence and records the final decision. Every step is audited.

The workflow is built from AI agents coordinated by LangGraph, with a FastAPI backend and a Streamlit workbench. Rules and models produce every number and every outcome. An optional LLM (Groq or Gemini) adds plain-language explanations, but it can never change a result. All applicants and documents in the project are synthetic.

## How a case flows

```mermaid
flowchart TD
    A([Loan officer submits the application and PDFs]) --> B[Initialize case]
    B --> C[Document intake<br/>classify, extract text, OCR, hash check]
    C --> D[Extraction evaluation<br/>quality, missing fields, evidence gaps]

    subgraph P1 [Specialist agents, run in parallel]
        V[Verification<br/>form vs documents]
        F[Fraud investigation<br/>anomaly rules]
        FA[Financial analysis<br/>EMI, DTI, FOIR]
    end

    D --> V & F & FA
    V & F & FA --> J[Specialist join]
    J --> R[Credit risk<br/>Random Forest, 15 features]
    R --> U[Underwriting decision<br/>12 policy rules, recommendation, reasons]
    U --> H{{Human review<br/>the workflow pauses for an underwriter}}

    H -- Approve --> PV[Post-review verification] --> Z([Finalize and audit])
    H -- Reject --> Z
    H -- Request info or investigate --> H
    H -- New documents --> S[Supplementary intake] --> D
    H -- Conflict resolved --> D

    classDef agent fill:#DCDDFB,stroke:#3730A3,color:#13152C
    classDef human fill:#D7EDE2,stroke:#2C8A66,color:#13152C
    classDef step fill:#F6F5F1,stroke:#9A9CB0,color:#13152C
    class D,V,F,FA,R,U agent
    class H human
    class A,B,C,J,PV,S,Z step
    style P1 fill:#FAF9F6,stroke:#D3CFC3,color:#3B3E57
```

Indigo boxes are the AI agents, and green is the human. The three specialists run in parallel. LangGraph saves a checkpoint after every step, so a case can wait for review for any length of time and then resume where it stopped. A user who submitted a case can never decide it (Maker-Checker separation). [Agents, stages and settings in detail](docs/HOW_IT_WORKS.md)

![Case page for synthetic applicant APP9605: manual review recommended because the documents show lower income, higher EMIs and a lower balance than the form](landing/assets/screens/case.webp)

## Run it

You need Python 3.11 or newer (3.14.6 is tested). [Tesseract](https://github.com/tesseract-ocr/tesseract) is optional and only needed for scanned PDFs.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
DEMO_DIR=$(.venv/bin/python scripts/synthetic_demo.py init)
```

Then run the backend and the frontend in two terminals:

```sh
.venv/bin/python scripts/synthetic_demo.py backend "$DEMO_DIR"
```

```sh
.venv/bin/python scripts/synthetic_demo.py frontend "$DEMO_DIR"
```

Open http://127.0.0.1:18782. Demo passwords are in `$DEMO_DIR/demo-passwords.json`. Sign in as `demo_officer` to submit a case and as `demo_underwriter` to review it. The demo runs fully offline in its own workspace and needs no API keys. [Full runbook](docs/demo/FINAL_DEMO_RUNBOOK.md)

To host it publicly (landing page on Vercel, workbench as a free Docker web service on Render), see [Deploying the public demo](docs/DEPLOYMENT.md). `docker build -t underwriting-demo . && docker run -p 7860:7860 underwriting-demo` runs the same container locally.

## Tests

```sh
GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false .venv/bin/pytest -q
```

The offline suite has over 1,000 tests and needs no network. CI also runs ruff, black, a model hash check and a schema parity check. The current figures are in [docs/STATUS.md](docs/STATUS.md).

## Limits

This is an academic prototype. It is trained and tested on synthetic data only, the credit score is self-declared (no credit bureau is queried), and it is not meant for real applicants. [Security and limitations](docs/SECURITY_AND_LIMITATIONS.md)

## Project layout

```
app/        API, agents, LangGraph workflow, document processing, rules, risk model, Streamlit UI
landing/    project landing page, shown before sign-in    deploy/  public demo container (start, seed, upload)
config/     settings          alembic/  database migrations
scripts/    demo launcher, evaluation and training        tests/  offline test suite
data/  models/  test-applicants/    synthetic data, the risk model and test dossiers
docs/       architecture, methodology, evaluation reports, academic material
```

More: [How it works](docs/HOW_IT_WORKS.md) · [Architecture diagrams](docs/architecture/PROJECT_ARCHITECTURE.md) · [Model methodology](docs/MODEL_AND_METHODOLOGY.md) · [Testing and evaluation](docs/TESTING_AND_EVALUATION.md) · [LLM providers](docs/PROVIDER_ARCHITECTURE.md) · [Deployment](docs/DEPLOYMENT.md)
