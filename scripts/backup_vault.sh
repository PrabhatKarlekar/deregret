#!/usr/bin/env bash
# Create an encrypted AES-256 DMG backup of master/ and a WAL-safe snapshot of tracker.db.
set -euo pipefail

JOBAGENT_HOME="${JOBAGENT_HOME:-$HOME/JobAgent}"
MASTER_DIR="$JOBAGENT_HOME/master"
DB_PATH="$JOBAGENT_HOME/data/tracker.db"
BACKUP_DIR="$JOBAGENT_HOME/backups"
STAMP="$(date +%Y-%m-%d_%H%M%S)"
STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

if [[ -d "$MASTER_DIR" ]]; then
  cp -R "$MASTER_DIR" "$STAGE_DIR/master"
else
  echo "Error: master directory not found at $MASTER_DIR" >&2
  exit 1
fi

if [[ -f "$DB_PATH" ]]; then
  sqlite3 "$DB_PATH" ".backup '$STAGE_DIR/tracker.db'"
  sqlite3 "$STAGE_DIR/tracker.db" "PRAGMA integrity_check;" | grep -qx "ok"
fi

OUT_DMG="$BACKUP_DIR/jobagent_${STAMP}.dmg"
hdiutil create -encryption AES-256 -volname "JobAgentBackup_${STAMP}" \
  -srcfolder "$STAGE_DIR" \
  "$OUT_DMG"
chmod 600 "$OUT_DMG"

echo "Encrypted backup created: $OUT_DMG"
echo "Reminder: move a copy off this Mac (external encrypted drive or encrypted vault)."
