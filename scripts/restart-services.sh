#!/usr/bin/env bash
set -euo pipefail

./scripts/stop-services.sh
./scripts/start.sh
