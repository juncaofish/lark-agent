#!/usr/bin/env bash
set -euo pipefail

mkdir -p run data logs
if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi
if [[ -f run/api.pid ]] && kill -0 "$(<run/api.pid)" 2>/dev/null; then
  echo "gateway is already running"
  exit 0
fi
export LARK_CLI_NO_PROXY="${LARK_CLI_NO_PROXY:-1}"
session_command=()
if command -v setsid >/dev/null 2>&1; then
  session_command=(setsid)
fi
nohup "${session_command[@]}" uv run --no-sync uvicorn app.main:app --host 127.0.0.1 --port "${GATEWAY_PORT:-20020}" \
  >logs/api.log 2>&1 &
echo $! >run/api.pid
nohup "${session_command[@]}" uv run --no-sync python -m app.worker_main >logs/worker.log 2>&1 &
echo $! >run/worker.pid
echo "gateway started"
