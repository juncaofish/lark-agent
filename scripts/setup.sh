#!/usr/bin/env bash
set -euo pipefail

missing=()
for executable in node npm uv lark-cli codex openssl; do
  if ! command -v "$executable" >/dev/null 2>&1; then
    missing+=("$executable")
  fi
done

if (( ${#missing[@]} > 0 )); then
  echo "missing required commands: ${missing[*]}" >&2
  echo "see docs/local-agent-setup.md for installation instructions" >&2
  exit 1
fi

python_package_index="${UV_DEFAULT_INDEX:-https://mirrors.aliyun.com/pypi/simple}"
echo "using Python package index: $python_package_index"
UV_DEFAULT_INDEX="$python_package_index" uv sync --all-groups

if [[ ! -f .env ]]; then
  cp .env.example .env
  admin_token="$(openssl rand -hex 32)"
  temporary_env="$(mktemp "${TMPDIR:-/tmp}/lark-cli-gateway-env.XXXXXX")"
  awk -v token="$admin_token" '
    /^GATEWAY_ADMIN_TOKEN=/ { print "GATEWAY_ADMIN_TOKEN=" token; next }
    { print }
  ' .env >"$temporary_env"
  mv "$temporary_env" .env
  echo "created .env with a random GATEWAY_ADMIN_TOKEN"
else
  echo "kept existing .env unchanged"
fi

echo
echo "Next:"
echo "  1. Set GATEWAY_ALLOWED_SENDERS and GATEWAY_LARK_PROFILE in .env"
echo "  2. Run: make check"
echo "  3. Run: make start"
echo "  4. Run: curl -fsS http://127.0.0.1:20020/readyz"
