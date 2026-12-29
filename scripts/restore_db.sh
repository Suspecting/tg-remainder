#!/usr/bin/env bash
set -euo pipefail

# Verified SQLite restore script with automatic pre-restore safety snapshot.
# Stop the application container before restoring!
#
# Usage:
#   ./scripts/restore_db.sh ./data/backups/tg_remainder_YYYYMMDDTHHMMSSZ.db.gz [target_db]

ARCHIVE="${1:-}"
TARGET_DB="${2:-./data/tg_remainder.db}"

if [[ -z "$ARCHIVE" || ! -f "$ARCHIVE" ]]; then
  echo "Usage: $0 <backup.db.gz> [target_db_path]" >&2
  exit 1
fi

if [[ -f "${ARCHIVE}.sha256" ]]; then
  echo "Verifying SHA-256 checksum..."
  (cd "$(dirname "$ARCHIVE")" && sha256sum -c "$(basename "${ARCHIVE}.sha256")")
fi

TMP_DB="$(mktemp)"
trap 'rm -f "$TMP_DB"' EXIT
gzip -dc "$ARCHIVE" > "$TMP_DB"

python3 - "$TMP_DB" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
try:
    res = con.execute("PRAGMA integrity_check;").fetchone()
    if not res or res[0] != "ok":
        raise SystemExit(f"Integrity check failed: {res}")
finally:
    con.close()
print("SQLite integrity check: ok")
PY

if [[ -f "$TARGET_DB" ]]; then
  SAFETY="${TARGET_DB}.pre_restore.$(date -u +%Y%m%dT%H%M%SZ)"
  cp -a "$TARGET_DB" "$SAFETY"
  echo "Saved safety copy: $SAFETY"
fi

mkdir -p "$(dirname "$TARGET_DB")"
rm -f "${TARGET_DB}-wal" "${TARGET_DB}-shm"
mv "$TMP_DB" "$TARGET_DB"
trap - EXIT

echo "Restore complete: $TARGET_DB"
