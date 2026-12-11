# Deploying the public demo

The landing page runs on **Vercel** as a static site. The workbench (FastAPI, Streamlit, Tesseract OCR and the risk model) runs in one Docker container as a free **Render** web service. Visitors read the landing page, press Launch application, and land on the workbench's sign-in card with one-click demo accounts.

```
Vercel (landing/)  ──Launch──▶  https://loan-underwriting-demo.onrender.com/?view=signin
                                ┌──────────── one container ────────────┐
                                │ one Python process (deploy/serve.py): │
                                │   Streamlit on $PORT (public)         │
                                │   FastAPI on 127.0.0.1:8001 (thread)  │
                                │ SQLite + documents in ~/data, wiped   │
                                │ and re-seeded on every start          │
                                └───────────────────────────────────────┘
```

Hugging Face was the first choice, but new free Spaces can no longer run Docker or CPU basic without a PRO subscription (checked 2026-12-11).

## What the container does

`Dockerfile` installs Tesseract and the runtime requirements (no pytest, black or ruff) and runs `deploy/start.sh`, which:

1. wipes `~/data`, then runs `deploy/seed_demo.py all` in one short-lived process: it creates the shared demo accounts and registers eight synthetic applicants through an in-process copy of the API, uploading their documents and running the agents. Five come from `data/synthetic_data` (APP0003, APP0002, APP0001, APP0016, APP0017, documents in `data/documents`) and three are the hand-built test dossiers in `data/demo_cases` (APP9601 Vikram Deshpande, APP9604 Rahul Sawant, APP9605 Priya Kulkarni). The underwriter approves APP0003; the other seven wait in the review queue. The seed cases always run with the LLMs off, so a wake-up never spends LLM quota;
2. starts `deploy/serve.py`: FastAPI in a background thread on `127.0.0.1:8001` (unreachable from outside) and Streamlit on `$PORT` in the main thread. One process, because the API and the workbench import the same ~300 MB of libraries and the free instance has 512 MB;
3. starts over with fresh data every `PUBLIC_DEMO_RESET_HOURS` (24 by default), or at once if the process stops.

On Render the free service also sleeps after 15 minutes without visitors and loses its disk, so every wake-up starts from fresh demo data.

The risk model `models/risk_model.joblib` is versioned in git (108 KB, hash checked in CI), so it ships with the code.

### Measured at Render's free size

Run locally with `docker run --cpus 0.1 --memory 512m --memory-swap 512m`:

| | |
| --- | --- |
| Workbench answers its health check | about 2 minutes 20 seconds after start |
| Five seed cases finished | about 4 minutes after start |
| Memory in use, signed in with a case open | about 350 MB (no out-of-memory kills) |
| Each page or action | several seconds (0.1 CPU) |

So the first visitor after a sleep waits about two minutes. The demo is usable but slow; a paid instance (0.5 CPU) would remove most of the wait.

## Public demo safety

| Concern | What the demo does |
| --- | --- |
| LLM keys on free tiers | Gemini, Groq and fallback are off in the image; the decisions are deterministic either way. To switch the advisory agents on, set `GROQ_API_KEY`, `GEMINI_API_KEY` (and `_2`), `GROQ_ENABLED=true`, `GEMINI_ENABLED=true`, `DEFAULT_LLM_PROVIDER=groq`, `LLM_FALLBACK_ENABLED=true` and `LLM_FALLBACK_PROVIDER=gemini` in Render's Environment. Then every visitor's run spends your free quota (seed cases do not), and uploads go to a free-tier API. |
| Shared accounts | `demo_officer`, `demo_underwriter` and `demo_supervisor` share the published `PUBLIC_DEMO_PASSWORD`. Because their password is public, they are exempt from login throttling and lockout (otherwise one visitor could lock everyone out). Every other account keeps both. |
| Administrator | No admin account exists unless you set `DEMO_ADMIN_PASSWORD`. It is never shown on the page and keeps throttling and lockout. |
| Secrets | Render generates `JWT_SECRET_KEY` (`generateValue` in `render.yaml`); without it `start.sh` makes a random one per start. No `.env` file goes into the image (`.dockerignore`). |
| Data | Synthetic only. The sign-in card says not to upload real documents, and everything resets. Uploads are capped at 25 MiB per file, 10 files per request. |
| Production checks | The image runs with `APP_ENV=production`, so the insecure development defaults are refused at startup. Streamlit keeps its XSRF protection on. |

## One-time setup

### 1. Render

1. Sign in at render.com with GitHub (no card needed for the free plan) and allow Render to read this repository.
2. **New → Blueprint**, pick this repository. Render reads `render.yaml` and proposes the free web service `loan-underwriting-demo`.
3. It asks for `DEMO_ADMIN_PASSWORD`, `GEMINI_API_KEY` and `GROQ_API_KEY`. Leave the two LLM keys empty. Fill `DEMO_ADMIN_PASSWORD` only if you want a `demo_admin` login for yourself.
4. Apply. The first build takes several minutes. The service URL is `https://loan-underwriting-demo.onrender.com` (Render adds a suffix if the name is taken; the dashboard shows the real one).

After that, Render redeploys every push to `main` once its CI checks pass (`autoDeployTrigger: checksPass`).

### 2. Vercel

1. Sign in at vercel.com with GitHub and **Add New → Project**, importing this repository.
2. Set **Root Directory** to `landing`. Leave the framework as **Other**; `landing/vercel.json` supplies the build command (`sh build.sh`) and output folder (`dist`).
3. Add the environment variable `WORKBENCH_URL` = the Render service URL from step 1.4.
4. Deploy. `build.sh` points every Launch application link at `WORKBENCH_URL/?view=signin` and fails the build if the variable is missing or not https.

Vercel redeploys on every push to `main`.

## Settings

| Variable | Default in the image | Meaning |
| --- | --- | --- |
| `PUBLIC_DEMO_MODE` | `true` | Show the demo accounts on the sign-in card; exempt them from throttling. |
| `PUBLIC_DEMO_PASSWORD` | `demo-underwriting` | Published password of the shared accounts (8+ characters). |
| `PUBLIC_DEMO_RESET_HOURS` | `24` | Wipe and re-seed interval; `0` never resets. |
| `JWT_SECRET_KEY` | generated by Render | Signs the login tokens. |
| `DEMO_ADMIN_PASSWORD` | unset | Creates `demo_admin`. |
| `GEMINI_ENABLED`, `GROQ_ENABLED` | `false` | Keep off for a public demo. |
| `PORT` | `7860`; Render sets `10000` | Streamlit's public port. |

Variables set in the Render dashboard override the image defaults.

## Free tier limits (checked 2026-12-11)

- **Render free web service**: 0.1 CPU and 512 MB RAM; 750 free instance hours per workspace each month (one always-awake service uses about 744); sleeps after 15 minutes without traffic and takes about a minute to wake, plus the app's own start time above; no persistent disk. [Deploy for free](https://render.com/docs/free)
- **Vercel Hobby**: free for personal, non-commercial projects; a static page uses no build minutes or functions. [Hobby plan](https://vercel.com/docs/plans/hobby)

## Run the same container locally

```sh
docker build -t underwriting-demo .
docker run --rm -p 7860:7860 underwriting-demo
# open http://localhost:7860
```

Add `--cpus 0.1 --memory 512m --memory-swap 512m` to feel Render's free size.
