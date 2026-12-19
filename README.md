# AI Loan Underwriting Assistant

**An AI assistant that helps a loan underwriter decide on a loan application, without making the decision for them.**

When someone applies for a loan, an underwriter has to check that what the applicant wrote on the form matches their documents (salary slips, bank statements, ID), work out whether they can afford the loan, look for signs of fraud and then decide. This project does the checking and the arithmetic and explains what it found. The underwriter still makes and signs off the decision.

Given an application and its PDF documents, the assistant:

1. **Reads the documents.** It classifies each PDF and extracts the figures, using OCR for scanned pages.
2. **Compares the form with the documents.** It flags any income, EMI or bank balance that doesn't match.
3. **Analyses the case.** It applies 12 policy rules, runs anomaly and fraud checks, computes EMI, DTI and FOIR, and estimates credit risk with a Random Forest model.
4. **Recommends** approve, reject or manual review, and gives the reasons.
5. **Stops for a human.** An underwriter reviews the evidence and records the final decision. Every step is audited.

LangGraph coordinates the agents. FastAPI serves the API and **Folio**, the React and TypeScript underwriting workbench. Rules and models produce the numerical results and recommendation. Optional Groq or Gemini calls add plain-language explanations. All applicants and documents in the project are synthetic.

## The Folio workbench

![Folio underwriting overview showing application totals, risk distribution, workflow stages, and recent applications](docs/screenshots/folio-overview.jpg)

- Loan officers enter applications, preview supporting PDFs, and follow requests for additional evidence.
- Underwriters compare form entries with document findings, inspect agent activity, and record decisions from the review queue.
- Reviewers can compare affordability scenarios and download a decision report. Supervisors can inspect portfolio and audit activity and record linked corrections.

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

## Run it

### Local synthetic demo

Use Python 3.11 or newer and Node.js 24. CI uses Python 3.14. [Tesseract](https://github.com/tesseract-ocr/tesseract) is needed for OCR on scanned PDFs.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix folio ci
npm --prefix folio run build
.venv/bin/python folio/preview.py
```

Open [Folio on localhost](http://127.0.0.1:8787/folio/) and choose **Loan officer**, **Underwriter**, or **Supervisor**. The preview seeds eight synthetic cases and uses a temporary database. It runs with external AI providers disabled and deletes the temporary data when you stop it.

### Docker

```sh
docker build -t underwriting-demo .
docker run --rm -p 127.0.0.1:7860:7860 underwriting-demo
```

Open the [local landing page](http://127.0.0.1:7860/) and choose **Launch application**. The image builds Folio and serves it on the same port as FastAPI. The Render service configuration is in [render.yaml](render.yaml).

## Tests

```sh
npm --prefix folio run check
GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false \
  .venv/bin/python -m pytest -q tests folio/tests
```

With the local preview running and Google Chrome installed, run `npm --prefix folio test` for the responsive browser and accessibility checks. CI builds Folio and runs Ruff, Black, the offline Python suite, the model checksum check, and the database schema parity check.

## Limits

This is an academic prototype. It is trained and tested on synthetic data only, the credit score is self-declared (no credit bureau is queried), and it is not meant for real applicants. [Security and limitations](docs/SECURITY_AND_LIMITATIONS.md)

## Project layout

```
app/        API, agents, LangGraph workflow, document processing, rules, risk model, legacy Streamlit UI
folio/      React workbench, API adapter, preview launcher, and UI tests
landing/    project landing page                          deploy/  public demo startup and seed data
config/     settings          alembic/  database migrations
scripts/    demo launcher, evaluation and training        tests/  offline test suite
data/  models/  test-applicants/    synthetic data, the risk model and test dossiers
docs/       architecture, methodology, evaluation reports, academic material
```

[How it works](docs/HOW_IT_WORKS.md) · [Architecture diagrams](docs/architecture/PROJECT_ARCHITECTURE.md) · [Model methodology](docs/MODEL_AND_METHODOLOGY.md) · [Testing and evaluation](docs/TESTING_AND_EVALUATION.md) · [LLM providers](docs/PROVIDER_ARCHITECTURE.md)
