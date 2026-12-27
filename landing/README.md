# Landing page

The public introduction to Folio, an AI Loan Underwriting Assistant. It is plain HTML, CSS and JavaScript with no build step and no npm dependencies. Fonts (Geist, Geist Mono, Instrument Serif) load from Google Fonts with system fallbacks.

## Run it

The workbench shows this page first. When sign-in is required (`STREAMLIT_AUTH_REQUIRED=true`) and nobody is signed in, opening the Streamlit app (for example `http://localhost:8502/`) shows the landing page full-screen. Its Launch application buttons open the sign-in card at `?view=signin`, and the card's About this project link returns here. The gate lives in `app/ui/landing_gate.py`.

The API also serves the page on its own:

With the API running, it is served at `/landing/` and `/` redirects there:

```sh
.venv/bin/uvicorn app.api.main:app --port 8001
# open http://127.0.0.1:8001/
```

Opened this way, the Launch application buttons read `WORKBENCH_URL` from `.env` (default `http://localhost:8501`). Set it to the Streamlit port you use, for example `WORKBENCH_URL=http://localhost:8502`.

Without the API, any static server works and the buttons fall back to the value in `landing-config.js`:

```sh
.venv/bin/python -m http.server 8790 -d landing
```

## Host it on Vercel

`vercel.json` and `build.sh` deploy this folder as a static site (Vercel project root: `landing`). Set `WORKBENCH_URL` to the hosted workbench's https address; the build points every Launch application link at `WORKBENCH_URL/?view=signin`. See [docs/DEPLOYMENT.md](../docs/DEPLOYMENT.md).

## Files

| File | Purpose |
| --- | --- |
| `index.html` | All sections, in page order. Every figure comes from the code or from test applicant APP9605 (`test-applicants/FINANCIAL_MISMATCH/APP9605.md`). |
| `styles.css` | Design tokens at the top (`:root`), then sections in page order, then breakpoints (1080, 900, 640 px) and reduced motion. |
| `main.js` | Navigation, scroll reveal, the hero case animation, the architecture explorer (node data in `NODES`, edges in `EDGES`), the How It Works stage card and the screenshot tabs. |
| `landing-config.js` | Static default for the workbench URL. The API answers this path from settings; the Vercel build writes it from `WORKBENCH_URL`. |
| `vercel.json`, `build.sh` | Vercel build: copies the page to `dist/` and sets the Launch links. |
| `assets/screens/*.webp` | Folio screenshots for the showcase: `overview`, `intake`, `case`, `documents`, `analysis`, `review`, `audit`. Capture at 1440 × 900. A missing file shows a note instead of a broken image. |

## Keeping it accurate

The architecture explorer links each node to its source file, and `tests/test_landing_page.py` fails if a linked file or an in-page anchor disappears. When an agent, rule count or provider changes, update `NODES` in `main.js` and the matching copy in `index.html`.
