#!/usr/bin/env bash
# Launch an isolated browser window bound strictly to 127.0.0.1:9222.
# Prefers Google Chrome if installed; falls back to Playwright's cached Chromium.
set -euo pipefail

JOBAGENT_HOME="${JOBAGENT_HOME:-$HOME/JobAgent}"
PROFILE="$JOBAGENT_HOME/browser-profile"
CHROME_BIN="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PW_CACHE="$HOME/Library/Caches/ms-playwright"

BROWSER_BIN=""
if [[ -x "$CHROME_BIN" ]]; then
  BROWSER_BIN="$CHROME_BIN"
elif [[ -d "$PW_CACHE" ]]; then
  BROWSER_BIN="$(find "$PW_CACHE" -maxdepth 7 -type f \( -name "Google Chrome for Testing" -o -name "chrome" \) -path "*/chromium-*" 2>/dev/null | sort -r | head -n 1 || true)"
fi

if [[ -z "$BROWSER_BIN" || ! -x "$BROWSER_BIN" ]]; then
  echo "Error: Neither Google Chrome nor Playwright Chromium was found." >&2
  echo "Install Google Chrome for best anti-bot compatibility, or run: playwright install chromium" >&2
  exit 1
fi

if [[ "$BROWSER_BIN" != "$CHROME_BIN" ]]; then
  echo "Note: Google Chrome not installed; using Playwright Chromium fallback:"
  echo "  $BROWSER_BIN"
fi

mkdir -p "$PROFILE"
chmod 700 "$JOBAGENT_HOME" "$PROFILE"

exec "$BROWSER_BIN" \
  --user-data-dir="$PROFILE" \
  --remote-debugging-port=9222 \
  --remote-debugging-address=127.0.0.1 \
  --no-first-run \
  --no-default-browser-check \
  --disable-background-timer-throttling
