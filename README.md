<div align="center">

<img src="docs/images/mark.svg" width="60" alt="">

# AI Loan Underwriting Assistant

**Does the loan application match the evidence?**<br>
Specialist agents read the documents, check them against the form, and explain what they found.<br>
A human underwriter makes the decision.

[![CI](https://github.com/itsaditya2836/ai-loan-underwriting-assistant/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/itsaditya2836/ai-loan-underwriting-assistant/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-102f30?logo=python&logoColor=abedbd)
![FastAPI](https://img.shields.io/badge/FastAPI-102f30?logo=fastapi&logoColor=abedbd)
![LangGraph](https://img.shields.io/badge/LangGraph-102f30?logo=langchain&logoColor=abedbd)
![React and TypeScript](https://img.shields.io/badge/React_+_TypeScript-102f30?logo=react&logoColor=abedbd)

**[Open the live demo](https://loan-underwriting-demo.onrender.com/folio/)** &nbsp;·&nbsp;
[Project page](https://ai-loan-underwriting-assistant.vercel.app) &nbsp;·&nbsp;
[Watch the video](#watch-the-video) &nbsp;·&nbsp;
[Run it locally](#run-it-locally) &nbsp;·&nbsp;
[How it works](docs/HOW_IT_WORKS.md)

<sub>The demo runs on a free server that sleeps when idle. The first visit can take 2 to 3 minutes to load.</sub>

<br>

<img src="docs/images/hero.webp" alt="Folio, the underwriting workbench: an applicant's case summary with a risk gauge, policy checks and repayment ratio, in front of the portfolio overview in dark mode">

</div>

## Watch the video

One application, from the form to the underwriter's decision, in 2 minutes 9 seconds. It has sound. Every applicant and document shown is synthetic.

<a href="https://ai-loan-underwriting-assistant.vercel.app/assets/folio-promo.mp4"><img src="docs/images/promo-poster.webp" alt="Play the Folio video: the underwriting overview open on a MacBook, with a play button"></a>

## The problem

Before a lender approves a loan, an underwriter has to answer three questions: is what the applicant wrote on the form true, can they afford the repayments, and does anything look wrong?

Answering them means opening every salary slip, bank statement and ID, copying figures out by hand, and comparing them with the form. That work is slow and repetitive, and it creates real risks:

- **Small mismatches are easy to miss.** An overstated salary or an undeclared EMI can turn an unaffordable loan into one that looks safe.
- **Reasons get lost.** If the checks aren't recorded, it is hard to explain later why a loan was approved or refused.
- **Handing it all to an AI is not the answer.** A language model can invent a number or a justification, and nobody can audit that.

This project automates the reading, comparing and calculating, shows the evidence behind every finding, and leaves the judgement to a person.

## One case, start to finish

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/compare-dark.webp">
  <img align="right" width="420" src="docs/images/compare-light.webp" alt="Form and document figures side by side: income is 21.6% lower, existing EMIs are ₹13,000 higher and the bank balance is 65.5% lower on the documents">
</picture>

Priya Kulkarni, a synthetic applicant, asks for **₹15,00,000 over 60 months**. On the form she looks like a safe borrower. Her documents say otherwise:

- Her salary is **₹98,000**, not ₹1,25,000.
- She already pays **₹21,000** a month in EMIs, not ₹8,000.
- Her bank balance is **₹1,45,000**, not ₹4,20,000.

Using the document figures, EMIs would take **54.3%** of her income instead of 32.2%, and her risk score rises from **33 (low)** to **51 (medium)**.

She still passes the policy rules, so a simple rules engine would let her through. The assistant recommends **manual review** instead, lists the three discrepancies, and waits for an underwriter.

<br clear="both">

## Features

### Reads the documents and flags what doesn't match

It classifies each PDF, extracts the figures, and falls back to OCR for scanned pages. You see the original page beside the extracted values, with every mismatch marked.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/documents-dark.webp">
  <img src="docs/images/documents-light.webp" alt="Document viewer showing a bank statement beside its extracted fields, with closing balance, EMI debits and salary credited marked as mismatches">
</picture>

### Lets you test a different loan

Change the amount, tenure or income and the EMI, repayment ratio, risk score and eligibility update using the same rules and model as the real assessment. Nothing you try here is saved to the case.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/simulator-dark.webp">
  <img src="docs/images/simulator-light.webp" alt="What-if simulator with a longer tenure and the documented income, showing the new EMI, repayment ratio, risk score and eligibility">
</picture>

### Puts the cases that need attention first

The review queue ranks follow-ups, serious anomalies, high risk and blocking findings, so an underwriter knows where to start.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/queue-dark.webp">
  <img src="docs/images/queue-light.webp" alt="Review queue listing applicants with loan amount, recommendation, risk on documents and on the form, and review status">
</picture>

### And the rest

| Feature | What it does |
| :--- | :--- |
| **Policy checks** | 12 rules covering age, income, employment, loan limits, credit score, repayment capacity and completeness, run on both the form and the document figures. |
| **Anomaly checks** | Cross-checks names, income, employer, balances and undeclared EMIs, and inspects PDF metadata for signs of editing. |
| **Credit risk score** | A Random Forest over 15 features, scored on both the form and the document figures. The PDF report shows what moved the score. |
| **Clear reasons** | Each recommendation comes with reason codes, blocking findings and the evidence behind them. |
| **Human override** | A reviewer can go against the AI's recommendation, but must write a reason. Both the recommendation and the decision are kept. |
| **PDF decision report** | Download the findings, verdict and review history for a case. |
| **Separate roles** | Loan officer, underwriter, supervisor and administrator. Nobody can decide a case they submitted. |
| **Audit history** | Assessments, review actions and corrections are recorded against the user who made them. |

## How it works

```mermaid
flowchart TB
    A([Application and PDFs]) --> B[Read documents] --> C[Check extraction]
    C --> V[Verification]
    C --> F[Fraud and anomalies]
    C --> M[Financial analysis]
    V --> R[Credit risk]
    F --> R
    M --> R
    R --> D[Recommendation and reasons]
    D --> H{{Human review}}
    H -- approve or reject --> Z([Final decision and audit])
    H -. new evidence .-> C

    classDef step fill:#e2f3eb,stroke:#0a705a,color:#172f30
    classDef human fill:#fff2d8,stroke:#854c03,color:#172f30
    classDef edge fill:#102f30,stroke:#102f30,color:#ffffff
    class B,C,V,F,M,R,D step
    class H human
    class A,Z edge
```

An orchestrator built on LangGraph runs six specialist agents, three of them in parallel. It saves a checkpoint after each step, so a case can wait for its reviewer and then continue from where it stopped.

**What decides what**

| | Role | Can it change the result? |
| :--- | :--- | :--- |
| **Rules and calculations** | Policy, anomalies, EMI, repayment ratios | Yes, they drive the recommendation |
| **Machine learning model** | Credit risk score | Yes, it feeds the recommendation |
| **Language model** (Groq or Gemini, optional) | Explains the findings in plain language | **No.** It is off by default and labelled as advisory |
| **Underwriter** | Reviews the evidence and decides | **Makes the final decision** |

[Agents and stages in detail](docs/HOW_IT_WORKS.md) · [Architecture diagrams](docs/architecture/PROJECT_ARCHITECTURE.md)

## Run it locally

You need Python 3.11 or newer, Node.js 24, and [Tesseract](https://github.com/tesseract-ocr/tesseract) for scanned PDFs. No API keys are required.

```sh
git clone https://github.com/itsaditya2836/ai-loan-underwriting-assistant.git
cd ai-loan-underwriting-assistant

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix folio ci
npm --prefix folio run build
.venv/bin/python folio/preview.py
```

Open **<http://127.0.0.1:8787/folio/>** and choose a role to sign in. Eight synthetic cases load in the background, and the temporary database is deleted when you stop the server.

To see the case above, sign in as **Underwriter** and search for `APP9605`.

<details>
<summary><b>Run it with Docker</b></summary>

<br>

```sh
docker build -t underwriting-demo .
docker run --rm -p 127.0.0.1:7860:7860 underwriting-demo
```

Open <http://127.0.0.1:7860/> and choose **Launch application**. See the [deployment guide](docs/DEPLOYMENT.md) for hosting.

</details>

<details>
<summary><b>Turn on the language model explanations</b></summary>

<br>

The local preview always runs without a language model. To use one, follow [Running against your own settings](docs/HOW_IT_WORKS.md#running-against-your-own-settings), and set `GROQ_ENABLED` or `GEMINI_ENABLED` and the matching API key in `.env`. Use synthetic data only, because free-tier providers may keep what you send. [Provider details](docs/PROVIDER_ARCHITECTURE.md)

</details>

<details>
<summary><b>Run the tests</b></summary>

<br>

```sh
npm --prefix folio run check
GEMINI_ENABLED=false GROQ_ENABLED=false LLM_FALLBACK_ENABLED=false \
  .venv/bin/python -m pytest -q tests folio/tests
```

CI runs more than 1,100 offline tests on every push to `main`, along with linting, a check of the risk model's checksum and a database schema check. [Testing and evaluation](docs/TESTING_AND_EVALUATION.md)

</details>

## Built with

| Layer | Tools |
| :--- | :--- |
| **Workbench** | React, TypeScript, esbuild |
| **API and security** | FastAPI, Pydantic, JWT sign-in, Argon2 password hashing |
| **Agent workflow** | LangGraph with SQLite checkpoints |
| **Documents** | PyMuPDF, Tesseract OCR, ReportLab |
| **Risk model** | scikit-learn |
| **Data** | SQLAlchemy, Alembic, SQLite |
| **Hosting** | Docker, Render, Vercel |

<details>
<summary><b>Project layout</b></summary>

<br>

| Path | Contents |
| :--- | :--- |
| `app/` | API, agents, workflow, document processing, rules and risk model, plus the earlier Streamlit interface |
| `folio/` | The React workbench, its API adapter and its tests |
| `landing/` | Project landing page |
| `deploy/` | Demo startup and seed data |
| `config/`, `alembic/` | Settings and database migrations |
| `data/`, `models/` | Synthetic applicants, documents and the trained risk model |
| `scripts/`, `tests/` | Training and evaluation scripts, and the test suite |
| `docs/` | Architecture, methodology, reports and academic material |

</details>

## Limits

This is an academic project, not a lending product. Please don't use it for real applicants.

- **Every applicant and document is synthetic.** The risk model was trained on 100 generated profiles, so its scores say nothing about real borrowers. [Model and methodology](docs/MODEL_AND_METHODOLOGY.md)
- **The credit score is self-declared.** No credit bureau is connected.
- **A flag is not proof of fraud.** It tells the reviewer where to look.

[Security and limitations](docs/SECURITY_AND_LIMITATIONS.md) · [Model benchmark](docs/reports/model_evaluation/BENCHMARK.md)
