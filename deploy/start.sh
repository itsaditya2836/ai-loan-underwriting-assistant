#!/usr/bin/env bash
# Entry point of the public demo container (Render free web service).
#
# One process (deploy/serve.py) runs both servers, to fit in 512 MB:
#   - Streamlit workbench on $PORT (Render sets it; 7860 locally)
#   - FastAPI on 127.0.0.1:$API_PORT, reachable only from inside the container
# Streamlit calls the API server-side, so the API never needs a public port.
#
# Each cycle wipes the data folder, seeds the demo accounts and cases, and runs
# both servers. A new cycle starts every PUBLIC_DEMO_RESET_HOURS (0: never),
# or at once if the server process stops. Render also wipes the disk whenever
# a free service sleeps, so every wake-up starts from fresh demo data.
set -uo pipefail

PORT="${PORT:-7860}"
API_PORT="${API_PORT:-8001}"
DATA_DIR="${DATA_DIR:-$HOME/data}"
RESET_HOURS="${PUBLIC_DEMO_RESET_HOURS:-24}"

random_secret() { python -c 'import secrets; print(secrets.token_urlsafe(48))'; }

# Host secrets win. Without them, fresh random values for this container's
# life: sessions then end on restart, which a demo can live with.
export JWT_SECRET_KEY="${JWT_SECRET_KEY:-$(random_secret)}"
export DEFAULT_ADMIN_PASSWORD="${DEFAULT_ADMIN_PASSWORD:-$(random_secret)}"
export API_BASE_URL="${API_BASE_URL:-http://127.0.0.1:${API_PORT}}"
export DATABASE_URL="${DATABASE_URL:-sqlite:///${DATA_DIR}/loan_underwriting.db}"
export DOCUMENTS_BASE_DIR="${DOCUMENTS_BASE_DIR:-${DATA_DIR}/documents}"

pids=()
stop_all() {
  for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null; done
  wait 2>/dev/null
  pids=()
}
trap 'stop_all; exit 0' TERM INT

while true; do
  echo "[start] fresh demo data in ${DATA_DIR}"
  rm -rf "${DATA_DIR}"
  mkdir -p "${DOCUMENTS_BASE_DIR}"
  # Accounts and cases are seeded before the servers start, so only one
  # Python process holds the libraries at a time (512 MB).
  python deploy/seed_demo.py all || echo "[start] seeding failed"

  python deploy/serve.py &
  app=$!
  pids=("$app")

  if [ "${RESET_HOURS}" -gt 0 ] 2>/dev/null; then
    sleep "$((RESET_HOURS * 3600))" &
    pids+=("$!")
    wait -n "$app" "$!"
  else
    wait -n "$app"
  fi
  echo "[start] restarting with fresh demo data"
  stop_all
  sleep 2
done
