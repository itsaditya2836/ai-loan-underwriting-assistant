# Deploying the public demo

The landing page runs on **Vercel** as a static site. The workbench (FastAPI, Streamlit, Tesseract OCR and the risk model) runs in one Docker container on a **Hugging Face Space**. Visitors read the landing page, press Launch application, and land on the workbench's sign-in card with one-click demo accounts.

```
Vercel (landing/)  ──Launch──▶  https://<user>-<space>.hf.space/?view=signin
                                ┌──────────── one container ────────────┐
                                │ Streamlit :7860 (public)              │
                                │   └─ calls FastAPI 127.0.0.1:8001     │
                                │ SQLite + documents in ~/data (wiped   │
                                │ and re-seeded on every start)         │
                                └───────────────────────────────────────┘
```

## What the container does

`Dockerfile` installs Tesseract and the runtime requirements (no pytest, black or ruff) and runs `deploy/start.sh`, which:

1. wipes `~/data`, then creates the shared demo accounts (`deploy/seed_demo.py users`);
2. starts FastAPI on `127.0.0.1:8001`, reachable only inside the container;
3. registers five synthetic applicants from `data/synthetic_data` (APP0003, APP0002, APP0001, APP0016, APP0017), uploads their documents from `data/documents` and runs the agents (`deploy/seed_demo.py cases`). The underwriter approves APP0003; the other four wait in the review queue;
4. starts Streamlit on port 7860, the Space's public port;
5. starts over with fresh data every `PUBLIC_DEMO_RESET_HOURS` (24 by default), or at once if either server stops.

The risk model `models/risk_model.joblib` is versioned in git (108 KB, hash checked in CI), so it ships with the code.

## Public demo safety

| Concern | What the demo does |
| --- | --- |
| LLM keys on free tiers | Gemini, Groq and fallback are off in the image. The decisions are deterministic, so the demo loses only the advisory text. Do not add LLM keys to a public Space: anyone could spend the quota, and uploads would go to a free-tier API. |
| Shared accounts | `demo_officer`, `demo_underwriter` and `demo_supervisor` share the published `PUBLIC_DEMO_PASSWORD`. Because their password is public, they are exempt from login throttling and lockout (otherwise one visitor could lock everyone out). Every other account keeps both. |
| Administrator | No admin account exists unless you set the `DEMO_ADMIN_PASSWORD` secret. It is never shown on the page and keeps throttling and lockout. |
| Secrets | `JWT_SECRET_KEY` and `DEFAULT_ADMIN_PASSWORD` come from Space secrets; without them `start.sh` generates random values at each start. No `.env` file goes into the image (`.dockerignore`). |
| Data | Synthetic only. The sign-in card says not to upload real documents, and everything resets every 24 hours. Uploads are capped at 25 MiB per file, 10 files per request. |
| Production checks | The image runs with `APP_ENV=production`, so the insecure development defaults are refused at startup. |

## One-time setup

### 1. Hugging Face Space

1. Sign in at huggingface.co and create a Space: **New Space**, SDK **Docker**, template **Blank**, hardware **CPU basic**, visibility **Public**. Name it, for example, `loan-underwriting`.
2. In the Space's **Settings → Variables and secrets**, add the secret `JWT_SECRET_KEY` (any long random string, e.g. from `python -c "import secrets; print(secrets.token_urlsafe(48))"`). Optional: the secret `DEMO_ADMIN_PASSWORD` if you want a `demo_admin` login for yourself.
3. Create a token at **Settings → Access Tokens** with **Write** access.

Note: since mid-2026 some new accounts report that running a Space on free CPU basic needs a PRO subscription. If the Space shows a quota error, see "If the Space will not run" below.

### 2. Connect GitHub to the Space

In the GitHub repository's **Settings → Secrets and variables → Actions**:

- secret `HF_TOKEN`: the write token from step 1.3;
- variable `HF_SPACE_ID`: `<your-hf-username>/loan-underwriting`.

From then on, every push to `main` that passes CI uploads the app to the Space (`.github/workflows/deploy-space.yml`). To deploy right away, run the workflow from the **Actions** tab (**Deploy demo to Hugging Face → Run workflow**). The first build takes a few minutes.

Without GitHub, the same upload runs from your machine:

```sh
.venv/bin/pip install huggingface_hub
HF_TOKEN=<token> .venv/bin/python deploy/push_to_space.py --space <user>/loan-underwriting
```

`--dry-run` lists the files that would be uploaded. Only files tracked by git are sent.

### 3. Vercel

1. Sign in at vercel.com with GitHub and **Add New → Project**, importing this repository.
2. Set **Root Directory** to `landing`. Leave the framework as **Other**; `landing/vercel.json` supplies the build command (`sh build.sh`) and output folder (`dist`).
3. Add the environment variable `WORKBENCH_URL` = `https://<your-hf-username>-loan-underwriting.hf.space` (the Space's direct URL, shown under the Space's **⋯ → Embed this Space**).
4. Deploy. `build.sh` points every Launch application link at `WORKBENCH_URL/?view=signin` and fails the build if the variable is missing or not https.

Vercel redeploys on every push to `main`.

## Settings

| Variable | Default in the image | Meaning |
| --- | --- | --- |
| `PUBLIC_DEMO_MODE` | `true` | Show the demo accounts on the sign-in card; exempt them from throttling. |
| `PUBLIC_DEMO_PASSWORD` | `demo-underwriting` | Published password of the shared accounts (8+ characters). |
| `PUBLIC_DEMO_RESET_HOURS` | `24` | Wipe and re-seed interval; `0` never resets. |
| `JWT_SECRET_KEY` | random per start | Space secret. |
| `DEMO_ADMIN_PASSWORD` | unset | Space secret; creates `demo_admin`. |
| `GEMINI_ENABLED`, `GROQ_ENABLED` | `false` | Keep off for a public demo. |

Variables set in the Space's settings override the image defaults.

## Free tier limits (checked 2026-12-11)

- **Hugging Face CPU basic**: 2 vCPU and 16 GB RAM, no persistent disk; the Space sleeps after 48 hours without visitors and wakes on the next visit (about a minute). [Spaces overview](https://huggingface.co/docs/hub/en/spaces-overview)
- **Vercel Hobby**: free for personal, non-commercial projects; a static page uses no build minutes or functions. [Hobby plan](https://vercel.com/docs/plans/hobby)

## If the Space will not run

The container is plain Docker, so it runs on any host that builds a Dockerfile and gives it about 1 GB of memory: Hugging Face PRO, Render, Koyeb, Railway or a small VM. Point the host at port 7860, then set Vercel's `WORKBENCH_URL` to the new address. Try it locally first:

```sh
docker build -t underwriting-demo .
docker run --rm -p 7860:7860 underwriting-demo
# open http://localhost:7860
```
