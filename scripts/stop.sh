#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_systemd.sh
source "${script_dir}/_systemd.sh"
cd "$GATEWAY_PROJECT_DIR"

"${script_dir}/stop-services.sh"

if [[ -f run/updater.pid ]]; then
  updater_pid="$(<run/updater.pid)"
  if [[ -n "$updater_pid" ]] && kill -0 "$updater_pid" 2>/dev/null; then
    kill -- "-$updater_pid" 2>/dev/null || kill "$updater_pid" 2>/dev/null || true
    for _ in $(seq 1 100); do
      if ! kill -0 "$updater_pid" 2>/dev/null; then
        break
      fi
      sleep 0.1
    done
    if kill -0 "$updater_pid" 2>/dev/null; then
      echo "updater process $updater_pid did not stop within 10 seconds" >&2
      exit 1
    fi
  fi
  rm -f run/updater.pid
fi

gateway_kill_orphans 1
echo "gateway stopped"
