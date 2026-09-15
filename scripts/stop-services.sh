#!/usr/bin/env bash
set -euo pipefail

pids=()
for service in memory worker api; do
  pid_file="run/${service}.pid"
  if [[ -f "$pid_file" ]]; then
    pid="$(<"$pid_file")"
    if kill -0 "$pid" 2>/dev/null; then
      kill -- "-$pid" 2>/dev/null || kill "$pid"
      pids+=("$pid")
    fi
    rm -f "$pid_file"
  fi
done

for pid in "${pids[@]}"; do
  for _ in $(seq 1 100); do
    if ! kill -0 "$pid" 2>/dev/null; then
      break
    fi
    sleep 0.1
  done
  if kill -0 "$pid" 2>/dev/null; then
    echo "gateway process $pid did not stop within 10 seconds" >&2
    exit 1
  fi
done

if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi
if [[ -n "${GATEWAY_LARK_PROFILE:-}" ]]; then
  LARK_CLI_NO_PROXY=1 lark-cli event stop \
    --profile "$GATEWAY_LARK_PROFILE" --json >/dev/null
fi

rm -f run/worker-ready.json run/worker-heartbeat
echo "gateway services stopped"
