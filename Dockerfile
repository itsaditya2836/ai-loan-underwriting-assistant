# Public demo image: FastAPI + Folio + Tesseract OCR in one container.
# Built by Render from render.yaml (see docs/DEPLOYMENT.md); runs anywhere Docker
# does: docker build -t underwriting-demo . && docker run -p 7860:7860 underwriting-demo
FROM node:24-bookworm-slim AS folio-build
WORKDIR /build/folio
COPY folio/package.json folio/package-lock.json ./
RUN npm ci
COPY folio/build.mjs folio/index.html ./
COPY folio/src/ ./src/
RUN npm run build

FROM python:3.14-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

# Run as an unprivileged user.
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MALLOC_ARENA_MAX=2
WORKDIR /home/user/app

# Runtime dependencies only: the test and lint tools stay out of the image.
COPY --chown=user requirements.txt .
RUN grep -vE '^(pytest|black|ruff)([^a-z_-]|$)' requirements.txt > requirements-runtime.txt \
    && pip install --user -r requirements-runtime.txt

COPY --chown=user app/ ./app/
COPY --chown=user config/ ./config/
COPY --chown=user data/ ./data/
COPY --chown=user deploy/ ./deploy/
COPY --chown=user landing/ ./landing/
COPY --chown=user models/ ./models/
COPY --chown=user folio/server.py ./folio/
COPY --chown=user --from=folio-build /build/folio/dist/ ./folio/dist/

# Public demo defaults. Secrets (JWT_SECRET_KEY, DEMO_ADMIN_PASSWORD) come from
# the host's environment; start.sh generates random ones when they are absent.
# PORT is the local default; Render sets its own. On the free Groq tier a
# 429 (refused, not billed) still counts against the per-case call cap, so a
# rate-limited evaluation can use the 10-call default up before the decision
# agent runs. 40 leaves room for re-runs of the same case.
ENV APP_ENV=production \
    PUBLIC_DEMO_MODE=true \
    PUBLIC_DEMO_PASSWORD=demo-underwriting \
    PUBLIC_DEMO_RESET_HOURS=24 \
    GEMINI_ENABLED=false \
    GROQ_ENABLED=false \
    LLM_FALLBACK_ENABLED=false \
    LLM_MAX_CALLS_PER_CASE=40 \
    CORS_ALLOWED_ORIGINS=http://127.0.0.1:7860 \
    PORT=7860

EXPOSE 7860
CMD ["bash", "deploy/start.sh"]
