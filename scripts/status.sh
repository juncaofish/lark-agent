#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_systemd.sh
source "${script_dir}/_systemd.sh"
cd "$GATEWAY_PROJECT_DIR"

use_systemd=0
if gateway_uses_systemd; then
  use_systemd=1
fi

for service in api worker memory updater; do
  if [[ "$use_systemd" == "1" && "$service" != "updater" ]]; then
    unit="lark-gateway-${service}.service"
    if systemctl --user is-active --quiet "$unit"; then
      main_pid="$(systemctl --user show -p MainPID --value "$unit" 2>/dev/null || echo 0)"
      echo "$service: running (pid ${main_pid}, systemd)"
    else
      echo "$service: stopped (systemd)"
    fi
    continue
  fi
  pid_file="run/${service}.pid"
  if [[ -f "$pid_file" ]] && kill -0 "$(<"$pid_file")" 2>/dev/null; then
    echo "$service: running (pid $(<"$pid_file"))"
  else
    echo "$service: stopped"
  fi
done
