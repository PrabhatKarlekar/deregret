#!/usr/bin/env bash
# Apply missing 16 GB Apple Silicon guardrails to GUI Ollama.app without overwriting existing prefs.
# Quit and reopen Ollama.app from the menu bar afterwards so it picks up changes.
set -euo pipefail

set_if_missing() {
  local key="$1"
  local value="$2"
  local current
  current="$(launchctl getenv "$key" 2>/dev/null || true)"
  if [[ -z "$current" ]]; then
    launchctl setenv "$key" "$value"
    printf "  SET   %s=%s\n" "$key" "$value"
  else
    printf "  KEEP  %s=%s\n" "$key" "$current"
  fi
}

echo "Checking launchctl env vars for Ollama.app:"
set_if_missing OLLAMA_MAX_LOADED_MODELS 1
set_if_missing OLLAMA_NUM_PARALLEL 1
set_if_missing OLLAMA_KEEP_ALIVE 5m
set_if_missing OLLAMA_FLASH_ATTENTION 1
set_if_missing OLLAMA_KV_CACHE_TYPE q8_0
set_if_missing OLLAMA_HOST 127.0.0.1:11434

echo "Restart Ollama.app if any var changed, then verify loopback-only binding:"
echo "  lsof -nP -iTCP:11434 -sTCP:LISTEN"
