#!/usr/bin/env bash

GATEWAY_PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
GATEWAY_SYSTEMD_UNITS=(
  lark-gateway-memory.service
  lark-gateway-worker.service
  lark-gateway-api.service
)

gateway_prepare_path() {
  export PATH="${GATEWAY_PROJECT_DIR}/.venv/bin:${GATEWAY_PROJECT_DIR}/run/tools:${GATEWAY_PROJECT_DIR}/run/tools/node_modules/.bin:${HOME}/.gemini/antigravity-cli/bin:${HOME}/.local/bin:${PATH}"
}

gateway_uses_systemd() {
  if [[ "${GATEWAY_NO_SYSTEMD:-0}" == "1" ]]; then
    return 1
  fi
  command -v systemctl >/dev/null 2>&1 || return 1
  systemctl --user show-environment >/dev/null 2>&1 || return 1
  if ! systemctl --user is-enabled lark-gateway.target >/dev/null 2>&1 && \
     ! systemctl --user is-active lark-gateway.target >/dev/null 2>&1 && \
     ! systemctl --user is-active lark-gateway-api.service >/dev/null 2>&1; then
    return 1
  fi
  local unit_wd resolved_wd
  unit_wd="$(systemctl --user show -p WorkingDirectory --value lark-gateway-api.service 2>/dev/null || true)"
  [[ -n "$unit_wd" ]] || return 1
  resolved_wd="$(cd "$unit_wd" 2>/dev/null && pwd -P || true)"
  [[ "$resolved_wd" == "$GATEWAY_PROJECT_DIR" ]]
}

gateway_wait_pids_dead() {
  local pid
  for pid in "$@"; do
    [[ -n "$pid" ]] || continue
    for _ in $(seq 1 100); do
      if ! kill -0 "$pid" 2>/dev/null; then
        break
      fi
      sleep 0.1
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -KILL "$pid" 2>/dev/null || true
    fi
  done
}

gateway_find_orphan_pids() {
  local include_updater="${1:-0}"
  local proc_dir pid cwd cmdline
  for proc_dir in /proc/[0-9]*; do
    [[ -O "$proc_dir" ]] || continue
    pid="${proc_dir#/proc/}"
    [[ "$pid" != "$$" && "$pid" != "${PPID:-}" ]] || continue
    cwd="$(readlink -f "$proc_dir/cwd" 2>/dev/null || true)"
    [[ "$cwd" == "$GATEWAY_PROJECT_DIR" ]] || continue
    cmdline="$(tr '\0' ' ' <"$proc_dir/cmdline" 2>/dev/null || true)"
    case "$cmdline" in
      *uvicorn*app.main:app* | *python*"-m app.worker_main"* | *python*"-m app.memory_main"* | *lark-cli*"event consume "* | *lark-cli*"event _bus "*)
        printf '%s\n' "$pid"
        ;;
      *python*"-m app.updater_main"*)
        if [[ "$include_updater" == "1" ]]; then
          printf '%s\n' "$pid"
        fi
        ;;
    esac
  done
}

gateway_kill_orphans() {
  local include_updater="${1:-0}"
  local orphan_pids=()
  local pid
  while IFS= read -r pid; do
    [[ -n "$pid" ]] && orphan_pids+=("$pid")
  done < <(gateway_find_orphan_pids "$include_updater")

  if (( ${#orphan_pids[@]} > 0 )); then
    kill -TERM "${orphan_pids[@]}" 2>/dev/null || true
    gateway_wait_pids_dead "${orphan_pids[@]}"
  fi
}
