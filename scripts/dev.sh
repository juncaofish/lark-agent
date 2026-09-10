#!/usr/bin/env bash
set -euo pipefail

mkdir -p run data logs
if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi
trap 'kill 0' EXIT INT TERM
uv run --no-sync uvicorn app.main:app --reload --host 127.0.0.1 --port "${GATEWAY_PORT:-20020}" &
uv run --no-sync python -m app.worker_main &
uv run --no-sync python -m app.memory_main &
wait
