#!/usr/bin/env bash
set -euo pipefail

user_id="$1"
event_id="$2"
profile="${3:-}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_systemd.sh
source "${script_dir}/_systemd.sh"
cd "$GATEWAY_PROJECT_DIR"
gateway_prepare_path

if gateway_uses_systemd && [[ "${GATEWAY_RESTART_DETACHED:-0}" != "1" ]] && command -v systemd-run >/dev/null 2>&1; then
  exec systemd-run --user --no-block --collect --quiet \
    --unit="lark-gateway-restart-$(date +%s)-$$" \
    --working-directory="$GATEWAY_PROJECT_DIR" \
    --setenv=GATEWAY_RESTART_DETACHED=1 \
    "${GATEWAY_PROJECT_DIR}/scripts/restart-and-notify.sh" "$@"
fi

mkdir -p logs
exec >>logs/restart.log 2>&1
sleep 1
./scripts/stop.sh
./scripts/start.sh

if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi
export LARK_CLI_NO_PROXY="${LARK_CLI_NO_PROXY:-1}"
port="${GATEWAY_PORT:-20020}"
idempotency_key="$(printf '%s' "${event_id}:restart-ready" | sha256sum | cut -c1-32)"
for _ in $(seq 1 60); do
  if curl -fsS --noproxy '*' "http://127.0.0.1:${port}/readyz" >/dev/null; then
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
