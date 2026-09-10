#!/usr/bin/env bash
set -euo pipefail

./scripts/stop-services.sh

if [[ -f run/updater.pid ]]; then
  updater_pid="$(<run/updater.pid)"
  if kill -0 "$updater_pid" 2>/dev/null; then
    kill -- "-$updater_pid" 2>/dev/null || kill "$updater_pid"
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
echo "gateway stopped"
