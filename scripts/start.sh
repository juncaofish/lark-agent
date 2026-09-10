#!/usr/bin/env bash
set -euo pipefail

mkdir -p run data logs
if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi
export LARK_CLI_NO_PROXY="${LARK_CLI_NO_PROXY:-1}"
session_command=()
if command -v setsid >/dev/null 2>&1; then
  session_command=(setsid)
fi
if [[ ! -f run/api.pid ]] || ! kill -0 "$(<run/api.pid)" 2>/dev/null; then
  nohup "${session_command[@]}" uv run --no-sync uvicorn app.main:app --host 127.0.0.1 --port "${GATEWAY_PORT:-20020}" \
    >logs/api.log 2>&1 &
  echo $! >run/api.pid
fi
if [[ ! -f run/worker.pid ]] || ! kill -0 "$(<run/worker.pid)" 2>/dev/null; then
  nohup "${session_command[@]}" uv run --no-sync python -m app.worker_main >logs/worker.log 2>&1 &
  echo $! >run/worker.pid
fi
if [[ ! -f run/memory.pid ]] || ! kill -0 "$(<run/memory.pid)" 2>/dev/null; then
  nohup "${session_command[@]}" uv run --no-sync python -m app.memory_main >logs/memory.log 2>&1 &
  echo $! >run/memory.pid
fi
if [[ "${GATEWAY_AUTO_UPDATE_ENABLED:-false}" == "true" ]] && \
  { [[ ! -f run/updater.pid ]] || ! kill -0 "$(<run/updater.pid)" 2>/dev/null; }; then
  nohup "${session_command[@]}" uv run --no-sync python -m app.updater_main >logs/updater.log 2>&1 &
  echo $! >run/updater.pid
fi
echo "gateway started"
