#!/usr/bin/env bash
set -euo pipefail

for service in api worker memory updater; do
  pid_file="run/${service}.pid"
  if [[ -f "$pid_file" ]] && kill -0 "$(<"$pid_file")" 2>/dev/null; then
    echo "$service: running (pid $(<"$pid_file"))"
  else
    echo "$service: stopped"
  fi
done
