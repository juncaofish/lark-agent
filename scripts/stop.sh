#!/usr/bin/env bash
set -euo pipefail

for service in worker api; do
  pid_file="run/${service}.pid"
  if [[ -f "$pid_file" ]]; then
    pid="$(<"$pid_file")"
    if kill -0 "$pid" 2>/dev/null; then
      kill -- "-$pid" 2>/dev/null || kill "$pid"
    fi
    rm -f "$pid_file"
  fi
done
rm -f run/worker-ready.json run/worker-heartbeat
echo "gateway stopped"
