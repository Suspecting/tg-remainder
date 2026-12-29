#!/usr/bin/env bash
set -euo pipefail

# WAL-safe online SQLite backup using Python's sqlite3.Connection.backup() API.
# Works even on slim containers without the sqlite3 CLI binary.
#
# Usage:
#   ./scripts/backup_db.sh [db_path] [backup_dir] [retention_days]

DB_PATH="${1:-./data/tg_remainder.db}"
BACKUP_DIR="${2:-./data/backups}"
RETENTION_DAYS="${3:-30}"

if [[ ! -f "$DB_PATH" ]]; then
  echo "Database file not found: $DB_PATH" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RAW_OUT="${BACKUP_DIR}/tg_remainder_${STAMP}.db"
GZ_OUT="${RAW_OUT}.gz"

python3 - "$DB_PATH" "$RAW_OUT" <<'PY'
import sqlite3, sys
src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path, timeout=30)
dst = sqlite3.connect(dst_path)
try:
    with dst:
        src.backup(dst)
finally:
    dst.close()
    src.close()
PY

gzip -f "$RAW_OUT"
sha256sum "$GZ_OUT" > "${GZ_OUT}.sha256"

# Prune backups older than retention_days
find "$BACKUP_DIR" -type f \( -name "tg_remainder_*.db.gz" -o -name "tg_remainder_*.db.gz.sha256" \) \
  -mtime "+${RETENTION_DAYS}" -delete

echo "Backup created: $GZ_OUT"
