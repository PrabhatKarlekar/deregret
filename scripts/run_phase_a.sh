#!/usr/bin/env bash
# Run one Phase A scoring batch (pre-embedded DISCOVERED jobs -> local LLM -> stop model -> review -> report).
# Usage: ./scripts/run_phase_a.sh [BATCH_SIZE] [MODEL] [COOLDOWN_SECONDS]
# Example: ./scripts/run_phase_a.sh 25
#          ./scripts/run_phase_a.sh 87 qwen3.5:9b 3
set -euo pipefail

LIMIT="${1:-25}"
MODEL="${2:-qwen3.5:9b}"
COOLDOWN="${3:-3}"

if [[ -n "${ALLOW_BATTERY:-}" ]]; then
  echo "Battery guard bypassed via ALLOW_BATTERY=1"
elif command -v pmset >/dev/null 2>&1 && ! pmset -g batt | grep -q "AC Power"; then
  echo "Warning: Mac is on battery power. Plug into AC power or re-run with ALLOW_BATTERY=1." >&2
  exit 1
fi

if pgrep -f "remote-debugging-port=9222" >/dev/null 2>&1; then
  echo "Error: Isolated Chromium (port 9222) is running. Close it before Phase A to keep 16 GB RAM free." >&2
  exit 1
fi

cleanup() {
  if command -v ollama >/dev/null 2>&1; then
    ollama stop "$MODEL" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

echo "Phase A rank: limit=$LIMIT, model=$MODEL, cooldown=${COOLDOWN}s"
uv run --no-sync jobagent rank --model "$MODEL" --no-embed --limit "$LIMIT" --llm-limit "$LIMIT" --cooldown "$COOLDOWN"

echo
echo "--- Review Queue ---"
uv run --no-sync jobagent review

echo
echo "--- Ledger Report ---"
uv run --no-sync jobagent report
