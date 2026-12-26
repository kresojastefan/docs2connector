#!/usr/bin/env bash
# Milestone gate. Usage: scripts/gate.sh "M4 examiner" [--save-baseline] [--no-live]
set -euo pipefail
cd "$(dirname "$0")/.."
name="${1:-manual}"
shift || true
exec uv run d2c gate --milestone "$name" "$@"
