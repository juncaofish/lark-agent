#!/usr/bin/env bash
set -euo pipefail

mkdir -p run data logs
trap 'kill 0' EXIT INT TERM
uv run --no-sync uvicorn app.main:app --reload --port "${GATEWAY_PORT:-20020}" &
uv run --no-sync python -m app.worker_main &
wait
