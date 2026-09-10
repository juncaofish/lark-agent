#!/usr/bin/env bash
set -euo pipefail

user_id="$1"
event_id="$2"
profile="${3:-}"
project_dir="$(cd "$(dirname "$0")/.." && pwd)"
cd "$project_dir"

exec >>logs/restart.log 2>&1
sleep 1
./scripts/stop.sh
./scripts/start.sh

if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi
port="${GATEWAY_PORT:-20020}"
idempotency_key="$(printf '%s' "${event_id}:restart-ready" | sha256sum | cut -c1-32)"
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:${port}/readyz" >/dev/null; then
    command=(lark-cli im +messages-send --user-id "$user_id" --text "又活过来啦！" --as bot --idempotency-key "$idempotency_key")
    if [[ -n "$profile" ]]; then
      command+=(--profile "$profile")
    fi
    "${command[@]}"
    exit 0
  fi
  sleep 1
done

echo "gateway did not become ready within 60 seconds"
exit 1
